"""Wireless pairing, with no live devices, personal codes or real network calls."""
import asyncio
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest
from textual.widgets import Input, Label

from ytmusic_connect import tui
from ytmusic_connect.client import AdbClient
from ytmusic_connect.connect import ConnectError, connect

TARGET = '192.0.2.3:37249'
PAIR = '192.0.2.3:40001'
CODE = ''.join(map(str, range(6)))
SERVICES = f'adb-X-random _adb-tls-connect._tcp {TARGET}\nadb-X-test._adb-tls-pairing._tcp. {PAIR}\n'


def test_pair_uses_stdin_only(tmp_path):
    from ytmusic_connect.pairing import pair
    script = tmp_path / 'adb'
    script.write_text(
        '#!/usr/bin/env python3\nimport sys\n'
        f'assert sys.argv[1:] == ["pair", "{PAIR}"]\n'
        'assert sys.stdin.read() == "".join(map(str, range(6))) + "\\n"\n'
        'print("Enter pairing code: Successfully paired to", sys.argv[2], "[guid=test]")\n'
    )
    script.chmod(0o700)
    pair(str(script), PAIR, CODE)


@pytest.mark.parametrize('address,code', [('192.0.2.3', CODE), ('bad:100', CODE),
    ('192.0.2.3:0', CODE), ('192.0.2.3:65536', CODE), (PAIR, '1' * 5), (PAIR, '１' * 6)])
def test_invalid_input_never_calls_adb(address, code, monkeypatch):
    from ytmusic_connect.pairing import PairingError, pair
    def forbidden(*args, **kwargs):
        raise AssertionError('must not run')
    monkeypatch.setattr(subprocess, 'run', forbidden)
    with pytest.raises(PairingError):
        pair('adb', address, code)


@pytest.mark.parametrize('status,output,hint', [
    (0, 'Failed: Wrong password or connection was dropped', 'code'),
    (0, 'Connection refused', 'port'), (0, 'Successfully paired to ' + PAIR + '0', 'code'),
    (1, 'Successfully paired to ' + PAIR, 'code'), (None, '', 'timed out')])
def test_pair_does_not_trust_exit_code_or_echo_output(monkeypatch, status, output, hint):
    from ytmusic_connect.pairing import PairingError, pair
    def run(cmd, **kwargs):
        assert 0 < kwargs['timeout'] <= 20
        if status is None:
            raise subprocess.TimeoutExpired(cmd, 10, output=CODE)
        return subprocess.CompletedProcess(cmd, status, output.encode(), CODE.encode())
    monkeypatch.setattr(subprocess, 'run', run)
    with pytest.raises(PairingError) as caught:
        pair('adb', PAIR, CODE)
    assert hint in str(caught.value).lower()
    assert CODE not in str(caught.value)


def test_discover_only_unambiguous_pairing_port(monkeypatch):
    from ytmusic_connect.pairing import pairing_endpoint
    services = SERVICES
    def run(self, args):
        assert args == ['mdns', 'services']
        return services
    monkeypatch.setattr(AdbClient, 'run', run)
    assert pairing_endpoint('adb') == PAIR
    services += 'adb-Z-test _adb-tls-pairing._tcp 192.0.2.4:31000\n'
    assert pairing_endpoint('adb') is None
    services = services.splitlines()[-1]
    assert pairing_endpoint('adb') == '192.0.2.4:31000'
    services = SERVICES.splitlines()[0]
    assert pairing_endpoint('adb') is None


@pytest.mark.parametrize('nonzero', [False, True])
@pytest.mark.parametrize('serial,tid,expected', [(TARGET, 8, True), (TARGET, 9, False),
                                                (TARGET + '0', 8, False), (None, 8, False)])
def test_only_fresh_matching_server_evidence_indicates_auth(monkeypatch, tmp_path, serial, tid, expected, nonzero):
    from ytmusic_connect.connect import authentication_failed
    log = tmp_path / f'adb.{os.getuid()}.log'
    def events(device, thread):
        return ('12-14 09:39:09.271 42 8 E adb : tls_connection.cpp:290 [client]: SSL_peek failed [SSLV3_ALERT_CERTIFICATE_UNKNOWN]\n'
                f'12-14 09:39:09.271 42 {thread} I adb : transport.cpp:1123 kicking transport 0xab {device}\n')
    log.write_text(events(TARGET, 8))
    def run(self, args):
        if args == ['devices']:
            return ''
        if args == ['server-status']:
            return f'log_absolute_path: "{log}"\n'
        assert args == ['connect', TARGET]
        if serial:
            with log.open('a') as f:
                f.write(events(serial, tid))
        if nonzero:
            raise subprocess.CalledProcessError(1, args, stderr='failed to connect')
        return 'failed to connect to ' + TARGET
    monkeypatch.setattr(AdbClient, 'run', run)
    with pytest.raises(ConnectError) as caught:
        connect(AdbClient('adb'), TARGET)
    assert authentication_failed(caught.value) is expected


def test_zero_exit_stderr_authentication_failure(monkeypatch):
    from ytmusic_connect.connect import authentication_failed
    def run(cmd, **kwargs):
        stderr = b'failed to authenticate' if cmd[1] == 'connect' else b''
        return subprocess.CompletedProcess(cmd, 0, b'', stderr)
    monkeypatch.setattr(subprocess, 'run', run)
    with pytest.raises(ConnectError) as caught:
        connect(AdbClient('adb'), TARGET)
    assert authentication_failed(caught.value)


def selector(monkeypatch, direct=False):
    monkeypatch.setattr(tui, '_adb_path', lambda: '/fake/adb')
    monkeypatch.setattr(AdbClient, 'run', lambda self, args: SERVICES if args == ['mdns', 'services'] else '')
    return tui.YTMusicConnectApp(ip_hint=TARGET if direct else None, takeout_library=SimpleNamespace(available=False))


@pytest.mark.parametrize('direct,error,hint', [
    (True, subprocess.CalledProcessError(1, ['adb'], stderr='unauthorized'), 'p to pair'),
    (False, ConnectError('failed to authenticate to device'), 'p to pair'),
    (False, ConnectError('Connection refused'), 'refused'),
    (False, ConnectError('No route to host'), 'network'),
    (False, subprocess.TimeoutExpired(['adb'], 8), 'timed out'),
    (False, ConnectError('failed to connect'), 'rescan'),
    (False, ConnectError('Wireless endpoint changed or disappeared; rescan devices'), 'changed')])
def test_selector_connection_guidance(monkeypatch, direct, error, hint):
    def fail(*args):
        raise error
    monkeypatch.setattr(tui, 'adb_connect', fail)
    app = selector(monkeypatch, direct)
    async def run():
        async with app.run_test() as pilot:
            if direct:
                await asyncio.wait_for(app._connect_task, 3)
            else:
                await pilot.press('1')
            await pilot.pause()
            message = app.screen.query_one('#status-info', Label).render().plain.lower()
            assert hint in message
            assert ('authentication' in message) == (hint == 'p to pair')
    asyncio.run(run())


def test_pair_dialog_cancel_retry_and_refresh(monkeypatch):
    app = selector(monkeypatch)
    attempts = []
    def run_adb(cmd, **kw):
        assert cmd == ['/fake/adb', 'pair', PAIR]
        assert kw['input'] == (CODE + '\n').encode()
        attempts.append(cmd)
        result = 'Failed ' + CODE if len(attempts) == 1 else 'Successfully paired to ' + PAIR
        return subprocess.CompletedProcess(cmd, 0, result.encode(), b'')
    monkeypatch.setattr(subprocess, 'run', run_adb)
    async def run():
        async with app.run_test(size=(80, 24)) as pilot:
            screen = app.screen
            generation = screen._scan_generation
            await pilot.press('p')
            code = app.screen.query_one('#pair-code', Input)
            assert code.password
            code.value = CODE
            await pilot.press('escape')
            assert not code.value and not attempts and app.screen is screen
            await pilot.press('p')
            address = app.screen.query_one('#pair-address', Input)
            assert address.value != TARGET
            assert await pilot.click('#pair-find')
            await pilot.pause()
            assert address.value == PAIR
            code = app.screen.query_one('#pair-code', Input)
            code.focus()
            await pilot.press(*CODE, 'enter')
            await pilot.pause()
            assert len(attempts) == 1 and not code.value
            assert CODE not in app.screen.query_one('#pair-status', Label).render().plain
            code.value = CODE
            assert await pilot.click('#pair-submit')
            await pilot.pause()
            assert not code.value and len(attempts) == 2
            assert app.screen is screen and screen._scan_generation > generation
            assert 'paired' in screen.query_one('#status-info', Label).render().plain.lower()
            assert app._device is None
            assert screen.query_one('#device-1')._device.serial == TARGET
    asyncio.run(run())


def test_manual_pairing_with_keyboard_only_and_no_discovery(monkeypatch):
    app = selector(monkeypatch)
    monkeypatch.setattr(AdbClient, 'run', lambda *args: '')
    monkeypatch.setattr(tui, 'get_local_network_prefix', lambda: [])
    monkeypatch.setattr(tui, 'discover_local', lambda _: [])
    calls = []
    def run_adb(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, f'Successfully paired to {PAIR}'.encode(), b'')
    monkeypatch.setattr(subprocess, 'run', run_adb)

    async def run():
        async with app.run_test() as pilot:
            await pilot.press('p')
            assert app.focused is app.screen.query_one('#pair-address')
            await pilot.press(*PAIR, 'enter', *CODE, 'enter')
            await pilot.pause()
            assert calls == [['/fake/adb', 'pair', PAIR]]
            assert isinstance(app.screen, tui.DeviceScreen)
    asyncio.run(run())


def test_pair_manual_single_flight(monkeypatch):
    app = selector(monkeypatch)
    started, release = threading.Event(), threading.Event()
    calls = []
    def run_adb(cmd, **kwargs):
        calls.append(cmd)
        started.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(cmd, 1, b'Failed', b'')
    monkeypatch.setattr(subprocess, 'run', run_adb)
    async def run():
        async with app.run_test() as pilot:
            await pilot.press('p')
            dialog = app.screen
            address = dialog.query_one('#pair-address', Input)
            code = dialog.query_one('#pair-code', Input)
            address.value = TARGET
            code.value = CODE
            code.focus()
            await pilot.press('enter')
            assert not calls
            address.value = PAIR
            code.value = CODE
            code.focus()
            try:
                await pilot.press('enter')
                assert await asyncio.to_thread(started.wait, 1)
                assert not code.value and code.disabled
                await pilot.press('enter', 'escape')
                assert app.screen is dialog and len(calls) == 1
            finally:
                release.set()
            await pilot.pause()
            assert not code.disabled and not code.value
    asyncio.run(run())
