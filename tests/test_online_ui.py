"""Exercise the normal keyboard path with no desktop credentials, network or device."""
import asyncio
from threading import Event
from unittest.mock import Mock

import pytest
from textual.widgets import Button, Input

from ytmusic_connect import browser_session, tui
from ytmusic_connect.library_fetch import Collection
from ytmusic_connect.ytmusic import MusicItem, MusicItemType


def item(title, key, kind=MusicItemType.SONG, available=True):
    video = key if kind == MusicItemType.SONG and available else None
    return MusicItem(kind, title, video_id=video, local_id=key, source='online')


def snapshot(new=False):
    from ytmusic_connect import online
    a, b = item('Alpha', 'abcdefghijk'), item('Beta', '12345678901')
    missing = item('Unavailable', 'abcdefghijl', available=False)
    sections = {
        'songs': Collection([b, a] if new else [a, b]),
        'liked': Collection([a], 'partial', 3), 'uploads': Collection([], 'empty'),
        'playlists': Collection([item('Mix', 'playlist:P', MusicItemType.PLAYLIST)]),
        'playlist:P': Collection([b, missing, b]),
        'albums': Collection([item('Record', 'album:A', MusicItemType.ALBUM)]),
        'album:A': Collection([a, b]),
        'artists': Collection([item('Artist', 'artist:A', MusicItemType.ARTIST)]),
        'artist:A': Collection([b]), 'subscriptions': Collection([], 'empty'),
        'previous:songs': Collection([b]),
    }
    return online.Snapshot('a' * 64, 100 + int(new), sections, {})


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(tui, 'find_adb', lambda **kw: '/bin/false')
    monkeypatch.setattr(tui, 'adb_devices', lambda client: [tui.Device('usb', 'device', 'usb')])
    monkeypatch.setattr(tui, 'adb_connect', lambda client, host: tui.Device(host, 'device', host))
    monkeypatch.setattr(tui, 'discover_mdns', lambda client: [])
    monkeypatch.setattr(tui.AdbClient, 'run', lambda *args: '')
    monkeypatch.setattr(tui, 'media_open_youtube_music_track', Mock())
    marker = browser_session._marker()
    marker.parent.mkdir(parents=True)
    marker.write_text('a' * 64)
    from ytmusic_connect import online
    monkeypatch.setattr(online, 'cached', lambda: snapshot())
    monkeypatch.setattr(online, 'sync', Mock(side_effect=browser_session.SignInRequired('Expired')))
    return tui.YTMusicConnectApp()


def test_library_without_device_expired_session_and_recovery(app):
    async def run():
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause(.15)
            bar = app.screen.query_one('#sync-online', Button)
            assert bar.content_region.height == 1 and 'library login' in bar.render_line(0).text
            await pilot.press('l')
            screen = app.screen
            assert isinstance(screen, tui.MainScreen)
            assert screen.navigator.current_state.selected_item.title == 'Songs'
            await pilot.press('down', 'enter')
            assert '1/3' in screen.navigator.current_state.message
            await pilot.press('escape')
            assert screen.navigator.current_state.selected_item.title == 'Liked songs'
            await pilot.press('down', 'enter', 'enter')
            assert [i.title for i in screen.navigator.current_state.items] == ['Alpha', 'Beta']
            await pilot.press('l')
            assert any(i.title == 'Earlier versions' for i in screen.navigator.current_state.items)
            await pilot.press('d')
            assert isinstance(app.screen, tui.DeviceScreen)
            tui.media_open_youtube_music_track.assert_not_called()
    asyncio.run(run())


def test_live_refresh_does_not_block_or_move_selection_and_queue_uses_cache(app, monkeypatch):
    from ytmusic_connect import online
    gate = Event()
    calls = []

    def sync(stop):
        calls.append(stop)
        gate.wait(8)
        return snapshot(new=True)

    monkeypatch.setattr(online, 'sync', sync)

    async def run():
        async with app.run_test(size=(100, 34)) as pilot:
            try:
                await pilot.press('1', 'l', 'enter', 'down', 'u')
                screen = app.screen
                assert len(calls) == 1
                assert screen.navigator.current_state.selected_item.title == 'Beta'
            finally:
                gate.set()
            await pilot.pause(.25)
            assert [i.title for i in screen.navigator.current_state.items] == ['Beta', 'Alpha']
            assert screen.navigator.current_state.selected_item.title == 'Beta'
            await pilot.press('p', 'enter')
            assert [i.title for i in screen.navigator.current_state.items] == ['Beta', 'Unavailable', 'Beta']
            assert await pilot.click('#collection-add-queue')
            assert [i.title for i in screen.playback_queue.items] == ['Beta', 'Beta']
            tui.media_open_youtube_music_track.assert_not_called()
            await pilot.press('/', 'u')
            assert screen.query_one('#search-input', Input).value == 'u' and len(calls) == 1
            await pilot.press('escape')
            assert await pilot.click('#sync-online')
            await pilot.pause(.1)
            assert len(calls) == 2
        assert all(stop() for stop in calls)
    asyncio.run(run())


def test_periodic_refresh_preserves_search_and_failure_keeps_cache(app, monkeypatch):
    from ytmusic_connect import online
    monkeypatch.setattr(online, 'INTERVAL', 0.15)
    sync = Mock(side_effect=browser_session.SessionError('Offline'))
    monkeypatch.setattr(online, 'sync', sync)

    async def run():
        async with app.run_test(size=(90, 28)) as pilot:
            await pilot.press('1', '/', 't')
            await pilot.pause(.45)
            assert sync.call_count >= 2
            assert app.screen.query_one('#search-input', Input).has_focus
            await pilot.press('escape', 'l', 'enter')
            assert app.screen.navigator.current_state.selected_item.title == 'Alpha'
    asyncio.run(run())
