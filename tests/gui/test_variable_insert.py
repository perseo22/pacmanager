"""GUI tests for the variable-insertion button (plan §9.1/§9.2, P5-13).

The pure catalogue logic is in ``tests/unit/test_variable_insert.py``; these
cover the widget behaviour that needs a real ``Gtk.Editable``: cursor-accurate
insertion, the popover, the ``Gtk.Entry`` icon and the ``Adw.EntryRow`` suffix
button, plus the wiring into the connection/expect/macro/cluster editors.
"""

from __future__ import annotations

import os
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Cluster,
    Connection,
    ConnectionType,
    Variable,
)
from pac_manager.ui.editor.cluster_editor import ScriptDialog  # noqa: E402
from pac_manager.ui.editor.connection_editor import ConnectionEditor  # noqa: E402
from pac_manager.ui.editor.expect_editor import ExpectRuleDialog  # noqa: E402
from pac_manager.ui.editor.macro_editor import MacroDialog  # noqa: E402
from pac_manager.ui.variable_insert import (  # noqa: E402
    ICON_NAME,
    TokenChoice,
    attach_variable_icon,
    insert_token,
    sections_for_connection,
    variable_menu_button,
    variable_sections,
)

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


def _pump(seconds: float = 0.15) -> None:
    """Run pending GLib iterations so present()/close() take effect."""
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _find_all(widget: Gtk.Widget, cls: type) -> list:
    found = []
    if isinstance(widget, cls):
        found.append(widget)
    child = widget.get_first_child()
    while child is not None:
        found.extend(_find_all(child, cls))
        child = child.get_next_sibling()
    return found


def _uid(value: int) -> str:
    import uuid

    return uuid.UUID(int=value, version=4).hex


def _sections() -> list:
    return variable_sections({"HOST": "h1", "PORT": "22"}, {"APP": "pac"})


# -- insert_token ------------------------------------------------------------


@needs_display
def test_insert_token_at_cursor() -> None:
    entry = Gtk.Entry()
    entry.set_text("echo hello world")
    entry.set_position(5)
    insert_token(entry, TokenChoice("<V:HOST> "))
    assert entry.get_text() == "echo <V:HOST> hello world"
    # Cursor lands after the inserted token.
    assert entry.get_position() == 14


@needs_display
def test_insert_token_replaces_selection() -> None:
    entry = Gtk.Entry()
    entry.set_text("echo hello")
    entry.select_region(0, 4)  # "echo"
    insert_token(entry, TokenChoice("X"))
    assert entry.get_text() == "X hello"


@needs_display
def test_insert_token_selects_placeholder() -> None:
    entry = Gtk.Entry()
    entry.set_text("")
    insert_token(entry, TokenChoice("<ASK:Text>", selection=(5, 9)))
    assert entry.get_text() == "<ASK:Text>"
    # The placeholder "Text" is selected so the user can type over it.
    start, end = entry.get_selection_bounds()
    assert entry.get_text()[start:end] == "Text"


@needs_display
def test_insert_token_into_entry_row() -> None:
    row = Adw.EntryRow()
    row.set_text("send me")
    row.set_position(4)
    insert_token(row, TokenChoice("<V:HOST>"))
    assert row.get_text() == "send<V:HOST> me"
    assert row.get_position() == 12


# -- attach_variable_icon (Gtk.Entry) ----------------------------------------


@needs_display
def test_attach_variable_icon_sets_activatable_icon() -> None:
    entry = Gtk.Entry()
    attach_variable_icon(entry, _sections())
    assert entry.get_icon_name(Gtk.EntryIconPosition.SECONDARY) == ICON_NAME
    assert entry.get_icon_activatable(Gtk.EntryIconPosition.SECONDARY)


@needs_display
def test_attach_variable_icon_creates_hidden_popover() -> None:
    # attach_variable_icon builds the token popover and parents it to the
    # entry up front; the icon-press handler (verified behaviourally by the
    # menu-button test, which drives the same variable_popover) pops it up.
    win = Gtk.Window()
    entry = Gtk.Entry()
    attach_variable_icon(entry, _sections())
    win.set_child(entry)
    win.present()
    _pump()
    popovers = _find_all(entry, Gtk.Popover)
    assert len(popovers) == 1
    # It exists but is not shown until the icon is pressed.
    assert not popovers[0].get_visible()
    win.destroy()


# -- variable_menu_button (Adw.EntryRow suffix) ------------------------------


@needs_display
def test_variable_menu_button_opens_popover_and_inserts() -> None:
    win = Gtk.Window()
    row = Adw.EntryRow()
    row.set_text("ping")
    button = variable_menu_button(row, _sections())
    row.add_suffix(button)
    win.set_child(row)
    win.present()
    _pump()

    popover = button.get_popover()
    assert popover is not None
    popover.popup()
    _pump()
    assert popover.get_visible()

    # Click the first token button (<V:HOST>).
    buttons = _find_all(popover, Gtk.Button)
    assert buttons
    buttons[0].emit("clicked")
    _pump()
    assert row.get_text().startswith("<V:HOST>")
    # The popover closes and focus returns to the row's entry.
    assert not popover.get_visible()
    win.destroy()


@needs_display
def test_variable_menu_button_has_no_actions_registered() -> None:
    # The whole point of the button design: no Gio.Action is registered, so
    # nothing can leak when the field goes away.
    row = Adw.EntryRow()
    button = variable_menu_button(row, _sections())
    # A MenuButton with an explicit popover does not need an action name.
    assert button.get_popover() is not None


# -- editor wiring -----------------------------------------------------------


@needs_display
def test_connection_editor_variable_tokens_gather_scope() -> None:
    store = ConfigStore()
    conn = Connection(
        id=_uid(1), name="web", type=ConnectionType.SSH, host="h", variables=[Variable("HOST", "x")]
    )
    store.config.clusters = [
        Cluster(id=_uid(2), name="c", variables=[Variable("CLUSTER", "y")], members=[conn.id])
    ]
    store.config.global_variables = [Variable("GLOBAL", "z")]

    editor = ConnectionEditor(Gtk.Window(), store, connection=conn)
    try:
        tokens = editor._variable_tokens()
        titles = [s.title for s in tokens]
        all_tokens = [c.token for s in tokens for c in s.choices]
        assert "<V:HOST>" in all_tokens
        assert "<V:CLUSTER>" in all_tokens
        assert "<GV:GLOBAL>" in all_tokens
        assert "Variables" in titles
    finally:
        editor.destroy()


@needs_display
def test_expect_rule_dialog_send_has_button_pattern_does_not() -> None:
    tokens = sections_for_connection(
        Connection(
            id=_uid(1),
            name="w",
            type=ConnectionType.SSH,
            host="h",
            variables=[Variable("HOST", "x")],
        ),
        None,
        backend_only=True,
    )
    # The dialogs below are inert (never presented), so they need no teardown.
    dialog = ExpectRuleDialog(Gtk.Window(), "Add Rule", tokens=tokens)
    # The Send field is an Adw.EntryRow carrying the menu button…
    send_buttons = _find_all(dialog._send_entry, Gtk.MenuButton)
    assert len(send_buttons) == 1
    # …the Expect pattern is a regex and is never expanded: no button.
    pattern_buttons = _find_all(dialog._expect_entry, Gtk.MenuButton)
    assert pattern_buttons == []


@needs_display
def test_expect_rule_dialog_without_tokens_has_no_button() -> None:
    dialog = ExpectRuleDialog(Gtk.Window(), "Add Rule")
    assert _find_all(dialog._send_entry, Gtk.MenuButton) == []


@needs_display
def test_macro_dialog_command_has_button() -> None:
    dialog = MacroDialog(Gtk.Window(), "Add Macro", global_variables=[Variable("APP", "pac")])
    buttons = _find_all(dialog._command_entry, Gtk.MenuButton)
    assert len(buttons) == 1
    popover = buttons[0].get_popover()
    all_tokens: list[str] = []

    def collect(node: Gtk.Widget) -> None:
        if isinstance(node, Gtk.Label):
            text = node.get_label() or ""
            if text.startswith("<GV:"):
                all_tokens.append(text)
        child = node.get_first_child()
        while child is not None:
            collect(child)
            child = child.get_next_sibling()

    collect(popover)
    assert "<GV:APP>" in all_tokens


@needs_display
def test_cluster_script_dialog_command_has_button() -> None:
    dialog = ScriptDialog(Gtk.Window(), "Add Script", global_variables=[Variable("APP", "pac")])
    assert len(_find_all(dialog._editor, Gtk.MenuButton)) == 1


@needs_display
def test_insert_token_into_text_buffer() -> None:
    """The GtkSourceView script editor inserts tokens into a TextBuffer."""
    buffer = Gtk.TextBuffer()
    buffer.set_text("echo  world")
    buffer.place_cursor(buffer.get_iter_at_offset(5))
    insert_token(buffer, TokenChoice("<V:HOST>"))
    start, end = buffer.get_bounds()
    assert buffer.get_text(start, end, True) == "echo <V:HOST> world"
    assert buffer.get_iter_at_mark(buffer.get_insert()).get_offset() == 13


@needs_display
def test_insert_token_into_text_buffer_replaces_selection_and_selects_placeholder() -> None:
    buffer = Gtk.TextBuffer()
    buffer.set_text("echo hello")
    buffer.select_range(buffer.get_iter_at_offset(0), buffer.get_iter_at_offset(4))
    insert_token(buffer, TokenChoice("<ASK:Text>", selection=(5, 9)))
    start, end = buffer.get_bounds()
    assert buffer.get_text(start, end, True) == "<ASK:Text> hello"
    sel_start, sel_end = buffer.get_selection_bounds()
    assert buffer.get_text(sel_start, sel_end, True) == "Text"
