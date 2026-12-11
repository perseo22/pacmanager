"""Shared pytest configuration.

No test may read or write the real user configuration or cache directories.
The autouse fixture below gives every test a private ``HOME`` and XDG tree, as
required by plan §13.2.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Path]]:
    """Point HOME and all XDG base directories at a per-test temporary tree."""
    home = tmp_path / "home"
    config = tmp_path / "config"
    state = tmp_path / "state"
    cache = tmp_path / "cache"
    data = tmp_path / "data"
    runtime = tmp_path / "runtime"
    for directory in (home, config, state, cache, data):
        directory.mkdir()
    runtime.mkdir(mode=0o700)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("PAC_MANAGER_CONFIG", str(config / "pac-manager" / "pac.yml"))
    monkeypatch.delenv("PAC_MANAGER_DEBUG", raising=False)
    monkeypatch.setenv("TZ", "UTC")

    yield {
        "home": home,
        "config": config,
        "state": state,
        "cache": cache,
        "data": data,
        "runtime": runtime,
    }
