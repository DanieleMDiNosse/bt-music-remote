"""Inject media keys and volume changes into the connected Android device."""


class MediaError(RuntimeError):
    """A keyevent could not be delivered to the device."""


# Android KeyEvent codes
MEDIA_PLAY_PAUSE = 85  # KEYCODE_MEDIA_PLAY_PAUSE
MEDIA_NEXT = 87        # KEYCODE_MEDIA_NEXT
MEDIA_PREVIOUS = 86    # KEYCODE_MEDIA_PREVIOUS
VOLUME_UP = 125        # KEYCODE_VOLUME_UP
VOLUME_DOWN = 25       # KEYCODE_VOLUME_DOWN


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
