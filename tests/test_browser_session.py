"""Exercise browser authentication with a fake keyring and no network."""
from hashlib import sha256
import json
import os
from pathlib import Path
import time
import traceback
from unittest.mock import Mock

import pytest
import requests
import secretstorage
from ytmusicapi import YTMusic
from ytmusicapi.auth.types import AuthType

from bt_music_remote import browser_session as browser

HOST = "https://music.youtube.com"
API = HOST + "/youtubei/v1/"
PRIVATE = "synthetic-private"
HEADERS = {
    "cookie": "__Secure-3PAPISID=" + PRIVATE,
    "authorization": "SAPISIDHASH fake",
    "x-goog-authuser": "0",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network or keyring access")

    monkeypatch.setattr(secretstorage, "dbus_init", forbidden)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", forbidden)


def test_no_opt_in_no_keyring_or_directory():
    assert not browser.enabled()
    with pytest.raises(browser.SignInRequired), browser.connect():
        pytest.fail("Connected without opt-in")
    assert not (Path(os.environ["XDG_DATA_HOME"]) / "bt-music-remote/online").exists()


@pytest.fixture
def keyring(monkeypatch):
    bus = Mock()
    bus.items = []
    monkeypatch.setattr(secretstorage, "dbus_init", lambda: bus)
    monkeypatch.setattr(secretstorage, "search_items", lambda conn, attrs: iter(conn.items))
    return bus


@pytest.fixture
def signed_in(keyring):
    marker = Path(os.environ["XDG_DATA_HOME"]) / "bt-music-remote/online/enabled"
    marker.parent.mkdir(parents=True)
    marker.write_text(sha256(b'@test').hexdigest())
    item = Mock()
    item.get_secret.return_value = json.dumps(HEADERS).encode()
    keyring.items.append(item)
    return item


def response(status=200):
    result = requests.Response()
    result.status_code = status
    result._content = b"{}"
    return result


def test_read_only_blocks_other_endpoints_and_methods():
    with browser.ReadOnly() as session:
        for method, url in [
            ("POST", "http://music.youtube.com/youtubei/v1/browse"),
            ("GET", HOST + ".example.org/"), ("GET", HOST + "@example.org/"),
            ("GET", API + "browse"), ("POST", HOST), ("POST", API + "playlist/edit"),
        ]:
            with pytest.raises(ValueError):
                session.request(method, url)


def test_read_only_forces_tls_timeouts_no_proxies_or_redirects(monkeypatch):
    redirect = response(302)
    redirect.request = requests.Request("POST", API + "account/account_menu").prepare()
    redirect.headers["Location"] = "https://example.org/"
    send = Mock(side_effect=[response(), response(), redirect, response(429)])
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    with browser.ReadOnly() as session:
        assert not session.trust_env
        session.get(HOST, verify=False, proxies={"https": "https://example.org"})
        session.post(API + "browse?continuation=fake", timeout=None)
        with pytest.raises(ValueError):
            session.post(API + "account/account_menu", allow_redirects=True)
        with pytest.raises(requests.HTTPError) as error:
            session.post(API + "browse")
        assert error.value.response is not None
        assert error.value.response.status_code == 429
    assert send.call_count == 4
    for call in send.call_args_list:
        assert call.kwargs["timeout"] == (5, 15)
        assert call.kwargs["verify"] and not call.kwargs["proxies"]


def test_read_only_checks_cancellation_deadline_and_request_limit(monkeypatch):
    send = Mock(return_value=response())
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    stop = False
    with browser.ReadOnly(lambda: stop) as session:
        session.get(HOST)
        stop = True
        with pytest.raises(TimeoutError):
            session.get(HOST)
        stop = False
        now = time.monotonic()
        monkeypatch.setattr(time, "monotonic", lambda: now + 181)
        with pytest.raises(TimeoutError):
            session.get(HOST)
    with browser.ReadOnly() as session:
        for _ in range(300):
            session.post(API + "browse")
        with pytest.raises(TimeoutError):
            session.get(HOST)
    assert send.call_count == 301


@pytest.fixture
def account(monkeypatch):
    # Actual ytmusicapi 1.12 parser and header generation, fake HTTP responses only.
    header = {
        "accountName": {"runs": [{"text": PRIVATE}]},
        "channelHandle": {"runs": [{"text": "@test"}]},
        "accountPhoto": {"thumbnails": [{"url": "fake"}]},
    }
    popup = {"multiPageMenuRenderer": {"header": {"activeAccountHeaderRenderer": header}}}
    menu = response()
    menu._content = json.dumps({"actions": [{"openPopupAction": {"popup": popup}}]}).encode()
    send = Mock(side_effect=[response(), menu])
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return send


def test_connect_verifies_the_handle_and_propagates_sync_errors(signed_in, account, keyring):
    signed_in.get_secret.return_value = json.dumps({**HEADERS, "X-Extra": PRIVATE}).encode()
    stopped = False
    error = requests.HTTPError(PRIVATE, response=response(401))
    with pytest.raises(requests.HTTPError) as caught:
        with browser.connect(lambda: stopped) as (api, key):
            assert isinstance(api, YTMusic) and api.auth_type == AuthType.BROWSER
            assert key == sha256(b"@test").hexdigest()
            keyring.close.assert_called_once()
            request = account.call_args.args[0]
            assert request.url.startswith(API + "account/account_menu?")
            assert request.headers["origin"] == HOST and "X-Extra" not in request.headers
            assert request.headers["cookie"] == HEADERS["cookie"]
            stopped = True
            with pytest.raises(TimeoutError):
                api.get_library_albums()
            stopped = False
            account.side_effect = error
            api.get_library_albums()
    assert caught.value is error


def test_prefer_channel_id_to_handle(signed_in, account, monkeypatch):
    channel = "UC" + "a" * 22
    info = {"channelId": channel, "channelHandle": "@changing"}
    browser._marker().write_text(sha256(channel.encode()).hexdigest())
    monkeypatch.setattr(YTMusic, "get_account_info", lambda _: info)
    with browser.connect() as (_, key):
        assert key == sha256(channel.encode()).hexdigest()


@pytest.mark.parametrize("handle", [None, "", "@", "not a handle", [PRIVATE]])
def test_display_name_alone_cannot_identify_a_profile(signed_in, account, monkeypatch, handle):
    info = {"accountName": PRIVATE, "channelHandle": handle}
    monkeypatch.setattr(YTMusic, "get_account_info", lambda _: info)
    with pytest.raises(browser.SignInRequired), browser.connect():
        pytest.fail("No reliable account identity")


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_pre_yield_errors_are_safe_but_distinguish_rejection(signed_in, account, status):
    account.side_effect = requests.HTTPError(PRIVATE, response=response(status))
    with pytest.raises(browser.SessionError) as caught, browser.connect():
        pytest.fail("No account verification")
    assert isinstance(caught.value, browser.SignInRequired) == (status in (401, 403))
    assert PRIVATE not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("raw", [b"/not/a/file", b"{}", b"[]",
                                 json.dumps({**HEADERS, "authorization": "Bearer fake"}).encode()])
def test_bad_saved_session_never_reaches_network(signed_in, raw):
    signed_in.get_secret.return_value = raw
    with pytest.raises(browser.SignInRequired), browser.connect():
        pytest.fail("Invalid session")


def test_missing_or_locked_item_does_not_prompt(signed_in, keyring):
    signed_in.get_secret.side_effect = secretstorage.LockedException(PRIVATE)
    with pytest.raises(browser.SessionError, match="keyring") as caught, browser.connect():
        pytest.fail("Locked session")
    assert PRIVATE not in str(caught.value)
    signed_in.unlock.assert_not_called()
    keyring.items.clear()
    with pytest.raises(browser.SignInRequired), browser.connect():
        pytest.fail("Missing session")


def test_setup_verify_reopen_and_forget(keyring, account, monkeypatch):
    def store(label, attrs, value, replace=False):
        assert replace and attrs == browser._ATTRIBUTES
        item = Mock()
        item.get_secret.return_value = value
        item.delete.side_effect = lambda: keyring.items.remove(item)
        keyring.items[:] = [item]
        return item

    collection = Mock()
    collection.create_item.side_effect = store
    monkeypatch.setattr(secretstorage, 'get_default_collection', lambda _: collection)
    monkeypatch.setattr(browser, '_prompt', lambda: json.dumps({**HEADERS, 'extra': 'not persisted'}))
    browser.configure()
    assert browser.enabled() and browser.profile() == sha256(b'@test').hexdigest()
    assert PRIVATE not in browser._marker().read_text()
    assert json.loads(keyring.items[0].get_secret()) == HEADERS
    account.side_effect = [response()]  # Visitor lookup for the second client.
    monkeypatch.setattr(YTMusic, 'get_account_info', lambda _: {'channelHandle': '@another'})
    with pytest.raises(browser.SignInRequired), browser.connect():
        pytest.fail('must never use another profile')
    browser.forget()
    assert not browser.enabled() and not keyring.items


def test_no_interactive_input_never_writes_or_reads_keyring():
    with pytest.raises(browser.SessionError, match='terminal'):
        browser.configure()
    assert not browser.enabled()


def test_failed_verification_preserves_old_session(signed_in, keyring, account, monkeypatch):
    monkeypatch.setattr(browser, '_prompt', lambda: json.dumps(HEADERS))
    account.side_effect = requests.HTTPError(PRIVATE, response=response(401))
    with pytest.raises(browser.SignInRequired):
        browser.configure()
    assert browser.enabled() and keyring.items == [signed_in]
    keyring.close.assert_not_called()
