"""Normalized asynchronous access to the YouTube Music catalogue.

Only this module handles response dictionaries returned by :mod:`ytmusicapi`.
The TUI consumes the stable models defined here instead.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from enum import StrEnum
import math
from typing import Any, Callable, NoReturn, TypeVar

from .config import ConfigurationError, YTMusicConfig, load_ytmusic_config

class MusicItemType(StrEnum):
    SONG = "song"
    VIDEO = "video"
    ALBUM = "album"
    ARTIST = "artist"
    PLAYLIST = "playlist"
    COLLECTION = "collection"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class MusicItem:
    type: MusicItemType
    title: str
    subtitle: str = ""
    video_id: str | None = None
    browse_id: str | None = None
    playlist_id: str | None = None
    duration: str | None = None
    thumbnail_url: str | None = None
    source: str = "catalogue"
    local_id: str | None = None


@dataclass(frozen=True)
class MusicSection:
    title: str
    items: list[MusicItem]


class YTMusicError(RuntimeError):
    """The YouTube Music catalogue request could not be completed."""


class YTMusicAuthenticationRequired(YTMusicError):
    """The requested YouTube Music endpoint needs an authenticated client."""


class YTMusicOAuthRequestRejected(YTMusicError):
    """YouTube rejected an otherwise structurally valid ytmusicapi OAuth request."""


def _public_api_factory() -> Any:
    try:
        from ytmusicapi import YTMusic
    except ImportError as exc:
        raise YTMusicError(
            "ytmusicapi is not installed; reinstall ytmusic-connect with its dependencies"
        ) from exc
    return YTMusic()


def create_ytmusic_api(
    config: YTMusicConfig,
    ytmusic_class: Callable[..., Any],
    oauth_credentials_class: Callable[..., Any],
) -> Any:
    """Construct an unauthenticated or OAuth-backed ytmusicapi client."""
    if not config.oauth_file.is_file():
        return ytmusic_class()
    if not config.has_client_credentials:
        raise YTMusicAuthenticationRequired(
            "OAuth token file exists but client_id and client_secret are required. "
            "Set them in the user config or YTMUSIC_CONNECT_YT_CLIENT_ID / YTMUSIC_CONNECT_YT_CLIENT_SECRET."
        )
    credentials = oauth_credentials_class(config.client_id, config.client_secret)
    return ytmusic_class(auth=str(config.oauth_file), oauth_credentials=credentials)


def _default_api_factory() -> Any:
    try:
        from ytmusicapi import OAuthCredentials, YTMusic
    except ImportError as exc:
        raise YTMusicError(
            "ytmusicapi is not installed; reinstall ytmusic-connect with its dependencies"
        ) from exc
    try:
        config = load_ytmusic_config()
    except ConfigurationError as exc:
        raise YTMusicError(str(exc)) from exc
    return create_ytmusic_api(config, YTMusic, OAuthCredentials)


def _nonempty_string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _text(value: object, default: str = "") -> str:
    return _nonempty_string(value) or default


def _people_text(value: object) -> str:
    if not isinstance(value, list):
        return ""
    names = [
        name
        for person in value
        if isinstance(person, dict)
        for name in [_nonempty_string(person.get("name"))]
        if name is not None
    ]
    return ", ".join(names)


def _thumbnail_url(value: object) -> str | None:
    if not isinstance(value, list):
        return None
    for thumbnail in reversed(value):
        if isinstance(thumbnail, dict):
            url = _nonempty_string(thumbnail.get("url"))
            if url is not None:
                return url
    return None


def normalize_item(
    raw: object,
    default_type: MusicItemType = MusicItemType.UNKNOWN,
) -> MusicItem:
    """Convert one possibly incomplete ytmusicapi result to a stable model."""
    if not isinstance(raw, dict):
        return MusicItem(type=MusicItemType.UNKNOWN, title="Untitled")

    raw_type = _text(raw.get("resultType")).lower()
    if raw_type:
        try:
            item_type = MusicItemType(raw_type)
        except ValueError:
            item_type = MusicItemType.UNKNOWN
    else:
        item_type = default_type

    title = _text(raw.get("title"))
    if item_type is MusicItemType.ARTIST:
        title = title or _text(raw.get("artist")) or _text(raw.get("name"))
    title = title or "Untitled"

    subtitle = _people_text(raw.get("artists"))
    if not subtitle:
        subtitle = _people_text(raw.get("author"))
    if not subtitle:
        subtitle = _text(raw.get("artist")) if item_type is not MusicItemType.ARTIST else ""

    return MusicItem(
        type=item_type,
        title=title,
        subtitle=subtitle,
        video_id=_nonempty_string(raw.get("videoId")),
        browse_id=_nonempty_string(raw.get("browseId")) or _nonempty_string(raw.get("channelId")),
        playlist_id=_nonempty_string(raw.get("playlistId")),
        duration=_nonempty_string(raw.get("duration")),
        thumbnail_url=_thumbnail_url(raw.get("thumbnails")),
    )


def group_search_results(items: list[MusicItem]) -> list[MusicSection]:
    """Group normalized search items in the order expected by the browser."""
    ordered_types = (
        (MusicItemType.SONG, "Songs"),
        (MusicItemType.VIDEO, "Videos"),
        (MusicItemType.ALBUM, "Albums"),
        (MusicItemType.ARTIST, "Artists"),
        (MusicItemType.PLAYLIST, "Playlists"),
        (MusicItemType.UNKNOWN, "Other"),
    )
    return [
        MusicSection(title=title, items=[item for item in items if item.type is kind])
        for kind, title in ordered_types
        if any(item.type is kind for item in items)
    ]


CATALOGUE_TIMEOUT = 12.0
_Result = TypeVar('_Result')


async def _read_catalogue(operation: Callable[..., _Result], *args: object) -> _Result:
    """Bound the UI wait. The read-only HTTP request has its own transport timeout."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(operation, *args), CATALOGUE_TIMEOUT)
    except TimeoutError:
        raise YTMusicError('Catalogue request timed out. Retry or use the local library.') from None


class YTMusicService:
    """Asynchronous facade over the synchronous ytmusicapi client."""

    _PUBLIC_OPERATIONS = frozenset({"search", "home", "album", "artist", "playlist", "song"})

    def __init__(
        self,
        api: Any | None = None,
        api_factory: Callable[[], Any] = _default_api_factory,
        public_api_factory: Callable[[], Any] = _public_api_factory,
    ) -> None:
        self._api = api
        self._api_factory = api_factory
        self._public_api_factory = public_api_factory
        self._public_api: Any | None = None
        self._oauth_error: Callable[[], YTMusicError] | None = None

    @property
    def _client(self) -> Any:
        if self._api is None:
            self._api = self._api_factory()
        return self._api

    @staticmethod
    def _raise_as_application_error(operation: str, exc: Exception) -> NoReturn:
        if isinstance(exc, YTMusicAuthenticationRequired):
            raise exc
        message = str(exc) or exc.__class__.__name__
        is_auth = isinstance(exc, PermissionError) or any(
            phrase in message.lower()
            for phrase in ("authentication", "unauthorized", "forbidden", "login required")
        )
        error_type = YTMusicAuthenticationRequired if is_auth else YTMusicError
        raise error_type(f"{operation} failed: {message}") from exc

    def _oauth_failure(self, exc: Exception) -> Callable[[], YTMusicError] | None:
        if "OAUTH" not in str(getattr(self._api, "auth_type", "")).upper():
            return None
        # ytmusicapi 1.12 indexes the refresh response even when it contains only an error.
        if isinstance(exc, KeyError) and exc.args == ("access_token",):
            return self._oauth_refresh_error
        if (
            exc.__class__.__name__ == "YTMusicServerError"
            and "request contains an invalid argument" in str(exc).lower()
        ):
            return self._oauth_rejection_error
        return None

    @staticmethod
    def _oauth_refresh_error() -> YTMusicAuthenticationRequired:
        return YTMusicAuthenticationRequired(
            "Could not renew YouTube Music access. Run ytmusic-connect yt-auth and restart the app."
        )

    @staticmethod
    def _oauth_rejection_error() -> YTMusicOAuthRequestRejected:
        return YTMusicOAuthRequestRejected(
            "YouTube currently rejects this OAuth request with HTTP 400. "
            "Public catalogue browsing remains available; authenticated Library features "
            "require a ytmusicapi upstream workaround."
        )

    def _call_sync(self, operation: str, method_name: str, *args: object) -> object:
        oauth_error = self._oauth_error
        if oauth_error is None:
            try:
                return getattr(self._client, method_name)(*args)
            except Exception as exc:
                oauth_error = self._oauth_failure(exc)
                if oauth_error is None:
                    self._raise_as_application_error(operation, exc)
                self._oauth_error = oauth_error

        if operation not in self._PUBLIC_OPERATIONS:
            raise oauth_error()
        try:
            if self._public_api is None:
                self._public_api = self._public_api_factory()
            return getattr(self._public_api, method_name)(*args)
        except Exception as exc:
            self._raise_as_application_error(operation, exc)

    @staticmethod
    def _items(
        payload: object,
        default_type: MusicItemType = MusicItemType.UNKNOWN,
    ) -> list[MusicItem]:
        if not isinstance(payload, list):
            return []
        return [normalize_item(item, default_type) for item in payload]

    @staticmethod
    def _sections(payload: object) -> list[MusicSection]:
        if not isinstance(payload, list):
            return []
        sections: list[MusicSection] = []
        for raw_section in payload:
            if not isinstance(raw_section, dict):
                continue
            title = _text(raw_section.get("title"), "Untitled")
            contents = raw_section.get("contents", raw_section.get("items", []))
            items = YTMusicService._items(contents)
            if items:
                sections.append(MusicSection(title=title, items=items))
        return sections

    def _search_sync(self, query: str) -> list[MusicItem]:
        if not query.strip():
            raise YTMusicError("search query must not be empty")
        return self._items(self._call_sync("search", "search", query))

    async def search(self, query: str) -> list[MusicItem]:
        return await _read_catalogue(self._search_sync, query)

    def _home_sync(self) -> list[MusicSection]:
        return self._sections(self._call_sync("home", "get_home"))

    async def home(self) -> list[MusicSection]:
        return await _read_catalogue(self._home_sync)

    def _album_sync(self, browse_id: str) -> list[MusicItem]:
        payload = self._call_sync("album", "get_album", browse_id)
        if not isinstance(payload, dict):
            return []
        album_thumb = _thumbnail_url(payload.get("thumbnails"))
        tracks = self._items(payload.get("tracks", []), MusicItemType.SONG)
        if album_thumb:
            tracks = [
                replace(track, thumbnail_url=album_thumb) if track.thumbnail_url is None else track
                for track in tracks
            ]
        return tracks

    async def album(self, browse_id: str) -> list[MusicItem]:
        return await _read_catalogue(self._album_sync, browse_id)

    def _artist_sync(self, channel_id: str) -> list[MusicSection]:
        payload = self._call_sync("artist", "get_artist", channel_id)
        return self._sections(payload.get("sections", []) if isinstance(payload, dict) else [])

    async def artist(self, channel_id: str) -> list[MusicSection]:
        return await _read_catalogue(self._artist_sync, channel_id)

    def _playlist_sync(self, playlist_id: str) -> list[MusicItem]:
        payload = self._call_sync("playlist", "get_playlist", playlist_id)
        return self._items(
            payload.get("tracks", []) if isinstance(payload, dict) else [],
            MusicItemType.SONG,
        )

    async def playlist(self, playlist_id: str) -> list[MusicItem]:
        return await _read_catalogue(self._playlist_sync, playlist_id)

    def song_metadata_sync(self, video_id: str) -> tuple[str, str] | None:
        """Resolve title and artist for one public video ID, if upstream supplies a title."""
        payload = self._call_sync("song", "get_song", video_id)
        details = payload.get("videoDetails") if isinstance(payload, dict) else None
        if not isinstance(details, dict):
            return None
        title = _text(details.get("title"))
        if not title:
            return None
        return title, _text(details.get("author"))

    def song_duration_sync(self, video_id: str) -> float:
        """Resolve duration in seconds for one public video ID, or 0.0 if unavailable."""
        payload = self._call_sync("song", "get_song", video_id)
        details = payload.get("videoDetails") if isinstance(payload, dict) else None
        if not isinstance(details, dict):
            return 0.0
        raw_len = details.get("lengthSeconds")
        try:
            seconds = float(raw_len)
        except (TypeError, ValueError):
            return 0.0
        return seconds if math.isfinite(seconds) and 0 < seconds < 86400 * 7 else 0.0

    async def song_metadata(self, video_id: str) -> tuple[str, str] | None:
        """Asynchronously resolve title and artist for one public video ID."""
        return await _read_catalogue(self.song_metadata_sync, video_id)

    def _library_sync(
        self,
        operation: str,
        method_name: str,
        default_type: MusicItemType,
        *args: object,
    ) -> list[MusicItem]:
        return self._items(self._call_sync(operation, method_name, *args), default_type)

    async def library_songs(self) -> list[MusicItem]:
        return await _read_catalogue(
            self._library_sync,
            "library songs",
            "get_library_songs",
            MusicItemType.SONG,
        )

    async def library_albums(self) -> list[MusicItem]:
        return await _read_catalogue(
            self._library_sync,
            "library albums",
            "get_library_albums",
            MusicItemType.ALBUM,
            None,  # Follow continuations instead of stopping at the first page.
        )

    async def library_artists(self) -> list[MusicItem]:
        return await _read_catalogue(
            self._library_sync,
            "library artists",
            "get_library_artists",
            MusicItemType.ARTIST,
        )

    async def library_playlists(self) -> list[MusicItem]:
        return await _read_catalogue(
            self._library_sync,
            "library playlists",
            "get_library_playlists",
            MusicItemType.PLAYLIST,
        )

    async def history(self) -> list[MusicItem]:
        return await _read_catalogue(
            self._library_sync,
            "history",
            "get_history",
            MusicItemType.SONG,
        )

    async def liked_songs(self) -> list[MusicItem]:
        return await _read_catalogue(
            self._library_sync,
            "liked songs",
            "get_liked_songs",
            MusicItemType.SONG,
        )
