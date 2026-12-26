"""Regression tests for the Textual interface and device targeting."""
import asyncio
import subprocess
import sys
import threading
import time
from typing import cast
from unittest import mock

import pytest
from textual.containers import Container, Horizontal
from textual.geometry import Region
from textual.widgets import Button, Input, Label

from ytmusic_connect import tui
from ytmusic_connect.browser import BrowserState, BrowserViewType
from ytmusic_connect.connect import connect
from ytmusic_connect.config import load_device_aliases
from ytmusic_connect.devices import Device
from ytmusic_connect.takeout import TakeoutLibrary
from ytmusic_connect.ytmusic import (
    MusicItem,
    MusicItemType,
    MusicSection,
    YTMusicAuthenticationRequired,
)


def _device(serial: str = "192.168.1.50:5555") -> Device:
    return Device(serial=serial, state="device", host=serial.rsplit(":", 1)[0])


def test_connect_preserves_an_explicit_adb_port() -> None:
    """A documented host:port target must not silently become port 5555."""
    client = mock.Mock()
    client.list_devices.side_effect = [[], [_device("192.168.1.50:4444")]]
    client.run.return_value = "connected to 192.168.1.50:4444"

    device = connect(client, "192.168.1.50:4444")

    client.run.assert_called_once_with(["connect", "192.168.1.50:4444"])
    assert device.serial == "192.168.1.50:4444"


def test_tui_main_passes_an_optional_target_to_the_app(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(tui, "start", calls.append)
    monkeypatch.setattr(sys, "argv", ["ytmusic", "192.168.1.50:4444"])

    tui.main()

    assert calls == ["192.168.1.50:4444"]


def test_tui_refuses_a_second_controller_instance(monkeypatch, tmp_path) -> None:
    lock_path = tmp_path / "ytmusic-connect.lock"
    monkeypatch.setattr(tui, "YTMusicConnectApp", lambda **_: pytest.fail("second app was constructed"))

    with tui._single_instance_lock(lock_path):
        with pytest.raises(tui.TuiAlreadyRunningError):
            tui.start(lock_path=lock_path)


def test_tui_instance_lock_is_exclusive_between_processes_and_released(tmp_path) -> None:
    lock_path = tmp_path / "ytmusic-connect.lock"
    child_code = """
import sys
from pathlib import Path
from ytmusic_connect.tui import TuiAlreadyRunningError, _single_instance_lock

try:
    with _single_instance_lock(Path(sys.argv[1])):
        pass
except TuiAlreadyRunningError:
    raise SystemExit(23)
"""

    def run_child() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", child_code, str(lock_path)],
            check=False,
            capture_output=True,
            text=True,
        )

    with tui._single_instance_lock(lock_path):
        blocked = run_child()
    acquired_after_release = run_child()

    assert blocked.returncode == 23, blocked.stderr
    assert acquired_after_release.returncode == 0, acquired_after_release.stderr


def test_tui_main_reports_an_existing_controller_without_a_traceback(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        tui,
        "start",
        lambda _target: (_ for _ in ()).throw(tui.TuiAlreadyRunningError("already running")),
    )
    monkeypatch.setattr(sys, "argv", ["ytmusic"])

    with pytest.raises(SystemExit) as exc_info:
        tui.main()

    assert exc_info.value.code == 2
    stderr = capsys.readouterr().err
    assert "already running" in stderr
    assert "Traceback" not in stderr


def test_parse_standard_android_media_session_metadata() -> None:
    raw = """
    metadata: Bundle[{android.media.metadata.TITLE=Track, android.media.metadata.ARTIST=Artist, android.media.metadata.DURATION=180000}]
    PlaybackState {state=3, position=30000, buffered position=60000}
    """

    track = tui._parse_media_session(raw)

    assert track is not None
    assert track.title == "Track"
    assert track.artist == "Artist"
    assert track.position_s == 30
    assert track.duration_s == 180
    assert track.is_playing


def test_parse_media_session_prefers_the_playing_session() -> None:
    raw = """
    Session #0:
      metadata: Bundle[{android.media.metadata.TITLE=Old, android.media.metadata.ARTIST=Old Artist, android.media.metadata.DURATION=60000}]
      PlaybackState {state=2, position=1000}
    Session #1:
      metadata: Bundle[{android.media.metadata.TITLE=Playing, android.media.metadata.ARTIST=Current Artist, android.media.metadata.DURATION=180000}]
      PlaybackState {state=3, position=30000}
    """

    track = tui._parse_media_session(raw)

    assert track is not None
    assert track.title == "Playing"
    assert track.artist == "Current Artist"
    assert track.position_s == 30


def test_parse_media_session_recognizes_named_android_playing_states() -> None:
    raw = """
    Session #0:
      metadata: Bundle[{android.media.metadata.TITLE=Paused}]
      state=PlaybackState {state=PAUSED(2), position=1000}
    Session #1:
      metadata: Bundle[{android.media.metadata.TITLE=Playing}]
      state=PlaybackState {state=PLAYING(3), position=30000}
    """

    track = tui._parse_media_session(raw)

    assert track is not None
    assert track.title == "Playing"
    assert track.position_s == 30
    assert track.is_playing


def test_parse_media_session_marks_a_paused_track_as_not_playing() -> None:
    raw = """
    Session #0:
      metadata: Bundle[{android.media.metadata.TITLE=Paused}]
      state=PlaybackState {state=PAUSED(2), position=1000}
    """

    track = tui._parse_media_session(raw)

    assert track is not None
    assert not track.is_playing


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("4:03", 243.0), ("1:02:03", 3723.0), (None, 0.0), ("unknown", 0.0)],
)
def test_catalogue_duration_parser(value: str | None, seconds: float) -> None:
    assert tui._duration_seconds(value) == seconds


def test_main_screen_search_accepts_text_renders_results_and_launches_song(monkeypatch) -> None:
    launched: list[str] = []

    class FakeYTMusicService:
        async def search(self, query: str):
            assert query == "Radiohead"
            return [MusicItem(MusicItemType.SONG, "Weird Fishes / Arpeggi", "Radiohead", video_id="LUjGtyYEi90")]

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))

    async def run() -> None:
        app = tui.YTMusicConnectApp(ytmusic_service=FakeYTMusicService())
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            await pilot.press("/")
            search = app.screen.query_one("#search-input")
            assert search.has_focus
            for key in "Radiohead":
                await pilot.press(key)
            assert search.value == "Radiohead"
            await pilot.press("enter")
            await pilot.pause()
            row = app.screen.query_one("#browser-list").query_one(tui.MusicListItem)
            assert row.music_item.title == "Weird Fishes / Arpeggi"
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(run())
    assert launched == ["LUjGtyYEi90"]


def test_help_opens_with_contextual_sections_and_escape_restores_browser_selection(monkeypatch) -> None:
    """Help must be discoverable without replacing the selected browser view."""
    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            browser = cast(tui.MainScreen, app.screen)
            browser.navigator.replace(
                BrowserState(BrowserViewType.SEARCH, "Results", [first, second], selected_index=1)
            )
            await browser._render_browser()

            assert str(browser.query_one("#nav-help", Button).label) == "Help (?)"

            await pilot.press("?")
            await pilot.pause()

            assert isinstance(app.screen, tui.HelpScreen)
            assert [
                heading.render().plain
                for heading in app.screen.query("Label.help-section")
            ] == ["Navigate", "Playback", "Queue", "Device"]
            assert "Browsed albums and playlists have visible Play collection and Add collection to queue buttons." in [
                binding.render().plain
                for binding in app.screen.query("Label.help-binding")
            ]
            assert any('play the playlist from here' in binding.render().plain
                       for binding in app.screen.query(Label))

            await pilot.press("escape")
            await pilot.pause()

            assert app.screen is browser
            assert browser.navigator.current_state.title == "Results"
            assert browser.navigator.current_state.selected_index == 1
            assert browser.query_one("#browser-list", tui.ListView).index == 1

    asyncio.run(run())


def test_main_navigation_opens_home_and_explains_missing_local_library(monkeypatch) -> None:
    class MissingTakeoutLibrary:
        available = False

    class FakeYTMusicService:
        async def home(self):
            return [MusicSection("Quick picks", [MusicItem(MusicItemType.SONG, "Home song", video_id="homeSong001")])]

        async def library_songs(self):
            raise YTMusicAuthenticationRequired("library songs failed: authentication required")

        async def library_playlists(self):
            raise YTMusicAuthenticationRequired("library playlists failed: authentication required")

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp(
            ytmusic_service=FakeYTMusicService(),
            takeout_library=MissingTakeoutLibrary(),
        )
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            await pilot.press("h")
            await pilot.pause()
            assert app.screen.query_one("#browser-title", Label).render().plain == "Home"
            assert app.screen.query_one("#browser-list").query_one(tui.MusicListItem).music_item.title == "Home song"

            assert await pilot.click("#nav-library")
            await pilot.pause()
            assert app.screen.query_one("#browser-title", Label).render().plain == "My Library"
            assert "import-takeout" in app.screen.query_one("#browser-message", Label).render().plain

            assert await pilot.click("#nav-playlists")
            await pilot.pause()
            assert app.screen.query_one("#browser-title", Label).render().plain == "My Playlists"
            assert "import-takeout" in app.screen.query_one("#browser-message", Label).render().plain

            assert await pilot.click("#nav-search")
            assert app.screen.query_one("#search-input").has_focus

    asyncio.run(run())


def test_application_start_enriches_missing_takeout_metadata_in_the_background(monkeypatch) -> None:
    resolved: list[tuple[str, str]] = []

    class FakeTakeoutLibrary:
        available = True
        compatible = True

        def enrich_missing_playlist_metadata(self, resolver):
            resolved.append(resolver("missingVid1"))

    class FakeYTMusicService:
        def song_metadata_sync(self, video_id: str) -> tuple[str, str]:
            assert video_id == "missingVid1"
            return "Resolved title", "Resolved artist"

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp(
            ytmusic_service=FakeYTMusicService(),
            takeout_library=FakeTakeoutLibrary(),
        )
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

    asyncio.run(run())
    assert resolved == [("Resolved title", "Resolved artist")]


def test_queue_adds_selected_song_and_n_launches_the_queued_track(monkeypatch) -> None:
    launched: list[str] = []
    native_next_calls: list[object] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))
    monkeypatch.setattr(tui, "media_next_track", lambda _client: native_next_calls.append(_client))

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = app.screen
            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Results", [first, second]))
            await screen._render_browser()

            await pilot.press("a")
            assert screen.playback_queue.items == [first]
            await pilot.press("c")
            await pilot.pause()
            assert screen.query_one("#browser-title", Label).render().plain == "Queue"
            assert screen.query_one("#browser-list").query_one(tui.MusicListItem).music_item is first

            await pilot.press("n")
            await pilot.pause()

    asyncio.run(run())
    assert launched == ["firstVideo1"]
    assert native_next_calls == []


def test_queue_view_shows_pending_count_and_positions(monkeypatch) -> None:
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    active = MusicItem(MusicItemType.SONG, "Current track", video_id="current0001")
    first = MusicItem(MusicItemType.SONG, "First pending", video_id="pending0001")
    second = MusicItem(MusicItemType.SONG, "Second pending", video_id="pending0002")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[str, list[str]]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._active_queued_item = active
            screen.playback_queue.enqueue(first)
            screen.playback_queue.enqueue(second)
            await screen.action_open_queue()
            nav_label = screen.query_one("#nav-queue", Button).label.plain
            list_view = screen.query_one("#browser-list", tui.ListView)
            rows = [
                row.query_one(Label).render().plain
                for row in list_view.children
                if isinstance(row, tui.MusicListItem)
            ]
            return nav_label, rows

    nav_label, rows = asyncio.run(run())

    assert nav_label == "Queue (2)"
    assert "Now playing" in rows[0]
    assert "Current track" in rows[0]
    assert "Up next" in rows[1]
    assert "1. First pending" in rows[1]
    assert "2. Second pending" in rows[2]


def test_queue_reorders_pending_items_in_both_directions_and_keeps_selection(monkeypatch) -> None:
    active = MusicItem(MusicItemType.SONG, "Current track", video_id="current0001")
    first = MusicItem(MusicItemType.SONG, "First pending", video_id="pending0001")
    second = MusicItem(MusicItemType.SONG, "Second pending", video_id="pending0002")
    third = MusicItem(MusicItemType.SONG, "Third pending", video_id="pending0003")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[list[MusicItem], int]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._active_queued_item = active
            for item in (first, second, third):
                screen.playback_queue.enqueue(item)
            await screen.action_open_queue()
            screen.navigator.current_state.selected_index = 3

            await screen.action_move_queue_item_up()
            assert screen.playback_queue.items == [first, third, second]
            assert screen.navigator.current_state.selected_index == 2
            await screen.action_move_queue_item_up()
            assert screen.playback_queue.items == [third, first, second]
            assert screen.navigator.current_state.selected_index == 1

            await screen.action_move_queue_item_down()
            assert screen.playback_queue.items == [first, third, second]
            assert screen.navigator.current_state.selected_index == 2
            await screen.action_move_queue_item_down()
            return list(screen.playback_queue.items), screen.navigator.current_state.selected_index

    pending_items, selected_index = asyncio.run(run())

    assert pending_items == [first, second, third]
    assert selected_index == 3
    assert ("Queue", "ctrl+up", "move_queue_item_up") in {
        binding[:3] for binding in tui.HELP_BINDINGS
    }
    assert ("Queue", "ctrl+down", "move_queue_item_down") in {
        binding[:3] for binding in tui.HELP_BINDINGS
    }


def test_queue_reorder_rejects_active_boundaries_and_non_queue_views(monkeypatch) -> None:
    active = MusicItem(MusicItemType.SONG, "Current track", video_id="current0001")
    first = MusicItem(MusicItemType.SONG, "First pending", video_id="pending0001")
    second = MusicItem(MusicItemType.SONG, "Second pending", video_id="pending0002")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[list[MusicItem], list[str]]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._active_queued_item = active
            screen.playback_queue.enqueue(first)
            screen.playback_queue.enqueue(second)
            await screen.action_open_queue()

            screen.navigator.current_state.selected_index = 0
            await screen.action_move_queue_item_up()
            active_message = screen.query_one("#browser-message", Label).render().plain

            screen.navigator.current_state.selected_index = 1
            await screen.action_move_queue_item_up()
            first_message = screen.query_one("#browser-message", Label).render().plain

            screen.navigator.current_state.selected_index = 2
            await screen.action_move_queue_item_down()
            last_message = screen.query_one("#browser-message", Label).render().plain

            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Results", [first]))
            await screen._render_browser()
            await screen.action_move_queue_item_up()
            await screen.action_move_queue_item_down()
            return list(screen.playback_queue.items), [active_message, first_message, last_message]

    pending_items, messages = asyncio.run(run())

    assert pending_items == [first, second]
    assert "currently playing track cannot be moved" in messages[0].lower()
    assert messages[1] == "Already first in Up next"
    assert messages[2] == "Already last in Up next"


def test_queue_reorder_and_removal_without_active_row_stay_within_queue(monkeypatch) -> None:
    first = MusicItem(MusicItemType.SONG, "First pending", video_id="pending0001")
    second = MusicItem(MusicItemType.SONG, "Second pending", video_id="pending0002")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[list[MusicItem], int]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(first)
            screen.playback_queue.enqueue(second)
            await screen.action_open_queue()

            screen.navigator.current_state.selected_index = 1
            await screen.action_move_queue_item_up()
            assert screen.playback_queue.items == [second, first]
            assert screen.navigator.current_state.selected_index == 0

            await screen.action_remove_selected_from_queue()
            assert screen.playback_queue.items == [first]

            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Results", [second]))
            await screen._render_browser()
            await screen.action_move_queue_item_up()
            await screen.action_move_queue_item_down()
            await screen.action_remove_selected_from_queue()
            return list(screen.playback_queue.items), screen.navigator.current_state.selected_index

    pending_items, selected_index = asyncio.run(run())

    assert pending_items == [first]
    assert selected_index == 0


def test_queue_removal_keeps_active_item_safe_and_updates_pending_count(monkeypatch) -> None:
    active = MusicItem(MusicItemType.SONG, "Current track", video_id="current0001")
    first = MusicItem(MusicItemType.SONG, "First pending", video_id="pending0001")
    second = MusicItem(MusicItemType.SONG, "Second pending", video_id="pending0002")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[list[MusicItem], str, str, list[MusicItem]]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._active_queued_item = active
            screen.playback_queue.enqueue(first)
            screen.playback_queue.enqueue(second)
            await screen.action_open_queue()

            screen.navigator.current_state.selected_index = 0
            await screen.action_remove_selected_from_queue()
            active_message = screen.query_one("#browser-message", Label).render().plain
            assert screen.playback_queue.items == [first, second]

            screen.navigator.current_state.selected_index = 1
            await screen.action_remove_selected_from_queue()
            nav_label = screen.query_one("#nav-queue", Button).label.plain

            screen.navigator.current_state.selected_index = 99
            await screen.action_remove_selected_from_queue()
            remaining_after_invalid = list(screen.playback_queue.items)

            screen._active_queued_item = None
            screen.playback_queue.items.clear()
            await screen.action_open_queue()
            await screen.action_remove_selected_from_queue()
            return list(screen.playback_queue.items), active_message, nav_label, remaining_after_invalid

    remaining, active_message, nav_label, remaining_after_invalid = asyncio.run(run())

    assert active_message == "The currently playing track cannot be removed."
    assert nav_label == "Queue (1)"
    assert remaining_after_invalid == [second]
    assert remaining == []


def test_empty_queue_explains_that_it_is_local(monkeypatch) -> None:
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> str:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen.action_open_queue()
            return screen.query_one("#browser-message", Label).render().plain

    assert "local queue" in asyncio.run(run()).lower()


def test_concurrent_queue_advances_launch_only_one_track(monkeypatch) -> None:
    launched: list[str] = []
    launch_started = threading.Event()
    release_launch = threading.Event()

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    def launch(_client, video_id: str) -> str:
        launched.append(video_id)
        launch_started.set()
        release_launch.wait(timeout=1.0)
        return "opened"

    monkeypatch.setattr(tui, "media_open_youtube_music_track", launch)

    async def run() -> tuple[list[MusicItem], list[bool]]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(first)
            screen.playback_queue.enqueue(second)

            first_advance = asyncio.create_task(screen._play_next_queued_track())
            assert await asyncio.to_thread(launch_started.wait, 1.0)
            second_advance = asyncio.create_task(screen._play_next_queued_track())
            await asyncio.sleep(0.05)
            release_launch.set()
            results = list(await asyncio.gather(first_advance, second_advance))
            return list(screen.playback_queue.items), results

    try:
        remaining, results = asyncio.run(run())
    finally:
        release_launch.set()

    assert launched == ["firstVideo1"]
    assert remaining == [second]
    assert results == [True, False]


def test_failed_queue_launch_restores_item_and_releases_launch_guard(monkeypatch) -> None:
    attempts = 0

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    queued = MusicItem(MusicItemType.SONG, "Queued", video_id="queuedVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    def launch(_client, _video_id: str) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("ADB launch failed")
        return "opened"

    monkeypatch.setattr(tui, "media_open_youtube_music_track", launch)

    async def run() -> tuple[bool, bool, list[MusicItem], bool]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(queued)

            first_result = await screen._play_next_queued_track()
            guard_after_failure = screen._queue_launch_in_progress
            remaining_after_failure = list(screen.playback_queue.items)
            second_result = await screen._play_next_queued_track()
            return (
                first_result,
                second_result,
                remaining_after_failure,
                guard_after_failure,
            )

    first_result, second_result, remaining_after_failure, guard_after_failure = asyncio.run(run())

    assert not first_result
    assert not guard_after_failure
    assert remaining_after_failure == [queued]
    assert second_result
    assert attempts == 2


def test_queue_auto_advances_only_after_the_active_queued_track_is_seen_then_changes(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = app.screen
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first

            await screen._advance_queue_after_track_update(tui.TrackInfo(title="First"))
            assert launched == []
            screen._active_queue_confirmed_at = asyncio.get_running_loop().time() - 2.0
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Another track"))
            assert launched == []
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Another track"))

    asyncio.run(run())
    assert launched == ["secondVideo"]


def test_manual_song_selection_detaches_active_queue_before_android_updates(monkeypatch) -> None:
    """A direct user choice must not turn its Android update into a queue handoff."""
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    active = MusicItem(MusicItemType.SONG, "Queued current", video_id="queuedcur00")
    pending = MusicItem(MusicItemType.SONG, "Queued next", video_id="queuednext0")
    selected = MusicItem(MusicItemType.SONG, "Manual selection", video_id="selected000")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[MusicItem | None, list[MusicItem], bool]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._active_queued_item = active
            screen._active_queue_track_seen = True
            screen._active_queue_observed_title = active.title.casefold()
            screen._active_queue_confirmed_at = asyncio.get_running_loop().time() - 2.0
            screen.playback_queue.enqueue(pending)
            scheduled_handoff = asyncio.create_task(asyncio.sleep(60))
            screen._queue_handoff_task = scheduled_handoff

            await screen._activate_item(selected)
            handoff_was_cancelled = scheduled_handoff.cancelled()
            await screen._advance_queue_after_track_update(tui.TrackInfo(title=selected.title))
            await screen._advance_queue_after_track_update(tui.TrackInfo(title=selected.title))
            return (
                screen._active_queued_item,
                list(screen.playback_queue.items),
                handoff_was_cancelled,
            )

    active_after_selection, pending_after_selection, handoff_was_cancelled = asyncio.run(run())

    assert handoff_was_cancelled
    assert launched == ["selected000"]
    assert active_after_selection is None
    assert pending_after_selection == [pending]


@pytest.mark.parametrize("kind", [BrowserViewType.ALBUM, BrowserViewType.PLAYLIST])
def test_collection_action_buttons_are_available_only_for_browsed_collections(monkeypatch, kind) -> None:
    """Albums and playlists expose explicit collection actions, unlike other views."""
    playable = MusicItem(MusicItemType.SONG, "Playable", video_id="playable001")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(kind, "Browsed collection", [playable]))
            await screen._render_browser()
            await pilot.pause()
            assert screen.query_one("#collection-play", Button).label.plain == "Play collection"
            assert screen.query_one("#collection-add-queue", Button).label.plain == "Add collection to queue"

            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Results", [playable]))
            await screen._render_browser()
            await pilot.pause()
            assert not screen.query("#collection-play")
            assert not screen.query("#collection-add-queue")

    asyncio.run(run())


def test_collection_add_button_enqueues_all_eligible_tracks_without_adb(monkeypatch) -> None:
    """Adding a collection changes only the local pending queue and skips unusable rows."""
    launched: list[str] = []
    old_pending = MusicItem(MusicItemType.SONG, "Already queued", video_id="already0001")
    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    missing_id = MusicItem(MusicItemType.VIDEO, "No ID")
    unsupported = MusicItem(MusicItemType.ALBUM, "Nested album", video_id="not-a-track")
    second = MusicItem(MusicItemType.VIDEO, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[list[MusicItem], str, str]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(old_pending)
            screen.navigator.replace(
                BrowserState(
                    BrowserViewType.ALBUM,
                    "Album choice",
                    [first, missing_id, unsupported, second],
                )
            )
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click("#collection-add-queue")
            await pilot.pause()
            return (
                list(screen.playback_queue.items),
                screen.query_one("#nav-queue", Button).label.plain,
                screen.query_one("#browser-message", Label).render().plain,
            )

    queue_items, queue_label, message = asyncio.run(run())

    assert launched == []
    assert queue_items == [old_pending, first, second]
    assert queue_label == "Queue (3)"
    assert "Added 2 tracks" in message
    assert "skipped 2 unavailable" in message


def test_collection_add_skips_nonempty_malformed_video_ids_in_order(monkeypatch) -> None:
    """Malformed collection IDs must neither enter the local queue nor reach Android."""
    launched: list[str] = []
    invalid_before = MusicItem(MusicItemType.SONG, "Invalid before", video_id="too-short")
    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    invalid_between = MusicItem(MusicItemType.VIDEO, "Invalid between", video_id="x" * 12)
    second = MusicItem(MusicItemType.VIDEO, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[list[MusicItem], str, str]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(
                BrowserState(
                    BrowserViewType.ALBUM,
                    "Malformed IDs",
                    [invalid_before, first, invalid_between, second],
                )
            )
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click("#collection-add-queue")
            await pilot.pause()
            return (
                list(screen.playback_queue.items),
                screen.query_one("#nav-queue", Button).label.plain,
                screen.query_one("#browser-message", Label).render().plain,
            )

    queue_items, queue_label, message = asyncio.run(run())

    assert launched == []
    assert queue_items == [first, second]
    assert queue_label == "Queue (2)"
    assert "Added 2 tracks" in message
    assert "skipped 2 unavailable" in message


def test_collection_play_skips_nonempty_malformed_video_ids(monkeypatch) -> None:
    """A malformed collection opener must be skipped instead of sent to Android."""
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    invalid_before = MusicItem(MusicItemType.SONG, "Invalid before", video_id="too-short")
    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    invalid_between = MusicItem(MusicItemType.VIDEO, "Invalid between", video_id="x" * 12)
    second = MusicItem(MusicItemType.VIDEO, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[MusicItem | None, list[MusicItem], str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(
                BrowserState(
                    BrowserViewType.PLAYLIST,
                    "Malformed IDs",
                    [invalid_before, first, invalid_between, second],
                )
            )
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click("#collection-play")
            await pilot.pause()
            return (
                screen._active_queued_item,
                list(screen.playback_queue.items),
                screen.query_one("#browser-message", Label).render().plain,
            )

    active, pending, message = asyncio.run(run())

    assert launched == ["firstVideo1"]
    assert active is first
    assert pending == [second]
    assert "2 tracks" in message
    assert "skipped 2 unavailable" in message


def test_malformed_selected_item_is_neither_queued_nor_launched(monkeypatch) -> None:
    """Direct queueing and playback must reject a nonempty malformed ID."""
    launched: list[str] = []
    malformed = MusicItem(MusicItemType.SONG, "Malformed", video_id="too-short")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[list[MusicItem], str]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Results", [malformed]))
            await screen._render_browser()
            await screen.action_add_selected_to_queue()
            await screen._activate_item(malformed)
            return (
                list(screen.playback_queue.items),
                screen.query_one("#status-bar", Label).render().plain,
            )

    queue_items, status = asyncio.run(run())

    assert launched == []
    assert queue_items == []
    assert status == "This item has no playable video ID."


def test_malformed_queued_head_is_not_sent_to_android(monkeypatch) -> None:
    """A stale malformed queue row must not make it into an ADB intent."""
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    malformed = MusicItem(MusicItemType.VIDEO, "Malformed", video_id="too-short")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[bool, list[MusicItem], str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(malformed)
            launched_next = await screen._play_next_queued_track()
            return (
                launched_next,
                list(screen.playback_queue.items),
                screen.query_one("#status-bar", Label).render().plain,
            )

    launched_next, queue_items, status = asyncio.run(run())

    assert launched == []
    assert not launched_next
    assert queue_items == [malformed]
    assert status == "Error: Queued item has no playable video ID."


def test_collection_play_button_launches_first_track_prepends_remaining_and_opens_queue(monkeypatch) -> None:
    """Playing a collection launches one item and makes its rest the local queue head."""
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    old_pending = MusicItem(MusicItemType.SONG, "Already queued", video_id="already0001")
    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    missing_id = MusicItem(MusicItemType.VIDEO, "No ID")
    second = MusicItem(MusicItemType.VIDEO, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[MusicItem | None, list[MusicItem], str, str, str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(old_pending)
            screen.navigator.replace(
                BrowserState(BrowserViewType.PLAYLIST, "Playlist choice", [first, missing_id, second])
            )
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click("#collection-play")
            await pilot.pause()
            return (
                screen._active_queued_item,
                list(screen.playback_queue.items),
                screen.navigator.current_state.title,
                screen.query_one("#browser-message", Label).render().plain,
                screen.query_one("#status-bar", Label).render().plain,
            )

    active, pending, title, message, status = asyncio.run(run())

    assert launched == ["firstVideo1"]
    assert active is first
    assert pending == [second, old_pending]
    assert title == "Queue"
    assert "Playlist choice" in message
    assert "2 tracks" in message
    assert "skipped 1 unavailable" in message
    assert status == "Playback requested — awaiting Android state."


def test_collection_actions_leave_local_queue_and_adb_unchanged_when_no_tracks_are_playable(monkeypatch) -> None:
    """Invalid collection rows must be reported rather than sent to Android or the queue."""
    launched: list[str] = []
    existing = MusicItem(MusicItemType.SONG, "Already queued", video_id="already0001")
    missing_id = MusicItem(MusicItemType.SONG, "No ID")
    unsupported = MusicItem(MusicItemType.PLAYLIST, "Nested playlist", video_id="not-a-track")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[list[MusicItem], list[str]]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(existing)
            screen.navigator.replace(
                BrowserState(BrowserViewType.ALBUM, "Unavailable", [missing_id, unsupported])
            )
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click("#collection-add-queue")
            await pilot.pause()
            add_message = screen.query_one("#browser-message", Label).render().plain
            assert await pilot.click("#collection-play")
            await pilot.pause()
            play_message = screen.query_one("#browser-message", Label).render().plain
            return list(screen.playback_queue.items), [add_message, play_message]

    queue_items, messages = asyncio.run(run())

    assert launched == []
    assert queue_items == [existing]
    assert all("no playable tracks" in message.lower() for message in messages)


def test_queue_starts_after_the_current_android_track_changes_without_pressing_n(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    queued = MusicItem(MusicItemType.SONG, "Queued", video_id="queuedVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = app.screen
            screen._last_track = tui.TrackInfo(title="Current")
            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Results", [queued]))
            await screen._render_browser()

            await screen.action_add_selected_to_queue()
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Current"))
            assert launched == []
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Different"))

    asyncio.run(run())
    assert launched == ["queuedVideo"]


def test_device_selector_mounts_a_visible_device_list(monkeypatch) -> None:
    """The initial screen must retain the container it populates during scanning."""
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.screen.query_one("#devices-list") is not None

    asyncio.run(run())


def test_device_selector_lays_out_multiple_devices_as_separate_rows(monkeypatch) -> None:
    devices = [
        _device("192.168.1.10:5555"),
        _device("192.168.1.20:5555"),
    ]
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: devices)

    async def run() -> tuple[Region, Region]:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            first = app.screen.query_one("#device-1", Button)
            second = app.screen.query_one("#device-2", Button)
            return first.region, second.region

    first_region, second_region = asyncio.run(run())
    assert first_region.bottom <= second_region.y


def test_device_selector_replaces_stale_scan_results(monkeypatch, tmp_path) -> None:
    first = _device("192.168.1.10:5555")
    second = _device("192.168.1.20:5555")
    results = iter(([first], [second]))

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: next(results))

    async def run() -> list[str]:
        app = tui.YTMusicConnectApp(device_aliases_path=tmp_path / "device_aliases.json")
        async with app.run_test() as pilot:
            screen = cast(tui.DeviceScreen, app.screen)
            await screen.action_scan_devices()
            await pilot.pause()
            container = screen.query_one("#devices-list", Container)
            return [getattr(child, "_device").serial for child in container.children]

    assert asyncio.run(run()) == ["192.168.1.20:5555"]


def test_connected_device_alias_is_editable_persistent_and_reused_in_selector(monkeypatch, tmp_path) -> None:
    device = _device()
    aliases_path = tmp_path / "device_aliases.json"

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [device])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def save_and_rescan() -> tuple[str, str]:
        app = tui.YTMusicConnectApp(device_aliases_path=aliases_path)
        app._device = device
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            assert not screen.query("#nav-brand")
            alias_input = screen.query_one("#alias-input", Input)
            assert screen.query_one("#btn-save-alias", Button) is not None
            alias_input.value = "Living room"
            alias_input.focus()
            await pilot.press("enter")
            await pilot.pause()
            connected_label = screen.query_one("#dev-label", Label).render().plain

            await screen.action_show_device_selector()
            await pilot.pause()
            selector_label = str(app.screen.query_one("#device-1", Button).label)
            return connected_label, selector_label

    connected_label, selector_label = asyncio.run(save_and_rescan())
    assert connected_label == "Connected: Living room (192.168.1.50:5555)"
    assert "Living room" in selector_label
    assert load_device_aliases(aliases_path=aliases_path) == {"192.168.1.50:5555": "Living room"}


def test_selector_resolves_changed_mdns_port_and_shows_saved_offline_device(monkeypatch, tmp_path) -> None:
    aliases_path = tmp_path / "device_aliases.json"
    aliases_path.write_text(
        """{
  "adb-DEMO0000001-test00._adb-tls-connect._tcp": "Tablet",
  "adb-DEMO0000002-test00._adb-tls-connect._tcp": "Phone"
}\n""",
        encoding="utf-8",
    )
    discovered = Device(
        serial="192.168.1.40:38123",
        state="discovered",
        host="192.168.1.40",
        identity="adb:DEMO0000001",
    )
    connection_targets: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_mdns", lambda _: [discovered])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "adb_connect",
        lambda _client, target: connection_targets.append(target),
    )

    async def run() -> tuple[str, str, bool]:
        app = tui.YTMusicConnectApp(device_aliases_path=aliases_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            online = app.screen.query_one("#device-1", Button)
            offline = app.screen.query_one("#device-2", Button)
            await pilot.press("2")
            await pilot.pause()
            return str(online.label), str(offline.label), offline.disabled

    online_label, offline_label, offline_disabled = asyncio.run(run())
    assert "Tablet" in online_label
    assert "192.168.1.40:38123" in online_label
    assert "Phone" in offline_label
    assert "SAVED" in offline_label
    assert offline_disabled
    assert connection_targets == []


def test_control_actions_target_the_selected_device(monkeypatch) -> None:
    """Playback commands must use adb -s rather than an arbitrary transport."""
    clients = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None
            clients.append(self)

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test() as pilot:
            await app.push_screen("control")
            await pilot.pause()
            await app.screen.action_play_pause_cmd()

    asyncio.run(run())
    assert clients[-1].device_serial == "192.168.1.50:5555"


def test_selector_preserves_the_chosen_adb_serial(monkeypatch) -> None:
    """Choosing a discovered non-default endpoint must retain its port."""
    selected = _device("192.168.1.50:4444")
    connection_targets = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    def fake_connect(_client, target):
        connection_targets.append(target)
        return selected

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [selected])
    monkeypatch.setattr(tui, "adb_connect", fake_connect)

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        async with app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            assert app._device == selected

    asyncio.run(run())
    assert connection_targets == ["192.168.1.50:4444"]


def test_main_screen_shows_status_messages_in_a_visible_status_bar(monkeypatch) -> None:
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[bool, str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._show_status("[red]Error: adb disconnected[/]")
            status = screen.query_one("#status-bar", Label)
            return status.display, status.render().plain

    visible, message = asyncio.run(run())

    assert visible
    assert message == "Error: adb disconnected"


@pytest.mark.parametrize(
    ("raw", "expected_state"),
    [
        (
            "metadata: Bundle[{android.media.metadata.TITLE=Track}]\n"
            "PlaybackState {state=PLAYING(3), position=30000}",
            "Playing — reported by Android",
        ),
        (
            "metadata: Bundle[{android.media.metadata.TITLE=Track}]\n"
            "PlaybackState {state=PAUSED(2), position=30000}",
            "Paused — reported by Android",
        ),
    ],
)
def test_refresh_shows_observed_android_playback_state(monkeypatch, raw: str, expected_state: str) -> None:
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return raw

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> str:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            await app.screen.action_refresh_status()
            return app.screen.query_one("#playback-state", Label).render().plain

    assert asyncio.run(run()) == expected_state


def test_refresh_shows_no_active_media_when_android_has_no_session(monkeypatch) -> None:
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> str:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            await app.screen.action_refresh_status()
            return app.screen.query_one("#playback-state", Label).render().plain

    assert asyncio.run(run()) == "No active media"


def test_refresh_shows_connection_error_when_adb_status_read_fails(monkeypatch) -> None:
    class FailingClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            raise OSError("transport offline")

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FailingClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[str, str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            await app.screen.action_refresh_status()
            return (
                app.screen.query_one("#playback-state", Label).render().plain,
                app.screen.query_one("#status-bar", Label).render().plain,
            )

    playback_state, status = asyncio.run(run())

    assert playback_state == "Connection error"
    assert status == "Error: adb: transport offline"


def test_playback_request_waits_for_an_observed_android_state(monkeypatch) -> None:
    media_session = ""

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return media_session

    requested = MusicItem(MusicItemType.SONG, "Requested track", video_id="request1234")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, _video_id: "intent sent")

    async def run() -> tuple[str, str, bool, str | None]:
        nonlocal media_session
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen._activate_item(requested)
            requested_message = screen.query_one("#status-bar", Label).render().plain
            media_session = (
                "metadata: Bundle[{android.media.metadata.TITLE=Requested track}]\n"
                "PlaybackState {state=PLAYING(3), position=0}"
            )
            await screen.action_refresh_status()
            observed_message = screen.query_one("#status-bar", Label).render().plain
            return (
                requested_message,
                observed_message,
                screen._playback_request_pending,
                getattr(screen, "_playback_request_expected_title", None),
            )

    requested_message, observed_message, pending, expected_title = asyncio.run(run())

    assert requested_message == "Playback requested — awaiting Android state."
    assert observed_message == "Playing confirmed by Android."
    assert not pending
    assert expected_title is None

def test_direct_playback_request_stays_pending_for_a_different_playing_title(monkeypatch) -> None:
    """An already-playing Android track must not confirm a different direct request."""
    media_session = (
        "metadata: Bundle[{android.media.metadata.TITLE=Other track}]\n"
        "PlaybackState {state=PLAYING(3), position=0}"
    )

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return media_session

    requested = MusicItem(MusicItemType.SONG, "Requested track", video_id="request1234")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, _video_id: "intent sent")

    async def run() -> tuple[str, str, bool, str | None]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen._activate_item(requested)
            return (
                screen.query_one("#playback-state", Label).render().plain,
                screen.query_one("#status-bar", Label).render().plain,
                screen._playback_request_pending,
                getattr(screen, "_playback_request_expected_title", None),
            )

    playback_state, status, pending, expected_title = asyncio.run(run())

    assert playback_state == "Playing — reported by Android"
    assert status == "Playback requested — awaiting Android state."
    assert pending
    assert expected_title == "requested track"


def test_direct_playback_adb_error_with_command_arguments_is_rendered_as_plain_text(monkeypatch) -> None:
    """ADB command arguments must not be interpreted as Rich markup in the status bar."""
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    command = [
        "/usr/bin/adb",
        "-s",
        "adb-DEMO000000-test01._adb-tls-connect._tcp",
        "shell",
        "am",
        "start",
        "-a",
        "android.intent.action.VIEW",
        "-d",
        "https://music.youtube.com/watch?v=request1234",
        "--ez",
        "android.intent.extra.START_PLAYBACK",
        "true",
        "-p",
        "com.google.android.apps.youtube.music",
    ]
    requested = MusicItem(MusicItemType.SONG, "Requested track", video_id="request1234")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, _video_id: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, command)
        ),
    )

    async def run() -> str:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen._activate_item(requested)
            return screen.query_one("#status-bar", Label).render().plain

    status = asyncio.run(run())

    assert status.startswith("Error: Unable to open item: Command")
    assert "android.intent.extra.START_PLAYBACK" in status
    assert status.endswith("returned non-zero exit status 1.")


def test_collection_playback_request_stays_pending_for_a_different_playing_title(monkeypatch) -> None:
    """An already-playing Android track must not confirm a collection request."""
    launched: list[str] = []
    media_session = (
        "metadata: Bundle[{android.media.metadata.TITLE=Other track}]\n"
        "PlaybackState {state=PLAYING(3), position=0}"
    )

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return media_session

    requested = MusicItem(MusicItemType.SONG, "Requested track", video_id="request1234")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> tuple[str, bool, str | None]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(BrowserViewType.ALBUM, "Album", [requested]))
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click("#collection-play")
            await pilot.pause()
            return (
                screen.query_one("#status-bar", Label).render().plain,
                screen._playback_request_pending,
                getattr(screen, "_playback_request_expected_title", None),
            )

    status, pending, expected_title = asyncio.run(run())

    assert launched == ["request1234"]
    assert status == "Playback requested — awaiting Android state."
    assert pending
    assert expected_title == "requested track"


def test_paused_android_state_does_not_complete_a_pending_playback_request(monkeypatch) -> None:
    media_session = (
        "metadata: Bundle[{android.media.metadata.TITLE=Requested track}]\n"
        "PlaybackState {state=PAUSED(2), position=0}"
    )

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return media_session

    requested = MusicItem(MusicItemType.SONG, "Requested track", video_id="request1234")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, _video_id: "intent sent")

    async def run() -> tuple[str, str]:
        nonlocal media_session
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen._activate_item(requested)
            paused_message = screen.query_one("#status-bar", Label).render().plain
            media_session = (
                "metadata: Bundle[{android.media.metadata.TITLE=Requested track}]\n"
                "PlaybackState {state=PLAYING(3), position=0}"
            )
            await screen.action_refresh_status()
            playing_message = screen.query_one("#status-bar", Label).render().plain
            return paused_message, playing_message

    paused_message, playing_message = asyncio.run(run())

    assert paused_message == "Playback requested — awaiting Android state."
    assert playing_message == "Playing confirmed by Android."


def test_playback_request_is_not_confirmed_without_an_observed_playback_state(monkeypatch) -> None:
    raw_media_session = "metadata: Bundle[{android.media.metadata.TITLE=Requested track}]"

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return raw_media_session

    requested = MusicItem(MusicItemType.SONG, "Requested track", video_id="request1234")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, _video_id: "intent sent")

    async def run() -> tuple[str, str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen._activate_item(requested)
            return (
                screen.query_one("#playback-state", Label).render().plain,
                screen.query_one("#status-bar", Label).render().plain,
            )

    playback_state, status = asyncio.run(run())

    assert playback_state == "Playback state unavailable"
    assert status == "Playback requested — awaiting Android state."


def test_refresh_preserves_a_persistent_error_when_android_reports_no_media(monkeypatch) -> None:
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> str:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._show_status("[red]Error: adb disconnected[/]")
            await screen.action_refresh_status()
            return screen.query_one("#status-bar", Label).render().plain

    assert asyncio.run(run()) == "Error: adb disconnected"


def test_manual_refresh_replaces_an_error_with_observed_android_playback(monkeypatch) -> None:
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return """
                metadata: Bundle[{android.media.metadata.TITLE=Recovered track}]
                PlaybackState {state=PLAYING(3)}
            """

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> str:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._show_status("[red]Error: adb disconnected[/]")
            await screen.action_refresh_status()
            return screen.query_one("#status-bar", Label).render().plain

    assert asyncio.run(run()) == "Android media status refreshed: Playing."


def test_home_error_is_visible_in_the_persistent_status_channel(monkeypatch) -> None:
    class FailingYTMusicService:
        async def home(self):
            raise tui.YTMusicError("catalogue unavailable")

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[str, str]:
        app = tui.YTMusicConnectApp(ytmusic_service=FailingYTMusicService())
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen.action_open_home()
            return (
                screen.query_one("#browser-message", Label).render().plain,
                screen.query_one("#status-bar", Label).render().plain,
            )

    browser_message, status_message = asyncio.run(run())

    assert browser_message == "Error: YouTube Music Home: catalogue unavailable"
    assert status_message == "Error: YouTube Music Home: catalogue unavailable"


def test_home_success_replaces_loading_status_with_a_completion_message(monkeypatch) -> None:
    class FakeYTMusicService:
        async def home(self):
            return [MusicSection("Quick picks", [MusicItem(MusicItemType.SONG, "Home song", video_id="homeSong001")])]

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> str:
        app = tui.YTMusicConnectApp(ytmusic_service=FakeYTMusicService())
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            await screen.action_open_home()
            return screen.query_one("#status-bar", Label).render().plain

    assert asyncio.run(run()) == "Home loaded: 1 section(s)."


def test_refresh_converts_adb_milliseconds_to_seconds(monkeypatch) -> None:
    """dumpsys media_session positions are milliseconds, not display seconds."""
    clients = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None
            clients.append(self)

        def run(self, _args):
            return "title=Track\nartist=Artist\nposition=30000\nduration=180000\n"

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[str, float]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test() as pilot:
            await app.push_screen("control")
            await pilot.pause()
            await app.screen.action_refresh_status()
            track_display = app.screen.query_one("#track-display")
            progress = app.screen.query_one("#track-progress")
            return track_display.render().plain, progress.progress

    track_display, percentage = asyncio.run(run())
    assert "0:30 / 3:00" in track_display
    assert percentage == pytest.approx(100 / 6)


def test_refresh_does_not_block_the_textual_event_loop(monkeypatch) -> None:
    class SlowClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            time.sleep(0.05)
            return "title=Track\nartist=Artist\n"

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", SlowClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test():
            await app.push_screen("control")
            screen = cast(tui.ControlScreen, app.screen)
            task = asyncio.create_task(screen.action_refresh_status())
            await asyncio.sleep(0)
            assert not task.done()
            await task

    asyncio.run(run())


def test_control_layout_uses_the_viewport_and_keeps_controls_readable(monkeypatch) -> None:
    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return "title=Track\nartist=Artist\nposition=30000\nduration=180000\n"

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> tuple[int, int, int, int, bool, str]:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            await pilot.pause()
            screen = cast(tui.ControlScreen, app.screen)
            controls = screen.query_one("#controls-bar", Horizontal)
            volume = screen.query_one("#volume-section", Container)
            previous = screen.query_one("#btn-prev")
            progress = screen.query_one("#track-progress")
            volume_label = screen.query_one("#vol-label")
            return (
                controls.size.width,
                volume.size.width,
                previous.region.height,
                volume.region.bottom,
                progress.show_eta,
                volume_label.render().plain,
            )

    controls_width, volume_width, button_height, volume_bottom, show_eta, volume_text = asyncio.run(run())
    assert controls_width >= 90
    assert volume_width >= 90
    assert button_height >= 3
    assert volume_bottom < 30
    assert not show_eta
    assert volume_text == "Volume"


def test_mouse_clicks_dispatch_transport_and_volume_actions(monkeypatch) -> None:
    calls = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, args):
            calls.append(args)
            return "title=Track\nartist=Artist\n"

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            await pilot.pause()
            calls.clear()
            assert await pilot.click("#btn-prev")
            assert await pilot.click("#btn-vol-up")
            await pilot.pause()

    asyncio.run(run())
    assert ["shell", "input", "keyevent", "88"] in calls
    assert ["shell", "input", "keyevent", "24"] in calls


def test_mouse_click_selects_a_discovered_device(monkeypatch) -> None:
    selected = _device("192.168.1.20:5555")
    targets = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    def fake_connect(_client, target):
        targets.append(target)
        return selected

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [selected])
    monkeypatch.setattr(tui, "adb_connect", fake_connect)

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert await pilot.click("#device-1")
            await pilot.pause()

    asyncio.run(run())
    assert targets == ["192.168.1.20:5555"]


def test_selecting_a_search_album_browses_tracks_without_launching_and_escape_restores_selection(monkeypatch) -> None:
    launched: list[str] = []

    class FakeYTMusicService:
        async def album(self, browse_id: str) -> list[MusicItem]:
            assert browse_id == "album-browse-id"
            return [first, second]

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    album = MusicItem(MusicItemType.ALBUM, "Album", browse_id="album-browse-id")
    first = MusicItem(MusicItemType.SONG, "Album opener", video_id="albumTrack1")
    second = MusicItem(MusicItemType.SONG, "Album closer", video_id="albumTrack2")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp(ytmusic_service=FakeYTMusicService())
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Search: Album", [album]))
            await screen._render_browser()

            await pilot.press("enter")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.ALBUM
            assert screen.navigator.current_state.title == "Album"
            assert screen.navigator.current_state.items == [first, second]

            await pilot.press("escape")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.SEARCH
            assert screen.navigator.current_state.title == "Search: Album"
            assert screen.navigator.current_state.selected_index == 0
            assert screen.query_one("#browser-list", tui.ListView).index == 0

    asyncio.run(run())
    assert launched == []


def test_selecting_a_search_playlist_browses_tracks_without_launching_and_escape_restores_selection(monkeypatch) -> None:
    launched: list[str] = []

    class FakeYTMusicService:
        async def playlist(self, playlist_id: str) -> list[MusicItem]:
            assert playlist_id == "playlist-id"
            return [first, second]

    playlist = MusicItem(MusicItemType.PLAYLIST, "Playlist", playlist_id="playlist-id")
    first = MusicItem(MusicItemType.SONG, "Playlist opener", video_id="playlist001")
    second = MusicItem(MusicItemType.SONG, "Playlist closer", video_id="playlist002")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))

    async def run() -> None:
        app = tui.YTMusicConnectApp(ytmusic_service=FakeYTMusicService())
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(BrowserViewType.SEARCH, "Search: Playlist", [playlist]))
            await screen._render_browser()

            await pilot.press("enter")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.PLAYLIST
            assert screen.navigator.current_state.title == "Playlist"
            assert screen.navigator.current_state.items == [first, second]

            await pilot.press("escape")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.SEARCH
            assert screen.navigator.current_state.title == "Search: Playlist"
            assert screen.navigator.current_state.selected_index == 0
            assert screen.query_one("#browser-list", tui.ListView).index == 0

    asyncio.run(run())
    assert launched == []


def test_selecting_a_takeout_album_browses_tracks_without_launching_and_escape_restores_selection(monkeypatch) -> None:
    launched: list[str] = []
    album = MusicItem(MusicItemType.ALBUM, "Takeout album", local_id="album-id", source=TakeoutLibrary.source)
    tracks = [
        MusicItem(MusicItemType.SONG, "Takeout album opener", video_id="takeoutA001", source=TakeoutLibrary.source),
        MusicItem(MusicItemType.SONG, "Takeout album closer", video_id="takeoutA002", source=TakeoutLibrary.source),
    ]

    class FakeTakeoutLibrary:
        available = False

        def album_tracks(self, album_id: str) -> list[MusicItem]:
            assert album_id == "album-id"
            return tracks

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))

    async def run() -> None:
        app = tui.YTMusicConnectApp(takeout_library=FakeTakeoutLibrary())
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(BrowserViewType.LIBRARY, "Album groups", [album]))
            await screen._render_browser()

            await pilot.press("enter")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.ALBUM
            assert screen.navigator.current_state.title == "Takeout album"
            assert screen.navigator.current_state.items == tracks

            await pilot.press("escape")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.LIBRARY
            assert screen.navigator.current_state.title == "Album groups"
            assert screen.navigator.current_state.selected_index == 0
            assert screen.query_one("#browser-list", tui.ListView).index == 0

    asyncio.run(run())
    assert launched == []


def test_selecting_a_takeout_playlist_browses_tracks_without_launching_and_escape_restores_selection(monkeypatch) -> None:
    launched: list[str] = []
    playlist = MusicItem(MusicItemType.PLAYLIST, "Takeout playlist", local_id="playlist-id", source=TakeoutLibrary.source)
    tracks = [
        MusicItem(MusicItemType.SONG, "Takeout playlist opener", video_id="takeoutP001", source=TakeoutLibrary.source),
        MusicItem(MusicItemType.SONG, "Takeout playlist closer", video_id="takeoutP002", source=TakeoutLibrary.source),
    ]

    class FakeTakeoutLibrary:
        available = False

        def playlist_tracks(self, playlist_id: str) -> list[MusicItem]:
            assert playlist_id == "playlist-id"
            return tracks

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(tui, "media_open_youtube_music_track", lambda _client, video_id: launched.append(video_id))

    async def run() -> None:
        app = tui.YTMusicConnectApp(takeout_library=FakeTakeoutLibrary())
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.navigator.replace(BrowserState(BrowserViewType.LIBRARY, "My Playlists", [playlist]))
            await screen._render_browser()

            await pilot.press("enter")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.PLAYLIST
            assert screen.navigator.current_state.title == "Takeout playlist"
            assert screen.navigator.current_state.items == tracks

            await pilot.press("escape")
            await pilot.pause()
            assert screen.navigator.current_state.kind is BrowserViewType.LIBRARY
            assert screen.navigator.current_state.title == "My Playlists"
            assert screen.navigator.current_state.selected_index == 0
            assert screen.query_one("#browser-list", tui.ListView).index == 0

    asyncio.run(run())
    assert launched == []


def test_queue_advances_when_android_track_metadata_differs_from_catalogue_title(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "Catalogue opener", video_id="albumTrack1")
    second = MusicItem(MusicItemType.SONG, "Catalogue closer", video_id="albumTrack2")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = app.screen
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first
            screen._active_queue_pre_launch_title = "Previous Android track"

            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Android opener title"))
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Android opener title"))
            screen._active_queue_confirmed_at = asyncio.get_running_loop().time() - 2.0
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Android closer title"))
            assert launched == []
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Android closer title"))

    asyncio.run(run())
    assert launched == ["albumTrack2"]


def test_queue_does_not_advance_when_android_repeats_a_different_catalogue_title(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "Catalogue opener", video_id="albumTrack1")
    second = MusicItem(MusicItemType.SONG, "Catalogue closer", video_id="albumTrack2")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = app.screen
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first
            screen._active_queue_pre_launch_title = "Previous Android track"

            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Android opener title"))
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Android opener title"))

    asyncio.run(run())
    assert launched == []


def test_queue_hands_off_before_android_native_autoplay_at_track_end(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1", duration="1:40")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first
            screen._active_queue_track_seen = True
            screen._active_queue_observed_title = "first"
            screen._active_queue_confirmed_at = asyncio.get_running_loop().time() - 2.0

            await screen._advance_queue_after_track_update(tui.TrackInfo(title="First", position_s=99.9))
            await asyncio.sleep(0.05)

    asyncio.run(run())
    assert launched == ["secondVideo"]


def test_queue_polling_does_not_postpone_an_existing_handoff_deadline(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first
            screen._active_queue_track_seen = True
            screen._active_queue_observed_title = "first"
            screen._active_queue_confirmed_at = asyncio.get_running_loop().time() - 2.0
            anchored = tui.TrackInfo(title="First", position_s=0.0, duration_s=0.35)

            await screen._advance_queue_after_track_update(anchored)
            await asyncio.sleep(0.05)
            await screen._advance_queue_after_track_update(anchored)
            await asyncio.sleep(0.08)

    asyncio.run(run())
    assert launched == ["secondVideo"]


def test_queue_stale_previous_position_cannot_immediately_skip_a_new_track(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1", duration="1:40")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first

            stale = tui.TrackInfo(title="First", position_s=200.0)
            await screen._advance_queue_after_track_update(stale)
            await asyncio.sleep(0.05)
            assert screen._queue_handoff_task is None

    asyncio.run(run())
    assert launched == []


def test_queue_does_not_handoff_while_the_active_track_is_paused(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen.playback_queue.enqueue(second)
            screen._active_queued_item = first
            paused = tui.TrackInfo(
                title="First",
                position_s=99.9,
                duration_s=100.0,
                is_playing=False,
            )

            await screen._advance_queue_after_track_update(paused)
            await asyncio.sleep(0.05)

    asyncio.run(run())
    assert launched == []


def test_queue_ignores_a_native_autoplay_title_before_the_requested_track(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    third = MusicItem(MusicItemType.SONG, "Third", video_id="thirdVideo1")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._last_track = tui.TrackInfo(title="First")
            screen._active_queued_item = first
            screen._active_queue_track_seen = True
            screen._active_queue_observed_title = "first"
            screen.playback_queue.enqueue(second)
            screen.playback_queue.enqueue(third)

            await screen._play_next_queued_track()
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Native autoplay"))
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Second"))

    asyncio.run(run())
    assert launched == ["secondVideo"]


def test_queue_requires_a_stable_end_transition_after_the_track_has_played(monkeypatch) -> None:
    launched: list[str] = []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    first = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
    second = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp()
        app._device = _device()
        async with app.run_test(size=(100, 30)):
            await app.push_screen("control")
            screen = cast(tui.MainScreen, app.screen)
            screen._active_queued_item = first
            screen._active_queue_track_seen = True
            screen._active_queue_observed_title = "first"
            screen.playback_queue.enqueue(second)

            await screen._advance_queue_after_track_update(None)
            await screen._advance_queue_after_track_update(None)
            assert launched == []

            screen._active_queue_confirmed_at = asyncio.get_running_loop().time() - 2.0
            await screen._advance_queue_after_track_update(None)
            assert launched == []
            await screen._advance_queue_after_track_update(None)
            # Even a persistent gap is not evidence that the track finished.
            assert launched == []
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Native successor"))
            assert launched == []
            await screen._advance_queue_after_track_update(tui.TrackInfo(title="Native successor"))

    asyncio.run(run())
    assert launched == ["secondVideo"]


def test_local_takeout_library_browses_and_launches_a_saved_song(monkeypatch) -> None:
    launched: list[str] = []

    class FakeTakeoutLibrary:
        available = True

        def root_sections(self):
            return [
                MusicSection(
                    "Imported library",
                    [
                        MusicItem(
                            MusicItemType.COLLECTION,
                            "Songs",
                            "1 track",
                            source="takeout",
                            local_id="songs",
                        )
                    ],
                ),
                MusicSection("Browse by song metadata", []),
                MusicSection("Playlists", []),
            ]

        def songs(self):
            return [
                MusicItem(
                    MusicItemType.SONG,
                    "Saved song",
                    "Artist  ·  Album",
                    video_id="savedSong01",
                    source="takeout",
                )
            ]

        def albums(self):
            return []

        def artists(self):
            return []

        def playlists(self):
            return []

    class FakeClient:
        def __init__(self, *_args, **_kwargs) -> None:
            self.device_serial = None

        def run(self, _args):
            return ""

    monkeypatch.setattr(tui, "find_adb", lambda **_: "/fake/adb")
    monkeypatch.setattr(tui, "AdbClient", FakeClient)
    monkeypatch.setattr(tui, "adb_devices", lambda _: [])
    monkeypatch.setattr(tui, "discover_local", lambda _: [])
    monkeypatch.setattr(
        tui,
        "media_open_youtube_music_track",
        lambda _client, video_id: launched.append(video_id),
    )

    async def run() -> None:
        app = tui.YTMusicConnectApp(takeout_library=FakeTakeoutLibrary())
        app._device = _device()
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen("control")
            await pilot.press("l")
            await pilot.pause()
            assert app.screen.query_one("#browser-title", Label).render().plain == "My Library"
            assert [section.title for section in app.screen.navigator.current_state.metadata] == [
                "Imported library",
                "YouTube Music · Online",
                "Browse by song metadata",
                "Playlists",
            ]
            assert await pilot.click("#browser-list MusicListItem")
            await pilot.pause()
            assert app.screen.query_one("#browser-list").query_one(tui.MusicListItem).music_item.title == "Saved song"
            assert await pilot.click("#browser-list MusicListItem")
            await pilot.pause()

    asyncio.run(run())
    assert launched == ["savedSong01"]
