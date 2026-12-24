"""Local discovery of Google Takeout folders and ZIPs."""
from __future__ import annotations

import hashlib
import os
import re
import zipfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from .takeout import MAX_ZIP_BYTES, TAKEOUT_DIRECTORY, TakeoutImportError, TakeoutImportReport, TakeoutLibrary, preview_takeout


PROJECT_TAKEOUTS = Path(__file__).resolve().parents[1] / 'zip' / 'takeouts'


def downloads_directories() -> list[Path]:
    home = Path.home()
    configured = os.environ.get('XDG_DOWNLOAD_DIR')
    if not configured:
        config = Path(os.environ.get('XDG_CONFIG_HOME', home / '.config')) / 'user-dirs.dirs'
        try:
            match = re.search(r'^XDG_DOWNLOAD_DIR="([^"\n]+)"\s*$', config.read_text(encoding='utf-8'), re.M)
        except (OSError, UnicodeError):
            match = None
        if match:
            configured = match[1]
    if configured:
        folder = Path(configured.replace('$HOME', str(home), 1))
        if folder.is_absolute():
            # Some desktop environments use $HOME itself to disable Downloads.
            return [folder] if folder not in (home, Path('/')) and '..' not in folder.parts else []
    return [home / name for name in ('Downloads', 'Scaricati', 'Download')]


def _timestamp(root: Path) -> float | None:
    """Use local extraction/change times, not an alleged Google export date."""
    songs = root / 'music (library and uploads)' / 'music library songs.csv'
    index = root / 'playlists' / 'playlists.csv'
    if any(p.is_symlink() for p in (root, *root.parents, songs.parent, songs, index.parent, index)):
        return None
    if not songs.is_file() or not index.is_file():
        return None
    paths = [root, songs, index, index.parent]
    paths.extend(p for p in index.parent.glob('* videos.csv') if not p.is_symlink() and p.is_file())
    return max(max(s.st_mtime, s.st_ctime) for s in map(Path.stat, paths))


@lru_cache(maxsize=128)
def _archive_digest(path: Path, revision: tuple[int, int, int, int]) -> bytes:
    """Avoid rereading unchanged ZIPs every minute. Never used to validate an import."""
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def _archives(downloads: list[Path]) -> dict[Path, float]:
    # Prefer the project copy if Downloads contains the same archive.
    archives: dict[Path, float] = {}
    seen: set[bytes] = set()
    for folder in dict.fromkeys([PROJECT_TAKEOUTS, *downloads]):
        if any(p.is_symlink() for p in (folder, *folder.parents)):
            continue
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for path in entries:
            if path.suffix.lower() != '.zip' or path.is_symlink():
                continue
            if folder != PROJECT_TAKEOUTS and not path.name.lower().startswith('takeout'):
                continue
            try:
                info = path.stat()
                if not path.is_file() or info.st_nlink != 1:
                    continue
                if folder != PROJECT_TAKEOUTS and not zipfile.is_zipfile(path):
                    continue
                if info.st_size <= MAX_ZIP_BYTES:
                    revision = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    digest = _archive_digest(path, revision)
                    if digest in seen:
                        continue
                    seen.add(digest)
                archives[path] = max(info.st_mtime, info.st_ctime)
            except OSError:
                continue
    return archives


def _candidates() -> list[tuple[Path, float]]:
    downloads = downloads_directories()
    candidates = _archives(downloads)
    for folder in downloads:
        if any(p.is_symlink() for p in (folder, *folder.parents)):
            continue
        try:
            # Downloads/Takeout/... or Downloads/<extraction folder>/[Takeout/]...
            parents = [folder, *(p for p in folder.iterdir() if not p.is_symlink() and p.is_dir())]
        except OSError:
            continue
        for parent in parents:
            for root in (parent / TAKEOUT_DIRECTORY, parent / 'Takeout' / TAKEOUT_DIRECTORY):
                try:
                    if root not in candidates and root.is_dir():
                        stamp = _timestamp(root)
                        if stamp is not None:
                            candidates[root] = stamp
                except OSError:
                    continue
    return sorted(candidates.items(), key=lambda pair: (-pair[1], str(pair[0])))


def discover_exports() -> list[Path]:
    return [root for root, _ in _candidates()]


def sync_label(library: TakeoutLibrary) -> str:
    imported = library.imported_at
    last = format_date(imported)
    status = 'Open ZIP or folder'
    for root, stamp in _candidates():
        if imported and stamp <= imported.timestamp():
            break
        try:
            if preview_takeout(root, library.database).has_changes:
                status = 'Review ZIP or folder'
                break
        except TakeoutImportError:
            status = 'Check ZIP or folder'
    return f'Takeout · {status} (s)  |  {last}'


def format_date(imported: datetime | None) -> str:
    return imported.astimezone().strftime('Last sync %Y-%m-%d %H:%M') if imported else 'No sync date'


def describe(report: TakeoutImportReport) -> str:
    lines = [f'{report.library_song_count} songs · {report.playlist_count} playlists · '
             f'{report.playlist_track_count} playlist entries']
    if not report.has_changes:
        lines.append('No changes. The library is up to date for this export.')
    else:
        lines.extend((f'Songs: +{len(report.added_songs)}  −{len(report.removed_songs)}  ·  '
                      f'{report.updated_song_count} updated',
                      f'Playlists: +{report.added_playlist_count}  −{report.removed_playlist_count}  ·  '
                      f'{report.updated_playlist_count} updated'))
    if report.invalid_video_id_count:
        lines.append(f'Warning: {report.invalid_video_id_count} invalid video IDs skipped.')
    if report.missing_playlist_files:
        lines.append('Missing files (lists will be empty): ' + ', '.join(report.missing_playlist_files))
    for marker, songs in (('+', report.added_songs), ('−', report.removed_songs)):
        lines.extend(f'{marker} {song.title} — {song.artist_text} ({song.video_id})' for song in songs)
    return '\n'.join(lines)
