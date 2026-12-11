"""Smoke tests for the repository skeleton (P0-01/P0-02)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import pac_manager
import pac_manager.__main__ as entry


def test_version_is_5_0_0() -> None:
    assert pac_manager.__version__ == "5.0.0"


def test_main_prints_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        entry.main(["--version"])
    assert raised.value.code == 0
    assert capsys.readouterr().out == "PAC Manager 5.0.0\n"


def test_xdg_fixture_isolates_home(isolated_xdg: dict[str, Path]) -> None:
    assert Path(os.environ["HOME"]) == isolated_xdg["home"]
    assert Path(os.environ["XDG_CONFIG_HOME"]) == isolated_xdg["config"]
    assert Path(os.environ["XDG_STATE_HOME"]) == isolated_xdg["state"]
    assert Path(os.environ["XDG_CACHE_HOME"]) == isolated_xdg["cache"]
    assert Path(os.environ["XDG_DATA_HOME"]) == isolated_xdg["data"]
    assert Path(os.environ["XDG_RUNTIME_DIR"]) == isolated_xdg["runtime"]
