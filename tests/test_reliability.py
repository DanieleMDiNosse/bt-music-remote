"""Exercise the complete selector → Android boundary without a live transport."""
import asyncio
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace

import pytest
from textual.widgets import Input, Label

from ytmusic_connect import tui
from ytmusic_connect.ytmusic import MusicItem, MusicItemType

A = "192.0.2.1:31000"
B = "192.0.2.2:32000"
NEW_A = "192.0.2.1:31001"
FIRST = MusicItem(MusicItemType.SONG, "First", video_id="firstVideo1")
SECOND = MusicItem(MusicItemType.SONG, "Second", video_id="secondVideo")
METADATA = "metadata: Bundle[{TITLE=First, DURATION=650}]"
PLAYING = METADATA + "\nPlaybackState {state=PLAYING(3), position=0}"


class Monitor:
    def __init__(self, serial):
        self.serial = serial
        self.stdout = asyncio.StreamReader()
        self.returncode = None

    def terminate(self):
        self.returncode = 0
        self.stdout.feed_eof()

    async def wait(self):
        return self.returncode


class Android:
    app: tui.YTMusicConnectApp

    def __init__(self):
        self.calls = []
        self.monitors = []
        self.connected = [A, B]
        self.services = {A: "A", B: "B"}
        self.media = {A: PLAYING, B: "TITLE=Other", NEW_A: PLAYING}
        self.timeout = None
        self.block = None
        self.started = threading.Event()
        self.release = threading.Event()

    def run(self, cmd, **kwargs):
        args = cmd[1:]
        self.calls.append(args)
        if self.block in args:
            self.started.set()
            assert self.release.wait(3)
        if self.timeout in args:
            raise subprocess.TimeoutExpired(cmd, 8)
        if args == ["devices"]:
            out = "".join(f"{s}\tdevice\n" for s in self.connected)
        elif args == ["server-status"]:
            out = ""
        elif args == ["mdns", "services"]:
            out = "".join(f"adb-{name}-{s[-4:]} _adb-tls-connect._tcp {s}\n"
                          for s, name in self.services.items())
        elif args[0] == "connect":
            self.connected.append(args[1])
            out = "connected"
        else:
            assert args[0] == "-s" and args[2] == "shell"
            out = self.media[args[1]] if "dumpsys" in args else ""
        return subprocess.CompletedProcess(cmd, 0, out.encode(), b"")

    async def monitor(self, binary, *args, **kwargs):
        assert args[0] == "-s" and args[-1] == "'YouTube playerlib'"
        monitor = Monitor(args[1])
        self.monitors.append(monitor)
        return monitor

    @property
    def launches(self):
        return [args[1] for args in self.calls if "am" in args]


@pytest.fixture
def android(monkeypatch, tmp_path):
    fake = Android()
    monkeypatch.setattr(tui, "find_adb", lambda **kw: "/fake/adb")
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake.monitor)
    monkeypatch.setattr(tui, "get_local_network_prefix", lambda: [])
    monkeypatch.setattr(tui, "QUEUE_MIN_CONFIRMED_PLAY_S", 0.05)
    fake.app = tui.YTMusicConnectApp(device_aliases_path=tmp_path / "aliases.json",
                              takeout_library=SimpleNamespace(available=False))
    fake.app.device_aliases = {"adb:A": "Office", "adb:B": "Studio"}
    yield fake
    fake.release.set()


async def wait_for_passive_scan(android):
    # A busy event loop can skip a timer tick. Wait for a complete scan, not
    # just the time at which we expect the timer to have fired.
    screen = android.app.screen
    before = android.calls.count(['mdns', 'services'])
    async with asyncio.timeout(2):
        while android.calls.count(['mdns', 'services']) == before or screen._scan_lock.locked():
            await asyncio.sleep(.01)


async def switch(pilot, key):
    await pilot.press("d")
    await pilot.pause()
    assert isinstance(pilot.app.screen, tui.DeviceScreen)
    assert await pilot.click(f"#device-{key}")
    await pilot.pause()
    assert isinstance(pilot.app.screen, tui.MainScreen)


@pytest.mark.parametrize('direct', [False, True])
def test_adb_lookup_is_independent_of_launch_directory(android, monkeypatch, tmp_path, direct):
    monkeypatch.chdir(tmp_path)
    searched = []

    def locate(*, extra_dirs):
        searched.append([Path(folder).resolve() for folder in extra_dirs])
        return '/fake/adb'

    monkeypatch.setattr(tui, 'find_adb', locate)

    async def run():
        app = android.app
        if direct:
            app.ip_hint = A
        async with app.run_test() as pilot:
            if direct:
                assert app._connect_task is not None
                await asyncio.wait_for(app._connect_task, timeout=3)
            else:
                await pilot.press('1')
            await pilot.pause()
            assert android.monitors and any('dumpsys' in call for call in android.calls)
            assert searched and all(paths == [Path(tui.__file__).resolve().parents[1]] for paths in searched)

    asyncio.run(run())


def test_switch_retires_device_monitor_timer_queue_and_screen(android):
    async def run():
        app = android.app
        async with app.run_test(size=(110, 35)) as pilot:
            await pilot.press("1")
            await pilot.pause()
            depth = len(app.screen_stack)
            first = app.screen
            assert await first._start_album_playback("Album", [FIRST, SECOND])
            assert first._queue_handoff_task is not None
            await switch(pilot, "2")
            await pilot.pause(0.45)
            assert android.launches == [A]
            assert app._device.identity == "adb:B"
            assert app.screen.query_one("#dev-label", Label).render().plain == f"Connected: Studio ({B})"
            assert app.screen.query_one("#alias-input", Input).value == "Studio"
            assert [p.serial for p in android.monitors if p.returncode is None] == [B]
            assert not app.screen.playback_queue.items
            assert app.screen._active_queued_item is None
            await pilot.press("space")
            assert [args[1] for args in android.calls if "keyevent" in args] == [B]
            await switch(pilot, "1")
            assert len(app.screen_stack) == depth
            assert app._device.identity == "adb:A"
            assert app.screen.playback_queue.items == [SECOND]
            assert app.screen._queue_handoff_task is None
        assert all(m.returncode is not None for m in android.monitors)
    asyncio.run(run())


def test_selector_picks_up_late_wireless_announcement_without_rescanning_lan(android, monkeypatch):
    android.connected = []
    android.services = {}
    scans = []
    monkeypatch.setattr(tui, 'discover_local', lambda hosts: scans.append(hosts) or [])
    monkeypatch.setattr(tui, 'DISCOVERY_RETRY_DELAY', 0.3)

    async def run():
        async with android.app.run_test() as pilot:
            screen = android.app.screen
            assert screen.query_one('#device-1').disabled
            assert 'offline' in screen.query_one('#status-info', Label).render().plain
            android.services = {NEW_A: 'A'}
            await pilot.pause(.55)
            row = screen.query_one('#device-1')
            assert not row.disabled and row._device.serial == NEW_A
            assert len(scans) == 1 and not android.connected

    asyncio.run(run())


def test_selector_keeps_watching_after_empty_retry_and_tracks_port_changes(android, monkeypatch):
    android.connected = []
    android.services = {}
    scans = []
    monkeypatch.setattr(tui, 'discover_local', lambda hosts: scans.append(hosts) or [])
    monkeypatch.setattr(tui, 'DISCOVERY_RETRY_DELAY', 0.08)

    async def run():
        async with android.app.run_test() as pilot:
            screen = android.app.screen
            await wait_for_passive_scan(android)  # The first retry has missed the phone.
            assert android.calls.count(['mdns', 'services']) >= 2
            android.services = {A: 'A'}
            await wait_for_passive_scan(android)
            row = screen.query_one('#device-1')
            assert not row.disabled and 'Office' in str(row.label) and A in str(row.label)
            row.focus()
            await wait_for_passive_scan(android)
            assert screen.query_one('#device-1') is row and row.has_focus
            android.services = {NEW_A: 'A'}
            await wait_for_passive_scan(android)
            assert screen.query_one('#device-1')._device.serial == NEW_A
            assert len(scans) == 1 and not android.connected
            assert all(call in (['devices'], ['mdns', 'services']) for call in android.calls)
            await pilot.press('1')
            await pilot.pause()
            assert android.app._device.serial == NEW_A
            assert [c for c in android.calls if c[0] == 'connect'] == [['connect', NEW_A]]
            reads = android.calls.count(['devices'])
            await pilot.pause(.24)
            assert android.calls.count(['devices']) == reads

    asyncio.run(run())


def test_selector_watches_other_devices_and_preserves_pairing_guidance(android, monkeypatch):
    android.connected = [A]
    android.services = {A: 'A'}
    monkeypatch.setattr(tui, 'DISCOVERY_RETRY_DELAY', 0.08)

    def reject(client, target):
        assert target == B
        raise OSError('failed to authenticate')

    monkeypatch.setattr(tui, 'adb_connect', reject)

    async def run():
        async with android.app.run_test() as pilot:
            screen = android.app.screen
            first = screen.query_one('#device-1')
            first.focus()
            android.services = {A: 'A', B: 'B'}
            await wait_for_passive_scan(android)
            assert not screen.query_one('#device-2').disabled
            assert first.has_focus and 'CONNECTED' in str(first.label)
            await pilot.press('2')
            android.connected = []  # A changes to DISCOVERED while B still needs pairing.
            await wait_for_passive_scan(android)
            assert 'DISCOVERED' in str(screen.query_one('#device-1').label)
            assert 'p to pair' in screen.query_one('#status-info', Label).render().plain
            await pilot.press('p')
            assert isinstance(android.app.screen, tui.PairScreen)
            calls = list(android.calls)
            android.services = {A: 'A'}
            await pilot.pause(.24)
            assert android.calls == calls
            await pilot.press('escape')
            await wait_for_passive_scan(android)
            offline = screen.query_one('#device-2')
            assert offline.disabled and 'OFFLINE' in str(offline.label)
            await pilot.press('/')
            assert 'p to pair' not in screen.query_one('#status-info', Label).render().plain
            assert android.app._device is None

    asyncio.run(run())


def test_slow_background_scan_does_not_clear_rows_or_block_pairing(android, monkeypatch):
    monkeypatch.setattr(tui, 'DISCOVERY_RETRY_DELAY', 0.08)

    async def run():
        async with android.app.run_test() as pilot:
            screen = android.app.screen
            android.block = 'services'
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                reads = android.calls.count(['devices'])
                await pilot.pause(.2)
                assert android.calls.count(['devices']) == reads
                assert screen.query_one('#device-1')._device.serial == A
                await pilot.press('p')
                assert isinstance(android.app.screen, tui.PairScreen)
                android.services = {}
            finally:
                android.release.set()
            await pilot.pause(.2)
            assert screen.query_one('#device-1')._device.identity == 'adb:A'

    asyncio.run(run())


def test_refresh_distinguishes_discovery_timeout_from_phone_going_offline(android, monkeypatch):
    android.connected = []
    android.services = {B: 'B'}
    monkeypatch.setattr(tui, 'DISCOVERY_RETRY_DELAY', 0.08)

    async def run():
        async with android.app.run_test():
            screen = android.app.screen
            phone = screen.query_one('#device-1')
            assert phone._device.serial == B and not phone.disabled
            android.timeout = 'services'
            await wait_for_passive_scan(android)
            assert android.calls.count(['mdns', 'services']) > 1
            assert screen.query_one('#device-1') is phone and not phone.disabled
            android.services = {}
            android.timeout = None
            await wait_for_passive_scan(android)
            assert all(row.disabled for row in screen.query('.device-item'))
            assert 'offline' in screen.query_one('#status-info', Label).render().plain

    asyncio.run(run())


def test_passive_refresh_preserves_legacy_result_until_explicit_rescan(android, monkeypatch):
    android.connected = []
    android.services = {}
    legacy = ['192.0.2.9']
    scans = []
    monkeypatch.setattr(tui, 'discover_local', lambda hosts: scans.append(hosts) or list(legacy))
    monkeypatch.setattr(tui, 'DISCOVERY_RETRY_DELAY', 0.08)

    async def run():
        async with android.app.run_test() as pilot:
            screen = android.app.screen
            legacy.clear()
            await wait_for_passive_scan(android)
            assert android.calls.count(['mdns', 'services']) > 1
            assert len(scans) == 1 and screen.query_one('#device-1')._device.host == '192.0.2.9'
            await pilot.press('/')
            assert len(scans) == 2 and screen.query_one('#device-1').disabled

    asyncio.run(run())


def test_scan_timeout_is_retryable(android):
    async def run():
        android.timeout = "devices"
        async with android.app.run_test() as pilot:
            await pilot.pause()
            assert "/" in android.app.screen.query_one("#status-info", Label).render().plain
            android.timeout = None
            await pilot.press("/", "1")
            await pilot.pause()
            assert android.app._device.serial == A
    asyncio.run(run())


@pytest.mark.parametrize("blocked", ["dumpsys", "am"])
def test_late_completion_cannot_update_next_device(android, blocked):
    async def run():
        app = android.app
        async with app.run_test(size=(110, 35)) as pilot:
            await pilot.press("1")
            await pilot.pause()
            old = app.screen
            android.block = blocked
            task = asyncio.create_task(old._do_refresh_status() if blocked == "dumpsys" else
                                       old._start_album_playback("Album", [FIRST, SECOND]))
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                android.block = None
                await switch(pilot, "2")
            finally:
                android.release.set()
            await task
            assert app.screen._last_track.title == "Other"
            assert app.screen._active_queued_item is None
            assert not app.screen.playback_queue.items
            assert not app.screen._playback_request_pending
    asyncio.run(run())


@pytest.mark.parametrize("observation", [METADATA, METADATA + "\nother state=3", "timeout", ""])
def test_missing_or_unconfirmed_playback_disarms_handoff(android, observation):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            screen = android.app.screen
            assert await screen._start_album_playback("Album", [FIRST, SECOND])
            assert screen._queue_handoff_task is not None
            if observation == "timeout":
                android.timeout = "dumpsys"
            else:
                android.media[A] = observation
            await screen.action_refresh_status()
            await pilot.pause(0.45)
            assert android.launches == [A]
            assert screen._queue_handoff_task is None
            assert screen.playback_queue.items == [SECOND]
    asyncio.run(run())


def test_next_during_final_launch_does_not_send_native_next(android):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            screen = android.app.screen
            screen.playback_queue.enqueue(FIRST)
            android.block = "am"
            launch = asyncio.create_task(screen._play_next_queued_track())
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                await pilot.press("n")
            finally:
                android.release.set()
            assert await launch
            assert android.launches == [A]
            assert not any("keyevent" in args for args in android.calls)
    asyncio.run(run())


def test_metadata_alone_never_arms_timer(android):
    async def run():
        android.media[A] = METADATA
        async with android.app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            screen = android.app.screen
            await screen._start_album_playback("Album", [FIRST, SECOND])
            assert screen._queue_handoff_task is None
            assert screen._playback_request_pending
            assert not screen._active_queue_track_seen
    asyncio.run(run())


def test_empty_polls_do_not_skip_and_queue_cannot_be_edited_during_launch(android):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            screen = android.app.screen
            assert await screen._start_album_playback("Album", [FIRST, SECOND, FIRST])
            await pilot.pause(.08)
            android.media[A] = ""
            await screen.action_refresh_status()
            await screen.action_refresh_status()
            assert android.launches == [A]
            await screen.action_open_queue()
            android.block = "am"
            task = asyncio.create_task(screen._play_next_queued_track())
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                screen.navigator.current_state.selected_index = 0
                await screen.action_remove_selected_from_queue()
            finally:
                android.release.set()
                await task
            assert screen.playback_queue.items == [FIRST]
    asyncio.run(run())


@pytest.mark.parametrize('direct', [False, True])
def test_reconnect_only_same_identity_no_autoplay(android, monkeypatch, direct):
    monkeypatch.setattr(tui, "RECONNECT_DELAYS", (0.03, 0.06, 0.12), raising=False)

    async def run():
        app = android.app
        if direct:
            app.ip_hint = A
        async with app.run_test() as pilot:
            if direct:
                assert app._connect_task is not None
                await asyncio.wait_for(app._connect_task, timeout=3)
            else:
                await pilot.press("1")
            await pilot.pause()
            screen = app.screen
            assert app._device.identity == 'adb:A'
            await screen._start_album_playback("Album", [FIRST, SECOND])
            android.connected = [B]
            android.services = {B: "B"}
            android.timeout = "dumpsys"
            await screen.action_refresh_status()
            android.timeout = None
            await pilot.pause(0.06)
            assert not [a for a in android.calls if a[0] == "connect"]
            android.services[NEW_A] = "A"
            await pilot.pause(0.65)
            assert app._device.serial == NEW_A
            assert app._device.identity == "adb:A"
            assert [a for a in android.calls if a[0] == "connect"] == [["connect", NEW_A]]
            assert [p.serial for p in android.monitors if p.returncode is None] == [NEW_A]
            assert NEW_A in screen.query_one("#dev-label", Label).render().plain
            assert screen.playback_queue.items == [SECOND]
            assert android.launches == [A]
            await pilot.press("n")
            assert android.launches == [A, NEW_A]
    asyncio.run(run())


@pytest.mark.parametrize('operation', ['dumpsys', 'keyevent', 'am', 'reconnect'])
def test_authorization_loss_stops_retries_and_offers_pairing(android, monkeypatch, operation):
    attempts = []

    def reject(cmd, **kwargs):
        if operation in cmd:
            raise subprocess.CalledProcessError(1, cmd, stderr=b'error: device unauthorized')
        return android.run(cmd, **kwargs)

    def recover(*args):
        attempts.append(1)
        raise subprocess.CalledProcessError(1, ['adb'], stderr='failed to authenticate')

    monkeypatch.setattr(tui, 'RECONNECT_DELAYS', (0.01, 0.02))
    monkeypatch.setattr(tui, 'recover_transport', recover)

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            monkeypatch.setattr(subprocess, 'run', reject)
            if operation == 'am':
                await screen._start_album_playback('Album', [FIRST, SECOND])
            elif operation == 'keyevent':
                await screen.action_send_vol_up()
            elif operation == 'reconnect':
                await screen._connection_lost(OSError('offline'))
                await asyncio.wait_for(screen._reconnect_task, 1)
            else:
                await screen.action_refresh_status()
            assert screen._connection is tui.Connection.OFFLINE
            assert 'd then p' in screen.query_one('#status-bar', Label).render().plain
            assert len(attempts) == (1 if operation == 'reconnect' else 0)
            await pilot.press('d', 'p')
            assert android.app.screen.query_one('#pair-code', Input).password
    asyncio.run(run())


def test_retry_budget_and_explicit_recovery_after_ambiguous_intent(android, monkeypatch):
    monkeypatch.setattr(tui, "RECONNECT_DELAYS", (0.01, 0.02), raising=False)

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            screen = android.app.screen
            screen.playback_queue.enqueue(FIRST)
            android.timeout = "am"
            android.connected = [B]
            android.services = {A: "OTHER", B: "B"}
            android.calls.clear()
            await screen.action_send_next_track()
            android.timeout = None
            await pilot.pause(0.2)
            assert android.calls.count(["mdns", "services"]) == 2
            assert not [a for a in android.calls if a[0] == "connect"]
            await pilot.press("space")
            assert not [a for a in android.calls if "keyevent" in a]
            android.services = {NEW_A: "A"}
            await pilot.press("r")
            await pilot.pause(0.15)
            assert android.app._device.serial == NEW_A
            assert screen.playback_queue.items == [FIRST]
            assert android.launches == [A]
    asyncio.run(run())


@pytest.mark.parametrize('metadata', [
    'package=com.other.player\n' + PLAYING,
    'PlaybackState {state=3, position=10}\nDURATION=650',
])
def test_unrelated_or_untitled_session_cannot_claim_queue(android, metadata):
    async def run():
        android.media[A] = metadata
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            screen._last_track = None
            await screen._start_album_playback('Sample', [FIRST, SECOND])
            await screen.action_refresh_status()
            assert screen._playback_request_pending
            assert not screen._active_queue_track_seen
            assert screen._queue_handoff_task is None
    asyncio.run(run())


def tablet_session(title, state='PLAYING(3)'):
    # Unnumbered records: Android's global button handler precedes the music app.
    return f'''Global priority session is com.android.server.telecom/HeadsetMediaButton (userId=0)
  HeadsetMediaButton com.android.server.telecom/HeadsetMediaButton (userId=0)
    ownerPid=100, ownerUid=1000, userId=0
    package=com.android.server.telecom
    active=false
    state=null
    metadata: null
  Sessions Stack - have 1 sessions:
    YouTube playerlib com.google.android.apps.youtube.music/YouTube playerlib (userId=0)
      ownerPid=200, ownerUid=10001, userId=0
      package=com.google.android.apps.youtube.music
      active=true
      state=PlaybackState {{state={state}, position=50, buffered position=0, speed=1.0}}
      metadata: size=9, description={title}, Daft Punk, Homework
      queueTitle=Up next, size=25'''


def test_unnumbered_sessions_keep_package_state_and_metadata_together():
    raw = tablet_session('Daftendirekt')
    track = tui._parse_media_session(raw)
    assert track is not None
    assert track.package == 'com.google.android.apps.youtube.music'
    assert (track.title, track.artist, track.is_playing) == ('Daftendirekt', 'Daft Punk', True)
    other = raw.replace('com.google.android.apps.youtube.music', 'com.other.player')
    other = other.replace('com.android.server.telecom', 'com.google.android.apps.youtube.music')
    assert not tui.actionable(tui._parse_media_session(other))


def anchored_session(uptime, updated=6308474473, speed='1.0'):
    raw = tablet_session('First').replace('speed=1.0', f'speed={speed}, updated={updated}')
    return raw + f'\nYTMUSIC_CONNECT_UPTIME={uptime} 12345.00\n'


def test_android_uptime_advances_estimate_not_reported_anchor():
    raw = anchored_session('6308478.90')
    track = tui._parse_media_session(raw)
    assert track is not None and track.position_s == .05
    assert track.remaining_seconds(165) == pytest.approx(160.523)
    # Uptime is a read timestamp, not a change to the playback state on retry.
    assert track == tui._parse_media_session(anchored_session('6308479.90'))
    assert track.remaining_seconds(4) is None
    for invalid in ('', 'bad', '6308474.00'):
        fallback = tui._parse_media_session(anchored_session(invalid))
        assert fallback is not None and fallback.remaining_seconds(165) == pytest.approx(164.95)
    fast = tui._parse_media_session(anchored_session('6308478.90', speed='2.0'))
    assert fast is not None and fast.remaining_seconds(165) == pytest.approx(78.048)
    paused = tui._parse_media_session(raw.replace('PLAYING(3)', 'PAUSED(2)'))
    assert paused is not None and paused.remaining_seconds(165) is None


def test_handoff_accounts_for_time_elapsed_before_first_observation(android):
    opener = MusicItem(MusicItemType.SONG, 'First', video_id='firstVideo1', duration='0:05')
    android.media[A] = ''

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            android.media[A] = anchored_session('6308478.90')
            assert await screen._start_album_playback('Mix', [opener, SECOND])
            deadline = screen._queue_handoff_task
            assert deadline is not None
            android.media[A] = anchored_session('6308478.95')
            await screen.action_refresh_status()
            assert screen._queue_handoff_task is deadline
            assert android.launches == [A]
            await pilot.pause(.44)
            assert android.launches == [A, A]
            assert screen._active_queued_item == SECOND
            status = next(c for c in android.calls if 'dumpsys' in c)
            assert status[:5] == ['-s', A, 'shell', 'dumpsys', 'media_session']
            assert '/proc/uptime' in ' '.join(status)

    asyncio.run(run())


@pytest.mark.parametrize('android_duration', [False, True])
def test_rounded_catalogue_handoff_precedes_native_successor(android, android_duration):
    # A 7:10 listing switched to a native suggestion at uptime 6309509.927,
    # 451 ms before the nominal end. A device duration needs no rounding margin.
    opener = MusicItem(MusicItemType.SONG, 'First', video_id='firstVideo1', duration='7:10')
    raw = anchored_session('6309509.30', updated=6309081255).replace('position=50,', 'position=877,')
    android.media[A] = ''

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            android.media[A] = raw
            assert await screen._start_album_playback('Mix', [opener, SECOND])
            if android_duration:
                # The player can publish the duration after the initial title.
                android.media[A] = raw.replace('queueTitle=', 'DURATION=430000\n      queueTitle=')
                await screen.action_refresh_status()
            await pilot.pause(.34)
            assert android.launches == ([A] if android_duration else [A, A])
            if android_duration:
                await pilot.pause(.65)
            assert android.launches == [A, A]
            assert screen._active_queued_item == SECOND

    asyncio.run(run())


def test_restarted_position_with_new_android_timestamp_replaces_old_deadline(android):
    opener = MusicItem(MusicItemType.SONG, 'First', video_id='firstVideo1', duration='0:05')
    android.media[A] = ''

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            android.media[A] = anchored_session('6308478.90')
            assert await screen._start_album_playback('Mix', [opener, SECOND])
            old = screen._queue_handoff_task
            android.media[A] = anchored_session('6308478.96', updated=6308478930)
            await screen.action_refresh_status()
            assert screen._queue_handoff_task is not None and screen._queue_handoff_task is not old
            await pilot.pause(.44)
            assert android.launches == [A]

    asyncio.run(run())


@pytest.mark.parametrize('transient', [True, False])
def test_native_successor_gets_prompt_second_observation_without_waiting_for_poll(android, transient):
    android.media[A] = tablet_session('First')  # no duration: title-change fallback

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            assert await screen._start_album_playback('Mix', [FIRST, SECOND])
            await pilot.pause(.08)
            android.media[A] = tablet_session('Native suggestion')
            await screen.action_refresh_status()
            assert android.launches == [A]
            if transient:
                android.media[A] = tablet_session('First')
            await pilot.pause(.4)
            assert android.launches == ([A] if transient else [A, A])
            assert screen._active_queue_end_candidate_title is None

    asyncio.run(run())


@pytest.mark.parametrize('after', ['same', 'paused', 'other', 'new_anchor', 'timeout'])
def test_slow_status_read_rechecks_confirmed_playback_before_handoff(android, monkeypatch, after):
    raw = tablet_session('First').replace('speed=1.0', 'speed=1.0, updated=6308474473')
    android.media[A] = raw
    opener = MusicItem(MusicItemType.SONG, 'First', video_id='firstVideo1', duration='0:01')
    reads = []

    def slow_status(cmd, **kwargs):
        if 'dumpsys' in cmd:
            reads.append(cmd[2])
            if len(reads) == 1:
                raise subprocess.TimeoutExpired(cmd, 8)
            android.started.set()
            assert android.release.wait(3)
            if after == 'timeout':
                raise subprocess.TimeoutExpired(cmd, 8)
            android.media[A] = {
                'same': raw,
                'paused': raw.replace('PLAYING(3)', 'PAUSED(2)'),
                'other': raw.replace('First', 'Another'),
                'new_anchor': raw.replace('6308474473', '6308474999'),
            }[after]
        return android.run(cmd, **kwargs)

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            assert await screen._start_album_playback('Mix', [opener, SECOND])
            assert screen._queue_handoff_task is not None
            monkeypatch.setattr(subprocess, 'run', slow_status)
            refresh = asyncio.create_task(screen._do_refresh_status())
            try:
                assert await asyncio.to_thread(android.started.wait, .5)
                await pilot.pause(.8)  # Original deadline passes while the read is unresolved.
                assert android.launches == [A]
            finally:
                android.release.set()
                await refresh
            await pilot.pause(.12)
            assert reads[:2] == [A, A]
            assert android.launches == ([A, A] if after == 'same' else [A])
            assert screen.playback_queue.items == ([] if after == 'same' else [SECOND])

    asyncio.run(run())


@pytest.mark.parametrize('buffering', [False, True])
def test_playlist_enter_overrides_native_autoplay_in_import_order(android, buffering):
    first = MusicItem(MusicItemType.SONG, 'Daftendirekt', video_id='firstVideo1', source='takeout')
    second = MusicItem(MusicItemType.SONG, 'Around the World', video_id='secondVideo', source='takeout')
    third = MusicItem(MusicItemType.SONG, 'Da Funk', video_id='thirdVideo3', source='takeout')
    playlist = MusicItem(MusicItemType.PLAYLIST, 'Essential Daft Punk', local_id='mix', source='takeout')
    android.app.takeout_library = SimpleNamespace(
        available=True, compatible=True, playlists=lambda: [playlist],
        enrich_missing_playlist_metadata=lambda resolve: None,
        playlist_tracks=lambda key: [first, second, third],
    )
    android.media[A] = ''

    async def run():
        async with android.app.run_test(size=(110, 35)) as pilot:
            await pilot.press('1', 'p', 'enter')
            screen = android.app.screen
            screen.playback_queue.enqueue(FIRST)
            assert not android.launches
            android.media[A] = tablet_session(first.title)
            await pilot.press('enter')
            assert screen.playback_queue.items == [second, third, FIRST]
            assert screen._active_queued_item == first and not screen._playback_request_pending
            assert screen.navigator.current_state.kind is tui.BrowserViewType.PLAYLIST
            await pilot.pause(.08)
            if buffering:
                android.media[A] = tablet_session(first.title, 'BUFFERING(6)')
                await screen.action_refresh_status()
                assert screen._queue_handoff_task is None
            android.media[A] = tablet_session('Da Funk (NightmareOwl Remix)')
            await screen.action_refresh_status()
            assert android.launches == [A]
            await screen.action_refresh_status()
            intents = [args for args in android.calls if 'am' in args]
            assert [(args[1], args[args.index('-d') + 1]) for args in intents] == [
                (A, f'https://music.youtube.com/watch?v={item.video_id}') for item in (first, second)
            ]
            assert screen.playback_queue.items == [third, FIRST]
            # A VIEW receipt isn't proof of playback. The saved queue must
            # still begin with the requested song until Android confirms it.
            assert tui.read_queue(tui.queue_path('adb:A')).items == [second, third, FIRST]
            android.media[A] = tablet_session(second.title)
            await screen.action_refresh_status()
            assert tui.read_queue(tui.queue_path('adb:A')).items == [third, FIRST]

    asyncio.run(run())


@pytest.mark.parametrize('collection_button, transition', [(False, 'BUFFERING(6)'), (True, 'NONE(0)')])
def test_native_playlist_follows_confirmed_successor_without_a_second_intent(android, collection_button, transition):
    first = MusicItem(MusicItemType.SONG, 'First', video_id='firstVideo1', duration='0:01')
    second = MusicItem(MusicItemType.SONG, 'Two, Three', video_id='secondVideo')
    third = MusicItem(MusicItemType.SONG, 'Third', video_id='thirdVideo3')
    android.media[A] = tablet_session('First')

    async def run():
        async with android.app.run_test(size=(110, 39)) as pilot:
            await pilot.press('1')
            screen = android.app.screen
            screen.playback_queue.enqueue(FIRST)  # unrelated manual tail
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.PLAYLIST, 'Mix', [first, second, third],
                                                      library_key='playlist:PL_sample-123'))
            await screen._render_browser()
            if collection_button:
                await screen.action_play_collection()
            else:
                await screen.action_activate_selected()
            intent, = [args for args in android.calls if 'am' in args]
            assert 'watch?v=firstVideo1&list=PL_sample-123' in intent[intent.index('-d') + 1]
            assert screen._queue_handoff_task is None
            await pilot.pause(.08)
            android.media[A] = tablet_session('First', transition)
            await screen.action_refresh_status()
            android.media[A] = tablet_session(second.title)
            await screen.action_refresh_status()
            assert screen.playback_queue.peek() == second
            await screen.action_refresh_status()
            await screen.action_refresh_status()
            assert screen._active_queued_item == second
            assert screen.playback_queue.items == [third, FIRST]
            assert tui.read_queue(tui.queue_path('adb:A')).items == [third, FIRST]
            assert android.launches == [A]
            await pilot.pause(.08)
            android.media[A] = tablet_session(third.title)
            await screen.action_refresh_status()
            await screen.action_refresh_status()
            assert screen._active_queued_item == third
            assert screen.playback_queue.items == [FIRST]
            assert android.launches == [A]

    asyncio.run(run())


def test_native_mismatch_requests_correct_track_and_preserves_it_after_player_crash(android):
    third = MusicItem(MusicItemType.SONG, 'Third', video_id='thirdVideo3')
    android.media[A] = tablet_session('First')

    async def run():
        async with android.app.run_test(size=(110, 39)) as pilot:
            await pilot.press('1')
            screen = android.app.screen
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.PLAYLIST, 'Mix', [FIRST, SECOND, third],
                                                      library_key='playlist:PL_sample-123'))
            await screen.action_activate_selected()
            await pilot.pause(.08)
            android.media[A] = tablet_session('Unrelated')
            await screen.action_refresh_status()
            await screen.action_refresh_status()
            assert android.launches == [A, A]
            android.media[A] = ''  # Android accepted VIEW, then the app died
            await screen.action_refresh_status()
            await screen.action_refresh_status()
            await screen.action_open_queue()
            assert screen.navigator.current_state.metadata[0].title == 'Requested'
            assert tui.read_queue(tui.queue_path('adb:A')).items == [SECOND, third]
            assert android.launches == [A, A]
            android.media[A] = tablet_session('Second')
            await pilot.press('n')
            assert ['secondVideo' in ' '.join(args) for args in android.calls if 'am' in args] == [False, True, True]
            assert not screen._playback_request_pending
            assert tui.read_queue(tui.queue_path('adb:A')).items == [third]
            assert screen._active_queued_item == SECOND

    asyncio.run(run())


def test_late_playback_after_unlock_confirms_saved_request_without_sending_another_intent(android, monkeypatch):
    monkeypatch.setattr(tui, 'QUEUE_CONFIRM_WARNING_S', .08, raising=False)
    android.media[A] = ''

    async def run():
        async with android.app.run_test(size=(110, 39)) as pilot:
            await pilot.press('1')
            screen = android.app.screen
            await screen._start_album_playback('Mix', [FIRST, SECOND])
            await pilot.pause(.15)
            await screen.action_refresh_status()
            status = screen.query_one('#status-bar', Label)
            assert 'not confirmed' in status.render().plain and 'retry' in status.render().plain
            assert screen.playback_queue.pending() == [FIRST, SECOND]
            android.media[A] = tablet_session('First')
            await screen.action_refresh_status()
            assert status.render().plain == 'Playing confirmed by Android.'
            assert screen.playback_queue.pending() == [SECOND]
            assert android.launches == [A]

    asyncio.run(run())


def test_pending_launch_survives_detach_without_autoplay_or_duplicate(android):
    android.media[A] = ''

    async def run():
        async with android.app.run_test(size=(110, 39)) as pilot:
            await pilot.press('1')
            screen = android.app.screen
            await screen._start_album_playback('Mix', [FIRST, SECOND])
            assert tui.read_queue(tui.queue_path('adb:A')).items == [FIRST, SECOND]
            await switch(pilot, '2')
            await switch(pilot, '1')
            assert android.app.screen.playback_queue.items == [FIRST, SECOND]
            assert android.launches == [A]
            android.media[A] = tablet_session('First')
            await pilot.press('n')
            assert android.launches == [A, A]
            assert tui.read_queue(tui.queue_path('adb:A')).items == [SECOND]

    asyncio.run(run())


def test_native_takeout_from_selected_track_and_earlier_snapshot_stays_local(android):
    playlist = MusicItem(MusicItemType.PLAYLIST, 'Mix', local_id='PL_sample-123', source='takeout')
    android.app.takeout_library = SimpleNamespace(
        available=True, compatible=True, playlists=lambda: [playlist],
        enrich_missing_playlist_metadata=lambda resolve: None,
        playlist_tracks=lambda key: [FIRST, SECOND, MusicItem(MusicItemType.SONG, 'Third', video_id='thirdVideo3')],
    )
    android.media[A] = tablet_session('Second')

    async def run():
        async with android.app.run_test(size=(110, 39)) as pilot:
            await pilot.press('1', 'p', 'enter', 'down', 'enter')
            screen = android.app.screen
            intent, = [args for args in android.calls if 'am' in args]
            assert 'watch?v=secondVideo&list=PL_sample-123' in intent[intent.index('-d') + 1]
            android.media[A] = tablet_session('First')
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.PLAYLIST, 'Earlier', [FIRST, SECOND],
                                                      library_key='previous:playlist:PL_sample-123'))
            await screen.action_activate_selected()
            assert '&list=' not in ' '.join([args for args in android.calls if 'am' in args][-1])

    asyncio.run(run())


def test_playlist_title_with_commas_requires_the_whole_android_title(android):
    title = 'Harder, Better, Faster, Stronger'
    song = MusicItem(MusicItemType.SONG, title, video_id='firstVideo1', duration='3:47')
    android.media[A] = tablet_session(title + ' (Remix)')

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            assert await screen._start_album_playback('Mix', [song, SECOND])
            assert screen._playback_request_pending and screen._queue_handoff_task is None
            android.media[A] = tablet_session(title)
            await screen.action_refresh_status()
            assert not screen._playback_request_pending
            deadline = screen._queue_handoff_task
            assert deadline is not None
            await screen.action_refresh_status()
            assert screen._queue_handoff_task is deadline
            assert screen._last_track.title == title and screen._last_track.artist == 'Daft Punk'

    asyncio.run(run())


def test_playlist_click_uses_selected_occurrence_and_keeps_later_repeats(android):
    unavailable = MusicItem(MusicItemType.SONG, 'Unavailable')
    tracks = [FIRST, SECOND, FIRST, unavailable, FIRST, SECOND]

    async def run():
        async with android.app.run_test(size=(110, 42)) as pilot:
            await pilot.press('1')
            screen = android.app.screen
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.PLAYLIST, 'Mix', tracks,
                                                      library_key='playlist:mix'))
            await screen._render_browser()
            await pilot.pause()
            assert await pilot.click(list(screen.query(tui.MusicListItem))[3])
            assert not android.launches
            assert await pilot.click(list(screen.query(tui.MusicListItem))[2])
            assert android.launches == [A]
            assert screen.playback_queue.items == [FIRST, SECOND]
            assert 'skipped 1 unavailable' in screen.query_one('#browser-message', Label).render().plain

    asyncio.run(run())


def test_reselecting_in_same_playlist_replaces_only_its_automatic_remainder(android):
    third = MusicItem(MusicItemType.SONG, 'Third', video_id='thirdVideo3')
    android.media[A] = ''

    async def run():
        async with android.app.run_test(size=(110, 35)) as pilot:
            await pilot.press('1')
            screen = android.app.screen
            screen.playback_queue.enqueue(SECOND)
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.PLAYLIST, 'Mix', [FIRST, SECOND, third]))
            await screen._render_browser()
            await pilot.press('enter', 'a', 'down', 'enter')
            assert screen._active_queued_item == SECOND
            assert screen.playback_queue.items == [third, SECOND, FIRST]
            await pilot.press('n', 'up', 'enter')
            assert screen.playback_queue.items == [SECOND, third, SECOND, FIRST]

    asyncio.run(run())


@pytest.mark.parametrize('library_key', ['songs', 'liked', 'uploads', 'previous:songs'])
def test_library_track_lists_are_not_individual_playlists(android, library_key):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            screen = android.app.screen
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.PLAYLIST, 'Library', [FIRST, SECOND],
                                                      library_key=library_key))
            await screen.action_activate_selected()
            assert android.launches == [A]
            assert screen.playback_queue.items == []

    asyncio.run(run())


def test_pending_pause_disarms_deadline_even_during_monitor_refresh(android):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            await screen._start_album_playback('Sample', [FIRST, SECOND])
            assert screen._queue_handoff_task is not None
            android.block = 'keyevent'
            pause = asyncio.create_task(screen.action_play_pause_cmd())
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                android.monitors[-1].stdout.feed_data(b'onPlaybackStateChanged previous\n')
                await pilot.pause(.55)
                assert android.launches == [A]
            finally:
                android.media[A] = METADATA + '\nPlaybackState {state=2, position=50}'
                android.release.set()
                await pause
            assert screen._queue_handoff_task is None
            assert screen.playback_queue.items == [SECOND]
    asyncio.run(run())


def test_unconfirmed_request_cannot_advance_on_two_unrelated_titles(android):
    async def run():
        android.media[A] = ''
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            await screen._start_album_playback('Sample', [FIRST, SECOND])
            for title in ('Unrelated', 'Another'):
                android.media[A] = PLAYING.replace('First', title)
                await screen.action_refresh_status()
                await screen.action_refresh_status()
                await pilot.pause(.08)
            assert android.launches == [A]
            assert screen.playback_queue.items == [SECOND]
            android.media[A] = PLAYING
            await screen.action_refresh_status()
            assert screen._queue_handoff_task is not None
    asyncio.run(run())


@pytest.mark.parametrize('collection', [False, True])
def test_adding_while_state_unknown_does_not_autoplay_on_first_real_observation(android, collection):
    async def run():
        android.media[A] = METADATA
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            screen.navigator.replace(tui.BrowserState(tui.BrowserViewType.ALBUM, 'Album', [SECOND]))
            if collection:
                await screen.action_add_collection_to_queue()
            else:
                await screen.action_add_selected_to_queue()
            android.media[A] = PLAYING.replace('First', 'Different')
            await screen.action_refresh_status()
            assert android.launches == []
            assert screen.playback_queue.items == [SECOND]
    asyncio.run(run())


def test_stale_selector_row_rejects_reassigned_endpoint(android):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.pause()
            android.services[A] = 'OTHER'
            await pilot.press('1')
            await pilot.pause()
            assert isinstance(android.app.screen, tui.DeviceScreen)
            assert not android.monitors
    asyncio.run(run())


def test_failure_from_monitor_retires_old_process(android, monkeypatch):
    monkeypatch.setattr(tui, 'RECONNECT_DELAYS', (.12, .15))

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            old = android.monitors[0]
            android.timeout = 'dumpsys'
            old.stdout.feed_data(b'onMetadataChanged first\n')
            await pilot.pause(.08)
            android.timeout = None
            await pilot.pause(.25)
            assert old.returncode is not None
            assert [m.serial for m in android.monitors if m.returncode is None] == [A]
    asyncio.run(run())


def test_next_during_final_queue_save_does_not_send_native_next(android, monkeypatch):
    def blocked_save(*args):
        android.started.set()
        assert android.release.wait(3)
    monkeypatch.setattr(tui, 'write_queue', blocked_save)

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            screen.playback_queue.enqueue(FIRST)
            launch = asyncio.create_task(screen._play_next_queued_track())
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                await pilot.press('n')
            finally:
                android.release.set()
                await launch
            assert not any('keyevent' in args for args in android.calls)
    asyncio.run(run())


@pytest.mark.parametrize('observation, launches', [(PLAYING, [A, A]), (METADATA, [A])])
def test_deadline_waits_for_current_observation(android, observation, launches):
    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press('1')
            await pilot.pause()
            screen = android.app.screen
            await screen._start_album_playback('Sample', [FIRST, SECOND])
            android.block = 'dumpsys'
            refresh = asyncio.create_task(screen.action_refresh_status())
            try:
                assert await asyncio.to_thread(android.started.wait, 1)
                await pilot.pause(.5)
                assert android.launches == [A]
                android.media[A] = observation
            finally:
                android.release.set()
                await refresh
            await pilot.pause(.1)
            assert android.launches == launches
    asyncio.run(run())


def test_monitor_eof_restarts_and_events_refresh_status(android, monkeypatch):
    monkeypatch.setattr(tui, "MONITOR_RETRY_DELAY", 0.03, raising=False)

    async def run():
        async with android.app.run_test() as pilot:
            await pilot.press("1")
            await pilot.pause()
            android.monitors[0].stdout.feed_eof()
            await pilot.pause(0.12)
            assert [m.serial for m in android.monitors] == [A, A]
            android.media[A] = "TITLE=New"
            android.monitors[-1].stdout.feed_data(b"onMetadataChanged changed\n")
            await pilot.pause(0.08)
            assert android.app.screen._last_track.title == "New"
            assert android.launches == []
    asyncio.run(run())
