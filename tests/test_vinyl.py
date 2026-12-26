"""Exercise the normal screen and transport with isolated Android observations."""
import asyncio
from pathlib import Path
import shutil
from threading import Event

import pytest
from textual.widgets import Input, Label

from ytmusic_connect import tui
from ytmusic_connect.media import YTMUSIC_PACKAGE
from ytmusic_connect.ytmusic import MusicItem, MusicItemType


def song(title, key, artist='Artist'):
    return MusicItem(MusicItemType.SONG, title, artist, video_id=key, duration='3:00')


FIRST = song('Ocean', 'abcdefghijk')
SECOND = song('Two', 'abcd1234567')
OTHER = song('Midnight [mix]', '12345678901')


def observed(title='Ocean', state=3, position=30000, package=YTMUSIC_PACKAGE):
    details = f'package={package}\ntitle={title}\nartist=Artist\nduration=180000\n'
    if state is None:
        return details
    return details + f'PlaybackState {{state={state}, position={position}, speed=1.0, updated=100000}}\nYTMUSIC_CONNECT_UPTIME=105.00 2.0\n'


@pytest.fixture
def app(monkeypatch):
    class Transport:
        raw = observed()
        calls = []

        def __init__(self, path):
            self.device_serial = None

        def run(self, args):
            self.calls.append((self.device_serial, args))
            return self.raw if 'dumpsys' in args else ''

    monkeypatch.setattr(tui, 'AdbClient', Transport)
    monkeypatch.setattr(tui, '_adb_path', lambda: '/bin/false')
    monkeypatch.setattr(tui.DeviceScreen, 'on_mount', lambda self: None)
    monkeypatch.setattr(tui.MainScreen, '_start_monitor', lambda self: None)
    app = tui.YTMusicConnectApp()
    app._device = tui.Device('test-player', 'device', 'test-player')
    app.test_transport = Transport
    return app


def contents(widget):
    return '\n'.join(widget.render_line(y).text for y in range(widget.size.height))


@pytest.mark.parametrize('size', [(62, 22), (80, 24), (112, 36)])
def test_connected_player_uses_observations_and_real_pending_items(app, size):
    async def run():
        async with app.run_test(size=size) as pilot:
            queue = await app.queue_for_device(app._device)
            queue.items.extend([OTHER, SECOND, OTHER])
            await app.push_screen('control')
            await pilot.pause()
            screen = app.screen
            assert screen.query('#record-art'), 'missing connected Vinyl view'
            art = screen.query_one('#record-art')
            assert '▀' in contents(art) and art.size.height >= 8
            assert 'Vinyl' in contents(screen.query_one('#nav-vinyl'))
            assert 'Focus' in contents(screen.query_one('#nav-focus'))
            upcoming = screen.query_one('#up-next')
            text = contents(upcoming)
            assert 'UP NEXT' in text and '3 tracks' in text
            assert text.count('Midnight [mix]') == 2 and 'Two' in text
            assert 'Ocean' in contents(screen.query_one('#track-display'))
            assert '0:35' in contents(screen.query_one('#track-display'))
            assert 'Playing' in contents(screen.query_one('#playback-state'))
            assert screen.query_one('#status-bar').region.bottom <= size[1]
            assert screen.query_one('#btn-vol-up').content_region.height > 0
            before = list(art.strips)
            await pilot.pause(.3)
            assert art.strips != before and len(app.test_transport.calls) == 1
            await screen._observe(observed(state=2))
            await pilot.pause()
            before = list(art.strips)
            await pilot.pause(.3)
            assert art.strips == before
            assert await pilot.click('#nav-focus')
            await pilot.pause()
            assert not upcoming.display and contents(art).count('▀') > contents_from(before).count('▀')
            await pilot.press('escape')
            assert upcoming.display and queue.items == [OTHER, SECOND, OTHER]
            await pilot.press('1')
            assert art.mode == 'horizon' and '▀' in contents(art) and not upcoming.display
            await pilot.press('2')
            assert art.mode == 'vinyl' and upcoming.display
            assert [args[1] for _, args in app.test_transport.calls] == ['dumpsys']
            await pilot.press('space')
            assert ('test-player', ['shell', 'input', 'keyevent', '85']) in app.test_transport.calls
    asyncio.run(run())


def contents_from(strips):
    return ''.join(line.text for line in strips)


def test_small_selector_and_keyboard_help_fit_the_terminal(app):
    async def run():
        async with app.run_test(size=(46, 22)) as pilot:
            selector = app.screen
            devices = selector.query_one('#devices-list')
            selector._populate_dev_list([app._device], devices)
            await pilot.pause()
            assert selector.query_one('#device-1').region.right <= devices.region.right
            assert 'YTMUSIC' in contents(selector.query_one('.title'))
            await app.push_screen('control')
            await pilot.press('?')
            dialog = app.screen.query_one('#help-dialog')
            assert 0 <= dialog.region.x and dialog.region.right <= 46
            await pilot.press('pagedown')
            await pilot.pause(.2)
            assert dialog.scroll_y > 0
            await pilot.press('escape')
            assert app.screen.query_one('#record-art').display
    asyncio.run(run())


def test_first_queue_visit_goes_back_to_vinyl_instead_of_an_empty_search(app):
    async def run():
        async with app.run_test() as pilot:
            await app.push_screen('control')
            await pilot.press('c', 'escape')
            assert app.screen.query_one('#up-next').display
    asyncio.run(run())


def test_compact_navigation_and_queue_overflow_survive_resize(app):
    async def run():
        async with app.run_test(size=(62, 22)) as pilot:
            queue = await app.queue_for_device(app._device)
            queue.items.extend([FIRST, SECOND] * 60)
            await app.push_screen('control')
            screen = app.screen
            await screen._observe(observed(state=2))
            for width in (62, 46, 80, 108):
                await pilot.resize_terminal(width, 22)
                await pilot.pause()
                for key in ('home', 'search', 'library', 'playlists', 'queue', 'help'):
                    button = screen.query_one('#nav-' + key)
                    assert button.region.right <= width - 1
                    assert button.label.plain in contents(button)
                assert 'test-player' in contents(screen.query_one('#dev-label'))
                assert screen.query_one('#status-bar').region.bottom <= 22
                if width >= 62:
                    assert 'more' in contents(screen.query_one('#up-next'))
                assert '▀' in contents(screen.query_one('#record-art'))
            assert screen.focused is None
            assert await pilot.click('#nav-help')
            assert isinstance(app.screen, tui.HelpScreen)
    asyncio.run(run())


def test_long_metadata_keeps_the_time_visible_when_paused(app):
    async def run():
        app.test_transport.raw = observed('Søng mix ' + '波' * 70, state=2)
        async with app.run_test(size=(100, 30)) as pilot:
            await app.push_screen('control')
            for width in (100, 46, 80):
                await pilot.resize_terminal(width, 24)
                await pilot.pause()
                text = contents(app.screen.query_one('#track-display'))
                assert 'Søng mix' in text and 'Artist' in text and '0:30 / 3:00' in text
    asyncio.run(run())


def test_background_queue_refresh_cannot_steal_focus_or_send_commands(app):
    async def run():
        async with app.run_test(size=(94, 32)) as pilot:
            await app.push_screen('control')
            screen = app.screen
            await screen._append_pending([FIRST, SECOND])
            await pilot.press('c', 'down')
            assert screen.navigator.current_state.selected_item == SECOND
            await pilot.press('f')
            assert not screen.query_one(tui.BrowserPane).display
            await screen._refresh_queue_view_if_open()
            await pilot.press('enter', 'a', 'x', 'ctrl+up', 'down')
            assert screen.playback_queue.items == [FIRST, SECOND]
            assert not screen.query_one(tui.BrowserPane).display
            await pilot.press('f')
            assert screen.query_one(tui.BrowserPane).display
            assert screen.navigator.current_state.selected_item == SECOND
            await pilot.press('v', 'escape')
            assert screen.navigator.current_state.selected_item == SECOND
            assert screen.query_one('#browser-list').has_focus
            await pilot.press('/', 'v', 'f', '1', '2', '3', 'n')
            assert screen.query_one('#search-input', Input).value == 'vf123n'
            assert not any('start' in args or 'keyevent' in args for _, args in app.test_transport.calls)
    asyncio.run(run())


def test_no_motion_for_missing_state_pause_buffering_or_disconnect(app):
    async def run():
        async with app.run_test() as pilot:
            await app.push_screen('control')
            screen = app.screen
            assert screen.query('#record-art')
            art = screen.query_one('#record-art')
            for raw in (observed(state=None), observed(state=6), observed(state=2), ''):
                await screen._observe(raw)
                await pilot.pause()
                assert not art.moving
            assert 'No active media' in contents(screen.query_one('#track-display'))
            await screen._observe(observed())
            assert art.moving
            await screen._connection_lost(OSError('offline'))
            assert not art.moving and art.track is None
            assert 'Connection error' in screen.query_one('#playback-state', Label).render().plain
            await pilot.resize_terminal(46, 22)
            await pilot.press('f')
            await pilot.pause()
            assert '▀' in contents(art) and 'Back' in contents(screen.query_one('#nav-focus'))
            assert screen.query_one('#status-bar').region.bottom <= 22
    asyncio.run(run())


def test_library_uses_square_art_and_returns_from_focus_without_reset(app):
    async def run():
        async with app.run_test(size=(105, 34)) as pilot:
            await app.push_screen('control')
            screen = app.screen
            await pilot.press('3')
            assert screen.navigator.current_state.kind == tui.BrowserViewType.LIBRARY
            state = tui.BrowserState(tui.BrowserViewType.SEARCH, 'Matches', [FIRST, OTHER], selected_index=1)
            screen.navigator.replace(state)
            await screen._render_browser()
            await pilot.pause()
            art = screen.query_one('#record-art')
            assert art.mode == 'cover' and '▀' in contents(art)
            await pilot.press('f', 'escape')
            assert screen.navigator.current_state is state and state.selected_index == 1
            assert screen.query_one('#browser-list').has_focus
            await pilot.press('2')
            assert art.track.title == 'Ocean' and not screen.query_one(tui.BrowserPane).display
            await pilot.press('escape')
            assert state.selected_index == 1 and screen.query_one('#browser-list').index == 1
            assert await pilot.click('#nav-vinyl')
            assert await pilot.click('#up-next')
            assert screen.navigator.current_state.kind == tui.BrowserViewType.QUEUE
    asyncio.run(run())


def test_no_device_no_turntable_or_player_actions(app):
    async def run():
        app._device = None
        async with app.run_test() as pilot:
            await app.push_screen(tui.MainScreen(browse_only=True))
            screen = app.screen
            await pilot.press('2', 'v', 'f', '1', 'n')
            assert screen.query_one(tui.BrowserPane).display
            assert not screen.query_one('#visual-nav').display
            assert not screen.query_one('#nav-vinyl').region.height
            assert not screen.query_one('#record-art').display
            assert not screen.query_one(tui.PlayerBar).display
            assert not app.test_transport.calls
    asyncio.run(run())


def test_repeated_android_anchor_does_not_restart_the_display_clock():
    from ytmusic_connect.visualizer import DisplayClock

    clock = DisplayClock()
    track = tui.TrackInfo(title='Song', position_s=18, duration_s=40, speed=1.5)
    clock.observe(track, 10)
    assert clock.position(12) == 21
    clock.observe(track, 12)
    assert clock.position(14) == 24
    assert clock.position(100) == 40
    paused = tui.TrackInfo(title='Song', position_s=20, duration_s=40, is_playing=False)
    clock.observe(paused, 100)
    assert clock.position(200) == 20
    clock.observe(tui._parse_media_session(observed()), 201)
    assert clock.position(202) == 36
    clock.observe(None, 203)
    assert clock.position(204) == 0


def test_slow_artwork_only_for_confirmed_track_cannot_replace_new_song(app, monkeypatch):
    from ytmusic_connect import artwork

    started, release = Event(), Event()
    calls = []

    def load(item):
        calls.append(item.video_id)
        if item == FIRST:
            started.set()
            release.wait(5)
            return artwork.Sleeve((('#ff3333',),))
        return artwork.Sleeve((('#33ffff',),))

    monkeypatch.setattr(artwork, 'load_track_cover', load)

    async def run():
        app.test_transport.raw = observed('Different')
        async with app.run_test() as pilot:
            await app.push_screen('control')
            screen = app.screen
            try:
                await screen._request_playback(FIRST)
                await pilot.pause()
                assert calls == []
                await screen._observe(observed())
                assert await asyncio.to_thread(started.wait, 1)
                await pilot.press('f')
                art = screen.query_one('#record-art')
                assert art.mode == 'focus'
                app.test_transport.raw = observed('Two')
                await screen._request_playback(SECOND)
                await pilot.pause(.15)
                assert art.cover.pixels[0][0] == '#33ffff'
            finally:
                release.set()
            await pilot.pause(.2)
            assert calls == [FIRST.video_id, SECOND.video_id]
            assert art.cover.pixels[0][0] == '#33ffff'
            assert screen.query_one('#track-display').render().plain.startswith('Two')
            await screen._observe(observed('Two', package='other.player'))
            assert art.cover.pixels[0][0] != '#33ffff'
    asyncio.run(run())


def test_same_title_different_artist_does_not_fetch_unrelated_artwork(app, monkeypatch):
    from ytmusic_connect import artwork

    calls = []
    monkeypatch.setattr(artwork, 'load_track_cover', lambda item: calls.append(item))

    async def run():
        async with app.run_test() as pilot:
            await app.push_screen('control')
            await app.screen._request_playback(song('Ocean', 'abcdefghijk', 'Someone else'))
            await pilot.pause(.1)
            assert not calls
    asyncio.run(run())


@pytest.mark.skipif(not shutil.which('magick'), reason='optional ImageMagick 7')
def test_local_sleeve_takes_precedence_and_no_network_for_bad_metadata(monkeypatch, tmp_path):
    from ytmusic_connect import artwork
    import subprocess

    seen = []
    monkeypatch.setattr(artwork, '_download', lambda url: seen.append(url))
    base = Path(tmp_path) / 'config'
    monkeypatch.setenv('XDG_CONFIG_HOME', str(base))
    folder = base / 'ytmusic-connect/covers'
    folder.mkdir(parents=True)
    target = folder / f'{FIRST.video_id}.png'
    subprocess.run(['magick', '-size', '64x64', 'xc:#12db8e', str(target)], check=True)
    cover = artwork.load_track_cover(FIRST)
    assert cover is not None and cover.pixels[0][0] == '#12db8e'
    assert artwork.load_track_cover(song('Invalid', '../bad')) is None
    assert not seen
    assert not artwork.public_image('https://i.ytimg.com.evil.example/image')
    assert not artwork.public_image('https://foo@i.ytimg.com/image')
    assert not artwork.public_image('http://i.ytimg.com/image')
    assert artwork.public_image('https://lh3.googleusercontent.com/a=b')
    assert artwork.public_image('https://yt3.googleusercontent.com/abc=w120-h120-s-l90-rj')


@pytest.mark.skipif(not shutil.which('magick'), reason='optional ImageMagick 7')
def test_load_track_cover_falls_back_to_hqdefault_on_primary_failure(monkeypatch, tmp_path):
    from ytmusic_connect import artwork
    import subprocess

    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.delenv('YTMUSIC_CONNECT_OFFLINE_ART', raising=False)
    jpeg_bytes = subprocess.run(
        ['magick', '-size', '64x64', 'xc:#22aaee', 'jpeg:-'],
        stdout=subprocess.PIPE,
        check=True,
    ).stdout

    attempted = []

    def fake_download(url):
        attempted.append(url)
        if 'yt3.googleusercontent.com' in url:
            return b'RIFF\x00\x00\x00\x00WEBP'  # Unsupported format -> triggers fallback
        return jpeg_bytes

    monkeypatch.setattr(artwork, '_download', fake_download)
    item = MusicItem(
        MusicItemType.SONG,
        'Ocean',
        'Artist',
        video_id='abcdefghijk',
        thumbnail_url='https://yt3.googleusercontent.com/thumb=w120-h120-s-l90-rj',
    )
    cover = artwork.load_track_cover(item, size=96)
    assert cover is not None
    assert len(cover.pixels) == 96
    assert attempted == [
        'https://yt3.googleusercontent.com/thumb=w120-h120-s-l90-rj',
        'https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg',
    ]


def test_cover_transport_is_anonymous_bounded_and_never_redirects(monkeypatch):
    from unittest.mock import MagicMock
    from ytmusic_connect import artwork

    session = MagicMock()
    session.__enter__.return_value = session
    response = session.get.return_value.__enter__.return_value
    response.headers = {}
    response.status_code = 200
    monkeypatch.setattr(artwork.requests, 'Session', lambda: session)
    assert artwork._download('https://somewhere.invalid/image') is None
    session.get.assert_not_called()
    url = 'https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg'
    response.iter_content.return_value = [b'first', b'second']
    assert artwork._download(url) == b'firstsecond'
    assert session.trust_env is False and not session.get.call_args.kwargs['allow_redirects']
    response.iter_content.return_value = [b'x' * 32768] * 65
    assert artwork._download(url) is None
    response.status_code = 302
    response.iter_content.reset_mock()
    assert artwork._download(url) is None
    response.iter_content.assert_not_called()
