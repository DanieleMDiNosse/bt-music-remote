"""Tests for the resizable Winamp-style Tkinter GUI (theme, async backend, lock sharing, and Tk smoke tests)."""
from __future__ import annotations

import asyncio
import os
import subprocess
from time import monotonic
from types import SimpleNamespace

import pytest

from ytmusic_connect import tui
from ytmusic_connect.artwork import fallback_sleeve
from ytmusic_connect.browser import BrowserViewType
from ytmusic_connect.devices import Device
from ytmusic_connect.gui import app as gui_app
from ytmusic_connect.gui import controller as gui_ctrl
from ytmusic_connect.gui import theme as gui_theme
from ytmusic_connect.media import YTMUSIC_PACKAGE
from ytmusic_connect.playback import TrackInfo, _duration_seconds
from ytmusic_connect.session import Connection
from ytmusic_connect.takeout import TakeoutLibrary
from ytmusic_connect.ytmusic import MusicItem, MusicItemType, MusicSection


# ── Theme helpers unit tests ──────────────────────────────────


def test_compute_display_position_interpolates_and_clamps():
    track = TrackInfo(title="Track", artist="Artist", position_s=10.0, duration_s=100.0, speed=1.0)
    assert gui_theme.compute_display_position(None, 0.0, True, 50.0) == 0.0
    assert gui_theme.compute_display_position(track, 100.0, False, 120.0) == 10.0
    assert gui_theme.compute_display_position(track, 100.0, True, 115.0) == 25.0
    assert gui_theme.compute_display_position(track, 100.0, True, 400.0) == 100.0

    # When Android omits DURATION (duration_s == 0), effective duration override clamps cleanly.
    no_dur_track = TrackInfo(title="Track", artist="Artist", position_s=31.0, duration_s=0.0, speed=1.0)
    assert gui_theme.compute_display_position(no_dur_track, 100.0, True, 110.0, duration_s=176.0) == 41.0
    assert gui_theme.compute_display_position(no_dur_track, 100.0, True, 500.0, duration_s=176.0) == 176.0


def test_format_led_clock_elapsed_remaining_and_clamp():
    assert gui_theme.format_led_clock(65.0, 200.0, remaining=False) == (False, "01:05")
    assert gui_theme.format_led_clock(65.0, 200.0, remaining=True) == (True, "02:15")
    assert gui_theme.format_led_clock(42.0, 0.0, remaining=True) == (False, "00:42")
    assert gui_theme.format_led_clock(99999.0, 99999.0, remaining=False) == (False, "99:39")


def test_format_total_duration():
    assert gui_theme.format_total_duration([], _duration_seconds) == "0:00"
    assert gui_theme.format_total_duration(["3:20", "4:15", None], _duration_seconds) == "7:35"
    assert gui_theme.format_total_duration(["40:00", "25:05"], _duration_seconds) == "1:05:05"


def test_font_size_defaults_clamp_and_persistence(tmp_path):
    assert gui_theme.DEFAULT_FONT_SIZE == 18
    assert gui_theme.clamp_font_size(2) == gui_theme.MIN_FONT_SIZE
    assert gui_theme.clamp_font_size(99) == gui_theme.MAX_FONT_SIZE
    prefs = tmp_path / "gui.json"
    assert gui_theme.load_gui_font_size(prefs) == 18
    gui_theme.save_gui_font_size(22, prefs)
    assert gui_theme.load_gui_font_size(prefs) == 22
    prefs.write_text("not-json", encoding="utf-8")
    assert gui_theme.load_gui_font_size(prefs) == 18


def test_parse_media_volume():
    assert gui_ctrl.parse_media_volume("volume is 9 in range [0..15]") == (9, 15)
    assert gui_ctrl.parse_media_volume("volume is 20 in range [0..15]") == (15, 15)
    assert gui_ctrl.parse_media_volume("volume is 0 in range [0..0]") is None
    assert gui_ctrl.parse_media_volume("unexpected output") is None


# ── GuiBackend headless async tests ───────────────────────────


def _async_return(value):
    async def _fn(*_args, **_kwargs):
        return value

    return _fn


def _fake_ytmusic_service(**overrides):
    defaults = {
        "search": _async_return([]),
        "home": _async_return([]),
        "album": _async_return([]),
        "artist": _async_return([]),
        "playlist": _async_return([]),
        "library_albums": _async_return([]),
        "song_metadata_sync": lambda vid: None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_gui_backend_device_scan_connect_and_alias_persistence(monkeypatch, tmp_path):
    dev = Device("192.0.2.10:37123", "device", "192.0.2.10", "adb:PHONE123")
    monkeypatch.setattr(gui_ctrl, "adb_devices", lambda c: [dev])
    monkeypatch.setattr(gui_ctrl, "discover_mdns", lambda c, **kw: [])
    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))

    def fake_run(self, args, expect_zero=True):
        if args[:2] == ["shell", "dumpsys"]:
            return (
                f"package={YTMUSIC_PACKAGE}\n"
                "TITLE=Midnight Signal\nARTIST=Analog Drift\nDURATION=210000\n"
                "PlaybackState {state=3, position=30000, speed=1.0, updated=100000}\n"
                "YTMUSIC_CONNECT_UPTIME=102.0 0.0\n"
            )
        if "volume" in args:
            return "volume is 10 in range [0..15]"
        return ""

    monkeypatch.setattr(gui_ctrl.AdbClient, "run", fake_run)

    aliases_path = tmp_path / "aliases.json"
    snapshots: list[gui_ctrl.GuiSnapshot] = []
    backend = gui_ctrl.GuiBackend(
        ytmusic_service=_fake_ytmusic_service(),
        takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
        device_aliases_path=aliases_path,
        adb_path_fn=lambda: "/bin/false",
        on_change=snapshots.append,
    )

    async def run():
        await backend.scan_devices(scan_lan=True)
        snap = backend.snapshot()
        assert len(snap.devices) == 1
        assert snap.devices[0].connectable

        assert await backend.connect_device(dev.serial, dev)
        snap = backend.snapshot()
        assert snap.connection is Connection.ONLINE
        assert snap.track is not None
        assert snap.track.title == "Midnight Signal"
        assert snap.track.is_playing
        assert snap.volume_level == 10
        assert snap.volume_max == 15

        assert await backend.save_device_alias("Living Room Phone")
        assert backend.snapshot().device_alias == "Living Room Phone"
        assert "Living Room Phone" in backend.snapshot().device_display

        await backend.disconnect_device()
        assert backend.snapshot().connection is Connection.DETACHED
        await backend.shutdown()

    asyncio.run(run())
    assert snapshots[-1].revision > 0


def test_gui_backend_queue_persistence_reorder_play_and_handoff(monkeypatch, tmp_path):
    first = MusicItem(MusicItemType.SONG, "Track One", "Artist A", video_id="firstVideo1", duration="3:00")
    second = MusicItem(MusicItemType.SONG, "Track Two", "Artist B", video_id="secondVideo", duration="4:00")
    third = MusicItem(MusicItemType.SONG, "Track Three", "Artist C", video_id="thirdVideo3", duration="2:30")

    dev = Device("192.0.2.20:37001", "device", "192.0.2.20", "adb:QUEUEID")
    launches: list[str] = []
    media_keys: list[str] = []
    current_response = {"raw": ""}

    monkeypatch.setattr(gui_ctrl, "adb_devices", lambda c: [dev])
    monkeypatch.setattr(gui_ctrl, "discover_mdns", lambda c, **kw: [])
    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))

    def fake_open(client, video_id, **kwargs):
        launches.append(video_id)
        return f"opened {video_id}"

    monkeypatch.setattr(gui_ctrl, "media_open_youtube_music_track", fake_open)
    monkeypatch.setattr(gui_ctrl, "media_play_pause", lambda c: media_keys.append("play_pause") or "toggled")
    monkeypatch.setattr(gui_ctrl, "media_next_track", lambda c: media_keys.append("next") or "next")
    monkeypatch.setattr(gui_ctrl, "media_adjust_volume", lambda c, d, steps=1: media_keys.append(f"vol:{d}:{steps}") or "vol")

    def fake_run(self, args, expect_zero=True):
        if args[:2] == ["shell", "dumpsys"]:
            return current_response["raw"]
        if "volume" in args:
            return "volume is 5 in range [0..15]"
        return ""

    monkeypatch.setattr(gui_ctrl.AdbClient, "run", fake_run)

    async def run():
        backend = gui_ctrl.GuiBackend(
            ytmusic_service=_fake_ytmusic_service(),
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        assert await backend.connect_device(dev.serial, dev)
        assert await backend.add_item_to_queue(first)
        assert await backend.add_item_to_queue(second)
        assert await backend.add_item_to_queue(third)
        assert [i.video_id for i in backend.snapshot().pending_queue] == ["firstVideo1", "secondVideo", "thirdVideo3"]

        assert await backend.move_queue_item(2, 0)
        assert [i.video_id for i in backend.snapshot().pending_queue] == ["thirdVideo3", "firstVideo1", "secondVideo"]
        assert await backend.remove_queue_item(2)
        assert [i.video_id for i in backend.snapshot().pending_queue] == ["thirdVideo3", "firstVideo1"]

        # Play/Pause with no active media starts the head of the local queue.
        assert await backend.play_pause()
        assert launches == ["thirdVideo3"]
        assert media_keys == []
        assert backend.snapshot().active_queue_requested is True

        # Android reports Track Three playing -> clears request, arms handoff, persists remaining queue.
        current_response["raw"] = (
            f"package={YTMUSIC_PACKAGE}\n"
            "TITLE=Track Three\nARTIST=Artist C\nDURATION=150000\n"
            "PlaybackState {state=3, position=10000, speed=1.0, updated=50000}\n"
            "YTMUSIC_CONNECT_UPTIME=51.0 0.0\n"
        )
        await backend.refresh_status()
        snap = backend.snapshot()
        assert snap.active_queue_requested is False
        assert snap.queue_armed is True
        assert [i.video_id for i in snap.pending_queue] == ["firstVideo1"]

        # Volume slider maps fraction (0.8 of 15 = 12, from 5 -> +7 steps).
        assert await backend.set_volume_fraction(0.8)
        assert "vol:up:7" in media_keys

        # Stop command pauses Android playback and disarms queue handoff.
        assert await backend.stop_command()
        assert "play_pause" in media_keys
        assert backend.snapshot().queue_armed is False
        await backend.shutdown()

        # Reopening for the same device identity restores remaining persisted queue without autoplay.
        backend2 = gui_ctrl.GuiBackend(
            ytmusic_service=_fake_ytmusic_service(),
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        assert await backend2.connect_device(dev.serial, dev)
        assert [i.video_id for i in backend2.snapshot().pending_queue] == ["firstVideo1"]
        assert launches == ["thirdVideo3"]
        await backend2.shutdown()

    asyncio.run(run())


def test_gui_backend_play_queue_item_preserves_unconfirmed_request(monkeypatch, tmp_path):
    first = MusicItem(MusicItemType.SONG, "One", "A", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Two", "B", video_id="secondVideo")
    third = MusicItem(MusicItemType.SONG, "Three", "C", video_id="thirdVideo3")
    dev = Device("192.0.2.21:37001", "device", "192.0.2.21", "adb:PRESERVE")
    launches: list[str] = []

    monkeypatch.setattr(gui_ctrl, "adb_devices", lambda c: [dev])
    monkeypatch.setattr(gui_ctrl, "discover_mdns", lambda c, **kw: [])
    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))
    monkeypatch.setattr(gui_ctrl, "media_open_youtube_music_track", lambda c, vid, **kw: launches.append(vid) or "ok")
    monkeypatch.setattr(gui_ctrl.AdbClient, "run", lambda self, args, expect_zero=True: "")

    async def run():
        backend = gui_ctrl.GuiBackend(
            ytmusic_service=_fake_ytmusic_service(),
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        await backend.connect_device(dev.serial, dev)
        for item in (first, second, third):
            await backend.add_item_to_queue(item)
        await backend.next_track()
        assert backend.playback_queue.requested == first
        assert [i.video_id for i in backend.snapshot().pending_queue] == ["secondVideo", "thirdVideo3"]

        assert await backend.play_queue_item(1)
        assert launches == ["firstVideo1", "thirdVideo3"]
        assert backend.playback_queue.requested == third
        assert [i.video_id for i in backend.snapshot().pending_queue] == ["firstVideo1", "secondVideo"]
        await backend.shutdown()

    asyncio.run(run())


def test_gui_backend_search_home_collection_and_pairing_safety(monkeypatch, tmp_path):
    song = MusicItem(MusicItemType.SONG, "Sunset Drive", "Synthwave", video_id="sunsetDrv11", duration="3:45")
    album = MusicItem(MusicItemType.ALBUM, "Night EP", "Synthwave", browse_id="MPREb_test")
    album_track_2 = MusicItem(MusicItemType.SONG, "Neon Rain", "Synthwave", video_id="neonRain222", duration="4:10")
    dev = Device("192.0.2.30:37002", "device", "192.0.2.30", "adb:BROWSE")
    launches: list[str] = []

    service = _fake_ytmusic_service(
        search=_async_return([song, album]),
        home=_async_return([MusicSection("Quick picks", [song])]),
        album=_async_return([song, album_track_2]),
    )
    monkeypatch.setattr(gui_ctrl, "adb_devices", lambda c: [dev])
    monkeypatch.setattr(gui_ctrl, "discover_mdns", lambda c, **kw: [])
    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))
    monkeypatch.setattr(gui_ctrl, "media_open_youtube_music_track", lambda c, vid, **kw: launches.append(vid) or "ok")
    monkeypatch.setattr(gui_ctrl.AdbClient, "run", lambda self, args, expect_zero=True: "")

    paired_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(gui_ctrl.pairing, "pairing_endpoint", lambda adb: "192.0.2.30:41234")
    monkeypatch.setattr(gui_ctrl.pairing, "pair", lambda adb, ep, code: paired_calls.append((ep, code)))

    async def run():
        backend = gui_ctrl.GuiBackend(
            ytmusic_service=service,
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        await backend.scan_devices()
        await backend.connect_device(dev.serial, dev)

        await backend.search("sunset")
        snap = backend.snapshot()
        assert snap.browser_kind is BrowserViewType.SEARCH
        assert len(snap.browser_rows) == 2

        await backend.activate_browser_item(1)
        snap = backend.snapshot()
        assert snap.browser_kind is BrowserViewType.ALBUM
        assert snap.browser_has_collection_actions
        assert await backend.play_collection()
        assert launches == ["sunsetDrv11"]
        assert [i.video_id for i in backend.snapshot().pending_queue] == ["neonRain222"]

        assert await backend.go_back()
        assert backend.snapshot().browser_kind is BrowserViewType.SEARCH

        await backend.open_home()
        assert backend.snapshot().browser_kind is BrowserViewType.HOME

        ok, msg = await backend.pair_device("192.0.2.30:37002", "123456")
        assert not ok
        assert "connection port" in msg.lower()

        addr, _ = await backend.find_pairing_endpoint()
        assert addr == "192.0.2.30:41234"
        ok, _ = await backend.pair_device("192.0.2.30:41234", "123456")
        assert ok
        assert paired_calls == [("192.0.2.30:41234", "123456")]
        await backend.shutdown()

    asyncio.run(run())


def test_gui_backend_connection_loss_triggers_offline_on_auth_failure(monkeypatch, tmp_path):
    dev = Device("192.0.2.40:37003", "device", "192.0.2.40", "adb:AUTH")
    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))

    fail_now = {"auth": False}

    def fake_run(self, args, expect_zero=True):
        if fail_now["auth"]:
            raise subprocess.CalledProcessError(1, args, stderr="device unauthorized")
        return ""

    monkeypatch.setattr(gui_ctrl.AdbClient, "run", fake_run)

    async def run():
        backend = gui_ctrl.GuiBackend(
            ytmusic_service=_fake_ytmusic_service(),
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        await backend.connect_device(dev.serial, dev)
        fail_now["auth"] = True
        await backend.refresh_status()
        snap = backend.snapshot()
        assert snap.connection is Connection.OFFLINE
        assert "authentication" in snap.status_message.lower()
        await backend.shutdown()

    asyncio.run(run())


def test_gui_backend_volume_never_double_counts_android_reading(monkeypatch, tmp_path):
    dev = Device("192.0.2.50:37005", "device", "192.0.2.50", "adb:VOL")
    android_volume = {"level": 5, "max": 15}

    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))

    def fake_adjust(client, direction, steps=1):
        delta = steps if direction == "up" else -steps
        android_volume["level"] = max(0, min(android_volume["max"], android_volume["level"] + delta))
        return f"adjusted {direction} {steps}"

    monkeypatch.setattr(gui_ctrl, "media_adjust_volume", fake_adjust)

    def fake_run(self, args, expect_zero=True):
        if "volume" in args:
            return f"volume is {android_volume['level']} in range [0..{android_volume['max']}]"
        return ""

    monkeypatch.setattr(gui_ctrl.AdbClient, "run", fake_run)

    async def run():
        backend = gui_ctrl.GuiBackend(
            ytmusic_service=_fake_ytmusic_service(),
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        await backend.connect_device(dev.serial, dev)
        assert backend.snapshot().volume_level == 5
        rev0 = backend.snapshot().volume_revision

        # Raise to 10/15 (steps=5): Android becomes 10, backend must report 10 (NOT 15!).
        assert await backend.set_volume_fraction(10 / 15)
        snap = backend.snapshot()
        assert snap.volume_level == 10
        assert snap.volume_revision > rev0

        # Lower by 2: Android becomes 8, backend must report 8 (NOT 6!).
        rev1 = snap.volume_revision
        assert await backend.adjust_volume("down", 2)
        snap = backend.snapshot()
        assert snap.volume_level == 8
        assert snap.volume_revision > rev1

        # Clicking the already-active volume still advances volume_revision so UI preview clears.
        rev2 = snap.volume_revision
        assert await backend.set_volume_fraction(8 / 15)
        assert backend.snapshot().volume_level == 8
        assert backend.snapshot().volume_revision > rev2
        await backend.shutdown()

    asyncio.run(run())


def test_gui_backend_resolves_catalogue_duration_and_cover_when_android_omits_duration(monkeypatch, tmp_path):
    from ytmusic_connect import artwork as art_mod
    from ytmusic_connect.ytmusic import YTMusicService

    song_with_dur = MusicItem(
        MusicItemType.SONG,
        "Lying from You",
        "Linkin Park",
        video_id="1V4AscLidWg",
        duration="2:56",
        thumbnail_url="https://yt3.googleusercontent.com/mock=w120-h120-s-l90-rj",
    )
    song_no_dur = MusicItem(
        MusicItemType.SONG,
        "Burn It Down",
        "Linkin Park",
        video_id="dxytyRy-O1k",
        duration=None,
        thumbnail_url="https://yt3.googleusercontent.com/mock2=w120-h120-s-l90-rj",
    )
    dev = Device("192.0.2.60:37006", "device", "192.0.2.60", "adb:DUR")
    current_raw = {"raw": ""}
    cover_calls: list[str] = []
    duration_calls: list[str] = []

    monkeypatch.setattr(gui_ctrl, "adb_connect", lambda c, h: dev)
    monkeypatch.setattr(gui_ctrl, "selected_transport", lambda sel, tr, c: dev)
    monkeypatch.setattr(gui_ctrl, "monitor_once", _async_return(None))
    monkeypatch.setattr(gui_ctrl, "media_open_youtube_music_track", lambda c, vid, **kw: "ok")
    monkeypatch.setattr(gui_ctrl.AdbClient, "run", lambda self, args, expect_zero=True: current_raw["raw"] if "dumpsys" in args else "")

    def fake_cover(item, *, size=art_mod.SIZE):
        cover_calls.append(item.video_id)
        return art_mod.Sleeve((("#44ee88",),))

    monkeypatch.setattr(art_mod, "load_track_cover", fake_cover)

    def fake_duration(vid: str) -> float:
        duration_calls.append(vid)
        return 230.0 if vid == "dxytyRy-O1k" else 0.0

    service = _fake_ytmusic_service(
        search=_async_return([song_with_dur, song_no_dur]),
        song_duration_sync=fake_duration,
    )

    async def run():
        backend = gui_ctrl.GuiBackend(
            ytmusic_service=service,
            takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
            device_aliases_path=tmp_path / "aliases.json",
            adb_path_fn=lambda: "/bin/false",
        )
        await backend.connect_device(dev.serial, dev)
        await backend.search("linkin park")

        # 1. Play song_with_dur while Android dumpsys omits DURATION (description-only metadata).
        current_raw["raw"] = (
            f"package={YTMUSIC_PACKAGE}\n"
            "metadata: size=4, description=Lying from You, Linkin Park, Meteora\n"
            "PlaybackState {state=3, position=31000, speed=1.0, updated=100000}\n"
            "YTMUSIC_CONNECT_UPTIME=101.0 0.0\n"
        )
        await backend.activate_browser_item(0)
        await asyncio.sleep(0.05)
        snap = backend.snapshot()
        assert snap.track is not None and snap.track.duration_s == 0.0
        assert snap.track_duration_s == 176.0
        assert snap.cover_key == ("cover", "1V4AscLidWg")
        assert cover_calls == ["1V4AscLidWg"]
        assert duration_calls == []  # Catalogue already supplied 2:56

        # 2. Play song_no_dur -> falls back to public song_duration_sync(video_id).
        current_raw["raw"] = (
            f"package={YTMUSIC_PACKAGE}\n"
            "metadata: size=4, description=Burn It Down, Linkin Park, Living Things\n"
            "PlaybackState {state=3, position=15000, speed=1.0, updated=200000}\n"
            "YTMUSIC_CONNECT_UPTIME=201.0 0.0\n"
        )
        await backend.activate_browser_item(1)
        await asyncio.sleep(0.05)
        snap = backend.snapshot()
        assert snap.track_duration_s == 230.0
        assert snap.cover_key == ("cover", "dxytyRy-O1k")
        assert duration_calls == ["dxytyRy-O1k"]

        # 3. Switching via phone/Prev back to previously browsed song_with_dur restores cover + duration locally.
        current_raw["raw"] = (
            f"package={YTMUSIC_PACKAGE}\n"
            "metadata: size=4, description=Lying from You, Linkin Park, Meteora\n"
            "PlaybackState {state=3, position=42000, speed=1.0, updated=300000}\n"
            "YTMUSIC_CONNECT_UPTIME=301.0 0.0\n"
        )
        await backend.refresh_status()
        await asyncio.sleep(0.05)
        snap = backend.snapshot()
        assert snap.track_duration_s == 176.0
        assert snap.cover_key == ("cover", "1V4AscLidWg")

        # 4. Same title by an unrelated artist must NOT borrow cover or duration.
        current_raw["raw"] = (
            f"package={YTMUSIC_PACKAGE}\n"
            "metadata: size=4, description=Lying from You, Completely Different Artist, Other\n"
            "PlaybackState {state=3, position=12000, speed=1.0, updated=400000}\n"
            "YTMUSIC_CONNECT_UPTIME=401.0 0.0\n"
        )
        await backend.refresh_status()
        await asyncio.sleep(0.05)
        snap = backend.snapshot()
        assert snap.track_duration_s == 0.0
        assert snap.cover_key[0] == "print"
        await backend.shutdown()

    asyncio.run(run())

    # Verify YTMusicService inherits album cover art onto album tracks and reads lengthSeconds.
    class FakeApi:
        def get_album(self, _browse_id):
            return {
                "thumbnails": [{"url": "https://yt3.googleusercontent.com/album=w544-h544-l90-rj"}],
                "tracks": [{"title": "Track A", "videoId": "abcdefghijk", "duration": "3:10"}],
            }

        def get_song(self, _video_id):
            return {"videoDetails": {"title": "Track A", "author": "Band", "lengthSeconds": "190"}}

    svc = YTMusicService(api=FakeApi())
    album_tracks = svc._album_sync("MPREb_test")
    assert album_tracks[0].thumbnail_url == "https://yt3.googleusercontent.com/album=w544-h544-l90-rj"
    assert svc.song_duration_sync("abcdefghijk") == 190.0


def test_gui_shares_controller_lock_with_tui(tmp_path):
    lock = tmp_path / "controller.lock"
    with tui._single_instance_lock(lock):
        with pytest.raises(tui.TuiAlreadyRunningError):
            gui_app.start(lock_path=lock)


def test_gui_cli_help(capsys):
    with pytest.raises(SystemExit) as exc:
        gui_app.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "Winamp-style" in out


# ── Tkinter UI smoke tests (run whenever a display is available) ─


def _can_create_tk() -> bool:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    import tkinter as tk

    try:
        root = tk.Tk()
        root.withdraw()
        root.destroy()
        return True
    except tk.TclError:
        return False


@pytest.mark.skipif(not _can_create_tk(), reason="No Tk display available in headless environment")
def test_winamp_tk_app_is_resizable_and_every_control_has_real_function(tmp_path):
    import tkinter as tk
    from ytmusic_connect.gui.panels import HelpDialog, PairDialog

    root = tk.Tk()
    root.withdraw()
    backend = gui_ctrl.GuiBackend(
        ytmusic_service=_fake_ytmusic_service(),
        takeout_library=TakeoutLibrary(tmp_path / "takeout.sqlite"),
        device_aliases_path=tmp_path / "aliases.json",
        adb_path_fn=lambda: "/bin/false",
    )
    prefs = tmp_path / "gui.json"
    app = gui_app.WinampGuiApp(backend=backend, root=root, prefs_path=prefs, start_backend=False)
    try:
        assert root.resizable() == (True, True)
        assert app.fonts.size == gui_theme.DEFAULT_FONT_SIZE == 18

        track = TrackInfo(
            title="Nightcall Radio",
            artist="Simulated Synth",
            position_s=74.0,
            duration_s=242.0,
            is_playing=True,
            package=YTMUSIC_PACKAGE,
        )
        song1 = MusicItem(MusicItemType.SONG, "Crystal Echoes", "Mock Band", video_id="crystal1234", duration="3:52")
        song2 = MusicItem(MusicItemType.SONG, "Starlight Tape", "Mock Band", video_id="starlgt5678", duration="4:18")
        album = MusicItem(MusicItemType.ALBUM, "Night EP", "Mock Band", browse_id="MPREb_mock")
        dev = Device("192.0.2.99:37123", "device", "192.0.2.99", "adb:SIM01")
        snap = gui_ctrl.GuiSnapshot(
            revision=1,
            connection=Connection.ONLINE,
            device=dev,
            device_display="Demo Phone (192.0.2.99:37123)",
            device_alias="Demo Phone",
            devices=(gui_ctrl.DeviceEntry(dev, "Demo Phone", "CONNECTED", dev.serial, True, True),),
            scanning_devices=False,
            device_status="Connected to Demo Phone",
            device_status_level="ok",
            track=track,
            clock_anchor=monotonic(),
            clock_moving=True,
            playback_state_text="Playing — reported by Android",
            playback_state_level="ok",
            status_message="Playing confirmed by Android.",
            status_level="ok",
            volume_level=11,
            volume_max=15,
            cover=fallback_sleeve(2),
            cover_key=("print", 2),
            theme_seed=12345,
            active_queue_item=MusicItem(MusicItemType.SONG, "Nightcall Radio", "Simulated Synth", video_id="nightcl0000", duration="4:02"),
            active_queue_requested=False,
            pending_queue=(song1, song2),
            queue_armed=True,
            queue_native_playlist=False,
            browser_kind=BrowserViewType.SEARCH,
            browser_title="Search: mock",
            browser_message="3 results",
            browser_can_back=True,
            browser_has_collection_actions=False,
            browser_rows=(
                gui_ctrl.BrowserRow(0, song1, section="Songs"),
                gui_ctrl.BrowserRow(1, song2),
                gui_ctrl.BrowserRow(2, album, section="Albums"),
            ),
            browser_selected_index=0,
            browser_loading=False,
            library_status="26 Dec 17:20",
            online_enabled=True,
            takeout_label="Takeout · Last sync 2026-12-26",
            takeout_available=True,
        )

        app._enqueue_snapshot(snap)
        app._tick()
        root.update()

        # Verify every deck hitbox maps either to a built-in handler or a real callback,
        # has a pure-ASCII hover tooltip, and only ONE clock/progress bar hitbox exists.
        builtin_hits = {"clock", "menu_btn", "titlebar", "volume_bar"}
        hitbox_names = {box.name for box in app.deck._hitboxes}
        assert hitbox_names
        assert sum(1 for box in app.deck._hitboxes if box.name == "clock") == 1
        for name in hitbox_names:
            assert name in builtin_hits or name in app.deck._callbacks, f"Unwired deck control: {name}"
            tip_text = app.deck.tooltip_text(name)
            assert tip_text and tip_text.isascii(), f"Missing or non-ASCII tooltip for deck control: {name}"

        # Verify hover tooltip lifecycle: schedules/shows cleanly, updates between controls, hides cleanly.
        tip = gui_theme.get_tooltip(app.deck, app.fonts)
        tip._delay_ms = 0
        play_box = next(b for b in app.deck._hitboxes if b.name == "play_pause")
        app.deck._on_motion(
            SimpleNamespace(x=(play_box.x1 + play_box.x2) / 2, y=(play_box.y1 + play_box.y2) / 2, x_root=200, y_root=200)
        )
        assert tip.visible and "Pause" in tip.current_text
        help_box = next(b for b in app.deck._hitboxes if b.name == "help")
        app.deck._on_motion(
            SimpleNamespace(x=(help_box.x1 + help_box.x2) / 2, y=(help_box.y1 + help_box.y2) / 2, x_root=320, y_root=200)
        )
        assert tip.visible and "shortcuts" in tip.current_text.lower()
        app.deck._on_leave(SimpleNamespace())
        assert not tip.visible
        assert app.playlist_panel._add_btn.bind("<Enter>")
        assert app.ml_panel._cat_open_btn.bind("<Enter>")

        # Verify unified progress bar time readout: known duration, remaining toggle, unknown duration, and idle.
        assert app.deck._progress_time_label(snap, 74.0, 242.0) == "1:14 / 4:02"
        app.deck.show_remaining = True
        assert app.deck._progress_time_label(snap, 74.0, 242.0) == "-2:48 / 4:02"
        app.deck.show_remaining = False
        assert app.deck._progress_time_label(snap, 31.0, 0.0) == "0:31 / --:--"
        idle_snap = gui_ctrl.GuiSnapshot(**{**snap.__dict__, "track": None, "track_duration_s": 0.0})
        assert app.deck._progress_time_label(idle_snap, 0.0, 0.0) == "--:-- / --:--"

        # Verify font scaling (10pt, 18pt default, 24pt) updates widgets, persists, and never overlaps controls.
        for font_sz in (10, 18, 24):
            app.set_font_size(font_sz)
            assert app.fonts.size == font_sz
            assert app.fonts.body.cget("size") == font_sz
            assert gui_theme.load_gui_font_size(prefs) == font_sz
            for width in (app.deck.min_width, app.deck.min_width + 240):
                app.deck._canvas_width = width
                app.deck.render(monotonic(), 0.033)
                assert any(box.x2 > width - 40 for box in app.deck._hitboxes)
                boxes = app.deck._hitboxes
                for i, a in enumerate(boxes):
                    for b in boxes[i + 1 :]:
                        overlaps = a.x1 < b.x2 and a.x2 > b.x1 and a.y1 < b.y2 and a.y2 > b.y1
                        assert not overlaps, f"Overlapping controls at font={font_sz}, width={width}: {a.name} vs {b.name}"
        app.set_font_size(gui_theme.DEFAULT_FONT_SIZE)

        # Verify PlaylistPanel dynamic button states (disabled when no pending row selected).
        assert app.playlist_panel.listbox.size() == 3
        assert str(app.playlist_panel._rem_btn.cget("state")) == "disabled"
        app.playlist_panel.listbox.selection_set(1)  # first pending row
        app.playlist_panel._sync_button_states()
        assert str(app.playlist_panel._rem_btn.cget("state")) == "normal"
        assert str(app.playlist_panel._up_btn.cget("state")) == "disabled"
        assert str(app.playlist_panel._dn_btn.cget("state")) == "normal"

        # Verify MediaLibraryPanel disables +Queue on non-playable Album rows and enables on Songs.
        app.ml_panel.cat_listbox.selection_set(1)  # song1 (index 0 is section header)
        app.ml_panel._sync_cat_buttons()
        assert str(app.ml_panel._cat_queue_btn.cget("state")) == "normal"
        app.ml_panel.cat_listbox.selection_clear(0, tk.END)
        app.ml_panel.cat_listbox.selection_set(4)  # album row
        app.ml_panel._sync_cat_buttons()
        assert str(app.ml_panel._cat_queue_btn.cget("state")) == "disabled"

        # Verify Devices alias field populated & enabled when connected.
        assert app.ml_panel.alias_entry.get() == "Demo Phone"
        assert str(app.ml_panel._disconnect_btn.cget("state")) == "normal"

        # Verify volume preview holds cleanly until volume_revision advances (no snap-back).
        app.deck._dragging_volume = False
        app.deck._volume_preview = 0.25
        app.deck._volume_wait_rev = snap.volume_revision
        app.deck._volume_preview_deadline = monotonic() + 4.0
        app.deck.update_snapshot(snap)
        assert app.deck._volume_preview == 0.25  # Still held while ADB command is in flight
        updated_vol_snap = gui_ctrl.GuiSnapshot(
            **{**snap.__dict__, "revision": snap.revision + 1, "volume_level": 4, "volume_revision": snap.volume_revision + 1}
        )
        app.deck.update_snapshot(updated_vol_snap)
        assert app.deck._volume_preview is None

        # Verify Windowshade and panel toggles preserve resizability cleanly.
        app.toggle_windowshade()
        assert app.deck.windowshade is True
        app.deck.render(monotonic(), 0.033)
        app.toggle_windowshade()
        assert app.deck.windowshade is False

        app.toggle_playlist_panel()
        app.toggle_library_panel()
        app.toggle_playlist_panel()
        app.toggle_library_panel()

        # Verify modals open & PairDialog enforces 6-digit validation and clears on cancel.
        help_dlg = HelpDialog(root, fonts=app.fonts)
        root.update()
        help_dlg.destroy()

        pair_dlg = PairDialog(root, fonts=app.fonts, on_find_port=lambda cb: None, on_pair=lambda a, c, cb: None)
        assert pair_dlg._validate_code("123456") is True
        assert pair_dlg._validate_code("1234567") is False
        assert pair_dlg._validate_code("12ab") is False
        pair_dlg._code_entry.insert(0, "654321")
        pair_dlg._cancel()
    finally:
        app.close()
