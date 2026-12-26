"""Read-only provider, real SQLite, no personal data, no desktop keyring."""
from contextlib import contextmanager, closing
import sqlite3
from unittest.mock import Mock

from click.testing import CliRunner
import pytest
import requests
from ytmusicapi import YTMusic

from ytmusic_connect import browser_session as session
from ytmusic_connect.cli import main
from ytmusic_connect.library_fetch import fetch

A = {'videoId': 'abcdefghijk', 'title': 'Alpha', 'artists': [{'id': 'UC1', 'name': 'One'}]}
B = {'videoId': '12345678901', 'title': 'Beta'}
C = {'videoId': '12345678902', 'title': 'Gamma'}


@pytest.fixture
def api(monkeypatch):
    marker = session._marker()
    marker.parent.mkdir(parents=True)
    marker.write_text('a' * 64)
    api = Mock(spec=YTMusic)
    api.get_library_songs.return_value = [A, B]
    api.get_library_albums.return_value = [{'browseId': 'MPRE1', 'title': 'Record'}]
    api.get_album.return_value = {'tracks': [B, A]}
    api.get_library_artists.return_value = [{'artist': 'One', 'browseId': 'UC1'}]
    api.get_library_subscriptions.return_value = [{'artist': 'Two', 'browseId': 'UC2'}]
    api.get_library_upload_songs.return_value = []
    api.get_liked_songs.return_value = {'tracks': [A], 'trackCount': 3}
    api.get_library_playlists.return_value = [{'playlistId': 'P', 'title': 'Mix', 'owned': True}]
    api.get_playlist.return_value = {'tracks': [B, A, B], 'trackCount': 3}

    @contextmanager
    def connect(should_stop=lambda: False):
        yield api, marker.read_text()
    monkeypatch.setattr(session, 'connect', connect)
    return api


def ids(snapshot, key):
    return [i.title for i in snapshot.sections[key].items]


def test_library_cli_is_opt_in():
    runner = CliRunner()
    result = runner.invoke(main, ['library', 'status'])
    assert result.exit_code == 0 and 'library login' in result.output
    result = runner.invoke(main, ['library', 'sync'])
    assert result.exit_code and 'library login' in result.output
    assert not session.directory().exists()


def test_first_sync_offline_reopen_status_and_profile_isolation(api):
    from ytmusic_connect import online
    sync = online.sync()
    assert 'partial' in sync.summary.lower()
    assert '1/3' in sync.describe('liked')
    assert ids(sync, 'playlist:P') == ['Beta', 'Alpha', 'Beta']
    assert ids(online.cached(), 'album:MPRE1') == ['Beta', 'Alpha']
    assert ids(online.cached(), 'artist:UC1') == ['Alpha']
    assert online.cached().sections['uploads'].status == 'empty'
    assert 'owned' in sync.sections['playlists'].items[0].subtitle.lower()
    assert online.database().stat().st_mode & 0o777 == 0o600
    calls = len(api.method_calls)
    result = CliRunner().invoke(main, ['library', 'status'])
    assert result.exit_code == 0 and '1/3' in result.output and 'Songs' in result.output
    assert len(api.method_calls) == calls
    session._marker().write_text('b' * 64)
    assert online.cached() is None
    session._marker().unlink()
    assert online.cached() is None


def test_differential_preserves_rows_and_quarantines_missing_occurrences(api, monkeypatch):
    from ytmusic_connect import online
    clock = [1000]
    monkeypatch.setattr(online, 'now', lambda: clock[0])
    online.sync()
    with closing(sqlite3.connect(online.database())) as db:
        db.execute("CREATE TRIGGER protect BEFORE UPDATE ON collections WHEN OLD.name='albums' "
                   "BEGIN SELECT RAISE(ABORT,'unchanged row'); END")
    api.get_library_songs.return_value = [A, C]
    api.get_playlist.return_value = {'tracks': [A, B], 'trackCount': 2}
    first = online.sync()
    assert ids(first, 'songs') == ['Alpha', 'Gamma', 'Beta']
    assert ids(first, 'playlist:P') == ['Beta', 'Alpha', 'Beta']
    assert first.sections['playlist:P'].status == 'pending'
    assert online.sync().sections['songs'].status == 'pending'
    clock[0] += 1900
    second = online.sync()
    assert ids(second, 'songs') == ['Alpha', 'Gamma']
    assert ids(second, 'playlist:P') == ['Alpha', 'Beta']
    assert second.sections['playlist:P'].status == 'ok'
    assert ids(online.cached(), 'previous:playlist:P') == ['Beta', 'Alpha', 'Beta']
    api.get_playlist.return_value = {'tracks': [B, A], 'trackCount': 2}
    assert ids(online.sync(), 'playlist:P') == ['Beta', 'Alpha']


def test_partial_empty_error_and_return_of_missing_rows(api):
    from ytmusic_connect import online
    online.sync()
    api.get_library_songs.return_value = [B]
    assert online.sync().sections['songs'].status == 'pending'
    api.get_library_songs.return_value = [B, A]
    api.get_library_playlists.return_value = []
    api.get_library_albums.side_effect = ValueError('sensitive')
    api.get_liked_songs.return_value = {'tracks': [C], 'trackCount': 3}
    current = online.sync()
    assert current.sections['songs'].status == 'ok'
    assert ids(current, 'albums') == ['Record'] and current.sections['albums'].status == 'error'
    assert ids(current, 'playlists') == ['Mix'] and 'kept' in current.describe('playlists')
    assert ids(current, 'playlist:P') == ['Beta', 'Alpha', 'Beta']
    assert 'Alpha' in ids(current, 'liked')
    assert 'sensitive' not in repr(current)


def test_failed_pass_does_not_replace_cache_or_leak_details(api):
    from ytmusic_connect import online
    online.sync()
    before = online.database().read_bytes()
    api.get_library_songs.return_value = [C]
    for status in (401, 403, 429, 503):
        response = requests.Response()
        response.status_code = status
        api.get_playlist.side_effect = requests.HTTPError('sensitive', response=response)
        result = CliRunner().invoke(main, ['library', 'sync'])
        assert result.exit_code and 'sensitive' not in result.output
        if status in (401, 403):
            assert 'library login' in result.output
        assert online.database().read_bytes() == before
    with pytest.raises(session.SessionError):
        online.sync(lambda: True)
    with online.exclusive(), pytest.raises(session.SessionError, match='progress'):
        online.sync()


def test_interrupted_first_publication_is_retriable(api):
    from ytmusic_connect import online
    stop = Mock(side_effect=[False, True])
    with pytest.raises(InterruptedError):
        online._publish(session.profile(), fetch(api), stop)
    assert online.cached() is None
    assert online.sync() == online.cached()


@pytest.mark.parametrize('status', [404, 410])
def test_disappeared_collection_does_not_block_other_updates(api, status):
    from ytmusic_connect import online
    online.sync()
    response = requests.Response()
    response.status_code = status
    api.get_playlist.side_effect = requests.HTTPError('not shown', response=response)
    api.get_album.side_effect = requests.HTTPError('not shown', response=response)
    api.get_library_songs.return_value = [A, B, C]
    current = online.sync()
    assert ids(current, 'songs') == ['Alpha', 'Beta', 'Gamma']
    assert ids(current, 'playlist:P') == ['Beta', 'Alpha', 'Beta']
    assert ids(current, 'album:MPRE1') == ['Beta', 'Alpha']
    assert current.sections['playlist:P'].status == current.sections['album:MPRE1'].status == 'error'
    api.get_library_songs.side_effect = requests.HTTPError('not shown', response=response)
    with pytest.raises(session.SessionError):
        online.sync()
    assert online.cached() == current


def test_current_warnings_do_not_include_recovery_only_playlists(api, monkeypatch):
    from ytmusic_connect import online
    clock = [1000]
    monkeypatch.setattr(online, 'now', lambda: clock[0])
    api.get_liked_songs.return_value = {'tracks': [A], 'trackCount': 1}
    online.sync()
    api.get_playlist.return_value = {'tracks': [], 'trackCount': 0}
    assert 'Mix: Empty response · kept 3' in online.sync().report()
    api.get_library_playlists.return_value = [{'playlistId': 'other', 'title': 'New'}]
    api.get_playlist.return_value = {'tracks': [B], 'trackCount': 1}
    assert 'empty response' in online.sync().summary
    clock[0] += online.CONFIRM_AFTER
    current = online.sync()
    assert ids(current, 'previous:playlists') == ['New', 'Mix']
    assert ids(current, 'playlist:P') == ['Beta', 'Alpha', 'Beta']
    assert 'empty response' not in current.summary


def test_rollback_of_failed_publish_and_unverified_empties(api):
    from ytmusic_connect import online
    data = fetch(api)
    online.sync()
    with closing(sqlite3.connect(online.database())) as db:
        db.execute("CREATE TRIGGER stop BEFORE UPDATE ON collections WHEN OLD.name='playlist:P' "
                   "BEGIN SELECT RAISE(ABORT,'stop'); END")
    api.get_library_songs.return_value = [C, B, A]
    api.get_playlist.return_value = {'tracks': [A, B, B], 'trackCount': 3}
    with pytest.raises(session.SessionError):
        online.sync()
    assert online.cached().sections['songs'] == data['songs']
    session._marker().write_text('d' * 64)
    for method in ('get_library_songs', 'get_library_artists', 'get_library_subscriptions',
                   'get_library_playlists', 'get_library_albums'):
        getattr(api, method).return_value = []
    api.get_liked_songs.return_value = {'tracks': [], 'trackCount': 0}
    with pytest.raises(session.SessionError):
        online.sync()
    assert online.cached() is None


def test_check_compares_ordered_takeout_tracks_without_guessing_from_partial_lists(api):
    from ytmusic_connect import online
    from ytmusic_connect.takeout import default_takeout_database_path
    path = default_takeout_database_path()
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("CREATE TABLE songs(video_id,title); CREATE TABLE playlists(playlist_id,title); "
                         "CREATE TABLE playlist_tracks(playlist_id,position,video_id); "
                         "INSERT INTO playlists VALUES ('P','Mix');")
        db.executemany("INSERT INTO playlist_tracks VALUES ('P',?,?)",
                       enumerate(item['videoId'] for item in (B, A, B)))
    before = path.read_bytes()
    for rows, count, label in [([B, A, B], 3, 'identical'), ([B, B, A], 3, 'order only'),
                               ([B, A], 2, '0 added, 1 missing'), ([B, A], 3, 'inconclusive')]:
        api.get_playlist.return_value = {'tracks': rows, 'trackCount': count}
        report = online.check(details=True)
        assert 'Songs: 2' in report.splitlines()
        assert f'Mix: {label}' in report
    api.get_playlist.side_effect = [{'tracks': [B, A, B], 'trackCount': 3}, {'tracks': [A], 'trackCount': 1}]
    assert 'Mix: inconclusive' in online.check(details=True)
    assert path.read_bytes() == before and not online.database().exists()


def test_cli_login_check_logout_and_no_automatic_diagnostic_writes(api, monkeypatch):
    from ytmusic_connect import online
    from ytmusic_connect.takeout import default_takeout_database_path
    path = default_takeout_database_path()
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("CREATE TABLE songs(video_id,title); CREATE TABLE playlists(playlist_id,title); "
                         "CREATE TABLE playlist_tracks(playlist_id,position,video_id); "
                         "INSERT INTO songs VALUES ('12345678902','Gamma');")
    before = path.read_bytes()
    setup = Mock()
    monkeypatch.setattr(session, 'configure', setup)
    runner = CliRunner()
    result = runner.invoke(main, ['library', 'login'])
    assert result.exit_code == 0 and setup.called and online.cached()
    saved = online.database().read_bytes()
    api.get_library_songs.side_effect = [[B], [A]]
    result = runner.invoke(main, ['library', 'check', '--details'])
    assert result.exit_code == 0 and 'Songs: changed' in result.output
    assert 'Gamma' in result.output and 'Mix' in result.output and '1/3' in result.output
    assert path.read_bytes() == before and online.database().read_bytes() == saved
    logout = Mock()
    monkeypatch.setattr(session, 'forget', logout)
    assert runner.invoke(main, ['library', 'logout']).exit_code == 0 and logout.called
