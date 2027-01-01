"""GUI tests for the connection tree's groups-first display order."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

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


def _rows_by_name(view: ConnectionTreeView) -> list[str]:
    return [
        item.entity.name
        for position in range(view._selection_model.get_n_items())
        if (item := view._get_item_at(position)) is not None
    ]


@needs_display
def test_groups_render_above_connections_at_every_level(tmp_path: Path) -> None:
    """Groups partition siblings above connections; position order survives inside each kind."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()

    beta = Group(id=uuid.uuid4().hex, name="Beta", expanded=True)
    alpha = Group(id=uuid.uuid4().hex, name="Alpha", expanded=True)
    root_connection = Connection(
        id=uuid.uuid4().hex,
        name="alpha connection",
        type=ConnectionType.SSH,
        host="root",
    )
    nested_group = Group(
        id=uuid.uuid4().hex,
        name="zeta nested",
        parent=beta.id,
        expanded=True,
    )
    nested_first = Connection(
        id=uuid.uuid4().hex,
        name="alpha nested",
        type=ConnectionType.SSH,
        host="nested",
        parent=beta.id,
    )
    nested_second = Connection(
        id=uuid.uuid4().hex,
        name="beta nested",
        type=ConnectionType.SSH,
        host="nested",
        parent=beta.id,
    )

    for entity in (beta, root_connection, alpha, nested_group, nested_first, nested_second):
        if isinstance(entity, Group):
            store.add_group(entity)
        else:
            store.add_connection(entity)

    tree = store.config.tree
    assert [item.name for item in tree.children(None)] == ["Beta", "Alpha", "alpha connection"]
    assert [item.name for item in tree.children(beta.id)] == [
        "zeta nested",
        "alpha nested",
        "beta nested",
    ]

    view = ConnectionTreeView(tree, None, store)  # type: ignore[arg-type]
    win = Gtk.Window()
    win.set_child(view)
    win.present()
    _pump(0.5)
    try:
        assert _rows_by_name(view) == [
            "Beta",
            "zeta nested",
            "alpha nested",
            "beta nested",
            "Alpha",
            "alpha connection",
        ]
    finally:
        win.destroy()
