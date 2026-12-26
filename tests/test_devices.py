import socket
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

from ytmusic_connect.devices import (
    ADW_PORT,
    Device,
    KeyNotFoundError,
    adb_devices,
    alias_for_device,
    device_identity,
    discover_local,
    discover_mdns,
    get_local_network_prefix,
    merge_discovered_devices,
    merge_saved_devices,
    select_target,
)


def _info(serial, state="device"):
    return SimpleNamespace(serial=serial, state=state)


def test_adb_devices_wraps_client_output():
    client = SimpleNamespace(list_devices=lambda: [
        _info("192.168.1.50:5555"), _info("emulator-5554", "offline")
    ])
    devs = adb_devices(client)
    assert [d.serial for d in devs] == ["192.168.1.50:5555", "emulator-5554"]
    assert devs[0].host == "192.168.1.50"
    assert devs[1].host == "emulator-5554"


def test_discover_local_returns_reachable_hosts():
    with mock.patch.object(socket, "create_connection") as cc:
        hosts = discover_local(["127.0.0.1", "127.0.0.2"], timeout=0.02)
    assert hosts == ["127.0.0.1", "127.0.0.2"]
    assert cc.call_args_list[0] == mock.call(("127.0.0.1", ADW_PORT), timeout=0.02)


def test_discover_local_skips_unreachable_hosts():
    with mock.patch.object(socket, "create_connection",
                           side_effect=ConnectionRefusedError):
        assert discover_local(["127.0.0.1"], timeout=0.02) == []


def test_get_local_network_prefix_uses_direct_route_source(monkeypatch):
    """A directly routed network has no `via` token but still has a source IP."""
    def check_output(command, **_kwargs):
        if command[:3] == ["ip", "route", "get"]:
            return "8.8.8.8 dev wlan0 src 192.168.42.25 uid 1000\n"
        raise AssertionError(f"unexpected fallback command: {command}")

    monkeypatch.setattr(subprocess, "check_output", check_output)

    hosts = get_local_network_prefix()

    assert hosts[0] == "192.168.42.1"
    assert hosts[-1] == "192.168.42.254"


def test_select_target_exact_prefix_and_case_insensitive():
    devs = adb_devices(SimpleNamespace(list_devices=lambda: [_info("192.168.1.50:5555")]))
    assert select_target(devs, "192.168.1.50:5555").serial == "192.168.1.50:5555"
    assert select_target(devs, "50:5555").serial == "192.168.1.50:5555"
    assert select_target(devs, "50").serial == "192.168.1.50:5555"


def test_select_target_no_match_lists_options():
    devs = adb_devices(SimpleNamespace(list_devices=lambda: [_info("192.168.1.50:5555")]))
    with pytest.raises(KeyNotFoundError) as ei:
        select_target(devs, "nope")
    assert "192.168.1.50:5555" in ei.value.options
    assert "192.168.1.50:5555" in str(ei.value)


def test_mdns_identity_is_stable_when_service_suffix_changes():
    old_serial = "adb-DEMO0000001-test02._adb-tls-connect._tcp"
    new_serial = "adb-DEMO0000001-test03._adb-tls-connect._tcp."

    assert device_identity(old_serial) == "adb:DEMO0000001"
    assert device_identity(new_serial) == "adb:DEMO0000001"


def test_discover_mdns_uses_current_dynamic_endpoint_and_stable_identity():
    output = """List of discovered mdns services
adb-DEMO0000001-test03._adb-tls-connect._tcp. 192.168.1.40:38123
adb-DEMO0000001-test04._adb-tls-pairing._tcp. 192.168.1.40:39211
"""
    client = SimpleNamespace(run=lambda args: output if args == ["mdns", "services"] else "")

    devices = discover_mdns(client)

    assert devices == [
        Device(
            serial="192.168.1.40:38123",
            state="discovered",
            host="192.168.1.40",
            identity="adb:DEMO0000001",
        )
    ]


def test_discover_mdns_parses_adb_37_three_column_output():
    output = """List of discovered mdns services
adb-DEMO0000001-test02\t_adb-tls-connect._tcp\t192.0.2.13:42989
adb-DEMO0000002-test04\t_adb-tls-pairing._tcp\t192.0.2.71:37123
"""
    client = SimpleNamespace(run=lambda args: output if args == ["mdns", "services"] else "")

    devices = discover_mdns(client)

    assert devices == [
        Device(
            serial="192.0.2.13:42989",
            state="discovered",
            host="192.0.2.13",
            identity="adb:DEMO0000001",
        )
    ]


def test_merge_discovered_devices_enriches_connected_endpoint_without_duplicate():
    connected = [
        Device(
            serial="192.0.2.13:42989",
            state="device",
            host="192.0.2.13",
        )
    ]
    discovered = [
        Device(
            serial="192.0.2.13:42989",
            state="discovered",
            host="192.0.2.13",
            identity="adb:DEMO0000001",
        )
    ]

    assert merge_discovered_devices(connected, discovered) == [
        Device(
            serial="192.0.2.13:42989",
            state="device",
            host="192.0.2.13",
            identity="adb:DEMO0000001",
        )
    ]


@pytest.mark.parametrize('service_first', [False, True])
def test_connected_service_and_explicit_transport_are_one_phone(service_first):
    endpoint = '192.0.2.1:31000'
    service = 'adb-A-random._adb-tls-connect._tcp'
    serials = [service, endpoint] if service_first else [endpoint, service]
    client = SimpleNamespace(list_devices=lambda: [_info(s) for s in serials])
    advertised = Device(endpoint, 'discovered', '192.0.2.1', 'adb:A')
    other = Device('192.0.2.1:32000', 'discovered', '192.0.2.1', 'adb:B')

    assert merge_discovered_devices(adb_devices(client), [advertised, other]) == [
        Device(endpoint, 'device', '192.0.2.1', 'adb:A'), other,
    ]


def test_legacy_alias_matches_same_device_after_mdns_port_changes():
    aliases = {
        "adb-DEMO0000001-test02._adb-tls-connect._tcp": "Tablet",
    }
    device = Device(
        serial="192.168.1.40:38123",
        state="discovered",
        host="192.168.1.40",
        identity="adb:DEMO0000001",
    )

    assert alias_for_device(aliases, device) == "Tablet"


def test_merge_saved_devices_keeps_unseen_aliases_as_offline_rows():
    online = [
        Device(
            serial="192.168.1.40:38123",
            state="discovered",
            host="192.168.1.40",
            identity="adb:DEMO0000001",
        )
    ]
    aliases = {
        "adb-DEMO0000001-test00._adb-tls-connect._tcp": "Tablet",
        "adb-DEMO0000002-test00._adb-tls-connect._tcp": "Phone",
    }

    merged = merge_saved_devices(online, aliases)

    assert [(device.identity, device.state) for device in merged] == [
        ("adb:DEMO0000001", "discovered"),
        ("adb:DEMO0000002", "saved"),
    ]
    assert alias_for_device(aliases, merged[1]) == "Phone"
