"""Core deterministic state machine for Stagehand (multi-monitor + Chromium per-URL)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import Policy, domain_matches, matches_any, normalize_domain
from .process_tree import ProcessFamily


@dataclass
class MonitorInfo:
    name: str
    active_workspace_id: int
    special_workspace_id: int = 0


@dataclass
class WindowInfo:
    address: str
    pid: int
    workspace_id: int
    mapped: bool
    hidden: bool
    pinned: bool
    window_class: str
    initial_class: str = ""
    title: str = ""


@dataclass
class ChromiumTabInfo:
    tab_id: int
    window_id: int
    url: str
    domain: str
    title: str = ""
    audible: bool = False
    active: bool = False
    frozen: bool = False
    discarded: bool = False


@dataclass
class AppEntry:
    key: str
    display_name: str
    root_pid: int
    kind: str  # "app" | "appimage" | "browser"
    family: ProcessFamily
    window_classes: set[str] = field(default_factory=set)
    visible_monitors: list[str] = field(default_factory=list)
    hidden_since: float | None = None
    stage: str = "visible"  # "visible" | "hidden" | "low_util" | "frozen"
    applied_stage: str = "normal"  # "normal" | "low_util" | "frozen"
    exempt_reason: str | None = None  # None | "terminal" | "media" | "session" | "pinned"


@dataclass
class WebAppEntry:
    domain: str
    display_name: str
    tab_ids: list[int] = field(default_factory=list)
    audible: bool = False
    visible: bool = True
    hidden_since: float | None = None
    stage: str = "visible"  # "visible" | "hidden" | "low_util" | "frozen"
    applied_action: str = "normal"  # "normal" | "freeze" | "discard"
    exempt_reason: str | None = None  # None | "media" | "session" | "pinned"


@dataclass
class ReconcileActions:
    os_actions: list[tuple[str, ProcessFamily, str]] = field(default_factory=list)
    chromium_actions: list[tuple[int, str]] = field(default_factory=list)


def _canonical_app_key(family: ProcessFamily, windows: list[WindowInfo]) -> tuple[str, str, str]:
    """Return (canonical_key, display_name, kind)."""
    if family.is_chromium:
        key = family.root_name.lower()
        return (key, family.root_name.capitalize(), "browser")
    if family.appimage_name:
        classes = [w.window_class or w.initial_class for w in windows if (w.window_class or w.initial_class)]
        if family.appimage_name.lower().endswith(".appimage"):
            key = family.appimage_name.lower()
            display = family.appimage_name.removesuffix(".AppImage").removesuffix(".appimage")
            return (key, display, "appimage")
        if classes:
            primary = sorted(set(classes))[0]
            return (primary.lower(), primary, "appimage")
        return (family.appimage_name.lower(), family.appimage_name, "appimage")
    # Prefer Hyprland class (cleaner & more recognizable than generic binary names like 'electron')
    classes = [w.window_class or w.initial_class for w in windows if (w.window_class or w.initial_class)]
    if classes:
        primary = sorted(set(classes))[0]
        return (primary.lower(), primary, "app")
    return (family.root_name.lower(), family.root_name, "app")


def _extract_webapp_domain_from_class(window_class: str) -> str:
    """Detect Chromium --app=URL window classes like 'chrome-gemini.google.com__-Default'."""
    low = (window_class or "").lower()
    for prefix in ("chrome-", "chromium-", "brave-", "vivaldi-", "msedge-", "opera-", "helium-"):
        if low.startswith(prefix):
            rest = low[len(prefix) :]
            if "__" in rest:
                host = rest.split("__", 1)[0]
                return normalize_domain(host)
    return ""


class StagehandEngine:
    """Tracks multi-monitor visibility, two-stage timers, and session/pinned exemptions."""

    def __init__(self, policy: Policy, mode: str = "auto") -> None:
        self.policy = policy
        self.mode = mode  # "auto" | "gaming" | "off"
        self.session_exempt_apps: set[str] = set()
        self.session_exempt_urls: set[str] = set()
        self.apps: dict[str, AppEntry] = {}
        self.webapps: dict[str, WebAppEntry] = {}
        self.chromium_connected: bool = False
        self._last_monitors: list[MonitorInfo] = []

    def set_mode(self, mode: str) -> None:
        if mode not in ("auto", "gaming", "off"):
            raise ValueError(f"Invalid mode: {mode}")
        self.mode = mode

    def toggle_session_exempt(self, target_type: str, key: str) -> bool:
        norm = normalize_domain(key) if target_type == "url" else key.strip().lower()
        bucket = self.session_exempt_urls if target_type == "url" else self.session_exempt_apps
        if norm in bucket:
            bucket.remove(norm)
            return False
        bucket.add(norm)
        return True

    def toggle_pin_exempt(self, target_type: str, key: str) -> bool:
        norm = normalize_domain(key) if target_type == "url" else key.strip().lower()
        pinned = self.policy.pinned_urls if target_type == "url" else self.policy.pinned_apps
        existing = [p for p in pinned if (normalize_domain(p) if target_type == "url" else p.lower()) == norm]
        if existing:
            for item in existing:
                pinned.remove(item)
            return False
        pinned.append(norm)
        # Also clear redundant session toggle when unpinning/pinning cleanly
        return True

    def set_media_exempt(self, enabled: bool) -> None:
        self.policy.media_exempt = bool(enabled)

    def _app_exempt_reason(
        self, entry: AppEntry, media_pids: set[int]
    ) -> str | None:
        match_tokens = set(entry.family.names) | {c.lower() for c in entry.window_classes} | {entry.key}
        if matches_any(self.policy.terminals, match_tokens):
            return "terminal"
        if matches_any(self.policy.pinned_apps, match_tokens):
            return "pinned"
        if entry.key in self.session_exempt_apps or any(
            t.lower() in self.session_exempt_apps for t in match_tokens
        ):
            return "session"
        if self.policy.media_exempt and any(pid in media_pids for pid in entry.family.pids):
            return "media"
        return None

    def _url_exempt_reason(self, domain: str, audible: bool) -> str | None:
        if domain_matches(self.policy.pinned_urls, domain):
            return "pinned"
        if domain in self.session_exempt_urls or domain_matches(
            list(self.session_exempt_urls), domain
        ):
            return "session"
        if self.policy.media_exempt and audible:
            return "media"
        return None

    def update(
        self,
        monitors: list[MonitorInfo],
        windows: list[WindowInfo],
        families_by_pid: dict[int, ProcessFamily],
        chromium_tabs: list[ChromiumTabInfo] | None,
        media_pids: set[int],
        now: float,
    ) -> ReconcileActions:
        """Recompute visibility, stages, and emit OS + Chromium transition actions."""
        self._last_monitors = list(monitors)
        actions = ReconcileActions()

        # 1. Build visible workspace -> monitor name map across ALL active monitors
        ws_to_monitors: dict[int, list[str]] = {}
        for mon in monitors:
            ws_to_monitors.setdefault(mon.active_workspace_id, []).append(mon.name)
            if mon.special_workspace_id:
                ws_to_monitors.setdefault(mon.special_workspace_id, []).append(mon.name)

        # 2. Group windows by resolved process family root PID
        family_windows: dict[int, list[WindowInfo]] = {}
        family_by_root: dict[int, ProcessFamily] = {}
        visible_webapp_domains: set[str] = set()
        any_chromium_window_visible = False

        for win in windows:
            if not win.mapped:
                continue
            fam = families_by_pid.get(win.pid)
            if fam is None:
                continue
            family_by_root[fam.root_pid] = fam
            family_windows.setdefault(fam.root_pid, []).append(win)

            is_win_visible = (not win.hidden) and (
                win.pinned or win.workspace_id in ws_to_monitors
            )
            if is_win_visible and fam.is_chromium:
                any_chromium_window_visible = True
                dom = _extract_webapp_domain_from_class(win.window_class or win.initial_class)
                if dom:
                    visible_webapp_domains.add(dom)

        low_sec, freeze_sec = self.policy.timers_for_mode(self.mode)

        # 3. Update OS AppEntries
        seen_app_keys: set[str] = set()
        for root_pid, fam in family_by_root.items():
            wins = family_windows.get(root_pid, [])
            key, display_name, kind = _canonical_app_key(fam, wins)
            seen_app_keys.add(key)

            vis_mons: list[str] = []
            for win in wins:
                if win.hidden:
                    continue
                if win.pinned:
                    for m in monitors:
                        if m.name not in vis_mons:
                            vis_mons.append(m.name)
                elif win.workspace_id in ws_to_monitors:
                    for mname in ws_to_monitors[win.workspace_id]:
                        if mname not in vis_mons:
                            vis_mons.append(mname)

            prev = self.apps.get(key)
            if prev is None:
                entry = AppEntry(
                    key=key,
                    display_name=display_name,
                    root_pid=root_pid,
                    kind=kind,
                    family=fam,
                )
                self.apps[key] = entry
            else:
                entry = prev
                entry.root_pid = root_pid
                entry.family = fam
                entry.display_name = display_name
                entry.kind = kind

            entry.window_classes = {
                w.window_class or w.initial_class
                for w in wins
                if (w.window_class or w.initial_class)
            }
            entry.visible_monitors = vis_mons
            entry.exempt_reason = self._app_exempt_reason(entry, media_pids)

            # If Chromium companion is active and manages per-URL tabs, never OS-freeze
            # the shared Chromium process while any tab/domain is exempt or visible.
            skip_os_for_shared_chromium = (
                fam.is_chromium and self.chromium_connected and bool(chromium_tabs)
            )

            desired_applied = "normal"
            if self.mode == "off" or entry.exempt_reason is not None or vis_mons or skip_os_for_shared_chromium:
                entry.hidden_since = None
                entry.stage = "visible" if vis_mons else "hidden"
                desired_applied = "normal"
            else:
                if entry.hidden_since is None:
                    entry.hidden_since = now
                elapsed = max(0.0, now - entry.hidden_since)
                if freeze_sec is not None and elapsed >= freeze_sec:
                    entry.stage = "frozen"
                    desired_applied = "frozen"
                elif low_sec is not None and elapsed >= low_sec:
                    entry.stage = "low_util"
                    desired_applied = "low_util"
                else:
                    entry.stage = "hidden"
                    desired_applied = "normal"

            if desired_applied != entry.applied_stage:
                actions.os_actions.append((key, fam, desired_applied))
                entry.applied_stage = desired_applied

        # Remove apps that closed completely
        for gone in list(self.apps.keys()):
            if gone not in seen_app_keys:
                del self.apps[gone]

        # 4. Update Chromium Per-URL WebAppEntries (when companion reports tabs)
        if chromium_tabs is not None:
            tabs_by_domain: dict[str, list[ChromiumTabInfo]] = {}
            for tab in chromium_tabs:
                dom = normalize_domain(tab.domain or tab.url)
                if not dom:
                    continue
                tabs_by_domain.setdefault(dom, []).append(tab)

            seen_domains: set[str] = set()
            for dom, tabs in tabs_by_domain.items():
                seen_domains.add(dom)
                audible = any(t.audible for t in tabs)
                # A domain is visible if its dedicated --app window is visible on any monitor,
                # OR if a regular Chromium window is visible and this domain has an active tab in it.
                is_visible = dom in visible_webapp_domains or (
                    any_chromium_window_visible and any(t.active for t in tabs)
                )

                prev_web = self.webapps.get(dom)
                if prev_web is None:
                    wentry = WebAppEntry(domain=dom, display_name=dom)
                    self.webapps[dom] = wentry
                else:
                    wentry = prev_web

                wentry.tab_ids = [t.tab_id for t in tabs]
                wentry.audible = audible
                wentry.visible = is_visible
                wentry.exempt_reason = self._url_exempt_reason(dom, audible)

                desired_web_action = "normal"
                if self.mode == "off" or wentry.exempt_reason is not None or is_visible:
                    wentry.hidden_since = None
                    wentry.stage = "visible" if is_visible else "hidden"
                    desired_web_action = "normal"
                else:
                    if wentry.hidden_since is None:
                        wentry.hidden_since = now
                    elapsed = max(0.0, now - wentry.hidden_since)
                    if freeze_sec is not None and elapsed >= freeze_sec:
                        wentry.stage = "frozen"
                        desired_web_action = self.policy.chromium_freeze_action
                    elif low_sec is not None and elapsed >= low_sec:
                        wentry.stage = "low_util"
                        desired_web_action = self.policy.chromium_low_util_action
                    else:
                        wentry.stage = "hidden"
                        desired_web_action = "normal"

                if desired_web_action == "none":
                    desired_web_action = "normal"

                if desired_web_action != wentry.applied_action:
                    cmd = "unfreeze" if desired_web_action == "normal" else desired_web_action
                    for tid in wentry.tab_ids:
                        actions.chromium_actions.append((tid, cmd))
                    wentry.applied_action = desired_web_action

            for gone_dom in list(self.webapps.keys()):
                if gone_dom not in seen_domains:
                    del self.webapps[gone_dom]

        return actions

    def next_deadline(self, now: float) -> float | None:
        """Return seconds until the next Stage 1 or Stage 2 transition, or None."""
        if self.mode == "off":
            return None
        low_sec, freeze_sec = self.policy.timers_for_mode(self.mode)
        soonest: float | None = None

        def consider(hidden_since: float | None, stage: str, exempt: str | None) -> None:
            nonlocal soonest
            if hidden_since is None or exempt is not None:
                return
            elapsed = max(0.0, now - hidden_since)
            if stage == "hidden" and low_sec is not None:
                rem = max(0.0, low_sec - elapsed)
                soonest = rem if soonest is None else min(soonest, rem)
            elif stage in ("hidden", "low_util") and freeze_sec is not None:
                rem = max(0.0, freeze_sec - elapsed)
                soonest = rem if soonest is None else min(soonest, rem)

        for entry in self.apps.values():
            consider(entry.hidden_since, entry.stage, entry.exempt_reason)
        for wentry in self.webapps.values():
            consider(wentry.hidden_since, wentry.stage, wentry.exempt_reason)
        return soonest

    def snapshot_ui(self, now: float) -> dict[str, Any]:
        """Serialize live state for the Omarchy top-bar Widget.qml popout card."""
        low_sec, freeze_sec = self.policy.timers_for_mode(self.mode)

        def fmt_entry(entry: AppEntry) -> dict[str, Any]:
            hidden_secs = (
                int(max(0.0, now - entry.hidden_since))
                if entry.hidden_since is not None
                else 0
            )
            pinned = matches_any(
                self.policy.pinned_apps,
                set(entry.family.names) | {c.lower() for c in entry.window_classes} | {entry.key},
            )
            session_exempt = entry.key in self.session_exempt_apps
            return {
                "key": entry.key,
                "name": entry.display_name,
                "kind": entry.kind,
                "stage": entry.stage,
                "exempt": entry.exempt_reason is not None,
                "exemptReason": entry.exempt_reason or "",
                "sessionExempt": session_exempt,
                "pinned": pinned,
                "visibleMonitors": entry.visible_monitors,
                "hiddenSeconds": hidden_secs,
                "hasScope": bool(entry.family.scope_unit),
            }

        def fmt_web(wentry: WebAppEntry) -> dict[str, Any]:
            hidden_secs = (
                int(max(0.0, now - wentry.hidden_since))
                if wentry.hidden_since is not None
                else 0
            )
            pinned = domain_matches(self.policy.pinned_urls, wentry.domain)
            session_exempt = wentry.domain in self.session_exempt_urls
            return {
                "domain": wentry.domain,
                "name": wentry.display_name,
                "tabCount": len(wentry.tab_ids),
                "stage": wentry.stage,
                "exempt": wentry.exempt_reason is not None,
                "exemptReason": wentry.exempt_reason or "",
                "sessionExempt": session_exempt,
                "pinned": pinned,
                "audible": wentry.audible,
                "hiddenSeconds": hidden_secs,
            }

        apps_list = sorted(
            (fmt_entry(e) for e in self.apps.values()),
            key=lambda x: (
                0 if x["stage"] in ("low_util", "frozen") else 1 if x["exempt"] else 2,
                x["name"].lower(),
            ),
        )
        urls_list = sorted(
            (fmt_web(w) for w in self.webapps.values()),
            key=lambda x: (
                0 if x["stage"] in ("low_util", "frozen") else 1 if x["exempt"] else 2,
                x["domain"],
            ),
        )

        throttled_count = sum(
            1 for a in apps_list if a["stage"] == "low_util"
        ) + sum(1 for u in urls_list if u["stage"] == "low_util")
        frozen_count = sum(
            1 for a in apps_list if a["stage"] == "frozen"
        ) + sum(1 for u in urls_list if u["stage"] == "frozen")

        return {
            "mode": self.mode,
            "mediaExempt": self.policy.media_exempt,
            "chromiumConnected": self.chromium_connected,
            "monitors": [m.name for m in self._last_monitors],
            "throttledCount": throttled_count,
            "frozenCount": frozen_count,
            "timers": {
                "lowUtilMinutes": None if low_sec is None else round(low_sec / 60.0, 1),
                "freezeMinutes": None if freeze_sec is None else round(freeze_sec / 60.0, 1),
            },
            "apps": apps_list,
            "urls": urls_list,
        }
