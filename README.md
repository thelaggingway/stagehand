# Stagehand

**Multi-monitor visibility-aware app and Chromium web-app resource manager for Omarchy and Hyprland.**

Everything visible on **any** of your active monitors (or open special workspaces / pinned windows) runs at 100% speed. Everything else automatically steps down through two customizable stages after leaving your visible screens:

1. **Stage 1 — Low-Utilization Mode** (default: **10 min** in Auto, **5 min** in Gaming): caps CPU and I/O via Linux **cgroup v2** (`CPUQuota` / `CPUWeight` / `IOWeight`) + `SCHED_IDLE` / `ionice` fallback, and freezes hidden Chromium tabs by URL. WebSockets, clipboard, Wayland pings (no Hyprland ANR popups), and notifications stay alive with **< 1 ms** resume.
2. **Stage 2 — Deep Freeze** (default: **off** in Auto to avoid Hyprland ANR dialogs; **12 min** in Gaming, or configurable in TOML): atomically freezes eligible hidden app families via `cgroup.freeze` (or pidfd-verified `SIGSTOP` fallback).

Click the **Stagehand** icon in Omarchy's top bar at any time to see every running GUI app, AppImage, and Chromium web app/domain — and **toggle exemptions live** (session-only by default, with a **★ Pin** button to persist to `~/.config/stagehand/stagehand.toml`).

---

## Features

- **Zero-polling Hyprland multi-monitor tracking:** Listens to Hyprland's `.socket2.sock` across all connected monitors. A multi-window app is only considered hidden when **zero** of its windows are visible on any screen.
- **All GUI apps managed by default; only terminals exempt:** Native apps, Electron apps, AppImages (matched via `$APPIMAGE` / `/tmp/.mount_*` + Hyprland class), and Chromium web apps are all managed unless exempted. Terminals (`ghostty`, `alacritty`, `kitty`, `foot`, `wezterm`, `herdr`, etc.) are exempt by default.
- **Live Media & Call protection:** Combines **MPRIS** (`Playing`) and **PipeWire** active audio/microphone streams (covers Google Meet, Zoom, Discord voice, WebAudio) — toggleable directly from the top-bar popout.
- **Chromium Per-URL Companion (v1):** Manage individual domains (`youtube.com`, `gemini.google.com`, etc.) inside a shared Chromium instance over Chrome Native Messaging (private Unix socket, zero open TCP ports).
- **Crash-safe systemd lifecycle:** Runs under `systemd-run --user` as `stagehand.service` with `ExecStopPost=stagehand resume-all`, so no app can ever stay throttled or frozen if the service stops or crashes.

---

## Install on Omarchy

### Local install (for testing before publishing)

```sh
omarchy plugin add /home/thelaggingway/Work/stagehand
omarchy plugin enable thelaggingway.stagehand
```

### Install from GitHub (once published)

```sh
omarchy plugin add https://github.com/thelaggingway/stagehand
omarchy plugin enable thelaggingway.stagehand
```

### Chromium Per-URL Companion Setup

1. Open `chrome://extensions` (or `brave://extensions` / `chromium://extensions`).
2. Enable **Developer mode** and click **Load unpacked**.
3. Select the `chromium-companion/` folder inside the Stagehand plugin directory.
4. Copy the generated Extension ID and register the Native Messaging host:

```sh
./stagehand install-chromium-host <YOUR_EXTENSION_ID>
```

5. Reload the extension — the Stagehand top-bar popout will switch to **Companion linked** and list your active Chromium domains with per-URL Exempt & Pin toggles.

---

## Configuration (`~/.config/stagehand/stagehand.toml`)

Right-click the bar icon or click **Edit TOML** in the popout to create/edit your personal config (never overwritten on plugin updates):

```toml
[timers]
auto_low_util_minutes = 10
auto_freeze_minutes = 15
gaming_low_util_minutes = 5     # Set to 0 for immediate low-util in Gaming mode
gaming_freeze_minutes = 12      # Set to 0 for immediate deep freeze in Gaming mode

[throttle]
cpu_quota_percent = 5
cpu_weight = 10
io_weight = 10
chromium_low_util_action = "freeze"
chromium_freeze_action = "discard"

[exemptions]
media_exempt = true
terminals = ["ghostty", "alacritty", "kitty", "foot", "wezterm", "herdr"]
pinned_apps = []
pinned_urls = []
```

---

## Hyprland Hotkeys (Optional)

Add to `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + ALT + S", "Stagehand: cycle mode", "omarchy-shell thelaggingway.stagehand cycle")
o.bind("SUPER + ALT + G", "Stagehand: gaming mode", "omarchy-shell thelaggingway.stagehand gaming")
```

---

## Verification

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
omarchy plugin validate .
```
