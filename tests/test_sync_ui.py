"""Exercise the Downloads → preview → confirmed import path with no real services."""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from textual.widgets import Button, Label, Static

from ytmusic_connect import tui
from ytmusic_connect.takeout import TAKEOUT_DIRECTORY, TakeoutLibrary, import_takeout
from ytmusic_connect.ytmusic import (MusicItem, MusicItemType, YTMusicAuthenticationRequired,
                                    YTMusicError, YTMusicOAuthRequestRejected)


def export(folder: Path, title: str, video: str = 'firstVideo1') -> Path:
    root = folder / 'Takeout' / TAKEOUT_DIRECTORY
    tracks = root / 'music (library and uploads)' / 'music library songs.csv'
    tracks.parent.mkdir(parents=True, exist_ok=True)
    tracks.write_text('Video ID,Song Title,Album Title,Artist Name 1\n'
                      f'{video},{title},Album,Artist\n', encoding='utf-8')
    playlists = root / 'playlists' / 'playlists.csv'
    playlists.parent.mkdir(exist_ok=True)
    playlists.write_text('Playlist ID,Playlist title (original),Playlist video order,Playlist visibility\n')
    return root


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.delenv('XDG_DOWNLOAD_DIR', raising=False)
    monkeypatch.setattr(tui, 'find_adb', lambda **kw: '/bin/false')
    monkeypatch.setattr(tui, 'adb_devices', lambda client: [tui.Device('usb', 'device', 'usb')])
    monkeypatch.setattr(tui, 'adb_connect', lambda client, host: tui.Device(host, 'device', host))
    monkeypatch.setattr(tui, 'discover_mdns', lambda client: [])
    monkeypatch.setattr(tui.AdbClient, 'run', lambda *args: '')
    library = TakeoutLibrary(tmp_path / 'data/library.sqlite')
    return tmp_path / 'Downloads', library


def test_discover_folders_newest_first_skip_invalid_downloads(sandbox):
    from ytmusic_connect.sync import discover_exports
    downloads, _ = sandbox
    a = export(downloads / 'old', 'old')
    b = export(downloads, 'new')
    (downloads / 'Takeout.zip').write_bytes(b'Not read')
    (downloads / 'symlink').symlink_to(export(downloads.parent / 'elsewhere', 'else').parent)
    (downloads / 'partial' / TAKEOUT_DIRECTORY).mkdir(parents=True)
    os.utime(b, (2_000_000_000, 2_000_000_000))
    assert discover_exports() == [b, a]


def test_localized_downloads_and_no_shell_evaluation(sandbox):
    from ytmusic_connect.sync import discover_exports
    home = sandbox[0].parent
    config = home / 'config/user-dirs.dirs'
    config.parent.mkdir()
    root = export(home / 'Scaricati personali', 'Music')
    config.write_text('XDG_DOWNLOAD_DIR="$HOME/Scaricati personali"\n')
    assert discover_exports() == [root]
    config.write_text('XDG_DOWNLOAD_DIR="$HOME"\n')
    assert discover_exports() == []


def app_for(library):
    return tui.YTMusicConnectApp(takeout_library=library, ytmusic_service=SimpleNamespace(song_metadata_sync=lambda _: None))


def test_saved_albums_are_on_demand_and_separate_from_takeout(sandbox):
    downloads, library = sandbox
    import_takeout(export(downloads, 'Local song'), library.database)
    calls = []

    async def albums():
        calls.append('saved')
        return [MusicItem(MusicItemType.ALBUM, 'Online only', browse_id='online')]

    async def tracks(browse_id):
        calls.append(browse_id)
        return [MusicItem(MusicItemType.SONG, 'Track', video_id='firstVideo1')]

    async def run():
        app = app_for(library)
        app.ytmusic_service.library_albums = albums
        app.ytmusic_service.album = tracks
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press('1', 'l')
            screen = app.screen
            root = screen.navigator.current_state
            assert [i.title for i in root.items] == ['Songs', 'Saved albums', 'Artists', 'Album groups']
            assert calls == []
            await pilot.press('down', 'enter')
            await pilot.pause()
            assert screen.navigator.current_state.selected_item.title == 'Online only'
            await pilot.press('enter')
            assert screen.navigator.current_state.selected_item.title == 'Track'
            assert calls == ['saved', 'online'] and not screen.playback_queue.items
            await pilot.press('escape', 'escape')
            assert screen.navigator.current_state is root
            assert root.selected_item.title == 'Saved albums'
            await pilot.press('down', 'down', 'enter', 'enter')
            assert screen.navigator.current_state.selected_item.title == 'Local song'
            assert calls == ['saved', 'online']
    asyncio.run(run())


@pytest.mark.parametrize('error,hint', [
    (YTMusicAuthenticationRequired('private'), 'yt-auth'),
    (YTMusicOAuthRequestRejected('private'), 'rejected'),
    (YTMusicError('private'), 'retry'), (None, 'No saved albums')])
def test_online_albums_without_takeout_explain_unavailable_or_empty(sandbox, error, hint):
    async def albums():
        if error:
            raise error
        return []

    async def run():
        app = app_for(sandbox[1])
        app.ytmusic_service.library_albums = albums
        async with app.run_test() as pilot:
            await pilot.press('1', 'l')
            screen = app.screen
            assert screen.navigator.current_state.selected_item.title == 'Saved albums'
            assert await pilot.click('#browser-list MusicListItem')
            await pilot.pause()
            msg = screen.query_one('#browser-message', Label).render().plain
            assert hint in msg and 'private' not in msg
            await pilot.press('escape')
            assert screen.navigator.current_state.title == 'My Library'
    asyncio.run(run())


def test_leaving_saved_albums_ignores_late_results(sandbox):
    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        async def albums():
            started.set()
            await release.wait()
            return [MusicItem(MusicItemType.ALBUM, 'Late', browse_id='late')]

        app = app_for(sandbox[1])
        app.ytmusic_service.library_albums = albums
        async with app.run_test() as pilot:
            await pilot.press('1', 'l')
            screen = app.screen
            assert screen.navigator.current_state.selected_item.title == 'Saved albums'
            try:
                await asyncio.wait_for(pilot.press('enter'), 2)
                await asyncio.wait_for(started.wait(), 1)
                await pilot.press('escape')
            finally:
                release.set()
            await pilot.pause()
            assert screen.navigator.current_state.title == 'My Library'
            assert screen.navigator.current_state.selected_item.title == 'Saved albums'
    asyncio.run(run())


def test_choose_between_exports_and_ignore_non_zip_download(sandbox):
    from textual.widgets import Select
    downloads, library = sandbox
    downloads.mkdir()
    (downloads / 'Takeout.zip').write_bytes(b'Not read')

    async def run():
        app = app_for(library)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press('s')
            await pilot.pause()
            assert 'No extracted' in str(app.screen.query_one('#sync-detail', Static).content)
            assert app.screen.query_one('#sync-apply', Button).disabled
            await pilot.press('escape')
            one = export(downloads / 'one', 'First')
            two = export(downloads / 'two', 'Second')
            await pilot.press('s')
            await pilot.pause()
            selector = app.screen.query_one(Select)
            selector.value = one
            await pilot.pause()
            assert '+ First' in str(app.screen.query_one('#sync-detail', Static).content)
            selector.value = two
            await pilot.pause()
            assert '+ Second' in str(app.screen.query_one('#sync-detail', Static).content)
            assert await pilot.click('#sync-apply')
            await pilot.pause(.15)
            assert library.songs()[0].title == 'Second'
    asyncio.run(run())


def test_zip_discovery_and_confirmed_differential_update(sandbox, monkeypatch):
    from ytmusic_connect import sync
    from textual.widgets import Select
    downloads, library = sandbox
    inbox = downloads.parent / 'project/zip/takeouts'
    monkeypatch.setattr(sync, 'PROJECT_TAKEOUTS', inbox)
    inbox.mkdir(parents=True)
    downloads.mkdir()
    import_takeout(export(downloads.parent / 'first', 'Old'), library.database)
    root = export(downloads.parent / 'second', 'New', 'secondVideo')
    path = inbox / 'takeout-20261214.zip'
    with ZipFile(path, 'w') as archive:
        for file in root.rglob('*.csv'):
            archive.write(file, file.relative_to(root.parent.parent))
    copy = downloads / path.name
    copy.write_bytes(path.read_bytes())
    (downloads / 'unrelated.zip').write_bytes(path.read_bytes())
    (inbox / 'link.zip').symlink_to(copy)
    assert sync.discover_exports() == [path]
    path.unlink()
    assert sync.discover_exports() == [copy]
    path.write_bytes(copy.read_bytes())

    async def run():
        app = app_for(library)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press('s')
            await pilot.pause()
            assert app.screen.query_one(Select).value == path
            detail = str(app.screen.query_one('#sync-detail', Static).content)
            assert '+ New' in detail and '− Old' in detail
            await pilot.press('escape')
            assert library.songs()[0].title == 'Old'
            await pilot.press('s')
            await pilot.pause()
            assert await pilot.click('#sync-apply')
            await pilot.pause(.15)
            assert library.songs()[0].title == 'New'
            await pilot.press('s')
            await pilot.pause()
            assert app.screen.query_one('#sync-apply', Button).disabled
            assert 'No changes' in str(app.screen.query_one('#sync-detail', Static).content)
    asyncio.run(run())


def test_archive_scan_reuses_digests_but_not_for_replaced_zips(sandbox, monkeypatch):
    from ytmusic_connect import sync
    inbox = sync.PROJECT_TAKEOUTS
    inbox.mkdir(parents=True)
    first, second = inbox / 'first.zip', inbox / 'second.zip'
    with ZipFile(first, 'w') as archive:
        archive.writestr('entry', 'abc')
    second.write_bytes(first.read_bytes())
    calls = []
    digest = sync.hashlib.file_digest

    def counted(file, name):
        calls.append(file.name)
        return digest(file, name)

    monkeypatch.setattr(sync.hashlib, 'file_digest', counted)
    assert sync.discover_exports() == [first]
    assert sync.discover_exports() == [first]
    assert len(calls) == 2
    with ZipFile(second, 'w') as archive:
        archive.writestr('entry', 'xyz')
    os.utime(second, (2_000_000_000, 2_000_000_000))
    assert sync.discover_exports() == [second, first]
    assert len(calls) == 3


def test_takeout_bar_renders_a_clickable_label_before_and_after_connection(sandbox):
    async def run():
        app = app_for(sandbox[1])
        async with app.run_test(size=(80, 24)) as pilot:
            for connected in (False, True):
                if connected:
                    await pilot.press('1')
                bar = app.screen.query_one('#sync-takeout', Button)
                await bar.refresh_exports()
                await pilot.pause()
                assert bar.content_region.height == 1
                line = bar.render_line(0).text
                assert 'Takeout' in line and 'ZIP' in line and '(s)' in line
                assert await pilot.click('#sync-takeout')
                assert isinstance(app.screen, tui.SyncScreen)
                await pilot.press('escape')
    asyncio.run(run())


def test_offline_preview_cancel_then_apply(sandbox):
    downloads, library = sandbox
    export(downloads / 'extracted', 'Live [concert]')

    async def run():
        app = app_for(library)
        async with app.run_test(size=(88, 30)) as pilot:
            await pilot.pause(.15)
            assert 'Review' in str(app.screen.query_one('#sync-takeout', Button).label)
            await pilot.press('s')
            await pilot.pause()
            assert 'Live [concert]' in str(app.screen.query_one('#sync-detail', Static).content)
            await pilot.press('escape')
            assert not library.available
            assert await pilot.click('#sync-takeout')
            await pilot.pause()
            assert await pilot.click('#sync-apply')
            await pilot.pause(.15)
            assert isinstance(app.screen, tui.DeviceScreen)
            assert library.songs()[0].title == 'Live [concert]'
            assert library.imported_at.astimezone().date().isoformat() in str(app.screen.query_one('#sync-takeout', Button).label)
            await pilot.press('s')
            await pilot.pause()
            assert app.screen.query_one('#sync-apply', Button).disabled
            assert 'No changes' in str(app.screen.query_one('#sync-detail', Static).content)
    asyncio.run(run())


def test_running_app_detects_new_export_and_refreshes_library(sandbox):
    downloads, library = sandbox
    import_takeout(export(downloads.parent / 'initial', 'Old'), library.database)

    async def run():
        app = app_for(library)
        async with app.run_test(size=(100, 34)) as pilot:
            await pilot.press('1', 'l')
            await pilot.pause()
            bar = app.screen.query_one('#sync-takeout', Button)
            assert library.imported_at.astimezone().date().isoformat() in str(bar.label)
            root = export(downloads / 'new', 'New', 'secondVideo')
            await bar.refresh_exports()
            assert 'Review' in str(bar.label)
            await pilot.press('s')
            await pilot.pause()
            detail = str(app.screen.query_one('#sync-detail', Static).content)
            assert '+ New' in detail and '− Old' in detail
            export(root.parent.parent, 'Revised', 'secondVideo')
            assert await pilot.click('#sync-apply')
            await pilot.pause()
            assert 'changed since preview' in str(app.screen.query_one('#sync-detail', Static).content)
            assert library.songs()[0].title == 'Old'
            await pilot.press('escape', 's')
            await pilot.pause()
            assert await pilot.click('#sync-apply')
            await pilot.pause(.15)
            assert 'Review' not in str(bar.label)
            assert library.songs()[0].title == 'Revised'
            assert app.screen.navigator.current_state.title == 'My Library'
            assert not app.screen.playback_queue.items
    asyncio.run(run())
