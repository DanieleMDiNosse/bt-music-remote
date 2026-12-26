"""UI-agnostic asyncio controller and immutable snapshot model for the Winamp GUI.

Reuses all domain modules (ADB transport, media session parsing, deterministic
PlaybackController, queue persistence, catalogue browser, online/Takeout library,
pairing, and cover artwork) while keeping blocking work off the Tkinter UI thread.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
import re
import subprocess
from threading import Event, Thread
from time import monotonic
from typing import Any, TypeVar
from zlib import crc32

from .. import artwork, browser_session, library_ui, online, pairing, sync as takeout_sync
from ..artwork import PRINTS, Sleeve, fallback_sleeve
from ..browser import BrowserNavigator, BrowserState, BrowserViewType
from ..client import PROJECT_ROOT, AdbClient, find_adb
from ..config import (
    ConfigurationError,
    default_device_aliases_path,
    load_device_aliases,
    save_device_aliases,
)
from ..connect import authentication_failed, connect as adb_connect, connection_hint
from ..controller import Decision, PlaybackController, actionable
from ..devices import (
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
from ..diagnostics import log_failure
from ..media import (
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
from ..monitor import monitor_once
from ..playback import PlaybackState, TrackInfo, _duration_seconds, _normalized_title, _parse_media_session
from ..queue import PlaybackQueue, queue_path, read_queue, write_queue
from ..session import Connection, recover_transport, selected_transport
from ..takeout import (
    TakeoutImportError,
    TakeoutImportReport,
    TakeoutLibrary,
    import_takeout,
    preview_takeout,
)
from ..visualizer import DisplayClock
from ..ytmusic import (
    MusicItem,
    MusicItemType,
    MusicSection,
    YTMusicAuthenticationRequired,
    YTMusicError,
    YTMusicOAuthRequestRejected,
    YTMusicService,
    group_search_results,
)

QUEUE_HANDOFF_LEAD_S = 0.25
QUEUE_CATALOGUE_LEAD_S = 1.0
QUEUE_MIN_CONFIRMED_PLAY_S = 1.0
QUEUE_END_RECHECK_S = 0.15
QUEUE_CONFIRM_WARNING_S = 8.0
YTMUSIC_MEDIA_SESSION_TAG = "YouTube playerlib"
RECONNECT_DELAYS = (1.0, 2.0, 4.0, 8.0, 16.0)
MONITOR_RETRY_DELAY = 3.0
DISCOVERY_RETRY_DELAY = 3.0
POLL_INTERVAL_S = 3.0
TAKEOUT_REFRESH_INTERVAL_S = 60.0
VOLUME_READ_RE = re.compile(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", re.IGNORECASE)

_T = TypeVar("_T")


def _default_adb_path() -> str:
    return find_adb(extra_dirs=[str(PROJECT_ROOT)])


def parse_media_volume(raw: str) -> tuple[int, int] | None:
    """Parse ``cmd media_session volume --stream 3 --get`` output if present."""
    match = VOLUME_READ_RE.search(raw)
    if not match:
        return None
    current = int(match.group(1))
    maximum = int(match.group(3))
    if maximum <= 0:
        return None
    return max(0, min(current, maximum)), maximum


def _artists_match(item_subtitle: str, track_artist: str) -> bool:
    """Verify catalog credits match the Android artist without rejecting multi-artist or Topic channels."""
    artist = _normalized_title(track_artist).removesuffix(" - topic").strip()
    if artist in ("", "no artist", "---"):
        return True
    credits_text = _normalized_title(item_subtitle.partition("·")[0]).removesuffix(" - topic").strip()
    if not credits_text:
        return True
    if artist == credits_text:
        return True
    credit_parts = {
        part.removesuffix(" - topic").strip()
        for part in re.split(r"[,&;]", credits_text)
        if part.strip()
    }
    artist_parts = {
        part.removesuffix(" - topic").strip()
        for part in re.split(r"[,&;]", artist)
        if part.strip()
    }
    return bool(credit_parts & artist_parts)


def _load_cover_sync(item: MusicItem) -> Sleeve | None:
    """Decode cover at higher GUI resolution while keeping 1-arg test stubs compatible."""
    try:
        return artwork.load_track_cover(item, size=160)
    except TypeError:
        return artwork.load_track_cover(item)


@dataclass(frozen=True)
class DeviceEntry:
    """Normalized device row presented in the Devices tab."""

    device: Device
    display_name: str
    state_label: str
    address: str
    connectable: bool
    connected: bool


@dataclass(frozen=True)
class BrowserRow:
    """Flattened catalogue item for GUI list rendering."""

    index: int
    item: MusicItem
    section: str = ""
    queue_position: int | None = None


@dataclass(frozen=True)
class GuiSnapshot:
    """Immutable snapshot pushed from the asyncio backend to the Tkinter thread."""

    revision: int
    connection: Connection
    device: Device | None
    device_display: str
    device_alias: str
    devices: tuple[DeviceEntry, ...]
    scanning_devices: bool
    device_status: str
    device_status_level: str

    track: TrackInfo | None
    clock_anchor: float
    clock_moving: bool
    playback_state_text: str
    playback_state_level: str
    status_message: str
    status_level: str
    volume_level: int | None
    volume_max: int | None

    cover: Sleeve
    cover_key: tuple[Any, ...]
    theme_seed: int

    active_queue_item: MusicItem | None
    active_queue_requested: bool
    pending_queue: tuple[MusicItem, ...]
    queue_armed: bool
    queue_native_playlist: bool

    browser_kind: BrowserViewType
    browser_title: str
    browser_message: str
    browser_can_back: bool
    browser_has_collection_actions: bool
    browser_rows: tuple[BrowserRow, ...]
    browser_selected_index: int
    browser_loading: bool

    library_status: str
    online_enabled: bool
    takeout_label: str
    takeout_available: bool
    volume_revision: int = 0
    track_duration_s: float = 0.0
    warnings: tuple[str, ...] = field(default_factory=tuple)


class GuiBackend(PlaybackController):
    """Asyncio session controller shared by the Winamp GUI and headless tests."""

    def __init__(
        self,
        *,
        ip_hint: str | None = None,
        ytmusic_service: Any | None = None,
        takeout_library: Any | None = None,
        device_aliases_path: Path | None = None,
        adb_path_fn: Callable[[], str] | None = None,
        on_change: Callable[[GuiSnapshot], None] | None = None,
    ) -> None:
        self.ip_hint = ip_hint
        self.ytmusic_service = ytmusic_service or YTMusicService()
        self.takeout_library = takeout_library or TakeoutLibrary()
        self._adb_path_fn = adb_path_fn or _default_adb_path
        self._on_change = on_change

        self.device_aliases_path = (device_aliases_path or default_device_aliases_path()).expanduser()
        try:
            self.device_aliases: dict[str, str] = load_device_aliases(aliases_path=self.device_aliases_path)
        except ConfigurationError:
            self.device_aliases = {}

        self._revision = 0
        self._device: Device | None = None
        self._connection = Connection.DETACHED
        self._generation = 0
        self._connecting = False
        self._refresh_in_progress = False
        self._activating = False
        self._queue_launch_in_progress = False
        self._request_started_at = 0.0

        self._queues: dict[str, PlaybackQueue] = {}
        self._queue_io = asyncio.Lock()
        self._unwritable_queues: set[str] = set()
        self.playback_queue = PlaybackQueue()
        self._reset_observation(None, None)

        self._last_track: TrackInfo | None = None
        self.clock = DisplayClock()
        self._volume_level: int | None = None
        self._volume_max: int | None = None
        self._volume_revision = 0
        self._volume_lock = asyncio.Lock()

        self._cover: Sleeve = fallback_sleeve(0)
        self._cover_key: tuple[Any, ...] = ("print", 0)
        self._art_identity: tuple[Any, ...] | None = None
        self._art_video_id: str | None = None
        self._art_candidate: MusicItem | None = None
        self._confirmed_item: MusicItem | None = None
        self._resolved_duration_s: float = 0.0
        self._art_theme = 0
        self._art_task: asyncio.Task[None] | None = None
        self._duration_task: asyncio.Task[None] | None = None
        self._known_items: dict[str, MusicItem] = {}
        self._known_by_title: dict[str, list[str]] = {}

        self._scan_lock = asyncio.Lock()
        self._scan_generation = 0
        self._last_scan: list[Device] | None = None
        self._discovered_devices: list[Device] = []
        self._legacy_devices: list[Device] = []
        self._connect_addresses: set[str] = set()
        self._failed_host: str | None = None
        self._scanning_devices = False
        self._device_status = "Ready. Scan or pick a device to connect."
        self._device_status_level = "info"

        self.navigator = BrowserNavigator(
            BrowserState(BrowserViewType.SEARCH, "Search YouTube Music", message="Enter a search query above.")
        )
        self._search_generation = 0
        self._browser_loading = False

        self.online_snapshot: online.Snapshot | None = None
        self.library_status = ""
        self._online_enabled = False
        self._takeout_label = "Takeout - Checking exports..."
        self._takeout_available = False

        self._status_message = "Disconnected | Select a device or browse library offline."
        self._status_level = "info"
        self._playback_state_text = "No active media"
        self._playback_state_level = "info"
        self._warnings: list[str] = []

        self._poll_task: asyncio.Task[None] | None = None
        self._media_monitor_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._queue_handoff_task: asyncio.Task[None] | None = None
        self._queue_handoff_anchor: TrackInfo | None = None
        self._recheck_task: asyncio.Task[None] | None = None
        self._discovery_task: asyncio.Task[None] | None = None
        self._library_task: asyncio.Task[None] | None = None
        self._library_loop_task: asyncio.Task[None] | None = None
        self._takeout_label_task: asyncio.Task[None] | None = None
        self._metadata_enrichment_task: asyncio.Task[None] | None = None
        self._saved_albums_task: asyncio.Task[None] | None = None
        self._enrichment_requested = False
        self._stop_enrichment = Event()
        self._closed = False

    # ── Lifecycle ─────────────────────────────────────────────

    async def startup(self) -> None:
        """Initialize background tasks, library state, and initial device scan or connect."""
        self._closed = False
        self.start_enrichment()
        self.start_library_sync()
        self._library_loop_task = asyncio.create_task(self._library_sync_loop())
        self._takeout_label_task = asyncio.create_task(self._takeout_refresh_loop())
        self._discovery_task = asyncio.create_task(self._device_discovery_loop())

        if self.ip_hint:
            await self.connect_device(self.ip_hint)
        else:
            await self.scan_devices(scan_lan=True)
        self._emit()

    async def shutdown(self) -> None:
        """Cancel all background tasks cleanly and preserve unconfirmed queue entries."""
        self._closed = True
        self._stop_enrichment.set()
        self._detach_device()
        tasks = [
            task
            for task in (
                self._poll_task,
                self._media_monitor_task,
                self._reconnect_task,
                self._queue_handoff_task,
                self._recheck_task,
                self._discovery_task,
                self._library_task,
                self._library_loop_task,
                self._takeout_label_task,
                self._metadata_enrichment_task,
                self._saved_albums_task,
                self._art_task,
                self._duration_task,
            )
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ── Snapshot generation ───────────────────────────────────

    def _device_display_name(self) -> str:
        device = self._device
        if device is None:
            return "(no device)"
        alias = alias_for_device(self.device_aliases, device)
        name = f"{alias} ({device.serial})" if alias else device.serial
        return name if len(name) <= 60 else f"{name[:57]}..."

    def _device_alias(self) -> str:
        if self._device is None:
            return ""
        return alias_for_device(self.device_aliases, self._device) or ""

    def _device_entries(self) -> tuple[DeviceEntry, ...]:
        entries: list[DeviceEntry] = []
        current_key = device_alias_key(self._device) if self._device is not None else None
        for dev in self._discovered_devices:
            name = alias_for_device(self.device_aliases, dev) or dev.host or dev.serial
            state = {"device": "CONNECTED", "saved": "SAVED - OFFLINE"}.get(dev.state, dev.state.upper())
            address = device_alias_key(dev) if dev.state == "saved" else dev.serial
            is_current = (
                self._device is not None
                and self._connection is Connection.ONLINE
                and (dev.serial == self._device.serial or device_alias_key(dev) == current_key)
            )
            entries.append(
                DeviceEntry(
                    device=dev,
                    display_name=name,
                    state_label=state,
                    address=address,
                    connectable=dev.state != "saved",
                    connected=is_current,
                )
            )
        return tuple(entries)

    def _sections_for_current_state(self) -> list[MusicSection]:
        state = self.navigator.current_state
        metadata = state.metadata
        if isinstance(metadata, list) and all(isinstance(section, MusicSection) for section in metadata):
            return metadata
        if state.kind is BrowserViewType.SEARCH:
            return group_search_results(state.items)
        if state.kind is BrowserViewType.QUEUE:
            return [MusicSection("Up next", state.items)]
        return [MusicSection("Tracks", state.items)]

    def _browser_rows(self) -> tuple[BrowserRow, ...]:
        state = self.navigator.current_state
        sections = self._sections_for_current_state()
        rows: list[BrowserRow] = []
        for section in sections:
            for section_index, item in enumerate(section.items):
                queue_pos = (
                    section_index + 1
                    if state.kind is BrowserViewType.QUEUE and section.title == "Up next"
                    else None
                )
                rows.append(
                    BrowserRow(
                        index=len(rows),
                        item=item,
                        section=section.title if section_index == 0 else "",
                        queue_position=queue_pos,
                    )
                )
        return tuple(rows)

    def snapshot(self) -> GuiSnapshot:
        """Build a thread-safe immutable snapshot of the current controller state."""
        state = self.navigator.current_state
        queue_armed = self._queue_handoff_task is not None and not self._queue_handoff_task.done()
        return GuiSnapshot(
            revision=self._revision,
            connection=self._connection,
            device=self._device,
            device_display=self._device_display_name(),
            device_alias=self._device_alias(),
            devices=self._device_entries(),
            scanning_devices=self._scanning_devices,
            device_status=self._device_status,
            device_status_level=self._device_status_level,
            track=self._last_track,
            clock_anchor=self.clock._start,
            clock_moving=self.clock.moving,
            playback_state_text=self._playback_state_text,
            playback_state_level=self._playback_state_level,
            status_message=self._status_message,
            status_level=self._status_level,
            volume_level=self._volume_level,
            volume_max=self._volume_max,
            volume_revision=self._volume_revision,
            track_duration_s=self._effective_track_duration(),
            cover=self._cover,
            cover_key=self._cover_key,
            theme_seed=self._art_theme,
            active_queue_item=self._active_queued_item,
            active_queue_requested=self._playback_request_pending,
            pending_queue=tuple(self.playback_queue.items),
            queue_armed=queue_armed,
            queue_native_playlist=self.playback_queue.native_id is not None,
            browser_kind=state.kind,
            browser_title=state.title,
            browser_message=state.message,
            browser_can_back=bool(self.navigator.history),
            browser_has_collection_actions=state.kind in (BrowserViewType.ALBUM, BrowserViewType.PLAYLIST),
            browser_rows=self._browser_rows(),
            browser_selected_index=state.selected_index,
            browser_loading=self._browser_loading,
            library_status=self.library_status,
            online_enabled=self._online_enabled,
            takeout_label=self._takeout_label,
            takeout_available=self._takeout_available,
            warnings=tuple(self._warnings),
        )

    def _emit(self) -> None:
        self._revision += 1
        if self._on_change is not None:
            self._on_change(self.snapshot())

    def _set_status(self, message: str, level: str = "info") -> None:
        self._status_message = message
        self._status_level = level
        self._emit()

    def _set_playback_state(self, message: str, level: str = "info") -> None:
        self._playback_state_text = message
        self._playback_state_level = level

    def _push_warning(self, message: str) -> None:
        if message not in self._warnings:
            self._warnings.append(message)
            if len(self._warnings) > 4:
                self._warnings.pop(0)

    # ── Queue persistence ─────────────────────────────────────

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
                    self._push_warning("Saved queue unreadable; using memory only.")
            self._remember_items(self._queues[key].items)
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
                self._push_warning("Could not save queue. Pending tracks remain in memory.")

    # ── Device discovery, pairing, connection ─────────────────

    def _adb_path(self) -> str:
        return self._adb_path_fn()

    def _online(self) -> bool:
        return self._connection is Connection.ONLINE and self._device is not None

    def _current(self, generation: int) -> bool:
        return generation == self._generation and self._online()

    def _client_for_device(self) -> AdbClient:
        if self._device is None or not self._online():
            raise ConnectionError("No connected device")
        client = AdbClient(self._adb_path())
        client.device_serial = self._device.serial
        return client

    async def _device_discovery_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(DISCOVERY_RETRY_DELAY)
            if self._closed:
                return
            if not self._connecting and not self._scan_lock.locked():
                await self.scan_devices(automatic=True)

    async def scan_devices(self, *, scan_lan: bool = False, automatic: bool = False) -> None:
        """Discover ADB-connected, mDNS-advertised, optional LAN, and saved devices."""
        self._scan_generation += 1
        generation = self._scan_generation

        def current() -> bool:
            return generation == self._scan_generation and not self._closed and not self._connecting

        async with self._scan_lock:
            if not current():
                return
            if not automatic:
                self._scanning_devices = True
                self._device_status = "Scanning ADB & network for Android devices..."
                self._device_status_level = "info"
                self._emit()
            try:
                client = AdbClient(self._adb_path())
                connected = await asyncio.to_thread(adb_devices, client)
                if not current():
                    return
                if automatic:
                    advertised = await asyncio.to_thread(discover_mdns, client, raise_on_timeout=True)
                else:
                    advertised = await asyncio.to_thread(discover_mdns, client)
                devs = merge_discovered_devices(connected, advertised)
                found: list[str] = []
                if scan_lan and not devs:
                    hosts = await asyncio.to_thread(get_local_network_prefix)
                    found = await asyncio.to_thread(discover_local, hosts)
            except (OSError, subprocess.SubprocessError) as exc:
                self._scanning_devices = False
                if current() and not automatic:
                    self._last_scan = None
                    self._device_status = f"ADB scan failed: {connection_hint(exc)}"
                    self._device_status_level = "error"
                    self._emit()
                return
            finally:
                self._scanning_devices = False

            if not current():
                return
            if scan_lan:
                self._legacy_devices = [Device(h + ":5555", "discovered", h) for h in found]
            self._connect_addresses = {d.serial for d in connected + advertised if ":" in d.serial}
            if not automatic or any(d.serial == self._failed_host for d in connected):
                self._failed_host = None
            if self._failed_host:
                self._connect_addresses.add(self._failed_host)

            live_hosts = {d.host for d in devs}
            devs.extend(d for d in self._legacy_devices if d.host not in live_hosts)
            devs = merge_saved_devices(devs, self.device_aliases)
            if automatic and devs == self._last_scan:
                return
            self._last_scan = devs
            self._discovered_devices = devs
            if not self._failed_host:
                available = sum(d.state != "saved" for d in devs)
                if available:
                    self._device_status = f"{available} device(s) available - Select one to connect."
                    self._device_status_level = "ok"
                elif not devs:
                    self._device_status = "No devices found. Enable USB or Wireless debugging, then Rescan."
                    self._device_status_level = "warn"
                else:
                    self._device_status = "Saved devices offline. Waiting for wireless debugging."
                    self._device_status_level = "warn"
            self._emit()

    async def connect_device(self, host: str, selected: Device | None = None) -> bool:
        """Connect to one Android endpoint, load its queue, and start monitoring."""
        if self._connecting:
            return False
        self._connecting = True
        self._device_status = f"Connecting to {host}..."
        self._device_status_level = "info"
        self._set_status(f"Connecting to {host}...")
        try:
            client = AdbClient(self._adb_path())
            dev = await asyncio.to_thread(adb_connect, client, host)
            dev = await asyncio.to_thread(selected_transport, selected or dev, dev, client)
        except Exception as exc:
            self._failed_host = host
            self._connect_addresses.add(host)
            log_failure("connect", exc)
            hint = connection_hint(exc)
            self._device_status = hint
            self._device_status_level = "error"
            self._set_status(hint, "error")
            return False
        finally:
            self._connecting = False

        self._detach_device()
        self._device = dev
        self._connection = Connection.ONLINE
        self._failed_host = None
        self.playback_queue = await self.queue_for_device(dev)
        self._reset_observation(None, None)
        self._device_status = f"Connected to {self._device_display_name()}"
        self._device_status_level = "ok"
        self._set_status(f"Connected: {self._device_display_name()}", "ok")
        self._start_polling()
        self._start_monitor()
        await self.refresh_status()
        await self._refresh_volume()
        return True

    def _detach_device(self) -> None:
        self._connection = Connection.DETACHED
        self._generation += 1
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        self._last_track = None
        self.clock.observe(None, monotonic())
        self._art_candidate = None
        self._confirmed_item = None
        self._resolved_duration_s = 0.0
        self._volume_level = None
        self._volume_max = None
        for task in (
            self._poll_task,
            self._media_monitor_task,
            self._reconnect_task,
            self._recheck_task,
            self._duration_task,
        ):
            if task is not None and not task.done() and task is not asyncio.current_task():
                task.cancel()
        self._poll_task = None
        self._media_monitor_task = None
        self._reconnect_task = None
        self._recheck_task = None
        self._duration_task = None

    async def disconnect_device(self) -> None:
        """Detach cleanly from the current device while retaining its persisted queue."""
        self._detach_device()
        self._device = None
        self._playback_state_text = "No active media"
        self._playback_state_level = "info"
        self._observe_artwork(None)
        self._device_status = "Disconnected. Select a device to connect."
        self._device_status_level = "info"
        self._set_status("Disconnected | Offline browsing still available.")
        await self.scan_devices()

    async def save_device_alias(self, alias: str) -> bool:
        """Persist or clear the user-friendly alias for the connected device."""
        device = self._device
        if device is None:
            self._set_status("No device connected.", "error")
            return False
        cleaned = alias.strip()
        alias_key = device_alias_key(device)
        equivalent_keys = [
            key for key in list(self.device_aliases)
            if device_alias_key(Device(key, "saved", "")) == alias_key
        ]
        for key in equivalent_keys:
            self.device_aliases.pop(key, None)
        if cleaned:
            self.device_aliases[alias_key] = cleaned
        try:
            await asyncio.to_thread(
                save_device_aliases,
                self.device_aliases,
                aliases_path=self.device_aliases_path,
            )
        except ConfigurationError as exc:
            self._set_status(f"Unable to save device alias: {exc}", "error")
            return False
        self._set_status("Device alias saved." if cleaned else "Device alias cleared.", "ok")
        return True

    async def find_pairing_endpoint(self) -> tuple[str | None, str]:
        """Discover a unique Android wireless debugging pairing endpoint via mDNS."""
        try:
            adb = self._adb_path()
        except FileNotFoundError as exc:
            return None, connection_hint(exc)
        address = await asyncio.to_thread(pairing.pairing_endpoint, adb)
        if not address or address in self._connect_addresses:
            return None, "No unique pairing address found. Enter the IP and port manually."
        return address, "Verify this address matches the pairing dialog on your device."

    async def pair_device(self, endpoint: str, code: str) -> tuple[bool, str]:
        """Run one explicit wireless debugging pairing attempt without passing the code in argv."""
        address = endpoint.strip()
        if address in self._connect_addresses:
            return False, "That is a connection port. Use the port in the pairing dialog."
        try:
            adb = self._adb_path()
        except FileNotFoundError as exc:
            return False, connection_hint(exc)
        try:
            await asyncio.to_thread(pairing.pair, adb, address, code)
        except pairing.PairingError as exc:
            return False, str(exc)
        await self.scan_devices()
        self._device_status = "Paired. Select your device or click Rescan."
        self._device_status_level = "ok"
        self._set_status("Device paired successfully.", "ok")
        return True, "Paired successfully."

    # ── Polling, monitoring, observation & recovery ───────────

    def _start_polling(self) -> None:
        if self._poll_task is not None and not self._poll_task.done():
            self._poll_task.cancel()
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def _poll_loop(self) -> None:
        while not self._closed and self._device is not None:
            await asyncio.sleep(POLL_INTERVAL_S)
            if self._closed or self._device is None:
                return
            if self._online():
                await self.refresh_status()
                if not self._volume_lock.locked():
                    await self._refresh_volume()

    def _start_monitor(self) -> None:
        if self._online() and self._device is not None:
            if self._media_monitor_task is not None and not self._media_monitor_task.done():
                self._media_monitor_task.cancel()
            self._media_monitor_task = asyncio.create_task(self._monitor_media_session(self._device))

    async def _monitor_media_session(self, device: Device) -> None:
        async def refresh() -> bool:
            while self._refresh_in_progress:
                await asyncio.sleep(0.01)
            if self._online() and self._device is device:
                await self.refresh_status()
            return self._online() and self._device is device

        delay = MONITOR_RETRY_DELAY
        while self._online() and self._device is device:
            try:
                await monitor_once(self._adb_path(), device.serial, YTMUSIC_MEDIA_SESSION_TAG, refresh)
            except (OSError, ValueError) as exc:
                log_failure("monitor", exc)
            if not self._online() or self._device is not device:
                return
            await asyncio.sleep(delay)
            delay = min(60.0, delay * 2)

    async def _connection_lost(self, exc: Exception) -> None:
        log_failure("connection lost", exc)
        self._generation += 1
        self._connection = Connection.RECONNECTING
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        self._last_track = None
        self.clock.observe(None, monotonic())
        self._art_candidate = None
        self._confirmed_item = None
        self._resolved_duration_s = 0.0
        if self._duration_task is not None and not self._duration_task.done() and self._duration_task is not asyncio.current_task():
            self._duration_task.cancel()
        self._duration_task = None
        self._observe_artwork(None)
        monitor = self._media_monitor_task
        if monitor is not None and monitor is not asyncio.current_task():
            monitor.cancel()
        self._set_playback_state("Connection error", "error")
        if authentication_failed(exc):
            self._needs_pairing()
        else:
            self._status_message = f"Connection lost: {exc}"
            self._status_level = "error"
            self._reconnect_task = asyncio.create_task(self._reconnect(RECONNECT_DELAYS))
        self._refresh_queue_browser_if_open()
        self._emit()

    def _needs_pairing(self) -> None:
        self._connection = Connection.OFFLINE
        self._status_message = "ADB authentication failed. Open Devices -> Pair Wi-Fi."
        self._status_level = "error"

    async def _reconnect(self, delays: tuple[float, ...]) -> None:
        previous = self._device
        if previous is None:
            return
        self._connection = Connection.RECONNECTING
        self._emit()
        for delay in delays:
            await asyncio.sleep(delay)
            if self._connection is not Connection.RECONNECTING or self._device is not previous:
                return
            try:
                client = AdbClient(self._adb_path())
                device, raw = await asyncio.to_thread(recover_transport, client, previous)
            except (OSError, subprocess.SubprocessError, LookupError) as exc:
                log_failure("reconnect", exc)
                if self._connection is not Connection.RECONNECTING or self._device is not previous:
                    return
                if authentication_failed(exc):
                    self._needs_pairing()
                    self._emit()
                    return
                continue
            if self._connection is not Connection.RECONNECTING or self._device is not previous:
                return
            self._device = device
            self._connection = Connection.ONLINE
            self._status_message = "Reconnected. Queue idle; press Next (n) to continue."
            self._status_level = "ok"
            await self._observe(raw)
            await self._refresh_volume()
            self._start_monitor()
            return
        self._connection = Connection.OFFLINE
        self._status_message = "Device offline | Press Refresh (r) to retry or open Devices."
        self._status_level = "error"
        self._emit()

    async def refresh_status(self, *, report_observed_state: bool = False) -> None:
        """Read observed Android media session state (or retry reconnect if offline)."""
        if self._connection is Connection.OFFLINE and self._device is not None:
            self._connection = Connection.RECONNECTING
            self._reconnect_task = asyncio.create_task(self._reconnect((0.0, *RECONNECT_DELAYS)))
            self._emit()
            return
        if self._refresh_in_progress or not self._online() or self._queue_launch_in_progress:
            return
        generation = self._generation
        self._refresh_in_progress = True
        try:
            client = self._client_for_device()
            command = [
                "shell",
                "dumpsys",
                "media_session",
                "&&",
                r'{ printf "\nYTMUSIC_CONNECT_UPTIME="; cat /proc/uptime 2>/dev/null || :; }',
            ]
            try:
                raw = await asyncio.to_thread(client.run, command)
            except subprocess.TimeoutExpired:
                previous = self._last_track
                if not self._current(generation) or previous is None or not self._can_recheck_playback(previous):
                    raise
                raw = await asyncio.to_thread(client.run, command)
                if not self._current(generation):
                    return
                if _parse_media_session(raw, title_hint=previous.title) != previous:
                    self._reset_queue_tracking()
                    report_observed_state = False
                    self._status_message = "Playback changed during timeout. Press Next (n) to continue the queue."
                    self._status_level = "warn"
                    self._refresh_queue_browser_if_open()
        except Exception as exc:
            if self._current(generation):
                await self._connection_lost(exc)
            return
        finally:
            self._refresh_in_progress = False
        if self._current(generation):
            await self._observe(raw, report_observed_state=report_observed_state)
            if report_observed_state and not self._volume_lock.locked():
                await self._refresh_volume()

    async def _refresh_volume(self, *, force_emit: bool = False) -> bool:
        """Best-effort read of Android stream 3 (music) volume; never fails the session."""
        if not self._online():
            return False
        try:
            client = self._client_for_device()
            raw = await asyncio.to_thread(
                client.run,
                ["shell", "cmd", "media_session", "volume", "--stream", "3", "--get"],
            )
        except Exception:
            return False
        parsed = parse_media_volume(raw)
        if parsed is None:
            return False
        level, maximum = parsed
        changed = (level, maximum) != (self._volume_level, self._volume_max)
        self._volume_level = level
        self._volume_max = maximum
        if changed or force_emit:
            self._emit()
        return True

    def _show_pending_request(self) -> None:
        elapsed = asyncio.get_running_loop().time() - self._request_started_at
        if self.playback_queue.requested is not None and elapsed >= QUEUE_CONFIRM_WARNING_S:
            self._status_message = "Playback not confirmed. Open YouTube Music; Next (n) to retry."
            self._status_level = "warn"
        else:
            self._status_message = "Playback requested - awaiting Android state."
            self._status_level = "info"

    async def _observe(self, raw: str, *, report_observed_state: bool = False) -> None:
        title_hint = self._playback_request_expected_title or self._active_queue_observed_title
        track = _parse_media_session(raw, title_hint=title_hint)
        head = self.playback_queue.peek()
        if (
            self.playback_queue.native_id
            and head
            and "," in head.title
            and track
            and not self._playback_request_pending
            and _normalized_title(track.title) != title_hint
        ):
            track = _parse_media_session(raw, title_hint=head.title)
        self._last_track = track
        self.clock.observe(track, monotonic())
        self._observe_artwork(track)

        if self._playback_request_pending and self.playback_queue.requested is not None:
            self._show_pending_request()

        if track is None:
            self._set_playback_state("No active media", "info")
            self._emit()
            await self._advance_queue_after_track_update(None)
            return

        if track.has_playback_state:
            state = track.state.value
            level = "ok" if track.is_playing else ("warn" if track.state is PlaybackState.BUFFERING else "info")
            self._set_playback_state(f"{state} - reported by Android", level)
            if self._playback_request_pending:
                if actionable(track) and self._playback_request_expected_title == _normalized_title(track.title):
                    if self._art_candidate is not None:
                        self._confirm_track_item(self._art_candidate, track)
                        self._art_candidate = None
                    self._clear_playback_request()
                    self._status_message = "Playing confirmed by Android."
                    self._status_level = "ok"
                    if self.playback_queue.requested is not None:
                        self.playback_queue.requested = None
                        if not await self._save_confirmed_queue():
                            return
                elif self.playback_queue.requested is None:
                    self._status_message = "Playback requested - awaiting Android state."
                    self._status_level = "info"
            else:
                if actionable(track) and self._confirmed_item is None:
                    matched = self._match_known_item(track)
                    if matched is not None:
                        self._confirm_track_item(matched, track)
                if report_observed_state:
                    self._status_message = f"Android media status refreshed: {state}."
                    self._status_level = "info"
        else:
            self._set_playback_state("Playback state unavailable", "warn")

        self._emit()
        await self._advance_queue_after_track_update(track)

    # ── Cover art & duration observation (non-blocking) ───────

    def _effective_track_duration(self) -> float:
        track = self._last_track
        if track is None:
            return 0.0
        if track.duration_s > 0:
            return track.duration_s
        if self._confirmed_item is not None:
            dur = _duration_seconds(self._confirmed_item.duration)
            if dur > 0:
                return dur
        if (
            self._active_queued_item is not None
            and _normalized_title(self._active_queued_item.title) == _normalized_title(track.title)
        ):
            dur = _duration_seconds(self._active_queued_item.duration)
            if dur > 0:
                return dur
        return self._resolved_duration_s

    @staticmethod
    def _item_richness(item: MusicItem) -> tuple[int, int, int]:
        return (
            1 if item.type is MusicItemType.SONG else 0,
            1 if item.thumbnail_url else 0,
            1 if _duration_seconds(item.duration) > 0 else 0,
        )

    def _remember_items(self, items: list[MusicItem]) -> None:
        for item in items:
            if item.type not in (MusicItemType.SONG, MusicItemType.VIDEO) or not is_youtube_video_id(item.video_id):
                continue
            vid = item.video_id
            assert vid is not None
            existing = self._known_items.get(vid)
            if existing is not None and self._item_richness(existing) > self._item_richness(item):
                continue
            self._known_items[vid] = item
            title_key = _normalized_title(item.title)
            ids = self._known_by_title.setdefault(title_key, [])
            if vid not in ids:
                ids.append(vid)
        while len(self._known_items) > 512:
            oldest_vid = next(iter(self._known_items))
            removed = self._known_items.pop(oldest_vid)
            tkey = _normalized_title(removed.title)
            ids = self._known_by_title.get(tkey)
            if ids:
                if oldest_vid in ids:
                    ids.remove(oldest_vid)
                if not ids:
                    self._known_by_title.pop(tkey, None)

    def _match_known_item(self, track: TrackInfo) -> MusicItem | None:
        title_key = _normalized_title(track.title)
        candidates: list[MusicItem] = []
        if self._active_queued_item is not None:
            candidates.append(self._active_queued_item)
        candidates.extend(self.playback_queue.items)
        for vid in self._known_by_title.get(title_key, ()):
            known = self._known_items.get(vid)
            if known is not None:
                candidates.append(known)
        matches = [
            item
            for item in candidates
            if is_youtube_video_id(item.video_id)
            and _normalized_title(item.title) == title_key
            and _artists_match(item.subtitle, track.artist)
        ]
        if not matches:
            return None
        return max(matches, key=self._item_richness)

    def _observe_artwork(self, track: TrackInfo | None) -> None:
        identity = (track.package, track.title, track.artist, track.album) if track else None
        if identity != self._art_identity:
            self._art_identity = identity
            self._art_video_id = None
            self._confirmed_item = None
            self._resolved_duration_s = 0.0
            if self._duration_task is not None and not self._duration_task.done():
                self._duration_task.cancel()
            self._duration_task = None
            self._art_theme = crc32(f"{track.title}\0{track.artist}".encode("utf-8", "replace")) if track else 0
            print_idx = self._art_theme % len(PRINTS)
            self._cover = fallback_sleeve(print_idx)
            self._cover_key = ("print", print_idx)

    def _confirm_track_item(self, item: MusicItem, track: TrackInfo | None) -> None:
        if (
            not track
            or track.package not in (None, YTMUSIC_PACKAGE)
            or track.state is not PlaybackState.PLAYING
            or not is_youtube_video_id(item.video_id)
            or _normalized_title(item.title) != _normalized_title(track.title)
            or not _artists_match(item.subtitle, track.artist)
        ):
            return
        self._confirmed_item = item
        self._confirm_artwork(item, track)
        if track.duration_s == 0.0 and _duration_seconds(item.duration) == 0.0 and self._resolved_duration_s == 0.0:
            self._start_duration_lookup(item, self._art_identity)

    def _confirm_artwork(self, item: MusicItem, track: TrackInfo | None) -> None:
        if (
            not track
            or track.package not in (None, YTMUSIC_PACKAGE)
            or track.state is not PlaybackState.PLAYING
            or not is_youtube_video_id(item.video_id)
            or self._art_video_id == item.video_id
            or _normalized_title(item.title) != _normalized_title(track.title)
            or not _artists_match(item.subtitle, track.artist)
        ):
            return
        if self._art_video_id is not None:
            print_idx = self._art_theme % len(PRINTS)
            self._cover = fallback_sleeve(print_idx)
            self._cover_key = ("print", print_idx)
        self._art_video_id = item.video_id
        identity = self._art_identity
        if self._art_task is not None and not self._art_task.done():
            self._art_task.cancel()
        self._art_task = asyncio.create_task(self._load_artwork(item, identity))

    async def _load_artwork(self, item: MusicItem, identity: tuple[Any, ...] | None) -> None:
        try:
            cover = await asyncio.to_thread(_load_cover_sync, item)
        except (OSError, ValueError):
            return
        if cover is not None and not self._closed and self._art_identity == identity and self._art_video_id == item.video_id:
            self._cover = cover
            self._cover_key = ("cover", item.video_id)
            self._emit()

    def _start_duration_lookup(self, item: MusicItem, identity: tuple[Any, ...] | None) -> None:
        resolver = getattr(self.ytmusic_service, "song_duration_sync", None)
        if resolver is None or not is_youtube_video_id(item.video_id):
            return
        if self._duration_task is not None and not self._duration_task.done():
            self._duration_task.cancel()
        self._duration_task = asyncio.create_task(self._resolve_duration(resolver, item.video_id, identity))

    async def _resolve_duration(
        self,
        resolver: Callable[[str], float],
        video_id: str | None,
        identity: tuple[Any, ...] | None,
    ) -> None:
        if not video_id:
            return
        try:
            seconds = await asyncio.to_thread(resolver, video_id)
        except Exception:
            return
        if seconds > 0 and not self._closed and self._art_identity == identity:
            self._resolved_duration_s = float(seconds)
            self._emit()

    # ── Queue handoff state machine ───────────────────────────

    def _reset_queue_tracking(self, item: MusicItem | None = None) -> None:
        self._cancel_queue_handoff()
        self._reset_observation(item, self._last_track)

    def _cancel_queue_handoff(self) -> None:
        task = self._queue_handoff_task
        self._queue_handoff_task = None
        self._queue_handoff_anchor = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _save_confirmed_queue(self) -> bool:
        self._queue_launch_in_progress = True
        generation = self._generation
        try:
            await self.save_queue(self._device)
            if self._current(generation):
                self._refresh_queue_browser_if_open()
                self._emit()
            return self._current(generation)
        finally:
            self._queue_launch_in_progress = False

    def _schedule_queue_handoff(self, track: TrackInfo) -> None:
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
            asyncio.get_running_loop().time() - confirmed_at if confirmed_at is not None else 0.0
        )
        minimum_delay_s = max(0.0, QUEUE_MIN_CONFIRMED_PLAY_S - confirmed_elapsed_s)
        lead_s = QUEUE_HANDOFF_LEAD_S
        if not track.duration_s and track.updated_ms is not None and track.sampled_uptime_s is not None:
            lead_s = max(lead_s, min(QUEUE_CATALOGUE_LEAD_S, duration_s * 0.01))
        delay_s = max(minimum_delay_s, remaining_s - lead_s)
        observed_title = self._active_queue_observed_title
        generation = self._generation

        async def handoff() -> None:
            try:
                await asyncio.sleep(delay_s)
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
        self._emit()

    async def _advance_queue_after_track_update(self, track: TrackInfo | None) -> None:
        if not self._online() or self._queue_launch_in_progress:
            return
        decision = self._decide(track, asyncio.get_running_loop().time(), QUEUE_MIN_CONFIRMED_PLAY_S)
        if decision is Decision.ARM and track is not None:
            task = self._queue_handoff_task
            anchor = self._queue_handoff_anchor
            if (
                task is None
                or task.done()
                or anchor is None
                or abs(track.position_s - anchor.position_s) > 0.5
                or (track.duration_s and track.duration_s != anchor.duration_s)
                or (anchor.sampled_uptime_s is None and track.sampled_uptime_s is not None)
                or track.updated_ms != anchor.updated_ms
                or track.speed != anchor.speed
            ):
                self._cancel_queue_handoff()
                self._schedule_queue_handoff(track)
            return
        self._cancel_queue_handoff()
        candidate = self._active_queue_end_candidate_title
        if decision is Decision.HOLD and candidate and self.playback_queue.peek() is not None:
            generation = self._generation

            async def confirm_change() -> None:
                try:
                    await asyncio.sleep(QUEUE_END_RECHECK_S)
                    if self._current(generation) and self._active_queue_end_candidate_title == candidate:
                        await self.refresh_status()
                except asyncio.CancelledError:
                    return

            if self._recheck_task is not None and not self._recheck_task.done():
                self._recheck_task.cancel()
            self._recheck_task = asyncio.create_task(confirm_change())
        if decision is Decision.ADVANCE:
            head = self.playback_queue.peek()
            if (
                self.playback_queue.native_id
                and head
                and track
                and track.package == YTMUSIC_PACKAGE
                and _normalized_title(track.title) == _normalized_title(head.title)
            ):
                self.playback_queue.dequeue()
                self._reset_queue_tracking(head)
                self._confirm_track_item(head, track)
                self._decide(track, asyncio.get_running_loop().time(), QUEUE_MIN_CONFIRMED_PLAY_S)
                if await self._save_confirmed_queue():
                    self._schedule_queue_handoff(track)
                return
            self._reset_queue_tracking()
            if self.playback_queue.peek() is not None:
                await self._play_next_queued_track()
            else:
                self._refresh_queue_browser_if_open()
                self._emit()

    # ── Playback commands ─────────────────────────────────────

    async def _request_playback(
        self,
        item: MusicItem,
        *,
        dequeue: bool = False,
        collection: list[MusicItem] | None = None,
        playlist: list[MusicItem] | None = None,
        native_id: str | None = None,
    ) -> bool:
        if self._queue_launch_in_progress or not self._online():
            return False
        assert item.video_id is not None
        self._queue_launch_in_progress = True
        self._generation += 1
        generation = self._generation
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        self._set_status("Opening YouTube Music...")
        try:
            options = {"playlist_id": native_id} if native_id else {}
            await asyncio.to_thread(
                media_open_youtube_music_track,
                self._client_for_device(),
                item.video_id,
                **options,
            )
        except Exception as exc:
            if self._current(generation):
                if isinstance(exc, (MediaError, OSError, subprocess.SubprocessError)):
                    await self._connection_lost(exc)
                    if authentication_failed(exc):
                        return False
                prefix = "adb" if dequeue or collection is not None else "Unable to open item"
                self._set_status(f"Error: {prefix}: {exc}", "error")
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
            if dequeue or collection is not None:
                await self.save_queue(self._device)
                if not self._current(generation):
                    return False
            self._set_playback_request(item)
            self._art_candidate = item
            self._remember_items([item])
            self._request_started_at = asyncio.get_running_loop().time()
            self._show_pending_request()
            self._refresh_queue_browser_if_open()
            self._emit()
            if not self._current(generation):
                return False
        finally:
            self._queue_launch_in_progress = False
        await self.refresh_status()
        return self._current(generation)

    async def _play_next_queued_track(self) -> bool:
        if self._queue_launch_in_progress or not self._online():
            return False
        item = self.playback_queue.requested or self.playback_queue.peek()
        if item is None:
            return False
        if not is_youtube_video_id(item.video_id):
            self._set_status("Error: Queued item has no playable video ID.", "error")
            return False
        return await self._request_playback(item, dequeue=True, native_id=self.playback_queue.native_id)

    async def _run_media_command(self, operation: Callable[[AdbClient], str], *, changes_playback: bool = True) -> bool:
        if not self._online() or self._queue_launch_in_progress:
            return False
        if changes_playback:
            self._queue_launch_in_progress = True
            self._generation += 1
            self._cancel_queue_handoff()
        generation = self._generation
        try:
            self._set_status("Sending command to Android...")
            message = await asyncio.to_thread(operation, self._client_for_device())
        except Exception as exc:
            if self._current(generation):
                await self._connection_lost(exc)
            return False
        finally:
            if changes_playback:
                self._queue_launch_in_progress = False
        if self._current(generation):
            self._set_status(f"Command sent: {message}")
            if changes_playback:
                await self.refresh_status()
            return True
        return False

    async def play_pause(self) -> bool:
        """Toggle Android play/pause, or launch the head of the queue if no media is active."""
        if not self._online():
            self._set_status("Connect an Android device first.", "warn")
            return False
        if self._last_track is None and (self.playback_queue.requested or self.playback_queue.peek()):
            return await self._play_next_queued_track()
        return await self._run_media_command(media_play_pause)

    async def stop_command(self) -> bool:
        """Pause active Android playback and disarm local queue auto-advance."""
        if not self._online():
            self._set_status("Connect an Android device first.", "warn")
            return False
        self.playback_queue.restore_request()
        self._reset_queue_tracking()
        self._clear_playback_request()
        await self.save_queue(self._device)
        self._refresh_queue_browser_if_open()
        if self._last_track is not None and self._last_track.is_playing:
            return await self._run_media_command(media_play_pause)
        self._set_status("Stopped | Queue handoff disarmed.")
        return True

    async def prev_track(self) -> bool:
        return await self._run_media_command(media_prev_track)

    async def next_track(self) -> bool:
        if self._queue_launch_in_progress:
            return False
        if self.playback_queue.requested is not None or self.playback_queue.peek() is not None:
            return await self._play_next_queued_track()
        return await self._run_media_command(media_next_track)

    async def _adjust_volume_locked(self, direction: str, steps: int) -> bool:
        clamped = min(steps, 15)
        ok = await self._run_media_command(
            lambda client: media_adjust_volume(client, direction, steps=clamped),
            changes_playback=False,
        )
        if not ok:
            self._volume_revision += 1
            self._emit()
            return False
        # Trust Android's reported stream volume when readable; only estimate on fallback.
        refreshed = await self._refresh_volume()
        if not refreshed and self._volume_level is not None and self._volume_max is not None:
            delta = clamped if direction == "up" else -clamped
            self._volume_level = max(0, min(self._volume_max, self._volume_level + delta))
        self._volume_revision += 1
        if self._volume_level is not None and self._volume_max is not None:
            self._status_message = f"Volume: {self._volume_level}/{self._volume_max}"
            self._status_level = "info"
        self._emit()
        return True

    async def adjust_volume(self, direction: str, steps: int = 1) -> bool:
        if steps < 1:
            return True
        async with self._volume_lock:
            return await self._adjust_volume_locked(direction, steps)

    async def set_volume_fraction(self, fraction: float) -> bool:
        """Map a Winamp volume slider position (0.0..1.0) to bounded ADB volume steps."""
        if not self._online():
            self._volume_revision += 1
            self._emit()
            return False
        frac = max(0.0, min(1.0, fraction))
        async with self._volume_lock:
            if not self._online():
                self._volume_revision += 1
                self._emit()
                return False
            if self._volume_level is not None and self._volume_max is not None and self._volume_max > 0:
                target = round(frac * self._volume_max)
                delta = target - self._volume_level
                if delta == 0:
                    self._volume_revision += 1
                    self._emit()
                    return True
                direction = "up" if delta > 0 else "down"
                return await self._adjust_volume_locked(direction, abs(delta))
            direction = "up" if frac >= 0.5 else "down"
            return await self._adjust_volume_locked(direction, 1)

    # ── Queue management ──────────────────────────────────────

    def _queue_state(self) -> BrowserState:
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
            message="" if active_items or pending_items else "Local queue is empty. Queue songs from the Media Library.",
        )

    def _refresh_queue_browser_if_open(self) -> None:
        previous = self.navigator.current_state
        if previous.kind is BrowserViewType.QUEUE:
            state = self._queue_state()
            state.selected_index = min(previous.selected_index, max(0, len(state.items) - 1))
            if previous != state:
                self.navigator.replace(state)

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
        self._remember_items(items)
        await self.save_queue(self._device)
        self._refresh_queue_browser_if_open()
        self._emit()

    async def add_item_to_queue(self, item: MusicItem) -> bool:
        if self._device is None:
            self._set_status("Connect a device first to manage its queue.", "warn")
            return False
        if self._queue_launch_in_progress:
            return False
        if item.type not in (MusicItemType.SONG, MusicItemType.VIDEO) or not is_youtube_video_id(item.video_id):
            self._set_status("Only playable songs and videos can be queued.", "warn")
            return False
        await self._append_pending([item])
        self._set_status(f"Added to queue ({len(self.playback_queue.items)}): {item.title}")
        return True

    async def add_selected_to_queue(self, index: int | None = None) -> bool:
        state = self.navigator.current_state
        if index is not None and 0 <= index < len(state.items):
            state.selected_index = index
        item = state.selected_item
        if item is None:
            return False
        return await self.add_item_to_queue(item)

    def _playable_collection_items(self, items: list[MusicItem]) -> tuple[list[MusicItem], int]:
        playable = [
            item
            for item in items
            if item.type in (MusicItemType.SONG, MusicItemType.VIDEO) and is_youtube_video_id(item.video_id)
        ]
        return playable, len(items) - len(playable)

    async def add_collection_to_queue(self) -> bool:
        if self._device is None:
            self._set_status("Connect a device first to queue a collection.", "warn")
            return False
        if self._queue_launch_in_progress:
            return False
        state = self.navigator.current_state
        if state.kind not in (BrowserViewType.ALBUM, BrowserViewType.PLAYLIST):
            return False
        playable, unavailable = self._playable_collection_items(state.items)
        if not playable:
            self._set_status("This collection has no playable tracks.", "warn")
            return False
        await self._append_pending(playable)
        skipped = f"; skipped {unavailable} unavailable" if unavailable else ""
        self._set_status(f"Added {len(playable)} track(s) to queue{skipped}.", "ok")
        return True

    async def remove_queue_item(self, pending_index: int) -> bool:
        if self._queue_launch_in_progress:
            return False
        removed = self.playback_queue.remove(pending_index)
        if removed is None:
            return False
        await self.save_queue(self._device)
        self._refresh_queue_browser_if_open()
        self._set_status(f"Removed from queue: {removed.title}")
        return True

    async def move_queue_item(self, source_index: int, target_index: int) -> bool:
        if self._queue_launch_in_progress:
            return False
        if not self.playback_queue.move(source_index, target_index):
            return False
        await self.save_queue(self._device)
        self._refresh_queue_browser_if_open()
        self._emit()
        return True

    async def clear_queue(self) -> bool:
        if self._queue_launch_in_progress or not self.playback_queue.items:
            return False
        while self.playback_queue.items:
            self.playback_queue.remove(len(self.playback_queue.items) - 1)
        await self.save_queue(self._device)
        self._refresh_queue_browser_if_open()
        self._set_status("Cleared pending queue.")
        return True

    async def play_queue_item(self, pending_index: int) -> bool:
        """Play a specific pending item immediately and keep the rest of the queue intact."""
        if self._queue_launch_in_progress or not self._online():
            return False
        if not 0 <= pending_index < len(self.playback_queue.items):
            return False
        if self.playback_queue.requested is not None:
            self.playback_queue.restore_request()
            pending_index += 1
        if pending_index > 0:
            self.playback_queue.move(pending_index, 0)
        return await self._play_next_queued_track()

    async def _start_album_playback(
        self,
        title: str,
        collection_tracks: list[MusicItem],
        *,
        playlist_index: int | None = None,
    ) -> bool:
        if self._device is None:
            self._set_status("Error: No device connected.", "error")
            return False
        state = self.navigator.current_state
        native_id = None
        if state.kind is BrowserViewType.PLAYLIST and state.items is collection_tracks:
            key = state.library_key or ""
            candidate = key.removeprefix("playlist:") if key.startswith("playlist:") else state.playlist_id
            if (
                is_youtube_playlist_id(candidate)
                and not key.startswith("previous:")
                and len({row.video_id for row in collection_tracks}) == len(collection_tracks)
                and all(is_youtube_video_id(row.video_id) for row in collection_tracks)
            ):
                native_id = candidate
        playlist = collection_tracks if playlist_index is not None or native_id else None
        if playlist_index is not None:
            collection_tracks = collection_tracks[playlist_index:]
        tracks, unavailable = self._playable_collection_items(collection_tracks)
        if not tracks:
            self._set_status("This collection has no playable tracks.", "warn")
            return False
        first, *remaining = tracks
        assert first.video_id is not None
        if not await self._request_playback(first, collection=remaining, playlist=playlist, native_id=native_id):
            return False
        skipped = f"; skipped {unavailable} unavailable" if unavailable else ""
        self._set_status(f"Requested collection playback: {title} ({len(tracks)} tracks{skipped}).")
        return True

    async def play_collection(self) -> bool:
        state = self.navigator.current_state
        if state.kind not in (BrowserViewType.ALBUM, BrowserViewType.PLAYLIST):
            return False
        return await self._start_album_playback(state.title, state.items)

    # ── Catalogue & Library navigation ────────────────────────

    async def search(self, query: str) -> None:
        self._search_generation += 1
        generation = self._search_generation
        self._browser_loading = True
        self.navigator.replace(
            BrowserState(BrowserViewType.SEARCH, f"Search: {query}", message="Searching YouTube Music...")
        )
        self._set_status("Searching YouTube Music...")
        try:
            items = await self.ytmusic_service.search(query)
        except Exception as exc:
            if generation == self._search_generation:
                self._browser_loading = False
                message = f"Error: YouTube Music: {exc}"
                self.navigator.current_state.message = message
                self._set_status(message, "error")
            return
        if generation != self._search_generation:
            return
        self._browser_loading = False
        self._remember_items(items)
        msg = f"{len(items)} result(s)." if items else "No results found."
        self.navigator.replace(BrowserState(BrowserViewType.SEARCH, f"Search: {query}", items, message=msg))
        self._set_status(f"Search complete: {len(items)} result(s).")

    async def open_home(self) -> None:
        self._browser_loading = True
        self._set_status("Loading YouTube Music Home...")
        try:
            sections = await self.ytmusic_service.home()
        except Exception as exc:
            self._browser_loading = False
            self._set_status(f"Error: YouTube Music Home: {exc}", "error")
            return
        self._browser_loading = False
        items = [item for section in sections for item in section.items]
        self._remember_items(items)
        self.navigator = BrowserNavigator(
            BrowserState(
                BrowserViewType.HOME,
                "Home",
                items,
                metadata=sections,
                message=f"{len(sections)} section(s).",
            )
        )
        self._set_status(f"Home loaded: {len(sections)} section(s).")

    def _takeout_notice(self) -> str:
        library = self.takeout_library
        if not library.available:
            return "No Takeout snapshot. Open Sync & Takeout or run ytmusic-connect import-takeout."
        if not getattr(library, "compatible", True):
            return "Takeout snapshot is outdated. Open Sync & Takeout to refresh."
        return ""

    async def open_library(self) -> None:
        snapshot = self.online_snapshot
        if snapshot:
            ready = not await asyncio.to_thread(self._takeout_notice)
            self.navigator = BrowserNavigator(library_ui.view(snapshot, "root", takeout=ready))
            self._emit()
            return
        notice = await asyncio.to_thread(self._takeout_notice)
        sections = [] if notice else list(await asyncio.to_thread(self.takeout_library.root_sections))
        saved = MusicItem(
            MusicItemType.COLLECTION,
            "Saved albums",
            "From your YouTube Music account",
            source="account",
            local_id="saved-albums",
        )
        sections.insert(1, MusicSection("YouTube Music - Online", [saved]))
        items = [item for section in sections for item in section.items]
        self.navigator = BrowserNavigator(
            BrowserState(
                BrowserViewType.LIBRARY,
                "My Library",
                items,
                metadata=sections,
                message=notice,
                library_key="root",
            )
        )
        self._emit()

    async def open_playlists(self) -> None:
        if self.online_snapshot:
            self.navigator = BrowserNavigator(library_ui.view(self.online_snapshot, "playlists"))
            self._emit()
            return
        notice = await asyncio.to_thread(self._takeout_notice)
        items = [] if notice else await asyncio.to_thread(self.takeout_library.playlists)
        sections = [MusicSection("Playlists", items)]
        self.navigator = BrowserNavigator(
            BrowserState(
                BrowserViewType.LIBRARY,
                "My Playlists",
                items,
                metadata=sections,
                message=notice,
                library_key="playlists",
            )
        )
        self._emit()

    async def open_queue_browser(self) -> None:
        state = self._queue_state()
        if self.navigator.current_state.kind is BrowserViewType.QUEUE:
            self.navigator.replace(state)
        else:
            self.navigator.open_child(state)
        self._emit()

    async def go_back(self) -> bool:
        if self.navigator.back():
            self._emit()
            return True
        return False

    async def _load_saved_albums(self, state: BrowserState) -> None:
        try:
            state.items = await self.ytmusic_service.library_albums()
            state.message = "" if state.items else "No saved albums returned by YouTube Music."
        except YTMusicOAuthRequestRejected:
            state.message = "YouTube rejected account access. Go back to return to your library."
        except YTMusicAuthenticationRequired:
            state.message = (
                "Legacy OAuth not configured (ytmusic-connect yt-auth). "
                "For normal library sync, open Sync tab for Takeout or run 'ytmusic-connect library login'."
            )
        except Exception as exc:
            log_failure("saved albums", exc)
            state.message = "Saved albums unavailable. Go back and reopen to retry."
        if not self._closed and self.navigator.current_state is state:
            self._emit()

    async def _activate_takeout_item(self, item: MusicItem) -> bool:
        library = self.takeout_library
        if item.type is MusicItemType.COLLECTION:
            loaders = {
                "songs": ("Songs", library.songs),
                "albums": ("Album groups", library.albums),
                "artists": ("Artists", library.artists),
                "playlists": ("My Playlists", library.playlists),
            }
            collection = loaders.get(item.local_id or "")
            if collection is None:
                self._set_status("Unknown Takeout collection.", "warn")
                return True
            title, loader = collection
            entries = await asyncio.to_thread(loader)
            self._remember_items(entries)
            self.navigator.open_child(BrowserState(BrowserViewType.LIBRARY, title, entries))
            self._emit()
            return True
        if item.type is MusicItemType.ALBUM and item.local_id:
            tracks = await asyncio.to_thread(library.album_tracks, item.local_id)
            self._remember_items(tracks)
            self.navigator.open_child(BrowserState(BrowserViewType.ALBUM, item.title, tracks))
            self._emit()
            return True
        if item.type is MusicItemType.ARTIST and item.local_id:
            tracks = await asyncio.to_thread(library.artist_tracks, item.local_id)
            self._remember_items(tracks)
            self.navigator.open_child(BrowserState(BrowserViewType.ARTIST, item.title, tracks))
            self._emit()
            return True
        if item.type is MusicItemType.PLAYLIST and item.local_id:
            tracks = await asyncio.to_thread(library.playlist_tracks, item.local_id)
            self._remember_items(tracks)
            self.navigator.open_child(
                BrowserState(BrowserViewType.PLAYLIST, item.title, tracks, playlist_id=item.local_id)
            )
            self._emit()
            return True
        return False

    async def activate_browser_item(self, index: int) -> None:
        state = self.navigator.current_state
        if not 0 <= index < len(state.items):
            return
        state.selected_index = index
        item = state.items[index]
        if self._activating:
            return
        self._activating = True
        try:
            if item.source == "online" and item.type not in (MusicItemType.SONG, MusicItemType.VIDEO):
                if item.local_id == "takeout":
                    sections = await asyncio.to_thread(self.takeout_library.root_sections)
                    child = BrowserState(
                        BrowserViewType.LIBRARY,
                        "Google Takeout",
                        [i for s in sections for i in s.items],
                        metadata=sections,
                    )
                elif item.local_id and self.online_snapshot:
                    child = library_ui.view(self.online_snapshot, item.local_id, title=item.title)
                else:
                    return
                self.navigator.open_child(child)
                self._emit()
                return
            if item.source == "account" and item.local_id == "saved-albums":
                child = BrowserState(BrowserViewType.LIBRARY, item.title, message="Loading saved albums...")
                self.navigator.open_child(child)
                self._emit()
                if self._saved_albums_task is not None and not self._saved_albums_task.done():
                    self._saved_albums_task.cancel()
                self._saved_albums_task = asyncio.create_task(self._load_saved_albums(child))
                return
            if item.source == TakeoutLibrary.source and await self._activate_takeout_item(item):
                return
            if item.type in (MusicItemType.SONG, MusicItemType.VIDEO):
                if not is_youtube_video_id(item.video_id):
                    self._set_status("This item has no playable video ID.", "error")
                    return
                if self._device is None:
                    self._set_status("Connect a device first to play tracks.", "warn")
                    return
                if state.kind is BrowserViewType.PLAYLIST and (
                    state.library_key is None or state.library_key.removeprefix("previous:").startswith("playlist:")
                ):
                    await self._start_album_playback(state.title, state.items, playlist_index=index)
                else:
                    await self._request_playback(item)
                return
            if item.type is MusicItemType.ALBUM and item.browse_id:
                self._browser_loading = True
                self._emit()
                tracks = await self.ytmusic_service.album(item.browse_id)
                self._browser_loading = False
                self._remember_items(tracks)
                self.navigator.open_child(BrowserState(BrowserViewType.ALBUM, item.title, tracks))
                self._emit()
                return
            if item.type is MusicItemType.ARTIST and item.browse_id:
                self._browser_loading = True
                self._emit()
                sections = await self.ytmusic_service.artist(item.browse_id)
                self._browser_loading = False
                tracks = [track for section in sections for track in section.items]
                self._remember_items(tracks)
                self.navigator.open_child(
                    BrowserState(BrowserViewType.ARTIST, item.title, tracks, metadata=sections)
                )
                self._emit()
                return
            if item.type is MusicItemType.PLAYLIST and (item.playlist_id or item.browse_id):
                self._browser_loading = True
                self._emit()
                tracks = await self.ytmusic_service.playlist(item.playlist_id or item.browse_id or "")
                self._browser_loading = False
                self._remember_items(tracks)
                self.navigator.open_child(
                    BrowserState(BrowserViewType.PLAYLIST, item.title, tracks, playlist_id=item.playlist_id)
                )
                self._emit()
                return
            self._set_status("This result type is not yet supported.", "warn")
        except YTMusicError as exc:
            self._browser_loading = False
            self._set_status(f"Error: YouTube Music: {exc}", "error")
        except Exception as exc:
            self._browser_loading = False
            self._set_status(f"Error: Unable to open item: {exc}", "error")
        finally:
            self._activating = False

    # ── Online library sync & Takeout enrichment ──────────────

    def start_library_sync(self, *, manual: bool = False) -> None:
        if self._library_task is None or self._library_task.done():
            self._library_task = asyncio.create_task(self._run_library_sync(manual))

    async def _library_sync_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(online.INTERVAL)
            if not self._closed:
                self.start_library_sync()

    async def _publish_library(self, snapshot: online.Snapshot | None) -> None:
        previous = self.online_snapshot
        self.online_snapshot = snapshot
        if previous is snapshot:
            return
        if snapshot is None:
            if previous is not None and self.navigator.current_state.library_key:
                await self.open_library()
            return
        if previous and previous.profile != snapshot.profile and self.navigator.current_state.library_key:
            await self.open_library()
            return
        ready = not await asyncio.to_thread(self._takeout_notice)
        nav = self.navigator
        nav.history = [library_ui.refreshed(s, snapshot, ready) for s in nav.history]
        updated = library_ui.refreshed(nav.current_state, snapshot, ready)
        if updated != nav.current_state:
            nav.replace(updated)
        self._emit()

    async def _run_library_sync(self, manual: bool) -> None:
        try:
            enabled = await asyncio.to_thread(browser_session.enabled)
            self._online_enabled = enabled
            if not enabled:
                await self._publish_library(None)
                self.library_status = ""
                if manual:
                    self._set_status(online.LOGIN, "warn")
                else:
                    self._emit()
                return
            local = await asyncio.to_thread(online.cached)
            if (
                not self.online_snapshot
                or not local
                or local.profile != self.online_snapshot.profile
                or local.timestamp != self.online_snapshot.timestamp
            ):
                await self._publish_library(local)
            self.library_status = "Updating..."
            self._emit()
            snapshot = await asyncio.to_thread(online.sync, self._stop_enrichment.is_set)
            await self._publish_library(snapshot)
            self.library_status = snapshot.summary
            if manual:
                self._set_status(f"YouTube Music synced: {snapshot.summary}", "ok")
            else:
                self._emit()
        except browser_session.SignInRequired:
            self.library_status = "Sign in: ytmusic-connect library login"
            self._emit()
        except browser_session.SessionError as exc:
            self.library_status = str(exc)
            self._emit()
        except Exception as exc:
            log_failure("library sync", exc)
            self.library_status = "Update failed | Retry sync"
            self._emit()

    def start_enrichment(self) -> None:
        self._enrichment_requested = True
        if self._metadata_enrichment_task is None or self._metadata_enrichment_task.done():
            self._metadata_enrichment_task = asyncio.create_task(self._run_enrichment())

    async def _run_enrichment(self) -> None:
        while self._enrichment_requested and not self._closed:
            self._enrichment_requested = False
            await self._enrich_takeout_metadata()

    async def _enrich_takeout_metadata(self) -> None:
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

    async def refresh_takeout_status(self) -> None:
        library = self.takeout_library
        if isinstance(library, TakeoutLibrary):
            label = await asyncio.to_thread(takeout_sync.sync_label, library)
            available = await asyncio.to_thread(lambda: library.available)
            self._takeout_label = label
            self._takeout_available = available
            self._emit()

    async def _takeout_refresh_loop(self) -> None:
        await self.refresh_takeout_status()
        while not self._closed:
            await asyncio.sleep(TAKEOUT_REFRESH_INTERVAL_S)
            if not self._closed:
                await self.refresh_takeout_status()

    async def discover_takeout_exports(self) -> tuple[list[Path], str]:
        roots = await asyncio.to_thread(takeout_sync.discover_exports)
        imported = await asyncio.to_thread(lambda: getattr(self.takeout_library, "imported_at", None))
        header = f"Google Takeout - {takeout_sync.format_date(imported)}"
        return roots, header

    async def preview_takeout_export(self, source: Path) -> tuple[TakeoutImportReport | None, str]:
        try:
            report = await asyncio.to_thread(preview_takeout, source, self.takeout_library.database)
        except TakeoutImportError as exc:
            return None, str(exc)
        return report, takeout_sync.describe(report)

    async def apply_takeout_export(self, report: TakeoutImportReport) -> tuple[TakeoutImportReport | None, str]:
        try:
            result = await asyncio.to_thread(
                import_takeout,
                report.source,
                self.takeout_library.database,
                expected=report,
            )
        except TakeoutImportError as exc:
            return None, str(exc)
        self.start_enrichment()
        await self.refresh_takeout_status()
        if self.navigator.current_state.kind is BrowserViewType.LIBRARY:
            await self.open_library()
        summary = (
            f"Takeout synced | Songs: +{len(result.added_songs)} -{len(result.removed_songs)} | "
            f"{result.updated_song_count} updated"
        )
        self._set_status(summary, "ok")
        return result, summary


class AsyncControllerThread:
    """Runs a dedicated asyncio loop in a background thread for Tkinter."""

    def __init__(self, backend: GuiBackend) -> None:
        self.backend = backend
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = Event()
        self._thread = Thread(target=self._run, name="ytmusic-gui-loop", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=5.0)
        self.submit(self.backend.startup())

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    def submit(
        self,
        coro: Coroutine[Any, Any, _T],
        callback: Callable[[_T | None, BaseException | None], None] | None = None,
    ) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            coro.close()
            return
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        if callback is not None:
            def _done(fut: Any) -> None:
                try:
                    result = fut.result()
                except BaseException as exc:
                    callback(None, exc)
                else:
                    callback(result, None)

            future.add_done_callback(_done)

    def stop(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self.backend.shutdown(), loop)
            future.result(timeout=3.0)
        except Exception:
            pass
        loop.call_soon_threadsafe(loop.stop)
        self._thread.join(timeout=3.0)
