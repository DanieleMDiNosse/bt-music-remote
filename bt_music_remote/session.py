"""ADB transport ownership and identity-safe, read-only recovery probes."""
from dataclasses import replace
from enum import Enum, auto

from .client import AdbClient
from .connect import ConnectError, connect
from .devices import Device, adb_devices, device_alias_key, discover_mdns


class Connection(Enum):
    DETACHED = auto()
    ONLINE = auto()
    RECONNECTING = auto()
    OFFLINE = auto()


def selected_transport(selected: Device, transport: Device, client: AdbClient) -> Device:
    """Keep the identity contributed by discovery, not just adb devices' IP."""
    if selected.serial != transport.serial or (
        selected.identity and transport.identity and selected.identity != transport.identity
    ):
        raise ConnectError("ADB returned a different device")
    if not transport.identity and (selected.identity or ':' in transport.serial):
        identities = {d.identity for d in discover_mdns(client) if d.serial == transport.serial}
        if len(identities) > 1 or (selected.identity and identities != {selected.identity}):
            raise ConnectError("Wireless endpoint changed or disappeared; rescan devices")
        if identities:
            return replace(transport, identity=identities.pop())
    return replace(transport, identity=selected.identity or transport.identity)


def recover_transport(client: AdbClient, previous: Device) -> tuple[Device, str]:
    """One attempt: resolve the original identity, connect and verify dumpsys.

    Never infer a new port from a host, alias or list position. With a known
    wireless identity even the old IP:port may have been reassigned.
    """
    key = device_alias_key(previous)
    advertised = discover_mdns(client)
    connected = adb_devices(client)
    if previous.identity or key != previous.serial:
        matches = [d for d in advertised + connected if device_alias_key(d) == key]
        if not matches:
            raise ConnectError("Selected device not advertised")
        target = matches[0]
    else:
        target = previous
    if any(d.serial == target.serial and d.identity and d.identity != key
           for d in advertised + connected):
        raise ConnectError("Ambiguous ADB endpoint")
    transport = next((d for d in connected if d.serial == target.serial), None)
    if transport is None:
        if ":" not in target.serial:
            raise ConnectError("Selected transport unavailable")
        transport = connect(client, target.serial)
    device = selected_transport(target, transport, client)
    if device_alias_key(device) != key:
        raise ConnectError("Device identity changed; select it again")
    client.device_serial = device.serial
    return device, client.run(["shell", "dumpsys", "media_session"])
