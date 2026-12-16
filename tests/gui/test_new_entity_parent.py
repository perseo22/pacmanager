"""Regression: new connections/groups land in the *selected* group, not root.

Desktop report (2026-12-16): "after creating a group, and selecting it,
creating a new connection doesn't put it inside such new group." Root cause:
``_on_new_connection_action`` / ``_on_new_group_action`` used
``param.get_string() if param else None`` — the menu / toolbar / accelerator
pass no parameter, so the parent group was always None (root), ignoring the
tree selection.

Fix: fall back to the selected group (the new entity lands *inside* it) or the
selected connection's parent (it becomes a *sibling*) via
``_parent_group_id_for_new_entity``.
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

from gi.repository import Adw, Gio  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType, Group  # noqa: E402
from pac_manager.ui import main_window  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PACManagerTestNewEntity{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


def _store(tmp_path: Path) -> tuple[ConfigStore, str, str]:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    gid, cid = uuid.uuid4().hex, uuid.uuid4().hex
    store.add_group(Group(id=gid, name="My Group"))
    store.add_connection(Connection(id=cid, name="child", type=ConnectionType.LOCAL, parent=gid))
    return store, gid, cid


def test_new_entity_parent_follows_selection(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, gid, cid = _store(tmp_path)
    window = main_window.PacManagerWindow(application=application, config_store=store)
    try:
        # A group is selected -> the new entity goes INSIDE it.
        monkeypatch.setattr(window, "_get_selected_entity_id", lambda: gid)
        assert window._parent_group_id_for_new_entity() == gid

        # A connection is selected -> the new entity becomes its SIBLING
        # (lands in the same parent group).
        monkeypatch.setattr(window, "_get_selected_entity_id", lambda: cid)
        assert window._parent_group_id_for_new_entity() == gid

        # Nothing selected -> root.
        monkeypatch.setattr(window, "_get_selected_entity_id", lambda: None)
        assert window._parent_group_id_for_new_entity() is None
    finally:
        window.destroy()


def test_new_connection_action_uses_selection_not_root(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The menu/toolbar/accelerator path passes no param; it must still use the
    tree selection. This is the exact reported bug (it used to hardcode root).
    """
    store, gid, _cid = _store(tmp_path)
    window = main_window.PacManagerWindow(application=application, config_store=store)
    try:
        captured: list[str | None] = []
        monkeypatch.setattr(
            window,
            "_show_new_connection_editor",
            lambda group_id=None: captured.append(group_id),
        )
        monkeypatch.setattr(window, "_get_selected_entity_id", lambda: gid)
        # param=None is what the menu / toolbar / accelerator pass.
        window._on_new_connection_action(None, None)  # type: ignore[arg-type]
        assert captured == [gid], f"expected the selected group, got {captured}"
    finally:
        window.destroy()
