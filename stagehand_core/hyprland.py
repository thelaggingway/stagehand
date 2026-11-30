"""Zero-polling Hyprland IPC helpers (socket2 event stream + monitors/clients queries)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess

from .engine import MonitorInfo, WindowInfo

RELEVANT_EVENTS = frozenset(
    {
        "workspace",
        "workspacev2",
        "focusedmon",
        "focusedmonv2",
        "activespecial",
        "activespecialv2",
        "openwindow",
        "closewindow",
        "movewindow",
        "movewindowv2",
        "changefloatingmode",
        "pin",
        "monitoradded",
        "monitoraddedv2",
        "monitorremoved",
        "monitorremovedv2",
        "fullscreen",
    }
)


def hyprland_socket2_path() -> Path | None:
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not sig:
        return None
    xdg = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    candidate = xdg / "hypr" / sig / ".socket2.sock"
    if candidate.exists():
        return candidate
    legacy = Path("/tmp/hypr") / sig / ".socket2.sock"
    if legacy.exists():
        return legacy
    return None


def connect_socket2() -> socket.socket | None:
    path = hyprland_socket2_path()
    if path is None:
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(path))
    sock.setblocking(False)
    return sock


def is_relevant_event(line: str) -> bool:
    if ">>" not in line:
        return False
    event = line.split(">>", 1)[0].strip()
    return event in RELEVANT_EVENTS


def _hyprctl_json(subcmd: str, timeout: float = 2.0) -> list[dict]:
    try:
        res = subprocess.run(
            ["hyprctl", subcmd, "-j"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        data = json.loads(res.stdout)
        return data if isinstance(data, list) else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []


def query_monitors() -> list[MonitorInfo]:
    monitors: list[MonitorInfo] = []
    for item in _hyprctl_json("monitors"):
        try:
            active_ws = int((item.get("activeWorkspace") or {}).get("id", 0))
            special_ws = int((item.get("specialWorkspace") or {}).get("id", 0))
            name = str(item.get("name", ""))
            if name:
                monitors.append(
                    MonitorInfo(
                        name=name,
                        active_workspace_id=active_ws,
                        special_workspace_id=special_ws,
                    )
                )
        except (TypeError, ValueError):
            continue
    return monitors


def query_windows() -> list[WindowInfo]:
    windows: list[WindowInfo] = []
    for item in _hyprctl_json("clients"):
        try:
            pid = int(item.get("pid", -1))
            if pid <= 0:
                continue
            ws_id = int((item.get("workspace") or {}).get("id", 0))
            windows.append(
                WindowInfo(
                    address=str(item.get("address", "")),
                    pid=pid,
                    workspace_id=ws_id,
                    mapped=bool(item.get("mapped", True)),
                    hidden=bool(item.get("hidden", False)),
                    pinned=bool(item.get("pinned", False)),
                    window_class=str(item.get("class", "")),
                    initial_class=str(item.get("initialClass", "")),
                    title=str(item.get("title", "")),
                )
            )
        except (TypeError, ValueError):
            continue
    return windows
