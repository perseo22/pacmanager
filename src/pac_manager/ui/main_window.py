"""Main application window skeleton.

The real tree view, tab view, and terminals arrive in P2/P3. This window
establishes the structure required by plan §7.1: a header bar with a title and
menu placeholder, and an ``Adw.OverlaySplitView`` with a sidebar and a content
area. Closing the last window quits the application (there is no tray).
"""

from __future__ import annotations

import logging
from gettext import gettext as _
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402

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
    """Top-level window with sidebar and content placeholders."""

    def __init__(self, *, application: Adw.Application) -> None:
        super().__init__(application=application, title=constants.APP_NAME)
        self.set_default_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)
        self.add_css_class("pac-manager-window")
        self.style_provider = install_styles(self.get_display())

        self.header_bar = self._build_header()

        self.split_view = Adw.OverlaySplitView()
        self.split_view.set_show_sidebar(True)
        self.split_view.set_min_sidebar_width(MIN_SIDEBAR_WIDTH)
        self.split_view.set_max_sidebar_width(MAX_SIDEBAR_WIDTH)
        self.split_view.set_sidebar_width_fraction(0.25)

        self.sidebar = self._build_sidebar()
        self.content = self._build_content()
        self.split_view.set_sidebar(self.sidebar)
        self.split_view.set_content(self.content)

        self.toolbar_view = Adw.ToolbarView()
        self.toolbar_view.add_top_bar(self.header_bar)
        self.toolbar_view.set_content(self.split_view)
        self.set_content(self.toolbar_view)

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
