"""GUI tests for dragging a tab out of the window into its own window.

libadwaita emits ``Adw.TabView::create-window`` when a tab is dropped on the
desktop; the app must host it in a new detached-style window and hand back
that window's tab view. libadwaita then transfers the page itself, so the
pane controller has to follow via ``page-detached`` (a native transfer never
runs ``transfer_page_to``).

Two regressions are pinned here:

* the whole flow (window created, page lands there, controller follows);
* the ``page-detached`` handler accepts libadwaita 1.10's ``(view, page,
  position)`` arity — a handler with the wrong count raises ``TypeError``,
  which PyGObject prints and swallows, leaving the drag half-done with only
  a console error (the bug the human hit on 2026-12-26).

Runs headlessly under ``xvfb-run``; the backend process is stubbed.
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
        application_id=f"org.pacmanager.TabDragOut{os.getpid()}",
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


def _open_with_tab(application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """A window holding one real (stubbed-backend) connection tab."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(id=uuid.uuid4().hex, name="drag-me", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)
    window._open_connection(conn)
    _pump(0.4)
    record = window._session_manager.get_all_sessions()[0]
    return window, store, record.tab_page


@needs_display
def test_drag_tab_out_creates_detached_window_and_moves_it(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create-window → a detached window appears, the page transfers into it,
    and the pane controller follows the page."""
    window, store, page = _open_with_tab(application, tmp_path, monkeypatch)
    created: list = []

    def create_window():  # type: ignore[no-untyped-def]
        new_window = main_window_module.PacManagerWindow(
            application=application, config_store=store, is_secondary=True
        )
        created.append(new_window)
        return new_window

    application.create_window = create_window  # type: ignore[attr-defined]
    try:
        view = window._tab_manager._tab_view
        # libadwaita emits create-window and transfers the page into the
        # returned view; simulate both halves of that contract.
        returned = view.emit("create-window")
        _pump(0.3)

        assert len(created) == 1, "create-window did not build a window"
        new_window = created[0]
        assert returned is new_window._tab_manager._tab_view
        # Detached-style: the exploded-session chrome, no sidebar/menubar.
        assert "pac-detached" in new_window.get_css_classes()

        # libadwaita's own transfer (what a real desktop drop does).
        view.transfer_page(page, returned, 0)
        _pump(0.4)

        assert view.get_n_pages() == 0, "the page must leave the origin"
        assert returned.get_n_pages() == 1, "the page must land in the new window"
        # The pane controller followed the page (page-detached adoption).
        assert page in new_window._tab_manager._pane_controllers
        assert page not in window._tab_manager._pane_controllers
    finally:
        for w in created:
            w.destroy()
        window.destroy()
        _pump(0.2)


@needs_display
def test_page_detached_handler_accepts_libadwaita_110_arity(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handler must accept libadwaita 1.10's ``(view, page, position)``.

    libadwaita 1.10's ``page-detached`` carries a position parameter (the
    stale 1.2 GIR does not). A wrong-arity handler raises ``TypeError``
    *inside the signal*, which PyGObject prints and swallows — the drag then
    looks half-broken with nothing but a console error (the bug the human
    hit on 2026-12-26). Calling the handler directly with the real arity
    makes that failure loud instead.
    """
    window, store, page = _open_with_tab(application, tmp_path, monkeypatch)
    created: list = []

    def create_window():  # type: ignore[no-untyped-def]
        new_window = main_window_module.PacManagerWindow(
            application=application, config_store=store, is_secondary=True
        )
        created.append(new_window)
        return new_window

    application.create_window = create_window  # type: ignore[attr-defined]
    try:
        manager = window._tab_manager
        view = manager._tab_view
        returned = view.emit("create-window")  # arms the transfer target
        _pump(0.2)
        assert returned is not None

        # Drive the handler exactly as libadwaita 1.10 dispatches it.
        manager._on_page_detached(view, page, 0)

        assert page in created[0]._tab_manager._pane_controllers
        assert page not in manager._pane_controllers
    finally:
        for w in created:
            w.destroy()
        window.destroy()
        _pump(0.2)
