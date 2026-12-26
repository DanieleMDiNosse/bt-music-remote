"""Static Google Takeout music-library snapshots.

The importer reads exported CSVs once and writes a local SQLite snapshot.  It
never edits the Takeout files and never resolves missing metadata over the
network.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Callable, Iterable, NamedTuple

from .ytmusic import MusicItem, MusicItemType, MusicSection


TAKEOUT_DIRECTORY = "YouTube and YouTube Music"
MAX_ZIP_BYTES = 128 * 1024 * 1024
MAX_ZIP_CSV_BYTES = 32 * 1024 * 1024
MAX_ZIP_ENTRIES = 20_000
VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")


class TakeoutImportError(RuntimeError):
    """A Takeout archive is incomplete or does not have the expected CSV schema."""


@dataclass(frozen=True)
class TakeoutImportReport:
    source: Path
    database: Path
    library_song_count: int
    playlist_count: int
    playlist_track_count: int
    playlist_tracks_without_metadata: int
    invalid_video_id_count: int
    added_songs: tuple[TakeoutSong, ...] = ()
    removed_songs: tuple[TakeoutSong, ...] = ()
    updated_song_count: int = 0
    added_playlist_count: int = 0
    removed_playlist_count: int = 0
    updated_playlist_count: int = 0
    missing_playlist_files: tuple[str, ...] = ()
    fingerprint: str = ""
    schema_change: bool = False

    @property
    def has_changes(self) -> bool:
        return any((self.added_songs, self.removed_songs, self.updated_song_count,
                    self.added_playlist_count, self.removed_playlist_count,
                    self.updated_playlist_count, self.schema_change))


@dataclass(frozen=True)
class TakeoutMetadataEnrichmentReport:
    """Counts from one resumable public metadata-enrichment pass."""

    attempted: int
    resolved: int
    failed: int


class TakeoutSong(NamedTuple):
    video_id: str
    title: str
    album_title: str
    artist_text: str
    primary_artist: str


@dataclass
class _Snapshot:
    songs: dict[str, TakeoutSong] = field(default_factory=dict)
    playlists: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    tracks: dict[tuple[str, int], tuple[str, str]] = field(default_factory=dict)


def default_takeout_database_path() -> Path:
    """Return the user-local static-library database path without creating it."""
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return data_home / "ytmusic-connect" / "takeout" / "library.sqlite"


def default_takeout_metadata_database_path(database: Path | None = None) -> Path:
    """Return the sidecar cache for public metadata resolved from video IDs."""
    snapshot = (database or default_takeout_database_path()).expanduser()
    return snapshot.with_name("metadata.sqlite")


def _create_metadata_cache_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS resolved_video_metadata (
            video_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            artist_text TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        )
        """
    )


def _safe_path(path: Path) -> None:
    if ".." in path.parts or any(p.is_symlink() for p in (*reversed(path.parents), path)):
        raise TakeoutImportError(f"Unsafe Takeout path: {path}")
    if path.exists() and not path.is_dir():
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise TakeoutImportError(f"Unsafe Takeout file: {path}")


def _takeout_root(source: Path) -> Path:
    source = source.expanduser().absolute()
    if source.suffix.lower() == '.zip' and source.is_file():
        _safe_path(source)
        if source.stat().st_size > MAX_ZIP_BYTES:
            raise TakeoutImportError('Takeout ZIP exceeds 128 MiB. Extract the music folder first.')
        return source
    for candidate in (source, source / "Takeout" / TAKEOUT_DIRECTORY, source / TAKEOUT_DIRECTORY):
        _safe_path(candidate)
        if candidate.name == TAKEOUT_DIRECTORY and candidate.is_dir():
            return candidate
    raise TakeoutImportError(f"Could not find extracted 'Takeout/{TAKEOUT_DIRECTORY}' below {source}")


def _file_bytes(path: Path) -> bytes | None:
    _safe_path(path)
    return path.read_bytes() if path.exists() else None


def _zip_reader(root: Path, archive: zipfile.ZipFile) -> Callable[[Path], bytes | None]:
    """Index one export. Only open requested music tables; never extract to disk."""
    if len(archive.infolist()) > MAX_ZIP_ENTRIES:
        raise TakeoutImportError('Too many ZIP entries. Extract the music folder first.')
    prefixes = (f'Takeout/{TAKEOUT_DIRECTORY}/', f'{TAKEOUT_DIRECTORY}/')
    roots: set[str] = set()
    members: dict[str, zipfile.ZipInfo] = {}
    for info in archive.infolist():
        name = info.orig_filename
        if (not name or '\\' in name or '\0' in name or PureWindowsPath(name).anchor
                or any(part in ('', '.', '..') for part in name.removesuffix('/').split('/'))
                or stat.S_ISLNK(info.external_attr >> 16)):
            raise TakeoutImportError('Unsafe path or link in Takeout ZIP')
        if info.is_dir():
            continue
        for prefix in prefixes:
            if name.startswith(prefix):
                roots.add(prefix)
                key = name[len(prefix):]
                if key in members:
                    raise TakeoutImportError('Duplicate entry in Takeout ZIP')
                members[key] = info
    if len(roots) != 1:
        raise TakeoutImportError(f'Expected one {TAKEOUT_DIRECTORY} folder in Takeout ZIP')

    remaining = MAX_ZIP_CSV_BYTES

    def read(path: Path) -> bytes | None:
        nonlocal remaining
        member = members.get(path.relative_to(root).as_posix())
        if member is None:
            return None
        if member.file_size > remaining:
            raise TakeoutImportError('Takeout ZIP music tables exceed 32 MiB. Extract the music folder first.')
        if member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise TakeoutImportError('Encrypted or unsupported Takeout ZIP')
        with archive.open(member) as stream:
            data = stream.read(member.file_size + 1)
        if len(data) != member.file_size:
            raise TakeoutImportError('Incomplete CSV in Takeout ZIP')
        remaining -= len(data)
        return data

    return read


def _read_rows(path: Path, required_headers: Iterable[str], hashes: list[bytes],
               data: bytes | None) -> list[dict[str, str]]:
    if data is None:
        raise TakeoutImportError(f"missing Takeout CSV: {path}")
    hashes.append(hashlib.sha256(data).digest())
    if b"\0" in data:
        raise TakeoutImportError(f"Invalid CSV: {path.name}")
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    headers = reader.fieldnames or []
    missing = set(required_headers) - set(headers)
    if missing:
        raise TakeoutImportError(f"{path.name} is missing columns: {', '.join(sorted(missing))}")
    if len(set(headers)) != len(headers):
        raise TakeoutImportError(f"Duplicate columns: {path.name}")
    rows = []
    for row in reader:
        if None in row or None in row.values():
            raise TakeoutImportError(f"Malformed row in {path.name} at line {reader.line_num}")
        rows.append(row)
    return rows


def _value(row: dict[str, str], column: str) -> str:
    return (row.get(column) or "").strip()


def _artist_text(row: dict[str, str]) -> str:
    columns = sorted((key for key in row if re.fullmatch(r'Artist Name [1-9][0-9]*', key)),
                     key=lambda key: (len(key), key))
    artists = [_value(row, key) for key in columns]
    return ", ".join(artist for artist in artists if artist)


def _read_export(root: Path, read: Callable[[Path], bytes | None] = _file_bytes
                 ) -> tuple[_Snapshot, int, tuple[str, ...], list[bytes]]:
    snapshot = _Snapshot()
    hashes: list[bytes] = []
    missing = []
    invalid = 0
    song_file = root / "music (library and uploads)" / "music library songs.csv"
    songs = _read_rows(
        song_file, ("Video ID", "Song Title", "Album Title", "Artist Name 1"), hashes, read(song_file),
    )
    for row in songs:
        video_id = _value(row, "Video ID")
        if not VIDEO_ID_PATTERN.fullmatch(video_id):
            invalid += 1
            continue
        if video_id in snapshot.songs:
            raise TakeoutImportError(f"Duplicate library video ID: {video_id}")
        snapshot.songs[video_id] = TakeoutSong(
            video_id, _value(row, "Song Title") or f"Video {video_id}",
            _value(row, "Album Title") or "Unknown album", _artist_text(row) or "Unknown artist",
            _value(row, "Artist Name 1") or "Unknown artist",
        )
    if songs and not snapshot.songs:
        raise TakeoutImportError("No valid video IDs in library songs")

    directory = root / "playlists"
    index = directory / "playlists.csv"
    playlists = _read_rows(
        index, ("Playlist ID", "Playlist title (original)", "Playlist video order", "Playlist visibility"),
        hashes, read(index),
    )
    titles: set[str] = set()
    used_files: set[Path] = set()
    for row in playlists:
        key = _value(row, "Playlist ID")
        title = _value(row, "Playlist title (original)")
        if not key or not title or key in snapshot.playlists:
            raise TakeoutImportError("Missing or duplicate playlist ID, or missing playlist title")
        if title in titles:
            raise TakeoutImportError(f"Ambiguous playlist file: multiple playlists named {title!r}")
        titles.add(title)
        parts = PureWindowsPath(title)
        if title in (".", "..") or parts.anchor or ".." in parts.parts:
            raise TakeoutImportError(f"Unsafe playlist title: {title!r}")
        snapshot.playlists[key] = (title, _value(row, "Playlist video order"), _value(row, "Playlist visibility"))
        if "/" in title or "\\" in title:
            # A display title like AC/DC cannot safely identify a flat export file.
            missing.append(f"{title} videos.csv")
            continue
        path = directory / f"{title} videos.csv"
        data = read(path)
        # Takeout substitutes underscores for characters like '?' in filenames only.
        safe_title = re.sub(r'[<>:"|?*]', '_', title)
        if data is None and safe_title != title:
            path = directory / f"{safe_title} videos.csv"
            data = read(path)
        if data is None:
            # The protection against clearing an existing playlist uses the original title.
            missing.append(f"{title} videos.csv")
            continue
        if path in used_files:
            raise TakeoutImportError(f"Ambiguous playlist file: {path.name}")
        used_files.add(path)
        tracks = _read_rows(path, ("Video ID", "Playlist video creation timestamp"), hashes, data)
        count = len(snapshot.tracks)
        for position, track in enumerate(tracks):
            video_id = _value(track, "Video ID")
            if not VIDEO_ID_PATTERN.fullmatch(video_id):
                invalid += 1
                continue
            snapshot.tracks[key, position] = (video_id, _value(track, "Playlist video creation timestamp"))
        if tracks and len(snapshot.tracks) == count:
            raise TakeoutImportError(f"No valid video IDs in {path.name}")
    if not snapshot.songs and not snapshot.tracks:
        raise TakeoutImportError("Empty Takeout export")
    return snapshot, invalid, tuple(missing), hashes


def _create_schema(connection: sqlite3.Connection) -> None:
    # executescript would implicitly commit the surrounding update transaction.
    schema = """
        CREATE TABLE IF NOT EXISTS metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS songs (
            video_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            album_title TEXT NOT NULL,
            artist_text TEXT NOT NULL,
            primary_artist TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS playlists (
            playlist_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            video_order TEXT NOT NULL,
            visibility TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS playlist_tracks (
            playlist_id TEXT NOT NULL REFERENCES playlists(playlist_id),
            position INTEGER NOT NULL,
            video_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (playlist_id, position)
        );
        CREATE INDEX IF NOT EXISTS playlist_tracks_playlist_position
            ON playlist_tracks(playlist_id, position);
        """
    for statement in schema.split(";"):
        if statement.strip():
            connection.execute(statement)
    if "primary_artist" not in {row[1] for row in connection.execute("PRAGMA table_info(songs)")}:
        connection.execute("ALTER TABLE songs ADD COLUMN primary_artist TEXT NOT NULL DEFAULT ''")


def _existing(connection: sqlite3.Connection) -> tuple[_Snapshot, bool]:
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not tables:
        return _Snapshot(), True
    columns = {r[1] for r in connection.execute("PRAGMA table_info(songs)")}
    if not {"video_id", "title", "album_title", "artist_text"} <= columns:
        raise TakeoutImportError("Unrecognized Takeout database; refusing to overwrite it")
    current = "primary_artist" in columns
    primary = "primary_artist" if current else "''"
    old = _Snapshot()
    for row in connection.execute(f"SELECT video_id, title, album_title, artist_text, {primary} FROM songs"):
        old.songs[row[0]] = TakeoutSong(*row)
    if "playlists" in tables:
        old.playlists = {key: (title, order, visibility) for key, title, order, visibility in
                         connection.execute("SELECT playlist_id, title, video_order, visibility FROM playlists")}
    if "playlist_tracks" in tables:
        old.tracks = {(key, pos): (video, date) for key, pos, video, date in
                      connection.execute("SELECT playlist_id, position, video_id, created_at FROM playlist_tracks")}
    return old, not current or not {"playlists", "playlist_tracks", "metadata"} <= tables


def _summary(root: Path, output: Path, old: _Snapshot, new: _Snapshot, invalid: int,
             missing: tuple[str, ...], fingerprint: str, schema_change: bool) -> TakeoutImportReport:
    if old.songs and not new.songs:
        raise TakeoutImportError("Empty library songs CSV; refusing to remove all saved songs")
    populated = {key for key, _ in old.tracks}
    missing_files = set(missing)
    for key in populated & new.playlists.keys():
        filename = f"{new.playlists[key][0]} videos.csv"
        if filename in missing_files:
            raise TakeoutImportError(f"Takeout is incomplete: refusing to clear playlist without {filename}")
    changed_lists = {key for key in old.playlists.keys() & new.playlists.keys()
                     if old.playlists[key] != new.playlists[key]}
    changed_lists.update(key for key, pos in old.tracks.keys() | new.tracks.keys()
                         if key in old.playlists and key in new.playlists
                         and old.tracks.get((key, pos)) != new.tracks.get((key, pos)))
    return TakeoutImportReport(
        source=root, database=output, library_song_count=len(new.songs),
        playlist_count=len(new.playlists), playlist_track_count=len(new.tracks),
        playlist_tracks_without_metadata=sum(video not in new.songs for video, _ in new.tracks.values()),
        invalid_video_id_count=invalid,
        added_songs=tuple(song for key, song in new.songs.items() if key not in old.songs),
        removed_songs=tuple(old.songs[key] for key in sorted(old.songs.keys() - new.songs.keys())),
        updated_song_count=sum(old.songs[k] != new.songs[k] for k in old.songs.keys() & new.songs.keys()),
        added_playlist_count=len(new.playlists.keys() - old.playlists.keys()),
        removed_playlist_count=len(old.playlists.keys() - new.playlists.keys()),
        updated_playlist_count=len(changed_lists), missing_playlist_files=missing,
        fingerprint=fingerprint, schema_change=schema_change,
    )


def _apply(connection: sqlite3.Connection, old: _Snapshot, new: _Snapshot,
           report: TakeoutImportReport, timestamp: str) -> None:
    if report.schema_change:
        _create_schema(connection)
    connection.executemany("DELETE FROM playlist_tracks WHERE playlist_id=? AND position=?",
                           old.tracks.keys() - new.tracks.keys())
    connection.executemany("DELETE FROM playlists WHERE playlist_id=?",
                           ((k,) for k in old.playlists.keys() - new.playlists.keys()))
    connection.executemany("DELETE FROM songs WHERE video_id=?", ((s.video_id,) for s in report.removed_songs))
    connection.executemany(
        """INSERT INTO songs(video_id,title,album_title,artist_text,primary_artist) VALUES (?,?,?,?,?)
           ON CONFLICT(video_id) DO UPDATE SET title=excluded.title, album_title=excluded.album_title,
           artist_text=excluded.artist_text, primary_artist=excluded.primary_artist""",
        (song for key, song in new.songs.items() if old.songs.get(key) != song),
    )
    connection.executemany(
        """INSERT INTO playlists(playlist_id,title,video_order,visibility) VALUES (?,?,?,?)
           ON CONFLICT(playlist_id) DO UPDATE SET title=excluded.title,
           video_order=excluded.video_order, visibility=excluded.visibility""",
        ((key, *row) for key, row in new.playlists.items() if old.playlists.get(key) != row),
    )
    connection.executemany(
        """INSERT INTO playlist_tracks(playlist_id,position,video_id,created_at) VALUES (?,?,?,?)
           ON CONFLICT(playlist_id,position) DO UPDATE SET video_id=excluded.video_id, created_at=excluded.created_at""",
        ((*key, *row) for key, row in new.tracks.items() if old.tracks.get(key) != row),
    )
    connection.executemany(
        """INSERT INTO metadata(key,value) VALUES (?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value != excluded.value""",
        [("source", str(report.source)), ("imported_at", timestamp), ("schema_version", "2")],
    )


def _publish(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            if exclusive:
                # Atomic create without overwriting a concurrent first import.
                os.link(temporary, path)
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _commit(connection: sqlite3.Connection, report: TakeoutImportReport, timestamp: str,
            previous: bytes | None, *, first: bool) -> None:
    # Keep the transaction rollbackable until the small sidecar is safely published.
    manifest = report.database.with_name("manifest.json")
    if first:
        manifest.parent.mkdir(parents=True, exist_ok=True)
    summary = {key: getattr(report, key) for key in (
        "source", "database", "library_song_count", "playlist_count", "playlist_track_count",
        "playlist_tracks_without_metadata", "invalid_video_id_count", "missing_playlist_files",
    )}
    summary["imported_at"] = timestamp
    _publish(manifest, (json.dumps(summary, default=str, indent=2, sort_keys=True) + "\n").encode())
    try:
        connection.commit()
        if first:
            _publish(report.database, connection.serialize(), exclusive=True)
    except BaseException:
        if previous is None:
            manifest.unlink(missing_ok=True)
        else:
            _publish(manifest, previous)
        raise


def _sync(source: Path, database: Path | None, *, write: bool,
          expected: TakeoutImportReport | None = None) -> TakeoutImportReport:
    try:
        root = _takeout_root(Path(source))
        output = (database or default_takeout_database_path()).expanduser().absolute()
        if output.is_relative_to(root) or output.name in {"manifest.json", "metadata.sqlite"}:
            raise TakeoutImportError(f"Unsafe output location: {output}")
        _safe_path(output)
        for suffix in ("-journal", "-wal", "-shm"):
            _safe_path(output.with_name(output.name + suffix))
        manifest = output.with_name("manifest.json")
        _safe_path(manifest)
        if root.is_file():
            try:
                with zipfile.ZipFile(root) as archive:
                    new, invalid, missing, hashes = _read_export(root, _zip_reader(root, archive))
            except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, ValueError) as exc:
                raise TakeoutImportError('Invalid or unsupported Takeout ZIP; check the download') from exc
        else:
            new, invalid, missing, hashes = _read_export(root)
        exists = output.exists()
        mode = "rw" if write else "ro"
        uri = f"{output.as_uri()}?mode={mode}" if exists else ":memory:"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            old, schema_change = _existing(connection)
            digest = hashlib.sha256(b"".join(hashes))
            previous = manifest.read_bytes() if manifest.exists() else None
            if previous is not None:
                digest.update(hashlib.sha256(previous).digest())
            if exists:
                digest.update(b"existing")
                if output.stat().st_size:
                    digest.update(connection.serialize())
            report = _summary(root, output, old, new, invalid, missing, digest.hexdigest(), schema_change)
            if expected is not None and report != expected:
                raise TakeoutImportError("Takeout source or library changed since preview; review again")
            if write and report.has_changes:
                timestamp = datetime.now(UTC).isoformat()
                _apply(connection, old, new, report, timestamp)
                _commit(connection, report, timestamp, previous, first=not exists)
            return report
    except (OSError, sqlite3.Error, csv.Error, UnicodeError) as exc:
        raise TakeoutImportError(f"Cannot import Takeout: {exc}") from exc


def preview_takeout(source: Path, database: Path | None = None) -> TakeoutImportReport:
    """Compare a ZIP or folder with one read-only snapshot; never create a database or cache."""
    return _sync(source, database, write=False)


def import_takeout(source: Path, database: Path | None = None, *,
                   expected: TakeoutImportReport | None = None) -> TakeoutImportReport:
    """Apply only changed records, optionally requiring an exact match with a previous preview."""
    return _sync(source, database, write=True, expected=expected)


class TakeoutLibrary:
    """Access one imported Takeout snapshot and its separate public-metadata cache."""

    source = "takeout"

    def __init__(self, database: Path | None = None) -> None:
        self.database = (database or default_takeout_database_path()).expanduser()
        self.metadata_database = default_takeout_metadata_database_path(self.database)

    @property
    def available(self) -> bool:
        return self.database.is_file()

    @property
    def imported_at(self) -> datetime | None:
        """Read the import timestamp even when a legacy snapshot needs a schema update."""
        if not self.available:
            return None
        try:
            uri = self.database.absolute().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                row = connection.execute("SELECT value FROM metadata WHERE key='imported_at'").fetchone()
            return datetime.fromisoformat(row[0]) if row else None
        except (sqlite3.Error, TypeError, ValueError):
            return None

    @property
    def compatible(self) -> bool:
        """Whether the snapshot can serve the current local-library views."""
        if not self.available:
            return False
        try:
            with sqlite3.connect(self.database) as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(songs)")}
        except sqlite3.DatabaseError:
            return False
        return {"video_id", "title", "album_title", "artist_text", "primary_artist"} <= columns

    def _query(self, sql: str, parameters: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        if not self.available:
            return []
        self.metadata_database.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.metadata_database) as metadata_connection:
            _create_metadata_cache_schema(metadata_connection)
        with sqlite3.connect(self.database) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("ATTACH DATABASE ? AS resolved_metadata", (str(self.metadata_database),))
            return list(connection.execute(sql, parameters))

    def missing_playlist_metadata_ids(self) -> list[str]:
        """Return unresolved playlist IDs absent from the authoritative Takeout songs."""
        return [
            row["video_id"]
            for row in self._query(
                """
                SELECT DISTINCT track.video_id
                FROM playlist_tracks AS track
                LEFT JOIN songs AS song ON song.video_id = track.video_id
                LEFT JOIN resolved_metadata.resolved_video_metadata AS resolved
                    ON resolved.video_id = track.video_id
                WHERE song.video_id IS NULL AND resolved.video_id IS NULL
                ORDER BY track.video_id
                """
            )
        ]

    def store_resolved_metadata(self, video_id: str, title: str, artist_text: str) -> None:
        """Persist one public video-ID lookup without modifying the Takeout snapshot."""
        if not VIDEO_ID_PATTERN.fullmatch(video_id):
            raise ValueError("video_id must be an 11-character YouTube video ID")
        normalized_title = title.strip()
        normalized_artist = artist_text.strip()
        if not normalized_title:
            raise ValueError("resolved metadata requires a non-empty title")
        self.metadata_database.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.metadata_database) as connection:
            _create_metadata_cache_schema(connection)
            connection.execute(
                """
                INSERT INTO resolved_video_metadata(video_id, title, artist_text, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    title = excluded.title,
                    artist_text = excluded.artist_text,
                    fetched_at = excluded.fetched_at
                """,
                (video_id, normalized_title, normalized_artist, datetime.now(UTC).isoformat()),
            )

    def enrich_missing_playlist_metadata(
        self,
        resolve: Callable[[str], tuple[str, str] | None],
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> TakeoutMetadataEnrichmentReport:
        """Resolve uncached playlist IDs, committing each success for safe resumption."""
        attempted = resolved = failed = 0
        for video_id in self.missing_playlist_metadata_ids():
            if should_stop is not None and should_stop():
                break
            attempted += 1
            try:
                metadata = resolve(video_id)
                if metadata is None:
                    failed += 1
                    continue
                title, artist_text = metadata
                self.store_resolved_metadata(video_id, title, artist_text)
                resolved += 1
            except Exception:
                failed += 1
        return TakeoutMetadataEnrichmentReport(attempted, resolved, failed)

    @staticmethod
    def _album_key(primary_artist: str, album_title: str) -> str:
        return json.dumps([primary_artist, album_title], ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _decode_album_key(album_key: str) -> tuple[str, str] | None:
        try:
            value = json.loads(album_key)
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(value, list) or len(value) != 2 or not all(isinstance(part, str) for part in value):
            return None
        return value[0], value[1]

    @staticmethod
    def _song_item(row: sqlite3.Row, *, local_id: str | None = None) -> MusicItem:
        return MusicItem(
            type=MusicItemType.SONG,
            title=row["title"],
            subtitle="  ·  ".join(part for part in (row["artist_text"], row["album_title"]) if part),
            video_id=row["video_id"],
            source=TakeoutLibrary.source,
            local_id=local_id,
        )

    def root_sections(self) -> list[MusicSection]:
        counts = {
            "songs": self._query("SELECT COUNT(*) AS count FROM songs")[0]["count"] if self.available else 0,
            "albums": self._query("SELECT COUNT(*) AS count FROM (SELECT 1 FROM songs GROUP BY primary_artist, album_title)")[0]["count"] if self.available else 0,
            "multi_track_albums": self._query("SELECT COUNT(*) AS count FROM (SELECT 1 FROM songs GROUP BY primary_artist, album_title HAVING COUNT(*) > 1)")[0]["count"] if self.available else 0,
            "artists": self._query("SELECT COUNT(DISTINCT primary_artist) AS count FROM songs")[0]["count"] if self.available else 0,
            "multi_track_artists": self._query("SELECT COUNT(*) AS count FROM (SELECT 1 FROM songs GROUP BY primary_artist HAVING COUNT(*) > 1)")[0]["count"] if self.available else 0,
        }
        imported_library = [
            MusicItem(
                MusicItemType.COLLECTION,
                "Songs",
                f"{counts['songs']} imported tracks",
                source=self.source,
                local_id="songs",
            )
        ]
        metadata_views = [
            MusicItem(
                MusicItemType.COLLECTION,
                "Artists",
                f"{counts['artists']} names from song metadata  ·  {counts['multi_track_artists']} with multiple tracks",
                source=self.source,
                local_id="artists",
            ),
            MusicItem(
                MusicItemType.COLLECTION,
                "Album groups",
                f"{counts['albums']} groups from song metadata  ·  {counts['multi_track_albums']} multi-track",
                source=self.source,
                local_id="albums",
            ),
        ]
        return [
            MusicSection("Imported library", imported_library),
            MusicSection("Browse by song metadata", metadata_views),
            MusicSection("Playlists", self.playlists()),
        ]

    def root_collections(self) -> list[MusicItem]:
        return [item for section in self.root_sections() for item in section.items]

    def songs(self) -> list[MusicItem]:
        return [self._song_item(row) for row in self._query(
            "SELECT * FROM songs ORDER BY primary_artist COLLATE NOCASE, album_title COLLATE NOCASE, title COLLATE NOCASE, video_id"
        )]

    def albums(self) -> list[MusicItem]:
        rows = self._query(
            """
            SELECT primary_artist, album_title, COUNT(*) AS track_count
            FROM songs
            GROUP BY primary_artist, album_title
            ORDER BY primary_artist COLLATE NOCASE, album_title COLLATE NOCASE
            """
        )
        return [
            MusicItem(
                MusicItemType.ALBUM,
                row["album_title"],
                f"{row['primary_artist']}  ·  {row['track_count']} saved track{'s' if row['track_count'] != 1 else ''}",
                source=self.source,
                local_id=self._album_key(row["primary_artist"], row["album_title"]),
            )
            for row in rows
        ]

    def artists(self) -> list[MusicItem]:
        rows = self._query(
            """
            SELECT primary_artist, COUNT(*) AS track_count
            FROM songs
            GROUP BY primary_artist
            ORDER BY primary_artist COLLATE NOCASE
            """
        )
        return [
            MusicItem(
                MusicItemType.ARTIST,
                row["primary_artist"],
                f"{row['track_count']} saved track{'s' if row['track_count'] != 1 else ''}",
                source=self.source,
                local_id=row["primary_artist"],
            )
            for row in rows
        ]

    def playlists(self) -> list[MusicItem]:
        rows = self._query(
            """
            SELECT playlist.playlist_id, playlist.title,
                   COUNT(track.position) AS track_count,
                   COUNT(song.video_id) AS takeout_metadata_count,
                   COUNT(resolved.video_id) AS public_metadata_count
            FROM playlists AS playlist
            LEFT JOIN playlist_tracks AS track ON track.playlist_id = playlist.playlist_id
            LEFT JOIN songs AS song ON song.video_id = track.video_id
            LEFT JOIN resolved_metadata.resolved_video_metadata AS resolved
                ON resolved.video_id = track.video_id
            GROUP BY playlist.playlist_id, playlist.title
            ORDER BY
                CASE
                    WHEN playlist.title = 'Favorite Songs' THEN 0
                    WHEN COUNT(track.position) > 0 THEN 1
                    ELSE 2
                END,
                playlist.title COLLATE NOCASE
            """
        )
        return [
            MusicItem(
                MusicItemType.PLAYLIST,
                row["title"],
                (
                    f"{row['track_count']} tracks"
                    if row["public_metadata_count"] == 0
                    and row["track_count"] == row["takeout_metadata_count"]
                    else (
                        f"{row['track_count']} tracks  ·  {row['takeout_metadata_count']} named in Takeout"
                        f"  ·  {row['public_metadata_count']} resolved publicly"
                    )
                ) if row["track_count"] else "No tracks exported",
                source=self.source,
                local_id=row["playlist_id"],
            )
            for row in rows
        ]

    def album_tracks(self, album_key: str) -> list[MusicItem]:
        identity = self._decode_album_key(album_key)
        if identity is None:
            return []
        primary_artist, album_title = identity
        return [self._song_item(row, local_id=album_key) for row in self._query(
            "SELECT * FROM songs WHERE primary_artist = ? AND album_title = ? ORDER BY title COLLATE NOCASE, video_id",
            (primary_artist, album_title),
        )]

    def artist_tracks(self, primary_artist: str) -> list[MusicItem]:
        return [self._song_item(row, local_id=primary_artist) for row in self._query(
            "SELECT * FROM songs WHERE primary_artist = ? ORDER BY album_title COLLATE NOCASE, title COLLATE NOCASE, video_id",
            (primary_artist,),
        )]

    def playlist_tracks(self, playlist_id: str) -> list[MusicItem]:
        rows = self._query(
            """
            SELECT track.video_id, track.position,
                   COALESCE(song.title, resolved.title, 'Video ' || track.video_id) AS title,
                   COALESCE(song.album_title, '') AS album_title,
                   COALESCE(song.artist_text, resolved.artist_text, 'Metadata unavailable in Takeout') AS artist_text
            FROM playlist_tracks AS track
            LEFT JOIN songs AS song ON song.video_id = track.video_id
            LEFT JOIN resolved_metadata.resolved_video_metadata AS resolved
                ON resolved.video_id = track.video_id
            WHERE track.playlist_id = ?
            ORDER BY track.position
            """,
            (playlist_id,),
        )
        return [self._song_item(row, local_id=playlist_id) for row in rows]
