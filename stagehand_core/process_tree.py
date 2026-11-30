"""Process tree resolution, AppImage & uwsm scope detection, and cgroup/freeze throttling."""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess

CHROMIUM_BINARIES = (
    "chromium",
    "chromium-browser",
    "chrome",
    "google-chrome*",
    "brave",
    "brave-browser*",
    "vivaldi*",
    "microsoft-edge*",
    "msedge*",
    "opera*",
    "helium*",
)

INFRASTRUCTURE_NAMES = frozenset(
    {
        "systemd",
        "init",
        "hyprland",
        "uwsm",
        "uwsm-app",
        "quickshell",
        "omarchy-shell",
        "dbus-daemon",
        "dbus-broker",
        "pipewire",
        "wireplumber",
        "xdg-desktop-portal",
        "xdg-desktop-portal-hyprland",
        "xdg-desktop-portal-gtk",
        "ssh-agent",
        "gpg-agent",
        "login",
        "sddm",
        "gdm",
        "greetd",
        # Shells, multiplexers, and terminals: a GUI app launched from a shell
        # or terminal must stay its own family rather than merging into the shell.
        "sh",
        "bash",
        "zsh",
        "fish",
        "dash",
        "nu",
        "tmux",
        "screen",
        "sshd",
        "sshd-session",
        "sudo",
        "su",
        "setsid",
        "ghostty",
        "alacritty",
        "kitty",
        "foot",
        "footclient",
        "wezterm",
        "herdr",
        "herdr-app",
        "konsole",
        "xterm",
    }
)


def _is_boundary_parent(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return False
    # Strip login-shell leading '-' (e.g. '-bash', '-zsh') or sshd argv suffixes
    low = low.lstrip("-")
    first = low.split(":", 1)[0].split(" ", 1)[0]
    return low in INFRASTRUCTURE_NAMES or first in INFRASTRUCTURE_NAMES

_SCOPE_RE = re.compile(r"/(app(?:-[^/]+)?\.scope)$")


@dataclass
class ProcInfo:
    pid: int
    ppid: int
    started: int
    exe: str
    argv: tuple[str, ...]
    appimage: str = ""
    cgroup_rel: str = ""
    scope_unit: str = ""

    @property
    def basename(self) -> str:
        name = Path(self.exe).name if self.exe else ""
        if name:
            return name
        return Path(self.argv[0]).name if self.argv else ""

    @property
    def names(self) -> set[str]:
        result = set()
        if self.exe:
            result.add(Path(self.exe).name)
        if self.argv:
            result.add(Path(self.argv[0]).name)
        if self.appimage:
            result.add(Path(self.appimage).name)
            result.add(Path(self.appimage).stem)
        return {n for n in result if n}


@dataclass
class ProcessFamily:
    root_pid: int
    root_name: str
    pids: list[int] = field(default_factory=list)
    started_by_pid: dict[int, int] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)
    appimage_name: str = ""
    scope_unit: str = ""
    cgroup_path: Path | None = None
    is_chromium: bool = False


def is_chromium_name(name: str) -> bool:
    low = name.lower()
    return any(fnmatchcase(low, pat) for pat in CHROMIUM_BINARIES)


def _extract_appimage(exe: str, env_bytes: bytes) -> str:
    if env_bytes:
        for entry in env_bytes.split(b"\0"):
            if entry.startswith(b"APPIMAGE="):
                val = os.fsdecode(entry[9:]).strip()
                if val:
                    return val
    if "/.mount_" in exe:
        # e.g. /tmp/.mount_ObsidiXXXXXX/obsidian -> extract mount prefix
        for part in Path(exe).parts:
            if part.startswith(".mount_"):
                return part[len(".mount_") :]
    return ""


def _read_cgroup(pid_path: Path) -> tuple[str, str]:
    try:
        text = (pid_path / "cgroup").read_text(errors="replace")
    except OSError:
        return ("", "")
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0":
            rel = parts[2].strip()
            match = _SCOPE_RE.search(rel)
            scope = match.group(1) if match else ""
            return (rel, scope)
    return ("", "")


def snapshot_processes(uid: int | None = None) -> dict[int, ProcInfo]:
    """Read a lightweight snapshot of all processes owned by the current user."""
    target_uid = os.getuid() if uid is None else uid
    found: dict[int, ProcInfo] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != target_uid:
                continue
            stat_text = (entry / "stat").read_text()
            fields = stat_text.rsplit(")", 1)[1].split()
            if fields[0] in ("Z", "X"):
                continue
            ppid = int(fields[1])
            started = int(fields[19])
            cmdline = (entry / "cmdline").read_bytes()
            argv = tuple(os.fsdecode(a) for a in cmdline.split(b"\0") if a)
            if not argv:
                continue
            try:
                exe = os.readlink(entry / "exe").removesuffix(" (deleted)")
            except OSError:
                exe = argv[0]
            try:
                env_bytes = (entry / "environ").read_bytes()
            except OSError:
                env_bytes = b""
            appimage = _extract_appimage(exe, env_bytes)
            cgroup_rel, scope_unit = _read_cgroup(entry)
            pid = int(entry.name)
            found[pid] = ProcInfo(
                pid=pid,
                ppid=ppid,
                started=started,
                exe=exe,
                argv=argv,
                appimage=appimage,
                cgroup_rel=cgroup_rel,
                scope_unit=scope_unit,
            )
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError, IndexError):
            continue
    return found


def ancestor_pids(pid: int, procs: dict[int, ProcInfo]) -> set[int]:
    chain: set[int] = set()
    cur = pid
    while cur in procs and cur not in chain:
        chain.add(cur)
        cur = procs[cur].ppid
    return chain


def resolve_family_for_pid(
    window_pid: int,
    procs: dict[int, ProcInfo],
    children_map: dict[int, list[int]],
    protected_pids: set[int],
) -> ProcessFamily | None:
    """Resolve the app process family rooted at the highest non-infrastructure ancestor."""
    if window_pid not in procs:
        return None

    win_proc = procs[window_pid]
    win_scope = win_proc.scope_unit

    # Walk upward until we hit infrastructure, a different systemd scope, or root.
    root = window_pid
    seen = {root}
    while True:
        parent = procs[root].ppid
        if parent <= 1 or parent not in procs or parent in seen:
            break
        parent_proc = procs[parent]
        if _is_boundary_parent(parent_proc.basename):
            break
        if parent in protected_pids:
            break
        if win_scope and parent_proc.scope_unit and parent_proc.scope_unit != win_scope:
            break
        root = parent
        seen.add(root)

    # Collect root and all descendants (staying inside the same scope if one exists).
    members: list[int] = []
    stack = [root]
    visited: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in visited or cur not in procs or cur in protected_pids:
            continue
        visited.add(cur)
        members.append(cur)
        for child in children_map.get(cur, ()):
            if child not in visited:
                stack.append(child)

    if not members:
        return None

    # Sort root first so SIGSTOP/freeze hits parent before children can fork.
    members.sort(key=lambda p: (p != root, p))
    root_proc = procs[root]
    all_names: set[str] = set()
    appimage_name = ""
    scope_unit = root_proc.scope_unit
    cgroup_rel = root_proc.cgroup_rel
    for pid in members:
        p = procs[pid]
        all_names.update(p.names)
        if not appimage_name and p.appimage:
            appimage_name = Path(p.appimage).name
        if not scope_unit and p.scope_unit:
            scope_unit = p.scope_unit
            cgroup_rel = p.cgroup_rel

    cgroup_path: Path | None = None
    if scope_unit and cgroup_rel:
        candidate = Path("/sys/fs/cgroup") / cgroup_rel.lstrip("/")
        if candidate.is_dir():
            cgroup_path = candidate

    is_chromium = any(is_chromium_name(n) for n in all_names)
    return ProcessFamily(
        root_pid=root,
        root_name=root_proc.basename or str(root),
        pids=members,
        started_by_pid={pid: procs[pid].started for pid in members},
        names=all_names,
        appimage_name=appimage_name,
        scope_unit=scope_unit,
        cgroup_path=cgroup_path,
        is_chromium=is_chromium,
    )


def build_children_map(procs: dict[int, ProcInfo]) -> dict[int, list[int]]:
    children: dict[int, list[int]] = {}
    for pid, proc in procs.items():
        children.setdefault(proc.ppid, []).append(pid)
    return children


def _pin_pidfd(pid: int, expected_started: int | None) -> int:
    fd = os.pidfd_open(pid)
    try:
        if expected_started is not None:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            if int(fields[19]) != expected_started:
                raise ProcessLookupError("PID reused")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _send_pidfd_signal(pid: int, expected_started: int | None, sig: signal.Signals) -> bool:
    try:
        fd = _pin_pidfd(pid, expected_started)
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return False
    try:
        signal.pidfd_send_signal(fd, sig)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False
    finally:
        os.close(fd)


class ThrottleBackend:
    """Applies Stage 0 (normal), Stage 1 (low-util), and Stage 2 (freeze) to process families."""

    def __init__(self) -> None:
        self._ionice = shutil.which("ionice")
        self._systemctl = shutil.which("systemctl")
        self._managed_scopes: set[str] = set()
        self._managed_cgroup_freezes: set[Path] = set()
        self._stopped_pids: dict[int, int | None] = {}
        self._throttled_pids: set[int] = set()

    def _set_scope_properties(self, scope: str, *props: str) -> bool:
        if not scope or not self._systemctl:
            return False
        try:
            res = subprocess.run(
                [self._systemctl, "--user", "set-property", scope, *props],
                capture_output=True,
                timeout=3,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _write_cgroup_freeze(self, cgroup_path: Path | None, value: int) -> bool:
        if cgroup_path is None:
            return False
        freeze_file = cgroup_path / "cgroup.freeze"
        if not freeze_file.exists():
            return False
        try:
            freeze_file.write_text(f"{value}\n")
            if value == 1:
                self._managed_cgroup_freezes.add(cgroup_path)
            else:
                self._managed_cgroup_freezes.discard(cgroup_path)
            return True
        except OSError:
            return False

    def _set_sched_idle(self, pid: int, idle: bool) -> None:
        try:
            if idle:
                if hasattr(os, "SCHED_IDLE"):
                    os.sched_setscheduler(pid, os.SCHED_IDLE, os.sched_param(0))
                else:
                    os.setpriority(os.PRIO_PROCESS, pid, 19)
                self._throttled_pids.add(pid)
            else:
                if hasattr(os, "SCHED_OTHER"):
                    os.sched_setscheduler(pid, os.SCHED_OTHER, os.sched_param(0))
                os.setpriority(os.PRIO_PROCESS, pid, 0)
                self._throttled_pids.discard(pid)
        except (ProcessLookupError, PermissionError, OSError):
            pass

        if self._ionice:
            try:
                args = (
                    [self._ionice, "-c", "3", "-p", str(pid)]
                    if idle
                    else [self._ionice, "-c", "2", "-n", "4", "-p", str(pid)]
                )
                subprocess.run(args, capture_output=True, timeout=1, check=False)
            except (OSError, subprocess.SubprocessError):
                pass

    def apply_normal(self, family: ProcessFamily) -> None:
        # 1. Unfreeze cgroup if frozen
        self._write_cgroup_freeze(family.cgroup_path, 0)
        # 2. Send SIGCONT to all members (handles SIGSTOP fallback cleanly)
        for pid in family.pids:
            _send_pidfd_signal(pid, family.started_by_pid.get(pid), signal.SIGCONT)
            self._stopped_pids.pop(pid, None)
        # 3. Restore systemd scope CPU/IO limits
        if family.scope_unit and family.scope_unit in self._managed_scopes:
            self._set_scope_properties(
                family.scope_unit,
                "CPUQuota=",
                "CPUWeight=100",
                "IOWeight=100",
            )
            self._managed_scopes.discard(family.scope_unit)
        # 4. Restore scheduler / ionice
        for pid in family.pids:
            if pid in self._throttled_pids:
                self._set_sched_idle(pid, idle=False)

    def apply_low_util(
        self,
        family: ProcessFamily,
        cpu_quota_percent: int = 5,
        cpu_weight: int = 10,
        io_weight: int = 10,
    ) -> None:
        # Ensure unfrozen first (e.g. if stepping down from frozen or recovering)
        self._write_cgroup_freeze(family.cgroup_path, 0)
        for pid in family.pids:
            if pid in self._stopped_pids:
                _send_pidfd_signal(pid, family.started_by_pid.get(pid), signal.SIGCONT)
                self._stopped_pids.pop(pid, None)

        if family.scope_unit:
            ok = self._set_scope_properties(
                family.scope_unit,
                f"CPUQuota={max(1, int(cpu_quota_percent))}%",
                f"CPUWeight={max(1, int(cpu_weight))}",
                f"IOWeight={max(1, int(io_weight))}",
            )
            if ok:
                self._managed_scopes.add(family.scope_unit)

        for pid in family.pids:
            self._set_sched_idle(pid, idle=True)

    def apply_freeze(self, family: ProcessFamily) -> None:
        # Prefer atomic kernel cgroup v2 freeze when the app owns a dedicated scope
        if family.scope_unit and self._write_cgroup_freeze(family.cgroup_path, 1):
            return
        # Fallback: pidfd-verified SIGSTOP (root first)
        for pid in family.pids:
            started = family.started_by_pid.get(pid)
            if _send_pidfd_signal(pid, started, signal.SIGSTOP):
                self._stopped_pids[pid] = started

    def restore_all(self) -> None:
        """Safety net: unfreeze and unthrottle every scope, cgroup, and PID we ever touched."""
        for cg in list(self._managed_cgroup_freezes):
            self._write_cgroup_freeze(cg, 0)
        for pid, started in list(self._stopped_pids.items()):
            _send_pidfd_signal(pid, started, signal.SIGCONT)
            self._stopped_pids.pop(pid, None)
        for scope in list(self._managed_scopes):
            self._set_scope_properties(
                scope, "CPUQuota=", "CPUWeight=100", "IOWeight=100"
            )
            self._managed_scopes.discard(scope)
        for pid in list(self._throttled_pids):
            self._set_sched_idle(pid, idle=False)
