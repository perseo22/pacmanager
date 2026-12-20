"""GUI tests for the editor's Automation page and expect-rule reordering.

User-reported issues, all reproduced against the real widgets:

* **Pre/Post commands showed two empty rows that could not be deleted.** The
  list boxes were nested inside an ``Adw.PreferencesRow`` inside the group's
  own list box. The wrapper rendered as a mystery empty row *and* swallowed
  the clicks that select a command, so "Remove" always said "select an entry
  first". They are now direct group content.
* **"Edit Expect Rules…" on a group did nothing.** Expect rules are a
  connection concept; the menu no longer offers it on a group, and the handler
  says so instead of returning silently.
* **Expect rules could only be moved up/down.** They now drag-and-drop.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
    ExpectRule,
    ExpectSettings,
    Group,
)
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui import menus as menus_module  # noqa: E402
from pac_manager.ui.editor import connection_editor as editor_module  # noqa: E402
from pac_manager.ui.editor.connection_editor import ConnectionEditor  # noqa: E402
from pac_manager.ui.editor.expect_editor import ExpectEditor  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.EditorAutomation{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.25) -> None:
    ctx = GLib.MainContext.default()
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _store(tmp_path: Path) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    return store


def _rows(listbox: Gtk.ListBox) -> list[Gtk.Widget]:
    rows = []
    child = listbox.get_first_child()
    while child is not None:
        rows.append(child)
        child = child.get_next_sibling()
    return rows


# ---------------------------------------------------------------------------
# Pre/Post commands
# ---------------------------------------------------------------------------


def test_command_lists_are_not_wrapped_in_a_preferences_row(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Regression: the wrapper row was the empty, undeletable "row".

    A ``Gtk.ListBox`` nested inside an ``Adw.PreferencesRow`` inside another
    list box renders as a mystery row and eats the clicks that select a
    command, so Remove could never act.
    """
    store = _store(tmp_path)
    parent = Gtk.Window(application=application)
    editor = ConnectionEditor(parent, store, None, None)
    try:
        for name in ("_pre_commands_list", "_post_commands_list"):
            listbox = getattr(editor, name)
            assert not isinstance(listbox.get_parent(), Adw.PreferencesRow), (
                f"{name} is wrapped in a PreferencesRow again"
            )
            # It must live inside a preferences group so it renders correctly.
            assert isinstance(listbox.get_parent(), Adw.PreferencesGroup) or _in_group(
                listbox, Adw.PreferencesGroup
            )
    finally:
        editor.close()
        parent.destroy()


def _in_group(widget: Gtk.Widget, kind: type) -> bool:  # type: ignore[type-arg]
    node = widget.get_parent()
    while node is not None:
        if isinstance(node, kind):
            return True
        node = node.get_parent()
    return False


def test_a_command_can_be_selected_and_removed(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole point of unwrapping the list: selection works, so Remove does."""
    store = _store(tmp_path)
    connection = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    connection.commands.pre = ["echo before", "echo second"]
    store.add_connection(connection)

    parent = Gtk.Window(application=application)
    editor = ConnectionEditor(parent, store, connection)
    try:
        assert len(_rows(editor._pre_commands_list)) == 2

        # Select the first row, exactly as a click would.
        first = _rows(editor._pre_commands_list)[0]
        editor._pre_commands_list.select_row(first)  # type: ignore[arg-type]
        _pump(0.1)
        assert editor._selected_list_index(editor._pre_commands_list) == 0

        # Run the confirmation inline instead of raising a dialog.
        monkeypatch.setattr(
            editor_module.ConnectionEditor,
            "_confirm_removal",
            lambda self, _title, _message, action: action(),
        )
        editor._on_remove_pre_command(Gtk.Button())

        assert editor._connection.commands.pre == ["echo second"]
        assert len(_rows(editor._pre_commands_list)) == 1
    finally:
        editor.close()
        parent.destroy()


# ---------------------------------------------------------------------------
# Expect rules on a group
# ---------------------------------------------------------------------------


def test_group_menu_does_not_offer_expect_rules() -> None:
    """Expect rules belong to a connection; a group must not be offered them."""
    import unittest.mock as mock

    recorded: list[str] = []
    original = menus_module._item

    def spy(label: str, action: str, *, parameter: str | None = None):  # type: ignore[no-untyped-def]
        recorded.append(action)
        return original(label, action, parameter=parameter)

    with mock.patch.object(menus_module, "_item", spy):
        menus_module.build_tree_context_menu(is_group=True, is_connection=False, multi_select=False)
    assert "win.edit-expect" not in recorded

    recorded.clear()
    with mock.patch.object(menus_module, "_item", spy):
        menus_module.build_tree_context_menu(is_group=False, is_connection=True, multi_select=False)
    assert "win.edit-expect" in recorded


def test_edit_expect_on_a_group_says_so(application: Adw.Application, tmp_path: Path) -> None:
    """If it is ever reached another way, it must not be a silent no-op."""
    store = _store(tmp_path)
    group = Group(id=uuid.uuid4().hex, name="Prod")
    store.add_group(group) if hasattr(store, "add_group") else store.add_entity(group)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    toasts: list[str] = []
    monkeypatch_toast = toasts.append
    window._show_toast = monkeypatch_toast  # type: ignore[method-assign]
    try:
        window._sidebar.tree_view._selection_model.unselect_all()
        window._sidebar.tree_view._selection_model.select_item(0)
        _pump(0.1)
        window._on_edit_expect_action(None, None)
        assert toasts, "selecting a group and asking for Expect Rules did nothing"
        assert "connection" in toasts[0].lower()
    finally:
        window.destroy()
        _pump(0.1)


# ---------------------------------------------------------------------------
# Expect rule drag-and-drop
# ---------------------------------------------------------------------------


def _expect_editor(application: Adw.Application, tmp_path: Path, count: int = 3):  # type: ignore[no-untyped-def]
    store = _store(tmp_path)
    rules = [ExpectRule(expect=f"pattern-{index}", send=f"send-{index}") for index in range(count)]
    settings = ExpectSettings(enabled=True, rules=rules)
    parent = Gtk.Window(application=application)
    editor = ExpectEditor(parent, store, settings)
    return editor, parent


def _drop(editor: ExpectEditor, source: int, dest_index: int) -> bool:  # type: ignore[name-defined]
    dest = editor._rules_list.get_row_at_index(dest_index)
    assert dest is not None
    return bool(
        editor._on_rule_dropped(
            None, GObject.Value(GObject.TYPE_STRING, str(source)), 0.0, 0.0, dest
        )
    )


def test_expect_rules_drag_to_reorder(application: Adw.Application, tmp_path: Path) -> None:
    editor, parent = _expect_editor(application, tmp_path)
    try:
        before = [rule.expect for rule in editor._settings.rules]
        assert before == ["pattern-0", "pattern-1", "pattern-2"]

        # Drag rule 0 onto rule 2: it takes the target's position.
        assert _drop(editor, 0, 2) is True
        assert [rule.expect for rule in editor._settings.rules] == [
            "pattern-1",
            "pattern-2",
            "pattern-0",
        ]
    finally:
        editor.close()
        parent.destroy()


def test_expect_rules_drag_onto_the_next_row_swaps_them(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Regression: reading the target index *after* the pop made this a no-op."""
    editor, parent = _expect_editor(application, tmp_path)
    try:
        assert _drop(editor, 0, 1) is True
        assert [rule.expect for rule in editor._settings.rules] == [
            "pattern-1",
            "pattern-0",
            "pattern-2",
        ]
    finally:
        editor.close()
        parent.destroy()


def test_expect_rules_drop_on_itself_is_a_no_op(
    application: Adw.Application, tmp_path: Path
) -> None:
    editor, parent = _expect_editor(application, tmp_path)
    try:
        assert _drop(editor, 1, 1) is False
        assert [rule.expect for rule in editor._settings.rules] == [
            "pattern-0",
            "pattern-1",
            "pattern-2",
        ]
    finally:
        editor.close()
        parent.destroy()


def test_expect_rules_reject_a_foreign_payload(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Only our own string payload may reorder the list."""
    editor, parent = _expect_editor(application, tmp_path)
    try:
        dest = editor._rules_list.get_row_at_index(1)
        assert dest is not None
        assert (
            editor._on_rule_dropped(
                None, GObject.Value(GObject.TYPE_STRING, "nonsense"), 0, 0, dest
            )
            is False
        )
        assert (
            editor._on_rule_dropped(None, GObject.Value(GObject.TYPE_STRING, "99"), 0, 0, dest)
            is False
        )
        assert [rule.expect for rule in editor._settings.rules] == [
            "pattern-0",
            "pattern-1",
            "pattern-2",
        ]
    finally:
        editor.close()
        parent.destroy()


def test_every_rule_row_is_draggable(application: Adw.Application, tmp_path: Path) -> None:
    editor, parent = _expect_editor(application, tmp_path, count=4)
    try:
        sources = 0
        targets = 0
        for row in _rows(editor._rules_list):
            controllers = list(row.observe_controllers())
            sources += sum(isinstance(c, Gtk.DragSource) for c in controllers)
            targets += sum(isinstance(c, Gtk.DropTarget) for c in controllers)
        assert sources == 4, "not every rule row can be dragged"
        assert targets == 4, "not every rule row accepts a drop"
    finally:
        editor.close()
        parent.destroy()
