"""GUI smoke tests for the P5-12 external-modification guard.

Verifies the window-level plumbing: the periodic check flags a conflict,
the dialog is shown at most once per conflict state, the flag resets when
the conflict clears, and ``_save_config`` routes the conflict exception to
the dialog instead of crashing the caller. Skipped without a display.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui.main_window import PacManagerWindow  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PACManagerConflictTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


@pytest.fixture
def window_and_store(
    application: Adw.Application, tmp_path: Path
) -> Iterator[tuple[PacManagerWindow, ConfigStore]]:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.save()  # materialise the file and record its signature
    window = PacManagerWindow(application=application, config_store=store)
    try:
        yield window, store
    finally:
        if window._conflict_check_id is not None:
            GLib.source_remove(window._conflict_check_id)
            window._conflict_check_id = None
        window.destroy()
        store.close()


def _change_externally(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n# external change\n", encoding="utf-8")


def test_periodic_check_flags_conflict_and_shows_dialog_once(
    window_and_store: tuple[PacManagerWindow, ConfigStore],
) -> None:
    window, store = window_and_store
    assert window._check_config_conflict() is False  # no conflict yet

    _change_externally(store.path)

    assert window._check_config_conflict() is True
    assert window._conflict_dialog_shown is True
    # A second tick must not stack another dialog.
    window._check_config_conflict()
    assert window._conflict_dialog_shown is True


def test_conflict_flag_resets_after_reload(
    window_and_store: tuple[PacManagerWindow, ConfigStore],
) -> None:
    window, store = window_and_store
    _change_externally(store.path)
    assert window._check_config_conflict() is True

    store.load()  # resolves the conflict ( Reload path at store level )
    assert window._check_config_conflict() is False
    assert window._conflict_dialog_shown is False


def test_save_config_routes_conflict_to_dialog(
    window_and_store: tuple[PacManagerWindow, ConfigStore],
) -> None:
    window, store = window_and_store
    _change_externally(store.path)

    # Must not raise: the conflict is surfaced via the dialog flag.
    window._save_config()
    assert window._conflict_dialog_shown is True
    assert store.check_conflict() is True  # still unsaved/unchosen

    # Overwrite path resolves it.
    window._save_config(force=True)
    assert window._conflict_dialog_shown is False
    assert store.check_conflict() is False
