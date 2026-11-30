"""Event-driven Stagehand daemon: Hyprland socket2 + Unix RPC + Chromium companion bridge."""

from __future__ import annotations

import json
import os
from pathlib import Path
import selectors
import signal
import socket
import sys
import time
from typing import Any

from .config import (
    Policy,
    daemon_socket_path,
    default_user_config_path,
    load_policy,
    normalize_domain,
    save_policy,
)
from .engine import ChromiumTabInfo, StagehandEngine
from .hyprland import connect_socket2, is_relevant_event, query_monitors, query_windows
from .media import active_media_pids
from .process_tree import (
    ThrottleBackend,
    ancestor_pids,
    build_children_map,
    resolve_family_for_pid,
    snapshot_processes,
)


class _ClientConn:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = b""
        self.role = "rpc"  # "rpc" | "subscriber" | "chromium"

    def send_json(self, payload: dict[str, Any]) -> bool:
        try:
            data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
            self.sock.sendall(data)
            return True
        except OSError:
            return False


class StagehandDaemon:
    def __init__(
        self,
        policy: Policy,
        config_path: Path | None = None,
        initial_mode: str = "auto",
        socket_path: Path | None = None,
    ) -> None:
        self.config_path = config_path
        self.engine = StagehandEngine(policy=policy, mode=initial_mode)
        self.backend = ThrottleBackend()
        self.socket_path = socket_path or daemon_socket_path()
        self.clients: dict[int, _ClientConn] = {}
        self.chromium_tabs: list[ChromiumTabInfo] = []
        self._last_media_check = 0.0
        self._media_pids: set[int] = set()
        self._running = True
        self._last_ui_json = ""

    def _reconcile(self, force_media: bool = False) -> None:
        now = time.monotonic()
        if self.engine.policy.media_exempt and (
            force_media or (now - self._last_media_check) >= 5.0
        ):
            self._media_pids = active_media_pids()
            self._last_media_check = now
        elif not self.engine.policy.media_exempt:
            self._media_pids = set()

        monitors = query_monitors()
        windows = query_windows()
        procs = snapshot_processes()
        children = build_children_map(procs)
        protected = ancestor_pids(os.getpid(), procs)

        families_by_pid = {}
        for win in windows:
            if win.pid not in families_by_pid:
                fam = resolve_family_for_pid(win.pid, procs, children, protected)
                if fam is not None:
                    families_by_pid[win.pid] = fam

        tabs = self.chromium_tabs if self.engine.chromium_connected else None
        actions = self.engine.update(
            monitors=monitors,
            windows=windows,
            families_by_pid=families_by_pid,
            chromium_tabs=tabs,
            media_pids=self._media_pids,
            now=now,
        )

        # Execute OS throttling/freezing transitions
        for _key, fam, stage in actions.os_actions:
            if stage == "normal":
                self.backend.apply_normal(fam)
            elif stage == "low_util":
                self.backend.apply_low_util(
                    fam,
                    cpu_quota_percent=self.engine.policy.cpu_quota_percent,
                    cpu_weight=self.engine.policy.cpu_weight,
                    io_weight=self.engine.policy.io_weight,
                )
            elif stage == "frozen":
                self.backend.apply_freeze(fam)

        # Forward Chromium per-URL commands to connected companion(s)
        if actions.chromium_actions:
            cmd_payload = {
                "type": "chromium_commands",
                "commands": [
                    {"tabId": tid, "action": act}
                    for tid, act in actions.chromium_actions
                ],
            }
            for client in list(self.clients.values()):
                if client.role == "chromium":
                    client.send_json(cmd_payload)

        self._broadcast_ui(now)

    def _broadcast_ui(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        snapshot = self.engine.snapshot_ui(ts)
        encoded = json.dumps(snapshot, separators=(",", ":"))
        if encoded == self._last_ui_json:
            return
        self._last_ui_json = encoded
        msg = {"type": "state", "state": snapshot}
        for client in list(self.clients.values()):
            if client.role == "subscriber":
                client.send_json(msg)

    def _handle_message(self, client: _ClientConn, msg: dict[str, Any]) -> None:
        cmd = str(msg.get("cmd", ""))
        now = time.monotonic()

        if cmd == "subscribe":
            client.role = "subscriber"
            client.send_json({"type": "state", "state": self.engine.snapshot_ui(now)})
            return

        if cmd == "status":
            client.send_json({"ok": True, "state": self.engine.snapshot_ui(now)})
            return

        if cmd == "set_mode":
            mode = str(msg.get("mode", ""))
            try:
                self.engine.set_mode(mode)
            except ValueError as err:
                client.send_json({"ok": False, "error": str(err)})
                return
            self._reconcile(force_media=True)
            client.send_json({"ok": True, "mode": self.engine.mode})
            return

        if cmd == "toggle_exempt":
            target_type = str(msg.get("targetType", "app"))
            key = str(msg.get("key", ""))
            if not key:
                client.send_json({"ok": False, "error": "missing key"})
                return
            exempt = self.engine.toggle_session_exempt(target_type, key)
            self._reconcile()
            client.send_json({"ok": True, "exempt": exempt})
            return

        if cmd == "toggle_pin":
            target_type = str(msg.get("targetType", "app"))
            key = str(msg.get("key", ""))
            if not key:
                client.send_json({"ok": False, "error": "missing key"})
                return
            pinned = self.engine.toggle_pin_exempt(target_type, key)
            save_path = self.config_path or default_user_config_path()
            try:
                save_policy(self.engine.policy, save_path)
            except OSError as err:
                client.send_json({"ok": False, "error": f"save failed: {err}"})
                return
            self._reconcile()
            client.send_json({"ok": True, "pinned": pinned, "path": str(save_path)})
            return

        if cmd == "set_media_exempt":
            enabled = bool(msg.get("enabled", True))
            self.engine.set_media_exempt(enabled)
            self._reconcile(force_media=True)
            client.send_json({"ok": True, "mediaExempt": enabled})
            return

        if cmd == "reload_config":
            try:
                self.engine.policy = load_policy(self.config_path)
            except (OSError, ValueError) as err:
                client.send_json({"ok": False, "error": str(err)})
                return
            self._reconcile(force_media=True)
            client.send_json({"ok": True})
            return

        if cmd == "chromium_hello":
            client.role = "chromium"
            self.engine.chromium_connected = True
            client.send_json({"type": "hello_ack", "ok": True})
            self._broadcast_ui(now)
            return

        if cmd == "chromium_tabs":
            client.role = "chromium"
            self.engine.chromium_connected = True
            raw_tabs = msg.get("tabs", [])
            parsed: list[ChromiumTabInfo] = []
            if isinstance(raw_tabs, list):
                for item in raw_tabs:
                    if not isinstance(item, dict):
                        continue
                    try:
                        tid = int(item.get("tabId", -1))
                        wid = int(item.get("windowId", -1))
                        url = str(item.get("url", ""))
                        dom = normalize_domain(str(item.get("domain", "")) or url)
                        if tid < 0 or not dom:
                            continue
                        parsed.append(
                            ChromiumTabInfo(
                                tab_id=tid,
                                window_id=wid,
                                url=url,
                                domain=dom,
                                title=str(item.get("title", "")),
                                audible=bool(item.get("audible", False)),
                                active=bool(item.get("active", False)),
                                frozen=bool(item.get("frozen", False)),
                                discarded=bool(item.get("discarded", False)),
                            )
                        )
                    except (TypeError, ValueError):
                        continue
            self.chromium_tabs = parsed
            self._reconcile()
            return

        client.send_json({"ok": False, "error": f"unknown cmd: {cmd}"})

    def _drop_client(self, selector: selectors.BaseSelector, sock: socket.socket) -> None:
        fd = sock.fileno()
        client = self.clients.pop(fd, None)
        try:
            selector.unregister(sock)
        except Exception:
            pass
        try:
            sock.close()
        except OSError:
            pass
        if client and client.role == "chromium":
            still_has_chromium = any(
                c.role == "chromium" for c in self.clients.values()
            )
            if not still_has_chromium:
                self.engine.chromium_connected = False
                self.chromium_tabs = []
                self._reconcile()

    def run(self) -> int:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        server.listen(16)
        server.setblocking(False)

        hypr_sock = connect_socket2()
        hypr_buf = b""

        def _stop(_sig: int, _frame: Any) -> None:
            self._running = False

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        try:
            with selectors.DefaultSelector() as selector:
                selector.register(server, selectors.EVENT_READ, "server")
                if hypr_sock is not None:
                    selector.register(hypr_sock, selectors.EVENT_READ, "hypr")

                self._reconcile(force_media=True)
                print(
                    f"Stagehand daemon running (mode={self.engine.mode}, socket={self.socket_path})",
                    flush=True,
                )

                while self._running:
                    now = time.monotonic()
                    deadline = self.engine.next_deadline(now)
                    # Wake at earliest transition deadline, or every 5s while media_exempt
                    # is enabled and there are running apps, or every 15s for UI countdown ticks.
                    timeout = 15.0
                    if self.engine.policy.media_exempt and self.engine.apps:
                        timeout = min(timeout, 5.0)
                    if deadline is not None:
                        timeout = min(timeout, max(0.05, deadline))

                    events = selector.select(timeout=timeout)
                    need_reconcile = False

                    for key, _ in events:
                        tag = key.data
                        if tag == "server":
                            try:
                                conn, _ = server.accept()
                                conn.setblocking(False)
                                client = _ClientConn(conn)
                                self.clients[conn.fileno()] = client
                                selector.register(conn, selectors.EVENT_READ, client)
                            except OSError:
                                pass
                        elif tag == "hypr":
                            try:
                                chunk = hypr_sock.recv(65536) if hypr_sock else b""
                            except OSError:
                                chunk = b""
                            if not chunk:
                                if hypr_sock is not None:
                                    try:
                                        selector.unregister(hypr_sock)
                                    except Exception:
                                        pass
                                    hypr_sock.close()
                                    hypr_sock = None
                                continue
                            hypr_buf += chunk
                            lines = hypr_buf.split(b"\n")
                            hypr_buf = lines.pop()
                            for raw in lines:
                                line = raw.decode("utf-8", errors="replace")
                                if is_relevant_event(line):
                                    need_reconcile = True
                        elif isinstance(tag, _ClientConn):
                            try:
                                chunk = tag.sock.recv(65536)
                            except OSError:
                                chunk = b""
                            if not chunk:
                                self._drop_client(selector, tag.sock)
                                continue
                            tag.buf += chunk
                            lines = tag.buf.split(b"\n")
                            tag.buf = lines.pop()
                            for raw in lines:
                                if not raw.strip():
                                    continue
                                try:
                                    payload = json.loads(raw.decode("utf-8"))
                                except ValueError:
                                    tag.send_json({"ok": False, "error": "invalid json"})
                                    continue
                                if isinstance(payload, dict):
                                    self._handle_message(tag, payload)

                    # Reconcile on Hyprland event or timer wakeup
                    if need_reconcile or not events:
                        self._reconcile()
        finally:
            # Safety net: restore every app & Chromium tab to normal on exit
            self.backend.restore_all()
            for client in list(self.clients.values()):
                if client.role == "chromium" and self.chromium_tabs:
                    client.send_json(
                        {
                            "type": "chromium_commands",
                            "commands": [
                                {"tabId": t.tab_id, "action": "unfreeze"}
                                for t in self.chromium_tabs
                            ],
                        }
                    )
                try:
                    client.sock.close()
                except OSError:
                    pass
            if hypr_sock is not None:
                try:
                    hypr_sock.close()
                except OSError:
                    pass
            try:
                server.close()
            except OSError:
                pass
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        return 0


def rpc_call(
    payload: dict[str, Any],
    socket_path: Path | None = None,
    timeout: float = 3.0,
) -> dict[str, Any]:
    path = socket_path or daemon_socket_path()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(path))
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
    if not line:
        raise RuntimeError("Empty response from Stagehand daemon")
    return json.loads(line)
