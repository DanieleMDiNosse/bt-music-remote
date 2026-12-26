"""Inject media keys and volume changes into the connected Android device."""
import re
import shlex


class MediaError(RuntimeError):
    """A keyevent could not be delivered to the device."""


# Android KeyEvent codes
MEDIA_PLAY_PAUSE = 85  # KEYCODE_MEDIA_PLAY_PAUSE
MEDIA_NEXT = 87        # KEYCODE_MEDIA_NEXT
MEDIA_PREVIOUS = 88    # KEYCODE_MEDIA_PREVIOUS
VOLUME_UP = 24         # KEYCODE_VOLUME_UP
VOLUME_DOWN = 25       # KEYCODE_VOLUME_DOWN

YTMUSIC_PACKAGE = "com.google.android.apps.youtube.music"
_VIDEO_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{11}$")


def is_youtube_video_id(value: object) -> bool:
    """Return whether *value* is a safe eleven-character YouTube video ID."""
    return isinstance(value, str) and _VIDEO_ID_PATTERN.fullmatch(value) is not None


def is_youtube_playlist_id(value: object) -> bool:
    """Only use ordinary playlists, not radio, likes or local collection keys."""
    return isinstance(value, str) and re.fullmatch(r"PL[A-Za-z0-9_-]+", value) is not None


def _keyevent(client, codes):
    args = ["shell", "input", "keyevent"] + [str(c) for c in codes]
    try:
        client.run(args)
    except Exception as exc:  # CalledProcessError, TimeoutExpired, OSError
        raise MediaError(str(exc)) from exc


def play_pause(client):
    """Toggle play/pause on the device."""
    _keyevent(client, [MEDIA_PLAY_PAUSE])
    return "toggled play/pause"


def next_track(client):
    """Advance to the next track."""
    _keyevent(client, [MEDIA_NEXT])
    return "next track"


def prev_track(client):
    """Go back to the previous track."""
    _keyevent(client, [MEDIA_PREVIOUS])
    return "previous track"


def adjust_volume(client, direction, steps=1):
    """Nudge the device volume by N steps. `direction` is 'up' or 'down'."""
    if direction not in ("up", "down"):
        raise ValueError(f"direction must be 'up' or 'down', got {direction!r}")
    if steps < 1:
        raise ValueError("steps must be >= 1")
    key = VOLUME_UP if direction == "up" else VOLUME_DOWN
    _keyevent(client, [key] * steps)
    return f"{'raised' if direction == 'up' else 'lowered'} volume by {steps}"


def open_youtube_music_track(client, video_id: str, *, playlist_id: str | None = None):
    """Open a YouTube Music watch URI and request playback through Android.

    This avoids relying on an undocumented YouTube Music activity name.  Android
    resolves the standard ``ACTION_VIEW`` URI inside the explicitly targeted app.
    The actual playback result must be verified from ``dumpsys media_session``.
    """
    if not is_youtube_video_id(video_id):
        raise ValueError("video_id must be an 11-character YouTube video ID")
    url = f"https://music.youtube.com/watch?v={video_id}"
    if playlist_id is not None:
        if not is_youtube_playlist_id(playlist_id):
            raise ValueError("playlist_id must be a YouTube playlist ID")
        # adb shell joins the arguments. Protect '&' from the Android shell.
        url = shlex.quote(f"{url}&list={playlist_id}")
    args = [
        "shell", "am", "start",
        "-a", "android.intent.action.VIEW",
        "-d", url,
        "--ez", "android.intent.extra.START_PLAYBACK", "true",
        "-p", YTMUSIC_PACKAGE,
    ]
    try:
        client.run(args)
    except Exception as exc:  # CalledProcessError, TimeoutExpired, OSError
        raise MediaError(str(exc)) from exc
    return f"opened YouTube Music video {video_id}; requested playback"
