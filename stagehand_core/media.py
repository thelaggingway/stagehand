"""Live media & active audio/microphone detection via PipeWire and MPRIS."""

from __future__ import annotations

import json
import shutil
import subprocess


def pipewire_active_pids(timeout: float = 2.0) -> set[int]:
    """Return PIDs with an active (running) PipeWire audio output or input stream.

    Covers browser calls (Meet/Zoom), Discord voice, WebAudio, and media players
    even when they do not expose an MPRIS interface.
    """
    if not shutil.which("pw-dump"):
        return set()
    try:
        proc = subprocess.run(
            ["pw-dump"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return set()
        nodes = json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return set()

    active: set[int] = set()
    for obj in nodes:
        if not isinstance(obj, dict):
            continue
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info") or {}
        if str(info.get("state", "")).lower() != "running":
            continue
        props = info.get("props") or {}
        media_class = str(props.get("media.class", ""))
        if not (
            media_class.startswith("Stream/Output/Audio")
            or media_class.startswith("Stream/Input/Audio")
        ):
            continue
        raw_pid = props.get("application.process.id")
        try:
            pid = int(raw_pid)
            if pid > 0:
                active.add(pid)
        except (TypeError, ValueError):
            continue
    return active


def mpris_playing_pids(timeout: float = 2.0) -> set[int]:
    """Return PIDs owning an MPRIS player whose PlaybackStatus is 'Playing'."""
    try:
        import dbus  # type: ignore
    except ImportError:
        return set()

    playing: set[int] = set()
    try:
        bus = dbus.SessionBus()
        daemon = dbus.Interface(
            bus.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus"),
            "org.freedesktop.DBus",
        )
        prefix = "org.mpris.MediaPlayer2."
        for name in bus.list_names():
            if not str(name).startswith(prefix):
                continue
            try:
                owner = bus.get_name_owner(name)
                obj = bus.get_object(owner, "/org/mpris/MediaPlayer2", introspect=False)
                status = obj.Get(
                    "org.mpris.MediaPlayer2.Player",
                    "PlaybackStatus",
                    dbus_interface="org.freedesktop.DBus.Properties",
                    timeout=timeout,
                )
                if str(status) == "Playing":
                    pid = int(daemon.GetConnectionUnixProcessID(owner, timeout=timeout))
                    if pid > 0:
                        playing.add(pid)
            except Exception:
                continue
    except Exception:
        return set()
    return playing


def active_media_pids() -> set[int]:
    """Combined set of PIDs with active MPRIS playback or running PipeWire audio/mic."""
    return pipewire_active_pids() | mpris_playing_pids()
