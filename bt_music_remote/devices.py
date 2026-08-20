"""Device discovery and target selection."""
import socket
from dataclasses import dataclass

ADW_PORT = 5555  # default adbd over-TCP port


@dataclass(frozen=True)
class Device:
    serial: str
    state: str
    host: str


class KeyNotFoundError(LookupError):
    """No device matched; `options` lists the valid keys."""

    def __init__(self, message, options=()):
        super().__init__(message)
        self.options = list(options)


def _as_device(info):
    serial = info.serial
    host = serial.split(":")[0] if ":" in serial else serial
    return Device(serial=serial, state=info.state, host=host)


def adb_devices(client):
    """All adb transports (healthy or offline) as [Device]."""
    return [i if isinstance(i, Device) else _as_device(i)
            for i in client.list_devices()]


def discover_local(candidate_hosts, timeout=0.02):
    """TCP-probe ADB listeners on candidate hosts (LAN scan)."""
    found = []
    for host in candidate_hosts:
        try:
            with socket.create_connection((host, ADW_PORT), timeout=timeout):
                found.append(host)
        except OSError:
            continue
    return found


def select_target(devices, key):
    """Pick one device by exact serial or unique substring (case-insensitive).

    Raises KeyNotFoundError (with .options naming the valid keys) when zero
    or multiple devices match.
    """
    k = key.strip()
    if not k:
        raise KeyNotFoundError("empty device key",
                               options=[d.serial for d in devices])
    exact = [d for d in devices if d.serial == k]
    if len(exact) == 1:
        return exact[0]
    partial = [d for d in devices if k.lower() in d.serial.lower()]
    if len(partial) == 1:
        return partial[0]
    options = [d.serial for d in (partial or devices)]
    raise KeyNotFoundError(
        f"{k!r} matches {len(partial)} device(s); pick one of: " + ", ".join(options),
        options=options,
    )
