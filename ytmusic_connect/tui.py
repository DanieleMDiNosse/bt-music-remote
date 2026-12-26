#!/usr/bin/env python3
"""Textual-based terminal interface for ytmusic-connect.

A keyboard-driven terminal application that connects to an Android device
over ADB Wi-Fi and provides media playback controls.

Usage::

    python -m ytmusic_connect.tui                  # start with device selector
    python -m ytmusic_connect.tui 192.168.1.25:5555  # connect directly
"""

from __future__ import annotations
import argparse
import asyncio
import fcntl
import os
import subprocess
from threading import Event
from time import monotonic
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, TextIO

from rich.markup import escape
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.color import Gradient
from textual.content import Content
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Footer, Header, Input, Label, ListItem, ListView, ProgressBar


# ── local imports ─────────────────────────────────────────────
from . import browser_session, library_ui, online
from .client import PROJECT_ROOT, AdbClient, find_adb
from .config import (
    ConfigurationError,
    default_device_aliases_path,
    load_device_aliases,
    save_device_aliases,
)
from .devices import (
    Device,
    adb_devices,
    alias_for_device,
    device_alias_key,
    discover_local,
    discover_mdns,
    get_local_network_prefix,
    merge_discovered_devices,
    merge_saved_devices,
)
from .connect import authentication_failed, connection_hint, connect as adb_connect
from .pairing_ui import PairScreen
from .media import (
    MediaError,
    YTMUSIC_PACKAGE,
    adjust_volume as media_adjust_volume,
    is_youtube_playlist_id,
    is_youtube_video_id,
    next_track as media_next_track,
    open_youtube_music_track as media_open_youtube_music_track,
    play_pause as media_play_pause,
    prev_track as media_prev_track,
)
from .browser import BrowserNavigator, BrowserState, BrowserViewType
from .controller import Decision, PlaybackController, actionable
from .diagnostics import diagnostics, log_failure
from .playback import TrackInfo, _duration_seconds, _fmt_time, _normalized_title, _parse_media_session
from .queue import PlaybackQueue, queue_path, read_queue, write_queue
from .monitor import monitor_once
from .session import Connection, recover_transport, selected_transport
from .sync_ui import SyncBar, SyncScreen
from .takeout import TakeoutImportReport, TakeoutLibrary
from .visualizer import RecordArt, UpNext
from .ytmusic import (
    MusicItem,
    MusicItemType,
    MusicSection,
    YTMusicAuthenticationRequired,
    YTMusicError,
    YTMusicOAuthRequestRejected,
    YTMusicService,
    group_search_results,
)


# ── helpers ───────────────────────────────────────────────────

def _adb_path() -> str:
    return find_adb(extra_dirs=[str(PROJECT_ROOT)])


QUEUE_HANDOFF_LEAD_S = 0.25
QUEUE_CATALOGUE_LEAD_S = 1.0
QUEUE_MIN_CONFIRMED_PLAY_S = 1.0
QUEUE_END_RECHECK_S = 0.15
QUEUE_CONFIRM_WARNING_S = 8.0
YTMUSIC_MEDIA_SESSION_TAG = "YouTube playerlib"
RECONNECT_DELAYS = (1.0, 2.0, 4.0, 8.0, 16.0)
MONITOR_RETRY_DELAY = 3.0
DISCOVERY_RETRY_DELAY = 2.0

# One source of truth for the main browser's shortcuts and the contextual help.
# Fields are: section, Textual keys, action, footer label, displayed keys, meaning, priority.
HELP_BINDINGS = (
    ("Navigate", "down,j", "move_down", "Down", "↓ / j", "Move selection down", False),
    ("Navigate", "up,k", "move_up", "Up", "↑ / k", "Move selection up", False),
    ("Navigate", "enter", "activate_selected", "Open / Play", "Enter", "Open, play a song or play the playlist from here", False),
    ("Navigate", "/", "open_search", "Search", "/", "Search YouTube Music", True),
    ("Navigate", "h", "open_home", "Home", "h", "Open Home", False),
    ("Navigate", "1", "open_horizon", "Horizon", "1", "Show the animated landscape", False),
    ("Navigate", "2,v", "open_vinyl", "Vinyl", "2 / v", "Show the turntable and upcoming tracks", False),
    ("Navigate", "f", "toggle_focus", "Focus", "f", "Enlarge the record or restore the previous view", False),
    ("Navigate", "l,3", "open_library", "Library", "l / 3", "Browse saved music and Takeout", False),
    ("Navigate", "u", "sync_online", "Update", "u", "Refresh YouTube Music in the background", False),
    ("Navigate", "s", "sync_takeout", "Sync", "s", "Review a Takeout ZIP or folder", False),
    ("Navigate", "p", "open_playlists", "Playlists", "p", "Open playlists", False),
    ("Navigate", "escape", "go_back", "Back", "Esc", "Return to previous view", False),
    ("Navigate", "question_mark", "show_help", "Help", "?", "Show this help", True),
    ("Playback", "space", "play_pause_cmd", "Play/Pause", "Space", "Android play/pause", False),
    ("Playback", "b", "send_prev_track", "Prev", "b", "Previous Android track", False),
    ("Playback", "n", "send_next_track", "Next", "n", "Play next queued item or Android Next", False),
    ("Playback", "+", "send_vol_up", "Vol+", "+", "Volume up", False),
    ("Playback", "-", "send_vol_down", "Vol−", "−", "Volume down", False),
    ("Playback", "r", "refresh_status", "Refresh", "r", "Refresh Android media state", False),
    ("Queue", "a", "add_selected_to_queue", "Add queue", "a", "Add selected song or video", False),
    ("Queue", "c", "open_queue", "Queue", "c", "Show local queue", False),
    ("Queue", "x", "remove_selected_from_queue", "Remove queue item", "x", "Remove selected pending item", False),
    ("Queue", "ctrl+up", "move_queue_item_up", "Move queue item up", "Ctrl+↑", "Move selected pending item up", False),
    ("Queue", "ctrl+down", "move_queue_item_down", "Move queue item down", "Ctrl+↓", "Move selected pending item down", False),
    ("Device", "d", "show_device_selector", "Devices", "d", "Return to device selector", False),
    ("Device", "q", "app.quit", "Quit", "q", "Quit", False),
)


class TuiAlreadyRunningError(RuntimeError):
    """Raised when another TUI process already owns the controller lock."""


def _default_instance_lock_path() -> Path:
    return Path.home() / ".cache" / "ytmusic-connect" / "controller.lock"


@contextmanager
def _single_instance_lock(lock_path: Path | None = None) -> Iterator[TextIO]:
    """Ensure only one TUI process can control playback for this user."""
    path = (lock_path or _default_instance_lock_path()).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            lock_file.seek(0)
            holder = lock_file.read().strip()
            detail = f" (PID {holder})" if holder.isdigit() else ""
            raise TuiAlreadyRunningError(
                f"another ytmusic controller is already running{detail}"
            ) from exc
        lock_file.seek(0)
        lock_file.truncate()
        lock_file.write(str(os.getpid()))
        lock_file.flush()
        yield lock_file
    finally:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()

# ── Screen: device selector ───────────────────────────────────

class MusicScreen(Screen):
    """The local library is available even before pairing a phone."""

    app: YTMusicConnectApp

    def action_sync_online(self) -> None:
        self.app.start_library_sync(manual=True)

    def action_sync_takeout(self) -> None:
        library = self.app.takeout_library
        if isinstance(library, TakeoutLibrary) and self.app.screen is self:
            self.app.push_screen(SyncScreen(library), self._sync_complete)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if isinstance(event.button, SyncBar):
            event.stop()
            self.action_sync_takeout()
        elif isinstance(event.button, library_ui.OnlineBar):
            event.stop()
            self.action_sync_online()

    async def _sync_complete(self, report: TakeoutImportReport | None) -> None:
        if report is None:
            return
        self.app.start_enrichment()
        await self.query_one(SyncBar).refresh_exports()
        if isinstance(self, MainScreen):
            await self.action_open_library()
        self.notify(f'Songs: +{len(report.added_songs)}  −{len(report.removed_songs)}  ·  '
                    f'{report.updated_song_count} updated', title='Takeout synced')


class DeviceScreen(MusicScreen):
    """Select and connect to an Android device."""

    CSS = r"""
    DeviceScreen {
        align: center middle;
        background: #0e101b;
        color: #e2e4f2;
    }
    DeviceScreen Header { background: #1d2132; }
    #device-intro { height: auto; }
    .title {
        width: 100%;
        text-align: center;
        color: #ffae83;
        margin-top: 1;
        text-style: bold;
    }

    #devices-list {
        width: 94%;
        max-width: 90;
        height: 1fr;
        margin-bottom: 1;
        overflow-y: auto;
        background: #171b2c;
        border: round #434a67;
        border-title-color: #d3d9ee;
        border-title-align: center;
        border-title-style: bold;
        padding: 0 1;
    }

    .device-item {
        height: 3;
        width: 1fr;
        min-width: 0;
        padding: 0 1;
        background: #252b44;
        color: #dce1f6;
        border-left: solid #434a67;
        content-align: left middle;
    }

    .device-item:hover, .device-item:focus {
        background: #353d5c;
        border-left: solid #ffae83;
        text-style: bold;
    }

    .device-item .key-hint {
        color: $accent;
        text-style: bold;
    }

    .device-item .dev-state {
        color: $success;
        text-style: dim;
    }

    .device-item .dev-serial {
        color: $text;
    }

    #status-info {
        width: 100%;
        text-align: center;
        margin: 0 2 1 2;
        color: $text-muted;
    }

    #scanning {
        width: 100%;
        text-align: center;
        color: #a4adc9;
        text-style: bold;
    }

    .shortcut-hint {
        text-align: center;
        color: $text-muted;
        margin-top: 1;
    }
    """

    BINDINGS = [
        Binding("q", "app.quit", "Quit"),
        Binding("/", "scan_devices", "Scan"),
        Binding("p", "pair_device", "Pair"),
        Binding("l", "browse_library", "Library"),
        Binding("u", "sync_online", "Update"),
        Binding("s", "sync_takeout", "Sync"),
    ]

    def __init__(self, ip_hint: Optional[str] = None):
        super().__init__()
        self.ip_hint = ip_hint
        self._connecting = False
        self._scan_generation = 0
        self._scan_lock = asyncio.Lock()
        self._last_scan: list[Device] | None = None
        self._legacy_devices: list[Device] = []
        self._failed_host: str | None = None
        self._connect_addresses: set[str] = set()

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id='device-intro'):
            yield Label('◉  YTMUSIC', classes='title')
            if self.ip_hint:
                yield Label(f"[dim]Auto-connecting to {self.ip_hint}...[/dim]", id="scanning")
            else:
                yield Label("", id="scanning")
        devices_list = Container(id="devices-list")
        devices_list.border_title = " Devices · Auto-refresh "
        with devices_list:
            pass
        yield library_ui.OnlineBar()
        yield SyncBar()
        yield Label("[dim]Connecting...[/dim]", id="status-info")
        yield Label(
            "[dim]1–9 connect · p pair · l library · / rescan · q quit[/]",
            classes="shortcut-hint",
        )
        yield Footer()

    async def action_browse_library(self) -> None:
        if not self._connecting and self.app.screen is self:
            await self.app.switch_screen(MainScreen(browse_only=True))

    async def on_key(self, event) -> None:
        """Handle digit keys to select a device from the list."""
        key = event.key
        if not (key.isdigit() and len(key) == 1):
            return
        idx = int(key)
        devices_list = self.query_one("#devices-list", Container)
        devices = [w for w in devices_list.children if isinstance(w, Button)]
        # Keys are 1-based; list indices are 0-based
        if idx == 0 or not devices or idx - 1 >= len(devices):
            return
        dev_widget = devices[idx - 1]
        if dev_widget.disabled:
            self.query_one("#status-info", Label).update(
                "[yellow]Device offline. Waiting for wireless debugging.[/]"
            )
            event.stop()
            return
        device = getattr(dev_widget, "_device", None)
        if device is None:
            return
        target = device.serial
        self.query_one("#status-info", Label).update(
            f"[dim]Connecting to {target}...[/]"
        )
        event.stop()
        await self.connect_to_device(target, device)

    async def on_mount(self) -> None:
        if self.ip_hint:
            await self.connect_to_device(self.ip_hint)
        else:
            await self._do_scan_devices(scan_lan=True)
        self.set_interval(DISCOVERY_RETRY_DELAY, self._refresh_devices)

    def on_screen_suspend(self) -> None:
        self._scan_generation += 1

    async def _refresh_devices(self) -> None:
        if self.is_active and not self._connecting and not self._scan_lock.locked():
            await self._do_scan_devices(automatic=True)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        """Connect when a device row is clicked with the mouse."""
        device = getattr(event.button, "_device", None)
        if device is None or event.button.disabled or not event.button.is_attached:
            return
        event.stop()
        await self.connect_to_device(device.serial, device)

    async def _do_scan_devices(self, *, scan_lan: bool = False, automatic: bool = False) -> None:
        """Only startup and explicit rescans may run the legacy network probe."""
        self._scan_generation += 1
        generation = self._scan_generation

        def current() -> bool:
            return generation == self._scan_generation and self.is_active and not self._connecting

        async with self._scan_lock:
            if not current():
                return
            try:
                client = AdbClient(_adb_path())
                connected = await asyncio.to_thread(adb_devices, client)
                if not current():
                    return
                # A timed-out refresh isn't evidence that the phone went offline.
                if automatic:
                    advertised = await asyncio.to_thread(discover_mdns, client, raise_on_timeout=True)
                else:
                    advertised = await asyncio.to_thread(discover_mdns, client)
                devs = merge_discovered_devices(connected, advertised)
                found = []
                if scan_lan and not devs:
                    hosts = await asyncio.to_thread(get_local_network_prefix)
                    found = await asyncio.to_thread(discover_local, hosts)
            except (OSError, subprocess.SubprocessError) as exc:
                if current() and not automatic:
                    self._last_scan = None
                    self.query_one('#status-info', Label).update(
                        Content.styled(f'ADB scan failed: {connection_hint(exc)}', 'red')
                    )
                return
            if not current():
                return
            if scan_lan:
                self._legacy_devices = [Device(h + ':5555', 'discovered', h) for h in found]
            self._connect_addresses = {d.serial for d in connected + advertised if ':' in d.serial}
            if not automatic or any(d.serial == self._failed_host for d in connected):
                self._failed_host = None
            if self._failed_host:
                self._connect_addresses.add(self._failed_host)

            live_hosts = {d.host for d in devs}
            devs.extend(d for d in self._legacy_devices if d.host not in live_hosts)
            devs = merge_saved_devices(devs, self.app.device_aliases)
            if automatic and devs == self._last_scan:
                return

            container = self.query_one('#devices-list', Container)
            # Never repurpose a focused or clicked button for a different phone.
            rows = list(container.query(Button))
            for index, row in enumerate(rows):
                if index >= len(devs) or device_alias_key(row._device) != device_alias_key(devs[index]):
                    self._last_scan = None
                    await container.remove_children(rows[index:])
                    if not current():
                        return
                    break
            self._last_scan = devs
            self._populate_dev_list(devs, container)

    def _populate_dev_list(self, devs, container):
        """Update matching rows in place so a refresh doesn't steal keyboard focus."""
        rows = list(container.query(Button))
        for idx, dev in enumerate(devs):
            name = alias_for_device(self.app.device_aliases, dev) or dev.host
            state = {'device': 'CONNECTED', 'saved': 'SAVED · OFFLINE'}.get(dev.state, dev.state.upper())
            address = device_alias_key(dev) if dev.state == 'saved' else dev.serial
            label = Content(f'{idx + 1}. {name}  {state}  [{address}]')
            if idx < len(rows):
                row = rows[idx]
                row.label = label
                row.disabled = dev.state == 'saved'
            else:
                row = Button(label, id=f'device-{idx + 1}', classes='device-item', disabled=dev.state == 'saved')
                container.mount(row)
            row._device = dev  # type: ignore[attr-defined]
        if self._failed_host:
            return  # Passive discoveries must not hide a connection or pairing error.
        status = self.query_one("#status-info", Label)
        available = sum(dev.state != 'saved' for dev in devs)
        if available:
            status.update(f"[dim]{available} available · Press a number to connect[/]")
        elif not devs:
            status.update("[yellow]Waiting for devices. Press / to rescan.[/]")
        else:
            status.update("[yellow]Saved devices offline. Press / to rescan.[/]")

    async def connect_to_device(self, host: str, selected: Device | None = None) -> None:
        """Connect to a specific device and launch the main control screen."""
        if self._connecting or self.app.screen is not self:
            return
        self._connecting = True
        try:
            client = AdbClient(_adb_path())
            dev = await asyncio.to_thread(adb_connect, client, host)
            dev = await asyncio.to_thread(selected_transport, selected or dev, dev, client)
        except Exception as exc:
            self.show_connection_failure(host, exc)
            return
        finally:
            self._connecting = False
        if self.app.screen is not self:
            return
        self.app._device = dev
        # Named screens are cached. Each connection owns a fresh controller.
        self.app.switch_screen(MainScreen())

    def show_connection_failure(self, host: str, exc: Exception) -> None:
        self._scan_generation += 1
        self._failed_host = host
        self._connect_addresses.add(host)
        log_failure('connect', exc)
        self.query_one('#status-info', Label).update(Content.styled(connection_hint(exc), 'red'))

    def action_pair_device(self) -> None:
        if self._connecting or self.app.screen is not self:
            return
        try:
            adb = _adb_path()
        except FileNotFoundError as exc:
            self.query_one('#status-info', Label).update(Content.styled(connection_hint(exc), 'red'))
            return
        self.app.push_screen(PairScreen(adb, self._connect_addresses.copy()), self._pair_complete)

    async def _pair_complete(self, paired: bool | None) -> None:
        if paired and self.app.screen is self:
            await self._do_scan_devices()
            self.query_one('#status-info', Label).update(
                '[green]Paired. Select your device or press / to rescan.[/]'
            )

    async def action_scan_devices(self) -> None:
        """Action handler: scan network and populate device list."""
        await self._do_scan_devices(scan_lan=True)


# ── Main browser screen ───────────────────────────────────────


class MusicListItem(ListItem):
    """A selectable catalogue row retaining its normalized domain item."""

    def __init__(
        self,
        item: MusicItem,
        index: int,
        heading: str = "",
        queue_position: int | None = None,
    ) -> None:
        details = "  ·  ".join(part for part in (item.subtitle, item.duration) if part)
        title = f"{queue_position}. {item.title}" if queue_position is not None else item.title
        body = escape(title) if not details else f"{escape(title)}\n[dim]{escape(details)}[/]"
        prefix = f"[bold cyan]── {escape(heading)} ──[/]\n" if heading else ""
        super().__init__(Label(prefix + body))
        self.music_item = item
        self.browser_index = index


class BrowserPane(Vertical):
    """Reusable searchable, scrollable catalogue browser backed by BrowserState."""

    def compose(self) -> ComposeResult:
        yield Input(placeholder="Search YouTube Music", restrict=r"[^/]*", id="search-input")
        yield Label("Search YouTube Music", id="browser-title")
        yield Label("Press / to search.", id="browser-message")
        yield Horizontal(id="collection-actions")
        yield ListView(id="browser-list")

    async def render_state(self, state: BrowserState, sections: list[MusicSection]) -> None:
        self.query_one("#browser-title", Label).update(escape(state.title))
        self.query_one("#browser-message", Label).update(escape(state.message))
        collection_actions = self.query_one("#collection-actions", Horizontal)
        await collection_actions.remove_children()
        collection_actions.display = state.kind in (BrowserViewType.ALBUM, BrowserViewType.PLAYLIST)
        if collection_actions.display:
            await collection_actions.mount(
                Button("Play collection", id="collection-play"),
                Button("Add collection to queue", id="collection-add-queue"),
            )
        list_view = self.query_one("#browser-list", ListView)
        await list_view.remove_children()
        rows: list[MusicListItem] = []
        for section in sections:
            for section_index, item in enumerate(section.items):
                queue_position = section_index + 1 if state.kind is BrowserViewType.QUEUE and section.title == "Up next" else None
                rows.append(
                    MusicListItem(
                        item,
                        len(rows),
                        section.title if section_index == 0 else "",
                        queue_position,
                    )
                )
        if rows:
            await list_view.mount(*rows)
            list_view.index = state.selected_index
            if self.display and not isinstance(self.app.focused, Input):
                list_view.focus()
        elif not state.message:
            self.query_one("#browser-message", Label).update("[dim]No items to display.[/]")

    def show_message(self, message: str) -> None:
        self.query_one("#browser-message", Label).update(message)

    def show_search_input(self) -> Input:
        search = self.query_one("#search-input", Input)
        search.display = True
        search.focus()
        return search

    def hide_search_input(self) -> None:
        self.query_one("#search-input", Input).display = False


class PlayerBar(Vertical):
    """Compact persistent Android media-session display and control strip."""

    def compose(self) -> ComposeResult:
        yield Label("[dim]Loading…[/]", id="track-display")
        with Horizontal(id="player-feedback"):
            yield ProgressBar(total=100, id="track-progress", show_percentage=False, show_eta=False)
            yield Label("[dim]No active media[/]", id="playback-state")
        with Horizontal(id="controls-bar"):
            yield Button("Prev", id="btn-prev", classes="ctrl-btn")
            yield Button("Play/Pause", id="btn-play", classes="ctrl-btn")
            yield Button("Next", id="btn-next", classes="ctrl-btn")
        with Container(id="volume-section"):
            yield Label("Volume", id="vol-label")
            yield Button("−", id="btn-vol-down", classes="vol-btn", compact=True)
            yield Button("+", id="btn-vol-up", classes="vol-btn", compact=True)
        yield Label("Space  Play/Pause  ·  c  Queue  ·  ?  Help", id="status-bar")


class HelpScreen(ModalScreen):
    """Contextual keyboard help for the catalogue browser."""

    CSS = r"""
    HelpScreen {
        align: center middle;
    }
    #help-dialog {
        width: 70;
        max-width: 96%;
        max-height: 90%;
        border: round #ffae83;
        background: #171b2c;
        padding: 1 2;
        overflow-y: auto;
    }
    #help-title {
        color: #ffae83;
        text-style: bold;
        text-align: center;
        margin-bottom: 1;
    }
    .help-section {
        color: #ffae83;
        text-style: bold;
        margin-top: 1;
    }
    .help-binding {
        color: #c5cce4;
    }
    #help-close {
        color: $text-muted;
        text-align: center;
        margin-top: 1;
    }
    """

    BINDINGS = [Binding("escape", "close_help", "Close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="help-dialog"):
            yield Label("Keyboard Help", id="help-title")
            for section in ("Navigate", "Playback", "Queue", "Device"):
                yield Label(section, classes="help-section")
                for binding_section, _, _, _, keys, meaning, _ in HELP_BINDINGS:
                    if binding_section == section:
                        yield Label(f"[bold]{keys}[/]  {meaning}", classes="help-binding")
            yield Label(
                "Browsed albums and playlists have visible Play collection and "
                "Add collection to queue buttons.",
                classes="help-binding",
            )
            yield Label("Esc closes help", id="help-close")

    def action_close_help(self) -> None:
        self.app.pop_screen()


class MainScreen(MusicScreen, PlaybackController):
    """Catalogue browser with a persistent player bar sourced from Android."""

    AUTO_FOCUS = ''  # A focused navigation button would also intercept Enter.

    CSS = r"""
    MainScreen {
        layout: vertical;
        padding: 0 1;
        background: #0e101b;
        color: #f4f0e9;
    }
    #main-nav, #visual-nav { height: 1; background: #1d2132; }
    #visual-nav { background: #0e101b; }
    #wordmark { width: 1fr; height: 1; text-style: bold; padding-left: 1; }
    .nav-button { width: auto; min-width: 0; height: 1; min-height: 1; padding: 0;
                  border: none; color: #d3d9ee; background: transparent; }
    MainScreen.narrow #main-nav { layout: grid; grid-size: 3 2; grid-rows: 1; height: 2; }
    MainScreen.narrow #main-nav Button { width: 1fr; padding: 0; }
    .nav-button:hover, .nav-button:focus { background: #393f59; color: #ffffff; }
    #sources { height: auto; }
    MainScreen SyncBar, MainScreen OnlineBar { background: #131625; color: #9da9c9;
                                              text-wrap: nowrap; text-overflow: ellipsis; }
    MainScreen SyncBar:hover, MainScreen OnlineBar:hover { background: #29314e; color: #ffffff; }
    #connection-row { height: 1; align: left middle; background: #131625; padding-left: 1; }
    #dev-label { width: 1fr; color: #a4adc9; height: 1; text-wrap: nowrap; text-overflow: ellipsis; }
    #alias-input { width: 22; margin-left: 1; background: #1d2132; }
    #alias-input > .input--placeholder { color: #a4adc9; }
    MainScreen.narrow #alias-input { width: 12; }
    MainScreen.narrow #btn-save-alias { width: 6; }
    #btn-save-alias { width: 12; min-width: 0; margin-left: 1; background: #252b44; }
    #workspace { height: 1fr; padding: 1 0; }
    MainScreen.short #workspace { padding: 0; }
    RecordArt { width: 1fr; height: 1fr; background: #0e101b; }
    #up-next { width: 45%; height: 1fr; padding: 1 2; background: #171b2c; }
    MainScreen.short #up-next { padding: 0 1; }
    #up-next:hover { background: #1e2439; }
    BrowserPane { width: 1fr; height: 1fr; background: #171b2c; padding: 0 1; }
    #search-input { margin: 0; }
    #browser-title { color: #f4f0e9; text-style: bold; height: 1; }
    #browser-message { color: #a4adc9; height: 1; }
    #collection-actions { height: 3; }
    #collection-actions Button { width: auto; margin-right: 1; }
    #browser-list { height: 1fr; background: transparent; }
    MusicListItem { padding: 0 1; color: #e2e4f2; }
    MusicListItem.-highlight, #browser-list:focus MusicListItem.-highlight { background: #353d5c; }
    PlayerBar { height: 7; padding: 0 1; background: #171b2c; }
    #track-display { height: 1; width: 100%; color: #f4f0e9; text-align: center; }
    #player-feedback { height: 1; layout: horizontal; }
    #track-progress, #track-progress Bar { width: 1fr; }
    #track-progress Bar > .bar--bar, #track-progress Bar > .bar--complete { background: #434a67; }
    #playback-state { width: 34; height: 1; text-align: right; color: #a4adc9; }
    #status-bar { width: 100%; height: 1; color: #bdc5de; text-align: center; }
    #controls-bar { height: 3; }
    #volume-section { layout: horizontal; height: 1; align: center middle; }
    .ctrl-btn { width: 1fr; min-width: 0; margin: 0 1; background: #252b44; color: #dce1f6; }
    #btn-play { background: #343c5e; text-style: bold; }
    #vol-label { width: auto; color: #a4adc9; }
    .vol-btn { width: 8; min-width: 0; margin-left: 1; background: #282f49; }
    MainScreen.immersive #sources, MainScreen.immersive #main-nav, MainScreen.immersive #connection-row,
    MainScreen.immersive #controls-bar, MainScreen.immersive #volume-section { display: none; }
    MainScreen.immersive PlayerBar { height: 3; }
    """

    BINDINGS = [
        Binding(keys, action, label, priority=priority)
        for _, keys, action, label, _, _, priority in HELP_BINDINGS
    ]

    def __init__(self, *, browse_only: bool = False) -> None:
        super().__init__()
        self._browse_only = browse_only
        self._view = 'browser'
        self._before_focus = 'vinyl'
        self._has_browser = False
        self._art_candidate: MusicItem | None = None
        self._shown_second = -1
        self.navigator = BrowserNavigator(BrowserState(BrowserViewType.SEARCH, "Search YouTube Music"))
        self._search_generation = 0
        self._device: Device | None = None
        self._connection = Connection.DETACHED
        self._generation = 0
        self._reconnect_task: asyncio.Task[None] | None = None
        self._refresh_in_progress = False
        self._activating = False
        self._opening_search = False
        self.playback_queue = PlaybackQueue()
        self._reset_observation(None, None)
        self._last_track: TrackInfo | None = None
        self._queue_handoff_task: asyncio.Task[None] | None = None
        self._queue_handoff_anchor: TrackInfo | None = None
        self._queue_launch_in_progress = False
        self._request_started_at = 0.0
        self._media_monitor_task: asyncio.Task[None] | None = None

    @property
    def _device_name(self) -> str:
        device = getattr(self.app, "_device", None)
        if device is None:
            return "(none)"
        serial = str(getattr(device, "serial", "Unknown"))
        alias = alias_for_device(getattr(self.app, "device_aliases", {}), device)
        name = f"{alias} ({serial})" if alias else serial
        display_name = name if len(name) <= 60 else f"{name[:57]}…"
        return escape(display_name)

    @property
    def _device_alias(self) -> str:
        device = getattr(self.app, "_device", None)
        if device is None:
            return ""
        return alias_for_device(getattr(self.app, "device_aliases", {}), device) or ""

    def compose(self) -> ComposeResult:
        with Horizontal(id="visual-nav"):
            yield Label('◉  YTMUSIC', id='wordmark')
            yield Button('1  Horizon', id='nav-horizon', classes='nav-button', compact=True)
            yield Button('2  Vinyl', id='nav-vinyl', classes='nav-button', compact=True)
            yield Button('f  Focus', id='nav-focus', classes='nav-button', compact=True)
        with Horizontal(id="main-nav"):
            for key, title in (('home', 'Home'), ('search', 'Search'), ('library', 'Library'),
                               ('playlists', 'Playlists'), ('queue', 'Queue'), ('help', 'Help (?)')):
                yield Button(title, id=f'nav-{key}', classes='nav-button', compact=True)
        with Vertical(id='sources'):
            yield library_ui.OnlineBar()
            yield SyncBar()
        with Horizontal(id="connection-row"):
            yield Label(f"Connected: {self._device_name}", id="dev-label")
            yield Input(value=self._device_alias, placeholder="Device alias", id="alias-input", compact=True)
            yield Button("Save alias", id="btn-save-alias", compact=True)
        with Horizontal(id='workspace'):
            yield BrowserPane()
            yield RecordArt()
            yield UpNext()
        yield PlayerBar()

    async def on_mount(self) -> None:
        self._device = self.app._device
        if self._device is not None:
            self.playback_queue = await self.app.queue_for_device(self._device)
            self._connection = Connection.ONLINE
        self.query_one(BrowserPane).hide_search_input()
        self.query_one('#collection-actions').display = False
        if self._browse_only:
            self.query_one('#visual-nav').display = False
            self.query_one('#connection-row').display = False
            self.query_one('#nav-queue').display = False
            self.query_one(PlayerBar).display = False
            await self.action_open_library()
            return
        if self._device is not None:
            self._set_view('vinyl')
            self._update_queue_navigation()
        else:
            await self._render_browser()
        self._display_timer = self.set_interval(1 / 8, self._tick_display, pause=True)
        await self._do_refresh_status()
        self._poll_timer = self.set_interval(3.0, self._do_refresh_status)
        self._start_monitor()

    def on_resize(self) -> None:
        self.set_class(self.size.height < 27, 'short')
        narrow = self.size.width < 64
        self.set_class(narrow, 'narrow')
        self.query_one('#alias-input', Input).placeholder = 'Alias' if narrow else 'Device alias'
        self.query_one('#btn-save-alias', Button).label = 'Save' if narrow else 'Save alias'
        self._layout_art()
        if self._last_track:
            self._paint_track(self._last_track, self.query_one(RecordArt).clock.position(monotonic()))

    def _layout_art(self) -> None:
        art = self.query_one(RecordArt)
        browser = self._view == 'browser'
        art.display = self._device is not None and not self._browse_only and (not browser or self.size.width >= 90)
        art.styles.width = '32%' if browser else '1fr'
        self.query_one(UpNext).display = self._view == 'vinyl' and self.size.width >= 54

    def _set_view(self, view: str) -> None:
        self._view = view
        browser = view == 'browser'
        self._has_browser |= browser
        self.set_class(view == 'focus', 'immersive')
        pane = self.query_one(BrowserPane)
        if not browser:
            self.set_focus(None)
            pane.hide_search_input()
        pane.display = browser
        self.query_one('#nav-focus', Button).label = 'f  Back' if view == 'focus' else 'f  Focus'
        art = self.query_one(RecordArt)
        art.mode = 'cover' if browser else view
        self._layout_art()
        self.on_record_art_accent_changed()
        art.draw()
        if browser:
            self.query_one('#browser-list', ListView).focus()

    def on_record_art_accent_changed(self) -> None:
        accent = self.query_one(RecordArt).cover.accent
        self.query_one('#wordmark').styles.color = accent
        self.query_one('#btn-play').styles.color = accent
        self.query_one('#track-display').styles.color = accent
        self.query_one('#track-progress', ProgressBar).gradient = Gradient((0, accent), (1, '#fff0d6'))
        for mode in ('vinyl', 'horizon', 'focus'):
            button = self.query_one(f'#nav-{mode}', Button)
            button.styles.color = '#0e101b' if mode == self._view else None
            button.styles.background = accent if mode == self._view else None
        upcoming = self.query_one(UpNext)
        upcoming.accent = accent
        upcoming.paint()

    async def on_up_next_open(self) -> None:
        await self.action_open_queue()

    async def action_open_vinyl(self) -> None:
        self._set_view('vinyl')

    async def action_open_horizon(self) -> None:
        self._set_view('horizon')

    async def action_toggle_focus(self) -> None:
        if self._view == 'focus':
            self._set_view(self._before_focus)
        else:
            self._before_focus = self._view
            self._set_view('focus')

    def _tick_display(self) -> None:
        if self.app.screen is self and self._online() and self._last_track:
            now = monotonic()
            art = self.query_one(RecordArt)
            art.tick(now)
            position = art.clock.position(now)
            if self._last_track.duration_s and int(position) != self._shown_second:
                self._paint_track(self._last_track, position)

    def _paint_track(self, track: TrackInfo, position: float) -> None:
        self._shown_second = int(position)
        time_text = f"  {_fmt_time(position)} / {track.duration_str}" if track.duration_s else ""
        # Always reserve space for the clock, even with wide glyphs and long credits.
        width = max(0, self.size.width - 6 - len(time_text))
        title = Content.styled(track.title, 'bold')
        artist = Content.styled(track.artist, '#c5cce4')
        artist = artist.truncate(max(width // 3, width - title.cell_length), ellipsis=True)
        title = title.truncate(width - artist.cell_length, ellipsis=True)
        self.query_one("#track-display", Label).update(
            title + '  ' + artist + Content.styled(time_text, '#d9dff4')
        )
        progress = position / track.duration_s if track.duration_s else 0.0
        self.query_one("#track-progress", ProgressBar).update(progress=progress * 100)

    def _online(self) -> bool:
        return self._connection is Connection.ONLINE and self._device is self.app._device

    def _current(self, generation: int) -> bool:
        return generation == self._generation and self._online()

    def _detach(self) -> None:
        self._connection = Connection.DETACHED
        self._generation += 1
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        self._last_track = None
        if hasattr(self, "_poll_timer"):
            self._poll_timer.stop()
            self._display_timer.stop()
        for task in (self._media_monitor_task, self._reconnect_task):
            if task is not None and not task.cancelling():
                task.cancel()

    async def on_unmount(self) -> None:
        self._detach()
        pending = [task for task in (self._media_monitor_task, self._reconnect_task) if task]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _start_monitor(self) -> None:
        if self._online() and self._device is not None:
            self._media_monitor_task = asyncio.create_task(self._monitor_media_session(self._device))

    async def _monitor_media_session(self, device: Device) -> None:
        """Poll independently; a missing tag or EOF need not mean ADB is down."""
        async def refresh() -> bool:
            while self._refresh_in_progress:
                await asyncio.sleep(0.01)
            if self._online() and self._device is device:
                await self._do_refresh_status()
            return self._online() and self._device is device

        delay = MONITOR_RETRY_DELAY
        while self._online() and self._device is device:
            try:
                await monitor_once(_adb_path(), device.serial,
                                   YTMUSIC_MEDIA_SESSION_TAG, refresh)
            except (OSError, ValueError) as exc:
                log_failure("monitor", exc)
            if not self._online() or self._device is not device:
                return
            await asyncio.sleep(delay)
            delay = min(60.0, delay * 2)

    async def _connection_lost(self, exc: Exception) -> None:
        log_failure('connection lost', exc)
        self._generation += 1
        self._connection = Connection.RECONNECTING
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        self._last_track = None
        self._art_candidate = None
        self.query_one(RecordArt).observe(None)
        self._display_timer.pause()
        monitor = self._media_monitor_task
        if monitor is not None and monitor is not asyncio.current_task():
            monitor.cancel()
        self.query_one("#dev-label", Label).update(f"Reconnecting: {self._device_name}")
        self.query_one("#track-display", Label).update("[red]Connection error[/]")
        self.query_one("#track-progress", ProgressBar).update(progress=0.0)
        self._show_playback_state("[red]Connection error[/]")
        if authentication_failed(exc):
            self._needs_pairing()
        else:
            self._show_status(Content.styled(f"Error: adb: {exc}", "red"))
            self._reconnect_task = asyncio.create_task(self._reconnect(RECONNECT_DELAYS))
        await self._refresh_queue_view_if_open()

    def _needs_pairing(self) -> None:
        self._connection = Connection.OFFLINE
        self.query_one('#dev-label', Label).update(f'Offline: {self._device_name} · d devices')
        self._show_status('[red]ADB authentication failed. Press d then p to pair.[/]')

    async def _reconnect(self, delays: tuple[float, ...]) -> None:
        previous = self._device
        if previous is None:
            return
        self._connection = Connection.RECONNECTING
        for delay in delays:
            await asyncio.sleep(delay)
            if self._connection is not Connection.RECONNECTING or self.app._device is not previous:
                return
            try:
                client = AdbClient(_adb_path())
                device, raw = await asyncio.to_thread(recover_transport, client, previous)
            except (OSError, subprocess.SubprocessError, LookupError) as exc:
                log_failure("reconnect", exc)
                if self._connection is not Connection.RECONNECTING or self.app._device is not previous:
                    return
                if authentication_failed(exc):
                    self._needs_pairing()
                    return
                continue
            if self._connection is not Connection.RECONNECTING or self.app._device is not previous:
                return
            self._device = self.app._device = device
            self._connection = Connection.ONLINE
            self.query_one("#dev-label", Label).update(f"Connected: {self._device_name}")
            self._show_status("[dim]Reconnected. Queue idle; press n to continue.[/]")
            await self._observe(raw)
            self._start_monitor()
            return
        self._connection = Connection.OFFLINE
        self.query_one("#dev-label", Label).update(f"Offline: {self._device_name} · r retry · d devices")

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if isinstance(self.app.focused, Input) and action not in {"go_back", "show_help", "app.quit"}:
            return None
        if self._browse_only and action in {"open_queue", "send_prev_track", "send_next_track",
                "play_pause_cmd", "send_vol_up", "send_vol_down", "refresh_status"}:
            return None
        if (self._browse_only or not self._device) and action in {'open_vinyl', 'open_horizon', 'toggle_focus'}:
            return None
        if self._view != 'browser' and action in {
                'activate_selected', 'move_up', 'move_down', 'add_selected_to_queue',
                'remove_selected_from_queue', 'move_queue_item_up', 'move_queue_item_down'}:
            return None
        return True

    def _sections_for_current_state(self) -> list[MusicSection]:
        metadata = self.navigator.current_state.metadata
        if isinstance(metadata, list) and all(isinstance(section, MusicSection) for section in metadata):
            return metadata
        if self.navigator.current_state.kind is BrowserViewType.SEARCH:
            return group_search_results(self.navigator.current_state.items)
        if self.navigator.current_state.kind is BrowserViewType.QUEUE:
            return [MusicSection("Up next", self.navigator.current_state.items)]
        return [MusicSection("Tracks", self.navigator.current_state.items)]

    async def _render_browser(self, *, reveal: bool = True) -> None:
        if reveal:
            self._set_view('browser')
        self._update_queue_navigation()
        await self.query_one(BrowserPane).render_state(
            self.navigator.current_state,
            self._sections_for_current_state(),
        )

    def _update_queue_navigation(self) -> None:
        pending_count = len(self.playback_queue.items)
        label = f"Queue ({pending_count})" if pending_count else "Queue"
        self.query_one("#nav-queue", Button).label = label
        upcoming = self.query_one(UpNext)
        upcoming.items = self.playback_queue.items
        upcoming.paint()

    def _show_status(self, message: str | Content) -> None:
        self.query_one("#status-bar", Label).update(message)

    def _show_playback_state(self, message: str) -> None:
        self.query_one("#playback-state", Label).update(message)

    def _client_for_device(self) -> AdbClient:
        if self._device is None or not self._online():
            raise ConnectionError("No connected device")
        client = AdbClient(_adb_path())
        client.device_serial = self._device.serial
        return client

    async def _do_refresh_status(self, *, report_observed_state: bool = False) -> None:
        if self._refresh_in_progress or not self._online() or self._queue_launch_in_progress:
            return
        generation = self._generation
        self._refresh_in_progress = True
        try:
            client = self._client_for_device()
            # Sample Android's elapsed clock in the same round trip as the
            # position. Missing /proc access must not mask a failed dumpsys.
            command = ["shell", "dumpsys", "media_session", "&&",
                       r'{ printf "\nYTMUSIC_CONNECT_UPTIME="; cat /proc/uptime 2>/dev/null || :; }']
            try:
                raw = await asyncio.to_thread(client.run, command)
            except subprocess.TimeoutExpired:
                # One slow status read need not mean the player disconnected.
                # Keep the deadline suspended until the same transport confirms
                # the same playback anchor. Never retry a launch or a media key.
                previous = self._last_track
                if not self._current(generation) or previous is None or not self._can_recheck_playback(previous):
                    raise
                raw = await asyncio.to_thread(client.run, command)
                if not self._current(generation):
                    return
                if _parse_media_session(raw, title_hint=previous.title) != previous:
                    self._reset_queue_tracking()
                    report_observed_state = False
                    self._show_status("[yellow]Playback changed during timeout. Press n to continue the queue.[/]")
                    await self._refresh_queue_view_if_open()
        except Exception as exc:
            if self._current(generation):
                await self._connection_lost(exc)
            return
        finally:
            self._refresh_in_progress = False
        if self._current(generation):
            await self._observe(raw, report_observed_state=report_observed_state)

    def _show_pending_request(self) -> None:
        elapsed = asyncio.get_running_loop().time() - self._request_started_at
        if self.playback_queue.requested is not None and elapsed >= QUEUE_CONFIRM_WARNING_S:
            self._show_status('[yellow]Playback not confirmed. Open YouTube Music; n to retry this track.[/]')
        else:
            self._show_status('[dim]Playback requested — awaiting Android state.[/]')

    async def _observe(self, raw: str, *, report_observed_state: bool = False) -> None:
        title_hint = self._playback_request_expected_title or self._active_queue_observed_title
        track = _parse_media_session(raw, title_hint=title_hint)
        head = self.playback_queue.peek()
        if (self.playback_queue.native_id and head and ',' in head.title and track
                and not self._playback_request_pending and _normalized_title(track.title) != title_hint):
            track = _parse_media_session(raw, title_hint=head.title)
        self._last_track = track
        art = self.query_one(RecordArt)
        art.observe(track)
        if art.moving:
            self._display_timer.resume()
        else:
            self._display_timer.pause()
        if self._playback_request_pending and self.playback_queue.requested is not None:
            self._show_pending_request()
        if track is None:
            self.query_one("#track-display", Label).update("[dim]No active media[/]")
            self.query_one("#track-progress", ProgressBar).update(progress=0.0)
            self._show_playback_state("[dim]No active media[/]")
            await self._advance_queue_after_track_update(None)
            return
        self._paint_track(track, art.clock.position(monotonic()))
        if track.has_playback_state:
            state = track.state.value
            color = "#86e5c4" if track.is_playing else "#f6ce8c"
            self._show_playback_state(f"[{color}]{state} — reported by Android[/]")
            if self._playback_request_pending:
                if (
                    actionable(track)
                    and self._playback_request_expected_title == _normalized_title(track.title)
                ):
                    if self._art_candidate:
                        art.confirm(self._art_candidate)
                        self._art_candidate = None
                    self._clear_playback_request()
                    self._show_status("[green]Playing confirmed by Android.[/]")
                    if self.playback_queue.requested is not None:
                        self.playback_queue.requested = None
                        if not await self._save_confirmed_queue():
                            return
                elif self.playback_queue.requested is None:
                    self._show_status("[dim]Playback requested — awaiting Android state.[/]")
            elif not self._playback_request_pending and report_observed_state:
                self._show_status(f"[dim]Android media status refreshed: {state}.[/]")
        else:
            self._show_playback_state("[yellow]Playback state unavailable[/]")
        await self._advance_queue_after_track_update(track)

    async def action_open_search(self) -> None:
        self._set_view('browser')
        self._opening_search = True
        self.query_one(BrowserPane).show_search_input()

    async def action_show_help(self) -> None:
        """Open keyboard help without replacing the active browser state."""
        await self.app.push_screen(HelpScreen())

    async def action_open_home(self) -> None:
        """Load public Home sections without making authentication mandatory."""
        self._set_view('browser')
        pane = self.query_one(BrowserPane)
        pane.show_message("[dim]Loading Home…[/]")
        self._show_status("[dim]Loading Home…[/]")
        try:
            sections = await self.app.ytmusic_service.home()
        except YTMusicError as exc:
            message = f"Error: YouTube Music Home: {exc}"
            pane.show_message(f"[red]{message}[/]")
            self._show_status(f"[red]{message}[/]")
            return
        except Exception as exc:
            message = f"Error: YouTube Music Home: {exc}"
            pane.show_message(f"[red]{message}[/]")
            self._show_status(f"[red]{message}[/]")
            return
        items = [item for section in sections for item in section.items]
        self.navigator = BrowserNavigator(
            BrowserState(BrowserViewType.HOME, "Home", items, metadata=sections)
        )
        await self._render_browser()
        self._show_status(f"[dim]Home loaded: {len(sections)} section(s).[/]")

    async def _load_saved_albums(self, state: BrowserState) -> None:
        """Only a user opening the account row triggers a private library request."""
        try:
            state.items = await self.app.ytmusic_service.library_albums()
            state.message = '' if state.items else 'No saved albums returned by YouTube Music.'
        except YTMusicOAuthRequestRejected:
            state.message = 'YouTube rejected account access. Esc: return to your library.'
        except YTMusicAuthenticationRequired:
            state.message = 'Sign-in required. Configure account access and run ytmusic-connect yt-auth.'
        except Exception as exc:
            log_failure('saved albums', exc)
            state.message = 'Saved albums unavailable. Press Esc and reopen to retry.'
        if self.is_mounted and self.navigator.current_state is state:
            await self._render_browser(reveal=False)

    def _takeout_notice(self) -> str:
        library = self.app.takeout_library
        if not library.available:
            return 'No Takeout snapshot. Press s or run ytmusic-connect import-takeout <zip-or-folder>.'
        if not getattr(library, "compatible", True):
            return 'Takeout snapshot is outdated. Press s or run ytmusic-connect import-takeout.'
        return ''

    async def action_open_library(self, *, reveal: bool = True) -> None:
        """Show the last published library immediately; never wait for the network."""
        snapshot = self.app.online_snapshot
        if snapshot:
            ready = not await asyncio.to_thread(self._takeout_notice)
            self.navigator = BrowserNavigator(library_ui.view(snapshot, 'root', takeout=ready))
            await self._render_browser(reveal=reveal)
            return
        notice = await asyncio.to_thread(self._takeout_notice)
        sections = [] if notice else list(await asyncio.to_thread(self.app.takeout_library.root_sections))
        saved = MusicItem(MusicItemType.COLLECTION, 'Saved albums', 'From your YouTube Music account',
                          source='account', local_id='saved-albums')
        sections.insert(1, MusicSection('YouTube Music · Online', [saved]))
        items = [item for section in sections for item in section.items]
        self.navigator = BrowserNavigator(
            BrowserState(BrowserViewType.LIBRARY, "My Library", items, metadata=sections, message=notice,
                         library_key='root')
        )
        await self._render_browser(reveal=reveal)

    async def action_open_playlists(self) -> None:
        """Use the same cache as the Library shortcut."""
        if self.app.online_snapshot:
            self.navigator = BrowserNavigator(library_ui.view(self.app.online_snapshot, 'playlists'))
            await self._render_browser()
            return
        notice = await asyncio.to_thread(self._takeout_notice)
        items = [] if notice else await asyncio.to_thread(self.app.takeout_library.playlists)
        sections = [MusicSection("Playlists", items)]
        self.navigator = BrowserNavigator(
            BrowserState(BrowserViewType.LIBRARY, "My Playlists", items, metadata=sections, message=notice,
                         library_key='playlists')
        )
        await self._render_browser()

    async def refresh_library_view(self) -> None:
        if not self.is_mounted or self.app.screen is not self or isinstance(self.app.focused, Input):
            return
        snapshot = self.app.online_snapshot
        if not snapshot:
            return
        ready = not await asyncio.to_thread(self._takeout_notice)
        if self.app.screen is not self or isinstance(self.app.focused, Input):
            return
        nav = self.navigator
        nav.history = [library_ui.refreshed(s, snapshot, ready) for s in nav.history]
        updated = library_ui.refreshed(nav.current_state, snapshot, ready)
        if updated != nav.current_state:
            nav.replace(updated)
            await self._render_browser(reveal=False)

    def _queue_state(self) -> BrowserState:
        """Build a queue view that includes both the active and pending tracks."""
        active_items = [self._active_queued_item] if self._active_queued_item is not None else []
        pending_items = list(self.playback_queue.items)
        sections = []
        if active_items:
            label = "Requested" if self._playback_request_pending else "Now playing"
            sections.append(MusicSection(label, active_items))
        if pending_items:
            sections.append(MusicSection("Up next", pending_items))
        return BrowserState(
            BrowserViewType.QUEUE,
            "Queue",
            active_items + pending_items,
            metadata=sections,
        )

    async def action_open_queue(self) -> None:
        """Render the local app-managed queue without touching Android playback."""
        state = self._queue_state()
        if not self._has_browser or self.navigator.current_state.kind is BrowserViewType.QUEUE:
            self.navigator.replace(state)
        else:
            self.navigator.open_child(state)
        await self._render_browser()
        if not state.items:
            self.query_one(BrowserPane).show_message(
                "[dim]This local queue is empty. Select a song or video and press a.[/]"
            )

    async def _refresh_queue_view_if_open(self) -> None:
        self._update_queue_navigation()
        previous = self.navigator.current_state
        if previous.kind is BrowserViewType.QUEUE:
            state = self._queue_state()
            state.selected_index = min(previous.selected_index, max(0, len(state.items) - 1))
            if previous != state:
                self.navigator.replace(state)
                await self._render_browser(reveal=False)

    async def _append_pending(self, items: list[MusicItem]) -> None:
        if not self.playback_queue.items and self._active_queued_item is None:
            track = self._last_track
            self._queue_waiting_for_track_title = (
                _normalized_title(track.title)
                if track is not None and actionable(track) and not self._playback_request_pending
                else None
            )
        for item in items:
            self.playback_queue.enqueue(item)
        self._update_queue_navigation()
        await self.app.save_queue(self._device)

    async def action_add_selected_to_queue(self) -> None:
        if self._browse_only:
            self.notify('Press d to connect a device first.')
            return
        if self._queue_launch_in_progress:
            return
        item = self.navigator.current_state.selected_item
        if (
            item is None
            or item.type not in (MusicItemType.SONG, MusicItemType.VIDEO)
            or not is_youtube_video_id(item.video_id)
        ):
            self.query_one(BrowserPane).show_message("[yellow]Only playable songs and videos can be queued.[/]")
            return
        await self._append_pending([item])
        self.query_one(BrowserPane).show_message(
            f"[dim]Added to queue ({len(self.playback_queue.items)}): {escape(item.title)}[/]"
        )

    def _playable_collection_items(self, items: list[MusicItem]) -> tuple[list[MusicItem], int]:
        """Return collection tracks that can launch, plus unavailable or malformed rows."""
        playable = [
            item
            for item in items
            if item.type in (MusicItemType.SONG, MusicItemType.VIDEO) and is_youtube_video_id(item.video_id)
        ]
        return playable, len(items) - len(playable)

    async def action_add_collection_to_queue(self) -> None:
        """Append every playable track from the browsed collection to the local queue."""
        if self._browse_only:
            self.notify('Press d to connect a device first.')
            return
        if self._queue_launch_in_progress:
            return
        state = self.navigator.current_state
        if state.kind not in (BrowserViewType.ALBUM, BrowserViewType.PLAYLIST):
            return
        playable, unavailable_count = self._playable_collection_items(state.items)
        if not playable:
            self.query_one(BrowserPane).show_message(
                "[yellow]Warning: This collection has no playable tracks.[/]"
            )
            return
        await self._append_pending(playable)
        skipped = f"; skipped {unavailable_count} unavailable" if unavailable_count else ""
        self.query_one(BrowserPane).show_message(
            f"[dim]Added {len(playable)} tracks to queue{skipped}.[/]"
        )

    async def action_remove_selected_from_queue(self) -> None:
        if self._queue_launch_in_progress:
            return
        state = self.navigator.current_state
        if state.kind is not BrowserViewType.QUEUE:
            return
        active_offset = 1 if self._active_queued_item is not None else 0
        if active_offset and state.selected_index == 0:
            self.query_one(BrowserPane).show_message("[yellow]The currently playing track cannot be removed.[/]")
            return
        removed = self.playback_queue.remove(state.selected_index - active_offset)
        if removed is None:
            return
        self._update_queue_navigation()
        await self.app.save_queue(self._device)
        self.navigator.replace(self._queue_state())
        await self._render_browser()
        self.query_one(BrowserPane).show_message(f"[dim]Removed from queue: {escape(removed.title)}[/]")

    async def action_move_queue_item_up(self) -> None:
        """Move the selected pending queue item one position earlier."""
        await self._move_selected_queue_item(-1)

    async def action_move_queue_item_down(self) -> None:
        """Move the selected pending queue item one position later."""
        await self._move_selected_queue_item(1)

    async def _move_selected_queue_item(self, direction: int) -> None:
        """Reorder only a pending item, never the separate active queue entry."""
        if self._queue_launch_in_progress:
            return
        state = self.navigator.current_state
        if state.kind is not BrowserViewType.QUEUE:
            return
        active_offset = 1 if self._active_queued_item is not None else 0
        if active_offset and state.selected_index == 0:
            self.query_one(BrowserPane).show_message(
                "[yellow]The currently playing track cannot be moved.[/]"
            )
            return
        pending_index = state.selected_index - active_offset
        pending_count = len(self.playback_queue.items)
        if not 0 <= pending_index < pending_count:
            return
        target_index = pending_index + direction
        if target_index < 0:
            self.query_one(BrowserPane).show_message("[yellow]Already first in Up next[/]")
            return
        if target_index >= pending_count:
            self.query_one(BrowserPane).show_message("[yellow]Already last in Up next[/]")
            return
        if not self.playback_queue.move(pending_index, target_index):
            return
        await self.app.save_queue(self._device)
        moved_state = self._queue_state()
        moved_state.selected_index = target_index + active_offset
        self.navigator.replace(moved_state)
        await self._render_browser()
        self.navigator.current_state.selected_index = target_index + active_offset
        self.query_one("#browser-list", ListView).index = target_index + active_offset

    async def _start_album_playback(
        self,
        title: str,
        collection_tracks: list[MusicItem],
        *,
        show_queue: bool = False,
        playlist_index: int | None = None,
    ) -> bool:
        """Launch a collection opener and prepend its remaining tracks to the local queue."""
        if getattr(self.app, "_device", None) is None:
            self.query_one(BrowserPane).show_message("[red]Error: No device connected.[/]")
            self._show_status("[red]Error: No device connected.[/]")
            return False
        state = self.navigator.current_state
        native_id = None
        if state.kind is BrowserViewType.PLAYLIST and state.items is collection_tracks:
            key = state.library_key or ''
            candidate = key.removeprefix('playlist:') if key.startswith('playlist:') else state.playlist_id
            # A radio, previous snapshot or repeated video cannot unambiguously
            # identify the selected occurrence in a YouTube playlist link.
            if (is_youtube_playlist_id(candidate) and not key.startswith('previous:')
                    and len({row.video_id for row in collection_tracks}) == len(collection_tracks)
                    and all(is_youtube_video_id(row.video_id) for row in collection_tracks)):
                native_id = candidate
        playlist = collection_tracks if playlist_index is not None or native_id else None
        if playlist_index is not None:
            collection_tracks = collection_tracks[playlist_index:]
        tracks, unavailable_count = self._playable_collection_items(collection_tracks)
        if not tracks:
            self.query_one(BrowserPane).show_message(
                "[yellow]Warning: This collection has no playable tracks.[/]"
            )
            self._show_status("[yellow]Warning: This collection has no playable tracks.[/]")
            return False
        first, *remaining_tracks = tracks
        assert first.video_id is not None
        if not await self._request_playback(first, collection=remaining_tracks, playlist=playlist, native_id=native_id):
            return False
        skipped = f"; skipped {unavailable_count} unavailable" if unavailable_count else ""
        message = f"[dim]Requested collection playback: {escape(title)} ({len(tracks)} tracks{skipped}).[/]"
        self.query_one(BrowserPane).show_message(message)
        if show_queue:
            await self.action_open_queue()
            self.query_one(BrowserPane).show_message(message)
        return True

    async def action_play_collection(self) -> None:
        """Launch the first browsed collection track and show its local queue."""
        if self._browse_only:
            self.notify('Press d to connect a device first.')
            return
        state = self.navigator.current_state
        if state.kind not in (BrowserViewType.ALBUM, BrowserViewType.PLAYLIST):
            return
        await self._start_album_playback(state.title, state.items, show_queue=True)

    async def _activate_takeout_item(self, item: MusicItem) -> bool:
        """Open or play an item backed by the static local Takeout snapshot."""
        library = self.app.takeout_library
        if item.type is MusicItemType.COLLECTION:
            collection_loaders = {
                "songs": ("Songs", library.songs),
                "albums": ("Album groups", library.albums),
                "artists": ("Artists", library.artists),
                "playlists": ("My Playlists", library.playlists),
            }
            collection = collection_loaders.get(item.local_id or "")
            if collection is None:
                self.query_one(BrowserPane).show_message("[yellow]Unknown Takeout collection.[/]")
                return True
            title, loader = collection
            entries = await asyncio.to_thread(loader)
            self.navigator.open_child(BrowserState(BrowserViewType.LIBRARY, title, entries))
            await self._render_browser()
            return True
        if item.type is MusicItemType.ALBUM and item.local_id:
            tracks = await asyncio.to_thread(library.album_tracks, item.local_id)
            self.navigator.open_child(BrowserState(BrowserViewType.ALBUM, item.title, tracks))
            await self._render_browser()
            return True
        if item.type is MusicItemType.ARTIST and item.local_id:
            tracks = await asyncio.to_thread(library.artist_tracks, item.local_id)
            self.navigator.open_child(BrowserState(BrowserViewType.ARTIST, item.title, tracks))
            await self._render_browser()
            return True
        if item.type is MusicItemType.PLAYLIST and item.local_id:
            tracks = await asyncio.to_thread(library.playlist_tracks, item.local_id)
            self.navigator.open_child(BrowserState(BrowserViewType.PLAYLIST, item.title, tracks,
                                                   playlist_id=item.local_id))
            await self._render_browser()
            return True
        return False

    def on_input_changed(self, event: Input.Changed) -> None:
        """Discard the shortcut key only when it opened the search field."""
        if self._opening_search and event.input.id == "search-input":
            self._opening_search = False
            if event.value.startswith("/"):
                event.input.value = event.value[1:]

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "search-input":
            self.query_one(BrowserPane).hide_search_input()
            await self._run_search(event.value)
        elif event.input.id == "alias-input":
            await self.action_save_device_alias()

    async def _run_search(self, query: str) -> None:
        self._search_generation += 1
        generation = self._search_generation
        pane = self.query_one(BrowserPane)
        pane.show_message("[dim]Searching…[/]")
        self._show_status("[dim]Searching YouTube Music…[/]")
        try:
            items = await self.app.ytmusic_service.search(query)
        except YTMusicError as exc:
            if generation == self._search_generation:
                message = f"Error: YouTube Music: {exc}"
                pane.show_message(f"[red]{message}[/]")
                self._show_status(f"[red]{message}[/]")
            return
        except Exception as exc:
            if generation == self._search_generation:
                message = f"Error: YouTube Music: {exc}"
                pane.show_message(f"[red]{message}[/]")
                self._show_status(f"[red]{message}[/]")
            return
        if generation != self._search_generation:
            return
        self.navigator.replace(BrowserState(BrowserViewType.SEARCH, f"Search: {query}", items))
        await self._render_browser()
        self._show_status(f"[dim]Search complete: {len(items)} result(s).[/]")

    async def action_move_down(self) -> None:
        self.navigator.current_state.move_selection(1)
        self.query_one("#browser-list", ListView).index = self.navigator.current_state.selected_index

    async def action_move_up(self) -> None:
        self.navigator.current_state.move_selection(-1)
        self.query_one("#browser-list", ListView).index = self.navigator.current_state.selected_index

    async def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if isinstance(event.item, MusicListItem):
            self.navigator.current_state.selected_index = event.item.browser_index

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, MusicListItem):
            self.navigator.current_state.selected_index = event.item.browser_index
            await self._activate_item(event.item.music_item)

    async def action_activate_selected(self) -> None:
        item = self.navigator.current_state.selected_item
        if item is not None:
            await self._activate_item(item)

    async def _activate_item(self, item: MusicItem) -> None:
        if self._activating:
            return
        self._activating = True
        try:
            if item.source == 'online' and item.type not in (MusicItemType.SONG, MusicItemType.VIDEO):
                if item.local_id == 'takeout':
                    sections = await asyncio.to_thread(self.app.takeout_library.root_sections)
                    state = BrowserState(BrowserViewType.LIBRARY, 'Google Takeout',
                                         [i for s in sections for i in s.items], metadata=sections)
                elif item.local_id and self.app.online_snapshot:
                    state = library_ui.view(self.app.online_snapshot, item.local_id, title=item.title)
                else:
                    return
                self.navigator.open_child(state)
                await self._render_browser()
                return
            if item.source == 'account' and item.local_id == 'saved-albums':
                state = BrowserState(BrowserViewType.LIBRARY, item.title, message='Loading saved albums…')
                self.navigator.open_child(state)
                await self._render_browser()
                self.run_worker(self._load_saved_albums(state), group='saved-albums', exclusive=True)
                return
            if item.source == TakeoutLibrary.source and await self._activate_takeout_item(item):
                return
            if item.type in (MusicItemType.SONG, MusicItemType.VIDEO):
                if self._browse_only:
                    self.notify('Press d to connect a device first.')
                    return
                if not is_youtube_video_id(item.video_id):
                    self._show_status("[red]This item has no playable video ID.[/]")
                    return
                if getattr(self.app, "_device", None) is None:
                    self._show_status("[red]Error: No device connected.[/]")
                    return
                state = self.navigator.current_state
                # The synced Songs, Likes and Uploads lists also use the playlist
                # layout, but selecting a song there must not enqueue the library.
                if state.kind is BrowserViewType.PLAYLIST and (
                    state.library_key is None or state.library_key.removeprefix('previous:').startswith('playlist:')
                ):
                    if state.selected_item is item:
                        await self._start_album_playback(state.title, state.items, playlist_index=state.selected_index)
                else:
                    await self._request_playback(item)
                return
            if item.type is MusicItemType.ALBUM and item.browse_id:
                tracks = await self.app.ytmusic_service.album(item.browse_id)
                self.navigator.open_child(BrowserState(BrowserViewType.ALBUM, item.title, tracks))
                await self._render_browser()
                return
            if item.type is MusicItemType.ARTIST and item.browse_id:
                sections = await self.app.ytmusic_service.artist(item.browse_id)
                tracks = [track for section in sections for track in section.items]
                self.navigator.open_child(BrowserState(BrowserViewType.ARTIST, item.title, tracks, metadata=sections))
                await self._render_browser()
                return
            if item.type is MusicItemType.PLAYLIST and (item.playlist_id or item.browse_id):
                tracks = await self.app.ytmusic_service.playlist(item.playlist_id or item.browse_id or "")
                self.navigator.open_child(BrowserState(BrowserViewType.PLAYLIST, item.title, tracks,
                                                       playlist_id=item.playlist_id))
                await self._render_browser()
                return
            self._show_status("[yellow]Warning: This result is not yet supported.[/]")
        except YTMusicError as exc:
            self._show_status(f"[red]Error: YouTube Music: {exc}[/]")
        except Exception as exc:
            self._show_status(
                Content.styled(f"Error: Unable to open item: {exc}", "red")
            )
        finally:
            self._activating = False

    async def action_go_back(self) -> None:
        pane = self.query_one(BrowserPane)
        search = self.query_one("#search-input", Input)
        if self.query_one('#alias-input', Input).has_focus:
            self.set_focus(None)
            return
        if self._view == 'focus':
            await self.action_toggle_focus()
            return
        if self._view != 'browser':
            self._set_view('browser' if self._has_browser else 'vinyl')
            return
        if search.has_focus:
            pane.hide_search_input()
            self.query_one("#browser-list", ListView).focus()
            return
        if self.navigator.back():
            await self._render_browser()
        elif self._browse_only:
            await self.action_show_device_selector()
        elif self._device:
            self._set_view('vinyl')

    def _reset_queue_tracking(self, item: MusicItem | None = None) -> None:
        self._cancel_queue_handoff()
        self._reset_observation(item, self._last_track)

    async def _save_confirmed_queue(self) -> bool:
        """Keep the launch guard through persistence and the queue view update."""
        self._queue_launch_in_progress = True
        generation = self._generation
        try:
            self._update_queue_navigation()
            await self.app.save_queue(self._device)
            if self._current(generation):
                await self._refresh_queue_view_if_open()
            return self._current(generation)
        finally:
            self._queue_launch_in_progress = False

    async def _request_playback(
        self, item: MusicItem, *, dequeue: bool = False, collection: list[MusicItem] | None = None,
        playlist: list[MusicItem] | None = None, native_id: str | None = None,
    ) -> bool:
        """One writer for all intents. Only commit queue edits on a current receipt."""
        if self._queue_launch_in_progress or not self._online():
            return False
        assert item.video_id is not None
        self._queue_launch_in_progress = True
        self._generation += 1
        generation = self._generation
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        self._show_status("[dim]Opening YouTube Music…[/]")
        try:
            options = {'playlist_id': native_id} if native_id else {}
            await asyncio.to_thread(media_open_youtube_music_track, self._client_for_device(), item.video_id, **options)
        except Exception as exc:
            if self._current(generation):
                if isinstance(exc, (MediaError, OSError, subprocess.SubprocessError)):
                    await self._connection_lost(exc)
                    if authentication_failed(exc):
                        return False
                prefix = "adb" if dequeue or collection is not None else "Unable to open item"
                self._show_status(Content.styled(f"Error: {prefix}: {exc}", "red"))
            return False
        else:
            if not self._current(generation):
                return False
            if dequeue:
                self.playback_queue.dequeue()
            if collection is not None:
                self.playback_queue.prepend_collection(collection, playlist, native_id=native_id)
            if dequeue or collection is not None:
                self._reset_queue_tracking(item)
                self.playback_queue.requested = item
            self._update_queue_navigation()
            if dequeue or collection is not None:
                await self.app.save_queue(self._device)
                if not self._current(generation):
                    return False
            self._set_playback_request(item)
            self._art_candidate = item
            self._request_started_at = asyncio.get_running_loop().time()
            self._show_pending_request()
            await self._refresh_queue_view_if_open()
            if not self._current(generation):
                return False
        finally:
            self._queue_launch_in_progress = False
        await self._do_refresh_status()
        return self._current(generation)

    async def _play_next_queued_track(self) -> bool:
        """An explicit retry must never skip an unconfirmed request."""
        if self._queue_launch_in_progress or not self._online():
            return False
        item = self.playback_queue.requested or self.playback_queue.peek()
        if item is None:
            return False
        if not is_youtube_video_id(item.video_id):
            message = "[red]Error: Queued item has no playable video ID.[/]"
            self.query_one(BrowserPane).show_message(message)
            self._show_status(message)
            return False
        return await self._request_playback(item, dequeue=True, native_id=self.playback_queue.native_id)

    def _cancel_queue_handoff(self) -> None:
        task = self._queue_handoff_task
        self._queue_handoff_task = None
        self._queue_handoff_anchor = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _schedule_queue_handoff(self, track: TrackInfo) -> None:
        """Launch the local successor before YouTube Music's native autoplay."""
        active_item = self._active_queued_item
        if (
            active_item is None
            or not self._online()
            or not track.has_playback_state
            or not self._active_queue_track_seen
            or self.playback_queue.peek() is None
            or self.playback_queue.native_id is not None
            or not track.is_playing
        ):
            return
        duration_s = track.duration_s or _duration_seconds(active_item.duration)
        remaining_s = track.remaining_seconds(duration_s)
        if remaining_s is None:
            return
        confirmed_at = self._active_queue_confirmed_at
        confirmed_elapsed_s = (
            asyncio.get_running_loop().time() - confirmed_at
            if confirmed_at is not None
            else 0.0
        )
        minimum_delay_s = max(0.0, QUEUE_MIN_CONFIRMED_PLAY_S - confirmed_elapsed_s)
        lead_s = QUEUE_HANDOFF_LEAD_S
        if not track.duration_s and track.updated_ms is not None and track.sampled_uptime_s is not None:
            # Whole-second listings can run long relative to native autoplay.
            # Allow for rounding and launch latency, but limit the lead on short clips.
            lead_s = max(lead_s, min(QUEUE_CATALOGUE_LEAD_S, duration_s * 0.01))
        delay_s = max(minimum_delay_s, remaining_s - lead_s)
        observed_title = self._active_queue_observed_title
        generation = self._generation

        async def handoff() -> None:
            try:
                await asyncio.sleep(delay_s)
                # A pending observation may disarm this exact task (pause, seek, loss).
                while self._refresh_in_progress and self._current(generation):
                    await asyncio.sleep(0.01)
                if (
                    self._current(generation)
                    and self._queue_handoff_task is asyncio.current_task()
                    and self._active_queued_item is active_item
                    and self._active_queue_observed_title == observed_title
                    and self.playback_queue.peek() is not None
                ):
                    await self._play_next_queued_track()
            except asyncio.CancelledError:
                return

        self._queue_handoff_anchor = track
        self._queue_handoff_task = asyncio.create_task(handoff())

    async def _advance_queue_after_track_update(self, track: TrackInfo | None) -> None:
        """Advance only after Android has first reported the queued track itself."""
        if not self._online() or self._queue_launch_in_progress:
            return
        decision = self._decide(track, asyncio.get_running_loop().time(), QUEUE_MIN_CONFIRMED_PLAY_S)
        if decision is Decision.ARM and track is not None:
            task = self._queue_handoff_task
            anchor = self._queue_handoff_anchor
            if (task is None or task.done() or anchor is None
                    or abs(track.position_s - anchor.position_s) > 0.5
                    or (track.duration_s and track.duration_s != anchor.duration_s)
                    or (anchor.sampled_uptime_s is None and track.sampled_uptime_s is not None)
                    or track.updated_ms != anchor.updated_ms or track.speed != anchor.speed):
                self._cancel_queue_handoff()
                self._schedule_queue_handoff(track)
            return
        self._cancel_queue_handoff()
        candidate = self._active_queue_end_candidate_title
        if decision is Decision.HOLD and candidate and self.playback_queue.peek() is not None:
            # A native successor still needs two observations, but the second
            # need not wait for the next three-second poll.
            generation = self._generation

            async def confirm_change() -> None:
                if self._current(generation) and self._active_queue_end_candidate_title == candidate:
                    await self._do_refresh_status()

            self.set_timer(QUEUE_END_RECHECK_S, confirm_change)
        if decision is Decision.ADVANCE:
            head = self.playback_queue.peek()
            if (self.playback_queue.native_id and head and track and track.package == YTMUSIC_PACKAGE
                    and _normalized_title(track.title) == _normalized_title(head.title)):
                # The tablet already started the next song. Reopening its link
                # would restart the track and rebuild the player's UI.
                self.playback_queue.dequeue()
                self._reset_queue_tracking(head)
                self.query_one(RecordArt).confirm(head)
                self._decide(track, asyncio.get_running_loop().time(), QUEUE_MIN_CONFIRMED_PLAY_S)
                if await self._save_confirmed_queue():
                    self._schedule_queue_handoff(track)
                return
            self._reset_queue_tracking()
            if self.playback_queue.peek() is not None:
                await self._play_next_queued_track()
            else:
                await self._refresh_queue_view_if_open()

    async def _run_media_command(self, operation: Any, *, changes_playback: bool = True) -> None:
        if not self._online() or self._queue_launch_in_progress:
            return
        if changes_playback:
            # Share the intent guard: a pending pause/skip invalidates both the
            # old countdown and observations that started before the key event.
            self._queue_launch_in_progress = True
            self._generation += 1
            self._cancel_queue_handoff()
        generation = self._generation
        try:
            self._show_status("[dim]Sending command to Android…[/]")
            message = await asyncio.to_thread(operation, self._client_for_device())
        except Exception as exc:
            if self._current(generation):
                await self._connection_lost(exc)
            return
        finally:
            if changes_playback:
                self._queue_launch_in_progress = False
        if self._current(generation):
            self._show_status(f"[dim]Command sent: {message}[/]")
            await self._do_refresh_status()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle both navigation and compact-player mouse controls."""
        handlers = {
            "nav-horizon": self.action_open_horizon,
            "nav-vinyl": self.action_open_vinyl,
            "nav-focus": self.action_toggle_focus,
            "nav-home": self.action_open_home,
            "nav-search": self.action_open_search,
            "nav-library": self.action_open_library,
            "nav-playlists": self.action_open_playlists,
            "nav-queue": self.action_open_queue,
            "nav-help": self.action_show_help,
            "collection-play": self.action_play_collection,
            "collection-add-queue": self.action_add_collection_to_queue,
            "btn-save-alias": self.action_save_device_alias,
            "btn-prev": self.action_send_prev_track,
            "btn-play": self.action_play_pause_cmd,
            "btn-next": self.action_send_next_track,
            "btn-vol-down": self.action_send_vol_down,
            "btn-vol-up": self.action_send_vol_up,
        }
        handler = handlers.get(event.button.id or "")
        if handler is not None:
            event.stop()
            await handler()

    async def action_save_device_alias(self) -> None:
        """Persist the editable alias for the connected device's ADB serial."""
        device = getattr(self.app, "_device", None)
        if device is None:
            self._show_status("[red]No device connected[/]")
            return
        alias_input = self.query_one("#alias-input", Input)
        alias = alias_input.value.strip()
        aliases = getattr(self.app, "device_aliases", {})
        aliases_path = getattr(self.app, "device_aliases_path", None)
        if not isinstance(aliases, dict) or not isinstance(aliases_path, Path):
            self._show_status("[red]Device alias storage is unavailable[/]")
            return
        alias_key = device_alias_key(device)
        equivalent_keys = [
            key for key in aliases
            if device_alias_key(Device(key, "saved", "")) == alias_key
        ]
        for key in equivalent_keys:
            aliases.pop(key, None)
        if alias:
            aliases[alias_key] = alias
        try:
            save_device_aliases(
                aliases,
                aliases_path=aliases_path,
            )
        except ConfigurationError as exc:
            self._show_status(f"[red]Unable to save device alias: {exc}[/]")
            return
        self.query_one("#dev-label", Label).update(f"Connected: {self._device_name}")
        message = "Device alias saved." if alias else "Device alias cleared."
        self._show_status(f"[dim]{message}[/]")

    async def action_send_prev_track(self) -> None:
        await self._run_media_command(media_prev_track)

    async def action_play_pause_cmd(self) -> None:
        await self._run_media_command(media_play_pause)

    async def action_send_next_track(self) -> None:
        if self._queue_launch_in_progress:
            return
        if self.playback_queue.requested is not None or self.playback_queue.peek() is not None:
            await self._play_next_queued_track()
            return
        await self._run_media_command(media_next_track)

    async def action_send_vol_down(self) -> None:
        await self._run_media_command(lambda client: media_adjust_volume(client, "down"), changes_playback=False)

    async def action_send_vol_up(self) -> None:
        await self._run_media_command(lambda client: media_adjust_volume(client, "up"), changes_playback=False)

    async def action_refresh_status(self) -> None:
        if self._connection is Connection.OFFLINE:
            self._reconnect_task = asyncio.create_task(self._reconnect((0.0, *RECONNECT_DELAYS)))
            self._connection = Connection.RECONNECTING
            return
        await self._do_refresh_status(report_observed_state=True)

    async def action_show_device_selector(self) -> None:
        self._detach()
        self.app._device = None
        self.app.switch_screen(DeviceScreen())

    async def action_scan_devices(self) -> None:
        await self.action_show_device_selector()


# Compatibility name for callers that imported the original control screen.
ControlScreen = MainScreen


# ── Application root ──────────────────────────────────────────

class YTMusicConnectApp(App):
    """Keyboard-driven terminal app for remote music control."""

    TITLE = "ytmusic-connect"

    SCREENS = {
        "connect": DeviceScreen,  # type: ignore[dict-item]
        "control": ControlScreen,  # type: ignore[dict-item]
    }

    def __init__(
        self,
        ip_hint: Optional[str] = None,
        ytmusic_service: Any | None = None,
        takeout_library: Any | None = None,
        device_aliases_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.ip_hint = ip_hint
        self._device: Optional[Device] = None
        self._queues: dict[str, PlaybackQueue] = {}
        self._queue_io = asyncio.Lock()
        self._unwritable_queues: set[str] = set()
        self.ytmusic_service = ytmusic_service or YTMusicService()
        self.takeout_library = takeout_library or TakeoutLibrary()
        self.online_snapshot: online.Snapshot | None = None
        self.library_status = ''
        self._library_task: asyncio.Task[None] | None = None
        self._metadata_enrichment_task: asyncio.Task[None] | None = None
        self._stop_enrichment = Event()
        self._connect_task: asyncio.Task[None] | None = None
        self.device_aliases_path = (device_aliases_path or default_device_aliases_path()).expanduser()
        try:
            self.device_aliases = load_device_aliases(aliases_path=self.device_aliases_path)
        except ConfigurationError:
            self.device_aliases = {}

    async def queue_for_device(self, device: Device) -> PlaybackQueue:
        key = device_alias_key(device)
        async with self._queue_io:
            if key not in self._queues:
                try:
                    self._queues[key] = await asyncio.to_thread(read_queue, queue_path(key))
                except (OSError, ValueError) as exc:
                    log_failure("queue read", exc)
                    self._queues[key] = PlaybackQueue()
                    self._unwritable_queues.add(key)
                    self.notify("Saved queue unreadable; using memory only.", severity="warning")
            return self._queues[key]

    async def save_queue(self, device: Device | None) -> None:
        if device is None:
            return
        key = device_alias_key(device)
        if key in self._unwritable_queues:
            return
        async with self._queue_io:
            try:
                await asyncio.to_thread(write_queue, queue_path(key), self._queues[key].pending())
            except OSError as exc:
                log_failure("queue write", exc)
                self.notify("Could not save queue. Pending tracks remain in memory.", severity="warning")

    def on_mount(self) -> None:
        """Connect to device if IP provided, otherwise show device selector."""
        self.start_enrichment()
        self.start_library_sync()
        self.set_interval(online.INTERVAL, self.start_library_sync)
        if self.ip_hint:
            self._connect_task = asyncio.create_task(self._do_connect_async())
        else:
            self.push_screen("connect")

    async def on_unmount(self) -> None:
        self._stop_enrichment.set()
        tasks = [task for task in (self._connect_task, self._metadata_enrichment_task, self._library_task) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def start_library_sync(self, *, manual=False) -> None:
        if self._library_task is None or self._library_task.done():
            self._library_task = asyncio.create_task(self._run_library_sync(manual))

    def _library_feedback(self, message: str) -> None:
        self.library_status = message
        for screen in self.screen_stack:
            for bar in screen.query(library_ui.OnlineBar):
                bar.set_status(message)

    def _publish_library(self, snapshot: online.Snapshot | None) -> None:
        previous = self.online_snapshot
        self.online_snapshot = snapshot
        if previous is snapshot:
            return
        for screen in self.screen_stack:
            if isinstance(screen, MainScreen):
                if previous and (not snapshot or previous.profile != snapshot.profile):
                    screen.call_later(screen.action_open_library, reveal=False)
                else:
                    screen.call_later(screen.refresh_library_view)

    async def _run_library_sync(self, manual: bool) -> None:
        try:
            if not await asyncio.to_thread(browser_session.enabled):
                self._publish_library(None)
                self._library_feedback('')
                if manual:
                    self.notify(online.LOGIN)
                return
            local = await asyncio.to_thread(online.cached)
            if not self.online_snapshot or not local or local.profile != self.online_snapshot.profile or (
                local.timestamp != self.online_snapshot.timestamp
            ):
                self._publish_library(local)
            self._library_feedback('Updating…')
            snapshot = await asyncio.to_thread(online.sync, self._stop_enrichment.is_set)
            self._publish_library(snapshot)
            self._library_feedback(snapshot.summary)
        except browser_session.SignInRequired:
            self._library_feedback('Sign in: ytmusic-connect library login')
        except browser_session.SessionError as exc:
            self._library_feedback(str(exc))
        except Exception as exc:
            log_failure('library sync', exc)
            self._library_feedback('Update failed · u to retry')

    def start_enrichment(self) -> None:
        self._enrichment_requested = True
        if self._metadata_enrichment_task is None or self._metadata_enrichment_task.done():
            self._metadata_enrichment_task = asyncio.create_task(self._run_enrichment())

    async def _run_enrichment(self) -> None:
        while self._enrichment_requested:
            self._enrichment_requested = False
            await self._enrich_takeout_metadata_on_startup()

    async def _enrich_takeout_metadata_on_startup(self) -> None:
        """Cache titles for newly imported playlist IDs without blocking app startup."""
        library = self.takeout_library

        def enrich() -> None:
            if not library.available or not getattr(library, "compatible", True):
                return
            options = {"should_stop": self._stop_enrichment.is_set} if isinstance(library, TakeoutLibrary) else {}
            library.enrich_missing_playlist_metadata(self.ytmusic_service.song_metadata_sync, **options)

        try:
            await asyncio.to_thread(enrich)
        except Exception as exc:
            log_failure("metadata refresh", exc)

    async def _do_connect_async(self) -> None:
        """Try connecting to the device and start the main TUI."""
        try:
            client = AdbClient(_adb_path())
            dev = await asyncio.to_thread(adb_connect, client, self.ip_hint)  # type: ignore[arg-type]
            self._device = await asyncio.to_thread(selected_transport, dev, dev, client)
        except Exception as exc:
            await self.push_screen("connect")
            if isinstance(self.screen, DeviceScreen):
                self.screen.show_connection_failure(self.ip_hint or '', exc)
            return
        await self.push_screen(MainScreen())


def start(ip: str | None = None, *, lock_path: Path | None = None) -> None:
    """Entry point — runs the Textual TUI.

    Args:
        ip: Optional IP host to auto-connect.
    """
    with _single_instance_lock(lock_path), diagnostics():
        app = YTMusicConnectApp(ip_hint=ip)
        if not isinstance(app, App):
            raise RuntimeError("Failed to create app")
        app.run()


def main() -> None:
    """Launch the TUI, optionally connecting directly to one ADB endpoint."""
    parser = argparse.ArgumentParser(description="Control Android music playback over ADB.")
    parser.add_argument(
        "target",
        nargs="?",
        help="Android device host or host:port to connect immediately",
    )
    args = parser.parse_args()
    try:
        start(args.target)
    except TuiAlreadyRunningError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
