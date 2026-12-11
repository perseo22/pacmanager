"""XDG base-directory resolution and private directory helpers.

The functions here are intentionally free of application state so they can be
used by configuration, logging, and packaging code without import cycles.
Every lookup reads the environment on each call; this keeps tests that
override ``HOME``/``XDG_*`` reliable.
"""

from __future__ import annotations

import os
from pathlib import Path


def _xdg_home(variable: str, fallback: str) -> Path:
    """Return an absolute XDG directory, falling back to ``$HOME/<fallback>``.

    Per the XDG Base Directory specification, a relative or empty value is
    ignored. ``~`` expansion is applied before the absolute-path check.
    """
    raw = os.environ.get(variable, "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            return candidate
    return Path.home() / fallback


def xdg_config_home() -> Path:
    """Return ``$XDG_CONFIG_HOME`` or ``~/.config``."""
    return _xdg_home("XDG_CONFIG_HOME", ".config")


def xdg_state_home() -> Path:
    """Return ``$XDG_STATE_HOME`` or ``~/.local/state``."""
    return _xdg_home("XDG_STATE_HOME", ".local/state")


def xdg_cache_home() -> Path:
    """Return ``$XDG_CACHE_HOME`` or ``~/.cache``."""
    return _xdg_home("XDG_CACHE_HOME", ".cache")


def xdg_data_home() -> Path:
    """Return ``$XDG_DATA_HOME`` or ``~/.local/share``."""
    return _xdg_home("XDG_DATA_HOME", ".local/share")


def env_path(variable: str) -> Path | None:
    """Return the path in ``variable`` with ``~`` expanded, or ``None``.

    Unlike the XDG variables, application overrides may be relative; callers
    decide how to resolve them.
    """
    raw = os.environ.get(variable, "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def ensure_dir(path: Path, mode: int | None = None) -> Path:
    """Create ``path`` (and parents), optionally applying an exact mode.

    The mode is applied with ``chmod`` after creation so it is not weakened by
    the process umask. Application-owned directories use ``0o700``.
    """
    path.mkdir(parents=True, exist_ok=True)
    if mode is not None:
        path.chmod(mode)
    return path
