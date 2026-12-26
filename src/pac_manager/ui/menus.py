"""Menu models for the application (P2-02).

Builds ``Gio.Menu`` models for the standard menubar (``Gtk.PopoverMenuBar``)
and context menus. The app has no separate hamburger/app menu: File, Edit,
View, Connection, Terminal, Tools and Help cover all commands. All items
reference actions registered by :mod:`pac_manager.ui.actions`.
"""

from __future__ import annotations

from gettext import gettext as _

import gi

gi.require_version("Gio", "2.0")
gi.require_version("Gtk", "4.0")

from gi.repository import Gio, GLib, Gtk  # noqa: E402


def _item(label: str, action: str, *, parameter: str | None = None) -> Gio.MenuItem:
    """Create a menu item, optionally with a string parameter."""
    if parameter is not None:
        item = Gio.MenuItem.new(label, None)
        item.set_action_and_target_value(action, GLib.Variant("s", parameter))
        return item
    return Gio.MenuItem.new(label, action)


def _section(*items: Gio.MenuItem) -> Gio.Menu:
    """Create a menu section from items."""
    section = Gio.Menu()
    for item in items:
        section.append_item(item)
    return section


def _append_sections(menu: Gio.Menu, *sections: Gio.Menu) -> None:
    """Append multiple sections to a menu."""
    for section in sections:
        menu.append_section(None, section)


def _submenu(label: str, menu: Gio.Menu) -> Gio.MenuItem:
    """Create a submenu item."""
    item = Gio.MenuItem.new_submenu(label, menu)
    return item


def _build_recent_menu(recent: list[tuple[str, str]] | None) -> Gio.Menu:
    """Build the File -> Recent submenu (connections + Clear Recent)."""
    recent_menu = Gio.Menu()
    if recent:
        for conn_id, conn_name in recent:
            recent_menu.append_item(_item(conn_name, "app.open-recent", parameter=conn_id))
        recent_menu.append_item(_item(_("Clear Recent"), "app.clear-recent"))
    else:
        # A plain, insensitive item: there is no "app.no-recent" action.
        recent_menu.append_item(Gio.MenuItem.new(_("No recent connections"), None))
    return recent_menu


def build_menubar_model(
    *,
    macros: list[tuple[str, str]] | None = None,
    clusters: list[tuple[str, str]] | None = None,
    recent: list[tuple[str, str]] | None = None,
) -> Gio.Menu:
    """Build the complete standard menu bar model per plan §7.2.

    This is the app's single menu: there is no separate hamburger/app menu.
    Everything the old app menu offered lives here (Recent in File,
    Preferences in Edit, dynamic Macros/Clusters and tools in Tools).

    Returns a ``Gio.Menu`` with submenus:
    File | Edit | View | Connection | Terminal | Tools | Help
    """
    # Build a single menu with submenus for each top-level menu
    menu = Gio.Menu()

    # File menu
    file_menu = Gio.Menu()
    _append_sections(
        file_menu,
        _section(
            _item(_("New Connection…"), "app.new-connection"),
            _item(_("New Group…"), "app.new-group"),
            _item(_("New Local Shell"), "app.new-local-shell"),
            _item(_("Quick Connect…"), "app.quick-connect"),
        ),
        _section(_submenu(_("Recent"), _build_recent_menu(recent))),
        _section(
            _item(_("Import…"), "app.import"),
            _item(_("Import PAC Export…"), "app.import-pac-export"),
            _item(_("Export…"), "app.export"),
        ),
        _section(_item(_("Quit"), "app.quit")),
    )
    menu.append_item(_submenu(_("_File"), file_menu))

    # Edit menu
    edit_menu = Gio.Menu()
    _append_sections(
        edit_menu,
        _section(
            _item(_("Copy"), "win.copy"),
            _item(_("Paste"), "win.paste"),
        ),
        _section(_item(_("Search Connections…"), "win.search")),
        _section(_item(_("Preferences"), "app.preferences")),
    )
    menu.append_item(_submenu(_("_Edit"), edit_menu))

    # View menu
    view_menu = Gio.Menu()
    zoom_menu = Gio.Menu()
    zoom_menu.append_item(_item(_("Zoom In"), "win.zoom-in"))
    zoom_menu.append_item(_item(_("Zoom Out"), "win.zoom-out"))
    zoom_menu.append_item(_item(_("Zoom Reset"), "win.zoom-reset"))
    _append_sections(
        view_menu,
        _section(
            _item(_("Toggle Sidebar"), "app.toggle-sidebar"),
            _item(_("Fullscreen"), "app.toggle-fullscreen"),
        ),
        _section(
            _item(_("Explode Tabs into Windows"), "win.explode-tabs"),
            _item(_("Gather Windows into Tabs"), "win.gather-windows"),
        ),
        _section(_submenu(_("Zoom"), zoom_menu)),
    )
    menu.append_item(_submenu(_("_View"), view_menu))

    # Connection menu
    conn_menu = Gio.Menu()
    _append_sections(
        conn_menu,
        _section(
            _item(_("Connect"), "win.connect"),
            _item(_("Edit…"), "win.edit"),
            _item(_("Duplicate"), "win.duplicate"),
            _item(_("Rename"), "win.rename"),
            _item(_("Delete"), "win.delete"),
        ),
    )
    menu.append_item(_submenu(_("_Connection"), conn_menu))

    # Terminal menu
    term_menu = Gio.Menu()
    _append_sections(
        term_menu,
        _section(
            _item(_("Split Right"), "win.split-right"),
            _item(_("Split Down"), "win.split-down"),
            _item(_("Close Pane"), "win.close-pane"),
            _item(_("Focus Next Pane"), "win.focus-next-pane"),
            _item(_("Focus Previous Pane"), "win.focus-prev-pane"),
            _item(_("Equalize Panes"), "win.equalize-panes"),
        ),
        _section(
            _item(_("Terminal Search…"), "win.terminal-search"),
            _item(_("Clear"), "win.clear"),
            _item(_("Reset"), "win.reset"),
        ),
    )
    menu.append_item(_submenu(_("_Terminal"), term_menu))

    # Tools menu
    tools_items = [
        _item(_("Command Palette"), "win.command-palette"),
        _item(_("Power Cluster Controller…"), "app.pcc"),
        # Always present: this is the ONLY entry point to ClusterEditor, where
        # clusters are created. The "Clusters" submenu below is gated on there
        # already being clusters, so without this item a user with zero clusters
        # had no way to make the first one (chicken-and-egg).
        _item(_("Edit Clusters…"), "app.edit-clusters"),
        _item(_("Pipe Output…"), "app.pipe"),
        _item(_("Session Recordings…"), "app.recordings"),
    ]
    if macros:
        macro_menu = Gio.Menu()
        for macro_id, macro_name in macros:
            macro_menu.append_item(_item(macro_name, "app.macro", parameter=macro_id))
        tools_items.append(_submenu(_("Macros"), macro_menu))
    if clusters:
        cluster_menu = Gio.Menu()
        for cluster_id, cluster_name in clusters:
            cluster_menu.append_item(_item(cluster_name, "app.open-cluster", parameter=cluster_id))
        tools_items.append(_submenu(_("Clusters"), cluster_menu))
    tools_menu = Gio.Menu()
    _append_sections(tools_menu, _section(*tools_items))
    menu.append_item(_submenu(_("_Tools"), tools_menu))

    # Help menu
    help_menu = Gio.Menu()
    _append_sections(
        help_menu,
        _section(
            _item(_("Keyboard Shortcuts"), "app.shortcuts"),
            _item(_("Dependencies / Diagnostics"), "app.diagnostics"),
            _item(_("About PAC Manager"), "app.about"),
        ),
    )
    menu.append_item(_submenu(_("_Help"), help_menu))

    return menu


def build_menubar(
    *,
    macros: list[tuple[str, str]] | None = None,
    clusters: list[tuple[str, str]] | None = None,
    recent: list[tuple[str, str]] | None = None,
) -> Gtk.PopoverMenuBar:
    """Build the traditional menubar widget per plan §7.2.

    Returns a ``Gtk.PopoverMenuBar`` with sections:
    File | Edit | View | Connection | Terminal | Tools | Help
    """
    model = build_menubar_model(macros=macros, clusters=clusters, recent=recent)
    return Gtk.PopoverMenuBar.new_from_model(model)


def build_tree_context_menu(
    *,
    is_group: bool,
    is_connection: bool,
    multi_select: bool,
    is_favourite: bool = False,
) -> Gio.Menu:
    """Build the right-click context menu for the connection tree.

    The right-click handler selects the row under the cursor before the menu
    opens, so these actions operate on the current selection and need no
    target value (a parameterized action cannot be activated without one —
    GLib asserts and drops the activation).

    Args:
        is_group: Whether the (single) selection is a group.
        is_connection: Whether the (single) selection is a connection.
        multi_select: Whether multiple items are selected.
        is_favourite: Whether the selected connection is pinned.
    """
    menu = Gio.Menu()

    if not multi_select:
        # Single selection actions
        if is_connection:
            menu.append_item(_item(_("Connect"), "win.connect"))
            menu.append_item(
                _item(
                    _("Remove from Favourites") if is_favourite else _("Add to Favourites"),
                    "win.toggle-favourite",
                )
            )
        if is_group:
            # A group has no single "Connect"; opening it means opening all
            # of its members, which is exactly what Connect All does.
            menu.append_item(_item(_("Connect All"), "win.connect-all"))
        menu.append_item(_item(_("Edit…"), "win.edit"))
        # Expect rules belong to a connection, not to a group: on a group this
        # item did nothing at all (the handler needs a Connection), so it must
        # not be offered.
        if is_connection:
            menu.append_item(_item(_("Edit Expect Rules…"), "win.edit-expect"))
        menu.append_item(_item(_("Duplicate"), "win.duplicate"))
        menu.append_item(_item(_("Rename"), "win.rename"))
        menu.append_item(_item(_("Delete"), "win.delete"))
        if is_group:
            menu.append_item(_item(_("Export Group…"), "win.export-group"))
        else:
            menu.append_item(_item(_("Assign to Cluster…"), "win.assign-cluster"))
            menu.append_item(_item(_("Export…"), "win.export"))
            menu.append_item(_item(_("Copy ID"), "win.copy-id"))
    else:
        # Multi-select actions: the open/assign ones first, the destructive
        # one last.
        menu.append_item(_item(_("Connect All"), "win.connect-all"))
        menu.append_item(_item(_("Open in Cluster…"), "win.open-in-cluster"))
        menu.append_item(_item(_("Assign to Cluster…"), "win.assign-cluster-multi"))
        menu.append_item(_item(_("Delete Selected"), "win.delete-selected"))

    return menu


def build_tab_context_menu(
    tab_index: int,
    tab_count: int,
    *,
    is_primary: bool = True,
    is_detached: bool = False,
    can_gather: bool = True,
) -> Gio.Menu:
    """Build the right-click context menu for a tab.

    Args:
        tab_index: Position of the clicked tab (the menu targets the
            selected tab, so this is informational).
        tab_count: Number of tabs in the window; multi-tab actions are only
            offered when there is more than one.
        is_primary: False outside the main window (secondary/detached), where
            "Move to Main PAC Window" is meaningful.
        is_detached: True in a detached window — it already *is* the tab's own
            window, so "Move to New Window" and "Explode Tabs into Windows"
            would be pointless.
        can_gather: False when no exploded window exists to gather; hides
            "Gather Windows into Tabs" rather than offering a dead action.
    """
    menu = Gio.Menu()
    menu.append_item(_item(_("Rename Tab…"), "win.rename-tab"))
    menu.append_item(_item(_("Duplicate Tab"), "win.duplicate-tab"))
    if not is_detached:
        menu.append_item(_item(_("Move to New Window"), "win.move-to-new-window"))
    if not is_primary:
        menu.append_item(_item(_("Move to Main PAC Window"), "win.move-to-main-window"))
    if not is_detached and tab_count > 1:
        menu.append_item(_item(_("Explode Tabs into Windows"), "win.explode-tabs"))
    if can_gather:
        menu.append_item(_item(_("Gather Windows into Tabs"), "win.gather-windows"))
    menu.append_item(_item(_("Save Session Log…"), "win.save-session-log"))
    menu.append_item(_item(_("Close Tab"), "win.close-tab"))
    if tab_count > 1:
        menu.append_item(_item(_("Close Other Tabs"), "win.close-other-tabs"))
        menu.append_item(_item(_("Close Tabs to the Right"), "win.close-tabs-right"))
    return menu


def build_tree_background_menu() -> Gio.Menu:
    """Build the context menu for empty space in the connection tree.

    Right-clicking below the rows (or on a collapsed tree) used to either do
    nothing or pop the menu of whatever happened to be selected earlier. These
    are the tree's own actions, so a right-click always does something.
    """
    menu = Gio.Menu()
    menu.append_item(_item(_("New Connection…"), "app.new-connection"))
    menu.append_item(_item(_("New Group…"), "app.new-group"))
    menu.append_item(_item(_("Quick Connect…"), "app.quick-connect"))
    menu.append_section(None, _section(_item(_("Import…"), "app.import")))
    return menu


def build_terminal_context_menu(
    *,
    show_move_to_new: bool = True,
    show_move_to_main: bool = False,
    show_close_pane: bool = True,
) -> Gio.Menu:
    """Build the right-click context menu for a terminal.

    Every item maps to an existing **window** action (``ActionScope.WIN`` in
    :mod:`pac_manager.ui.actions`), so the menu reuses the same handlers — and
    accelerators — as the Terminal menubar submenu and the keyboard shortcuts.
    Those actions resolve the *focused* terminal, so the caller must focus the
    right-clicked terminal before popping this up (see
    :meth:`TerminalWidget._on_right_click`).

    Only actions that make sense in the current window/pane are offered:

    Args:
        show_move_to_new: offer "Move to New Window". False inside a detached
            window, which already is the tab's own window.
        show_move_to_main: offer "Move to Main PAC Window" as well. True
            outside the main window (detached/secondary), where moving the tab
            back is meaningful; the main window passes False.
        show_close_pane: offer "Close Pane". False when the tab has only one
            pane (closing it is a no-op).

    Was ``build_pane_context_menu`` (pane actions only, and never wired up);
    replaced by this full menu when the terminal right-click was implemented.
    """
    menu = Gio.Menu()
    pane_items = [
        _item(_("Split Right"), "win.split-right"),
        _item(_("Split Down"), "win.split-down"),
    ]
    if show_close_pane:
        pane_items.append(_item(_("Close Pane"), "win.close-pane"))
    window_items: list[Gio.MenuItem] = []
    if show_move_to_new:
        window_items.append(_item(_("Move to New Window"), "win.move-to-new-window"))
    if show_move_to_main:
        window_items.append(_item(_("Move to Main PAC Window"), "win.move-to-main-window"))
    sections = [
        _section(
            _item(_("Copy"), "win.copy"),
            _item(_("Paste"), "win.paste"),
        ),
        # Assign this open session's connection to a cluster (P5 follow-up).
        # The label reuses the tree menu's existing "Assign to Cluster…" msgid;
        # the action resolves the focused terminal's session, not the selection.
        _section(_item(_("Assign to Cluster…"), "win.assign-session-cluster")),
        _section(_item(_("Terminal Search…"), "win.terminal-search")),
        _section(
            _item(_("Zoom In"), "win.zoom-in"),
            _item(_("Zoom Out"), "win.zoom-out"),
            _item(_("Zoom Reset"), "win.zoom-reset"),
        ),
        _section(
            _item(_("Clear"), "win.clear"),
            _item(_("Reset"), "win.reset"),
        ),
        _section(*pane_items),
    ]
    if window_items:
        sections.append(_section(*window_items))
    _append_sections(menu, *sections)
    return menu


# Import GLib here
