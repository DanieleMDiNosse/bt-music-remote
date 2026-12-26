from unittest import mock

import pytest

from ytmusic_connect.connect import ConnectError, connect
from ytmusic_connect.devices import Device


def _clients(devices, run=None):
    c = mock.Mock()
    c.list_devices.return_value = devices
    c.run = run
    return c


def _dev(serial="192.168.1.25:5555"):
    return Device(serial=serial, state="device", host=serial.split(":")[0])


def test_connect_reuses_existing_transport():
    dev = _dev()
    client = _clients([dev], run=mock.Mock())
    out = connect(client, "192.168.1.25")
    assert out is dev
    client.run.assert_not_called()


def test_connect_fresh_when_absent():
    client = _clients([_dev("emulator-5554")],
                      run=mock.Mock(return_value="connected to 192.168.1.25:5555"))
    client.list_devices.side_effect = [
        [_dev("emulator-5554")],
        [_dev("emulator-5554"), _dev()],
    ]
    out = connect(client, "192.168.1.25")
    client.run.assert_called_once_with(["connect", "192.168.1.25:5555"])
    assert out.serial == "192.168.1.25:5555"


def test_connect_failure_raises_with_output():
    client = _clients([], run=mock.Mock(
        return_value="failed to connect to '192.168.1.25:5555': Connection refused"))
    with pytest.raises(ConnectError) as ei:
        connect(client, "192.168.1.25")
    assert "failed to connect" in str(ei.value)


def test_connect_rejects_a_malformed_port_before_contacting_adb():
    client = _clients([], run=mock.Mock())

    with pytest.raises(ConnectError, match="numeric port"):
        connect(client, "192.168.1.25:not-a-port")

    client.list_devices.assert_not_called()
