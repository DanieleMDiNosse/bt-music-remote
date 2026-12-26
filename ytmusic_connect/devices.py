"""Device discovery and target selection."""
import ipaddress
import re
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Mapping

ADW_PORT = 5555  # default adbd over-TCP port


@dataclass(frozen=True)
class Device:
    serial: str
    state: str
    host: str
    identity: str | None = None


class KeyNotFoundError(LookupError):
    """No device matched; `options` lists the valid keys."""

    def __init__(self, message, options=()):
        super().__init__(message)
        self.options = list(options)


def _as_device(info):
    serial = info.serial
    host = serial.split(":")[0] if ":" in serial else serial
    identity = device_identity(serial)
    return Device(
        serial=serial,
        state=info.state,
        host=host,
        identity=identity if identity != serial else None,
    )


def adb_devices(client):
    """Healthy ADB transports as ``Device`` records."""
    return [i if isinstance(i, Device) else _as_device(i)
            for i in client.list_devices()]


_MDNS_CONNECT_RE = re.compile(
    r"^adb-(?P<hardware_serial>.+)-[^.]+\._adb-tls-connect\._tcp\.?$"
)


def device_identity(serial: str) -> str:
    """Return a stable key for an ADB mDNS service, otherwise its serial.

    Android changes the mDNS instance suffix and TCP port when wireless
    debugging restarts.  The hardware serial before that suffix remains stable.
    """
    match = _MDNS_CONNECT_RE.match(serial.strip())
    if match is None:
        return serial.strip()
    return f"adb:{match.group('hardware_serial')}"


def mdns_services(client, *, raise_on_timeout: bool = False) -> list[tuple[str, str]]:
    """Read both two-column and three-column ADB service listings."""
    services = []
    try:
        output = client.run(["mdns", "services"])
    except subprocess.TimeoutExpired:
        if raise_on_timeout:
            raise
        return []
    except (OSError, subprocess.CalledProcessError):
        return []
    for raw_line in output.splitlines():
        fields = raw_line.split()
        if len(fields) == 2:
            service, endpoint = fields
        elif len(fields) == 3:
            instance, service_type, endpoint = fields
            service = f"{instance}.{service_type}"
        else:
            continue
        services.append((service, endpoint))
    return services


def discover_mdns(client, *, raise_on_timeout: bool = False) -> list[Device]:
    """Discover Android 11+ wireless-debugging endpoints through ADB mDNS."""
    devices: list[Device] = []
    for service, endpoint in mdns_services(client, raise_on_timeout=raise_on_timeout):
        identity = device_identity(service)
        if identity == service or ":" not in endpoint:
            continue
        host = endpoint.rsplit(":", 1)[0].strip("[]")
        devices.append(
            Device(
                serial=endpoint,
                state="discovered",
                host=host,
                identity=identity,
            )
        )
    return devices


def merge_discovered_devices(
    connected_devices: list[Device],
    discovered_devices: list[Device],
) -> list[Device]:
    """Merge mDNS metadata into connected transports without duplicate rows."""
    discovered_by_serial = {device.serial: device for device in discovered_devices}
    # ADB can list an auto-connected service and a manual host:port transport
    # for the same phone. Prefer the current endpoint only if it is connected.
    connected_serials = {d.serial for d in connected_devices}
    preferred = {d.identity: d.serial for d in discovered_devices
                 if d.identity and d.serial in connected_serials}
    merged: list[Device] = []
    seen_serials: set[str] = set()
    seen_identities: set[str] = set()

    for connected in connected_devices:
        match = discovered_by_serial.get(connected.serial)
        identity = connected.identity or (match.identity if match is not None else None)
        if connected.serial in seen_serials or identity in seen_identities:
            continue
        if identity in preferred and preferred[identity] != connected.serial:
            continue
        enriched = (
            connected
            if identity == connected.identity
            else Device(connected.serial, connected.state, connected.host, identity)
        )
        merged.append(enriched)
        seen_serials.add(enriched.serial)
        if enriched.identity is not None:
            seen_identities.add(enriched.identity)

    for discovered in discovered_devices:
        if discovered.serial in seen_serials:
            continue
        if discovered.identity is not None and discovered.identity in seen_identities:
            continue
        merged.append(discovered)
        seen_serials.add(discovered.serial)
        if discovered.identity is not None:
            seen_identities.add(discovered.identity)
    return merged


def alias_for_device(aliases: Mapping[str, str], device: Device) -> str | None:
    """Resolve current and legacy aliases for a device's stable identity."""
    direct = aliases.get(device.serial)
    if direct:
        return direct
    identity = device.identity or device_identity(device.serial)
    stable = aliases.get(identity)
    if stable:
        return stable
    return next(
        (alias for key, alias in aliases.items() if device_identity(key) == identity),
        None,
    )


def device_alias_key(device: Device) -> str:
    """Return the persistent alias key, preferring a stable mDNS identity."""
    return device.identity or device_identity(device.serial)


def merge_saved_devices(
    online_devices: list[Device],
    aliases: Mapping[str, str],
) -> list[Device]:
    """Append one non-connectable saved row for each unseen device identity."""
    merged = list(online_devices)
    seen = {device.identity or device_identity(device.serial) for device in merged}
    for saved_key in aliases:
        identity = device_identity(saved_key)
        if identity in seen:
            continue
        merged.append(
            Device(serial=saved_key, state="saved", host="", identity=identity)
        )
        seen.add(identity)
    return merged


def discover_local(candidate_hosts, timeout=0.02):
    """TCP-probe ADB listeners concurrently while preserving input order."""
    def is_reachable(host):
        try:
            with socket.create_connection((host, ADW_PORT), timeout=timeout):
                return True
        except OSError:
            return False

    hosts = list(candidate_hosts)
    if not hosts:
        return []
    with ThreadPoolExecutor(max_workers=min(32, len(hosts))) as executor:
        reachable = executor.map(is_reachable, hosts)
        return [host for host, is_up in zip(hosts, reachable) if is_up]


def get_local_network_prefix() -> list[str]:
    """Return all usable hosts in the primary private IPv4 /24 network.

    The default route is preferred because it identifies the interface used for
    Wi-Fi/LAN traffic. Fallbacks avoid loopback and public addresses so scanning
    never probes an arbitrary public network.
    """
    def hosts_for(address: str) -> list[str]:
        try:
            ip = ipaddress.IPv4Address(address)
        except ipaddress.AddressValueError:
            return []
        if ip.is_loopback or not (ip.is_private or ip.is_link_local):
            return []
        network = ipaddress.IPv4Network(f"{ip}/24", strict=False)
        return [str(host) for host in network.hosts()]

    try:
        out = subprocess.check_output(
            ["ip", "route", "get", "8.8.8.8"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        tokens = out.split()
        match = next(
            (token for index, token in enumerate(tokens) if index > 0 and tokens[index - 1] == "src"),
            None,
        )
        if match:
            hosts = hosts_for(match)
            if hosts:
                return hosts
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass

    try:
        out = subprocess.check_output(["hostname", "-I"], stderr=subprocess.DEVNULL, text=True).strip()
        for ip in out.split():
            hosts = hosts_for(ip)
            if hosts:
                return hosts
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass

    try:
        hosts = hosts_for(socket.gethostbyname(socket.gethostname()))
        if hosts:
            return hosts
    except OSError:
        pass

    return []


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
