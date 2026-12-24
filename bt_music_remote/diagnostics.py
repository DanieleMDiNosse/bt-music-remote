"""Bounded local diagnostics: event labels and exception types, never payloads."""
from collections.abc import Iterator
from contextlib import contextmanager
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path


_logger = logging.getLogger('bt_music_remote')
_logger.propagate = False
_logger.addHandler(logging.NullHandler())


def log_failure(event: str, error: BaseException) -> None:
    _logger.warning('%s: %s', event, type(error).__name__)


@contextmanager
def diagnostics(path: Path | None = None, *, max_bytes: int = 256 * 1024) -> Iterator[None]:
    if path is None:
        state = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
        path = state / 'bt-music-remote/events.log'
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=2, encoding='utf-8')
    except OSError:
        yield
        return
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    _logger.addHandler(handler)
    try:
        yield
    finally:
        _logger.removeHandler(handler)
        handler.close()
