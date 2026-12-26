"""Durability, safety and degraded-service behavior."""
import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from ytmusic_connect import cli, tui, ytmusic
from ytmusic_connect.devices import Device
from ytmusic_connect.ytmusic import MusicItem, MusicItemType, YTMusicError, YTMusicService


def test_queues_survive_restart_for_the_same_identity_only(monkeypatch):
    first = MusicItem(MusicItemType.SONG, 'One', video_id='firstVideo1')
    second = MusicItem(MusicItemType.SONG, 'Two', video_id='secondVideo')
    launches = []
    monkeypatch.setattr(tui, 'find_adb', lambda **kw: '/bin/false')
    def observed(*args):
        if not launches:
            return ''
        song = first if launches[-1] == first.video_id else second
        return f'TITLE={song.title}\nPlaybackState {{state=3, position=50}}'

    monkeypatch.setattr(tui.AdbClient, 'run', observed)
    monkeypatch.setattr(tui, 'media_open_youtube_music_track', lambda c, v: launches.append(v))

    async def run():
        for port, identity, expected in [(1001, 'a', []), (1002, 'b', []), (1003, 'a', [second]), (1004, 'a', [])]:
            target = f'192.0.2.1:{port}'
            device = Device(target, 'device', '192.0.2.1', f'adb:{identity}')
            monkeypatch.setattr(tui, 'adb_connect', lambda c, h: device)
            app = tui.YTMusicConnectApp(ip_hint=target)
            async with app.run_test() as pilot:
                # The screen is on the stack before its saved queue has loaded.
                assert app._connect_task is not None
                await asyncio.wait_for(app._connect_task, timeout=3)
                screen = app.screen
                assert isinstance(screen, tui.MainScreen)
                assert screen.is_mounted and screen._online()
                assert screen.playback_queue.items == expected
                assert screen._queue_handoff_task is None
                if port == 1001:
                    assert await screen._start_album_playback('Album', [first, second])
                if port == 1003:
                    assert launches == [first.video_id]
                    await pilot.press('n')
        assert launches == [first.video_id, second.video_id]
    asyncio.run(run())


def test_queue_store_rejects_malformed_items(tmp_path):
    from ytmusic_connect.queue import read_queue, write_queue
    path = tmp_path / 'queue.json'
    write_queue(path, [MusicItem(MusicItemType.VIDEO, 'Title', video_id='bad')])
    assert read_queue(path).items == []
    path.write_text('{')
    with pytest.raises(ValueError):
        read_queue(path)


def test_catalogue_deadline_does_not_wait_for_a_slow_read(monkeypatch):
    monkeypatch.setattr(ytmusic, 'CATALOGUE_TIMEOUT', .01, raising=False)
    service = YTMusicService(api=SimpleNamespace(search=lambda query: time.sleep(.15)))
    with pytest.raises(YTMusicError, match='timed out'):
        asyncio.run(service.search('anything'))


def test_diagnostics_rotate_without_raw_payload(tmp_path):
    from ytmusic_connect.diagnostics import diagnostics, log_failure
    path = tmp_path / 'events.log'
    with diagnostics(path, max_bytes=130):
        for _ in range(10):
            log_failure('monitor', OSError('private-payload'))
    assert path.with_suffix('.log.1').exists()
    assert 'OSError' in path.read_text()
    assert 'private-payload' not in path.read_text()


def test_unavailable_state_is_not_paused():
    track = tui._parse_media_session('TITLE=Something\nPlaybackState {state=BUFFERING(6)}')
    assert track is not None
    assert track.state.value == 'Buffering'
    assert not track.is_playing
    assert tui._duration_seconds('1:nan') == 0


def test_android_long_max_sentinels_are_not_real_timestamps():
    track = tui._parse_media_session('TITLE=Stream\nDURATION=9223372036854775807\n'
                                     'PlaybackState {state=3, position=9223372036854775807}')
    assert track is not None
    assert track.duration_str == track.position_str == '0:00'
    assert tui._duration_seconds('1e308:00') == 0


def test_background_metadata_stops_after_quit(monkeypatch, tmp_path):
    from threading import Event
    from ytmusic_connect.takeout import TakeoutLibrary

    library = TakeoutLibrary(tmp_path / 'library.sqlite')
    monkeypatch.setattr(TakeoutLibrary, 'available', True)
    monkeypatch.setattr(TakeoutLibrary, 'compatible', True)
    monkeypatch.setattr(library, 'missing_playlist_metadata_ids', lambda: ['firstVideo1', 'secondVideo'])
    monkeypatch.setattr(tui, 'find_adb', lambda **kw: '/bin/false')
    started, release = Event(), Event()
    calls = []

    def resolve(video_id):
        calls.append(video_id)
        started.set()
        release.wait(2)

    async def run():
        app = tui.YTMusicConnectApp(takeout_library=library, ytmusic_service=SimpleNamespace(song_metadata_sync=resolve))
        try:
            async with app.run_test():
                assert await asyncio.to_thread(started.wait, 1)
        finally:
            release.set()
        await asyncio.sleep(.05)
    asyncio.run(run())
    assert calls == ['firstVideo1']


def test_version_agrees_with_manifest():
    import tomllib
    from ytmusic_connect import __version__
    assert tomllib.loads(Path('pyproject.toml').read_text())['project']['version'] == __version__ == '0.2.0'
    assert __version__ in CliRunner().invoke(cli.main, ['--version']).output
