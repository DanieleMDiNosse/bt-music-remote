"""One read-only pass over an authenticated YouTube Music library."""
from dataclasses import dataclass
import re

import requests

from .media import is_youtube_video_id
from .ytmusic import MusicItem, MusicItemType, normalize_item


@dataclass
class Collection:
    items: list[MusicItem]
    status: str = 'ok'
    declared: int | None = None


def _item(row: object, kind: MusicItemType) -> MusicItem | None:
    if not isinstance(row, dict):
        return None
    item = normalize_item(row, kind)
    if kind is not MusicItemType.SONG:
        playlist = kind is MusicItemType.PLAYLIST
        key = row.get('playlistId' if playlist else 'browseId')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', key):
            return None
        subtitle = item.subtitle
        if playlist:
            if key == 'LM':
                subtitle = 'Liked songs · YouTube Music'
            elif isinstance(row.get('owned'), bool):
                subtitle = 'Owned' if row['owned'] else 'Saved or generated'
        return MusicItem(kind, item.title, subtitle, source='online', local_id=f'{kind}:{key}',
                         playlist_id=key if playlist else None, browse_id=None if playlist else key)

    if not is_youtube_video_id(row.get('videoId')):
        return None
    unavailable = row.get('isAvailable') is False
    subtitle = item.subtitle
    if unavailable:
        subtitle = f'{subtitle} · Unavailable' if subtitle else 'Unavailable'
    return MusicItem(item.type, item.title, subtitle, duration=item.duration,
                     video_id=None if unavailable else item.video_id,
                     source='online', local_id=item.video_id)


def _artist_ids(row: dict) -> set[str]:
    credits = row.get('artists')
    if not isinstance(credits, list):
        return set()
    return {credit['id'] for credit in credits
            if isinstance(credit, dict) and isinstance(credit.get('id'), str)}


def _collection(rows: list, kind=MusicItemType.SONG, *, ordered=False, by_artist=None) -> Collection:
    if not isinstance(rows, list):
        raise ValueError('Expected list')
    items = []
    seen = set()
    for row in rows:
        item = _item(row, kind)
        if item is None or (not ordered and item.local_id in seen):
            continue
        items.append(item)
        seen.add(item.local_id)
        if by_artist is not None:
            for artist_id in _artist_ids(row):
                by_artist.setdefault(artist_id, []).append(item)
    status = 'partial' if len(items) != len(rows) else 'ok' if items else 'empty'
    return Collection(items, status)


def _tracklist(data: dict, *, album=False) -> Collection:
    tracks = _collection(data['tracks'], ordered=True)
    count = data.get('trackCount')
    if type(count) is int and count >= 0:
        tracks.declared = count
        if count != len(tracks.items):
            tracks.status = 'partial'
    elif not album:
        tracks.status = 'partial'
    return tracks


def fetch(api, should_stop=lambda: False) -> dict[str, Collection]:
    def read(method, *args, parse=_collection, child=False, **kwargs):
        if should_stop():
            raise InterruptedError
        try:
            return parse(method(*args, **kwargs))
        except requests.HTTPError as error:
            # A listed collection may have disappeared since the index was read.
            if child and error.response is not None and error.response.status_code in (404, 410):
                return Collection([], 'error')
            raise
        except (requests.RequestException, TimeoutError, InterruptedError):
            raise
        except Exception:
            # A parser failure is scoped to one section; never treat it as a removal.
            return Collection([], 'error')

    by_artist: dict[str, list[MusicItem]] = {}
    result = {
        'songs': read(api.get_library_songs, limit=None, parse=lambda r: _collection(r, by_artist=by_artist)),
        'albums': read(api.get_library_albums, limit=None, parse=lambda r: _collection(r, MusicItemType.ALBUM)),
        'artists': read(api.get_library_artists, limit=None, parse=lambda r: _collection(r, MusicItemType.ARTIST)),
        'subscriptions': read(api.get_library_subscriptions, limit=None,
                              parse=lambda r: _collection(r, MusicItemType.ARTIST)),
        'liked': read(api.get_liked_songs, limit=None, parse=_tracklist),
        'uploads': read(api.get_library_upload_songs, limit=None),
        'playlists': read(api.get_library_playlists, limit=None,
                          parse=lambda r: _collection(r, MusicItemType.PLAYLIST)),
    }
    for playlist in result['playlists'].items:
        assert playlist.local_id is not None
        if playlist.playlist_id == 'LM':
            result[playlist.local_id] = result['liked']
        else:
            result[playlist.local_id] = read(api.get_playlist, playlist.playlist_id, limit=None,
                                             parse=_tracklist, child=True)
    for album in result['albums'].items:
        assert album.local_id is not None
        result[album.local_id] = read(api.get_album, album.browse_id, child=True,
                                      parse=lambda r: _tracklist(r, album=True))
    for artist in result['artists'].items + result['subscriptions'].items:
        assert artist.local_id is not None and artist.browse_id is not None
        songs = by_artist.get(artist.browse_id, [])
        status = result['songs'].status
        result[artist.local_id] = Collection(songs, 'empty' if not songs and status == 'ok' else status)
    return result
