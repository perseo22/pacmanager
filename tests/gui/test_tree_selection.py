"""GUI tests for connection-tree click selection.

Regression guards for "the tree keeps selecting the first connection and a
single click doesn't select the row I clicked": left clicks used to have no
deterministic handler (GtkListView's own click selection raced the press
gesture), so the only selection ever made was the one-shot initial focus on
the first connection.
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
    Group,
)
from pac_manager.ui.tree_view import ConnectionTreeView  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


def _pump(seconds: float = 0.3) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _tree_with_group(store: ConfigStore) -> tuple[Group, Connection, Connection]:
    group = Group(id=uuid.uuid4().hex, name="Servers", expanded=True)
    inside = Connection(
        id=uuid.uuid4().hex, name="in-group", type=ConnectionType.SSH, host="h1", parent=group.id
    )
    outside = Connection(id=uuid.uuid4().hex, name="root-conn", type=ConnectionType.SSH, host="h2")
    store.add_group(group)
    store.add_connection(inside)
    store.add_connection(outside)
    return group, inside, outside


class _StubEvent:
    def __init__(self, state: int) -> None:
        self._state = state

    def get_modifier_state(self) -> int:
        return self._state


class _StubGesture:
    def __init__(self, state: int = 0) -> None:
        self._state = state

    def get_current_event(self) -> object:
        return _StubEvent(self._state) if self._state else None


def _row_center_y(view: ConnectionTreeView, pos: int) -> float:
    child = view.get_first_child()
    index = 0
    while child is not None:
        if index == pos:
            alloc = child.get_allocation()
            return alloc.y + alloc.height / 2
        child = child.get_next_sibling()
        index += 1
    raise AssertionError(f"no row widget at {pos}")


def _rows_by_name(view: ConnectionTreeView) -> dict[str, int]:
    rows: dict[str, int] = {}
    for i in range(view._selection_model.get_n_items()):
        item = view._get_item_at(i)
        if item is not None:
            rows[item.entity.name] = i
    return rows


@needs_display
def test_single_click_selects_pressed_row(tmp_path: Path) -> None:
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _group, inside, outside = _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)
        y = _row_center_y(view, rows["root-conn"])
        view._on_click(_StubGesture(), 1, 10, y)
        selected = view._get_selected_entity_ids()
        assert selected == [outside.id], f"click selected {selected}"
        # A plain click REPLACES the selection (no more sticking to the
        # initial-focus connection).
        y2 = _row_center_y(view, rows["in-group"])
        view._on_click(_StubGesture(), 1, 10, y2)
        assert view._get_selected_entity_ids() == [inside.id]
    finally:
        win.destroy()


@needs_display
def test_ctrl_click_adds_and_toggles(tmp_path: Path) -> None:
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _group, inside, outside = _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)
        view._on_click(_StubGesture(), 1, 10, _row_center_y(view, rows["in-group"]))
        ctrl = Gdk.ModifierType.CONTROL_MASK
        view._on_click(_StubGesture(ctrl), 1, 10, _row_center_y(view, rows["root-conn"]))
        assert set(view._get_selected_entity_ids()) == {inside.id, outside.id}
        # Ctrl-clicking a selected row toggles it off.
        view._on_click(_StubGesture(ctrl), 1, 10, _row_center_y(view, rows["in-group"]))
        assert view._get_selected_entity_ids() == [outside.id]
    finally:
        win.destroy()


@needs_display
def test_double_click_activates_connection(tmp_path: Path) -> None:
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _group, inside, _outside = _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        activated: list[str] = []
        view.connect("entity-activated", lambda _view, eid: activated.append(eid))
        rows = _rows_by_name(view)
        view._on_click(_StubGesture(), 2, 10, _row_center_y(view, rows["in-group"]))
        assert activated == [inside.id]
    finally:
        win.destroy()
