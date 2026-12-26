"""One read-only library pass against synthetic responses only."""
from unittest.mock import Mock

import pytest
from ytmusicapi import YTMusic

from ytmusic_connect.library_fetch import Collection, fetch
from ytmusic_connect.ytmusic import MusicItem, MusicItemType

FIRST = {'title': 'First', 'videoId': 'abcdefghijk'}
SECOND = {'title': 'Second', 'videoId': '9876543210_'}


@pytest.fixture
def api():
    client = Mock(spec=YTMusic)
    client.get_library_songs.return_value = []
    client.get_library_albums.return_value = []
    client.get_library_artists.return_value = []
    client.get_library_subscriptions.return_value = []
    client.get_liked_songs.return_value = {'tracks': [], 'trackCount': 0}
    client.get_library_upload_songs.return_value = []
    client.get_library_playlists.return_value = []
    return client


def test_fetch_reads_each_section_once_without_limits_and_recognizes_empty_lists(api):
    result = fetch(api)
    assert result == {
        'songs': Collection([], 'empty'),
        'albums': Collection([], 'empty'),
        'artists': Collection([], 'empty'),
        'subscriptions': Collection([], 'empty'),
        'liked': Collection([], 'empty', 0),
        'uploads': Collection([], 'empty'),
        'playlists': Collection([], 'empty'),
    }
    for method in (api.get_library_songs, api.get_library_albums, api.get_library_artists,
                   api.get_library_subscriptions, api.get_liked_songs,
                   api.get_library_upload_songs, api.get_library_playlists):
        method.assert_called_once_with(limit=None)
    assert len(api.method_calls) == len(result)


def test_normalized_tracks_keep_only_display_and_playback_fields(api):
    api.get_library_songs.return_value = [{
        **FIRST, 'artists': [{'name': 'Alice'}], 'duration': '1:02',
        'thumbnails': [{'url': 'https://private/image'}], 'feedbackTokens': {'add': 'private'},
        'playlistId': 'private', 'browseId': 'https://private', 'setVideoId': 'private',
    }]
    api.get_library_upload_songs.return_value = [{**SECOND, 'resultType': 'video'}]
    result = fetch(api)
    assert result['songs'] == Collection([MusicItem(
        MusicItemType.SONG, 'First', 'Alice', video_id='abcdefghijk', duration='1:02',
        source='online', local_id='abcdefghijk',
    )])
    assert result['uploads'] == Collection([MusicItem(
        MusicItemType.VIDEO, 'Second', video_id='9876543210_', source='online', local_id='9876543210_',
    )])
    assert 'private' not in repr(result)


def test_unavailable_keeps_identity_and_credit_but_cannot_be_played(api):
    api.get_library_songs.return_value = [{**FIRST, 'artists': [{'name': 'A'}], 'isAvailable': False}]
    songs = fetch(api)['songs']
    assert songs.status == 'ok'
    track, = songs.items
    assert track.local_id == FIRST['videoId'] and track.video_id is None
    assert 'A' in track.subtitle and 'unavailable' in track.subtitle.lower()


@pytest.mark.parametrize('bad', [None, {}, {'videoId': 5}, {'videoId': 'short'},
                                 {'videoId': ' abcdefghijk'}, {'videoId': 'abcdefghij!'}, FIRST])
def test_bad_or_duplicate_track_id_marks_partial_without_losing_valid_songs(api, bad):
    api.get_library_songs.return_value = [FIRST, bad, SECOND]
    songs = fetch(api)['songs']
    assert songs.status == 'partial'
    assert [item.local_id for item in songs.items] == [FIRST['videoId'], SECOND['videoId']]


def test_saved_album_and_playlist_use_distinct_keys_and_keep_ordered_repeats(api):
    api.get_library_albums.return_value = [{
        'browseId': 'MPRE_1', 'playlistId': 'OLAK', 'title': 'Record', 'artists': [{'name': 'A'}],
    }]
    api.get_library_playlists.return_value = [{'playlistId': 'PL-1', 'title': 'Mix'}]
    api.get_album.return_value = {'tracks': [SECOND, FIRST, SECOND]}
    api.get_playlist.return_value = {'tracks': [FIRST, SECOND, FIRST], 'trackCount': 3}
    result = fetch(api)
    assert result['albums'] == Collection([MusicItem(
        MusicItemType.ALBUM, 'Record', 'A', browse_id='MPRE_1', source='online', local_id='album:MPRE_1',
    )])
    assert result['playlists'] == Collection([MusicItem(
        MusicItemType.PLAYLIST, 'Mix', playlist_id='PL-1', source='online', local_id='playlist:PL-1',
    )])
    album, playlist = result['album:MPRE_1'], result['playlist:PL-1']
    assert (album.status, album.declared) == ('ok', None)
    assert (playlist.status, playlist.declared) == ('ok', 3)
    assert [i.title for i in album.items] == ['Second', 'First', 'Second']
    assert [i.title for i in playlist.items] == ['First', 'Second', 'First']
    api.get_album.assert_called_once_with('MPRE_1')
    api.get_playlist.assert_called_once_with('PL-1', limit=None)


def test_liked_is_a_playlist_and_lm_is_not_fetched_again(api):
    api.get_library_playlists.return_value = [{'playlistId': 'LM'}]
    api.get_liked_songs.return_value = {'tracks': [FIRST, FIRST], 'trackCount': 3}
    result = fetch(api)
    liked = result['liked']
    assert (liked.status, liked.declared) == ('partial', 3)
    assert [i.local_id for i in liked.items] == [FIRST['videoId']] * 2
    assert result['playlist:LM'] == liked
    api.get_playlist.assert_not_called()


@pytest.mark.parametrize('count,declared', [({}, None), ({'trackCount': True}, None),
                                            ({'trackCount': '1'}, None), ({'trackCount': -1}, None),
                                            ({'trackCount': 0}, 0), ({'trackCount': 2}, 2)])
def test_playlist_requires_a_matching_integer_count(api, count, declared):
    api.get_library_playlists.return_value = [{'playlistId': 'PL'}]
    api.get_playlist.return_value = {'tracks': [FIRST], **count}
    playlist = fetch(api)['playlist:PL']
    assert (playlist.status, playlist.declared) == ('partial', declared)
    assert [i.local_id for i in playlist.items] == [FIRST['videoId']]


def test_bad_ids_and_duplicates_never_trigger_extra_child_requests(api):
    album = {'browseId': 'MPRE'}
    api.get_library_albums.return_value = [album, album, {'channelId': 'not-browseId'}, {'browseId': 7}]
    playlist = {'playlistId': 'PL'}
    api.get_library_playlists.return_value = [playlist, playlist, {'playlistId': ' '},
                                              {'playlistId': 'https://private?id=1'}]
    api.get_album.return_value = {'tracks': [], 'trackCount': 2}
    api.get_playlist.return_value = {'tracks': [FIRST, None], 'trackCount': 2}
    result = fetch(api)
    assert result['albums'].status == result['playlists'].status == 'partial'
    assert result['album:MPRE'] == Collection([], 'partial', 2)
    assert result['playlist:PL'].status == 'partial'
    assert len(result['playlist:PL'].items) == 1
    assert 'private' not in repr(result)
    api.get_playlist.assert_called_once_with('PL', limit=None)
    api.get_album.assert_called_once_with('MPRE')


def test_artist_views_use_only_exact_saved_song_credits_including_collaborators(api):
    a = {'name': 'Alias', 'id': 'UC_A'}
    b = {'name': 'Guest', 'id': 'UC_B'}
    api.get_library_songs.return_value = [
        {**SECOND, 'artists': [a, b, b]}, {**FIRST, 'artists': [b], 'isAvailable': False},
        {'videoId': 'aaaaaaaaaaa', 'artists': [{'name': 'Alias'}, None, {'id': []}]},
    ]
    api.get_library_artists.return_value = [{'artist': 'Alias', 'browseId': 'UC_A'}]
    api.get_library_subscriptions.return_value = [
        {'artist': 'Alias', 'browseId': 'UC_A'}, {'artist': 'New name', 'browseId': 'UC_B'},
        {'artist': 'Alias', 'browseId': 'UC_C'},
    ]
    api.get_library_upload_songs.return_value = [{**FIRST, 'artists': [a]}]
    result = fetch(api)
    assert result['artists'] == Collection([MusicItem(
        MusicItemType.ARTIST, 'Alias', browse_id='UC_A', source='online', local_id='artist:UC_A',
    )])
    assert result['subscriptions'].status == 'ok'
    assert result['artist:UC_A'] == Collection(result['songs'].items[:1])
    assert result['artist:UC_B'] == Collection(result['songs'].items[:2])
    assert result['artist:UC_C'] == Collection([], 'empty')
    api.get_artist.assert_not_called()


def test_derived_artist_view_is_partial_when_saved_songs_are_incomplete(api):
    api.get_library_songs.return_value = [None, {**FIRST, 'artists': [{'id': 'UC_A'}]}]
    api.get_library_artists.return_value = [{'browseId': 'UC_A'}, {'artist': 'No ID'}]
    result = fetch(api)
    assert result['artists'].status == 'partial'
    assert result['artist:UC_A'] == Collection(result['songs'].items, 'partial')


def test_stop_and_network_failure_abort_pass(api):
    import requests
    with pytest.raises(InterruptedError):
        fetch(api, lambda: True)
    api.get_library_songs.assert_not_called()
    api.get_library_albums.side_effect = requests.HTTPError('not shown')
    with pytest.raises(requests.HTTPError):
        fetch(api)
    api.get_library_playlists.assert_not_called()


def test_bad_shapes_and_parser_failure_are_isolated(api):
    api.get_library_songs.return_value = {}
    api.get_liked_songs.return_value = {'tracks': 'xyz'}
    api.get_library_artists.side_effect = KeyError('sensitive')
    api.get_library_playlists.return_value = [{'playlistId': 'one'}, {'playlistId': 'two'}]
    api.get_playlist.side_effect = [ValueError('not shown'), {'tracks': [FIRST], 'trackCount': 1}]
    result = fetch(api)
    for key in ('songs', 'liked', 'artists', 'playlist:one'):
        assert result[key] == Collection([], 'error')
    assert result['playlist:two'].status == 'ok'
    assert 'sensitive' not in repr(result)
