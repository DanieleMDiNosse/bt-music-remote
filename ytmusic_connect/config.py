"""User-local configuration for ytmusic-connect.

Configuration and OAuth tokens live outside the repository by default so that
catalogue browsing can remain unauthenticated while personal Library access is
opt-in.
"""
from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

APP_NAME = "ytmusic-connect"
CONFIG_ENV = "YTMUSIC_CONNECT_CONFIG_FILE"
OAUTH_FILE_ENV = "YTMUSIC_CONNECT_YT_OAUTH_FILE"
CLIENT_ID_ENV = "YTMUSIC_CONNECT_YT_CLIENT_ID"
CLIENT_SECRET_ENV = "YTMUSIC_CONNECT_YT_CLIENT_SECRET"


class ConfigurationError(RuntimeError):
    """The local configuration file is unreadable or malformed."""


@dataclass(frozen=True)
class YTMusicConfig:
    config_path: Path
    oauth_file: Path
    client_id: str | None
    client_secret: str | None

    @property
    def has_client_credentials(self) -> bool:
        return self.client_id is not None and self.client_secret is not None


def default_config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return the XDG-style configuration file path without creating it."""
    env = os.environ if environ is None else environ
    configured = env.get(CONFIG_ENV)
    if configured:
        return Path(configured).expanduser()
    config_home = Path(env.get("XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()
    return config_home / APP_NAME / "config.toml"


def default_device_aliases_path(environ: Mapping[str, str] | None = None) -> Path:
    """Return the user-local device-alias file path without creating it."""
    return default_config_path(environ).parent / "device_aliases.json"


def load_device_aliases(
    *,
    aliases_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Load device aliases keyed by their stable ADB serials."""
    path = (aliases_path or default_device_aliases_path(environ)).expanduser()
    if not path.is_file():
        return {}
    try:
        raw_aliases = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigurationError(f"cannot read device aliases from {path}: {exc}") from exc
    if not isinstance(raw_aliases, dict) or not all(
        isinstance(serial, str) and isinstance(alias, str)
        for serial, alias in raw_aliases.items()
    ):
        raise ConfigurationError("device aliases must be a JSON object mapping serials to aliases")
    return {
        serial.strip(): alias.strip()
        for serial, alias in raw_aliases.items()
        if serial.strip() and alias.strip()
    }


def save_device_aliases(
    aliases: Mapping[str, str],
    *,
    aliases_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Atomically persist non-empty device aliases in the user config directory."""
    path = (aliases_path or default_device_aliases_path(environ)).expanduser()
    normalized = {
        str(serial).strip(): str(alias).strip()
        for serial, alias in aliases.items()
        if str(serial).strip() and str(alias).strip()
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary_path.write_text(
            json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(path)
    except OSError as exc:
        raise ConfigurationError(f"cannot save device aliases to {path}: {exc}") from exc


def _optional_string(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigurationError(f"ytmusic.{field_name} must be a string")
    return value.strip() or None


def _resolve_oauth_file(value: str | None, config_path: Path) -> Path:
    if not value:
        return config_path.parent / "oauth.json"
    path = Path(value).expanduser()
    return path if path.is_absolute() else config_path.parent / path


def load_ytmusic_config(
    *,
    config_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> YTMusicConfig:
    """Load non-secret configuration and environment-overridden OAuth settings."""
    env = os.environ if environ is None else environ
    path = (config_path or default_config_path(env)).expanduser()
    raw_config: dict[str, object] = {}
    if path.is_file():
        try:
            raw_config = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise ConfigurationError(f"cannot read configuration file {path}: {exc}") from exc

    raw_ytmusic = raw_config.get("ytmusic", {})
    if not isinstance(raw_ytmusic, dict):
        raise ConfigurationError("[ytmusic] must be a TOML table")

    file_value = env.get(OAUTH_FILE_ENV) or _optional_string(raw_ytmusic.get("oauth_file"), "oauth_file")
    client_id = env.get(CLIENT_ID_ENV) or _optional_string(raw_ytmusic.get("client_id"), "client_id")
    client_secret = env.get(CLIENT_SECRET_ENV) or _optional_string(raw_ytmusic.get("client_secret"), "client_secret")
    return YTMusicConfig(
        config_path=path,
        oauth_file=_resolve_oauth_file(file_value, path),
        client_id=client_id.strip() if client_id else None,
        client_secret=client_secret.strip() if client_secret else None,
    )


def ensure_config_directory(config: YTMusicConfig) -> None:
    """Create only the private user configuration directory when OAuth setup needs it."""
    config.oauth_file.parent.mkdir(parents=True, exist_ok=True)


def secure_oauth_file(oauth_file: Path) -> None:
    """Restrict a token file to its owner after ytmusicapi creates or refreshes it."""
    if oauth_file.is_file():
        oauth_file.chmod(0o600)
