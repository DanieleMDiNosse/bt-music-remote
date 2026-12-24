from types import SimpleNamespace

import pytest

from bt_music_remote.media import (
    MediaError,
    adjust_volume,
    is_youtube_video_id,
    next_track,
    open_youtube_music_track,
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


def test_prev_track_sends_keyevent_88():
    c, calls = _client()
    prev_track(c)
    assert calls == [["shell", "input", "keyevent", "88"]]


def test_adjust_volume_up_two_steps():
    c, calls = _client()
    msg = adjust_volume(c, "up", steps=2)
    assert calls == [["shell", "input", "keyevent", "24", "24"]]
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


def test_open_youtube_music_track_uses_a_package_targeted_view_intent():
    c, calls = _client()

    message = open_youtube_music_track(c, "zJdFz1F4f1k")

    assert calls == [[
        "shell", "am", "start",
        "-a", "android.intent.action.VIEW",
        "-d", "https://music.youtube.com/watch?v=zJdFz1F4f1k",
        "--ez", "android.intent.extra.START_PLAYBACK", "true",
        "-p", "com.google.android.apps.youtube.music",
    ]]
    assert "zJdFz1F4f1k" in message


def test_playlist_context_reaches_android_as_one_shell_argument():
    import shlex

    c, calls = _client()
    open_youtube_music_track(c, 'secondVideo', playlist_id='PL_sample-123')
    args, = calls
    # adb joins argv for the remote shell. An unquoted & would discard the list.
    remote = shlex.split(' '.join(args[1:]))
    assert remote[remote.index('-d') + 1] == 'https://music.youtube.com/watch?v=secondVideo&list=PL_sample-123'
    assert remote[-2:] == ['-p', 'com.google.android.apps.youtube.music']
    assert '\\&' in args[args.index('-d') + 1] or args[args.index('-d') + 1].startswith("'")


@pytest.mark.parametrize('bad', ['', 'PL a', 'PLx&other', "PL'", 'PL\n', 'PL;echo', 'PL$(id)', 123])
def test_invalid_playlist_never_reaches_android_shell(bad):
    c, calls = _client()
    with pytest.raises(ValueError, match='playlist_id'):
        open_youtube_music_track(c, 'secondVideo', playlist_id=bad)
    assert calls == []


@pytest.mark.parametrize("video_id", ["", " ", "too-short", "not valid!!!", "x" * 12])
def test_open_youtube_music_track_rejects_invalid_video_ids(video_id):
    c, calls = _client()

    with pytest.raises(ValueError, match="video_id"):
        open_youtube_music_track(c, video_id)

    assert calls == []


def test_open_youtube_music_track_wraps_adb_errors():
    def boom(*_args):
        raise RuntimeError("device disconnected")

    with pytest.raises(MediaError, match="device disconnected"):
        open_youtube_music_track(SimpleNamespace(run=boom), "zJdFz1F4f1k")


@pytest.mark.parametrize("video_id", ["zJdFz1F4f1k", "_-aBcD12345"])
def test_is_youtube_video_id_accepts_valid_eleven_character_ids(video_id: str) -> None:
    assert is_youtube_video_id(video_id)


@pytest.mark.parametrize("video_id", [None, "", "too-short", "not valid!!!", "x" * 12])
def test_is_youtube_video_id_rejects_malformed_ids(video_id: object) -> None:
    assert not is_youtube_video_id(video_id)
