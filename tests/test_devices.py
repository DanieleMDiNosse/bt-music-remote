import socket
from types import SimpleNamespace
from unittest import mock

import pytest

from bt_music_remote.devices import (
    ADW_PORT,
    KeyNotFoundError,
    adb_devices,
    discover_local,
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
    assert cc.call_args_list[0] == mock.call(("127.0.0.1", 5555), timeout=0.02)


def test_discover_local_skips_unreachable_hosts():
    with mock.patch.object(socket, "create_connection",
                           side_effect=ConnectionRefusedError):
        assert discover_local(["127.0.0.1"], timeout=0.02) == []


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
