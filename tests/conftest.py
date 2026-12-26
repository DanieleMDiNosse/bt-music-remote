"""Never discover personal exports or write to a user's data during tests."""
import pytest


@pytest.fixture(autouse=True)
def isolated_user_paths(monkeypatch, tmp_path):
    home = tmp_path / 'home'
    home.mkdir(exist_ok=True)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('YTMUSIC_CONNECT_OFFLINE_ART', '1')
    # Explicit config overrides otherwise take precedence over this test's home.
    for key in ('CONFIG_FILE', 'YT_OAUTH_FILE', 'YT_CLIENT_ID', 'YT_CLIENT_SECRET'):
        monkeypatch.delenv(f'YTMUSIC_CONNECT_{key}', raising=False)
    for key in ('DATA', 'CONFIG', 'STATE', 'CACHE'):
        monkeypatch.setenv(f'XDG_{key}_HOME', str(home / key.lower()))
    monkeypatch.delenv('XDG_DOWNLOAD_DIR', raising=False)
    monkeypatch.setattr('ytmusic_connect.sync.PROJECT_TAKEOUTS', home / 'zip/takeouts')
