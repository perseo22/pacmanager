"""Main application window (P2-01/02/03).

Sidebar + tab area + header bar, backed by a real ``ConfigStore``. Persists
sidebar width and visibility in ``settings.ui``. Registers window actions and
menu models. Uses ConnectionSidebar with tree view.
"""

from __future__ import annotations

import logging
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui import actions, menus  # noqa: E402
from pac_manager.ui.tree_view import ConnectionSidebar  # noqa: E402

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)

# The application uses one display for its lifetime, so a single provider
# is enough; this also avoids duplicate providers across windows/tests.
_STYLE_PROVIDER: Gtk.CssProvider | None = None
DEFAULT_WIDTH = 1100
DEFAULT_HEIGHT = 720
MIN_SIDEBAR_WIDTH = 180
MAX_SIDEBAR_WIDTH = 480


def style_file() -> Path:
    """Return the development stylesheet path.

    The file lives outside the package (``data/styles``) per plan §4.2.
    Packaging installs it to the system data directory in P9; until then the
    in-tree path is used.
    """
    return Path(__file__).resolve().parents[3] / "data" / "styles" / "pac-manager.css"


def install_styles(display: Gdk.Display | None = None) -> Gtk.CssProvider | None:
    """Load the application stylesheet once per display."""
    global _STYLE_PROVIDER
    active = display if display is not None else Gdk.Display.get_default()
    if active is None:
        return None
    if _STYLE_PROVIDER is not None:
        return _STYLE_PROVIDER

    path = style_file()
    provider = Gtk.CssProvider()
    try:
        provider.load_from_path(str(path))
    except GLib.Error as exc:
        log.warning("could not load stylesheet %s: %s", path, exc)
        return None

    Gtk.StyleContext.add_provider_for_display(
        active,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _STYLE_PROVIDER = provider
    return provider


class PacManagerWindow(Adw.ApplicationWindow):  # type: ignore[misc]
    """Top-level window with sidebar, tab view, actions, and menus."""

    def __init__(
        self,
        *,
        application: Adw.Application,
        config_store: ConfigStore | None = None,
        accelerator_overrides: dict[str, str] | None = None,
    ) -> None:
        super().__init__(application=application, title=constants.APP_NAME)
        self._config_store = config_store
        self._sidebar_width = DEFAULT_WIDTH // 4  # default fraction ~0.25
        self._sidebar_visible = True
        self._win_actions: dict[str, Gio.SimpleAction] = {}

        self.set_default_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)
        self.add_css_class("pac-manager-window")
        self.style_provider = install_styles(self.get_display())

        # Load persisted UI state from config
        self._load_ui_state()

        # Register window actions
        self._win_actions = actions.register_window_actions(
            self, accelerator_overrides=accelerator_overrides, application=application
        )
        self._connect_action_handlers()

        self.header_bar = self._build_header()
        self._setup_menus()

        self.split_view = Adw.OverlaySplitView()
        self.split_view.set_show_sidebar(self._sidebar_visible)
        self.split_view.set_min_sidebar_width(MIN_SIDEBAR_WIDTH)
        self.split_view.set_max_sidebar_width(MAX_SIDEBAR_WIDTH)
        self.split_view.set_sidebar_width_fraction(self._sidebar_width / DEFAULT_WIDTH)

        self.sidebar = self._build_sidebar()
        self.content = self._build_content()
        self.split_view.set_sidebar(self.sidebar)
        self.split_view.set_content(self.content)

        self.toolbar_view = Adw.ToolbarView()
        self.toolbar_view.add_top_bar(self.header_bar)
        self.toolbar_view.set_content(self.split_view)
        self.set_content(self.toolbar_view)

        # Persist sidebar width changes (debounced)
        self._width_change_id: int | None = None
        self.split_view.connect("notify::sidebar-width", self._on_sidebar_width_changed)

        # Persist sidebar visibility changes
        self.split_view.connect("notify::show-sidebar", self._on_sidebar_visibility_changed)

    def _connect_action_handlers(self) -> None:
        """Connect action callbacks. Stubs log 'not implemented' for now."""

        def not_implemented(action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
            log.info("Action '%s' not implemented yet", action.get_name())

        # Connect all window actions to the stub
        for action in self._win_actions.values():
            action.connect("activate", not_implemented)

        # Special handling for stateful toggle-sidebar
        toggle_sidebar = self.lookup_action("toggle-sidebar")
        if toggle_sidebar:
            toggle_sidebar.connect("change-state", self._on_toggle_sidebar_state)

    def _on_toggle_sidebar_state(self, action: Gio.SimpleAction, value: GLib.Variant) -> None:
        """Handle toggle-sidebar state change from menu/accelerator."""
        self.split_view.set_show_sidebar(value.get_boolean())

    def _setup_menus(self) -> None:
        """Build and attach menu models."""
        # App menu (hamburger) - used by the menu button popover
        app_menu = menus.build_app_menu()

        # Menubar (popover menubar) - pack into header
        menubar = menus.build_menubar()
        self.header_bar.pack_start(menubar)
        menubar.set_hexpand(True)

        # Main menu button gets the app menu as popover
        self.menu_button.set_menu_model(app_menu)

        # Also set as application menubar for traditional menubar support
        application = self.get_application()
        if hasattr(application, "set_menubar"):
            menubar_model = menus.build_menubar_model()
            application.set_menubar(menubar_model)

    def _load_ui_state(self) -> None:
        """Load sidebar width and visibility from config store."""
        if self._config_store is None:
            return
        ui = self._config_store.config.settings.ui
        window = ui.window
        self._sidebar_width = max(MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, window.sidebar_width))
        self._sidebar_visible = window.sidebar_visible

    def _persist_ui_state(self) -> None:
        """Save sidebar width and visibility to config store."""
        if self._config_store is None:
            return
        with self._config_store.transaction():
            ui = self._config_store.config.settings.ui
            ui.window.sidebar_width = self._sidebar_width
            ui.window.sidebar_visible = self._sidebar_visible
            self._config_store.save()

    def _on_sidebar_width_changed(self, *args: object) -> None:
        """Debounced handler for sidebar width changes."""
        self._sidebar_width = self.split_view.get_sidebar_width()
        if self._width_change_id is not None:
            GLib.source_remove(self._width_change_id)
        self._width_change_id = GLib.timeout_add(500, self._persist_ui_state)

    def _on_sidebar_visibility_changed(self, *args: object) -> None:
        """Handler for sidebar visibility changes."""
        self._sidebar_visible = self.split_view.get_show_sidebar()
        self._persist_ui_state()

    def _build_header(self) -> Adw.HeaderBar:
        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=constants.APP_NAME)
        header.set_title_widget(self.title_widget)

        self.menu_button = Gtk.MenuButton()
        self.menu_button.set_icon_name("open-menu-symbolic")
        self.menu_button.set_tooltip_text(_("Main Menu"))
        header.pack_end(self.menu_button)
        return header

    def _build_sidebar(self) -> Gtk.Widget:
        if self._config_store is None:
            # Fallback placeholder when no config store
            sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            sidebar.add_css_class("pac-sidebar")
            sidebar.set_size_request(MIN_SIDEBAR_WIDTH, -1)

            self.filter_entry = Gtk.SearchEntry()
            self.filter_entry.set_placeholder_text(_("Filter connections"))
            self.filter_entry.set_margin_top(6)
            self.filter_entry.set_margin_start(6)
            self.filter_entry.set_margin_end(6)
            sidebar.append(self.filter_entry)

            placeholder = Adw.StatusPage()
            placeholder.set_icon_name("folder-symbolic")
            placeholder.set_title(_("No connections"))
            placeholder.set_description(_("Connections and groups will appear here."))
            placeholder.set_vexpand(True)
            sidebar.append(placeholder)
            return sidebar

        # Use the real ConnectionSidebar with tree view
        self._sidebar = ConnectionSidebar(
            self._config_store.tree, self._win_actions, self._config_store
        )
        return self._sidebar

    def _build_content(self) -> Gtk.Widget:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.add_css_class("pac-content")
        content.set_hexpand(True)
        content.set_vexpand(True)

        self.tab_bar = Adw.TabBar()
        self.tab_view = Adw.TabView()
        self.tab_bar.set_view(self.tab_view)
        content.append(self.tab_bar)
        content.append(self.tab_view)

        placeholder = Adw.StatusPage()
        placeholder.set_icon_name("utilities-terminal-symbolic")
        placeholder.set_title(_("No sessions"))
        placeholder.set_description(_("Open a connection to get started."))
        placeholder.set_vexpand(True)

        self.tab_view.set_vexpand(True)
        page = self.tab_view.append(placeholder)
        page.set_title(_("Welcome"))
        return content
