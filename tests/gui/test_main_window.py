"""GUI smoke tests for the main window skeleton (P0-05).

Skipped when no display is available, per plan §13.4. CI runs these under
``xvfb-run``; locally they use the active session display.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.ui import main_window  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PACManagerTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


@pytest.fixture
def window(application: Adw.Application) -> Iterator[main_window.PacManagerWindow]:
    created = main_window.PacManagerWindow(application=application)
    yield created
    created.destroy()


def test_window_title_and_two_panes(window: main_window.PacManagerWindow) -> None:
    assert window.get_title() == constants.APP_NAME == "PAC Manager"
    assert isinstance(window.split_view, Adw.OverlaySplitView)
    # The split view's sidebar is the host box wrapping the ConnectionSidebar
    # and its drag-to-resize grip (OverlaySplitView has no built-in resize).
    assert window.split_view.get_sidebar() is window._sidebar_host
    assert window._sidebar_host.get_first_child() is window.sidebar
    assert window.split_view.get_content() is window.content
    assert window.split_view.get_show_sidebar()


def test_header_has_title_and_menu_placeholder(window: main_window.PacManagerWindow) -> None:
    header = window.header_bar
    assert isinstance(header, Adw.HeaderBar)
    # Content is now ToastOverlay containing ToolbarView
    toast_overlay = window.get_content()
    assert isinstance(toast_overlay, Adw.ToastOverlay)
    assert toast_overlay.get_child() is window.toolbar_view
    assert header.get_ancestor(Adw.ToolbarView) is window.toolbar_view
    assert isinstance(window.title_widget, Gtk.Label)
    assert window.title_widget.get_label() == constants.APP_NAME
    assert window.menu_button.get_icon_name() == "open-menu-symbolic"
    assert window.menu_button.get_ancestor(Adw.HeaderBar) is header


def test_stylesheet_is_loaded_once_per_display(
    window: main_window.PacManagerWindow,
) -> None:
    path = main_window.style_file()
    assert path.is_file()
    assert isinstance(window.style_provider, Gtk.CssProvider)
    assert main_window.install_styles(window.get_display()) is window.style_provider


def test_kde_colors_css_none_without_plasma_colors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main_window.kde_colors_css() is None


def test_kde_colors_css_maps_libadwaita_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    gtk_dir = tmp_path / ".config" / "gtk-4.0"
    gtk_dir.mkdir(parents=True)
    (gtk_dir / "colors.css").write_text(
        "@define-color theme_bg_color_breeze #282e33;\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(tmp_path))

    css = main_window.kde_colors_css()
    assert css is not None
    assert "#282e33" in css
    # libadwaita's names are mapped onto the Breeze variables.
    assert "@define-color window_bg_color @theme_bg_color_breeze;" in css
    assert "@define-color accent_bg_color @theme_button_decoration_focus_breeze;" in css


def test_accent_assert_and_app_stylesheet_parse() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_data(main_window._ACCENT_ASSERT_CSS.encode("utf-8"))
    assert "button.pac-primary" in main_window._ACCENT_ASSERT_CSS


def test_closing_last_window_leaves_no_windows(
    application: Adw.Application, window: main_window.PacManagerWindow
) -> None:
    window.present()
    assert window in application.get_windows()

    window.close()

    assert window not in application.get_windows()


def _pump(seconds: float = 0.15) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def test_toggle_sidebar_action_reopens_after_closing(tmp_path: Path) -> None:
    """F9 / View -> Toggle Sidebar must keep working after hiding the sidebar.

    Regression: the stateful ``app.toggle-sidebar`` action's ``change-state``
    handler never stored the new state (``action.set_state``), so after the
    first activation hid the sidebar the action stayed ``true``; every later
    activation requested ``false`` again and the sidebar could not be
    reopened. The action state is also synced with the restored config so a
    sidebar saved hidden opens on the first F9.
    """
    from pac_manager.app import PacManagerApplication

    app = PacManagerApplication(new_instance=True, config_path=tmp_path / "pac.yml")
    store = app.config_store
    store.config.settings.ui.window.sidebar_visible = False
    store.save()
    app.register(None)
    win = main_window.PacManagerWindow(application=app, config_store=store)
    win.present()
    try:
        action = app.lookup_action("toggle-sidebar")
        assert action is not None
        assert not win.split_view.get_show_sidebar()
        assert action.get_state().get_boolean() is False

        for expected in (True, False, True):
            app.activate_action("toggle-sidebar", None)
            _pump()
            assert win.split_view.get_show_sidebar() is expected
            assert action.get_state().get_boolean() is expected
    finally:
        win.destroy()
        sys.modules.pop("pac_manager.app", None)
        _pump()


def test_dialog_cancel_is_not_an_error(
    window: main_window.PacManagerWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dismissing a file chooser (ESC/Cancel) must not raise an error popup.

    Regression: open_finish/save_finish raise GLib.Error("Dismissed by
    user") on cancel; the handlers treated it as a failure, logging
    "Import failed: gtk-dialog-error-quark: Dismissed by user (2)" and
    popping an error dialog on every ESC (desktop report 2026-12-17).
    """
    shown: list[str] = []
    monkeypatch.setattr(window, "_show_error", lambda msg: shown.append(msg))

    class CancelStub:
        def open_finish(self, _result: object) -> object:
            raise GLib.Error("Dismissed by user", "gtk-dialog-error-quark", 2)

        def save_finish(self, _result: object) -> object:
            raise GLib.Error("Dismissed by user", "gtk-dialog-error-quark", 2)

    class RealFailureStub:
        def open_finish(self, _result: object) -> object:
            raise ValueError("boom")

    # Cancel: silent no-op …
    window._on_import_dialog_response(CancelStub(), None, None)  # type: ignore[arg-type]
    window._on_export_dialog_response(CancelStub(), None, [])  # type: ignore[arg-type]
    window._on_export_all_dialog_response(CancelStub(), None)  # type: ignore[arg-type]
    assert shown == []

    # … but real failures still surface.
    window._on_import_dialog_response(RealFailureStub(), None, None)  # type: ignore[arg-type]
    assert shown and "Import failed" in shown[0]


def test_app_import_action_opens_multi_source_wizard(
    window: main_window.PacManagerWindow,
) -> None:
    """app.import (File → Import…) opens the multi-source import wizard,
    not the plain .pac file chooser (desktop report 2026-12-17: 'all Import
    methods open a file chooser window')."""
    from pac_manager.ui.import_dialog import ImportWizard

    before = set()
    tls = Gtk.Window.get_toplevels()
    for i in range(tls.get_n_items()):
        before.add(tls.get_item(i))

    window.run_app_action("import", None)
    found = []
    tls = Gtk.Window.get_toplevels()
    for i in range(tls.get_n_items()):
        w = tls.get_item(i)
        if w in before:
            continue
        found.append(w)
    try:
        assert any(isinstance(w, ImportWizard) for w in found)
    finally:
        for w in found:
            w.destroy()


def test_app_import_pac_export_action_opens_chooser_without_error(
    window: main_window.PacManagerWindow,
) -> None:
    """The PAC-export chooser keeps its own action (app.import-pac-export)."""
    window.run_app_action("import-pac-export", None)


def test_failed_session_keeps_tab_and_explains(
    window: main_window.PacManagerWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed session keeps its tab and shows a persistent explanation;
    clean exits still honour "close tab on exit".

    Regression: auto-closing the tab on failure hid the error entirely
    (desktop report 2026-12-17: "the tab gets closed immediately").
    """
    import time
    import uuid
    from types import SimpleNamespace

    from pac_manager.core.model import Connection, ConnectionType
    from pac_manager.sessions import SessionRecord

    dialogs: list = []
    closed: list = []
    # The fixture window has no config store, so _build_sidebar() never
    # created the real ConnectionSidebar; treat it as absent.
    monkeypatch.setattr(window, "_sidebar", None, raising=False)
    monkeypatch.setattr(window, "_show_session_failure_dialog", lambda rec: dialogs.append(rec))

    class FakeTabManager:
        def close_page_without_confirmation(self, page):
            closed.append(page)

    monkeypatch.setattr(window, "_tab_manager", FakeTabManager())

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    page = SimpleNamespace()

    # Backend error: tab kept + dialog, no close; stale record cleared.
    rec = SessionRecord(session_id="s1", connection_id=conn.id, connection=conn, tab_page=page)
    window._on_session_error(rec, "start", "boom")
    window._on_session_ended(rec)
    assert dialogs == [rec]
    assert closed == []
    assert getattr(page, "_pac_session_record", "unset") is None

    # Non-zero exit (client process already dropped) without an error
    # message: same treatment — the exit code lives on the record.
    rec2 = SessionRecord(
        session_id="s2",
        connection_id=conn.id,
        connection=conn,
        exit_code=255,
        tab_page=SimpleNamespace(),
    )
    window._on_session_ended(rec2)
    assert len(dialogs) == 2
    assert closed == []

    # Clean exit: closed per setting (via the idle callback).
    rec3 = SessionRecord(
        session_id="s3",
        connection_id=conn.id,
        connection=conn,
        exit_code=0,
        tab_page=SimpleNamespace(),
    )
    window._on_session_ended(rec3)
    for _ in range(20):
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.005)
        if closed:
            break
    assert len(closed) == 1
    assert len(dialogs) == 2

    # A deliberate close (killed with a non-zero code) is not a failure.
    rec4 = SessionRecord(
        session_id="s4",
        connection_id=conn.id,
        connection=conn,
        exit_code=-15,
        user_closed=True,
        tab_page=SimpleNamespace(),
    )
    window._on_session_ended(rec4)
    for _ in range(20):
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.005)
        if len(closed) == 2:
            break
    assert len(dialogs) == 2
    assert len(closed) == 2


def test_ready_session_exit_is_not_a_failure(
    window: main_window.PacManagerWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session that connected and then exited (ctrl-d, `exit`, remote
    shutdown) ends normally even when the exit code looks like a failure
    (ctrl-d surfaced as 130): no "Connection Failed" dialog, and the tab
    follows "close tab on exit".

    Regression: every non-zero exit popped the failure dialog, so plain
    disconnects nagged the user (desktop report 2026-12-18).
    """
    import time
    import uuid
    from types import SimpleNamespace

    from pac_manager.core.model import Connection, ConnectionType
    from pac_manager.sessions import SessionRecord

    dialogs: list = []
    closed: list = []
    monkeypatch.setattr(window, "_sidebar", None, raising=False)
    monkeypatch.setattr(window, "_show_session_failure_dialog", lambda rec: dialogs.append(rec))

    class FakeTabManager:
        def close_page_without_confirmation(self, page):
            closed.append(page)

    monkeypatch.setattr(window, "_tab_manager", FakeTabManager())

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    page = SimpleNamespace()
    rec = SessionRecord(
        session_id="s1",
        connection_id=conn.id,
        connection=conn,
        exit_code=130,
        was_ready=True,
        tab_page=page,
    )
    window._on_session_ended(rec)
    for _ in range(20):
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.005)
        if closed:
            break
    assert dialogs == []
    assert closed == [page]
