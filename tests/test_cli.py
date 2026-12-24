from unittest import mock

from click.testing import CliRunner

from bt_music_remote import cli as cli_mod
from bt_music_remote.config import YTMusicConfig
from bt_music_remote.devices import Device
from bt_music_remote.takeout import TakeoutImportReport


def _dev():
    return Device(serial="1.2.3.4:5555", state="device", host="1.2.3.4")


def test_help_lists_all_commands():
    r = CliRunner().invoke(cli_mod.main, ["--help"])
    assert r.exit_code == 0
    for name in ("scan", "connect", "play-pause", "next", "prev", "vol-up", "vol-down"):
        assert name in r.output


def test_play_pause_dispatches_media_call():
    with mock.patch.object(cli_mod, "ensure_connected",
                           return_value=(object(), _dev())), \
         mock.patch("bt_music_remote.media.play_pause",
                    return_value="toggled play/pause") as pp:
        r = CliRunner().invoke(cli_mod.main, ["play-pause", "1.2.3.4"])
    assert r.exit_code == 0, r.output
    assert "toggled play/pause" in r.output
    assert "1.2.3.4:5555" in r.output
    pp.assert_called_once_with(mock.ANY)


def test_vol_down_dispatches_media_call():
    with mock.patch.object(cli_mod, "ensure_connected",
                           return_value=(object(), _dev())), \
         mock.patch("bt_music_remote.media.adjust_volume",
                    return_value="lowered volume by 1") as av:
        r = CliRunner().invoke(cli_mod.main, ["vol-down", "1.2.3.4"])
    assert r.exit_code == 0, r.output
    assert "lowered volume" in r.output
    assert av.call_args.args[1] == "down"


def test_ensure_connected_pins_actions_to_the_selected_serial():
    client = mock.MagicMock()
    with mock.patch.object(cli_mod, "_client", return_value=client), \
         mock.patch.object(cli_mod, "connect", return_value=_dev()):
        result_client, device = cli_mod.ensure_connected("1.2.3.4")

    assert result_client is client
    assert device.serial == "1.2.3.4:5555"
    assert client.device_serial == "1.2.3.4:5555"


def test_lan_scan_uses_the_detected_local_subnet(monkeypatch):
    monkeypatch.setattr(cli_mod, "get_local_network_prefix", lambda: ["192.168.42.7"])

    assert cli_mod._lan_hosts() == ["192.168.42.7"]


def test_scan_lists_mdns_device_at_its_current_dynamic_port(monkeypatch):
    client = object()
    mdns_device = Device(
        serial="192.168.1.40:38123",
        state="discovered",
        host="192.168.1.40",
        identity="adb:DEMO0000001",
    )
    monkeypatch.setattr(cli_mod, "_client", lambda: client)
    monkeypatch.setattr(cli_mod, "adb_devices", lambda _: [])
    monkeypatch.setattr(cli_mod, "discover_mdns", lambda _: [mdns_device])
    monkeypatch.setattr(cli_mod, "discover_local", lambda *_args, **_kwargs: [])

    result = CliRunner().invoke(cli_mod.main, ["scan"])

    assert result.exit_code == 0, result.output
    assert "192.168.1.40:38123" in result.output
    assert "discovered" in result.output


def test_play_video_connects_to_device_and_dispatches_youtube_music_bridge():
    client = object()
    with mock.patch.object(cli_mod, "ensure_connected", return_value=(client, _dev())), \
         mock.patch("bt_music_remote.media.open_youtube_music_track", return_value="opened video") as open_track:
        result = CliRunner().invoke(cli_mod.main, ["play-video", "1.2.3.4", "zJdFz1F4f1k"])

    assert result.exit_code == 0, result.output
    assert "opened video" in result.output
    assert "1.2.3.4:5555" in result.output
    open_track.assert_called_once_with(client, "zJdFz1F4f1k")


def test_yt_auth_uses_ytmusicapi_setup_without_echoing_credentials(tmp_path):
    secret = "client-secret-must-not-appear"
    config = YTMusicConfig(
        config_path=tmp_path / "config.toml",
        oauth_file=tmp_path / "private" / "oauth.json",
        client_id="client-id",
        client_secret=secret,
    )
    with mock.patch.object(cli_mod, "load_ytmusic_config", return_value=config), \
         mock.patch.object(cli_mod, "setup_oauth") as setup:
        result = CliRunner().invoke(cli_mod.main, ["yt-auth"])

    assert result.exit_code == 0, result.output
    assert secret not in result.output
    assert str(config.oauth_file) in result.output
    assert config.oauth_file.parent.is_dir()
    setup.assert_called_once_with(
        "client-id",
        secret,
        filepath=str(config.oauth_file),
        open_browser=False,
    )


def test_yt_auth_reports_a_safe_exception_type_when_the_device_flow_fails(tmp_path):
    secret = "client-secret-must-not-appear"
    config = YTMusicConfig(
        config_path=tmp_path / "config.toml",
        oauth_file=tmp_path / "oauth.json",
        client_id="client-id",
        client_secret=secret,
    )
    with mock.patch.object(cli_mod, "load_ytmusic_config", return_value=config), \
         mock.patch.object(cli_mod, "setup_oauth", side_effect=RuntimeError(f"server rejected {secret}")):
        result = CliRunner().invoke(cli_mod.main, ["yt-auth"])

    assert result.exit_code != 0
    assert "RuntimeError" in result.output
    assert secret not in result.output
    assert "server rejected" not in result.output


def test_import_takeout_creates_a_user_selected_static_snapshot(tmp_path):
    output = tmp_path / "library.sqlite"
    report = TakeoutImportReport(
        source=tmp_path / "source",
        database=output,
        library_song_count=248,
        playlist_count=10,
        playlist_track_count=672,
        playlist_tracks_without_metadata=650,
        invalid_video_id_count=0,
    )
    report.source.mkdir()
    with mock.patch.object(cli_mod, "import_takeout", return_value=report) as importer:
        result = CliRunner().invoke(
            cli_mod.main,
            ["import-takeout", str(report.source), "--output", str(output)],
        )

    assert result.exit_code == 0, result.output
    importer.assert_called_once_with(report.source, output)
    assert "248 library songs" in result.output
    assert "650 playlist tracks without local metadata" in result.output
