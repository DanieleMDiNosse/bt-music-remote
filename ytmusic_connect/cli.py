"""Command-line interface for ytmusic_connect."""
from pathlib import Path

import click
from ytmusicapi import setup_oauth

from . import __version__, media
from .client import PROJECT_ROOT, AdbClient, find_adb
from .config import (
    ConfigurationError,
    ensure_config_directory,
    load_ytmusic_config,
    secure_oauth_file,
)
from .connect import ConnectError, connect
from .devices import (
    ADW_PORT,
    Device,
    KeyNotFoundError,
    adb_devices,
    discover_local,
    discover_mdns,
    get_local_network_prefix,
    merge_discovered_devices,
)
from .takeout import TakeoutImportError, default_takeout_database_path, import_takeout


def _client():
    try:
        return AdbClient(find_adb(extra_dirs=[str(PROJECT_ROOT)]))
    except FileNotFoundError as e:
        raise click.ClickException(str(e))


def _lan_hosts():
    """Return the hosts on the primary private IPv4 network, if detectable."""
    return get_local_network_prefix()


def ensure_connected(target):
    """Connect `target` (host or host:port) and return (client, Device)."""
    client = _client()
    try:
        dev = connect(client, target)
    except (ConnectError, KeyNotFoundError) as e:
        raise click.ClickException(str(e))
    client.device_serial = dev.serial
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
@click.version_option(__version__)
def main():
    """Control Android music playback over ADB (Wi-Fi)."""


@main.command("scan")
def scan_cmd():
    """List available Android devices (adb-connected + LAN-discovered)."""
    client = _client()
    devs = merge_discovered_devices(
        list(adb_devices(client)),
        discover_mdns(client),
    )
    seen = {d.identity or d.serial for d in devs}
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


@main.command("play-video")
@click.argument("target")
@click.argument("video_id")
def play_video_cmd(target, video_id):
    """Open a YouTube Music video ID on the selected Android device."""
    client, dev = ensure_connected(target)
    try:
        message = media.open_youtube_music_track(client, video_id)
    except (media.MediaError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"OK - {message} -> {dev.serial}")


@main.command("yt-auth")
@click.option("--open-browser", is_flag=True, help="Open the ytmusicapi device-flow URL in the default browser.")
def yt_auth_cmd(open_browser):
    """Run ytmusicapi's supported OAuth device flow and save its token locally."""
    try:
        config = load_ytmusic_config()
    except ConfigurationError as exc:
        raise click.ClickException(str(exc)) from exc
    if config.client_id is None or config.client_secret is None:
        raise click.ClickException(
            "YouTube Music OAuth requires client_id and client_secret. Set YTMUSIC_CONNECT_YT_CLIENT_ID "
            "and YTMUSIC_CONNECT_YT_CLIENT_SECRET, or add them to [ytmusic] in the user config."
        )
    ensure_config_directory(config)
    try:
        setup_oauth(
            config.client_id,
            config.client_secret,
            filepath=str(config.oauth_file),
            open_browser=open_browser,
        )
    except Exception as exc:
        raise click.ClickException(
            "YouTube Music OAuth setup failed "
            f"({type(exc).__name__}). Check the OAuth client, YouTube Data API, and network access."
        ) from exc
    secure_oauth_file(config.oauth_file)
    click.echo(f"OAuth token saved to {config.oauth_file}")


@main.command('library')
@click.argument('action', type=click.Choice(['login', 'sync', 'status', 'check', 'logout']))
@click.option('--details', is_flag=True, help='Compare titles and ordered playlist tracks with Takeout (check).')
def library_cmd(action, details):
    """Sync YouTube Music locally. Login uses the desktop keyring. Check reads twice without saving."""
    from . import browser_session as session, online

    if details and action != 'check':
        raise click.UsageError('--details requires check')
    try:
        if action == 'logout':
            with online.exclusive():
                session.forget()
            click.echo('Automatic sync disabled. Keyring entry removed; local caches retained.')
        elif action == 'status':
            snapshot = online.cached()
            if snapshot:
                click.echo(snapshot.report())
            elif session.enabled():
                click.echo('No cache yet. Run ytmusic-connect library sync.')
            else:
                click.echo(online.LOGIN)
        elif action == 'check':
            click.echo(online.check(details))
        else:
            if action == 'login':
                with online.exclusive():
                    session.configure()
                click.echo('Session verified and saved in the desktop keyring.')
            click.echo('Reading library…')
            click.echo(online.sync().report())
    except session.SessionError as exc:
        raise click.ClickException(str(exc)) from None
    except Exception:
        raise click.ClickException('Library operation failed. Check local permissions and retry.') from None


@main.command("import-takeout")
@click.argument("source", type=click.Path(path_type=Path, exists=True))
@click.option(
    "--output",
    type=click.Path(path_type=Path, dir_okay=False),
    default=default_takeout_database_path,
    show_default=True,
    help="SQLite snapshot path; manifest.json is written beside it.",
)
def import_takeout_cmd(source: Path, output: Path) -> None:
    """Import or update a YouTube Music snapshot from a Takeout ZIP or extracted folder."""
    try:
        report = import_takeout(source, output)
    except TakeoutImportError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Imported static snapshot: {report.database}")
    click.echo(f"{report.library_song_count} library songs")
    click.echo(f"{report.playlist_count} playlists; {report.playlist_track_count} playlist tracks")
    click.echo(f"{report.playlist_tracks_without_metadata} playlist tracks without local metadata")
    if report.has_changes:
        click.echo(f"Songs: {len(report.added_songs)} added, {len(report.removed_songs)} removed, "
                   f"{report.updated_song_count} updated")
        for marker, songs in (("+", report.added_songs), ("-", report.removed_songs)):
            for song in songs:
                click.echo(f"{marker} {song.title} [{song.video_id}]")
        click.echo(f"Playlists: {report.added_playlist_count} added, {report.removed_playlist_count} removed, "
                   f"{report.updated_playlist_count} updated")
    else:
        click.echo("No changes")
    for filename in report.missing_playlist_files:
        click.echo(f"Warning: missing playlist file: {filename}")
    if report.invalid_video_id_count:
        click.echo(f"Skipped {report.invalid_video_id_count} rows with invalid video IDs")
