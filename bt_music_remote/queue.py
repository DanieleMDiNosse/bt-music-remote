"""Local, app-managed playback queue independent of Android's native queue."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .media import is_youtube_video_id
from .ytmusic import MusicItem, MusicItemType


@dataclass
class PlaybackQueue:
    """FIFO queue with explicit removal and reorder operations for the TUI."""

    items: list[MusicItem] = field(default_factory=list)
    # A successful VIEW intent isn't proof that Android started playing.
    requested: MusicItem | None = field(default=None, init=False)
    native_id: str | None = field(default=None, init=False, repr=False, compare=False)
    _playlist: list[MusicItem] | None = field(default=None, init=False, repr=False, compare=False)
    _playlist_count: int = field(default=0, init=False, repr=False, compare=False)

    def pending(self) -> list[MusicItem]:
        """Durable order, including any request still awaiting confirmation."""
        return [self.requested, *self.items] if self.requested is not None else self.items.copy()

    def restore_request(self) -> None:
        if self.requested is not None:
            self.items.insert(0, self.requested)
            self.requested = None
            if self._playlist is not None:
                self._playlist_count += 1

    def prepend_collection(self, tracks: list[MusicItem], playlist: list[MusicItem] | None,
                           *, native_id: str | None = None) -> None:
        """Reselecting in the same open playlist replaces only its automatic prefix."""
        replace = self._playlist_count if playlist is not None and playlist is self._playlist else 0
        self.items[:replace] = tracks
        self._playlist = playlist if tracks else None
        self._playlist_count = len(tracks) if playlist is not None else 0
        self.native_id = native_id if self._playlist_count else None

    def enqueue(self, item: MusicItem) -> None:
        self.items.append(item)

    def peek(self) -> MusicItem | None:
        return self.items[0] if self.items else None

    def dequeue(self) -> MusicItem | None:
        return self._remove(0)

    def remove(self, index: int) -> MusicItem | None:
        if 0 <= index < self._playlist_count:
            self.native_id = None
        return self._remove(index)

    def _remove(self, index: int) -> MusicItem | None:
        if not 0 <= index < len(self.items):
            return None
        if index < self._playlist_count:
            self._playlist_count -= 1
            if not self._playlist_count:
                self._playlist = None
                self.native_id = None
        return self.items.pop(index)

    def move(self, source_index: int, target_index: int) -> bool:
        if not (0 <= source_index < len(self.items) and 0 <= target_index < len(self.items)):
            return False
        if source_index != target_index and min(source_index, target_index) < self._playlist_count:
            self.native_id = None
        if (source_index < self._playlist_count) != (target_index < self._playlist_count):
            # The user mixed manual and automatic entries. Preserve the edited queue.
            self._playlist = None
            self._playlist_count = 0
        item = self.items.pop(source_index)
        self.items.insert(target_index, item)
        return True


def queue_path(identity: str) -> Path:
    state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
    name = hashlib.sha256(identity.encode()).hexdigest()
    return state / 'bt-music-remote' / 'queues' / f'{name}.json'


def read_queue(path: Path) -> PlaybackQueue:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return PlaybackQueue()
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('pending'), list):
        raise ValueError('Unrecognized pending queue format')
    queue = PlaybackQueue()
    for row in data['pending']:
        if not isinstance(row, dict) or any(v is not None and not isinstance(v, str) for v in row.values()):
            continue
        if row.get('type') not in ('song', 'video') or not is_youtube_video_id(row.get('video_id')):
            continue
        if not row.get('title') or not isinstance(row.get('subtitle', ''), str):
            continue
        row['type'] = MusicItemType(row['type'])
        try:
            queue.enqueue(MusicItem(**row))
        except TypeError:
            continue
    return queue


def write_queue(path: Path, items: list[MusicItem]) -> None:
    """Publish pending work only. Never persist a timer or an autoplay flag."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump({'version': 1, 'pending': [asdict(item) for item in items]}, handle)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
