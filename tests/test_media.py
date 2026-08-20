from types import SimpleNamespace

import pytest

from bt_music_remote.media import (
    MediaError,
    adjust_volume,
    next_track,
    play_pause,
    prev_track,
)


def _client():
    calls = []
    def _run(args):
        calls.append(args)
    return SimpleNamespace(run=_run), calls


def test_play_pause_sends_keyevent_85():
    c, calls = _client()
    play_pause(c)
    assert calls == [["shell", "input", "keyevent", "85"]]


def test_next_track_sends_keyevent_87():
    c, calls = _client()
    next_track(c)
    assert calls == [["shell", "input", "keyevent", "87"]]


def test_prev_track_sends_keyevent_86():
    c, calls = _client()
    prev_track(c)
    assert calls == [["shell", "input", "keyevent", "86"]]


def test_adjust_volume_up_two_steps():
    c, calls = _client()
    msg = adjust_volume(c, "up", steps=2)
    assert calls == [["shell", "input", "keyevent", "125", "125"]]
    assert "raised" in msg


def test_adjust_volume_down_one_step():
    c, calls = _client()
    msg = adjust_volume(c, "down")
    assert calls == [["shell", "input", "keyevent", "25"]]
    assert "lowered" in msg


def test_adjust_volume_rejects_bad_direction():
    with pytest.raises(ValueError, match="direction"):
        adjust_volume(SimpleNamespace(run=None), "sideways")


def test_adjust_volume_rejects_zero_steps():
    with pytest.raises(ValueError, match="steps"):
        adjust_volume(SimpleNamespace(run=None), "up", steps=0)


def test_play_pause_wraps_transport_errors():
    def boom(*a):
        raise RuntimeError("adb down")
    with pytest.raises(MediaError, match="adb down"):
        play_pause(SimpleNamespace(run=boom))
