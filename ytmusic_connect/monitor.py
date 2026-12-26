"""One cancellable Android media event feed. Polling is independent."""
import asyncio
import shlex
from collections.abc import Awaitable, Callable
from contextlib import suppress


async def monitor_once(adb: str, serial: str, tag: str, refresh: Callable[[], Awaitable[bool]]) -> None:
    process = await asyncio.create_subprocess_exec(
        adb, "-s", serial, "shell", "cmd", "media_session", "monitor", shlex.quote(tag),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        assert process.stdout is not None
        while line := await process.stdout.readline():
            if line.strip().startswith((b"onMetadataChanged ", b"onPlaybackStateChanged ")):
                if not await refresh():
                    return
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=1.0)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
