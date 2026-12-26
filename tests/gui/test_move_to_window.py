"""GUI tests for "Move tab to New Window" (window management).

The feature (P2-08, ``TabViewManager.move_to_new_window``) had NO test —
the F2 audit voided its pre-audit verification claims. These tests exercise
the whole path: open a connection tab, move it, assert the page lands in a
new real window and leaves the original.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.MoveToWindow{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.3) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


@needs_display
def test_move_tab_to_new_window(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moving a connection tab puts it in a new window and empties the
    original; the new window is a regular (resizable) application window."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(id=uuid.uuid4().hex, name="move-me", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)

    # Open a real tab for the connection.
    window._open_connection(conn)
    _pump(0.4)
    record = window._session_manager.get_all_sessions()[0]
    page = record.tab_page
    assert window._tab_manager._tab_view.get_n_pages() == 1

    # The real app defines create_window(); attach the same shape here.
    created: list[Adw.ApplicationWindow] = []

    def create_window() -> Adw.ApplicationWindow:
        new_window = main_window_module.PacManagerWindow(
            application=application, config_store=store, is_secondary=True
        )
        created.append(new_window)
        return new_window

    application.create_window = create_window  # type: ignore[attr-defined]
    try:
        window._tab_manager.move_to_new_window(page)
        _pump(0.4)

        assert len(created) == 1, "move_to_new_window did not create a window"
        new_window = created[0]
        assert isinstance(new_window, Adw.ApplicationWindow)
        # The page moved: gone from the original, present in the new window.
        assert window._tab_manager._tab_view.get_n_pages() == 0
        assert new_window._tab_manager._tab_view.get_n_pages() == 1
        # A detached (exploded-style) window: just the terminal, no
        # sidebar/menubar — not a full secondary PAC window.
        assert "pac-detached" in new_window.get_css_classes()
        assert new_window.get_resizable()
    finally:
        for w in created:
            w.destroy()
        window.destroy()
        _pump(0.2)
