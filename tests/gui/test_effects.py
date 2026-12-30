"""GUI tests for small connection/session transitions and focus effects.

These cover the behavior behind the stylesheet animation hooks:
- a new tab fades in (``pac-tab-enter``) and shows the connecting spinner
  (Adw.TabPage loading) until the first PTY output arrives;
- an ended tab that stays open dims (``pac-disconnected``) and is restored
  on reconnect;
- the sidebar running label toggles its ``running`` class as sessions start
  and end;
- the terminal focus ring toggles ``pac-focused`` on focus enter/leave.

The stylesheet itself must stay parseable and keep the reduced-motion guard.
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

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui.terminal import TerminalWidget  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.EffectsTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.35) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _store_with_connection(tmp_path: Path, *, close_on_exit: bool = True) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = close_on_exit
    # These tests exercise the visual effects (spinner, tab classes, dim),
    # not connection detection: pin the historical first-output behaviour
    # (the default flipped to shell-prompt detection on 2026-12-27).
    store.config.settings.behavior.connected_pattern = ""
    conn = Connection(id=uuid.uuid4().hex, name="fx-conn", type=ConnectionType.LOCAL)
    store.add_connection(conn)
    return store


def _open_window(
    application: Adw.Application, store: ConfigStore
) -> main_window_module.PacManagerWindow:
    return main_window_module.PacManagerWindow(application=application, config_store=store)


def _row_label_for(view, entity_id: str) -> Gtk.Label | None:
    """Find the bound connection-name label for *entity_id* in a tree view."""
    for pos in range(view._selection_model.get_n_items()):
        item = view._get_item_at(pos)
        if item is None or item.entity.id != entity_id:
            continue
        row = view._get_row_widget(pos)
        if row is None:
            continue
        box = row.get_first_child()
        if not isinstance(box, Gtk.Box):
            continue
        child = box.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Label) and child.has_css_class("connection-name"):
                return child
            child = child.get_next_sibling()
    return None


def test_effects_stylesheet_parses_and_keeps_reduced_motion() -> None:
    """The animation rules must load cleanly in GTK's CSS parser and the
    reduced-motion media override must remain present."""
    path = main_window_module.style_file()
    css = path.read_text(encoding="utf-8")
    assert "@keyframes pac-tab-in" in css
    assert "@keyframes pac-badge-pop" in css
    assert "pac-disconnected" in css
    assert "prefers-reduced-motion: reduce" in css

    provider = Gtk.CssProvider()
    errors: list[str] = []
    provider.connect(
        "parsing-error",
        lambda _prov, section, error: errors.append(f"{section.to_string()}: {error.message}"),
    )
    provider.load_from_path(str(path))
    assert errors == []


@needs_display
def test_connecting_spinner_and_tab_enter_class_clear_on_first_output(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store_with_connection(tmp_path)
    conn = store.config.tree.get(store.config.tree.children(None)[0].id)
    assert isinstance(conn, Connection)

    window = _open_window(application, store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        assert sm.session_count == 1
        record = sm.get_all_sessions()[0]
        page = record.tab_page
        assert page is not None
        child = page.get_child()
        assert child is not None
        assert child.has_css_class("pac-tab-enter"), "new tab is missing its fade-in class"
        assert page.get_loading() is True, "connecting spinner did not start"

        assert record.client is not None
        record.client.on_output(b"first byte")
        assert page.get_loading() is False, "first output did not stop the connecting spinner"

        # Further output must not raise or re-arm anything.
        record.client.on_output(b"second byte")
        assert page.get_loading() is False
        assert not child.has_css_class("pac-disconnected")
        assert not record.terminal_widget.has_css_class("pac-disconnected")
    finally:
        window.destroy()


@needs_display
def test_disconnect_dims_kept_tab_and_reconnect_restores_it(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store_with_connection(tmp_path, close_on_exit=False)
    conn = store.config.tree.get(store.config.tree.children(None)[0].id)
    assert isinstance(conn, Connection)

    window = _open_window(application, store)
    window.present()
    _pump()
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        assert sm.session_count == 1
        record = sm.get_all_sessions()[0]
        page = record.tab_page
        assert page is not None
        child = page.get_child()
        assert child is not None

        # Sidebar live indicator: bound label carries the running class while
        # a session is attached to the connection.
        tree_view = window._sidebar.tree_view  # type: ignore[union-attr]
        _pump()
        label = _row_label_for(tree_view, record.connection_id)
        assert label is not None
        assert label.has_css_class("connection-name")
        assert label.has_css_class("running"), "running session not marked in the sidebar"

        # Session exits while "Close Tab on Exit" is off: the ended terminal
        # pane is kept and dims, the page container is NOT dimmed, running
        # marker clears.
        assert record.client is not None
        record.client.on_exit(0, None, 100)
        assert sm.session_count == 0
        assert record.terminal_widget.has_css_class("pac-disconnected"), (
            "ended terminal pane was not dimmed"
        )
        assert not child.has_css_class("pac-disconnected"), (
            "the page container must not be dimmed (it greys split siblings too)"
        )
        _pump()
        label = _row_label_for(tree_view, record.connection_id)
        assert label is not None
        assert not label.has_css_class("running")

        # Reconnect restores the tab and starts the connecting spinner again.
        window._reconnect_session(record)
        assert sm.session_count == 1
        new_record = sm.get_all_sessions()[0]
        assert new_record.tab_page is page
        assert not record.terminal_widget.has_css_class("pac-disconnected"), (
            "reconnect did not restore terminal opacity"
        )
        assert page.get_loading() is True
        assert new_record.client is not None
        new_record.client.on_output(b"shell")
        assert page.get_loading() is False
    finally:
        window.destroy()


@needs_display
def test_refresh_connection_running_counts_open_sessions(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The sidebar launched-count is the number of OPEN sessions for the
    connection, not a hardcoded 1 — so "localhost (2)" appears when two are
    open, and the established colour tracks count > 0.

    Regression: the count badge only renders when count > 1, but every call
    site passed a hardcoded 1, so it never appeared and the number was wrong.
    """
    store = _store_with_connection(tmp_path)
    conn = next(iter(store.tree.entities.values()))
    window = _open_window(application, store)
    try:
        calls: list[tuple] = []
        tree_view = window._sidebar.tree_view
        tree_view.set_running = lambda cid, running, count=0: calls.append(  # type: ignore[method-assign]
            (cid, running, count)
        )

        class FakeSM:
            n = 0

            def get_sessions_for_connection(self, cid: str) -> list[object]:  # type: ignore[no-untyped-def]
                return [object()] * self.n

        sm = FakeSM()
        window._session_manager = sm  # type: ignore[assignment]

        sm.n = 0
        window._refresh_connection_running(conn.id)
        assert calls[-1] == (conn.id, False, 0), "no open sessions -> not running, count 0"

        sm.n = 1
        window._refresh_connection_running(conn.id)
        assert calls[-1] == (conn.id, True, 1), "one open session -> running, count 1"

        sm.n = 2
        window._refresh_connection_running(conn.id)
        assert calls[-1] == (conn.id, True, 2), "two open sessions -> running, count 2"
    finally:
        window.destroy()


@needs_display
def test_terminal_focus_ring_class_toggles() -> None:
    """TerminalWidget carries its focus-ring class and toggles pac-focused as
    focus enters/leaves the VTE terminal."""
    tw = TerminalWidget()
    win = Gtk.Window()
    win.set_child(tw)
    win.present()
    _pump(0.2)
    try:
        assert tw.has_css_class("terminal-focus-ring")
        # Focus may already have entered the terminal when the window mapped;
        # explicitly drive both edges so the test does not depend on WM focus.
        tw._on_focus_leave(None)  # type: ignore[arg-type]
        assert not tw.has_css_class("pac-focused")
        tw._on_focus_enter(None)  # type: ignore[arg-type]
        assert tw.has_css_class("pac-focused")
        tw._on_focus_leave(None)  # type: ignore[arg-type]
        assert not tw.has_css_class("pac-focused")
    finally:
        win.destroy()
        _pump(0.1)
