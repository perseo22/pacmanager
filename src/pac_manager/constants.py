"""Application identity, file names, and effective XDG locations.

Environment overrides are evaluated on every call rather than at import time,
so tests and a running process can change them without stale values.
"""

from __future__ import annotations

from pathlib import Path

from pac_manager import __version__
from pac_manager.util import paths

APP_ID = "org.pacmanager.PACManager"
APP_NAME = "PAC Manager"
APP_DIR_NAME = "pac-manager"
VERSION = __version__

CONFIG_FILE_NAME = "pac.yml"
LOGS_DIR_NAME = "logs"
SCRATCH_LOGS_DIR_NAME = "session-logs"
APP_LOG_FILE_NAME = "app.log"
CRASH_LOG_FILE_NAME = "crash.log"

CONFIG_ENV_VAR = "PAC_MANAGER_CONFIG"
STATE_DIR_ENV_VAR = "PAC_MANAGER_STATE_DIR"
CACHE_DIR_ENV_VAR = "PAC_MANAGER_CACHE_DIR"
DATA_DIR_ENV_VAR = "PAC_MANAGER_DATA_DIR"
DEBUG_ENV_VAR = "PAC_MANAGER_DEBUG"
FLATPAK_ENV_VAR = "FLATPAK_ID"

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 5


def default_config_file() -> Path:
    """Return the default config path: ``$XDG_CONFIG_HOME/pac-manager/pac.yml``."""
    return paths.xdg_config_home() / APP_DIR_NAME / CONFIG_FILE_NAME


def config_file() -> Path:
    """Return the effective config path, honoring ``PAC_MANAGER_CONFIG``."""
    override = paths.env_path(CONFIG_ENV_VAR)
    return override if override is not None else default_config_file()


def config_dir() -> Path:
    """Return the directory that owns the effective config and its lock/backups."""
    return config_file().parent


def state_dir() -> Path:
    """Return the state directory, honoring ``PAC_MANAGER_STATE_DIR``."""
    override = paths.env_path(STATE_DIR_ENV_VAR)
    return override if override is not None else paths.xdg_state_home() / APP_DIR_NAME


def cache_dir() -> Path:
    """Return the cache directory, honoring ``PAC_MANAGER_CACHE_DIR``."""
    override = paths.env_path(CACHE_DIR_ENV_VAR)
    return override if override is not None else paths.xdg_cache_home() / APP_DIR_NAME


def data_dir() -> Path:
    """Return the data directory, honoring ``PAC_MANAGER_DATA_DIR``."""
    override = paths.env_path(DATA_DIR_ENV_VAR)
    return override if override is not None else paths.xdg_data_home() / APP_DIR_NAME


def logs_dir() -> Path:
    """Return the session-log directory (``<state>/logs``)."""
    return state_dir() / LOGS_DIR_NAME


def scratch_logs_dir() -> Path:
    """Return the disposable session-recording directory (``<state>/session-logs``).

    Every terminal session is recorded here from the moment it starts (P3-14),
    so nothing the terminal shows is ever missed regardless of size. These
    recordings are temporary: they are deleted when the session's tab closes
    and when the application stops, and any leftovers from a previous run are
    purged at startup. The "Save Session Log…" action promotes one into
    :func:`logs_dir` when the user wants to keep it.
    """
    return state_dir() / SCRATCH_LOGS_DIR_NAME


def app_log_file() -> Path:
    """Return the rotating application log path (``<state>/app.log``)."""
    return state_dir() / APP_LOG_FILE_NAME


def crash_log_file() -> Path:
    """Return the local crash-report path (``<state>/crash.log``)."""
    return state_dir() / CRASH_LOG_FILE_NAME


def is_flatpak() -> bool:
    """Check if running inside a Flatpak sandbox."""
    import os

    return os.environ.get(FLATPAK_ENV_VAR) == APP_ID


def get_bundled_binary(name: str) -> Path | None:
    """Get path to a bundled binary (openssh, mosh) in Flatpak."""
    if is_flatpak():
        return Path(f"/app/bin/{name}")
    return None
