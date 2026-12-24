"""Subprocess wrapper around the adb binary (ADB over Wi-Fi)."""
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_S = 8.0
PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class DeviceInfo:
    serial: str
    state: str


def find_adb(extra_dirs=()):
    """Locate the adb executable.

    Order: $ADB_PATH, <dir>/platform-tools/adb(.exe) for each extra dir,
    then PATH. This lets a project-local current platform-tools override an
    older distribution package without overriding an explicit user choice.
    Raises FileNotFoundError when nothing is found.
    """
    candidates = []
    env = os.environ.get("ADB_PATH")
    if env:
        candidates.append(env)
    for d in extra_dirs:
        for name in ("adb.exe", "adb"):
            candidates.append(str(Path(d) / "platform-tools" / name))
    on_path = shutil.which("adb")
    if on_path:
        candidates.append(on_path)
    for c in candidates:
        if c and Path(c).is_file():
            return c
    raise FileNotFoundError(
        "adb not found. Run scripts/get-adb.sh (Linux) or scripts/get-adb.ps1 "
        "(Windows), or set ADB_PATH to the adb executable."
    )


class AdbClient:
    def __init__(self, adb_path, timeout=DEFAULT_TIMEOUT_S):
        self.adb_path = adb_path
        self.timeout = timeout
        self.device_serial: str | None = None

    def run(self, args, expect_zero=True):
        """Run `adb <args>`; return stdout as str (utf-8, errors=replace).

        Non-zero exit raises subprocess.CalledProcessError unless
        expect_zero=False.
        """
        command = [self.adb_path]
        serial = self.device_serial
        if serial:
            command.extend(["-s", serial])
        args = list(args)
        command.extend(args)
        result = subprocess.run(
            command,
            capture_output=True,
            timeout=self.timeout,
        )
        out = result.stdout.decode("utf-8", errors="replace")
        if expect_zero and result.returncode != 0:
            err = result.stderr.decode("utf-8", errors="replace").strip()
            raise subprocess.CalledProcessError(
                result.returncode,
                command,
                output=out,
                stderr=err,
            )
        # Some ADB versions report a failed connection on stderr with exit 0.
        if args[:1] == ['connect'] and result.stderr:
            return out + '\n' + result.stderr.decode('utf-8', errors='replace')
        return out

    def list_devices(self):
        """Healthy adb transports as [DeviceInfo] (state 'device' only)."""
        text = self.run(["devices"])
        out = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices") or "\t" not in line:
                continue
            serial, state = line.split("\t", 1)
            if state.strip() == "device":
                out.append(DeviceInfo(serial.strip(), "device"))
        return out

    def version(self):
        """First line of `adb version`."""
        return self.run(["version"]).splitlines()[0]
