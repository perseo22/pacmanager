"""Tab view management (P2-08).

Provides tab lifecycle management with Adw.TabView: placeholder pages,
close confirmation, rename, duplicate, close others/right, middle-click
close, keyboard navigation, tab tooltip, move to new window, and
optional session restore.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)

# File for session restore
SESSION_FILE = Path(constants.state_dir()) / "session.json"


class TabViewManager:
    """Manages the Adw.TabView with full lifecycle support."""

    def __init__(
        self,
        tab_view: Adw.TabView,
        tab_bar: Adw.TabBar,
        config_store: ConfigStore | None = None,
        actions: dict[str, Gio.SimpleAction] | None = None,
        application: Adw.Application | None = None,
    ) -> None:
        self._tab_view = tab_view
        self._tab_bar = tab_bar
        self._config_store = config_store
        self._actions = actions or {}
        self._application = application

        # Page factory for different content types
        self._page_factories: dict[str, Callable[..., Gtk.Widget]] = {}

        # Register default page factory
        self.register_page_factory("placeholder", self._create_placeholder_page)

        # Setup tab view
        self._setup_tab_view()

        # Load session if enabled
        if self._config_store and self._config_store.config.settings.behavior.restore_last_session:
            self.restore_session()

    def _setup_tab_view(self) -> None:
        """Configure the tab view and bar."""
        self._tab_bar.set_view(self._tab_view)
        self._tab_view.set_vexpand(True)

        # Middle-click to close tab
        gesture = Gtk.GestureClick.new()
        gesture.set_button(Gdk.BUTTON_MIDDLE)
        gesture.connect("released", self._on_middle_click)
        self._tab_bar.add_controller(gesture)

        # Tab context menu
        gesture_menu = Gtk.GestureClick.new()
        gesture_menu.set_button(Gdk.BUTTON_SECONDARY)
        gesture_menu.connect("released", self._on_tab_right_click)
        self._tab_bar.add_controller(gesture_menu)

        # Keyboard shortcuts for tab navigation
        key_controller = Gtk.EventControllerKey.new()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self._tab_view.add_controller(key_controller)

        # Tab close request
        self._tab_view.connect("close-page", self._on_close_page)

        # Page reordered
        self._tab_view.connect("page-reordered", self._on_page_reordered)

    def register_page_factory(self, page_type: str, factory: Callable[..., Gtk.Widget]) -> None:
        """Register a factory function for creating tab pages.

        Factory signature: factory() -> Gtk.Widget
        """
        self._page_factories[page_type] = factory

    def _create_placeholder_page(self) -> Gtk.Widget:
        """Create the default 'Welcome' placeholder page."""
        placeholder = Adw.StatusPage()
        placeholder.set_icon_name("utilities-terminal-symbolic")
        placeholder.set_title(_("No sessions"))
        placeholder.set_description(_("Open a connection to get started."))
        placeholder.set_vexpand(True)
        return placeholder

    def _on_middle_click(self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float) -> None:
        """Handle middle-click on tab bar to close tab."""
        pos, _ = self._tab_bar.get_position_at_coords(x, y)
        if pos >= 0:
            page = self._tab_view.get_page(pos)
            if page:
                self._tab_view.close_page(page)

    def _on_tab_right_click(
        self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float
    ) -> None:
        """Show context menu for tab."""
        pos, _ = self._tab_bar.get_position_at_coords(x, y)
        if pos < 0:
            return

        # Select the tab under cursor
        page = self._tab_view.get_page(pos)
        if not page:
            return
        self._tab_view.set_selected_page(page)

        menu = self._build_tab_context_menu(pos)
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self._tab_bar)
        popover.set_pointing_to(Gdk.Rectangle.new(int(x), int(y), 1, 1))
        popover.popup()

    def _build_tab_context_menu(self, tab_index: int) -> Gio.Menu:
        """Build context menu for a tab."""
        menu = Gio.Menu()
        tab_count = self._tab_view.get_n_pages()

        menu.append_item(_item(_("Rename Tab…"), "win.rename-tab", parameter=str(tab_index)))
        menu.append_item(_item(_("Duplicate Tab"), "win.duplicate-tab", parameter=str(tab_index)))
        menu.append_item(
            _item(_("Move to New Window"), "win.move-tab-to-window", parameter=str(tab_index))
        )
        menu.append_item(_item(_("Close Tab"), "win.close-tab", parameter=str(tab_index)))

        if tab_count > 1:
            menu.append_item(
                _item(_("Close Other Tabs"), "win.close-other-tabs", parameter=str(tab_index))
            )
            menu.append_item(
                _item(
                    _("Close Tabs to the Right"), "win.close-tabs-right", parameter=str(tab_index)
                )
            )

        return menu

    def _on_key_pressed(
        self, controller: Gtk.EventControllerKey, keyval: int, keycode: int, state: int
    ) -> bool:
        """Handle keyboard shortcuts for tab navigation."""
        from gi.repository import Gdk

        # Ctrl+Tab / Ctrl+Page_Down = next tab
        if keyval in (Gdk.KEY_Tab, Gdk.KEY_Page_Down) and (state & Gdk.ModifierType.CONTROL_MASK):
            self._next_tab()
            return True

        # Ctrl+Shift+Tab / Ctrl+Page_Up = previous tab
        if keyval in (Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Page_Up) and (
            state & Gdk.ModifierType.CONTROL_MASK
        ):
            self._prev_tab()
            return True

        # Ctrl+Shift+O = tab overview
        if keyval == Gdk.KEY_O and (
            state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK)
        ) == (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK):
            self._show_tab_overview()
            return True

        # Ctrl+W = close tab
        if keyval == Gdk.KEY_w and (state & Gdk.ModifierType.CONTROL_MASK):
            self._close_current_tab()
            return True

        return False

    def _next_tab(self) -> None:
        """Switch to next tab."""
        n_pages = self._tab_view.get_n_pages()
        if n_pages <= 1:
            return
        current = self._tab_view.get_selected_page()
        if current:
            pos = self._tab_view.get_page_position(current)
            next_pos = (pos + 1) % n_pages
            next_page = self._tab_view.get_page(next_pos)
            if next_page:
                self._tab_view.set_selected_page(next_page)

    def _prev_tab(self) -> None:
        """Switch to previous tab."""
        n_pages = self._tab_view.get_n_pages()
        if n_pages <= 1:
            return
        current = self._tab_view.get_selected_page()
        if current:
            pos = self._tab_view.get_page_position(current)
            prev_pos = (pos - 1) % n_pages
            prev_page = self._tab_view.get_page(prev_pos)
            if prev_page:
                self._tab_view.set_selected_page(prev_page)

    def _show_tab_overview(self) -> None:
        """Show tab overview (Adw.TabOverview)."""
        overview = Adw.TabOverview.new()
        overview.set_view(self._tab_view)
        overview.set_open(True)
        window = self._tab_view.get_root()
        if isinstance(window, Gtk.Window):
            overview.set_transient_for(window)
            overview.present()

    def _close_current_tab(self) -> None:
        """Close the currently selected tab."""
        page = self._tab_view.get_selected_page()
        if page:
            self._tab_view.close_page(page)

    def _on_close_page(self, tab_view: Adw.TabView, page: Adw.TabPage) -> bool:
        """Handle tab close request with confirmation."""
        # Check if we should confirm
        if self._should_confirm_close(page):
            # Show confirmation dialog
            window = tab_view.get_root()
            if not isinstance(window, Gtk.Window):
                return False  # Allow close

            dialog = Adw.MessageDialog.new(
                window, _("Close Tab?"), _("Are you sure you want to close this tab?")
            )
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("close", _("Close"))
            dialog.set_response_appearance("close", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")

            def on_response(dialog: Adw.MessageDialog, response: str) -> None:
                if response == "close":
                    tab_view.close_page_finish(page, True)
                else:
                    tab_view.close_page_finish(page, False)
                dialog.destroy()

            dialog.connect("response", on_response)
            dialog.present()
            return True  # Handled asynchronously

        return False  # Allow close

    def _should_confirm_close(self, page: Adw.TabPage) -> bool:
        """Check if closing this tab should show confirmation."""
        if not self._config_store:
            return False

        behavior = self._config_store.config.settings.behavior
        if not behavior.confirm_close_multiple_tabs:
            return False

        n_pages = self._tab_view.get_n_pages()
        # TODO: Check if page has a running session with child process
        # For now, just check tab count
        return bool(n_pages > 1)  # pragma: no cover

    def _on_page_reordered(self, tab_view: Adw.TabView, page: Adw.TabPage, position: int) -> None:
        """Handle page reorder."""
        # Could persist tab order here if needed
        pass

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def append_page(self, page_type: str = "placeholder", **kwargs: Any) -> Adw.TabPage:
        """Append a new page of the given type."""
        factory = self._page_factories.get(page_type)
        if not factory:
            factory = self._page_factories.get("placeholder")
        if not factory:
            raise ValueError(f"No factory for page type: {page_type}")

        widget = factory(**kwargs)
        page = self._tab_view.append(widget)
        return page

    def new_local_shell(self) -> Adw.TabPage:
        """Create a new local shell tab."""
        page = self.append_page("placeholder")  # Will be replaced with real terminal
        page.set_title(_("Local Shell"))
        page.set_tooltip_text(_("Local shell"))
        return page

    def new_connection_tab(
        self, connection_name: str, host: str, user: str | None = None
    ) -> Adw.TabPage:
        """Create a new tab for a connection."""
        page = self.append_page("placeholder")  # Will be replaced with real terminal
        page.set_title(connection_name)
        tooltip = f"{user}@{host}" if user else host
        page.set_tooltip_text(tooltip)
        return page

    def duplicate_current_tab(self) -> Adw.TabPage | None:
        """Duplicate the current tab."""
        page = self._tab_view.get_selected_page()
        if not page:
            return None

        # Get current tab info
        title = page.get_title()
        tooltip = page.get_tooltip_text()

        # Create duplicate
        new_page = self.append_page("placeholder")
        new_page.set_title(title)
        if tooltip:
            new_page.set_tooltip_text(tooltip)

        return new_page

    def close_other_tabs(self, page: Adw.TabPage) -> None:
        """Close all tabs except the given one."""
        for i in range(self._tab_view.get_n_pages() - 1, -1, -1):
            other = self._tab_view.get_page(i)
            if other != page:
                self._tab_view.close_page(other)

    def close_tabs_right(self, page: Adw.TabPage) -> None:
        """Close all tabs to the right of the given one."""
        pos = self._tab_view.get_page_position(page)
        for i in range(self._tab_view.get_n_pages() - 1, pos, -1):
            other = self._tab_view.get_page(i)
            if other:
                self._tab_view.close_page(other)

    def move_to_new_window(self, page: Adw.TabPage) -> None:
        """Move a tab to a new window."""
        if not self._application:
            return

        # Get tab info
        title = page.get_title()
        tooltip = page.get_tooltip_text()

        # Remove from current window
        self._tab_view.close_page(page)

        # Create new window with the tab
        new_window = self._application.create_window()
        new_window.present()

        # Add tab to new window
        new_tab_view = new_window.tab_view  # Need to expose this
        new_page = new_tab_view.append_page("placeholder")
        new_page.set_title(title)
        if tooltip:
            new_page.set_tooltip_text(tooltip)

    def rename_tab(self, page: Adw.TabPage, new_title: str) -> None:
        """Rename a tab."""
        page.set_title(new_title)

    # -----------------------------------------------------------------------
    # Session Restore
    # -----------------------------------------------------------------------

    def save_session(self) -> None:
        """Save current session to disk."""
        if not self._config_store:
            return

        behavior = self._config_store.config.settings.behavior
        if not behavior.restore_last_session:
            return

        session_data: dict[str, Any] = {
            "tabs": [],
            "window_geometry": {
                "width": 1100,
                "height": 720,
            },
        }

        for i in range(self._tab_view.get_n_pages()):
            page = self._tab_view.get_page(i)
            if page:
                session_data["tabs"].append(
                    {
                        "title": page.get_title(),
                        "tooltip": page.get_tooltip_text() or "",
                        "page_type": "placeholder",  # TODO: store actual type
                    }
                )

        try:
            SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
            SESSION_FILE.write_text(json.dumps(session_data, indent=2))
        except Exception as e:
            log.warning("Failed to save session: %s", e)

    def restore_session(self) -> None:
        """Restore session from disk."""
        if not SESSION_FILE.exists():
            return

        try:
            data = json.loads(SESSION_FILE.read_text())
            tabs = data.get("tabs", [])

            # Remove initial placeholder page if we have tabs to restore
            if tabs:
                initial_page = self._tab_view.get_page(0)
                if initial_page and initial_page.get_title() == _("Welcome"):
                    self._tab_view.close_page(initial_page)

            for tab_data in tabs:
                page = self.append_page(tab_data.get("page_type", "placeholder"))
                page.set_title(tab_data.get("title", _("Untitled")))
                if tab_data.get("tooltip"):
                    page.set_tooltip_text(tab_data["tooltip"])

            log.info("Restored %d tabs from session", len(tabs))
        except Exception as e:
            log.warning("Failed to restore session: %s", e)


def _item(label: str, action: str, *, parameter: str | None = None) -> Gio.MenuItem:
    """Create a menu item, optionally with a string parameter."""
    if parameter is not None:
        item = Gio.MenuItem.new(label, action)
        item.set_parameter(GLib.Variant("s", parameter))
        return item
    return Gio.MenuItem.new(label, action)


# Import GLib here
from gi.repository import GLib  # noqa: E402
