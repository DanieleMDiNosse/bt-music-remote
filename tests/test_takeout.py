"""Tests for deterministic Google Takeout library snapshots."""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from bt_music_remote.takeout import TakeoutLibrary, TakeoutMetadataEnrichmentReport, import_takeout
from bt_music_remote.ytmusic import MusicItemType


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _takeout_source(tmp_path: Path) -> Path:
    root = tmp_path / "export" / "Takeout" / "YouTube and YouTube Music"
    _write_csv(
        root / "music (library and uploads)" / "music library songs.csv",
        ["Video ID", "Song Title", "Album Title", "Artist Name 1", "Artist Name 2"],
        [
            {"Video ID": "albumTrack1", "Song Title": "Opener", "Album Title": "Album", "Artist Name 1": "Artist", "Artist Name 2": ""},
            {"Video ID": "albumTrack2", "Song Title": "Closer", "Album Title": "Album", "Artist Name 1": "Artist", "Artist Name 2": "Guest"},
            {"Video ID": "otherTrack1", "Song Title": "Other", "Album Title": "Album", "Artist Name 1": "Other artist", "Artist Name 2": ""},
        ],
    )
    _write_csv(
        root / "playlists" / "playlists.csv",
        ["Playlist ID", "Playlist title (original)", "Playlist video order", "Playlist visibility"],
        [
            {"Playlist ID": "PL1", "Playlist title (original)": "Mixed", "Playlist video order": "Manual", "Playlist visibility": "Private"},
            {"Playlist ID": "PL2", "Playlist title (original)": "No file", "Playlist video order": "Manual", "Playlist visibility": "Public"},
        ],
    )
    _write_csv(
        root / "playlists" / "Mixed videos.csv",
        ["Video ID", "Playlist video creation timestamp"],
        [
            {"Video ID": "albumTrack2", "Playlist video creation timestamp": "2026-08-25T08:00:00Z"},
            {"Video ID": "unknownVid1", "Playlist video creation timestamp": "2026-08-25T08:01:00Z"},
        ],
    )
    return root.parent.parent


def test_import_takeout_builds_a_static_library_snapshot(tmp_path: Path) -> None:
    source = _takeout_source(tmp_path)
    database = tmp_path / "snapshot" / "library.sqlite"

    report = import_takeout(source, database)
    library = TakeoutLibrary(database)

    assert report.library_song_count == 3
    assert report.playlist_count == 2
    assert report.playlist_track_count == 2
    assert report.playlist_tracks_without_metadata == 1
    sections = library.root_sections()
    assert [section.title for section in sections] == [
        "Imported library",
        "Browse by song metadata",
        "Playlists",
    ]
    assert [item.title for item in sections[0].items] == ["Songs"]
    assert [item.title for item in sections[1].items] == ["Artists", "Album groups"]
    assert [item.title for item in sections[2].items] == ["Mixed", "No file"]
    assert [item.title for item in library.songs()] == ["Closer", "Opener", "Other"]
    albums = library.albums()
    assert [(item.title, item.subtitle, item.type) for item in albums] == [
        ("Album", "Artist  ·  2 saved tracks", MusicItemType.ALBUM),
        ("Album", "Other artist  ·  1 saved track", MusicItemType.ALBUM),
    ]
    assert albums[0].local_id != albums[1].local_id
    assert [item.title for item in library.album_tracks(albums[0].local_id or "")] == ["Closer", "Opener"]
    assert [item.title for item in library.album_tracks(albums[1].local_id or "")] == ["Other"]
    assert [(item.title, item.subtitle) for item in library.artists()] == [
        ("Artist", "2 saved tracks"),
        ("Other artist", "1 saved track"),
    ]
    playlist_tracks = library.playlist_tracks("PL1")
    assert [(item.title, item.video_id) for item in playlist_tracks] == [
        ("Closer", "albumTrack2"),
        ("Video unknownVid1", "unknownVid1"),
    ]
    assert library.playlist_tracks("PL2") == []


def test_library_detects_snapshot_from_an_older_schema(tmp_path: Path) -> None:
    database = tmp_path / "library.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE songs (video_id TEXT PRIMARY KEY, title TEXT, album_title TEXT, artist_text TEXT)"
        )

    assert TakeoutLibrary(database).compatible is False


def test_library_uses_cached_public_metadata_for_missing_playlist_tracks(tmp_path: Path) -> None:
    source = _takeout_source(tmp_path)
    database = tmp_path / "snapshot" / "library.sqlite"
    import_takeout(source, database)
    library = TakeoutLibrary(database)

    assert library.missing_playlist_metadata_ids() == ["unknownVid1"]
    library.store_resolved_metadata("unknownVid1", "Resolved title", "Resolved artist")

    tracks = library.playlist_tracks("PL1")
    assert [(item.title, item.subtitle) for item in tracks] == [
        ("Closer", "Artist, Guest  ·  Album"),
        ("Resolved title", "Resolved artist"),
    ]
    assert library.playlists()[0].subtitle == "2 tracks  ·  1 named in Takeout  ·  1 resolved publicly"
    assert library.missing_playlist_metadata_ids() == []


def test_metadata_enrichment_is_incremental_and_preserves_failures_for_retry(tmp_path: Path) -> None:
    source = _takeout_source(tmp_path)
    database = tmp_path / "snapshot" / "library.sqlite"
    import_takeout(source, database)
    library = TakeoutLibrary(database)
    calls: list[str] = []

    def resolve(video_id: str) -> tuple[str, str] | None:
        calls.append(video_id)
        return ("Resolved title", "Resolved artist")

    report = library.enrich_missing_playlist_metadata(resolve)

    assert report == TakeoutMetadataEnrichmentReport(attempted=1, resolved=1, failed=0)
    assert calls == ["unknownVid1"]
    assert library.missing_playlist_metadata_ids() == []
    assert library.enrich_missing_playlist_metadata(resolve) == TakeoutMetadataEnrichmentReport(
        attempted=0,
        resolved=0,
        failed=0,
    )
