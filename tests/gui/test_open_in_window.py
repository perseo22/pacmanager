"""GUI tests for "Open In: Window" (dedicated session windows).

The option existed in the model (``ConnectionOptions.open_in``) and in the
editor's "Open In" combo, but nothing read it — selecting "Window" silently
opened a tab. These tests cover the wiring:

- ``open_in: window`` -> the session opens in its own window (which owns and
  reaps it), not a tab in the current window;
- graceful fallback to a tab when no extra window can be created;
- the CLI's ``--separate-window`` (previously parsed, forwarded, then
  dropped) honours the same path.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager import cli, constants  # noqa: E402
from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionOptions,
    ConnectionType,
    OpenIn,
)
from pac_manager.ui import main_window as main_window_module  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.OpenInWindow{os.getpid()}",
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


def _window_conn(store: ConfigStore, open_in: OpenIn) -> Connection:
    conn = Connection(
        id=uuid.uuid4().hex,
        name="win-conn",
        type=ConnectionType.LOCAL,
        options=ConnectionOptions(open_in=open_in),
    )
    store.add_connection(conn)
    return conn


@needs_display
def test_open_in_window_opens_dedicated_window(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """open_in=window: the session opens in a new window (which owns it);
    the current window stays tab-less."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    conn = _window_conn(store, OpenIn.WINDOW)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)

    created: list[Adw.ApplicationWindow] = []

    def create_window() -> Adw.ApplicationWindow:
        new_window = main_window_module.PacManagerWindow(
            application=application, config_store=store, is_secondary=True
        )
        created.append(new_window)
        return new_window

    application.create_window = create_window  # type: ignore[attr-defined]
    try:
        window._open_connection(conn)
        _pump(0.5)

        assert len(created) == 1, "open_in=window did not create a dedicated window"
        new_window = created[0]
        # The session lives in the NEW window; the current one stays clean.
        assert window._tab_manager._tab_view.get_n_pages() == 0
        assert new_window._tab_manager._tab_view.get_n_pages() == 1
        # The session registry is application-level (P2-12): every window of
        # the application shares one manager, and a session belongs to the
        # window that shows its tab — not to the window that happened to open
        # it. Closing the origin therefore cannot kill it.
        manager = window._session_manager
        assert manager is new_window._session_manager
        assert manager.session_count == 1
        record = manager.get_all_sessions()[0]
        assert record.tab_page is not None
        assert window._owns_session(record) is False
        assert new_window._owns_session(record) is True
        # A regular application window: resizable/movable by the WM.
        assert new_window.get_resizable()
    finally:
        for w in created:
            w.destroy()
        window.destroy()
        if hasattr(application, "create_window"):
            delattr(application, "create_window")
        _pump(0.2)


@needs_display
def test_open_in_window_falls_back_to_tab(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without create_window() support, open_in=window degrades to a tab
    instead of dropping the connection."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    conn = _window_conn(store, OpenIn.WINDOW)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)
    try:
        # Other tests in this module attach create_window to the
        # module-scoped application; make sure this one has none.
        if hasattr(application, "create_window"):
            delattr(application, "create_window")
        window._open_connection(conn)
        _pump(0.5)
        assert window._tab_manager._tab_view.get_n_pages() == 1
        assert window._session_manager.session_count == 1
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_cli_separate_window_honoured(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forwarded --separate-window command opens the connection in its own
    window through the real PacManagerApplication command queue (it used to
    be parsed, forwarded, then dropped); an unknown id is reported as not
    honoured so the caller can fall back to the normal open path."""
    from pac_manager.app import PacManagerApplication

    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    conn = _window_conn(store, OpenIn.TAB)  # TAB: the CLI flag must override

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)

    created: list[Adw.ApplicationWindow] = []

    def create_window() -> Adw.ApplicationWindow:
        new_window = main_window_module.PacManagerWindow(
            application=application, config_store=store, is_secondary=True
        )
        created.append(new_window)
        return new_window

    application.create_window = create_window  # type: ignore[attr-defined]
    # The real app object, constructed without activation: it owns the
    # pending-command queue that _drain_pending_commands pops. It is
    # single-instance, so give it its own app ID to stay clear of a PAC
    # Manager that is already running on this session bus.
    monkeypatch.setattr(constants, "APP_ID", f"org.pacmanager.SeparateWindow{os.getpid()}")
    pac_app = PacManagerApplication(config_path=tmp_path / "app-pac.yml")
    try:
        pac_app.open_for_command(cli.ForwardedCommand(uuid=conn.id, separate_window=True))
        pac_app._drain_pending_commands(window)
        _pump(0.5)

        assert len(created) == 1, "--separate-window did not create a window"
        assert window._tab_manager._tab_view.get_n_pages() == 0
        assert created[0]._session_manager.session_count == 1

        # Unknown id: the by-id helper returns False (caller falls back).
        assert not window.open_connection_in_new_window_by_id("no-such-id")
    finally:
        for w in created:
            w.destroy()
        window.destroy()
        if hasattr(application, "create_window"):
            delattr(application, "create_window")
        # tests/unit/test_cli.py asserts the CLI never imports the app
        # (lazy-import startup check) by inspecting sys.modules — don't
        # leave pac_manager.app imported for it.
        sys.modules.pop("pac_manager.app", None)
        _pump(0.2)


@needs_display
def test_secondary_window_saves_and_restores_own_session(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each window (primary and secondary) saves/restores its own session
    keyed by its window_id. They no longer share a single session file."""
    from pac_manager.ui.tab_view import TabViewManager

    calls: list[str] = []

    def _restore(self, _wid: str) -> None:
        calls.append(f"restore:{_wid}")

    def _save(self, _wid: str, additional=None) -> None:
        calls.append(f"save:{_wid}")

    monkeypatch.setattr(TabViewManager, "restore_session", _restore)
    monkeypatch.setattr(TabViewManager, "save_session", _save)

    store = ConfigStore(tmp_path / "pac.yml")
    primary = main_window_module.PacManagerWindow(application=application, config_store=store)
    secondary = main_window_module.PacManagerWindow(
        application=application, config_store=store, is_secondary=True
    )
    try:
        # Primary has window_id "main", secondary gets a UUID
        assert "restore:main" in calls
        primary.save_session()
        secondary.save_session()
        # Both windows save with their own window_id
        assert any(c.startswith("save:main") for c in calls)
        assert any(c.startswith("save:") and not c.startswith("save:main") for c in calls)
    finally:
        primary.destroy()
        secondary.destroy()
