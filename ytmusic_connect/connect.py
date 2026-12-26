"""Connect a target device over adb (TCP)."""
import re
import subprocess

from .adb_log import certificate_rejected, connect_log
from .devices import ADW_PORT, adb_devices


class ConnectError(LookupError):
    def __init__(self, message, output=""):
        super().__init__(f"{message}\nadb output: {output}" if output else message)


def _detail(error: Exception) -> str:
    cause = error.__cause__ or error
    if isinstance(cause, subprocess.CalledProcessError):
        return f'{error} {cause.output} {cause.stderr}'.lower()
    return str(error).lower()


def authentication_failed(error: Exception) -> bool:
    return bool(re.search(r'\bunauthorized\b|failed to authenticate|authentication failed|'
                          r'certificate[_ ]unknown|certificate rejected', _detail(error)))


def connection_hint(error: Exception) -> str:
    """Never display arbitrary ADB output in the selector."""
    detail = _detail(error)
    if isinstance(error, FileNotFoundError):
        return 'ADB not found. Install Android platform-tools.'
    if authentication_failed(error):
        return 'ADB authentication failed. Press p to pair, or authorize USB debugging.'
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)) or 'timed out' in detail:
        return 'Connection timed out. Check Wi-Fi and wireless debugging. Press / to rescan.'
    if 'connection refused' in detail:
        return 'Connection refused. Check the wireless debugging port. Press / to rescan.'
    if 'unreachable' in detail or 'no route' in detail:
        return 'Network unreachable. Check both devices are on the same Wi-Fi. Press / to rescan.'
    if 'changed' in detail or 'different device' in detail or 'ambiguous' in detail:
        return 'Device or port changed. Press / to rescan before selecting again.'
    return 'Connection failed. Press / to rescan or p to pair if needed.'


def _find_by_host(devices, host):
    for d in devices:
        if d.host == host:
            return d
    return None


def _target_parts(target):
    """Return ``(host, adb_endpoint, has_explicit_port)`` for a target."""
    target = target.strip()
    if not target:
        raise ConnectError("device host must not be empty")
    host, separator, port = target.rpartition(":")
    if separator:
        if not host or not port.isdecimal():
            raise ConnectError("device endpoint must use a numeric port")
        if not 1 <= int(port) <= 65535:
            raise ConnectError("device port must be between 1 and 65535")
        return host, target, True
    return target, f"{target}:{ADW_PORT}", False


def connect(client, target):
    """Ensure a transport for ``target`` exists and return it.

    ``target`` may be a host or a ``host:port`` endpoint. Reuses an existing
    transport when it matches the requested endpoint; otherwise runs
    ``adb connect`` using the supplied port or the default port 5555.
    Raises ConnectError when adb refuses or no transport appears afterwards.
    """
    host, endpoint, explicit_port = _target_parts(target)
    devs = adb_devices(client)
    existing = (
        next((device for device in devs if device.serial == endpoint), None)
        if explicit_port
        else _find_by_host(devs, host)
    )
    if existing is not None:
        return existing

    with connect_log(client) as log:
        try:
            raw = client.run(["connect", endpoint])
        except subprocess.CalledProcessError as exc:
            if authentication_failed(exc) or certificate_rejected(log, endpoint):
                raise ConnectError('ADB authentication failed; pair the device again') from exc
            raise ConnectError('ADB connection failed', exc.stderr or exc.output) from exc
        if re.search(r'\b(refused|fail(?:ed|ure)|skipping|unauthorized|unreachable)\b', raw, re.I):
            if certificate_rejected(log, endpoint):
                raise ConnectError('ADB authentication failed; pair the device again')
            raise ConnectError(f"adb connection failed for {endpoint}", raw)

    devs = adb_devices(client)
    found = (
        next((device for device in devs if device.serial == endpoint), None)
        if explicit_port
        else _find_by_host(devs, host)
    )
    if found is None:
        raise ConnectError(f"adb connect returned OK but no transport for {endpoint}", raw)
    return found
