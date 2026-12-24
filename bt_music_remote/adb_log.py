"""Optional local evidence for ADB's otherwise opaque 'failed to connect'."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import BinaryIO, Iterator

from .client import AdbClient


@contextmanager
def connect_log(client: AdbClient) -> Iterator[BinaryIO | None]:
    """Pin the local server's current log at EOF. Older servers may not expose it."""
    stream = None
    if isinstance(client, AdbClient) and hasattr(os, 'getuid') and hasattr(os, 'O_NOFOLLOW'):
        try:
            status = client.run(['server-status'])
            match = re.search(r'^log_absolute_path:\s*"([^"\n]+)"', status, re.M)
            if match:
                path = Path(match[1])
                if path.is_absolute() and path.name == f'adb.{os.getuid()}.log':
                    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    try:
                        info = os.fstat(fd)
                        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
                            os.lseek(fd, 0, os.SEEK_END)
                            stream = os.fdopen(fd, 'rb')
                    finally:
                        if stream is None:
                            os.close(fd)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    try:
        yield stream
    finally:
        if stream is not None:
            stream.close()


def certificate_rejected(stream: BinaryIO | None, endpoint: str) -> bool:
    """Require adjacent TLS and transport events from the same ADB process/thread."""
    if stream is None:
        return False
    try:
        lines = stream.read(64 * 1024).splitlines()
    except OSError:
        return False
    for alert, kick in zip(lines, lines[1:]):
        if b'tls_connection.cpp:' not in alert or b'CERTIFICATE_UNKNOWN' not in alert:
            continue
        if b'transport.cpp:' not in kick or b'kicking transport ' not in kick:
            continue
        first, second = alert.split(), kick.split()
        if (len(first) >= 8 and len(second) >= 8 and first[2:4] == second[2:4]
                and second[-1] == endpoint.encode()):
            return True
    return False
