"""Tab view management (P2-08/P3-08).

Provides tab lifecycle management with Adw.TabView: placeholder pages,
close confirmation, rename, duplicate, close others/right, middle-click
close, keyboard navigation, tab tooltip, move to new window, and
optional session restore. Also manages PaneController for split panes.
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

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    WIDE_CONTENT_WINDOW_HEIGHT,
    WIDE_CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import TerminalSettings
    from pac_manager.ui.pane import PaneController, PaneNode
    from pac_manager.ui.terminal import TerminalWidget

log = logging.getLogger(__name__)

# File for session restore
SESSION_FILE = Path(constants.state_dir()) / "session.json"


def _make_window_session_entry(
    window_id: str,
    tabs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Create a session entry for one window."""
    return {"window_id": window_id, "tabs": tabs}


def _read_session_file() -> dict[str, Any] | None:
    """Read and parse the session file, handling both old and new formats.

    Old format: {"version": 1, "tabs": [...]}
    New format: {"version": 2, "windows": [{"window_id": "...", "tabs": [...]}]}
    """
    if not SESSION_FILE.exists():
        return None
    try:
        data: dict[str, Any] = json.loads(SESSION_FILE.read_text())
    except Exception:
        return None

    # Old format (single window, no windows array)
    if "tabs" in data and "windows" not in data:
        # Wrap old format as a single window with default ID
        return {"version": 2, "windows": [{"window_id": "main", "tabs": data["tabs"]}]}
    # New format
    if "windows" in data:
        return data
    return None


def _write_session_file(data: dict[str, Any]) -> None:
    """Write session data to file (new format)."""
    try:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        SESSION_FILE.write_text(json.dumps(data, indent=2))
    except Exception as e:
        log.warning("Failed to write session file: %s", e)


class TabViewManager:
    """Manages the Adw.TabView with full lifecycle support."""

    def __init__(
        self,
        tab_view: Adw.TabView,
        tab_bar: Adw.TabBar,
        config_store: ConfigStore | None = None,
        actions: dict[str, Gio.SimpleAction] | None = None,
        application: Adw.Application | None = None,
        on_page_closed: Callable[[Adw.TabPage], None] | None = None,
    ) -> None:
        self._tab_view = tab_view
        self._tab_bar = tab_bar
        self._config_store = config_store
        self._actions = actions or {}
        self._application = application
        # Optional hook invoked (before pane teardown) when a page closes, so
        # the owner can clean up attached resources — e.g. terminate the
        # session backend instead of orphaning it (plan golden rule 12).
        self.on_page_closed = on_page_closed
        # Optional hook fired whenever the page COUNT changes (a page is added
        # or closed), so the owner can react (e.g. show/hide a no-tabs empty
        # state). Fired from the central append/close paths.
        self.on_pages_changed: Callable[[], None] | None = None

        # Page factory for different content types
        self._page_factories: dict[str, Callable[..., Gtk.Widget]] = {}

        # Track PaneController for each tab page (key = page, value = PaneController)
        self._pane_controllers: dict[Adw.TabPage, PaneController] = {}

        # Register default page factory. Terminal pages are special-cased in
        # append_page()/_append_terminal_page(): they need a PaneController
        # registered alongside the page, which a plain widget factory cannot do.
        self.register_page_factory("placeholder", self._create_placeholder_page)

        # Session-restore hooks, set by the window owner after construction.
        # Restore re-attaches live sessions, so it runs from the owner once
        # everything is wired (see PacManagerWindow._build_content), not here.
        #: terminal -> connection_id lookup used when saving; None to skip
        self.connection_for_terminal: Callable[[TerminalWidget], str | None] | None = None
        #: invoked for each restored leaf that had a saved connection
        self.on_restore_leaf: Callable[[Adw.TabPage, PaneNode, str], None] | None = None

        # Set while an automatic (non-user) close runs, so the close-page
        # handler skips the confirmation dialog — see
        # close_page_without_confirmation().
        self._suppress_close_confirm = False

        # Armed by _on_create_window (a tab was dragged out of the window);
        # consumed by _on_page_detached so the pane controller follows the
        # page into the new window. One-shot with a disarm timer.
        self._drag_transfer_target: TabViewManager | None = None

        # Setup tab view
        self._setup_tab_view()

    def _setup_tab_view(self) -> None:
        """Configure the tab view and bar."""
        self._tab_bar.set_view(self._tab_view)
        self._tab_view.set_vexpand(True)

        # Middle-click to close tab, right-click for the context menu.
        #
        # Two libadwaita quirks force an unusual shape here, both found by
        # probing with synthesised XTEST clicks under Xvfb:
        #
        # 1. CAPTURE phase. ``Adw.TabBar`` handles tab selection/dragging with
        #    its own gestures on the widgets *inside* it, so with the default
        #    phase our controllers never saw the events at all.
        # 2. "pressed", not "released". The press reaches every ancestor
        #    (window → … → tab bar) in capture phase, but the **release is
        #    consumed by libadwaita's internal gesture and never propagates to
        #    anyone** — not even a capture-phase controller on the window. A
        #    ``Gtk.GestureClick`` therefore never emits "released" here, which
        #    is why right-click did absolutely nothing and middle-click never
        #    closed a tab, with no error in the log.
        #
        # Neither button is button 1, so ordinary tab selection is untouched.
        # The work is deferred to an idle so a popover is not raised inside the
        # middle of event dispatch.
        gesture = Gtk.GestureClick.new()
        gesture.set_button(Gdk.BUTTON_MIDDLE)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect("pressed", self._on_middle_click)
        self._tab_bar.add_controller(gesture)

        gesture_menu = Gtk.GestureClick.new()
        gesture_menu.set_button(Gdk.BUTTON_SECONDARY)
        gesture_menu.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture_menu.connect("pressed", self._on_tab_right_click)
        self._tab_bar.add_controller(gesture_menu)

        # Keyboard shortcuts for tab navigation
        key_controller = Gtk.EventControllerKey.new()
        key_controller.connect("key-pressed", self._on_key_pressed)
        self._tab_view.add_controller(key_controller)

        # Tab close request
        self._tab_view.connect("close-page", self._on_close_page)

        # Page reordered
        self._tab_view.connect("page-reordered", self._on_page_reordered)

        # Drag a tab out of the window (drop it on the desktop): libadwaita
        # emits "create-window" and transfers the page into the tab view we
        # return. The page-detached hook then walks the pane controller over
        # to the new window (a native transfer bypasses transfer_page_to).
        self._tab_view.connect("create-window", self._on_create_window)
        self._tab_view.connect("page-detached", self._on_page_detached)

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
        """Middle-click on the tab bar closes a tab.

        Deferred to an idle: this runs inside a capture-phase press handler,
        and closing a page mid-dispatch is asking for trouble.
        """
        GLib.idle_add(self._close_selected_tab)

    def _close_selected_tab(self) -> bool:
        """Close the selected tab (middle-click). Returns False: one-shot."""
        page = self._tab_view.get_selected_page()
        if page is not None:
            self._tab_view.close_page(page)
        return False

    def _on_tab_right_click(
        self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float
    ) -> None:
        """Show the tab context menu.

        .. note::
           The menu targets the **selected** tab, not necessarily the one
           under the cursor. ``Adw.TabBar`` draws its tabs inside
           ``snapshot`` and exposes no hit-test API — libadwaita 1.10 has no
           ``get_position_at_coords`` and no per-tab child widgets to measure
           — so which tab a click landed on is not knowable from the widget.

           This used to call ``Adw.TabBar.get_position_at_coords()``, which
           does not exist: every right-click raised ``AttributeError`` into
           GTK's log. Fixing that was not enough — libadwaita also swallows the
           button *release*, so the gesture had to move to "pressed" and the
           capture phase (see :meth:`_setup_tab_view`).
        """
        point = (int(x), int(y))
        GLib.idle_add(self._show_tab_menu, point[0], point[1])

    def _show_tab_menu(self, x: int, y: int) -> bool:
        """Pop the tab menu up at (x, y). Returns False: one-shot."""
        page = self._tab_view.get_selected_page()
        if page is None:
            return False

        menu = self._build_tab_context_menu(self._tab_view.get_page_position(page))
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self._tab_bar)
        # Gdk.Rectangle is a boxed struct with no .new(): build it empty and
        # set the fields (same trap as the tree's context menu).
        pointing = Gdk.Rectangle()
        pointing.x = x
        pointing.y = y
        pointing.width = 1
        pointing.height = 1
        popover.set_pointing_to(pointing)
        popover.popup()
        return False

    def _build_tab_context_menu(self, tab_index: int) -> Gio.Menu:
        """Build context menu for a tab.

        The tab under the cursor is selected before the menu opens, so the
        actions operate on the current tab and need no parameter.
        """
        menu = Gio.Menu()
        tab_count = self._tab_view.get_n_pages()

        menu.append_item(_item(_("Rename Tab…"), "win.rename-tab"))
        menu.append_item(_item(_("Duplicate Tab"), "win.duplicate-tab"))
        menu.append_item(_item(_("Move to New Window"), "win.move-to-new-window"))
        menu.append_item(_item(_("Explode Tabs into Windows"), "win.explode-tabs"))
        menu.append_item(_item(_("Gather Windows into Tabs"), "win.gather-windows"))
        menu.append_item(_item(_("Save Session Log…"), "win.save-session-log"))
        menu.append_item(_item(_("Close Tab"), "win.close-tab"))

        if tab_count > 1:
            menu.append_item(_item(_("Close Other Tabs"), "win.close-other-tabs"))
            menu.append_item(_item(_("Close Tabs to the Right"), "win.close-tabs-right"))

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
            next_page = self._tab_view.get_nth_page(next_pos)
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
            prev_page = self._tab_view.get_nth_page(prev_pos)
            if prev_page:
                self._tab_view.set_selected_page(prev_page)

    def _show_tab_overview(self) -> None:
        """Show a tab overview in its own window."""
        window = self._tab_view.get_root()
        if not isinstance(window, Gtk.Window):
            return
        overview = Adw.TabOverview()
        overview.set_view(self._tab_view)
        overview_window = Adw.Window()
        overview_window.set_title(_("Tab Overview"))
        overview_window.set_default_size(WIDE_CONTENT_WINDOW_WIDTH, WIDE_CONTENT_WINDOW_HEIGHT)
        overview_window.add_css_class("pac-window")
        # Adw.TabOverview draws its own title bar (with the standard window
        # controls), so it is the window content directly rather than wrapped
        # in a second header bar. Independent like every content window:
        # modal/transient title bars only show Close.
        overview_window.set_content(overview)
        close_on_escape(overview_window)
        overview_window.present()
        overview.set_open(True)

    def _close_current_tab(self) -> None:
        """Close the currently selected tab."""
        page = self._tab_view.get_selected_page()
        if page:
            self._tab_view.close_page(page)

    def _on_close_page(self, tab_view: Adw.TabView, page: Adw.TabPage) -> bool:
        """Handle tab close request with confirmation."""
        # Automatic closes (a session ended, or an empty tab after a failed
        # open) skip confirmation: nothing is running, and vetoing the close
        # would strand the page waiting for a response the user never gave.
        if self._suppress_close_confirm:
            self._on_page_closed(page)
            return False  # Allow close

        # Check if we should confirm
        if self._should_confirm_close(page):
            # Show confirmation dialog
            window = tab_view.get_root()
            if not isinstance(window, Gtk.Window):
                return False  # Allow close

            dialog = alert_dialog(
                _("Close Tab?"),
                _("Are you sure you want to close this tab?"),
                [("cancel", _("Cancel")), ("close", _("Close"))],
                suggested_response="cancel",
                close_response="cancel",
                destructive_response="close",
            )

            def on_response(dialog: Adw.AlertDialog, response: str) -> None:
                if response == "close":
                    tab_view.close_page_finish(page, True)
                    self._on_page_closed(page)
                else:
                    tab_view.close_page_finish(page, False)

            dialog.connect("response", on_response)
            dialog.present(window)
            return True  # Handled asynchronously

        # No confirmation needed, close immediately and clean up
        self._on_page_closed(page)
        return False  # Allow close

    def _should_confirm_close(self, page: Adw.TabPage) -> bool:
        """Check if closing this tab should show confirmation."""
        # A tab with a running session always warrants confirmation
        # (plan §7.3); the session record is attached by the window as the
        # ``_pac_session_record`` attribute.
        if getattr(page, "_pac_session_record", None) is not None:
            return True

        if not self._config_store:
            return False

        behavior = self._config_store.config.settings.behavior
        if not behavior.confirm_close_multiple_tabs:
            return False

        return int(self._tab_view.get_n_pages()) > 1

    def _on_page_reordered(self, tab_view: Adw.TabView, page: Adw.TabPage, position: int) -> None:
        """Handle page reorder."""
        # Could persist tab order here if needed
        pass

    def _fire_pages_changed(self) -> None:
        """Notify the owner that the page count may have changed.

        Deferred to an idle: on the CLOSE path this runs inside the close-page
        signal handler, i.e. *before* Adw.TabView actually removes the page, so
        ``get_n_pages()`` would still be stale. By the next idle the add/remove
        has completed and the count is correct.
        """
        if self.on_pages_changed is not None:
            GLib.idle_add(self._invoke_pages_changed)

    def _invoke_pages_changed(self) -> bool:
        if self.on_pages_changed is not None:
            try:
                self.on_pages_changed()
            except Exception:
                log.exception("on_pages_changed callback failed")
        return False

    def _on_page_closed(self, page: Adw.TabPage) -> None:
        """Clean up when a page is closed."""
        # Notify the owner first (e.g. terminate the attached session) so the
        # backend is gone before the terminal widget is torn down.
        if self.on_page_closed is not None:
            try:
                self.on_page_closed(page)
            except Exception:
                log.exception("on_page_closed callback failed")
        if page in self._pane_controllers:
            controller = self._pane_controllers.pop(page)
            # Clean up the terminal widgets
            for terminal in controller.get_all_terminals():
                if terminal.get_parent():
                    terminal.unparent()
        self._fire_pages_changed()

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def close_page_without_confirmation(self, page: Adw.TabPage) -> None:
        """Close a page, skipping the confirmation dialog.

        For *automatic* closes where nothing is running (the tab's session
        already ended, or an empty tab after a failed open). The confirmation
        exists to protect running sessions; firing it here would veto the
        close (the close-page handler returns True while the dialog waits)
        and strand the page — the exact "tab will not close / cannot
        reconnect" failure mode. The close-page signal is emitted
        synchronously by ``close_page``, so the flag is safe around the call.
        """
        previous = self._suppress_close_confirm
        self._suppress_close_confirm = True
        try:
            self._tab_view.close_page(page)
        finally:
            self._suppress_close_confirm = previous

    def append_page(self, page_type: str = "placeholder", **kwargs: Any) -> Adw.TabPage:
        """Append a new page of the given type."""
        if page_type == "terminal":
            return self._append_terminal_page(kwargs.get("settings"))

        factory = self._page_factories.get(page_type)
        if not factory:
            factory = self._page_factories.get("placeholder")
        if not factory:
            raise ValueError(f"No factory for page type: {page_type}")

        widget = factory(**kwargs)
        widget.add_css_class("pac-tab-enter")
        page = self._tab_view.append(widget)
        self._tab_view.set_selected_page(page)
        self._fire_pages_changed()
        return page

    def _append_terminal_page(
        self,
        settings: TerminalSettings | None = None,
        *,
        controller: PaneController | None = None,
    ) -> Adw.TabPage:
        """Append a terminal page backed by exactly one PaneController.

        The page's child is a container box whose child tracks
        ``controller.widget``. An ``Adw.TabPage`` cannot swap its child once
        appended, and splits/close replace the controller root with a new
        ``Gtk.Paned`` (reparenting the old widget), so a stable wrapper is
        required; ``PaneController.on_root_changed`` keeps it in sync.

        Args:
            settings: Terminal settings for the initial leaf; ignored when
                *controller* is provided.
            controller: Pre-built controller (e.g. from
                ``PaneController.deserialize_layout``); a fresh controller
                with one terminal leaf is created otherwise.
        """
        from pac_manager.core.model import TerminalSettings
        from pac_manager.ui.pane import PaneController

        if controller is None:
            controller = PaneController(config_store=self._config_store)
            controller.create_initial_leaf(settings or TerminalSettings())

        widget = controller.widget
        if widget is None:
            raise RuntimeError("PaneController failed to create widget")

        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        container.add_css_class("pac-tab-enter")
        container.set_hexpand(True)
        container.set_vexpand(True)
        container.append(widget)

        def sync_root() -> None:
            root = controller.widget
            if root is None or container.get_first_child() is root:
                return
            current = container.get_first_child()
            if current is not None:
                container.remove(current)
            # *root* may still be parented inside a widget being discarded
            # (e.g. the sibling terminal lives in the Paned that close-pane
            # just dropped). Gtk containers require parentless children.
            if root.get_parent() is not None:
                root.unparent()
            container.append(root)

        controller.on_root_changed = sync_root

        # GTK does not move focus into a newly selected tab's content, so a
        # fresh terminal would not receive keystrokes until clicked (and a tab
        # switch left the same gap). Grab focus as soon as the terminal is
        # mapped: in an Adw.TabView only the selected page's child is mapped,
        # so this targets exactly the visible terminal — new tabs and tab
        # switches alike — with no focus fighting over background tabs.
        #
        # CRITICAL ordering: Adw.TabView maps a page's children synchronously
        # inside append()/set_selected_page(), so this handler must be
        # connected BEFORE those calls. Connected afterwards it misses the
        # initial map and the new terminal never receives focus until the user
        # switches tabs and back (which re-maps) — the exact desktop bug this
        # fixes. Probe-verified (focus-timing-probe.py): a handler attached
        # before append fires on the initial add; one attached after does not.
        # VTE's "map" handler receives (widget).
        leaf = controller.focused_leaf
        if leaf is not None and leaf.terminal is not None:
            leaf.terminal.get_terminal().connect("map", lambda widget: widget.grab_focus())

        page = self._tab_view.append(container)
        self._pane_controllers[page] = controller
        # Adw.TabView keeps the previous selection when pages are appended,
        # but pane actions (split, focus, close pane) act on the selected
        # page — select the page we just created.
        self._tab_view.set_selected_page(page)

        # Safety net for desktop WM timing I cannot reproduce headlessly: if
        # the map hook did not land focus, grab it once the main loop settles
        # — but only while this page is still the selected one, so a fast tab
        # switch is never overridden.
        def _idle_focus() -> bool:
            if self._tab_view.get_selected_page() is page:
                focused = controller.focused_leaf
                if focused is not None and focused.terminal is not None:
                    focused.terminal.get_terminal().grab_focus()
            return False

        GLib.idle_add(_idle_focus)
        self._fire_pages_changed()
        return page

    def get_pane_controller(self, page: Adw.TabPage | None = None) -> PaneController | None:
        """Get the PaneController for a tab page.

        Args:
            page: The tab page, or None for the currently selected page.

        Returns:
            The PaneController if the page has one, None otherwise.
        """
        if page is None:
            page = self._tab_view.get_selected_page()
        if page is None:
            return None
        return self._pane_controllers.get(page)

    def new_local_shell(self) -> Adw.TabPage:
        """Create a new local shell tab with a terminal."""
        page = self.append_page("terminal")
        page.set_title(_("Local Shell"))
        page.set_tooltip(_("Local shell"))
        return page

    def new_connection_tab(
        self, connection_name: str, host: str, user: str | None = None
    ) -> Adw.TabPage:
        """Create a new tab for a connection with a terminal."""
        page = self.append_page("terminal")
        page.set_title(connection_name)
        tooltip = f"{user}@{host}" if user else host
        page.set_tooltip(tooltip)
        return page

    def duplicate_current_tab(self) -> Adw.TabPage | None:
        """Duplicate the current tab."""
        page = self._tab_view.get_selected_page()
        if not page:
            return None

        # Get current tab info
        title = page.get_title()
        tooltip = page.get_tooltip()

        # Check if the current tab has a PaneController to duplicate its layout
        controller = self.get_pane_controller(page)
        if controller is not None:
            # Rebuild the same layout in a fresh controller, then append the
            # page around it. (The old code appended a page with its own
            # terminal and then swapped private controller state, which left
            # the displayed widget orphaned and the deserialized tree
            # detached — the duplicate showed an empty terminal.)
            from pac_manager.ui.pane import PaneController

            layout = controller.serialize_layout()
            new_controller = PaneController.deserialize_layout(
                layout,
                config_store=self._config_store,
            )
            new_page = self._append_terminal_page(controller=new_controller)
        else:
            # No pane controller (placeholder page), create a simple duplicate
            new_page = self.append_page("placeholder")

        new_page.set_title(title)
        if tooltip:
            new_page.set_tooltip(tooltip)

        return new_page

    def close_other_tabs(self, page: Adw.TabPage) -> None:
        """Close all tabs except the given one."""
        for i in range(self._tab_view.get_n_pages() - 1, -1, -1):
            other = self._tab_view.get_nth_page(i)
            if other != page:
                self._tab_view.close_page(other)

    def close_tabs_right(self, page: Adw.TabPage) -> None:
        """Close all tabs to the right of the given one."""
        pos = self._tab_view.get_page_position(page)
        for i in range(self._tab_view.get_n_pages() - 1, pos, -1):
            other = self._tab_view.get_nth_page(i)
            if other:
                self._tab_view.close_page(other)

    # -----------------------------------------------------------------------
    # Pane actions (delegated to current tab's PaneController)
    # -----------------------------------------------------------------------

    def split_right(self) -> bool:
        """Split the focused pane in the current tab horizontally (right).

        Returns:
            True if a split was created, False if no pane controller or no focused pane.
        """
        controller = self.get_pane_controller()
        if controller:
            return controller.split_right() is not None
        return False

    def split_down(self) -> bool:
        """Split the focused pane in the current tab vertically (down).

        Returns:
            True if a split was created, False if no pane controller or no focused pane.
        """
        controller = self.get_pane_controller()
        if controller:
            return controller.split_down() is not None
        return False

    def close_pane(self) -> bool:
        """Close the focused pane in the current tab.

        Returns:
            True if a pane was closed, False if no pane controller or only one pane.
        """
        controller = self.get_pane_controller()
        if controller:
            return controller.close_focused_pane()
        return False

    def focus_next_pane(self) -> bool:
        """Focus the next pane in the current tab.

        Returns:
            True if focus moved, False if no pane controller or already at last pane.
        """
        controller = self.get_pane_controller()
        if controller:
            return controller.focus_next_pane()
        return False

    def focus_prev_pane(self) -> bool:
        """Focus the previous pane in the current tab.

        Returns:
            True if focus moved, False if no pane controller or already at first pane.
        """
        controller = self.get_pane_controller()
        if controller:
            return controller.focus_prev_pane()
        return False

    def equalize_panes(self) -> bool:
        """Equalize all panes in the current tab.

        Returns:
            True if panes were equalized, False if no pane controller.
        """
        controller = self.get_pane_controller()
        if controller:
            controller.equalize_panes()
            return True
        return False

    def get_focused_terminal(self) -> TerminalWidget | None:
        """Get the focused terminal widget in the current tab.

        Returns:
            The TerminalWidget if there's a focused pane with a terminal, None otherwise.
        """
        controller = self.get_pane_controller()
        if controller and controller.focused_leaf and controller.focused_leaf.terminal:
            return controller.focused_leaf.terminal
        return None

    def transfer_page_to(self, page: Adw.TabPage, target: TabViewManager) -> None:
        """Move *page* — and its pane controller — into *target*'s tab view.

        ``Adw.TabView.transfer_page`` reuses the page object and its whole
        widget tree, so terminals (and the live sessions attached to them)
        keep working. The session registry is application-level (P2-12), so
        no session bookkeeping is needed here: ownership follows the page.
        """
        target_view = target._tab_view
        # The position must be >= 0; the target's page count appends to the end.
        self._tab_view.transfer_page(page, target_view, target_view.get_n_pages())

        # Adopt the pane controller so split/focus actions work there too.
        controller = self._pane_controllers.pop(page, None)
        if controller is not None:
            target._pane_controllers[page] = controller

        # A transfer changes both page counts but emits no signal of its own,
        # so fire the owner hook on both sides. Without this the receiving
        # window keeps the no-tabs overlay it showed at startup — "No
        # sessions" painted straight over the tab it just received — and the
        # origin keeps thinking it still has tabs.
        self._fire_pages_changed()
        target._fire_pages_changed()

    def move_to_new_window(self, page: Adw.TabPage) -> None:
        """Move a tab out into its own window via the native page transfer.

        The new window is **detached** — the exploded-session look: just the
        terminal, no sidebar/menubar, and it closes when its last tab goes.
        That is what "pop this tab out" means to the user (and it matches the
        window the drag-out path creates); a full secondary window here was
        the surprising mismatch.

        The session stays live: the manager is shared by every window of the
        application and routes its callbacks to the window that owns the tab,
        so the moved tab keeps working — and surviving its original window
        closing — since P2-12.
        """
        if self._application is None:
            return
        create_window = getattr(self._application, "create_window", None)
        if create_window is None:
            log.warning("application does not support create_window()")
            return

        new_window = create_window()
        new_tab_manager = getattr(new_window, "_tab_manager", None)
        if new_tab_manager is None:
            new_window.present()
            return

        self.transfer_page_to(page, new_tab_manager)
        # Detached (single-terminal) chrome — same as an exploded window and
        # the same as the drag-out create-window path.
        set_detached = getattr(new_window, "set_detached_layout", None)
        if set_detached is not None:
            set_detached()
        new_window.present()

    def _on_create_window(self, _tab_view: Adw.TabView) -> Adw.TabView | None:
        """A tab was dragged out of this window and dropped on the desktop.

        Host it in a new detached-style window — the exploded-session look
        (no sidebar/menubar, closes when its last tab goes). libadwaita
        transfers the page into the tab view we return; the pane controller
        follows via :meth:`_on_page_detached`, because a native transfer
        does not run through :meth:`transfer_page_to`.
        """
        log.info("create-window: tab dragged out; hosting it in a new window")
        if self._application is None:
            log.warning("create-window: no application; cannot host the tab")
            return None
        create_window = getattr(self._application, "create_window", None)
        if create_window is None:
            log.warning("application does not support create_window()")
            return None

        try:
            new_window = create_window()
        except Exception:
            log.exception("create-window: hosting window failed")
            return None
        new_tab_manager = getattr(new_window, "_tab_manager", None)
        if new_tab_manager is None:  # pragma: no cover — every window has one
            log.warning("create-window: new window has no tab manager")
            new_window.present()
            return None

        set_detached = getattr(new_window, "set_detached_layout", None)
        if set_detached is not None:
            set_detached()

        # Arm the one-shot adoption target. If the transfer never follows
        # (the drag ended up cancelled), a short timer disarms it so a later
        # unrelated page-detach cannot misplace a pane controller.
        self._drag_transfer_target = new_tab_manager
        GLib.timeout_add(1000, self._disarm_drag_transfer_target)
        new_window.present()
        log.info("create-window: new window ready; returning its tab view")
        return new_tab_manager._tab_view

    def _disarm_drag_transfer_target(self) -> bool:
        """Disarm timer callback: drop a stale drag target. False: one-shot."""
        self._drag_transfer_target = None
        return False

    def _on_page_detached(self, _tab_view: Adw.TabView, page: Adw.TabPage, _position: int) -> None:
        """A page left this view.

        libadwaita 1.10 emits ``page-detached`` with ``(view, page,
        position)`` — the position parameter must be accepted even though
        this handler ignores it (a handler with the wrong arity raises
        ``TypeError``, which PyGObject prints and swallows: the drag looked
        half-broken with only a console error).

        For a drag-out transfer armed by :meth:`_on_create_window`, the pane
        controller must follow the page into the new window — the native
        transfer never runs :meth:`transfer_page_to`, which is what normally
        walks it over. Every other detach (a closed tab, an explicit move)
        has no armed target and is handled elsewhere.
        """
        title = page.get_title() if hasattr(page, "get_title") else "?"
        target = self._drag_transfer_target
        log.debug("page-detached: title=%r armed_drag_target=%s", title, target is not None)
        if target is None:
            # Not a drag-out transfer (a closed tab, an explicit move, or a
            # drag libadwaita did not arm) — nothing to adopt here.
            return
        self._drag_transfer_target = None  # one-shot
        controller = self._pane_controllers.pop(page, None)
        if controller is not None and page not in target._pane_controllers:
            target._pane_controllers[page] = controller
        log.info(
            "page-detached: drag-out transfer completed (title=%r); controller adopted=%s",
            title,
            controller is not None,
        )
        # A native transfer fires no owner hook of its own (see
        # transfer_page_to), so refresh both windows' no-tabs overlays.
        self._fire_pages_changed()
        target._fire_pages_changed()

    def rename_tab(self, page: Adw.TabPage, new_title: str) -> None:
        """Rename a tab."""
        page.set_title(new_title)

    # -----------------------------------------------------------------------
    # Session Restore
    # -----------------------------------------------------------------------

    def _session_entry(self, page: Adw.TabPage, controller: PaneController) -> dict[str, Any]:
        """Serialize one tab (title, tooltip, pane layout, live connections)."""
        entry: dict[str, Any] = {
            "title": page.get_title() or "",
            "tooltip": page.get_tooltip() or "",
            "layout": controller.serialize_layout(),
        }
        connections = self._collect_leaf_connections(controller)
        if connections:
            entry["connections"] = connections
        return entry

    def save_session(
        self,
        window_id: str,
        additional: list[tuple[Adw.TabPage, PaneController]] | None = None,
    ) -> None:
        """Save the current tab layout to disk for session restore.

        Writes even when no tabs remain, so a fully-closed app does not
        resurrect a stale session on the next start. Placeholder pages (the
        initial "Welcome" tab) are skipped — only real terminal tabs are
        persisted. Window geometry is deliberately not stored here: the
        window persists its real geometry through the config store.

        Args:
            window_id: Unique identifier for this window (used to store
                multiple windows' sessions in one file).
            additional: Extra ``(page, controller)`` pairs to append after
                this window's own tabs. The origin window uses it to save the
                tabs it exploded into other windows *collapsed* under its own
                entry, in explode order (P2-12).
        """
        if not self._config_store:
            return

        behavior = self._config_store.config.settings.behavior
        if not behavior.restore_last_session:
            return

        tabs: list[dict[str, Any]] = []
        for i in range(self._tab_view.get_n_pages()):
            page = self._tab_view.get_nth_page(i)
            if page is None:
                continue
            controller = self._pane_controllers.get(page)
            if controller is None:
                continue  # placeholder page (Welcome) — not restorable
            tabs.append(self._session_entry(page, controller))

        # Tabs currently exploded into other windows belong to this window's
        # saved layout, not to theirs (a detached window never saves).
        for page, controller in additional or []:
            tabs.append(self._session_entry(page, controller))

        # Read existing session data to preserve other windows' sessions
        existing = _read_session_file() or {"version": 2, "windows": []}
        # Remove any existing entry for this window_id
        existing["windows"] = [
            w for w in existing.get("windows", []) if w.get("window_id") != window_id
        ]
        # Add this window's tabs
        existing["windows"].append(_make_window_session_entry(window_id, tabs))
        _write_session_file(existing)

    def _collect_leaf_connections(self, controller: PaneController) -> dict[str, str]:
        """Map leaf id -> connection_id for leaves with a live session."""
        if self.connection_for_terminal is None:
            return {}
        result: dict[str, str] = {}
        for leaf in controller.leaves:
            if leaf.terminal is None:
                continue
            try:
                connection_id = self.connection_for_terminal(leaf.terminal)
            except Exception:
                log.exception("connection_for_terminal hook failed")
                continue
            if connection_id:
                result[leaf.id] = connection_id
        return result

    def restore_session(self, window_id: str) -> None:
        """Restore tabs for the given window_id from the saved session.

        Called by the window owner after hooks are wired. No-op unless
        ``behavior.restore_last_session`` is set and a session file exists
        with data for this window_id.
        """
        if not self._config_store:
            return
        behavior = self._config_store.config.settings.behavior
        if not behavior.restore_last_session:
            return

        data = _read_session_file()
        if not data:
            return

        # Find the saved session for this window_id
        window_data = None
        for w in data.get("windows", []):
            if w.get("window_id") == window_id:
                window_data = w
                break

        if not window_data:
            return

        tabs = window_data.get("tabs", [])
        if not tabs:
            return

        # Drop any leftover placeholder page (e.g. a "Welcome" tab from an
        # older session) now that real tabs are being restored. The window
        # no longer adds one at startup, but a saved session might.
        for i in range(self._tab_view.get_n_pages()):
            page = self._tab_view.get_nth_page(i)
            if page is not None and page.get_title() == _("Welcome"):
                self._tab_view.close_page(page)
                break

        restored = 0
        for tab_data in tabs:
            try:
                self._restore_tab(tab_data)
                restored += 1
            except Exception:
                log.exception("Failed to restore a session tab; skipping")
        log.info("Restored %d tabs from session for window %s", restored, window_id)

    def _restore_tab(self, tab_data: dict[str, Any]) -> None:
        """Rebuild one saved tab: layout, title, then re-attached sessions."""
        from pac_manager.ui.pane import PaneController

        controller: PaneController | None
        layout = tab_data.get("layout")
        if layout:
            controller = PaneController.deserialize_layout(
                layout,
                config_store=self._config_store,
            )
            page = self._append_terminal_page(controller=controller)
        else:
            # No layout (legacy/corrupt entry): fall back to a bare terminal.
            page = self.append_page("terminal")
            controller = self.get_pane_controller(page)

        page.set_title(tab_data.get("title") or _("Untitled"))
        tooltip = tab_data.get("tooltip")
        if tooltip:
            page.set_tooltip(tooltip)

        if controller is None or self.on_restore_leaf is None:
            return
        connections: dict[str, str] = tab_data.get("connections") or {}
        for leaf in controller.leaves:
            connection_id = connections.get(leaf.id)
            if not connection_id:
                continue
            try:
                self.on_restore_leaf(page, leaf, connection_id)
            except Exception:
                log.exception("Failed to re-attach session for leaf %s", leaf.id)


def _item(label: str, action: str, *, parameter: str | None = None) -> Gio.MenuItem:
    """Create a menu item, optionally with a string parameter."""
    if parameter is not None:
        item = Gio.MenuItem.new(label, action)
        item.set_parameter(GLib.Variant("s", parameter))
        return item
    return Gio.MenuItem.new(label, action)
