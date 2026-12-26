"""Tests for local YouTube Music OAuth configuration."""
from pathlib import Path
from unittest.mock import ANY

import pytest

from ytmusic_connect.config import (
    ConfigurationError,
    YTMusicConfig,
    default_device_aliases_path,
    load_device_aliases,
    load_ytmusic_config,
    save_device_aliases,
    secure_oauth_file,
)
from ytmusic_connect.ytmusic import (
    YTMusicAuthenticationRequired,
    create_ytmusic_api,
)


def test_missing_config_keeps_public_search_unauthenticated(tmp_path: Path) -> None:
    config = load_ytmusic_config(
        config_path=tmp_path / "missing.toml",
        environ={},
    )

    assert config.config_path == tmp_path / "missing.toml"
    assert config.oauth_file == tmp_path / "oauth.json"
    assert config.client_id is None
    assert config.client_secret is None


def test_config_resolves_relative_oauth_path_and_env_overrides(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """[ytmusic]\noauth_file = \"tokens/oauth.json\"\nclient_id = \"toml-id\"\nclient_secret = \"toml-secret\"\n""",
        encoding="utf-8",
    )

    config = load_ytmusic_config(
        config_path=config_path,
        environ={
            "YTMUSIC_CONNECT_YT_CLIENT_ID": "environment-id",
            "YTMUSIC_CONNECT_YT_CLIENT_SECRET": "environment-secret",
        },
    )

    assert config.oauth_file == tmp_path / "tokens" / "oauth.json"
    assert config.client_id == "environment-id"
    assert config.client_secret == "environment-secret"


def test_authenticated_factory_passes_oauth_file_and_credentials(tmp_path: Path) -> None:
    oauth_file = tmp_path / "oauth.json"
    oauth_file.write_text("{}", encoding="utf-8")
    config = YTMusicConfig(
        config_path=tmp_path / "config.toml",
        oauth_file=oauth_file,
        client_id="client-id",
        client_secret="client-secret",
    )
    calls: dict[str, object] = {}

    class FakeCredentials:
        def __init__(self, client_id: str, client_secret: str) -> None:
            calls["credentials"] = (client_id, client_secret)

    class FakeYTMusic:
        def __init__(self, **kwargs: object) -> None:
            calls["ytmusic"] = kwargs

    create_ytmusic_api(config, FakeYTMusic, FakeCredentials)

    assert calls["credentials"] == ("client-id", "client-secret")
    assert calls["ytmusic"] == {
        "auth": str(oauth_file),
        "oauth_credentials": ANY,
    }


def test_factory_uses_unauthenticated_client_when_no_oauth_file_exists(tmp_path: Path) -> None:
    config = YTMusicConfig(
        config_path=tmp_path / "config.toml",
        oauth_file=tmp_path / "oauth.json",
        client_id=None,
        client_secret=None,
    )
    calls: list[dict[str, object]] = []

    class FakeYTMusic:
        def __init__(self, **kwargs: object) -> None:
            calls.append(kwargs)

    create_ytmusic_api(config, FakeYTMusic, object)

    assert calls == [{}]


def test_factory_explains_when_token_exists_without_client_credentials(tmp_path: Path) -> None:
    oauth_file = tmp_path / "oauth.json"
    oauth_file.write_text("{}", encoding="utf-8")
    config = YTMusicConfig(
        config_path=tmp_path / "config.toml",
        oauth_file=oauth_file,
        client_id=None,
        client_secret=None,
    )

    with pytest.raises(YTMusicAuthenticationRequired, match="client_id and client_secret"):
        create_ytmusic_api(config, object, object)


def test_secure_oauth_file_restricts_token_permissions(tmp_path: Path) -> None:
    oauth_file = tmp_path / "oauth.json"
    oauth_file.write_text("{}", encoding="utf-8")
    oauth_file.chmod(0o664)

    secure_oauth_file(oauth_file)

    assert oauth_file.stat().st_mode & 0o777 == 0o600


def test_device_aliases_persist_by_adb_serial_and_drop_blank_values(tmp_path: Path) -> None:
    aliases_path = tmp_path / "device_aliases.json"

    save_device_aliases(
        {
            "192.168.1.50:5555": "Living room tablet",
            "  ": "ignored",
            "usb-serial": "  ",
        },
        aliases_path=aliases_path,
    )

    assert load_device_aliases(aliases_path=aliases_path) == {
        "192.168.1.50:5555": "Living room tablet"
    }


def test_device_aliases_use_the_same_xdg_config_directory_as_oauth_settings(tmp_path: Path) -> None:
    aliases_path = default_device_aliases_path(environ={"XDG_CONFIG_HOME": str(tmp_path)})

    assert aliases_path == tmp_path / "ytmusic-connect" / "device_aliases.json"


def test_invalid_device_aliases_file_reports_a_configuration_error(tmp_path: Path) -> None:
    aliases_path = tmp_path / "device_aliases.json"
    aliases_path.write_text("[]", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="JSON object"):
        load_device_aliases(aliases_path=aliases_path)
