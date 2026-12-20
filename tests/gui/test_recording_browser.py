"""GUI tests for the session recording browser (P3-15).

The scanning logic is unit-tested in ``tests/unit/test_recording_browser.py``;
these cover the window: what it lists, the filter, the delete confirmation,
the empty state, singleton reuse, and that the action is wired into the menu
and the command palette.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui import recording_browser as browser_module  # noqa: E402
from pac_manager.ui.recording_browser import RecordingBrowserWindow  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.RecordingBrowser{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A kept folder and a scratch folder, both inside the test's tmp dir."""
    kept = tmp_path / "my logs"
    scratch = tmp_path / "session-logs"
    kept.mkdir()
    scratch.mkdir()
    monkeypatch.setattr(constants, "scratch_logs_dir", lambda: scratch)
    return kept, scratch


class _FakeDialog:
    """Stands in for the confirmation dialog."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self._handler: Any = None
        self.presented = False

    def connect(self, _signal: str, handler: Any) -> None:
        self._handler = handler

    def present(self, *_args: Any) -> None:
        self.presented = True
        # Answer with the scripted response, like a user clicking it.
        if self._handler is not None and self._responses:
            self._handler(self, self._responses.pop(0))


def _store(tmp_path: Path, kept: Path) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.config.settings.logging.directory = str(kept)
    return store


def _row_names(window: RecordingBrowserWindow) -> list[str]:
    names: list[str] = []
    child = window._list.get_first_child()
    while child is not None:
        box = child.get_child()
        texts = box.get_first_child()
        title = texts.get_first_child()
        names.append(title.get_text())
        child = child.get_next_sibling()
    return names


def _subtitles(window: RecordingBrowserWindow) -> list[str]:
    texts: list[str] = []
    child = window._list.get_first_child()
    while child is not None:
        box = child.get_child()
        texts.append(box.get_first_child().get_last_child().get_text())
        child = child.get_next_sibling()
    return texts


def test_lists_both_folders_newest_first(
    application: Adw.Application, dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    kept, scratch = dirs
    (scratch / "old.log").write_text("x")
    os.utime(scratch / "old.log", (time.time() - 600, time.time() - 600))
    (kept / "web-01_20260101_101010.log").write_text("y")
    (kept / "notes.txt").write_text("not a recording")

    window = RecordingBrowserWindow(_store(tmp_path, kept))
    try:
        names = _row_names(window)
        assert names == ["web-01_20260101_101010.log", "old.log"]
        subtitles = _subtitles(window)
        assert "Saved" in subtitles[0]
        assert "Temporary" in subtitles[1]
        assert window._empty.get_visible() is False
    finally:
        window.close()


def test_the_filter_narrows_the_list(
    application: Adw.Application, dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    kept, scratch = dirs
    (scratch / "web-01.log").write_text("x")
    (scratch / "db-02.log").write_text("x")

    window = RecordingBrowserWindow(_store(tmp_path, kept))
    try:
        assert len(_row_names(window)) == 2
        window._search.set_text("web")
        assert _row_names(window) == ["web-01.log"]
        window._search.set_text("nothing")
        assert _row_names(window) == []
        assert window._empty.get_visible() is True
        window._search.set_text("")
        assert len(_row_names(window)) == 2
    finally:
        window.close()


def test_an_empty_setup_shows_the_empty_state(
    application: Adw.Application, dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    window = RecordingBrowserWindow(_store(tmp_path, dirs[0]))
    try:
        assert _row_names(window) == []
        assert window._empty.get_visible() is True
        assert window._group.get_visible() is False
    finally:
        window.close()


def test_deleting_a_recording_asks_first(
    application: Adw.Application,
    dirs: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancel keeps the file; delete removes it and refreshes the list."""
    kept, scratch = dirs
    victim = scratch / "web-01.log"
    victim.write_text("transcript")

    dialogs: list[_FakeDialog] = []
    scripted: list[list[str]] = [["cancel"], ["delete"]]

    def fake_alert(*_args: Any, **_kwargs: Any) -> _FakeDialog:
        dialog = _FakeDialog(scripted.pop(0) if scripted else ["cancel"])
        dialogs.append(dialog)
        return dialog

    monkeypatch.setattr(browser_module, "alert_dialog", fake_alert)

    window = RecordingBrowserWindow(_store(tmp_path, kept))
    try:
        # Cancel.
        window._delete_recording(window._recordings[0])
        assert dialogs[-1].presented is True
        assert victim.exists(), "cancelling must keep the recording"

        # Delete.
        window._delete_recording(window._recordings[0])
        assert not victim.exists(), "deleting did not remove the recording"
        assert _row_names(window) == []
    finally:
        window.close()


def test_kept_recordings_have_no_delete_button(
    application: Adw.Application, dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    """Only disposable recordings can be deleted from the browser.

    A kept row carries just Open; a temporary one carries Open + Delete.
    """
    kept, scratch = dirs
    (kept / "web-01.log").write_text("x")
    os.utime(kept / "web-01.log", (time.time() - 600, time.time() - 600))
    (scratch / "abc.log").write_text("x")

    window = RecordingBrowserWindow(_store(tmp_path, kept))
    try:
        # Newest first, so the scratch recording is row 0 and the kept one 1.
        assert _row_names(window) == ["abc.log", "web-01.log"]
        rows = []
        child = window._list.get_first_child()
        while child is not None:
            rows.append(child.get_child())
            child = child.get_next_sibling()
        assert _button_count(rows[1]) == 1, "a kept recording offered Delete"
        assert _button_count(rows[0]) == 2, "a temporary recording has no Delete"
    finally:
        window.close()


def _button_count(box: Gtk.Box) -> int:
    count = 0
    child = box.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Button):
            count += 1
        child = child.get_next_sibling()
    return count


def test_show_recording_browser_reuses_one_window(
    application: Adw.Application, dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    """Like PCC and Pipe Output, there is exactly one browser."""
    kept, _scratch = dirs
    (kept / "web-01.log").write_text("x")
    store = _store(tmp_path, kept)

    first = browser_module.show_recording_browser(store)
    try:
        assert isinstance(first, RecordingBrowserWindow)
        second = browser_module.show_recording_browser(store)
        assert second is first
        assert len(_row_names(first)) == 1
    finally:
        first.close()


def test_the_action_is_registered_and_in_the_tools_menu(
    application: Adw.Application, tmp_path: Path, dirs: tuple[Path, Path]
) -> None:
    from pac_manager.ui import actions as actions_module
    from pac_manager.ui import menus

    defn = next(d for d in actions_module.ALL_ACTIONS if d.name == "recordings")
    assert defn.parameter_type is None, "the command palette needs it parameter-less"
    assert defn.accelerator is None

    recorded: list[str] = []
    original = menus._item

    def spy(label: str, action: str, *, parameter: str | None = None):  # type: ignore[no-untyped-def]
        recorded.append(action)
        return original(label, action, parameter=parameter)

    import unittest.mock as mock

    with mock.patch.object(menus, "_item", spy):
        menus.build_menubar_model()
    assert "app.recordings" in recorded

    store = _store(tmp_path, dirs[0])
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        # ``recordings`` is an app action (like pcc/pipe), so the window does
        # not own it — it must have a handler for the app to dispatch to.
        assert "recordings" in window._app_handlers
        assert window._app_handlers["recordings"] == window._on_recordings_action
    finally:
        window.destroy()
