"""Connect a target device over adb (TCP)."""
import re

from .devices import ADW_PORT, adb_devices


class ConnectError(LookupError):
    def __init__(self, message, output=""):
        super().__init__(f"{message}\nadb output: {output}" if output else message)


def _find_by_host(devices, host):
    for d in devices:
        if d.host == host:
            return d
    return None


def connect(client, host):
    """Ensure a transport for `host` exists and return it.

    Reuses an existing transport (healthy or offline) when one already
    contains this host. Otherwise runs `adb connect <host>:5555`.
    Raises ConnectError when adb refuses or no transport appears afterwards.
    """
    devs = adb_devices(client)
    existing = _find_by_host(devs, host)
    if existing is not None:
        return existing

    raw = client.run(["connect", f"{host}:{ADW_PORT}"])
    if re.search(r"\brefused\b|\bfail(?:ed|ure)\b|\bskipping\b", raw, re.I):
        raise ConnectError(f"adb refused to connect to {host}:{ADW_PORT}", raw)

    devs = adb_devices(client)
    found = _find_by_host(devs, host)
    if found is None:
        raise ConnectError(f"adb connect returned OK but no transport for {host}", raw)
    return found
