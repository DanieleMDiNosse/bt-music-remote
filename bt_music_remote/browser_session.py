"""Opt-in, read-only YouTube Music sessions. Only the desktop keyring holds credentials."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import resource
import sys
from tempfile import NamedTemporaryFile
import termios
import time
from urllib.parse import urlsplit

import requests
import secretstorage
from ytmusicapi import YTMusic, setup
from ytmusicapi.auth.types import AuthType
from ytmusicapi.exceptions import YTMusicUserError
from ytmusicapi.helpers import initialize_headers

from .config import APP_NAME

_ATTRIBUTES = {"application": APP_NAME, "service": "youtube-music-browser"}
_INVALID = "The browser session is missing or invalid. Sign in again."


class SessionError(Exception):
    """A safe, user-facing explanation without provider or keyring details."""


class SignInRequired(SessionError):
    """A browser session is missing or no longer valid."""


class ReadOnly(requests.Session):
    """Confine even continuation requests to the three required read operations."""

    _allowed = {
        ("GET", "/"),
        ("POST", "/youtubei/v1/browse"),
        ("POST", "/youtubei/v1/account/account_menu"),
    }

    def __init__(self, should_stop: Callable[[], bool] = lambda: False):
        super().__init__()
        self.trust_env = False
        self._stop = should_stop
        self._remaining = 300
        self._deadline = time.monotonic() + 180

    def send(self, request: requests.PreparedRequest, **kwargs) -> requests.Response:
        target = urlsplit(request.url or "")
        if (target.scheme != "https" or target.netloc != "music.youtube.com"
                or (request.method, target.path) not in self._allowed):
            raise ValueError("Blocked an unsupported YouTube Music request.")
        if self._stop() or not self._remaining or time.monotonic() >= self._deadline:
            raise TimeoutError("Online library sync stopped or reached its request limit.")
        self._remaining -= 1
        kwargs.update(allow_redirects=False, timeout=(5, 15), verify=True, proxies={})
        response = super().send(request, **kwargs)
        if 300 <= response.status_code < 400:
            raise ValueError("Blocked a YouTube Music redirect.")
        response.raise_for_status()
        return response


def directory() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local/share"
    return data / APP_NAME / "online"


def _marker() -> Path:
    return directory() / 'enabled'


def profile() -> str | None:
    try:
        if enabled():
            key = _marker().read_text(encoding='ascii')
            if re.fullmatch('[a-f0-9]{64}', key):
                return key
    except (OSError, UnicodeError):
        pass
    return None


def enabled() -> bool:
    """Check local opt-in without contacting Secret Service."""
    try:
        marker = _marker()
        return not marker.is_symlink() and marker.is_file()
    except OSError:
        return False


def _read_secret(bus) -> bytes:
    items = list(secretstorage.search_items(bus, _ATTRIBUTES))
    if len(items) != 1:
        raise SignInRequired(_INVALID)
    return items[0].get_secret()


def _session_headers(raw: str | bytes) -> dict[str, str]:
    """Never pass an untrusted file path or copied routing headers to YTMusic."""
    try:
        allowed = {"cookie", "authorization", "x-goog-authuser", "x-goog-pageid"}
        headers = {k.lower(): v for k, v in json.loads(raw).items() if k.lower() in allowed}
        if (not headers["authorization"].startswith("SAPISIDHASH ")
                or not headers["x-goog-authuser"].isdecimal() or not headers["cookie"]
                or any(not isinstance(v, str) or "\r" in v or "\n" in v for v in headers.values())):
            raise ValueError
        return headers
    except Exception:
        raise SignInRequired(_INVALID) from None


def _verify(headers: dict[str, str], session: ReadOnly) -> tuple[YTMusic, str]:
    try:
        api = YTMusic(auth={**initialize_headers(), **headers}, requests_session=session)
        if api.auth_type != AuthType.BROWSER:
            raise SignInRequired(_INVALID)
        info = api.get_account_info()
        # 1.12 exposes only the handle; a rename starts a separate cache.
        identity = info.get("channelId")
        if not isinstance(identity, str) or not re.fullmatch(r"UC[\w-]{22}", identity, re.ASCII):
            identity = info.get("channelHandle")
            if not isinstance(identity, str) or not re.fullmatch(r"@[^@\s]+", identity):
                raise SignInRequired("Sign in with a YouTube channel that has an ID or @handle.")
        return api, sha256(identity.encode()).hexdigest()
    except SessionError:
        raise
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code in (401, 403):
            raise SignInRequired(_INVALID) from None
        raise SessionError("YouTube Music could not verify the account. Try again later.") from None
    except (YTMusicUserError, KeyError, IndexError):
        raise SignInRequired(_INVALID) from None
    except Exception:
        raise SessionError("Could not verify the YouTube Music account. Try again.") from None


@contextmanager
def connect(should_stop: Callable[[], bool] = lambda: False) -> Iterator[tuple[YTMusic, str]]:
    """Verify on every connection. Only errors before the handoff are display-safe."""
    if not enabled():
        raise SignInRequired("Sign in to enable online library sync.")
    try:
        with closing(secretstorage.dbus_init()) as bus:
            secret = _read_secret(bus)
    except SessionError:
        raise
    except Exception:
        raise SessionError("Cannot read the desktop keyring. Unlock it and try again.") from None
    with ReadOnly(should_stop) as session:
        api, key = _verify(_session_headers(secret), session)
        if profile() != key:
            raise SignInRequired('Account changed. Sign in again to select its library.')
        yield api, key


def _prompt() -> str:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SessionError('Use a private interactive terminal, not a pipe or a file.')
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)
    hidden = termios.tcgetattr(fd)
    # Avoid shell/readline history and the canonical terminal's 4096-byte line limit.
    hidden[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON)
    hidden[6][termios.VMIN] = 1
    hidden[6][termios.VTIME] = 0
    try:
        termios.tcsetattr(fd, termios.TCSAFLUSH, hidden)
        print('Firefox: music.youtube.com → Network → POST /browse → Copy request headers.\n'
              'Paste only here (hidden), then Ctrl+D. Ctrl+C cancels. Clear clipboard history.\n'
              'The verified session will be stored in your desktop keyring.', flush=True)
        data = bytearray()
        while len(data) < 131072:
            part = os.read(fd, 8192)
            if not part:
                break
            data.extend(part.partition(b'\x04')[0])
            if b'\x04' in part:
                if data.strip():
                    return setup(headers_raw=data.decode().replace('\r\n', '\n'))
                break
        raise ValueError
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, original)


def configure() -> None:
    try:
        headers = _session_headers(_prompt())
    except SessionError:
        raise
    except Exception:
        raise SignInRequired('Could not read the Firefox request. Check the browser setup.') from None
    with ReadOnly() as session:
        _, key = _verify(headers, session)
    try:
        directory().mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(secretstorage.dbus_init()) as bus:
            secret = json.dumps(headers).encode()
            secretstorage.get_default_collection(bus).create_item(
                'bt-music-remote · YouTube Music', _ATTRIBUTES, secret, replace=True)
            if _read_secret(bus) != secret:
                raise ValueError
        with NamedTemporaryFile('w', dir=directory(), delete=False) as out:
            out.write(key)
        os.replace(out.name, _marker())
    except Exception:
        raise SessionError('Cannot confirm setup. Check the desktop keyring and local permissions.') from None


def forget() -> None:
    try:
        _marker().unlink(missing_ok=True)
        with closing(secretstorage.dbus_init()) as bus:
            for item in list(secretstorage.search_items(bus, _ATTRIBUTES)):
                item.delete()
            if list(secretstorage.search_items(bus, _ATTRIBUTES)):
                raise ValueError
    except Exception:
        raise SessionError('Cannot confirm removal. Unlock the desktop keyring and retry logout.') from None
