"""Comprehensive edge-case tests for bt_music_remote — finds real bugs via assertions."""
import subprocess
from unittest import mock

import pytest

from bt_music_remote.client import AdbClient, DeviceInfo
from bt_music_remote.media import (
    MediaError, play_pause, next_track, prev_track, adjust_volume,
)
from bt_music_remote.connect import connect, _find_by_host
from bt_music_remote.devices import (
    Device, KeyNotFoundError, adb_devices, select_target,
)


# ── helpers ────────────────────────────────────────────────

def mkmedia_client(mounted="connected"):
    """Make a MediaError-prone client stub."""
    cli = mock.MagicMock()
    if mounted is None:
        info = mock.Mock(spec=DeviceInfo)
        info.serial = "ABC123:5555"
        info.state = "device"
        cli.list_devices.return_value = [info]
        cli.run.side_effect = subprocess.CalledProcessError(1, [])
    return cli


class TestMediaModule:
    """Test every media.py function including error paths."""

    def test_play_pause_calls_keyevent_85(self):
        cli = mock.MagicMock()
        result = play_pause(cli)
        cli.run.assert_called_once_with(["shell", "input", "keyevent", "85"])
        assert result == "toggled play/pause"

    def test_next_track_calls_keyevent_87(self):
        cli = mock.MagicMock()
        result = next_track(cli)
        cli.run.assert_called_once_with(["shell", "input", "keyevent", "87"])
        assert result == "next track"

    def test_prev_track_calls_keyevent_88(self):
        cli = mock.MagicMock()
        result = prev_track(cli)
        cli.run.assert_called_once_with(["shell", "input", "keyevent", "88"])
        assert result == "previous track"

    def test_volume_up(self):
        cli = mock.MagicMock()
        result = adjust_volume(cli, "up")
        assert "volume" in result.lower() and ("raise" in result.lower() or "up" in result.lower())

    def test_volume_down(self):
        cli = mock.MagicMock()
        result = adjust_volume(cli, "down")
        assert "lower" in result.lower() or "down" in result.lower()

    def test_adjust_volume_invalid_direction_raises_ValueError(self):
        with pytest.raises(ValueError, match="direction must be 'up' or 'down'"):
            adjust_volume(mock.MagicMock(), "left")

    def test_adjust_volume_steps_zero_raises_ValueError(self):
        with pytest.raises(ValueError, match="steps must be >= 1"):
            adjust_volume(mock.MagicMock(), "up", steps=0)

    def test_media_error_on_subprocess_exception(self):
        cli = mock.MagicMock()
        cli.run.side_effect = subprocess.CalledProcessError(1, [])
        with pytest.raises(MediaError):
            play_pause(cli)


class TestConnectModule:
    """Test connect.py."""

    def test_connect_reuses_existing_transport(self):
        cli = mock.MagicMock()
        info = mock.Mock(spec=DeviceInfo)
        info.serial = "10.0.0.5:5555"
        info.state = "device"
        cli.list_devices.return_value = [info]

        result = connect(cli, "10.0.0.5")
        assert result.serial == "10.0.0.5:5555"
        cli.run.assert_not_called()  # Should NOT try adb connect if host already exists

    def test_find_by_host_exact_match(self):
        dev = Device("ABC123", "device", "10.0.0.5")
        assert _find_by_host([dev], "10.0.0.5") is dev

    def test_find_by_host_no_match_return_none(self):
        dev = Device("ABC123", "device", "10.0.0.5")
        assert _find_by_host([dev], "10.0.0.9") is None


class TestDevicesModule:
    """Test device discovery."""

    def test_select_target_exact_match(self):
        devs = [Device("AAA", "device", "x"), Device("BBB", "device", "y")]
        assert select_target(devs, "AAA").serial == "AAA"

    def test_select_target_partial_unique_match(self):
        devs = [Device("AAABBB123", "device", "a"), Device("CCCDDD", "device", "b")]
        assert select_target(devs, "BBB").serial == "AAABBB123"

    def test_select_target_raises_on_empty_key(self):
        devs = [Device("AAA", "device", "a")]
        with pytest.raises(KeyNotFoundError) as exc:
            select_target(devs, "")
        assert "AAA" in exc.value.options

    def test_select_target_raises_on_multiple_matches(self):
        devs = [Device("AAX", "device", "a"), Device("BBX", "device", "b")]
        with pytest.raises(KeyNotFoundError) as exc:
            select_target(devs, "X")
        assert len(exc.value.options) == 2

    def test_adb_devices_wraps_non_Device(self):
        info = mock.Mock(spec=DeviceInfo)
        info.serial = "ABC123"
        info.state = "device"
        client = mock.MagicMock()
        client.list_devices.return_value = [info]
        devs = adb_devices(client)
        assert isinstance(devs[0], Device)
        assert devs[0].serial == "ABC123"

class TestClientModule:
    """Test client.py."""

    def test_run_returns_stdout_as_str(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", mock.Mock(return_value=mock.Mock(
            returncode=0, stdout=b"hello\n", stderr=b""
        )))
        cli = AdbClient("/usr/bin/adb")
        out = cli.run(["devices"])
        assert out == "hello\n"

    def test_run_raises_on_nonzero(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", mock.Mock(return_value=mock.Mock(
            returncode=1, stdout=b"", stderr=b"error"
        )))
        cli = AdbClient("/usr/bin/adb")
        with pytest.raises(subprocess.CalledProcessError):
            cli.run(["devices"])

    def test_run_no_raise_when_expect_zero_false(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", mock.Mock(return_value=mock.Mock(
            returncode=1, stdout=b"output", stderr=b"err"
        )))
        cli = AdbClient("/usr/bin/adb")
        out = cli.run(["devices"], expect_zero=False)
        assert out == "output"

    def test_list_devices_parses_correct(self, monkeypatch):
        monkeypatch.setattr("subprocess.run", mock.Mock(return_value=mock.Mock(
            returncode=0, stdout=b"List of devices attached\nABC123\tdevice\nDEF456\tunauthorized\n", stderr=b"",
        )))
        cli = AdbClient("/usr/bin/adb")
        devs = cli.list_devices()
        assert len(devs) == 1
