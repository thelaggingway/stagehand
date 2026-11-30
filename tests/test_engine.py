"""Unit tests for Stagehand multi-monitor visibility, two-stage timers, and Chromium per-URL engine."""

from pathlib import Path
import tempfile
import unittest

from stagehand_core.config import Policy, load_policy, normalize_domain, save_policy
from stagehand_core.engine import (
    ChromiumTabInfo,
    MonitorInfo,
    StagehandEngine,
    WindowInfo,
)
from stagehand_core.process_tree import (
    ProcInfo,
    ProcessFamily,
    build_children_map,
    resolve_family_for_pid,
)


def make_family(
    root_pid: int,
    name: str,
    *,
    appimage: str = "",
    scope: str = "",
    is_chromium: bool = False,
    extra_pids: list[int] | None = None,
) -> ProcessFamily:
    pids = [root_pid] + (extra_pids or [])
    names = {name}
    if appimage:
        names.add(appimage)
        names.add(appimage.removesuffix(".AppImage"))
    return ProcessFamily(
        root_pid=root_pid,
        root_name=name,
        pids=pids,
        started_by_pid={p: 100 for p in pids},
        names=names,
        appimage_name=appimage,
        scope_unit=scope,
        is_chromium=is_chromium,
    )


class TestStagehandEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.monitors = [
            MonitorInfo(name="DP-1", active_workspace_id=1),
            MonitorInfo(name="DP-2", active_workspace_id=2),
            MonitorInfo(name="HDMI-A-1", active_workspace_id=3),
        ]

    def test_three_monitor_visibility_and_two_stage_auto_timers(self) -> None:
        policy = Policy(auto_low_util_minutes=10, auto_freeze_minutes=15)
        engine = StagehandEngine(policy=policy, mode="auto")

        fam_visible = make_family(101, "antigravity", scope="app-antigravity.scope")
        fam_hidden = make_family(202, "obsidian", appimage="Obsidian.AppImage")
        fam_term = make_family(303, "ghostty")

        windows = [
            WindowInfo("0x1", 101, 2, True, False, False, "Antigravity"),  # visible on DP-2
            WindowInfo("0x2", 202, 7, True, False, False, "obsidian"),     # hidden workspace 7
            WindowInfo("0x3", 303, 8, True, False, False, "com.mitchellh.ghostty"),  # hidden terminal
        ]
        fams = {101: fam_visible, 202: fam_hidden, 303: fam_term}

        # t=0: obsidian starts hidden countdown; antigravity visible; ghostty exempt as terminal
        act0 = engine.update(self.monitors, windows, fams, None, set(), now=0.0)
        self.assertEqual(act0.os_actions, [])
        self.assertEqual(engine.apps["antigravity"].stage, "visible")
        self.assertEqual(engine.apps["obsidian.appimage"].stage, "hidden")
        self.assertEqual(engine.apps["com.mitchellh.ghostty"].exempt_reason, "terminal")

        # t=9m59s: still hidden, not yet throttled
        act1 = engine.update(self.monitors, windows, fams, None, set(), now=599.0)
        self.assertEqual(act1.os_actions, [])

        # t=10m: Stage 1 Low-Util fires for Obsidian AppImage only
        act2 = engine.update(self.monitors, windows, fams, None, set(), now=600.0)
        self.assertEqual(len(act2.os_actions), 1)
        self.assertEqual(act2.os_actions[0][0], "obsidian.appimage")
        self.assertEqual(act2.os_actions[0][2], "low_util")
        self.assertEqual(engine.apps["obsidian.appimage"].stage, "low_util")

        # t=15m: Stage 2 Deep Freeze fires for Obsidian AppImage
        act3 = engine.update(self.monitors, windows, fams, None, set(), now=900.0)
        self.assertEqual(len(act3.os_actions), 1)
        self.assertEqual(act3.os_actions[0][2], "frozen")
        self.assertEqual(engine.apps["obsidian.appimage"].stage, "frozen")

        # Switch monitor DP-3 to workspace 7 -> Obsidian immediately resumes to normal
        monitors_switched = [
            MonitorInfo(name="DP-1", active_workspace_id=1),
            MonitorInfo(name="DP-2", active_workspace_id=2),
            MonitorInfo(name="HDMI-A-1", active_workspace_id=7),
        ]
        act4 = engine.update(monitors_switched, windows, fams, None, set(), now=901.0)
        self.assertEqual(len(act4.os_actions), 1)
        self.assertEqual(act4.os_actions[0][2], "normal")
        self.assertEqual(engine.apps["obsidian.appimage"].stage, "visible")

    def test_multi_window_shared_family_stays_active_if_any_window_visible(self) -> None:
        policy = Policy(auto_low_util_minutes=1, auto_freeze_minutes=2)
        engine = StagehandEngine(policy=policy, mode="auto")
        fam_code = make_family(400, "code")

        # One window on visible ws 1, another on hidden ws 9
        windows = [
            WindowInfo("0x1", 400, 1, True, False, False, "Code"),
            WindowInfo("0x2", 400, 9, True, False, False, "Code"),
        ]
        act = engine.update(self.monitors, windows, {400: fam_code}, None, set(), now=0.0)
        self.assertEqual(act.os_actions, [])
        act2 = engine.update(self.monitors, windows, {400: fam_code}, None, set(), now=1000.0)
        self.assertEqual(act2.os_actions, [])
        self.assertEqual(engine.apps["code"].stage, "visible")

    def test_customizable_gaming_mode_timers(self) -> None:
        policy = Policy(gaming_low_util_minutes=5, gaming_freeze_minutes=12)
        engine = StagehandEngine(policy=policy, mode="gaming")
        fam = make_family(500, "slack")
        windows = [WindowInfo("0x1", 500, 9, True, False, False, "Slack")]

        engine.update(self.monitors, windows, {500: fam}, None, set(), now=0.0)
        # At 5 min -> low_util
        act_low = engine.update(self.monitors, windows, {500: fam}, None, set(), now=300.0)
        self.assertEqual(act_low.os_actions[0][2], "low_util")
        # At 12 min -> frozen
        act_frz = engine.update(self.monitors, windows, {500: fam}, None, set(), now=720.0)
        self.assertEqual(act_frz.os_actions[0][2], "frozen")

    def test_session_exempt_and_pin_exempt_resume_immediately(self) -> None:
        policy = Policy(auto_low_util_minutes=1, auto_freeze_minutes=2)
        engine = StagehandEngine(policy=policy, mode="auto")
        fam = make_family(600, "paradev")
        windows = [WindowInfo("0x1", 600, 9, True, False, False, "Paradev")]

        engine.update(self.monitors, windows, {600: fam}, None, set(), now=0.0)
        act_frz = engine.update(self.monitors, windows, {600: fam}, None, set(), now=120.0)
        self.assertEqual(act_frz.os_actions[0][2], "frozen")

        # User clicks Exempt in top bar -> resumes immediately
        self.assertTrue(engine.toggle_session_exempt("app", "paradev"))
        act_res = engine.update(self.monitors, windows, {600: fam}, None, set(), now=121.0)
        self.assertEqual(act_res.os_actions[0][2], "normal")
        self.assertEqual(engine.apps["paradev"].exempt_reason, "session")

        # User clicks Pin -> persists in policy.pinned_apps
        self.assertTrue(engine.toggle_pin_exempt("app", "paradev"))
        self.assertIn("paradev", policy.pinned_apps)

    def test_chromium_per_url_selective_freeze_and_exemptions(self) -> None:
        policy = Policy(
            auto_low_util_minutes=10,
            auto_freeze_minutes=15,
            pinned_urls=["gemini.google.com"],
        )
        engine = StagehandEngine(policy=policy, mode="auto")
        engine.chromium_connected = True

        fam_chrome = make_family(700, "chromium", is_chromium=True)
        # Chromium --app=youtube on hidden ws 5 (playing audio!), gemini pinned exempt, news hidden
        windows = [
            WindowInfo("0x1", 700, 5, True, False, False, "chrome-youtube.com__-Default"),
            WindowInfo("0x2", 700, 6, True, False, False, "chrome-gemini.google.com__-Default"),
            WindowInfo("0x3", 700, 7, True, False, False, "chrome-heavynews.example__-Default"),
        ]
        tabs = [
            ChromiumTabInfo(1, 10, "https://www.youtube.com/watch?v=123", "youtube.com", audible=True, active=True),
            ChromiumTabInfo(2, 11, "https://gemini.google.com/app", "gemini.google.com", audible=False, active=True),
            ChromiumTabInfo(3, 12, "https://heavynews.example/live", "heavynews.example", audible=False, active=True),
        ]

        engine.update(self.monitors, windows, {700: fam_chrome}, tabs, set(), now=0.0)
        # At 10 min: ONLY heavynews.example gets frozen; youtube (media) & gemini (pinned) stay untouched;
        # shared Chromium OS process is NOT OS-frozen!
        act10 = engine.update(self.monitors, windows, {700: fam_chrome}, tabs, set(), now=600.0)
        self.assertEqual(act10.os_actions, [])
        self.assertEqual(act10.chromium_actions, [(3, "freeze")])
        self.assertEqual(engine.webapps["youtube.com"].exempt_reason, "media")
        self.assertEqual(engine.webapps["gemini.google.com"].exempt_reason, "pinned")

        # At 15 min: heavynews.example upgrades to discard
        act15 = engine.update(self.monitors, windows, {700: fam_chrome}, tabs, set(), now=900.0)
        self.assertEqual(act15.chromium_actions, [(3, "discard")])

        # User clicks session-exempt on heavynews.example -> unfreeze command sent
        engine.toggle_session_exempt("url", "heavynews.example")
        act_un = engine.update(self.monitors, windows, {700: fam_chrome}, tabs, set(), now=901.0)
        self.assertEqual(act_un.chromium_actions, [(3, "unfreeze")])

    def test_config_roundtrip_and_domain_normalization(self) -> None:
        self.assertEqual(normalize_domain("https://www.YouTube.com/watch?v=1"), "youtube.com")
        self.assertEqual(normalize_domain("gemini.google.com:443/app"), "gemini.google.com")

        policy = Policy(
            auto_low_util_minutes=10,
            auto_freeze_minutes=15,
            gaming_low_util_minutes=5,
            gaming_freeze_minutes=12,
            pinned_apps=["antigravity", "paradev"],
            pinned_urls=["youtube.com", "gemini.google.com"],
        )
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "stagehand.toml"
            save_policy(policy, cfg)
            reloaded = load_policy(cfg)
            self.assertEqual(reloaded.auto_low_util_minutes, 10.0)
            self.assertEqual(reloaded.auto_freeze_minutes, 15.0)
            self.assertEqual(reloaded.gaming_low_util_minutes, 5.0)
            self.assertEqual(reloaded.gaming_freeze_minutes, 12.0)
            self.assertEqual(reloaded.pinned_apps, ["antigravity", "paradev"])
            self.assertEqual(reloaded.pinned_urls, ["youtube.com", "gemini.google.com"])

    def test_gui_app_launched_from_shell_does_not_merge_into_shell_or_terminal(self) -> None:
        procs = {
            10: ProcInfo(10, 1, 1, "/usr/bin/ghostty", ("ghostty",)),
            20: ProcInfo(20, 10, 2, "/usr/bin/bash", ("-bash",)),
            30: ProcInfo(30, 20, 3, "/usr/bin/chromium", ("chromium",)),
            31: ProcInfo(31, 30, 4, "/usr/bin/chromium", ("chromium", "--type=renderer")),
        }
        children = build_children_map(procs)
        fam_chrome = resolve_family_for_pid(30, procs, children, protected_pids=set())
        fam_term = resolve_family_for_pid(10, procs, children, protected_pids=set())
        self.assertIsNotNone(fam_chrome)
        self.assertIsNotNone(fam_term)
        assert fam_chrome is not None and fam_term is not None
        self.assertEqual(fam_chrome.root_pid, 30)
        self.assertEqual(sorted(fam_chrome.pids), [30, 31])
        self.assertEqual(fam_term.root_pid, 10)


if __name__ == "__main__":
    unittest.main()
