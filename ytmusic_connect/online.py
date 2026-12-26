"""One-way, per-channel cache. Never write into Takeout or the playback queue."""
from __future__ import annotations

from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
import fcntl
import json
from pathlib import Path
import sqlite3
from time import time as now

import requests

from . import browser_session as session
from .library_fetch import Collection, fetch
from .ytmusic import MusicItem, MusicItemType

INTERVAL = 30 * 60
CONFIRM_AFTER = 10 * 60
ROOTS = {'songs': 'Songs', 'liked': 'Liked songs', 'albums': 'Saved albums',
         'artists': 'Library artists', 'subscriptions': 'Followed artists',
         'uploads': 'Uploads', 'playlists': 'Playlists'}
LOGIN = 'Run ytmusic-connect library login in a private terminal.'


@dataclass
class Snapshot:
    profile: str
    timestamp: float
    sections: dict[str, Collection]
    observed: dict[str, int]

    def describe(self, name: str) -> str:
        data = self.sections.get(name)
        if data is None:
            return 'Not cached'
        size = len(data.items)
        count = self.observed.get(name, size)
        total = f'/{data.declared}' if data.declared is not None else ''
        if data.status == 'error':
            return f'Read failed · kept {size}' if size else 'Read failed'
        if data.status == 'empty':
            return f'Empty response · kept {size}' if size else 'No items returned'
        if data.status == 'pending':
            return f'{count} returned · removal pending · kept {size}'
        if data.status == 'partial':
            kept = f' · kept {size}' if count != size else ''
            return f'{count}{total} read · partial{kept}'
        return str(size)

    @property
    def summary(self) -> str:
        stamp = datetime.fromtimestamp(self.timestamp).strftime('%d %b %H:%M')
        active = [self.sections[key] for key in self.names() if key in self.sections]
        flags = {c.status for c in active}
        warnings = [label for status, label in [('error', 'errors'), ('partial', 'partial'),
                    ('pending', 'pending')] if status in flags]
        if any(c.status == 'empty' and c.items for c in active):
            warnings.append('empty response')
        return ' · '.join([stamp, *warnings])

    def names(self) -> dict[str, str]:
        names = ROOTS.copy()
        for name in ('albums', 'playlists', 'artists', 'subscriptions'):
            for item in self.sections.get(name, Collection([])).items:
                if item.local_id:
                    names[item.local_id] = item.title
        return names

    def report(self) -> str:
        lines = [f'YouTube Music · {self.summary}']
        for name, title in self.names().items():
            data = self.sections.get(name)
            if name in ROOTS or (data and data.status != 'ok' and (data.status != 'empty' or data.items)):
                safe = ''.join(c for c in title if c.isprintable())
                lines.append(f'{safe}: {self.describe(name)}')
        return '\n'.join(lines)


def database() -> Path:
    profile = session.profile()
    if not profile:
        raise session.SignInRequired(LOGIN)
    return session.directory() / f'{profile}.sqlite'


@contextmanager
def exclusive():
    """One writer across CLI, timer and TUI; no SQLite lock during network I/O."""
    session.directory().mkdir(mode=0o700, parents=True, exist_ok=True)
    with (session.directory() / 'sync.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise session.SessionError('A library operation is already in progress.') from None
        yield


def _decode(payload: str) -> list[MusicItem]:
    return [MusicItem(**{**row, 'type': MusicItemType(row['type'])}) for row in json.loads(payload)]


def _load(db, profile) -> Snapshot:
    timestamp, = db.execute('SELECT synced FROM metadata').fetchone()
    sections, observed = {}, {}
    for name, payload, status, count, declared, previous in db.execute(
            'SELECT name, payload, status, observed, declared, previous FROM collections'):
        sections[name] = Collection(_decode(payload), status, declared)
        observed[name] = count
        if previous:
            sections['previous:' + name] = Collection(_decode(previous))
    return Snapshot(profile, timestamp, sections, observed)


def cached() -> Snapshot | None:
    """Offline read. The opt-in marker selects the cache without opening the keyring."""
    profile = session.profile()
    if not profile:
        return None
    path = session.directory() / f'{profile}.sqlite'
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('BEGIN')
            # A cancelled first publication rolls back the schema, not the file.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                return None
            return _load(db, profile)
    except (sqlite3.Error, ValueError, TypeError, KeyError, OSError):
        raise session.SessionError('Cannot read the library cache. Takeout is still available.') from None


def _reconcile(name, incoming, prior, stamp):
    """Never infer deletion from a missing page. Count repeated playlist entries separately."""
    items = incoming.items
    status = incoming.status
    pending = since = previous = None
    if prior:
        payload, _, _, _, candidate, start, previous = prior
        old = _decode(payload)
        ids = [item.local_id for item in items]
        missing = Counter(i.local_id for i in old) - Counter(ids)
        if not items:
            items = old
        elif missing:
            fingerprint = json.dumps(ids)
            if status == 'ok' and fingerprint == candidate and stamp - start >= CONFIRM_AFTER:
                previous = payload
            else:
                if status == 'ok':
                    pending = fingerprint
                    since = start if candidate == fingerprint else stamp
                    status = 'pending'
                # Do not splice a guessed ordering into an album or playlist.
                if name.startswith(('playlist:', 'album:')):
                    items = old
                else:
                    retained = []
                    for entry in old:
                        if missing[entry.local_id]:
                            retained.append(entry)
                            missing[entry.local_id] -= 1
                    items = items + retained
    return (json.dumps([asdict(i) for i in items], ensure_ascii=False), status, len(incoming.items),
            incoming.declared, pending, since, previous)


def _publish(profile, batch, should_stop) -> Snapshot:
    if not any(batch[k].items for k in ROOTS):
        raise session.SessionError('No usable library returned. Previous cache unchanged.')
    if session.profile() != profile or should_stop():
        raise InterruptedError
    path = database()
    if not path.exists():
        path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS metadata (synced REAL NOT NULL)')
        db.execute('''CREATE TABLE IF NOT EXISTS collections (
            name TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL,
            observed INTEGER NOT NULL, declared INTEGER, pending TEXT, since REAL, previous TEXT)''')
        stamp = now()
        old = {row[0]: row[1:] for row in db.execute('SELECT * FROM collections')}
        for name, data in batch.items():
            row = _reconcile(name, data, old.get(name), stamp)
            if name not in old:
                db.execute('INSERT INTO collections VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (name, *row))
            elif row != old[name]:
                db.execute('''UPDATE collections SET payload=?, status=?, observed=?, declared=?,
                              pending=?, since=?, previous=? WHERE name=?''', (*row, name))
        db.execute('DELETE FROM metadata')
        db.execute('INSERT INTO metadata VALUES (?)', (stamp,))
        snapshot = _load(db, profile)
        if should_stop() or session.profile() != profile:
            raise InterruptedError
        return snapshot


@contextmanager
def _operation():
    if not session.profile():
        raise session.SignInRequired(LOGIN)
    try:
        with exclusive():
            yield
    except session.SignInRequired:
        raise session.SignInRequired(LOGIN) from None
    except session.SessionError:
        raise
    except requests.HTTPError as error:
        status = error.response.status_code if error.response is not None else None
        if status in (401, 403):
            raise session.SignInRequired(LOGIN) from None
        if status == 429:
            raise session.SessionError('YouTube Music rate limit. Retry later.') from None
        raise session.SessionError('YouTube Music unavailable. Previous cache unchanged.') from None
    except (requests.RequestException, TimeoutError, InterruptedError):
        raise session.SessionError('Offline or interrupted. Previous cache unchanged.') from None
    except Exception:
        raise session.SessionError('Could not update the library. Check local storage and retry.') from None


def sync(should_stop=lambda: False) -> Snapshot:
    with _operation():
        with session.connect(should_stop) as (api, profile):
            batch = fetch(api, should_stop)
        return _publish(profile, batch, should_stop)


def _compare_tracks(db, playlist_id, tracks, stable):
    """Use both order and multiplicity. A partial response is not a deletion list."""
    if not stable or not tracks or tracks.status != 'ok':
        return 'inconclusive'
    local = [row[0] for row in db.execute(
        'SELECT video_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position', (playlist_id,))]
    remote = [item.local_id for item in tracks.items]
    if remote == local:
        return 'identical'
    old, new = Counter(local), Counter(remote)
    if old == new:
        return 'order only'
    return f'{(new - old).total()} added, {(old - new).total()} missing'


def check(details: bool = False) -> str:
    """Two independent reads, no cache writes or removal confirmations."""
    from .takeout import default_takeout_database_path

    with _operation():
        with session.connect() as (api, profile):
            first = fetch(api)
        with session.connect() as (api, other):
            if profile != other:
                raise session.SignInRequired(LOGIN)
            second = fetch(api)
        snapshot = Snapshot(profile, now(), second, {})
        lines = ['Two reads · nothing saved', *snapshot.report().splitlines()]
        names = snapshot.names()
        stable = set()
        for key in dict.fromkeys([*first, *second]):
            a, b = first.get(key), second.get(key)
            if not a or not b or 'error' in (a.status, b.status):
                result = 'inconclusive'
            elif (a.status, a.declared, [i.local_id for i in a.items]) == (
                    b.status, b.declared, [i.local_id for i in b.items]):
                result = 'same response'
                stable.add(key)
            else:
                result = 'changed'
            if key in ROOTS or result != 'same response':
                lines.append(f'{names.get(key, "Collection")}: {result}')
        path = default_takeout_database_path()
        if path.is_file():
            lines.append('Takeout vs second read:')
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                db.execute('BEGIN')
                for key, query in [('songs', 'SELECT video_id, title FROM songs'),
                                   ('playlists', 'SELECT playlist_id, title FROM playlists')]:
                    if second[key].status != 'ok':
                        lines.append(f'{ROOTS[key]}: no reliable comparison')
                        continue
                    local = dict(db.execute(query))
                    remote = {identity: i for i in second[key].items
                              if (identity := i.playlist_id or i.video_id or i.local_id)}
                    left, right = local.keys() - remote.keys(), remote.keys() - local.keys()
                    lines.append(f'{ROOTS[key]}: {len(left)} only in Takeout, {len(right)} only online')
                    if details:
                        lines.extend(f'  Takeout: {local[k]}' for k in sorted(left))
                        for k in sorted(right):
                            label = ' · '.join(filter(None, [remote[k].title, remote[k].subtitle]))
                            lines.append(f'  Online: {label}')
                        if key == 'playlists':
                            for pid in sorted(local.keys() & remote.keys()):
                                child = f'playlist:{pid}'
                                change = _compare_tracks(db, pid, second.get(child), child in stable)
                                lines.append(f'  {remote[pid].title}: {change}')
        return '\n'.join(''.join(c for c in line if c.isprintable()) for line in lines)
