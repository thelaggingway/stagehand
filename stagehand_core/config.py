"""Configuration loading, validation, and atomic TOML persistence for Stagehand."""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import os
from pathlib import Path
import tempfile
import tomllib

DEFAULT_TERMINALS = [
    "ghostty",
    "com.mitchellh.ghostty",
    "alacritty",
    "kitty",
    "foot",
    "footclient",
    "wezterm",
    "org.wezfurlong.wezterm",
    "herdr",
    "herdr-app",
    "konsole",
    "gnome-terminal*",
    "xterm",
    "urxvt",
    "st",
    "rio",
    "contour",
    "warp-terminal",
]


def default_user_config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return base / "stagehand" / "stagehand.toml"


def bundled_config_path() -> Path:
    return Path(__file__).resolve().parent.parent / "stagehand.toml"


def runtime_dir() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    return base / "stagehand"


def daemon_socket_path() -> Path:
    return runtime_dir() / "daemon.sock"


def matches_any(patterns: list[str], candidates: set[str] | list[str]) -> bool:
    for candidate in candidates:
        if not candidate:
            continue
        low_cand = candidate.lower()
        for pat in patterns:
            if fnmatchcase(low_cand, pat.lower()):
                return True
    return False


def normalize_domain(url_or_domain: str) -> str:
    """Extract normalized lowercase hostname from a URL or bare domain."""
    text = (url_or_domain or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0]
    text = text.split("?", 1)[0]
    text = text.split("#", 1)[0]
    if "@" in text:
        text = text.rsplit("@", 1)[1]
    if ":" in text and not text.startswith("["):
        text = text.split(":", 1)[0]
    if text.startswith("www."):
        text = text[4:]
    return text


def domain_matches(patterns: list[str], domain: str) -> bool:
    """Match a normalized domain against glob or exact domain patterns."""
    dom = normalize_domain(domain)
    if not dom:
        return False
    for raw in patterns:
        pat = normalize_domain(raw) if "://" in raw else raw.strip().lower()
        if not pat:
            continue
        if pat.startswith("www."):
            pat = pat[4:]
        if fnmatchcase(dom, pat) or dom == pat or dom.endswith("." + pat):
            return True
    return False


@dataclass
class Policy:
    auto_low_util_minutes: float = 10.0
    auto_freeze_minutes: float = 15.0
    gaming_low_util_minutes: float = 5.0
    gaming_freeze_minutes: float = 12.0
    cpu_quota_percent: int = 5
    cpu_weight: int = 10
    io_weight: int = 10
    chromium_low_util_action: str = "freeze"
    chromium_freeze_action: str = "discard"
    media_exempt: bool = True
    terminals: list[str] = field(default_factory=lambda: list(DEFAULT_TERMINALS))
    pinned_apps: list[str] = field(default_factory=list)
    pinned_urls: list[str] = field(default_factory=list)

    def timers_for_mode(self, mode: str) -> tuple[float | None, float | None]:
        """Return (low_util_seconds, freeze_seconds) for 'auto' or 'gaming'.

        A value of 0 in gaming mode means immediate (0.0 seconds).
        In auto mode, 0 disables that stage (returns None).
        """
        if mode == "gaming":
            low = max(0.0, float(self.gaming_low_util_minutes) * 60.0)
            freeze = (
                None
                if self.gaming_freeze_minutes < 0
                else max(0.0, float(self.gaming_freeze_minutes) * 60.0)
            )
            return (low, freeze)
        if mode == "auto":
            low = (
                None
                if self.auto_low_util_minutes <= 0
                else float(self.auto_low_util_minutes) * 60.0
            )
            freeze = (
                None
                if self.auto_freeze_minutes <= 0
                else float(self.auto_freeze_minutes) * 60.0
            )
            return (low, freeze)
        return (None, None)


def _as_str_list(value: object, name: str) -> list[str]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"{name} must be a list of non-empty strings")
    return [item.strip() for item in value]


def _as_number(value: object, name: str, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return float(value)


def load_policy(path: Path | None = None) -> Policy:
    if path is None:
        user_path = default_user_config_path()
        path = user_path if user_path.exists() else bundled_config_path()
    with Path(path).open("rb") as fh:
        raw = tomllib.load(fh)

    timers = raw.get("timers", {})
    throttle = raw.get("throttle", {})
    exemptions = raw.get("exemptions", {})

    for section_name, section in (
        ("timers", timers),
        ("throttle", throttle),
        ("exemptions", exemptions),
    ):
        if not isinstance(section, dict):
            raise ValueError(f"[{section_name}] must be a TOML table")

    chromium_low = str(throttle.get("chromium_low_util_action", "freeze")).lower()
    chromium_freeze = str(throttle.get("chromium_freeze_action", "discard")).lower()
    for key, val in (
        ("chromium_low_util_action", chromium_low),
        ("chromium_freeze_action", chromium_freeze),
    ):
        if val not in ("freeze", "discard", "none"):
            raise ValueError(f"{key} must be 'freeze', 'discard', or 'none'")

    media_exempt = exemptions.get("media_exempt", True)
    if not isinstance(media_exempt, bool):
        raise ValueError("exemptions.media_exempt must be true or false")

    return Policy(
        auto_low_util_minutes=_as_number(
            timers.get("auto_low_util_minutes", 10), "timers.auto_low_util_minutes", 0
        ),
        auto_freeze_minutes=_as_number(
            timers.get("auto_freeze_minutes", 15), "timers.auto_freeze_minutes", 0
        ),
        gaming_low_util_minutes=_as_number(
            timers.get("gaming_low_util_minutes", 5),
            "timers.gaming_low_util_minutes",
            0,
        ),
        gaming_freeze_minutes=_as_number(
            timers.get("gaming_freeze_minutes", 12),
            "timers.gaming_freeze_minutes",
            -1,
        ),
        cpu_quota_percent=int(
            _as_number(
                throttle.get("cpu_quota_percent", 5),
                "throttle.cpu_quota_percent",
                1,
            )
        ),
        cpu_weight=int(
            _as_number(throttle.get("cpu_weight", 10), "throttle.cpu_weight", 1)
        ),
        io_weight=int(
            _as_number(throttle.get("io_weight", 10), "throttle.io_weight", 1)
        ),
        chromium_low_util_action=chromium_low,
        chromium_freeze_action=chromium_freeze,
        media_exempt=media_exempt,
        terminals=_as_str_list(
            exemptions.get("terminals", DEFAULT_TERMINALS), "exemptions.terminals"
        ),
        pinned_apps=_as_str_list(
            exemptions.get("pinned_apps", []), "exemptions.pinned_apps"
        ),
        pinned_urls=_as_str_list(
            exemptions.get("pinned_urls", []), "exemptions.pinned_urls"
        ),
    )


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _toml_list(values: list[str]) -> str:
    if not values:
        return "[]"
    lines = ["["]
    for item in values:
        lines.append(f"  {_toml_str(item)},")
    lines.append("]")
    return "\n".join(lines)


def _fmt_num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def render_policy_toml(policy: Policy) -> str:
    return (
        "# Stagehand configuration (auto-updated when pinning exemptions in the top bar)\n\n"
        "[timers]\n"
        f"auto_low_util_minutes = {_fmt_num(policy.auto_low_util_minutes)}\n"
        f"auto_freeze_minutes = {_fmt_num(policy.auto_freeze_minutes)}\n"
        f"gaming_low_util_minutes = {_fmt_num(policy.gaming_low_util_minutes)}\n"
        f"gaming_freeze_minutes = {_fmt_num(policy.gaming_freeze_minutes)}\n\n"
        "[throttle]\n"
        f"cpu_quota_percent = {policy.cpu_quota_percent}\n"
        f"cpu_weight = {policy.cpu_weight}\n"
        f"io_weight = {policy.io_weight}\n"
        f"chromium_low_util_action = {_toml_str(policy.chromium_low_util_action)}\n"
        f"chromium_freeze_action = {_toml_str(policy.chromium_freeze_action)}\n\n"
        "[exemptions]\n"
        f"media_exempt = {'true' if policy.media_exempt else 'false'}\n"
        f"terminals = {_toml_list(policy.terminals)}\n"
        f"pinned_apps = {_toml_list(policy.pinned_apps)}\n"
        f"pinned_urls = {_toml_list(policy.pinned_urls)}\n"
    )


def save_policy(policy: Policy, path: Path | None = None) -> Path:
    target = Path(path) if path is not None else default_user_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    content = render_policy_toml(policy)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".stagehand.", suffix=".toml", dir=str(target.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target
