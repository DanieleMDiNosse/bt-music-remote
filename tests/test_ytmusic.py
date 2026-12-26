"""Tests for the normalized YouTube Music catalogue service."""
import asyncio
import threading

import pytest
from ytmusicapi.exceptions import YTMusicServerError

from ytmusic_connect.ytmusic import (
    MusicItemType,
    YTMusicAuthenticationRequired,
    YTMusicError,
    YTMusicOAuthRequestRejected,
    YTMusicService,
    group_search_results,
)


class FakeYTMusic:
    auth_type = 'UNAUTHORIZED'

    def __init__(self, *, search_results=None, error=None) -> None:
        self.search_results = search_results if search_results is not None else []
        self.error = error
        self.search_queries: list[str] = []

    def search(self, query: str):
        self.search_queries.append(query)
        if self.error:
            raise self.error
        return self.search_results


def test_search_normalizes_supported_item_types() -> None:
    api = FakeYTMusic(search_results=[
        {
            "resultType": "song",
            "title": "Weird Fishes / Arpeggi",
            "artists": [{"name": "Radiohead"}],
            "videoId": "V1",
            "duration": "5:18",
            "thumbnails": [{"url": "https://img/1"}],
        },
        {
            "resultType": "video",
            "title": "Video",
            "artists": [{"name": "Radiohead"}],
            "videoId": "V2",
        },
        {
            "resultType": "album",
            "title": "In Rainbows",
            "artists": [{"name": "Radiohead"}],
            "browseId": "MPREb_album",
        },
        {
            "resultType": "artist",
            "artist": "Radiohead",
            "browseId": "UC_radiohead",
        },
        {
            "resultType": "playlist",
            "title": "Radiohead Mix",
            "author": [{"name": "YouTube Music"}],
            "playlistId": "PL123",
        },
    ])

    items = YTMusicService(api=api)._search_sync("radiohead")

    assert [item.type for item in items] == [
        MusicItemType.SONG,
        MusicItemType.VIDEO,
        MusicItemType.ALBUM,
        MusicItemType.ARTIST,
        MusicItemType.PLAYLIST,
    ]
    assert items[0].subtitle == "Radiohead"
    assert items[0].video_id == "V1"
    assert items[0].thumbnail_url == "https://img/1"
    assert items[2].browse_id == "MPREb_album"
    assert items[3].title == "Radiohead"
    assert items[4].playlist_id == "PL123"


def test_normalization_handles_missing_and_malformed_fields() -> None:
    api = FakeYTMusic(search_results=[
        {"resultType": "song", "title": 42, "artists": "not a list", "videoId": 7},
        "not a result dictionary",
    ])

    items = YTMusicService(api=api)._search_sync("test")

    assert items[0].type is MusicItemType.SONG
    assert items[0].title == "Untitled"
    assert items[0].subtitle == ""
    assert items[0].video_id is None
    assert items[1].type is MusicItemType.UNKNOWN
    assert items[1].title == "Untitled"


def test_unknown_result_type_is_preserved_as_unknown() -> None:
    items = YTMusicService(api=FakeYTMusic(search_results=[{"resultType": "podcast", "title": "X"}]))._search_sync("x")

    assert items[0].type is MusicItemType.UNKNOWN
    assert items[0].title == "X"


def test_search_results_are_grouped_by_normalized_type() -> None:
    items = YTMusicService(api=FakeYTMusic(search_results=[
        {"resultType": "album", "title": "Album"},
        {"resultType": "song", "title": "Song", "videoId": "id"},
        {"resultType": "song", "title": "Song two", "videoId": "id2"},
    ]))._search_sync("x")

    sections = group_search_results(items)

    assert [(section.title, [item.title for item in section.items]) for section in sections] == [
        ("Songs", ["Song", "Song two"]),
        ("Albums", ["Album"]),
    ]


def test_search_converts_network_errors_to_application_errors() -> None:
    service = YTMusicService(api=FakeYTMusic(error=OSError("network unavailable")))

    with pytest.raises(YTMusicError, match="search failed: network unavailable"):
        service._search_sync("radiohead")


def test_search_preserves_authentication_errors() -> None:
    service = YTMusicService(api=FakeYTMusic(error=PermissionError("authentication required")))

    with pytest.raises(YTMusicAuthenticationRequired, match="authentication required"):
        service._search_sync("radiohead")


def test_search_rejects_empty_query_without_calling_api() -> None:
    api = FakeYTMusic()

    with pytest.raises(YTMusicError, match="must not be empty"):
        YTMusicService(api=api)._search_sync("  ")

    assert api.search_queries == []


def test_async_search_runs_blocking_api_work_in_a_worker_thread() -> None:
    seen_threads: list[int] = []

    class ThreadRecordingYTMusic(FakeYTMusic):
        def search(self, query: str):
            seen_threads.append(threading.get_ident())
            return super().search(query)

    async def run() -> list:
        service = YTMusicService(api=ThreadRecordingYTMusic(search_results=[{"resultType": "song", "title": "Song"}]))
        event_loop_thread = threading.get_ident()
        items = await service.search("song")
        assert seen_threads == [seen_threads[0]]
        assert seen_threads[0] != event_loop_thread
        return items

    assert asyncio.run(run())[0].title == "Song"


def test_browse_and_library_methods_normalize_endpoint_payloads() -> None:
    class EndpointAPI:
        def get_home(self):
            return [{"title": "Quick picks", "contents": [{"resultType": "song", "title": "Home song", "videoId": "homeVideo01"}]}]

        def get_album(self, _browse_id):
            return {"tracks": [{"title": "Album track", "videoId": "albumVideo"}]}

        def get_artist(self, _channel_id):
            return {"sections": [{"title": "Songs", "contents": [{"resultType": "song", "title": "Artist song", "videoId": "artistVideo"}]}]}

        def get_playlist(self, _playlist_id):
            return {"tracks": [{"title": "Playlist track", "videoId": "playlistVid"}]}

        def get_library_songs(self): return [{"title": "Library song", "videoId": "librarySong"}]
        def get_library_albums(self, limit=25): return [{"resultType": "album", "title": "Library album"}]
        def get_library_artists(self): return [{"resultType": "artist", "artist": "Library artist"}]
        def get_library_playlists(self): return [{"resultType": "playlist", "title": "Library playlist"}]
        def get_history(self): return [{"title": "History song", "videoId": "historySong"}]
        def get_liked_songs(self): return [{"title": "Liked song", "videoId": "likedSong"}]

    async def run() -> list[str]:
        service = YTMusicService(api=EndpointAPI())
        home = await service.home()
        album = await service.album("album")
        artist = await service.artist("artist")
        playlist = await service.playlist("playlist")
        libraries = await asyncio.gather(
            service.library_songs(), service.library_albums(), service.library_artists(),
            service.library_playlists(), service.history(), service.liked_songs(),
        )
        return [
            home[0].items[0].title, album[0].title, artist[0].items[0].title, playlist[0].title,
            *(items[0].title for items in libraries),
        ]

    assert asyncio.run(run()) == [
        "Home song", "Album track", "Artist song", "Playlist track", "Library song",
        "Library album", "Library artist", "Library playlist", "History song", "Liked song",
    ]


def test_library_albums_request_all_pages_and_preserve_album_ids():
    class API:
        def get_library_albums(self, limit=25):
            rows = [{'title': f'Album {i}', 'browseId': f'id-{i}', 'artists': [{'name': 'Artist'}]}
                    for i in range(40)]
            return rows[:limit]

    albums = asyncio.run(YTMusicService(api=API()).library_albums())
    assert len(albums) == 40
    assert albums[-1].type is MusicItemType.ALBUM
    assert (albums[-1].browse_id, albums[-1].subtitle) == ('id-39', 'Artist')


def test_track_endpoints_default_missing_result_types_to_song() -> None:
    class TrackAPI:
        def get_album(self, _): return {"tracks": [{"title": "Album track", "videoId": "albumVideo"}]}
        def get_playlist(self, _): return {"tracks": [{"title": "Playlist track", "videoId": "playlistVid"}]}
        def get_library_songs(self): return [{"title": "Library song", "videoId": "librarySong"}]

    async def run() -> list[MusicItemType]:
        service = YTMusicService(api=TrackAPI())
        album = await service.album("album")
        playlist = await service.playlist("playlist")
        library = await service.library_songs()
        return [album[0].type, playlist[0].type, library[0].type]

    assert asyncio.run(run()) == [MusicItemType.SONG, MusicItemType.SONG, MusicItemType.SONG]


def test_song_metadata_extracts_public_video_details() -> None:
    class TrackAPI:
        def get_song(self, video_id):
            assert video_id == "resolvedVid"
            return {"videoDetails": {"title": "Resolved title", "author": "Resolved artist"}}

    assert YTMusicService(api=TrackAPI()).song_metadata_sync("resolvedVid") == (
        "Resolved title",
        "Resolved artist",
    )


@pytest.mark.parametrize('library_first', [False, True])
def test_missing_access_token_keeps_search_public_and_saved_albums_private(library_first):
    class ExpiredAPI(FakeYTMusic):
        auth_type = 'OAUTH_CUSTOM_CLIENT'

        def get_library_albums(self, limit):
            raise KeyError('access_token')

    api = ExpiredAPI(error=KeyError('access_token'))
    public = FakeYTMusic(search_results=[{'resultType': 'song', 'title': 'Creep'}])
    service = YTMusicService(api=api, public_api_factory=lambda: public)
    if library_first:
        with pytest.raises(YTMusicAuthenticationRequired, match='yt-auth'):
            asyncio.run(service.library_albums())
    assert asyncio.run(service.search('radiohead'))[0].title == 'Creep'
    with pytest.raises(YTMusicAuthenticationRequired, match='yt-auth'):
        asyncio.run(service.library_albums())
    asyncio.run(service.search('creep'))
    assert public.search_queries == ['radiohead', 'creep']
    assert api.search_queries == ([] if library_first else ['radiohead'])


@pytest.mark.parametrize('auth_type,key', [('UNAUTHORIZED', 'access_token'), ('OAUTH_CUSTOM_CLIENT', 'title')])
def test_unrelated_key_errors_do_not_trigger_public_retry(auth_type, key):
    api = FakeYTMusic(error=KeyError(key))
    api.auth_type = auth_type
    public = FakeYTMusic()
    service = YTMusicService(api=api, public_api_factory=lambda: public)
    with pytest.raises(YTMusicError, match='search failed'):
        asyncio.run(service.search('radiohead'))
    assert public.search_queries == []


def test_public_search_falls_back_when_youtube_rejects_oauth_requests() -> None:
    class BrokenOAuthAPI:
        auth_type = "OAUTH_CUSTOM_CLIENT"

        def search(self, _query):
            raise YTMusicServerError("Server returned HTTP 400: Bad Request.\nRequest contains an invalid argument.")

    class PublicAPI:
        def search(self, _query):
            return [{"resultType": "song", "title": "Public result", "videoId": "publicVideo"}]

    service = YTMusicService(
        api=BrokenOAuthAPI(),
        public_api_factory=PublicAPI,
    )

    items = service._search_sync("radiohead")

    assert items[0].title == "Public result"


def test_public_album_lookup_remains_available_after_oauth_search_fallback() -> None:
    class BrokenOAuthAPI:
        auth_type = "OAUTH_CUSTOM_CLIENT"

        def search(self, _query):
            raise YTMusicServerError("Server returned HTTP 400: Bad Request.\nRequest contains an invalid argument.")

    class PublicAPI:
        def search(self, _query):
            return [{"resultType": "album", "title": "Public album", "browseId": "album-id"}]

        def get_album(self, browse_id):
            assert browse_id == "album-id"
            return {"tracks": [{"title": "Album track", "videoId": "albumTrack1"}]}

    service = YTMusicService(api=BrokenOAuthAPI(), public_api_factory=PublicAPI)

    service._search_sync("album")
    tracks = service._album_sync("album-id")

    assert [track.title for track in tracks] == ["Album track"]


def test_library_reports_known_oauth_rejection_without_retrying_publicly() -> None:
    class BrokenOAuthAPI:
        auth_type = "OAUTH_CUSTOM_CLIENT"

        def get_library_songs(self):
            raise YTMusicServerError("Server returned HTTP 400: Bad Request.\nRequest contains an invalid argument.")

    service = YTMusicService(api=BrokenOAuthAPI())

    with pytest.raises(YTMusicOAuthRequestRejected, match="rejects this OAuth request"):
        service._library_sync("library songs", "get_library_songs", MusicItemType.SONG)


def test_library_keeps_known_oauth_rejection_after_public_search_fallback() -> None:
    class BrokenOAuthAPI:
        auth_type = "OAUTH_CUSTOM_CLIENT"

        def search(self, _query):
            raise YTMusicServerError("Server returned HTTP 400: Bad Request.\nRequest contains an invalid argument.")

    class PublicAPI:
        def search(self, _query):
            return []

        def get_library_songs(self):
            raise AssertionError("public fallback must not be used for Library")

    service = YTMusicService(api=BrokenOAuthAPI(), public_api_factory=PublicAPI)
    service._search_sync("radiohead")

    with pytest.raises(YTMusicOAuthRequestRejected, match="rejects this OAuth request"):
        service._library_sync("library songs", "get_library_songs", MusicItemType.SONG)
