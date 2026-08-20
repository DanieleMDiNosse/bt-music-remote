"""Command-line interface for bt_music_remote."""
import socket
from pathlib import Path

import click

from . import media
from .client import AdbClient, find_adb
from .connect import ConnectError, connect
from .devices import (
    ADW_PORT,
    Device,
    KeyNotFoundError,
    adb_devices,
    discover_local,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _client():
    try:
        return AdbClient(find_adb(extra_dirs=[str(PROJECT_ROOT)]))
    except FileNotFoundError as e:
        raise click.ClickException(str(e))


def _host_of(target):
    """Accept `host` or `host:port`; return the bare host."""
    if ":" not in target:
        return target
    host, port = target.rsplit(":", 1)
    return host if port.isdigit() else target


def _lan_hosts():
    """Best-effort LAN guesses from our own IP (192.168.x/10.x only).

    Not exhaustive: if the subnet isn't covered, pass the device IP directly.
    """
    try:
        ip = socket.gethostbyname(socket.gethostname())
    except OSError:
        return []
    parts = ip.split(".")
    if len(parts) != 4:
        return []
    a, b = parts[0], parts[1]
    if a == "192" and b == "168":
        return [f"192.168.{n}.{m}" for n in (0, 1) for m in (1, 5, 10, 20, 50, 100)]
    if a == "10":
        return [f"10.{b}.{n}.{m}" for n in (0, 1) for m in (1, 5, 10, 50)]
    return []


def ensure_connected(target):
    """Connect `target` (host or host:port) and return (client, Device)."""
    client = _client()
    try:
        dev = connect(client, _host_of(target))
    except (ConnectError, KeyNotFoundError) as e:
        raise click.ClickException(str(e))
    return client, dev


def _run_action(action, target):
    client, dev = ensure_connected(target)
    if action == "play-pause":
        msg = media.play_pause(client)
    elif action == "next":
        msg = media.next_track(client)
    elif action == "prev":
        msg = media.prev_track(client)
    elif action == "vol-up":
        msg = media.adjust_volume(client, "up")
    elif action == "vol-down":
        msg = media.adjust_volume(client, "down")
    else:
        raise click.UsageAbort(f"unknown action {action!r}")
    click.echo(f"OK - {msg} -> {dev.serial}")


@click.group()
@click.version_option("0.1.0")
def main():
    """Control Android music playback over ADB (Wi-Fi)."""


@main.command("scan")
def scan_cmd():
    """List available Android devices (adb-connected + LAN-discovered)."""
    client = _client()
    devs = list(adb_devices(client))
    seen = {d.serial for d in devs}
    for host in discover_local(_lan_hosts(), timeout=0.05):
        serial = f"{host}:{ADW_PORT}"
        if serial not in seen:
            devs.append(Device(serial=serial, state="discovered", host=host))
            seen.add(serial)
    if not devs:
        click.echo(
            "No devices found.\n"
            "On the Android device: Settings -> About phone -> tap Build number 7x -> "
            "Developer options -> enable \"Wireless debugging\" (Android 11+) or "
            "\"ADB over Wi-Fi\" (Android 10). PC and device must share the same "
            "Wi-Fi network. Then re-run scan."
        )
        return
    click.echo("Available devices (pass a serial to the other commands):")
    for d in devs:
        note = "" if d.state == "device" else f"   [{d.state}]"
        click.echo(f"  {d.serial}{note}")


@main.command("connect")
@click.argument("target")
def connect_cmd(target):
    """Connect to a device (host or host:port)."""
    client, dev = ensure_connected(target)
    click.echo(f"OK -> {dev.serial} (state: {dev.state})")


@main.command("play-pause")
@click.argument("target")
def play_pause_cmd(target):
    """Toggle play/pause on the device."""
    _run_action("play-pause", target)


@main.command("next")
@click.argument("target")
def next_cmd(target):
    """Advance to the next track."""
    _run_action("next", target)


@main.command("prev")
@click.argument("target")
def prev_cmd(target):
    """Go back to the previous track."""
    _run_action("prev", target)


@main.command("vol-up")
@click.argument("target")
def vol_up_cmd(target):
    """Raise device volume by one step."""
    _run_action("vol-up", target)


@main.command("vol-down")
@click.argument("target")
def vol_down_cmd(target):
    """Lower device volume by one step."""
    _run_action("vol-down", target)
