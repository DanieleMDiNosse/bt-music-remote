"""One explicit Android wireless pairing attempt; never pass the code in argv."""
from ipaddress import ip_address
import re
import subprocess

from .client import AdbClient
from .devices import mdns_services


class PairingError(ValueError):
    """Only fixed, user-facing guidance, never raw subprocess output."""


def valid_endpoint(endpoint: str) -> bool:
    host, _, port = endpoint.rpartition(':')
    if not re.fullmatch(r'[1-9][0-9]{0,4}', port) or int(port) > 65535:
        return False
    try:
        if host.startswith('[') and host.endswith(']') and '%' not in host:
            return ip_address(host[1:-1]).version == 6
        return ip_address(host).version == 4
    except ValueError:
        return False


def pairing_endpoint(adb: str) -> str | None:
    """Suggest only a unique pairing advertisement. The user must verify it."""
    candidates = {address for service, address in mdns_services(AdbClient(adb))
                  if service.rstrip('.').endswith('._adb-tls-pairing._tcp') and valid_endpoint(address)}
    return candidates.pop() if len(candidates) == 1 else None


def pair(adb: str, endpoint: str, code: str) -> None:
    if not valid_endpoint(endpoint):
        raise PairingError('Enter the IP and port from the pairing dialog, e.g. 192.0.2.3:40001.')
    if not re.fullmatch(r'[0-9]{6}', code):
        raise PairingError('Enter all six digits of the pairing code.')
    try:
        result = subprocess.run([adb, 'pair', endpoint], input=(code + '\n').encode('ascii'),
                                capture_output=True, timeout=15)
    except subprocess.TimeoutExpired:
        raise PairingError('Pairing timed out. Check Android before requesting another code.') from None
    except (OSError, subprocess.SubprocessError):
        raise PairingError('Could not run ADB. Check your platform-tools installation.') from None
    output = (result.stdout + b'\n' + result.stderr).decode('utf-8', 'replace')
    if result.returncode == 0 and re.search(
        rf'^(?:Enter pairing code:\s*)?Successfully paired to {re.escape(endpoint)}(?=\s|$)', output, re.M
    ):
        return
    if re.search('refused|unreachable|no route|timed out', output, re.I):
        raise PairingError('Cannot reach the pairing port. Check Wi-Fi and keep the Android dialog open.')
    if 'unknown command' in output.lower():
        raise PairingError('This ADB lacks pairing support. Update Android platform-tools.')
    raise PairingError('Pairing failed. Reopen the Android dialog and check the new port and code.')
