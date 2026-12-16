"""The connection/group editor save callbacks must not raise NameError, and
must actually persist the edits.

Two bugs on the same path (desktop report 2026-12-16 — "clicking Save fails"):

1. ``on_save`` in ``main_window`` referenced ``Connection``/``Group`` for the
   ``isinstance()`` check, but those are TYPE_CHECKING-only imports at module
   level → ``NameError: name 'Connection' is not defined`` on every save of an
   *existing* connection/group (creating new ones was fine — those callbacks
   don't touch the class at runtime).

2. ``on_save`` copied fields from the ORIGINAL ``connection``/``group`` instead
   of the ``edited_connection``/``edited_group`` the callback receives. The
   editor works on a copy, so this wrote the original values back (a no-op
   self-assignment) and silently discarded every edit.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType, Group  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.EditorSaveTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


@needs_display
def test_connection_editor_save_persists_edits(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def fake_show(
        parent: Any,
        config_store: Any,
        connection: Any = None,
        group_id: Any = None,
        on_save: Any = None,
    ) -> None:
        captured["on_save"] = on_save

    # show_connection_editor is a MODULE-level import in main_window.
    monkeypatch.setattr(main_window_module, "show_connection_editor", fake_show)

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(id=uuid.uuid4().hex, name="orig", type=ConnectionType.SSH, host="oldhost")
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        window._show_connection_editor(conn)
        on_save = captured["on_save"]
        assert on_save is not None

        # The editor hands over its edited copy.
        edited = Connection(id=conn.id, name="renamed", type=ConnectionType.SSH, host="newhost")
        # Pre-fix this raised: NameError: name 'Connection' is not defined.
        on_save(edited)

        # The edits must actually persist (pre-fix: discarded — the original
        # values were copied back over the tree entity).
        reloaded = store.tree.get(conn.id)
        assert isinstance(reloaded, Connection)
        assert reloaded.name == "renamed", f"edits discarded: name={reloaded.name!r}"
        assert reloaded.host == "newhost", f"edits discarded: host={reloaded.host!r}"
    finally:
        window.destroy()


@needs_display
def test_group_editor_save_persists_edits(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: dict[str, Any] = {}

    def fake_show(parent: Any, config_store: Any, group: Any = None, on_save: Any = None) -> None:
        captured["on_save"] = on_save

    # show_group_editor is a FUNCTION-level import inside _show_group_editor,
    # so patch it at its source module.
    monkeypatch.setattr("pac_manager.ui.editor.group_editor.show_group_editor", fake_show)

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    grp = Group(id=uuid.uuid4().hex, name="orig-group")
    store.add_group(grp)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        window._show_group_editor(grp)
        on_save = captured["on_save"]
        assert on_save is not None

        edited = Group(id=grp.id, name="renamed-group")
        # Pre-fix this raised: NameError: name 'Group' is not defined.
        on_save(edited)

        reloaded = store.tree.get(grp.id)
        assert isinstance(reloaded, Group)
        assert reloaded.name == "renamed-group", f"edits discarded: name={reloaded.name!r}"
    finally:
        window.destroy()
