"""Read only the music tables of an archive, with the same delta as a folder."""
import json
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from click.testing import CliRunner
import pytest

from bt_music_remote import takeout
from bt_music_remote.cli import main


ROOT = 'Takeout/' + takeout.TAKEOUT_DIRECTORY + '/'
SONGS = 'music (library and uploads)/music library songs.csv'
LISTS = 'playlists/playlists.csv'
TRACKS = 'playlists/Question_ videos.csv'


def tables(title='First'):
    return {
        SONGS: 'Video ID,Song Title,Album Title,Artist Name 1,Artist Name 6\n'
               f' -irstVideo1,{title},Album,Artist,Guest\n',
        LISTS: 'Playlist ID,Playlist title (original),Playlist video order,Playlist visibility\n'
               'P1,Question?,Manual,Private\n',
        TRACKS: 'Video ID,Playlist video creation timestamp\n -irstVideo1,a\notherVideo2,b\n',
    }


def pack(path, data, prefix=ROOT):
    with ZipFile(path, 'w', compression=ZIP_DEFLATED) as z:
        for name, value in data.items():
            z.writestr(prefix + name, value)
        z.writestr('Takeout/Other/unrelated.txt', b'not part of the music library')
    return path


def test_folder_and_archive_keep_all_artists_and_sanitized_playlist(tmp_path):
    data = tables()
    root = tmp_path / ROOT
    for name, value in data.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(value)
    db = tmp_path / 'out/library.sqlite'
    report = takeout.import_takeout(root, db)
    assert not report.missing_playlist_files
    assert report.added_songs[0].artist_text == 'Artist, Guest'
    assert [t.video_id for t in takeout.TakeoutLibrary(db).playlist_tracks('P1')] == ['-irstVideo1', 'otherVideo2']
    assert not takeout.preview_takeout(pack(tmp_path / 'export.zip', data), db).has_changes


def test_zip_review_apply_delta_and_noop(tmp_path, monkeypatch):
    db = tmp_path / 'out/library.sqlite'
    path = pack(tmp_path / 'takeout.ZIP', tables(), prefix=takeout.TAKEOUT_DIRECTORY + '/')
    opened = []
    original_open = ZipFile.open

    def record(self, name, *args, **kwargs):
        opened.append(name.filename if isinstance(name, ZipInfo) else name)
        return original_open(self, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, 'open', record)
    initial_files = set(tmp_path.rglob('*'))
    review = takeout.preview_takeout(path, db)
    assert review.source == path and review.playlist_track_count == 2
    assert not db.parent.exists() and set(tmp_path.rglob('*')) == initial_files
    assert len(opened) == 3 and not any('unrelated' in n for n in opened)
    assert takeout.import_takeout(path, db, expected=review) == review
    manifest = db.with_name('manifest.json')
    assert json.loads(manifest.read_text())['source'] == str(path)
    cache = db.with_name('metadata.sqlite')
    cache.write_bytes(b'preserve this cache')
    data = tables('Revised')
    data[SONGS] += 'otherVideo2,Second,Music,Test,\n'
    data[TRACKS] = data[TRACKS].replace('otherVideo2,b\n', '')
    pack(path, data)
    review = takeout.preview_takeout(path, db)
    assert [s.title for s in review.added_songs] == ['Second']
    assert review.updated_song_count == review.updated_playlist_count == 1
    assert review.playlist_track_count == 1
    takeout.import_takeout(path, db, expected=review)
    before = [f.read_bytes() for f in (path, db, manifest)]
    assert not takeout.import_takeout(path, db).has_changes
    assert [f.read_bytes() for f in (path, db, manifest)] == before
    assert cache.read_bytes() == b'preserve this cache'


def test_replaced_zip_requires_new_preview(tmp_path):
    db = tmp_path / 'out/library.sqlite'
    path = pack(tmp_path / 'takeout.zip', tables())
    review = takeout.preview_takeout(path, db)
    pack(path, tables('Other'))
    with pytest.raises(takeout.TakeoutImportError, match='changed since preview'):
        takeout.import_takeout(path, db, expected=review)
    assert not db.parent.exists()


@pytest.mark.parametrize('bad', ['traversal', 'absolute', 'duplicate', 'symlink', 'missing', 'ambiguous',
                                  'two roots', 'corrupt', 'limit', 'file link'])
def test_zip_rejects_unsafe_or_ambiguous_input(tmp_path, bad, monkeypatch):
    db = tmp_path / 'out/library.sqlite'
    path = pack(tmp_path / 'takeout.zip', tables())
    takeout.import_takeout(path, db)
    before = {p: p.read_bytes() for p in db.parent.iterdir()}
    data = tables('Changed')
    if bad == 'missing':
        del data[TRACKS]
    if bad == 'ambiguous':
        data[LISTS] += 'P2,Question_,Manual,Public\n'
    pack(path, data)
    with ZipFile(path, 'a') as z:
        if bad == 'traversal':
            z.writestr('../escaped', 'x')
        if bad == 'absolute':
            z.writestr('/absolute', 'x')
        if bad == 'duplicate':
            with pytest.warns(UserWarning):
                z.writestr(ROOT + SONGS, data[SONGS])
        if bad == 'symlink':
            info = ZipInfo(ROOT + 'playlists/link.csv')
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, '/tmp/example')
        if bad == 'two roots':
            z.writestr(takeout.TAKEOUT_DIRECTORY + '/' + SONGS, data[SONGS])
    if bad == 'corrupt':
        path.write_bytes(b'PK')
    if bad == 'limit':
        monkeypatch.setattr(takeout, 'MAX_ZIP_CSV_BYTES', 40)
    if bad == 'file link':
        path.symlink_to(path.rename(tmp_path / 'other.zip'))
    with pytest.raises(takeout.TakeoutImportError):
        takeout.import_takeout(path, db)
    assert {p: p.read_bytes() for p in db.parent.iterdir()} == before
    assert not (tmp_path.parent / 'escaped').exists()


def test_zip_cli(tmp_path):
    path = pack(tmp_path / 'export.zip', tables())
    result = CliRunner().invoke(main, ['import-takeout', str(path), '--output', str(tmp_path / 'out/library.sqlite')])
    assert result.exit_code == 0, result.output
    assert '1 added, 0 removed' in result.output and '2 playlist tracks' in result.output
