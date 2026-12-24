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
            ok, bounds = child.compute_bounds(view)
            assert ok, f"no bounds for row widget at {pos}"
            return bounds.get_y() + bounds.get_height() / 2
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
def test_ctrl_click_multiselect_with_synthetic_clicks(tmp_path: Path) -> None:
    """Ctrl+click ADDS rows to the tree selection — verified with real clicks.

    Gtk.ListView handles ctrl+click additive selection natively. The original
    bug was a custom additive selection in ``_on_click`` that cancelled
    Gtk.ListView's own handling (this gesture added the row while Gtk.ListView's
    toggled it straight back off), so ctrl-click multi-select appeared broken —
    the extra row never stayed selected.

    A stub-gesture test CANNOT catch this class of bug: the old stub test passed
    even while the real behaviour was broken, because it only exercised
    ``_on_click`` in isolation, not Gtk.ListView's competing click handling. So
    this drives real synthetic clicks via XTEST. It skips cleanly where
    python-xlib / XTEST is unavailable (it is not a hard test dependency).
    """
    pytest.importorskip("Xlib", reason="python-xlib needed for synthetic clicks")
    from Xlib import XK, X
    from Xlib import display as xdisplay
    from Xlib.ext import xtest

    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conns = []
    for i in range(3):
        c = Connection(id=uuid.uuid4().hex, name=f"c{i}", type=ConnectionType.SSH, host="h")
        store.add_connection(c)
        conns.append(c)
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_default_size(420, 640)
    win.set_child(view)
    win.present()
    _pump(0.6)

    d = xdisplay.Display()
    root = d.screen().root
    target = None
    for _ in range(30):
        for c in root.query_tree().children:
            try:
                attrs = c.get_attributes()
                geo = c.get_geometry()
            except Exception:
                continue
            if attrs.map_state == X.IsViewable and geo.width >= 400 and geo.height >= 600:
                target = (c, geo)
                break
        if target:
            break
        _pump(0.1)
    if target is None:
        win.destroy()
        pytest.skip("could not locate the test window for synthetic clicks")
    _xw, geo = target

    def row_y(pos: int) -> float:
        child = view.get_first_child()
        index = 0
        while child is not None:
            if index == pos:
                ok, b = child.compute_bounds(view)
                assert ok, f"no bounds for row {pos}"
                return b.get_y() + b.get_height() / 2
            child = child.get_next_sibling()
            index += 1
        raise AssertionError(f"no row at {pos}")

    def click(rx: float, ry: float) -> None:
        root.warp_pointer(int(geo.x + rx), int(geo.y + ry))
        d.sync()
        xtest.fake_input(d, X.ButtonPress, 1)
        d.sync()
        xtest.fake_input(d, X.ButtonRelease, 1)
        d.sync()
        _pump(0.25)

    try:
        # Sanity: a plain click selects the row, proving the synthetic clicks
        # actually land. If they do not, the environment is not cooperating —
        # skip rather than fail (plain-click selection is covered separately).
        click(60, row_y(1))
        if view._get_selected_entity_ids() != [conns[1].id]:
            pytest.skip("synthetic clicks did not land as expected")

        # The fix: ctrl+click ADDS to the selection instead of replacing it.
        ctrl_code = d.keysym_to_keycode(XK.string_to_keysym("Control_L")) or 37
        xtest.fake_input(d, X.KeyPress, ctrl_code)
        d.sync()
        _pump(0.1)
        click(60, row_y(2))
        assert set(view._get_selected_entity_ids()) == {conns[1].id, conns[2].id}, (
            "ctrl+click did not add the row to the selection"
        )
        xtest.fake_input(d, X.KeyRelease, ctrl_code)
        d.sync()
    finally:
        win.destroy()


@needs_display
def test_right_click_preserves_existing_multi_selection(tmp_path: Path) -> None:
    """Right-clicking an already-selected row keeps the whole multi-selection.

    Regression: ``_on_right_click`` used to ``unselect_all()`` + select the
    clicked row unconditionally, so ctrl-selecting several connections and
    then right-clicking to reach the context menu's "Connect All" / "Open in
    Cluster" collapsed the selection to the single right-clicked row (the
    multi-select actions then acted on one connection instead of all).
    """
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
        # Build a multi-selection directly on the selection model — this is the
        # state a ctrl-click produces in the live tree. (Stub _on_click no
        # longer selects on ctrl: Gtk.ListView owns ctrl+click selection now,
        # which a stub cannot exercise — see the synthetic-click test above.)
        view._selection_model.unselect_all()
        view._selection_model.select_item(rows["in-group"])
        view._selection_model.select_item(rows["root-conn"])
        assert set(view._get_selected_entity_ids()) == {inside.id, outside.id}

        # Right-click an already-selected row (menu stubbed out so no popover
        # is needed): the multi-selection must survive.
        view._show_context_menu_at = lambda x, y: None  # type: ignore[method-assign]
        view._on_right_click(_StubGesture(), 1, 10, _row_center_y(view, rows["in-group"]))
        assert set(view._get_selected_entity_ids()) == {inside.id, outside.id}

        # Right-clicking an *unselected* row still selects just that row.
        view._selection_model.unselect_all()
        view._on_right_click(_StubGesture(), 1, 10, _row_center_y(view, rows["in-group"]))
        assert view._get_selected_entity_ids() == [inside.id]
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


@needs_display
def test_return_activates_selected_connection(tmp_path: Path) -> None:
    """Enter on a selected connection row activates it.

    The key controller runs in CAPTURE phase: after a real click GTK focuses
    the row's internal GtkListItemWidget, and bubble-phase controllers on the
    ListView never saw Enter (desktop report: Return did nothing after
    clicking a connection).
    """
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
        view._on_click(_StubGesture(), 1, 10, _row_center_y(view, rows["in-group"]))
        handled = view._on_key_pressed(None, Gdk.KEY_Return, 0, 0)  # type: ignore[arg-type]
        assert handled is True
        assert activated == [inside.id]
    finally:
        win.destroy()


@needs_display
def test_key_controller_is_capture_and_focus_idle_is_one_shot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression guards for two desktop bugs:

    - the key controller must be in CAPTURE phase so Enter reaches the tree
      while focus is on the row's GtkListItemWidget;
    - the deferred grab_focus idle callback must return False: passing
      grab_focus() directly to GLib.idle_add returned True and rescheduled
      itself forever, which starved GApplication shutdown so closing the
      window hid the UI while the process kept running.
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
        phases = []
        controllers = view.observe_controllers()
        for i in range(controllers.get_n_items()):
            controller = controllers.get_item(i)
            if isinstance(controller, Gtk.EventControllerKey):
                phases.append(controller.get_propagation_phase())
        assert Gtk.PropagationPhase.CAPTURE in phases

        from pac_manager.ui import tree_view as tv

        scheduled: list = []
        monkeypatch.setattr(tv.GLib, "idle_add", lambda fn, *a: (scheduled.append(fn), 0)[1])
        rows = _rows_by_name(view)
        view._on_click(_StubGesture(), 1, 10, _row_center_y(view, rows["root-conn"]))
        assert scheduled, "click did not schedule the focus callback"
        assert scheduled[0]() is False
    finally:
        win.destroy()
