"""GUI tests for the connection-tree drag & drop (P2-03).

Regression guards for "cannot drag connections in/out of groups":

- the row hit-test (`_get_position_at`) must match the *realized* row
  geometry — accumulating ``get_height()`` drifted one row per step (the
  item widgets are allocated a few px taller than get_height reports), so
  a drop aimed at row N landed on row N-1 and drops near the bottom hit
  nothing;
- dropping onto a group row moves the dragged connections *into* the
  group; dropping onto empty space below the rows moves them to the top
  level (the old "drag out of a group" gesture was a silent no-op);
- the dragged row gets a visible drop indicator while hovering.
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


def _rows_by_name(view: ConnectionTreeView) -> dict[str, int]:
    rows: dict[str, int] = {}
    for i in range(view._selection_model.get_n_items()):
        item = view._get_item_at(i)
        if item is not None:
            rows[item.entity.name] = i
    return rows


def _row_center(view: ConnectionTreeView, pos: int) -> float:
    child = view.get_first_child()
    index = 0
    while child is not None:
        if index == pos:
            ok, bounds = child.compute_bounds(view)
            assert ok, f"no bounds for row widget at {pos}"
            return bounds.get_y() + bounds.get_height() / 2.0
        child = child.get_next_sibling()
        index += 1
    raise AssertionError(f"no row widget at {pos}")


@needs_display
def test_dnd_hit_test_matches_realized_row_geometry(tmp_path: Path) -> None:
    """_get_position_at must return the row whose *allocation* contains y.

    The old implementation accumulated get_height(), which under-reports
    each row by the per-row decoration, so hit areas drifted up one row
    per step: drops aimed at a row landed on the row above and drops near
    the bottom of the list hit nothing ("no drag and drop into/out of
    groups").
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)
        assert set(rows) == {"Servers", "in-group", "root-conn"}
        for name, pos in rows.items():
            center = _row_center(view, pos)
            assert view._get_position_at(10.0, center) == pos, f"row {name} hit-tests wrong"
        # Empty space below the last row is not a row.
        last = _row_center(view, len(rows) - 1)
        assert view._get_position_at(10.0, last + 200.0) == -1
    finally:
        win.destroy()


@needs_display
def test_dnd_source_and_target_share_the_glib_bytes_gtype(tmp_path: Path) -> None:
    """The drag source must offer a content type the drop target accepts.

    ``Gtk.DropTarget.new()`` takes a **GType**; the old code passed a
    ``Gdk.ContentFormats`` object, which silently built a target accepting
    the gtype of that object — nothing — so every drag showed the forbidden
    cursor and dropped nowhere.  Both sides now share the ``GLib.Bytes``
    gtype (verified end-to-end on X11 and under nested Weston/Wayland).
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]

    target_formats = view._drop_target.get_formats()  # type: ignore[union-attr]
    assert target_formats.contain_gtype(GLib.Bytes)

    view._selection_model.select_item(0, True)
    provider = view._on_drag_prepare(view._drag_source, 10, 0.0)
    assert provider is not None
    provider_formats = provider.ref_formats()
    assert provider_formats.contain_gtype(GLib.Bytes)
    # The target understands exactly what the source offers.
    assert target_formats.match(provider_formats)


@needs_display
def test_dnd_move_into_group_and_out_to_root(tmp_path: Path) -> None:
    """Drop on a group row moves into the group; drop on empty space moves
    to the top level (the old silent no-op); dropping on a connection row
    of the same group reorders within that group."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    group, inside, outside = _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)

        # root-conn -> onto the group row: becomes a group member.
        view._selection_model.unselect_all()
        view._on_drag_prepare(view._drag_source, 10, _row_center(view, rows["root-conn"]))
        assert view._on_drop(view._drop_target, None, 10, _row_center(view, rows["Servers"]))
        assert store.config.tree.get(outside.id).parent == group.id

        # Re-order inside the group: dropping on a sibling row keeps it in
        # the group (join the target's parent).
        _pump(0.4)
        rows = _rows_by_name(view)
        view._selection_model.unselect_all()
        view._on_drag_prepare(view._drag_source, 10, _row_center(view, rows["in-group"]))
        assert view._on_drop(view._drop_target, None, 10, _row_center(view, rows["root-conn"]))
        assert store.config.tree.get(inside.id).parent == group.id

        # Drag out: dropping on empty space below the rows moves to root.
        _pump(0.4)
        rows = _rows_by_name(view)
        view._selection_model.unselect_all()
        view._on_drag_prepare(view._drag_source, 10, _row_center(view, rows["in-group"]))
        last = _row_center(view, len(rows) - 1)
        assert view._on_drop(view._drop_target, None, 10, last + 200.0)
        assert store.config.tree.get(inside.id).parent is None
    finally:
        win.destroy()


@needs_display
def test_dnd_drop_indicator_highlights_and_clears(tmp_path: Path) -> None:
    """While dragging over a row, that row shows the pac-drop-target
    highlight; leaving the tree clears it (the indicator used to be an
    empty stub, so drops could not be aimed)."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)
        view._selection_model.unselect_all()
        view._on_drag_prepare(view._drag_source, 10, _row_center(view, rows["in-group"]))
        group_row = view._get_row_widget(rows["Servers"])
        assert group_row is not None

        view._on_drop_motion(view._drop_target, 10, _row_center(view, rows["Servers"]))  # type: ignore[arg-type]
        assert group_row.has_css_class("pac-drop-target")

        view._on_drop_motion(view._drop_target, 10, _row_center(view, rows["root-conn"]))  # type: ignore[arg-type]
        assert group_row.has_css_class("pac-drop-target") is False

        view._on_drop_leave(view._drop_target)  # type: ignore[arg-type]
        root_row = view._get_row_widget(rows["root-conn"])
        assert root_row is not None
        assert root_row.has_css_class("pac-drop-target") is False
    finally:
        win.destroy()


@needs_display
def test_tree_space_toggles_group_expansion(tmp_path: Path) -> None:
    """Space on a group row toggles expansion.

    Regression: the key handler compared against ``Gdk.KEY_Space``, which
    does not exist (the keysym is ``KEY_space``), so pressing Space raised
    AttributeError inside the key handler (desktop report 2026-12-17).
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    group, _inside, _outside = _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)
        view._selection_model.unselect_all()
        view._selection_model.select_item(rows["Servers"], True)
        assert group.id in view._expanded_groups
        view._on_key_pressed(None, Gdk.KEY_space, 0, 0)
        assert group.id not in view._expanded_groups, "Space did not collapse"
        view._on_key_pressed(None, Gdk.KEY_space, 0, 0)
        assert group.id in view._expanded_groups, "Space did not expand"
    finally:
        win.destroy()


@needs_display
def test_dnd_drags_the_pressed_row_not_stale_selection(tmp_path: Path) -> None:
    """The row under the press wins over the current selection.

    Regression: the tree's one-shot initial focus pre-selects the first
    connection, so dragging a *different* row used to drag the stale
    selection — the wrong connection moved.
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    _group, _inside, outside = _tree_with_group(store)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        rows = _rows_by_name(view)
        # Stale selection: the in-group row.
        view._selection_model.unselect_all()
        view._selection_model.select_item(rows["in-group"], True)
        # Press on root-conn and prepare: root-conn must be the drag.
        view._on_drag_prepare(view._drag_source, 10, _row_center(view, rows["root-conn"]))
        assert view._get_selected_entity_ids() == [outside.id]
    finally:
        win.destroy()
