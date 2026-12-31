"""Regression test: persisting group expansion leaves the store clean.

``ConnectionTreeView._persist_expanded`` used to call ``ConfigStore.save()``
inside a ``transaction()`` block. The transaction marks the store dirty when
it commits, *after* the save reset the flag, so the store stayed dirty even
though the file on disk was current. Saving after the transaction exits keeps
``dirty`` accurate.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType, Group  # noqa: E402
from pac_manager.ui.tree_view import ConnectionTreeView  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


def test_persist_expanded_saves_after_transaction(tmp_path: Path) -> None:
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    group = Group(id=uuid.uuid4().hex, name="Servers", expanded=True)
    store.add_group(group)
    store.add_connection(
        Connection(
            id=uuid.uuid4().hex,
            name="box",
            type=ConnectionType.SSH,
            host="example.com",
            parent=group.id,
        )
    )
    store.save()
    assert store.dirty is False

    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    window = Gtk.Window()
    window.set_child(view)
    window.present()
    try:
        view.collapse_all()
        assert view._persist_expanded() is False
        assert store.dirty is False
        assert store.config.tree.get(group.id).expanded is False  # type: ignore[attr-defined]
    finally:
        window.set_child(None)
        window.destroy()
        store.close()


def test_toggle_group_persists_across_restart(tmp_path: Path) -> None:
    """Toggling a group schedules persistence and flushes on destroy so the
    collapsed/expanded state survives restarting PAC Manager."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    parent = Group(id=uuid.uuid4().hex, name="Parent", expanded=True)
    child = Group(id=uuid.uuid4().hex, name="Child", parent=parent.id, expanded=True)
    store.add_group(parent)
    store.add_group(child)
    store.save()

    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    window = Gtk.Window()
    window.set_child(view)
    window.present()
    try:
        view._toggle_group(child.id)
        view._toggle_group(parent.id)
        assert view._expand_persist_id is not None
    finally:
        window.set_child(None)
        window.destroy()
        store.close()

    reloaded = ConfigStore(tmp_path / "pac.yml")
    reloaded.load()
    try:
        assert reloaded.config.tree.get(parent.id).expanded is False  # type: ignore[attr-defined]
        assert reloaded.config.tree.get(child.id).expanded is False  # type: ignore[attr-defined]
        view2 = ConnectionTreeView(reloaded.config.tree, None, reloaded)  # type: ignore[arg-type]
        assert parent.id not in view2._expanded_groups
        assert child.id not in view2._expanded_groups
    finally:
        reloaded.close()
