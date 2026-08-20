from unittest import mock

from click.testing import CliRunner

from bt_music_remote import cli as cli_mod
from bt_music_remote.devices import Device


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
