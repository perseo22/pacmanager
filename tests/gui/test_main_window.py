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


def _find_descendants(widget: Gtk.Widget, cls: type) -> list:
    found = []
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, cls):
            found.append(child)
        found.extend(_find_descendants(child, cls))
        child = child.get_next_sibling()
    return found


def _menu_walk(model: Gio.MenuModel, path: tuple[str, ...] = ()):
    """Yield ``(path, attributes)`` for every item in *model*, descending
    through sections and submenus."""
    for i in range(model.get_n_items()):
        attrs: dict[str, str | None] = {}
        attributes = model.iterate_item_attributes(i)
        while attributes.next():
            name = attributes.get_name()
            value = model.get_item_attribute_value(i, name, None)
            attrs[name] = value.get_string() if value is not None else None
        links: list[str] = []
        item_links = model.iterate_item_links(i)
        while item_links.next():
            links.append(item_links.get_name())
        label = attrs.get("label")
        entry_path = (*path, label) if label else path
        yield entry_path, attrs
        for link in links:
            submodel = model.get_item_link(i, link)
            if submodel is not None:
                yield from _menu_walk(submodel, entry_path)


def test_header_has_title_and_menubar(window: main_window.PacManagerWindow) -> None:
    window.present()
    _pump()
    header = window.header_bar
    assert isinstance(header, Adw.HeaderBar)
    # Content is now ToastOverlay containing ToolbarView
    toast_overlay = window.get_content()
    assert isinstance(toast_overlay, Adw.ToastOverlay)
    assert toast_overlay.get_child() is window.toolbar_view
    assert header.get_ancestor(Adw.ToolbarView) is window.toolbar_view
    assert "pac-window" in window.get_css_classes()
    assert isinstance(window.title_widget, Gtk.Label)
    assert window.title_widget.get_label() == constants.APP_NAME
    assert "title" in window.title_widget.get_css_classes()

    # There is no hamburger button: its commands live in the standard menubar
    # packed into the header.
    assert isinstance(window.menubar, Gtk.PopoverMenuBar)
    assert window.menubar.get_ancestor(Adw.HeaderBar) is header
    assert window.menubar.get_menu_model() is not None
    menu_buttons = _find_descendants(header, Gtk.MenuButton)
    assert not any(button.get_icon_name() == "open-menu-symbolic" for button in menu_buttons)

    # Main window has the same close/minimize/maximize controls as the rest.
    buttons = [
        button
        for controls in _find_descendants(header, Gtk.WindowControls)
        for button in _find_descendants(controls, Gtk.Button)
    ]
    assert len(buttons) == 3
    button_classes = {cls for button in buttons for cls in button.get_css_classes()}
    assert {"minimize", "maximize", "close"} <= button_classes
    # Compact title bar compared with libadwaita's 46 px default; controls
    # keep a usable hit target.
    assert header.get_height() <= 42, f"header bar is still {header.get_height()}px tall"
    assert all(button.get_height() >= 24 for button in buttons)


def test_sidebar_position_defaults_left_and_restores_right(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Sidebar side comes from settings.ui.window.sidebar_position; the
    resize grip moves to the content-facing edge and drags in reverse on the
    right."""
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import SidebarPosition

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.config.settings.ui.window.sidebar_position = SidebarPosition.RIGHT
    win = main_window.PacManagerWindow(application=application, config_store=store)
    win.present()
    _pump(0.3)
    try:
        assert win.split_view.get_sidebar_position() == Gtk.PackType.END
        assert win._sidebar_host.get_first_child() is win._sidebar_grip
        assert win._sidebar_host.get_first_child().get_next_sibling() is win.sidebar
        assert "pac-sidebar-right" in win.get_css_classes()

        total = win.split_view.get_width()
        assert total > 0
        win.split_view.set_sidebar_width_fraction(0.25)
        before = win.split_view.get_sidebar_width_fraction()
        win._on_sidebar_grip_drag_begin(None, 0.0, 0.0)
        win._on_sidebar_grip_drag_update(None, -60.0, 0.0)
        assert win.split_view.get_sidebar_width_fraction() > before
        win._on_sidebar_grip_drag_end(None, 0.0, 0.0)
        assert store.config.settings.ui.window.sidebar_position is SidebarPosition.RIGHT
        assert store.config.settings.ui.window.sidebar_width > 0
    finally:
        win.destroy()
        _pump()
        store.close()

    reopened = ConfigStore(tmp_path / "pac.yml")
    reopened.load()
    try:
        assert reopened.config.settings.ui.window.sidebar_position is SidebarPosition.RIGHT
    finally:
        reopened.close()


def test_preferences_sidebar_position_applies_live(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Changing the Appearance > Layout combo updates open windows immediately
    (left/right ordering, grip side and CSS class) and persists the setting."""
    import yaml

    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import SidebarPosition
    from pac_manager.ui.preferences import PreferencesWindow

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    win = main_window.PacManagerWindow(application=application, config_store=store)
    win.present()
    _pump(0.3)
    prefs = PreferencesWindow(store, win)
    try:
        assert win.split_view.get_sidebar_position() == Gtk.PackType.START
        assert prefs._sidebar_position_row.get_selected() == 0

        prefs._sidebar_position_row.set_selected(1)
        _pump(0.2)
        assert store.config.settings.ui.window.sidebar_position is SidebarPosition.RIGHT
        assert win.split_view.get_sidebar_position() == Gtk.PackType.END
        assert win._sidebar_host.get_first_child() is win._sidebar_grip
        assert "pac-sidebar-right" in win.get_css_classes()
        on_disk = yaml.safe_load(Path(store.path).read_text(encoding="utf-8"))
        assert on_disk["settings"]["ui"]["window"]["sidebar_position"] == "right"

        prefs._sidebar_position_row.set_selected(0)
        _pump(0.2)
        assert store.config.settings.ui.window.sidebar_position is SidebarPosition.LEFT
        assert win.split_view.get_sidebar_position() == Gtk.PackType.START
        assert win._sidebar_host.get_first_child() is win.sidebar
        assert "pac-sidebar-right" not in win.get_css_classes()
    finally:
        prefs.destroy()
        win.destroy()
        _pump()
        store.close()


def test_switching_sidebar_position_keeps_tree_view_rooted_and_subscribed(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Reordering the sidebar/grip must not unroot the sidebar subtree.

    The previous remove()+append() implementation unrooted the connections
    tree, which (a) triggered its do_unroot cleanup, dropping the config
    subscription, and (b) crashed when its base vfunc chain was wrong. This
    mirrors the real crash when flipping Preferences → Layout at runtime.
    """
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import SidebarPosition

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    win = main_window.PacManagerWindow(application=application, config_store=store)
    win.present()
    _pump(0.3)
    try:
        tree = win.sidebar.tree_view
        assert tree.get_root() is win
        assert tree._on_config_changed in store._subscribers

        win._apply_sidebar_position(SidebarPosition.RIGHT)
        _pump(0.2)
        assert tree.get_root() is win
        assert tree._on_config_changed in store._subscribers
        assert win._sidebar_host.get_first_child() is win._sidebar_grip
        assert win._sidebar_host.get_first_child().get_next_sibling() is win.sidebar

        win._apply_sidebar_position(SidebarPosition.LEFT)
        _pump(0.2)
        assert tree.get_root() is win
        assert tree._on_config_changed in store._subscribers
        assert win._sidebar_host.get_first_child() is win.sidebar
        assert win._sidebar_host.get_first_child().get_next_sibling() is win._sidebar_grip
    finally:
        win.destroy()
        _pump()
        store.close()


def test_sidebar_tree_view_unroot_calls_base_vfunc_cleanly(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Unparenting the tree view must run cleanup without a vfunc TypeError."""
    from pac_manager.core.config import ConfigStore
    from pac_manager.ui.tree_view import ConnectionTreeView

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    view = ConnectionTreeView(store.config.tree, None, store)  # type: ignore[arg-type]
    root = Gtk.Window()
    root.set_child(view)
    root.present()
    _pump(0.1)
    assert view.get_root() is root

    root.set_child(None)
    _pump(0.1)
    assert view.get_root() is None
    assert view._on_config_changed not in store._subscribers
    captured = capfd.readouterr()
    assert "Traceback" not in captured.err
    assert "TypeError" not in captured.err

    root.destroy()
    _pump(0.05)
    store.close()


def test_menubar_includes_former_hamburger_commands(
    window: main_window.PacManagerWindow,
) -> None:
    entries = list(_menu_walk(window.menubar.get_menu_model()))
    actions = [attrs.get("action") for _, attrs in entries if attrs.get("action")]
    paths = {path for path, _attrs in entries if path}

    # Formerly app-menu-only entries now live in the standard menubar.
    assert ("_Edit", "Preferences") in paths
    assert ("_File", "Recent") in paths
    assert ("_File", "Recent", "No recent connections") in paths
    # Import/Export are no longer duplicated in Tools.
    assert actions.count("app.import") == 1
    assert actions.count("app.import-pac-export") == 1
    assert actions.count("app.export") == 1
    assert actions.count("app.preferences") == 1


def test_menubar_recent_entries_refresh(application: Adw.Application, tmp_path: Path) -> None:
    """Recent connections (and Clear Recent) are reflected in the visible
    menubar and update when the recent list changes."""
    import uuid

    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import Connection, ConnectionType

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(id=uuid.uuid4().hex, name="Recent Box", type=ConnectionType.SSH, host="h")
    store.add_connection(conn)
    store.config.settings.ui.recent = [conn.id]
    win = main_window.PacManagerWindow(application=application, config_store=store)
    try:
        win.present()
        _pump()
        entries = list(_menu_walk(win.menubar.get_menu_model()))
        by_path = {path: attrs for path, attrs in entries}
        assert by_path[("_File", "Recent", "Recent Box")].get("action") == "app.open-recent"
        assert by_path[("_File", "Recent", "Clear Recent")].get("action") == "app.clear-recent"

        win.run_app_action("clear-recent", None)
        entries = list(_menu_walk(win.menubar.get_menu_model()))
        paths = {path for path, _attrs in entries}
        assert ("_File", "Recent", "Recent Box") not in paths
        assert ("_File", "Recent", "Clear Recent") not in paths
        assert ("_File", "Recent", "No recent connections") in paths
    finally:
        win.destroy()
        _pump()
        store.close()


def test_tab_overview_window_has_standard_chrome(
    window: main_window.PacManagerWindow,
) -> None:
    window.present()
    _pump()
    window._tab_manager._show_tab_overview()
    _pump()
    toplevels = Gtk.Window.get_toplevels()
    overviews = [
        toplevels.get_item(i)
        for i in range(toplevels.get_n_items())
        if isinstance(toplevels.get_item(i), Adw.Window)
        and toplevels.get_item(i).get_title() == "Tab Overview"
    ]
    assert len(overviews) == 1
    overview = overviews[0]
    try:
        assert "pac-window" in overview.get_css_classes()
        assert not overview.get_modal()
        assert overview.get_transient_for() is None
        assert isinstance(overview.get_content(), Adw.TabOverview)
        headers = _find_descendants(overview.get_content(), Adw.HeaderBar)
        assert len(headers) == 1
        header = headers[0]
        assert header.get_show_title()
        assert header.get_height() == window.header_bar.get_height()
        buttons = [
            button
            for controls in _find_descendants(header, Gtk.WindowControls)
            for button in _find_descendants(controls, Gtk.Button)
        ]
        assert len(buttons) == 3
        button_classes = {cls for button in buttons for cls in button.get_css_classes()}
        assert {"minimize", "maximize", "close"} <= button_classes
    finally:
        overview.destroy()
        _pump()


def test_stylesheet_is_loaded_once_per_display(
    window: main_window.PacManagerWindow,
) -> None:
    path = main_window.style_file()
    assert path.is_file()
    assert isinstance(window.style_provider, Gtk.CssProvider)
    assert main_window.install_styles(window.get_display()) is window.style_provider


def test_style_file_uses_installed_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = tmp_path / "share"
    installed = data_dir / "pac-manager" / "styles" / "pac-manager.css"
    installed.parent.mkdir(parents=True)
    installed.write_text("/* installed */", encoding="utf-8")
    monkeypatch.setattr(
        main_window,
        "__file__",
        str(tmp_path / "lib" / "site-packages" / "pac_manager" / "ui" / "main_window.py"),
    )
    monkeypatch.setenv("PAC_MANAGER_DATA_DIR", str(data_dir))
    assert main_window.style_file() == installed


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
    provider.load_from_string(main_window._ACCENT_ASSERT_CSS)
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


def test_toggle_sidebar_action_reopens_after_closing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F9 / View -> Toggle Sidebar must keep working after hiding the sidebar.

    Regression: the stateful ``app.toggle-sidebar`` action's ``change-state``
    handler never stored the new state (``action.set_state``), so after the
    first activation hid the sidebar the action stayed ``true``; every later
    activation requested ``false`` again and the sidebar could not be
    reopened. The action state is also synced with the restored config so a
    sidebar saved hidden opens on the first F9.
    """
    from pac_manager.app import PacManagerApplication

    # The application is strictly single-instance (no NON_UNIQUE), so give this
    # test its own app ID: registering the real one would collide with a PAC
    # Manager that is already running on this session bus.
    monkeypatch.setattr(constants, "APP_ID", f"org.pacmanager.SidebarTest{os.getpid()}")
    app = PacManagerApplication(config_path=tmp_path / "pac.yml")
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


def test_open_connection_failure_shows_error_dialog(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An open that fails *with a stored reason* pops the explanatory dialog for
    a user open, and stays quiet for cluster opens.

    This is the launch-failure path where the client binary exists but the
    spawn still failed (permission, etc.): ``open_connection`` returns None and
    the manager stashed the reason. The missing-client case (the common one) is
    short-circuited earlier — see the next test.
    """
    import uuid

    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import Connection, ConnectionType

    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(id=uuid.uuid4().hex, name="rdp-box", type=ConnectionType.RDP, host="h")
    store.add_connection(conn)

    win = main_window.PacManagerWindow(application=application, config_store=store)
    win.present()
    _pump(0.3)

    shown: list[str] = []
    monkeypatch.setattr(win, "_show_error", lambda msg: shown.append(msg))
    # The client binary is present, so the up-front check passes; the failure
    # comes from the launch itself (what _open_errors / take_open_error covers).
    monkeypatch.setattr(main_window, "external_client_missing_error", lambda c: None)
    manager = win._session_manager
    monkeypatch.setattr(manager, "open_connection", lambda *a, **k: None)

    try:
        manager._open_errors[conn.id] = "spawn failed: permission denied"
        assert win._open_connection(conn) is False
        _pump(0.2)
        assert len(shown) == 1
        assert "rdp-box" in shown[0]
        assert "permission denied" in shown[0]
        # Consumed, so it cannot leak into a later open.
        assert manager.take_open_error(conn.id) is None

        # A cluster-style open (announce_errors=False) stays silent.
        shown.clear()
        manager._open_errors[conn.id] = "spawn failed: permission denied"
        assert win._open_connection(conn, announce_errors=False) is False
        _pump(0.2)
        assert shown == []
    finally:
        win.destroy()
        _pump(0.2)
        store.close()


def test_missing_external_client_shows_dialog_without_creating_tab(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing RDP/VNC client is reported *before* any tab is created.

    Regression (desktop report 2026-12-22): launching a connection whose client
    is not installed only logged the error and closed the empty tab, so it looks
    like nothing happened. The up-front check reports it without the dead-tab
    flash; cluster-style opens (announce_errors=False) stay quiet.
    """
    import uuid

    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import Connection, ConnectionType

    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(id=uuid.uuid4().hex, name="rdp-box", type=ConnectionType.RDP, host="h")
    store.add_connection(conn)

    win = main_window.PacManagerWindow(application=application, config_store=store)
    win.present()
    _pump(0.3)

    shown: list[str] = []
    monkeypatch.setattr(win, "_show_error", lambda msg: shown.append(msg))
    monkeypatch.setattr(
        main_window,
        "external_client_missing_error",
        lambda c: "executable not found in PATH: xfreerdp",
    )
    created_tabs: list = []
    orig_new_tab = win._tab_manager.new_connection_tab
    monkeypatch.setattr(
        win._tab_manager,
        "new_connection_tab",
        lambda *a, **k: created_tabs.append(a) or orig_new_tab(*a, **k),
    )

    try:
        # User open: explanatory dialog, and crucially no tab is ever created.
        assert win._open_connection(conn) is False
        _pump(0.2)
        assert len(shown) == 1
        assert "rdp-box" in shown[0]
        assert "xfreerdp" in shown[0]
        assert created_tabs == []

        # Cluster-style open: silent, still no tab.
        shown.clear()
        assert win._open_connection(conn, announce_errors=False) is False
        _pump(0.2)
        assert shown == []
        assert created_tabs == []
    finally:
        win.destroy()
        _pump(0.2)
        store.close()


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
    """A failed session keeps its tab and shows a transient toast (that
    disappears on its own); clean exits still honour "close tab on exit".

    Regression: auto-closing the tab on failure hid the error entirely
    (desktop report 2026-12-17). The explanation is a toast now, not a modal
    dialog that had to be dismissed by hand (desktop report 2026-12-22); the
    kept tab's terminal still shows the client's own stderr.
    """
    import time
    import uuid
    from types import SimpleNamespace

    from pac_manager.core.model import Connection, ConnectionType
    from pac_manager.sessions import SessionRecord

    toasts: list = []
    closed: list = []
    # The fixture window has no config store, so _build_sidebar() never
    # created the real ConnectionSidebar; treat it as absent.
    monkeypatch.setattr(window, "_sidebar", None, raising=False)
    monkeypatch.setattr(window, "_show_toast", lambda msg, timeout=3: toasts.append(msg))

    class FakeTabManager:
        def close_page_without_confirmation(self, page):
            closed.append(page)

    monkeypatch.setattr(window, "_tab_manager", FakeTabManager())

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    page = SimpleNamespace()

    # Backend error: tab kept + toast, no close; stale record cleared.
    rec = SessionRecord(session_id="s1", connection_id=conn.id, connection=conn, tab_page=page)
    window._on_session_error(rec, "start", "boom")
    window._on_session_ended(rec)
    assert len(toasts) == 1
    assert "boom" in toasts[0]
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
    assert len(toasts) == 2
    assert closed == []

    # Clean exit: closed per setting (via the idle callback), no toast.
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
    assert len(toasts) == 2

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
    assert len(toasts) == 2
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

    toasts: list = []
    closed: list = []
    monkeypatch.setattr(window, "_sidebar", None, raising=False)
    monkeypatch.setattr(window, "_show_toast", lambda msg, timeout=3: toasts.append(msg))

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
    assert toasts == []
    assert closed == [page]


def test_fast_nonzero_exit_after_ready_is_a_failure(
    window: main_window.PacManagerWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-zero exit ~0.5 s after opening is a startup failure even though
    the pty became ready first (ssh sets up the pty before authenticating).

    Regression (desktop report 2026-12-22): opening a cluster whose second
    member's ssh failed auth (exit 255, ~0.6 s) closed that tab silently,
    because ``was_ready`` was already True and the old heuristic only treated
    ``not was_ready`` non-zero exits as failures.
    """
    import time
    import uuid
    from types import SimpleNamespace

    from pac_manager.core.model import Connection, ConnectionType
    from pac_manager.sessions import SessionRecord

    toasts: list = []
    closed: list = []
    monkeypatch.setattr(window, "_sidebar", None, raising=False)
    monkeypatch.setattr(window, "_show_toast", lambda msg, timeout=3: toasts.append(msg))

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
        exit_code=255,
        was_ready=True,
        start_time=time.monotonic() - 0.5,  # exited half a second after opening
        tab_page=page,
    )
    window._on_session_ended(rec)
    # Give any idle close callback a chance to run; it must NOT fire.
    for _ in range(20):
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(0.005)
    assert len(toasts) == 1
    assert "255" in toasts[0]
    assert closed == []
    assert getattr(page, "_pac_session_record", "unset") is None


def test_application_is_strictly_single_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ``NON_UNIQUE``: a second launch forwards to the running instance.

    PAC Manager must never be able to start a second UI instance — two
    processes editing one config is the corruption the advisory lock exists
    to prevent, and the single-instance forwarding exists to make it moot.
    """
    from pac_manager.app import PacManagerApplication

    monkeypatch.setattr(constants, "APP_ID", f"org.pacmanager.SingleInstance{os.getpid()}")
    app = PacManagerApplication(config_path=tmp_path / "pac.yml")
    flags = app.get_flags()
    assert not flags & Gio.ApplicationFlags.NON_UNIQUE
    # ... while the forwarding machinery that makes single-instance usable
    # stays intact.
    assert flags & Gio.ApplicationFlags.HANDLES_COMMAND_LINE
    assert flags & Gio.ApplicationFlags.HANDLES_OPEN


def test_tab_bar_visible_with_single_tab(window: main_window.PacManagerWindow) -> None:
    """Tab bar stays hidden with 0 tabs and is revealed even with a single tab
    so a failed connection tab still has its close button."""
    assert window.tab_bar.get_autohide() is False
    assert window.tab_view.get_n_pages() == 0
    assert window.tab_bar.get_visible() is False

    page = window._tab_manager.new_connection_tab("multi2", "example.com")
    _pump()
    assert window.tab_view.get_n_pages() == 1
    assert window.tab_bar.get_visible() is True
    assert window.tab_bar.get_tabs_revealed() is True

    window._tab_manager.close_page_without_confirmation(page)
    _pump()
    assert window.tab_view.get_n_pages() == 0
    assert window.tab_bar.get_visible() is False
