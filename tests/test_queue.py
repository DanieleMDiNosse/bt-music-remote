"""Tests for the Textual-independent local playback queue."""
import pytest

from ytmusic_connect.queue import PlaybackQueue
from ytmusic_connect.ytmusic import MusicItem, MusicItemType


def _song(title: str) -> MusicItem:
    return MusicItem(MusicItemType.SONG, title, video_id=f"{title[:3]:0<11}")


def test_queue_dequeues_tracks_in_fifo_order() -> None:
    queue = PlaybackQueue()
    first = _song("First")
    second = _song("Second")

    queue.enqueue(first)
    queue.enqueue(second)

    assert queue.peek() is first
    assert queue.dequeue() is first
    assert queue.dequeue() is second
    assert queue.dequeue() is None


def test_queue_remove_and_move_preserve_remaining_order() -> None:
    queue = PlaybackQueue()
    first = _song("First")
    second = _song("Second")
    third = _song("Third")
    queue.enqueue(first)
    queue.enqueue(second)
    queue.enqueue(third)

    assert queue.move(2, 0) is True
    assert queue.items == [third, first, second]
    assert queue.remove(1) is first
    assert queue.items == [third, second]


def test_playlist_reselection_respects_pending_edits_and_distinct_playlists() -> None:
    one, two, three, manual = map(_song, ('One', 'Two', 'Three', 'Manual'))
    playlist = [one, two, three]
    queue = PlaybackQueue([manual])
    queue.prepend_collection([two, three], playlist)
    assert queue.remove(1) == three
    queue.prepend_collection([three], playlist)
    assert queue.items == [three, manual]
    assert queue.move(1, 0)
    queue.prepend_collection([two, three], playlist)
    assert queue.items == [two, three, manual, three]
    # Identical track lists need not be the same playlist.
    queue.prepend_collection([three], playlist.copy())
    assert queue.items == [three, two, three, manual, three]


@pytest.mark.parametrize('action', ['remove', 'move', 'finish'])
def test_native_context_is_limited_to_unedited_playlist_prefix(action):
    one, two, three, manual = map(_song, ('One', 'Two', 'Three', 'Manual'))
    queue = PlaybackQueue([manual])
    queue.prepend_collection([two, three], [one, two, three], native_id='PL_sample-123')
    if action == 'finish':
        assert queue.dequeue() is two
        assert queue.native_id == 'PL_sample-123'
        assert queue.dequeue() is three
    elif action == 'move':
        assert queue.move(0, 1)
    else:
        assert queue.remove(0) is two
    assert queue.native_id is None
    assert queue.items[-1] is manual


@pytest.mark.parametrize("source,target", [(-1, 0), (0, -1), (0, 1)])
def test_queue_move_rejects_invalid_indices(source: int, target: int) -> None:
    queue = PlaybackQueue()
    queue.enqueue(_song("Only"))

    assert queue.move(source, target) is False
