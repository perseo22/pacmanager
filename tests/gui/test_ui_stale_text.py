"""Regressions for stale/ghost text in the UI (2026-12-24 audit).

Each test pins one "text that should disappear but doesn't" bug found in the
ghost-text audit:

* hiding the header search left the tree filtered to the old query (rows
  vanished with no visible cause),
* the keybindings editor dropped its search filter on every list rebuild,
* the PCC target row's subtitle kept claiming "Ready" after a send (and the
  5s rebuild reset the status entirely),
* cancelling a pipe run left "Exit Code: Running" on screen,
* the master-password error label stayed visible while retrying,
* the group editor kept stale terminal-override text when a group inherited.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
    Group,
    GroupDefaults,
    TerminalOverrides,
)
from pac_manager.sessions import SessionRecord  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.StaleText{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.2) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _store(tmp_path: Path) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    return store


# -- 1. header search must clear the tree filter when hidden ----------------


def test_hiding_header_search_clears_the_tree_filter(
    application: Adw.Application, tmp_path: Path
) -> None:
    from pac_manager.ui import main_window as main_window_module

    store = _store(tmp_path)
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)
    try:
        tree_view = window._sidebar.tree_view
        # Simulate the user having typed a query (the entry signal fires).
        window.search_entry.set_text("prod")
        window._on_search_changed(window.search_entry)
        assert tree_view._filter_text == "prod"

        # Escape / toggle-off clears the entry programmatically, which does
        # NOT emit "search-changed" — the filter must be cleared explicitly.
        window._hide_search()
        assert tree_view._filter_text == ""
    finally:
        window.destroy()
        _pump(0.2)


# -- 2. keybindings search filter survives a list rebuild --------------------


def test_keybindings_filter_survives_repopulate(tmp_path: Path) -> None:
    from pac_manager.ui.editor.keybindings_editor import KeybindingRow, KeybindingsEditor

    store = _store(tmp_path)
    editor = KeybindingsEditor(None, store)  # type: ignore[arg-type]
    try:

        def all_rows() -> list[KeybindingRow]:
            return [*editor._app_rows, *editor._win_rows]

        def visible_rows() -> list[str]:
            return [r._entry.action_name for r in all_rows() if r.get_visible()]

        # The rows used to be invisible to iter_children (AdwPreferencesGroup
        # nests them), so the filter matched nothing and repopulating piled
        # up duplicate rows. Both are pinned here.
        total = len(all_rows())
        assert total > 0, "the editor should have built its rows"

        editor._search_entry.set_text("Quit")
        editor._on_search_changed(editor._search_entry)
        before = visible_rows()
        assert before, "the search should match at least the Quit action"
        assert len(before) < total, "the search should hide the non-matching rows"

        # Any binding change/reset/capture repopulates the list; the filter
        # used to be silently dropped there, and the old rows used to stick
        # around as duplicates.
        editor._populate_bindings()
        assert len(all_rows()) == total, "repopulate must not duplicate rows"
        assert visible_rows() == before
    finally:
        editor.destroy()


# -- 3. PCC target row keeps its status in subtitle AND label ----------------


def test_target_row_status_renders_in_subtitle_and_label() -> None:
    from pac_manager.ui.pcc import TargetRow

    conn = Connection(id=uuid.uuid4().hex, name="srv", type=ConnectionType.SSH, host="h", user="u")
    session = SessionRecord(session_id="s1", connection_id=conn.id, connection=conn)
    row = TargetRow(session, None)
    assert "Ready" in row.get_subtitle()

    row.set_status("Sent")
    assert row.status == "Sent"
    assert "Sent" in row.get_subtitle(), "the subtitle must not keep claiming Ready"
    assert row._status_label.get_label() == "Sent"

    # Restoring across the periodic rebuild must not re-notify.
    notified: list[tuple[str, str]] = []
    row2 = TargetRow(session, None, on_status_change=lambda sid, st: notified.append((sid, st)))
    row2.set_status("Sent", notify=False)
    assert notified == []
    assert "Sent" in row2.get_subtitle()


# -- 4. cancelling a pipe run clears the run labels --------------------------


class _FakeProc:
    """Stands in for a running process; the kill targets a non-existent pid
    (suppressed) so no real signal is sent."""

    pid = 999_999_999

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_pipe_cancel_clears_exit_code_and_duration(tmp_path: Path) -> None:
    from pac_manager.ui.pipe_view import PipeViewWindow

    store = _store(tmp_path)
    window = PipeViewWindow(None, None, store)  # type: ignore[arg-type]
    try:
        # What a started run leaves on screen:
        window._set_exit_code("Running")
        window._set_duration_ms(1234)
        window._process = _FakeProc()  # type: ignore[assignment]

        window._on_cancel_clicked(None)

        assert window._exit_code_label.get_label() == "Exit Code: N/A"
        assert "0 ms" in window._duration_label.get_label()
    finally:
        window.destroy()


def test_pipe_normal_completion_keeps_its_exit_code(tmp_path: Path) -> None:
    """The completion path must NOT be wiped by the shared UI reset — the
    cancel-clearing lives in the cancel path, not in _reset_ui()."""
    from pac_manager.ui.pipe_view import PipeViewWindow

    store = _store(tmp_path)
    window = PipeViewWindow(None, None, store)  # type: ignore[arg-type]
    try:
        window._set_status("Finished")
        window._set_duration_ms(4321)
        window._set_exit_code("0")
        window._reset_ui()  # what _on_process_exit calls at the end

        assert window._exit_code_label.get_label() == "Exit Code: 0"
        assert "4321 ms" in window._duration_label.get_label()
    finally:
        window.destroy()


# -- 5. master-password error clears when the user retries -------------------


def test_master_password_error_clears_on_typing() -> None:
    from pac_manager.ui.master_password import MasterPasswordDialog

    dialog = MasterPasswordDialog(setup=False, on_result=lambda _pw: None)
    try:
        dialog._show_error("Incorrect master password.")
        assert dialog._error.get_visible()

        # Typing a correction hides the stale error immediately.
        dialog._password.set_text("correct-horse")
        assert not dialog._error.get_visible()
    finally:
        dialog.close()


# -- 6. group editor resets terminal overrides when inheriting ---------------


def test_group_editor_resets_terminal_overrides_on_repopulate(tmp_path: Path) -> None:
    from pac_manager.ui.editor.group_editor import GroupEditor

    store = _store(tmp_path)
    overridden = Group(
        id=uuid.uuid4().hex,
        name="overridden",
        defaults=GroupDefaults(
            terminal=TerminalOverrides(font="Mono", theme="Nord", scrollback=5000)
        ),
    )
    editor = GroupEditor(None, store, group=overridden)  # type: ignore[arg-type]
    try:
        font_desc = editor._default_terminal_font_button.get_font_desc()
        assert font_desc is not None
        assert font_desc.to_string() == "Mono"
        assert editor._default_terminal_scrollback_entry.get_text() == "5000"
        assert editor._default_terminal_theme_combo.get_selected() != 0

        # Repopulate with a group that inherits its terminal: every override
        # field must reset, not keep the previous group's values.
        inherited = Group(id=uuid.uuid4().hex, name="inherited")
        editor._group = inherited
        editor._populate_form()

        font_desc = editor._default_terminal_font_button.get_font_desc()
        assert font_desc is not None
        assert font_desc.to_string() == "Normal"  # Empty font description
        assert editor._default_terminal_scrollback_entry.get_text() == ""
        assert editor._default_terminal_theme_combo.get_selected() == 0
    finally:
        editor.destroy()
