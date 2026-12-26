from unittest import mock

import pytest

from ytmusic_connect.client import AdbClient, find_adb


def test_list_devices_parses_rows():
    client = AdbClient(adb_path="/opt/adb")
    client.run = mock.Mock(return_value=(
        "List of devices attached\n"
        "192.168.1.50:5555\tdevice\n"
        "R58N12AB\tdevice\n"
        "emulator-5554\toffline\n"
    ))
    out = client.list_devices()
    assert [d.serial for d in out] == ["192.168.1.50:5555", "R58N12AB"]
    assert all(d.state == "device" for d in out)
    client.run.assert_called_once_with(["devices"])


def test_run_scopes_commands_to_selected_device(monkeypatch):
    run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=b"", stderr=b""))
    monkeypatch.setattr("subprocess.run", run)
    client = AdbClient("/usr/bin/adb")
    client.device_serial = "192.168.1.50:5555"

    client.run(["shell", "input", "keyevent", "85"])

    assert run.call_args.args[0] == [
        "/usr/bin/adb",
        "-s",
        "192.168.1.50:5555",
        "shell",
        "input",
        "keyevent",
        "85",
    ]


def test_list_devices_when_empty():
    client = AdbClient(adb_path="/opt/adb")
    client.run = mock.Mock(return_value="List of devices attached\n")
    assert client.list_devices() == []


def test_find_adb_prefers_env_var(tmp_path, monkeypatch):
    adb = tmp_path / "adb.exe"
    adb.write_bytes(b"x")
    monkeypatch.setenv("ADB_PATH", str(adb))
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert find_adb() == str(adb)


def test_find_adb_discovers_project_platform_tools(tmp_path, monkeypatch):
    pt = tmp_path / "platform-tools"
    pt.mkdir()
    (pt / "adb.exe").write_bytes(b"x")
    monkeypatch.delenv("ADB_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert find_adb(extra_dirs=[str(tmp_path)]) == str(pt / "adb.exe")


def test_find_adb_prefers_project_platform_tools_over_path(tmp_path, monkeypatch):
    pt = tmp_path / "platform-tools"
    pt.mkdir()
    project_adb = pt / "adb"
    project_adb.write_bytes(b"new")
    monkeypatch.delenv("ADB_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/adb")

    assert find_adb(extra_dirs=[str(tmp_path)]) == str(project_adb)


def test_find_adb_raises_when_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("ADB_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="adb"):
        find_adb()
