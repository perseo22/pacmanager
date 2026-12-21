"""GUI tests for the GtkSourceView-based cluster script editor.

``ScriptDialog`` now hosts a multi-line :class:`ScriptEditor` backed by
GtkSourceView 5 (shell syntax highlighting) with a plain Gtk.TextView
fallback when the typelib is absent. Variable-token insertion and inline
token completion work in both modes.
"""

from __future__ import annotations

import os
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pac_manager.core.model import ClusterScript, Variable  # noqa: E402
from pac_manager.ui import script_editor as script_editor_module  # noqa: E402
from pac_manager.ui.editor.cluster_editor import ScriptDialog  # noqa: E402
from pac_manager.ui.script_editor import HAS_GTKSOURCE, ScriptEditor  # noqa: E402
from pac_manager.ui.variable_insert import (  # noqa: E402
    variable_sections,
)

if HAS_GTKSOURCE:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module", autouse=True)
def _adw_init() -> None:
    Adw.init()


def _pump(seconds: float = 0.15) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _sections() -> list:
    return variable_sections(
        None, [Variable("APP", "pac"), Variable("SECRET", "s3cr3t", secret=True)]
    )


def _find_all(widget: Gtk.Widget, cls: type) -> list:
    found = []
    if isinstance(widget, cls):
        found.append(widget)
    child = widget.get_first_child()
    while child is not None:
        found.extend(_find_all(child, cls))
        child = child.get_next_sibling()
    return found


def _labels(widget: Gtk.Widget) -> list[str]:
    return [label.get_label() for label in _find_all(widget, Gtk.Label)]


def _present(widget: Gtk.Widget) -> Gtk.Window:
    window = Gtk.Window()
    window.set_default_size(640, 420)
    window.set_child(widget)
    window.present()
    _pump()
    return window


def test_script_editor_uses_gtksource_view_when_available() -> None:
    """With GtkSourceView 5 the editor is a source view with shell highlighting."""
    editor = ScriptEditor(_sections(), text="echo hello")
    window = _present(editor)
    try:
        assert editor.get_text() == "echo hello"
        if HAS_GTKSOURCE:
            assert isinstance(editor.view, GtkSource.View)
            assert isinstance(editor.buffer, GtkSource.Buffer)
            language = editor.buffer.get_language()
            assert language is not None
            assert language.get_id() == "sh"
            assert editor.buffer.get_highlight_syntax() is True
        else:
            assert isinstance(editor.view, Gtk.TextView)
            assert editor.view.get_monospace() is True
    finally:
        window.destroy()


def test_script_editor_fallback_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the GtkSourceView typelib the plain TextView fallback works."""
    monkeypatch.setattr(script_editor_module, "HAS_GTKSOURCE", False)
    editor = ScriptEditor(_sections(), text="echo fallback")
    window = _present(editor)
    try:
        assert isinstance(editor.view, Gtk.TextView)
        assert editor.get_text() == "echo fallback"
        assert editor.view.get_monospace() is True
        # Completion works without GtkSourceView too.
        editor.buffer.set_text("echo <GV")
        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        assert editor.show_completion("<GV") is True
        assert editor.completion_popover.get_visible() is True
    finally:
        window.destroy()


def test_script_editor_variable_button_popover_inserts_token() -> None:
    editor = ScriptEditor(_sections(), text="echo ")
    window = _present(editor)
    try:
        buttons = _find_all(editor, Gtk.MenuButton)
        assert buttons == [editor.variable_button]
        popover = editor.variable_button.get_popover()
        assert popover is not None
        token_buttons = [
            button for button in _find_all(popover, Gtk.Button) if "<GV:APP>" in _labels(button)
        ]
        assert len(token_buttons) == 1
        # Secret variable values are not echoed in the insertion menu.
        assert "s3cr3t" not in "\n".join(_labels(popover))

        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        token_buttons[0].emit("clicked")
        assert editor.get_text() == "echo <GV:APP>"
        assert editor.buffer.get_iter_at_mark(editor.buffer.get_insert()).get_offset() == len(
            "echo <GV:APP>"
        )
    finally:
        window.destroy()


def test_script_editor_typing_token_prefix_opens_filtered_completion() -> None:
    editor = ScriptEditor(_sections(), text="")
    window = _present(editor)
    try:
        editor.buffer.set_text("echo <GV")
        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        _pump(0.1)
        assert editor.completion_popover.get_visible() is True
        assert [choice.token for choice in editor.completion_choices] == [
            "<GV:APP>",
            "<GV:SECRET>",
        ]
        rows = _find_all(editor.completion_list, Gtk.ListBoxRow)
        assert len(rows) == 2
        assert "<GV:APP>" in _labels(rows[0])

        # Activating the row replaces the typed prefix with the full token.
        editor.completion_list.emit("row-activated", rows[0])
        _pump(0.1)
        assert editor.get_text() == "echo <GV:APP>"
        assert editor.completion_popover.get_visible() is False

        # Typing past the colon narrows by variable name too.
        editor.buffer.set_text("echo <GV:A")
        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        _pump(0.1)
        assert editor.completion_popover.get_visible() is True
        assert [choice.token for choice in editor.completion_choices] == ["<GV:APP>"]

        # A plain '<' or unrelated shell redirection does not pop up.
        editor.buffer.set_text("cat <b")
        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        _pump(0.05)
        assert editor.completion_popover.get_visible() is False
    finally:
        window.destroy()


def test_script_editor_completion_keyboard_and_ctrl_space() -> None:
    editor = ScriptEditor(_sections(), text="echo ")
    window = _present(editor)
    try:
        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        # Ctrl+Space lists every token in scope.
        handled = editor._on_key_pressed(
            None,
            Gdk.KEY_space,
            0,
            Gdk.ModifierType.CONTROL_MASK,  # type: ignore[arg-type]
        )
        assert handled is True
        _pump(0.1)
        assert editor.completion_popover.get_visible() is True
        tokens = [choice.token for choice in editor.completion_choices]
        assert "<GV:APP>" in tokens
        assert "<HOST>" in tokens
        assert len(tokens) > 3

        first = editor.completion_list.get_selected_row()
        assert first is not None and first.get_index() == 0
        # Down moves the selection; Enter accepts it into the buffer.
        assert editor._on_key_pressed(None, Gdk.KEY_Down, 0, Gdk.ModifierType(0))  # type: ignore[arg-type]
        second = editor.completion_list.get_selected_row()
        assert second is not None and second.get_index() == 1
        expected = editor.completion_choices[1].token
        assert editor._on_key_pressed(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0))  # type: ignore[arg-type]
        _pump(0.1)
        assert editor.get_text() == f"echo {expected}"
        assert editor.completion_popover.get_visible() is False
    finally:
        window.destroy()


def test_script_editor_escape_closes_completion() -> None:
    editor = ScriptEditor(_sections(), text="echo ")
    window = _present(editor)
    try:
        editor.buffer.place_cursor(editor.buffer.get_end_iter())
        assert editor.show_completion("") is True
        _pump(0.1)
        assert editor.completion_popover.get_visible() is True
        assert editor._on_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0))  # type: ignore[arg-type]
        _pump(0.1)
        assert editor.completion_popover.get_visible() is False
    finally:
        window.destroy()


def test_script_dialog_uses_editor_and_saves_multiline_command() -> None:
    parent = Gtk.Window()
    script = ClusterScript(name="Deploy", command="echo old", send_on_open=True)
    dialog = ScriptDialog(
        parent,
        "Edit Script",
        script=script,
        global_variables=[Variable("APP", "pac")],
    )
    saved: list[ClusterScript] = []
    dialog._on_save_callback = saved.append  # type: ignore[method-assign]
    try:
        assert isinstance(dialog._editor, ScriptEditor)
        assert dialog._editor.get_text() == "echo old"
        if HAS_GTKSOURCE:
            assert isinstance(dialog._editor.view, GtkSource.View)
        assert len(_find_all(dialog._editor, Gtk.MenuButton)) == 1

        dialog._editor.set_text("echo one\necho <GV:APP>")
        dialog._on_save(None)  # type: ignore[arg-type]
        assert len(saved) == 1
        assert saved[0].name == "Deploy"
        assert saved[0].command == "echo one\necho <GV:APP>"
        assert saved[0].send_on_open is True
    finally:
        parent.destroy()


def test_script_dialog_rejects_blank_command() -> None:
    parent = Gtk.Window()
    dialog = ScriptDialog(parent, "Add Script")
    errors: list[str] = []
    dialog._show_error = errors.append  # type: ignore[method-assign]
    saved: list[ClusterScript] = []
    dialog._on_save_callback = saved.append  # type: ignore[method-assign]
    try:
        dialog._editor.set_text("   \n")
        dialog._on_save(None)  # type: ignore[arg-type]
        assert errors == ["Command is required"]
        assert saved == []
    finally:
        parent.destroy()
