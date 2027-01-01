"""Tests for XDG path resolution and application locations (P0-03)."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from pac_manager import constants
from pac_manager.util import paths

_XDG_VARS = (
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)
_APP_VARS = (
    "PAC_MANAGER_CONFIG",
    "PAC_MANAGER_STATE_DIR",
    "PAC_MANAGER_CACHE_DIR",
    "PAC_MANAGER_DATA_DIR",
)


def _clear(monkeypatch: pytest.MonkeyPatch, names: tuple[str, ...]) -> None:
    for name in names:
        monkeypatch.delenv(name, raising=False)


def test_app_identity() -> None:
    assert constants.APP_ID == "org.pacmanager.PACManager"
    assert constants.APP_NAME == "PAC Manager"
    assert constants.VERSION == "5.0.1"


def test_xdg_defaults_follow_home(
    isolated_xdg: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear(monkeypatch, (*_XDG_VARS, *_APP_VARS))
    home = isolated_xdg["home"]

    assert paths.xdg_config_home() == home / ".config"
    assert paths.xdg_state_home() == home / ".local" / "state"
    assert paths.xdg_cache_home() == home / ".cache"
    assert paths.xdg_data_home() == home / ".local" / "share"

    app_config = home / ".config" / constants.APP_DIR_NAME
    app_state = home / ".local" / "state" / constants.APP_DIR_NAME
    app_cache = home / ".cache" / constants.APP_DIR_NAME
    app_data = home / ".local" / "share" / constants.APP_DIR_NAME

    assert constants.config_file() == app_config / constants.CONFIG_FILE_NAME
    assert constants.config_dir() == app_config
    assert constants.state_dir() == app_state
    assert constants.cache_dir() == app_cache
    assert constants.data_dir() == app_data
    assert constants.logs_dir() == app_state / constants.LOGS_DIR_NAME
    assert constants.app_log_file() == app_state / constants.APP_LOG_FILE_NAME
    assert constants.crash_log_file() == app_state / constants.CRASH_LOG_FILE_NAME


def test_xdg_overrides_are_used(
    isolated_xdg: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(isolated_xdg["config"]))
    monkeypatch.setenv("XDG_STATE_HOME", str(isolated_xdg["state"]))
    monkeypatch.setenv("XDG_CACHE_HOME", str(isolated_xdg["cache"]))
    monkeypatch.setenv("XDG_DATA_HOME", str(isolated_xdg["data"]))

    assert paths.xdg_config_home() == isolated_xdg["config"]
    assert paths.xdg_state_home() == isolated_xdg["state"]
    assert paths.xdg_cache_home() == isolated_xdg["cache"]
    assert paths.xdg_data_home() == isolated_xdg["data"]
    assert constants.config_file() == (
        isolated_xdg["config"] / constants.APP_DIR_NAME / constants.CONFIG_FILE_NAME
    )


def test_relative_xdg_values_are_ignored(
    isolated_xdg: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/config")
    assert paths.xdg_config_home() == isolated_xdg["home"] / ".config"


def test_app_path_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "custom" / "my-pac.yml"
    state = tmp_path / "custom-state"
    cache = tmp_path / "custom-cache"
    data = tmp_path / "custom-data"
    monkeypatch.setenv("PAC_MANAGER_CONFIG", str(config))
    monkeypatch.setenv("PAC_MANAGER_STATE_DIR", str(state))
    monkeypatch.setenv("PAC_MANAGER_CACHE_DIR", str(cache))
    monkeypatch.setenv("PAC_MANAGER_DATA_DIR", str(data))

    assert constants.config_file() == config
    assert constants.config_dir() == config.parent
    assert constants.state_dir() == state
    assert constants.cache_dir() == cache
    assert constants.data_dir() == data
    assert constants.app_log_file() == state / constants.APP_LOG_FILE_NAME


def test_app_override_expands_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "fake-home"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PAC_MANAGER_CONFIG", "~/custom.yml")
    assert constants.config_file() == fake_home / "custom.yml"


def test_env_path_empty_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAC_MANAGER_STATE_DIR", "")
    assert paths.env_path("PAC_MANAGER_STATE_DIR") is None


def test_ensure_dir_applies_private_mode(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "private"
    returned = paths.ensure_dir(target, mode=0o700)

    assert returned == target
    assert target.is_dir()
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
