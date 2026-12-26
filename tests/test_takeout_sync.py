"""Differential imports against real, isolated Takeout CSVs and SQLite files."""
from datetime import datetime
import json
from pathlib import Path
import sqlite3

import pytest

from ytmusic_connect import takeout


SONGS = "Video ID,Song Title,Album Title,Artist Name 1\n"
PLAYLISTS = "Playlist ID,Playlist title (original),Playlist video order,Playlist visibility\n"
TRACKS = "Video ID,Playlist video creation timestamp\n"


@pytest.fixture
def export(tmp_path):
    root = tmp_path / "Takeout" / takeout.TAKEOUT_DIRECTORY
    songs = root / "music (library and uploads)" / "music library songs.csv"
    songs.parent.mkdir(parents=True)
    songs.write_text(SONGS + "albumTrack1,One,A,B\nalbumTrack2,Two,A,B\notherTrack1,Keep,A,B\n")
    lists = root / "playlists" / "playlists.csv"
    lists.parent.mkdir()
    lists.write_text(PLAYLISTS + "P1,Mix,Manual,Public\nP2,Missing,Manual,Private\n")
    tracks = lists.with_name("Mix videos.csv")
    tracks.write_text(TRACKS + "albumTrack2,x\nunknownVid1,y\n")
    return root, tmp_path / "out" / "library.sqlite", songs, lists, tracks


def test_duplicate_playlist_titles_never_share_membership(export):
    root, db, _, lists, _ = export
    takeout.import_takeout(root, db)
    before = db.read_bytes()
    lists.write_text(lists.read_text().replace('Missing', 'Mix'))
    with pytest.raises(takeout.TakeoutImportError, match='Ambiguous'):
        takeout.import_takeout(root, db)
    assert db.read_bytes() == before


def test_slash_in_display_title_is_never_used_as_a_path(export):
    root, db, _, lists, _ = export
    lists.write_text(lists.read_text().replace('Missing', 'AC/DC'))
    report = takeout.import_takeout(root, db)
    assert report.missing_playlist_files == ('AC/DC videos.csv',)
    assert report.playlist_track_count == 2
    assert takeout.TakeoutLibrary(db).playlist_tracks('P2') == []


def test_missing_file_cannot_silently_clear_previous_playlist(export):
    root, db, _, _, tracks = export
    takeout.import_takeout(root, db)
    tracks.unlink()
    with pytest.raises(takeout.TakeoutImportError, match='incomplete'):
        takeout.import_takeout(root, db)
    assert len(takeout.TakeoutLibrary(db).playlist_tracks('P1')) == 2


def test_preview_is_read_only_and_first_import_matches_it(export):
    root, db, songs, _, tracks = export
    songs.write_text(songs.read_text() + "bad,Skip,A,B\n")
    tracks.write_text(tracks.read_text() + "invalid,z\n")
    preview = takeout.preview_takeout(root.parent.parent, db)
    assert preview == takeout.preview_takeout(root, db)
    assert not db.parent.exists()
    assert preview.has_changes and preview.fingerprint
    assert preview.invalid_video_id_count == 2
    assert preview.missing_playlist_files == ("Missing videos.csv",)
    assert preview.added_playlist_count == 2
    assert len(preview.added_songs) == 3 and not preview.removed_songs
    assert takeout.import_takeout(root.parent, db, expected=preview) == preview
    assert not db.with_name("metadata.sqlite").exists()
    manifest = json.loads(db.with_name("manifest.json").read_text())
    assert manifest["library_song_count"] == 3 and manifest["invalid_video_id_count"] == 2
    assert manifest["source"] == str(root)


def test_delta_applies_only_changed_rows_preserving_playlist_order_and_cache(export):
    root, db, songs, lists, tracks = export
    takeout.import_takeout(root, db)
    lib = takeout.TakeoutLibrary(db)
    lib.store_resolved_metadata("unknownVid1", "From cache", "Artist")
    cache = lib.metadata_database.read_bytes()
    with sqlite3.connect(db) as con:
        for table, condition in [("songs", "old.video_id='otherTrack1'"),
                                 ("playlists", "old.playlist_id='P1'"),
                                 ("playlist_tracks", "old.position=1")]:
            for verb in ("DELETE", "UPDATE"):
                con.execute(f"CREATE TRIGGER guard_{table}_{verb} BEFORE {verb} ON {table} "
                            f"WHEN {condition} BEGIN SELECT RAISE(ABORT, 'unchanged row'); END")
    inode = db.stat().st_ino
    songs.write_text(SONGS + "albumTrack1,Renamed,A,B\nalbumTrack3,Three,A,B\notherTrack1,Keep,A,B\n")
    lists.write_text(PLAYLISTS + "P1,Mix,Manual,Public\nP3,New,Manual,Private\n")
    tracks.write_text(TRACKS + "albumTrack3,z\nunknownVid1,y\nalbumTrack3,x\n")
    preview = takeout.preview_takeout(root, db)
    assert [(s.title, s.video_id) for s in preview.added_songs] == [("Three", "albumTrack3")]
    assert [(s.title, s.video_id) for s in preview.removed_songs] == [("Two", "albumTrack2")]
    assert preview.updated_song_count == 1
    assert (preview.added_playlist_count, preview.removed_playlist_count, preview.updated_playlist_count) == (1, 1, 1)
    assert takeout.import_takeout(root, db, expected=preview) == preview
    assert db.stat().st_ino == inode and lib.metadata_database.read_bytes() == cache
    assert [s.title for s in lib.playlist_tracks("P1")] == ["Three", "From cache", "Three"]
    assert sorted(s.title for s in lib.songs()) == ["Keep", "Renamed", "Three"]
    assert {p.local_id for p in lib.playlists()} == {"P1", "P3"}
    assert {p.name for p in db.parent.iterdir()} == {"library.sqlite", "manifest.json", "metadata.sqlite"}


def test_no_change_keeps_database_manifest_and_import_date_untouched(export):
    root, db, *_ = export
    lib = takeout.TakeoutLibrary(db)
    assert lib.imported_at is None
    takeout.import_takeout(root, db)
    timestamp = lib.imported_at
    assert isinstance(timestamp, datetime) and timestamp.tzinfo
    manifest = db.with_name("manifest.json")
    before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in (db, manifest)]
    result = takeout.import_takeout(root, db)
    assert not result.has_changes
    assert [(p.stat().st_mtime_ns, p.read_bytes()) for p in (db, manifest)] == before
    assert lib.imported_at == timestamp


def test_legacy_library_timestamp_and_reimport(export):
    root, db, *_ = export
    db.parent.mkdir()
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE songs(video_id TEXT PRIMARY KEY, title TEXT, album_title TEXT, artist_text TEXT);
            INSERT INTO songs VALUES ('deletedVid1', 'Removed', 'A', 'B');
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            INSERT INTO metadata VALUES ('imported_at', '2022-01-02T03:04:05+00:00');
        """)
    lib = takeout.TakeoutLibrary(db)
    assert lib.imported_at == datetime.fromisoformat('2022-01-02T03:04:05+00:00')
    preview = takeout.preview_takeout(root, db)
    assert preview.removed_songs[0].title == "Removed"
    assert not lib.compatible
    takeout.import_takeout(root, db, expected=preview)
    assert lib.compatible and len(lib.songs()) == 3
    assert lib.imported_at.year != 2022
    with sqlite3.connect(db) as con:
        con.execute("UPDATE metadata SET value='nonsense' WHERE key='imported_at'")
    assert lib.imported_at is None


@pytest.mark.parametrize("change", ["csv", "timestamps", "database", "new_database", "deleted_database"])
def test_stale_preview_refuses_even_changes_with_same_counts(export, change):
    root, db, songs, _, tracks = export
    if change != "new_database":
        takeout.import_takeout(root, db)
    songs.write_text(songs.read_text().replace("One", "NEW"))
    preview = takeout.preview_takeout(root, db)
    if change == "csv":
        songs.write_text(songs.read_text().replace("NEW", "ALT"))
    elif change == "timestamps":
        tracks.write_text(tracks.read_text().replace(",x", ",w"))
    elif change == "database":
        with sqlite3.connect(db) as con:
            con.execute("UPDATE songs SET title='old' WHERE title='One'")
    elif change == "deleted_database":
        db.unlink()
    else:
        takeout.import_takeout(root, db)
    before = {p: p.read_bytes() for p in db.parent.iterdir()}
    with pytest.raises(takeout.TakeoutImportError, match="changed|stale"):
        takeout.import_takeout(root, db, expected=preview)
    assert {p: p.read_bytes() for p in db.parent.iterdir()} == before


@pytest.mark.parametrize("problem", ["empty", "invalid", "duplicate", "short", "extra", "unclosed", "bad_header",
                                     "bad_bytes", "empty_id", "bad_tracks", "duplicate_list", "missing_songs"])
def test_corrupt_source_cannot_replace_valid_library(export, problem):
    root, db, songs, lists, tracks = export
    takeout.import_takeout(root, db)
    before = {p: p.read_bytes() for p in db.parent.iterdir()}
    if problem == "empty":
        songs.write_text(SONGS)
    elif problem == "invalid":
        songs.write_text(SONGS + "bad,Oops,A,B\n")
    elif problem == "duplicate":
        songs.write_text(songs.read_text() + "albumTrack1,Duplicate,A,B\n")
    elif problem == "short":
        songs.write_text(SONGS + "albumTrack1,Truncated\n")
    elif problem == "extra":
        songs.write_text(SONGS + "albumTrack1,Truncated,A,B,extra\n")
    elif problem == "unclosed":
        songs.write_text(SONGS + 'albumTrack1,Song,A,"Artist')
    elif problem == "bad_header":
        songs.write_text("Video ID,Song Title\n")
    elif problem == "bad_bytes":
        songs.write_bytes(b"\xff\xfe")
    elif problem == "empty_id":
        lists.write_text(PLAYLISTS + ",Bad,Manual,Private\n")
    elif problem == "bad_tracks":
        tracks.write_text(TRACKS + "bad,x\n")
    elif problem == "duplicate_list":
        lists.write_text(lists.read_text() + "P1,Duplicate,Manual,Private\n")
    else:
        songs.unlink()
    with pytest.raises(takeout.TakeoutImportError):
        takeout.import_takeout(root, db)
    assert {p: p.read_bytes() for p in db.parent.iterdir()} == before


@pytest.mark.parametrize("case", ["../escape", "/absolute", "..\\escape", "song_link", "directory_link",
                                  "missing_link", "hard_link", "root_link", "output_link", "source_parent", "zip"])
def test_unsafe_paths_are_rejected_without_writing(export, tmp_path, case):
    root, db, songs, lists, tracks = export
    if case == "song_link":
        songs.symlink_to(songs.rename(tmp_path / "other.csv"))
    elif case == "directory_link":
        lists.parent.symlink_to(lists.parent.rename(tmp_path / "external"), target_is_directory=True)
    elif case == "missing_link":
        lists.with_name("Missing videos.csv").symlink_to(tmp_path / "gone")
    elif case == "hard_link":
        tracks.hardlink_to(tracks.rename(tmp_path / "outside.csv"))
    elif case == "root_link":
        root.symlink_to(root.rename(tmp_path / "external"), target_is_directory=True)
    elif case == "output_link":
        db.parent.symlink_to(tmp_path, target_is_directory=True)
    elif case == "source_parent":
        root = root / ".." / root.name
    elif case == "zip":
        root = tmp_path / "export.zip"
        root.write_bytes(b"PK")
    else:
        lists.write_text(PLAYLISTS + f"P1,{case},Manual,Public\n")
    with pytest.raises(takeout.TakeoutImportError):
        takeout.import_takeout(root, db)
    assert not db.exists()


def test_failed_update_rolls_back_all_rows_and_manifest(export):
    root, db, songs, _, tracks = export
    takeout.import_takeout(root, db)
    songs.write_text(SONGS + "albumTrack1,Changed,A,B\n")
    tracks.write_text(TRACKS + "albumTrack1,z\n")
    with sqlite3.connect(db) as con:
        con.execute("CREATE TRIGGER stop BEFORE UPDATE ON playlist_tracks "
                    "BEGIN SELECT RAISE(ABORT,'test failure'); END")
    old = {p: p.read_bytes() for p in db.parent.iterdir()}
    with pytest.raises(takeout.TakeoutImportError):
        takeout.import_takeout(root, db)
    assert old == {p: p.read_bytes() for p in db.parent.iterdir()}


@pytest.mark.parametrize("existing", [True, False])
def test_manifest_publish_failure_cannot_publish_new_data(export, monkeypatch, existing):
    root, db, songs, *_ = export
    db.parent.mkdir()
    if existing:
        takeout.import_takeout(root, db)
    songs.write_text(SONGS + "albumTrack1,Changed,A,B\n")
    old = {p: p.read_bytes() for p in db.parent.iterdir()}
    replace = takeout.os.replace

    def fail_manifest(source, dest):
        if Path(dest).name == "manifest.json":
            raise OSError("disk error")
        return replace(source, dest)

    monkeypatch.setattr(takeout.os, "replace", fail_manifest)
    with pytest.raises(takeout.TakeoutImportError):
        takeout.import_takeout(root, db)
    assert old == {p: p.read_bytes() for p in db.parent.iterdir()}


def test_stale_first_preview_creates_nothing(export):
    root, db, songs, *_ = export
    preview = takeout.preview_takeout(root, db)
    songs.write_text(songs.read_text().replace("One", "Changed"))
    with pytest.raises(takeout.TakeoutImportError, match="changed"):
        takeout.import_takeout(root, db, expected=preview)
    assert not db.parent.exists()


def test_first_import_never_exposes_uncommitted_database(export, monkeypatch):
    root, db, *_ = export
    replace = takeout.os.replace

    def observe(source, target):
        if Path(target).name == "manifest.json":
            assert not db.exists()
        return replace(source, target)

    monkeypatch.setattr(takeout.os, "replace", observe)
    takeout.import_takeout(root, db)
    assert takeout.TakeoutLibrary(db).compatible


def test_playlist_order_only_is_a_change_and_commit_failure_restores_manifest(export):
    root, db, _, _, tracks = export
    takeout.import_takeout(root, db)
    tracks.write_text(TRACKS + "unknownVid1,y\nalbumTrack2,x\n")
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE deferred(ref TEXT REFERENCES songs(video_id) DEFERRABLE INITIALLY DEFERRED);
            CREATE TRIGGER invalid_ref AFTER UPDATE ON playlist_tracks
            BEGIN INSERT INTO deferred VALUES ('missing'); END;
        """)
    preview = takeout.preview_takeout(root, db)
    assert preview.updated_playlist_count == 1 and not preview.updated_song_count
    old = {p: p.read_bytes() for p in db.parent.iterdir()}
    with pytest.raises(takeout.TakeoutImportError, match="FOREIGN KEY"):
        takeout.import_takeout(root, db, expected=preview)
    assert old == {p: p.read_bytes() for p in db.parent.iterdir()}
    with sqlite3.connect(db) as con:
        con.execute("DROP TRIGGER invalid_ref")
    takeout.import_takeout(root, db)
    assert [s.video_id for s in takeout.TakeoutLibrary(db).playlist_tracks("P1")] == ["unknownVid1", "albumTrack2"]


def test_stale_manifest_is_not_overwritten(export):
    root, db, songs, *_ = export
    takeout.import_takeout(root, db)
    songs.write_text(songs.read_text().replace("One", "Changed"))
    preview = takeout.preview_takeout(root, db)
    manifest = db.with_name("manifest.json")
    manifest.write_text("{}")
    with pytest.raises(takeout.TakeoutImportError, match="changed"):
        takeout.import_takeout(root, db, expected=preview)
    assert manifest.read_text() == "{}"


@pytest.mark.parametrize("name", ["library.sqlite-journal", "library.sqlite-wal", "library.sqlite-shm", "manifest.json"])
def test_linked_sqlite_sidecars_are_rejected_before_first_import(export, name):
    root, db, *_ = export
    db.parent.mkdir()
    db.with_name(name).symlink_to(db.parent / "outside")
    with pytest.raises(takeout.TakeoutImportError, match="Unsafe"):
        takeout.import_takeout(root, db)
    assert not db.exists()


def test_first_publish_failure_leaves_no_manifest_or_partial_files(export, monkeypatch):
    root, db, *_ = export

    def fail_link(*args):
        raise OSError("cannot create output")

    monkeypatch.setattr(takeout.os, "link", fail_link)
    with pytest.raises(takeout.TakeoutImportError):
        takeout.import_takeout(root, db)
    assert not list(db.parent.iterdir())
