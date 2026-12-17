"""Menu models for the application (P2-02).

Builds ``Gio.Menu`` models for the app menu (hamburger), menubar
(``Gtk.PopoverMenuBar``), and context menus. All items reference actions
registered by :mod:`pac_manager.ui.actions`.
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


def build_app_menu(
    *,
    macros: list[tuple[str, str]] | None = None,
    clusters: list[tuple[str, str]] | None = None,
    recent: list[tuple[str, str]] | None = None,
) -> Gio.Menu:
    """Build the application (hamburger) menu per plan §7.2.

    Args:
        macros: List of (macro_id, macro_name) for dynamic macro submenu.
        clusters: List of (cluster_id, cluster_name) for dynamic cluster submenu.
        recent: List of (connection_id, connection_name) for recent connections.

    Returns:
        A ``Gio.Menu`` suitable for ``Application.set_app_menu``.
    """
    # File section
    file_section = _section(
        _item(_("New Connection…"), "app.new-connection"),
        _item(_("New Group…"), "app.new-group"),
        _item(_("New Local Shell"), "app.new-local-shell"),
        _item(_("Quick Connect…"), "app.quick-connect"),
    )

    # Recent connections section
    recent_section = _section()
    if recent:
        for conn_id, conn_name in recent:
            recent_section.append_item(_item(conn_name, "app.open-recent", parameter=conn_id))
        recent_section.append_item(_item(_("Clear Recent"), "app.clear-recent"))
    else:
        # A plain, insensitive item: there is no "app.no-recent" action.
        recent_section.append_item(Gio.MenuItem.new(_("No recent connections"), None))

    # Import/Export section
    io_section = _section(
        _item(_("Import…"), "app.import"),
        _item(_("Import PAC Export…"), "app.import-pac-export"),
        _item(_("Export…"), "app.export"),
    )

    # Tools section
    tools_items = [
        _item(_("Command Palette"), "win.command-palette"),
        _item(_("Power Cluster Controller…"), "app.pcc"),
        _item(_("Pipe Output…"), "app.pipe"),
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
    tools_section = _section(*tools_items)

    # Settings section
    settings_section = _section(
        _item(_("Preferences"), "app.preferences"),
        _item(_("Keyboard Shortcuts"), "app.shortcuts"),
        _item(_("Dependencies / Diagnostics"), "app.diagnostics"),
    )

    # Help section
    help_section = _section(
        _item(_("About PAC Manager"), "app.about"),
        _item(_("Quit"), "app.quit"),
    )

    menu = Gio.Menu()
    _append_sections(
        menu,
        file_section,
        recent_section,
        io_section,
        tools_section,
        settings_section,
        help_section,
    )
    return menu


def build_menubar_model(
    *,
    macros: list[tuple[str, str]] | None = None,
    clusters: list[tuple[str, str]] | None = None,
) -> Gio.Menu:
    """Build the menubar model per plan §7.2.

    Returns a ``Gio.Menu`` with submenus:
    File | Edit | View | Connection | Terminal | Tools | Help
    """
    # Build a single menu with submenus for each top-level menu
    menu = Gio.Menu()

    # File menu
    file_menu = Gio.Menu()
    file_menu.append_item(_item(_("New Connection…"), "app.new-connection"))
    file_menu.append_item(_item(_("New Group…"), "app.new-group"))
    file_menu.append_item(_item(_("New Local Shell"), "app.new-local-shell"))
    file_menu.append_item(_item(_("Quick Connect…"), "app.quick-connect"))
    file_menu.append_item(_item(_("Import…"), "app.import"))
    file_menu.append_item(_item(_("Import PAC Export…"), "app.import-pac-export"))
    file_menu.append_item(_item(_("Export…"), "app.export"))
    file_menu.append_item(_item(_("Quit"), "app.quit"))
    menu.append_item(_submenu(_("_File"), file_menu))

    # Edit menu
    edit_menu = Gio.Menu()
    edit_menu.append_item(_item(_("Copy"), "win.copy"))
    edit_menu.append_item(_item(_("Paste"), "win.paste"))
    edit_menu.append_item(_item(_("Search Connections…"), "win.search"))
    menu.append_item(_submenu(_("_Edit"), edit_menu))

    # View menu
    view_menu = Gio.Menu()
    view_menu.append_item(_item(_("Toggle Sidebar"), "app.toggle-sidebar"))
    view_menu.append_item(_item(_("Fullscreen"), "app.toggle-fullscreen"))
    # Zoom submenu
    zoom_menu = Gio.Menu()
    zoom_menu.append_item(_item(_("Zoom In"), "win.zoom-in"))
    zoom_menu.append_item(_item(_("Zoom Out"), "win.zoom-out"))
    zoom_menu.append_item(_item(_("Zoom Reset"), "win.zoom-reset"))
    view_menu.append_item(_submenu(_("Zoom"), zoom_menu))
    menu.append_item(_submenu(_("_View"), view_menu))

    # Connection menu
    conn_menu = Gio.Menu()
    conn_menu.append_item(_item(_("Connect"), "win.connect"))
    conn_menu.append_item(_item(_("Edit…"), "win.edit"))
    conn_menu.append_item(_item(_("Duplicate"), "win.duplicate"))
    conn_menu.append_item(_item(_("Delete"), "win.delete"))
    conn_menu.append_item(_item(_("Rename"), "win.rename"))
    menu.append_item(_submenu(_("_Connection"), conn_menu))

    # Terminal menu
    term_menu = Gio.Menu()
    term_menu.append_item(_item(_("Split Right"), "win.split-right"))
    term_menu.append_item(_item(_("Split Down"), "win.split-down"))
    term_menu.append_item(_item(_("Close Pane"), "win.close-pane"))
    term_menu.append_item(_item(_("Focus Next Pane"), "win.focus-next-pane"))
    term_menu.append_item(_item(_("Focus Previous Pane"), "win.focus-prev-pane"))
    term_menu.append_item(_item(_("Equalize Panes"), "win.equalize-panes"))
    term_menu.append_item(_item(_("Terminal Search…"), "win.terminal-search"))
    term_menu.append_item(_item(_("Clear"), "win.clear"))
    term_menu.append_item(_item(_("Reset"), "win.reset"))
    menu.append_item(_submenu(_("_Terminal"), term_menu))

    # Tools menu
    tools_menu = Gio.Menu()
    tools_menu.append_item(_item(_("Command Palette"), "win.command-palette"))
    tools_menu.append_item(_item(_("Power Cluster Controller…"), "app.pcc"))
    tools_menu.append_item(_item(_("Pipe Output…"), "app.pipe"))
    if macros:
        macro_menu = Gio.Menu()
        for macro_id, macro_name in macros:
            macro_menu.append_item(_item(macro_name, "app.macro", parameter=macro_id))
        tools_menu.append_item(_submenu(_("Macros"), macro_menu))
    if clusters:
        cluster_menu = Gio.Menu()
        for cluster_id, cluster_name in clusters:
            cluster_menu.append_item(_item(cluster_name, "app.open-cluster", parameter=cluster_id))
        tools_menu.append_item(_submenu(_("Clusters"), cluster_menu))
    tools_menu.append_item(_item(_("Import…"), "app.import"))
    tools_menu.append_item(_item(_("Import PAC Export…"), "app.import-pac-export"))
    tools_menu.append_item(_item(_("Export…"), "app.export"))
    menu.append_item(_submenu(_("_Tools"), tools_menu))

    # Help menu
    help_menu = Gio.Menu()
    help_menu.append_item(_item(_("Keyboard Shortcuts"), "app.shortcuts"))
    help_menu.append_item(_item(_("Dependencies / Diagnostics"), "app.diagnostics"))
    help_menu.append_item(_item(_("About PAC Manager"), "app.about"))
    menu.append_item(_submenu(_("_Help"), help_menu))

    return menu


def build_menubar(
    *,
    macros: list[tuple[str, str]] | None = None,
    clusters: list[tuple[str, str]] | None = None,
) -> Gtk.PopoverMenuBar:
    """Build the traditional menubar widget per plan §7.2.

    Returns a ``Gtk.PopoverMenuBar`` with sections:
    File | Edit | View | Connection | Terminal | Tools | Help
    """
    model = build_menubar_model(macros=macros, clusters=clusters)
    return Gtk.PopoverMenuBar.new_from_model(model)


def build_tree_context_menu(
    *,
    is_group: bool,
    is_connection: bool,
    multi_select: bool,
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
    """
    menu = Gio.Menu()

    if not multi_select:
        # Single selection actions
        if is_connection:
            menu.append_item(_item(_("Connect"), "win.connect"))
        menu.append_item(_item(_("Edit…"), "win.edit"))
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
        # Multi-select actions
        menu.append_item(_item(_("Delete Selected"), "win.delete-selected"))
        menu.append_item(_item(_("Assign to Cluster…"), "win.assign-cluster-multi"))

    return menu


def build_tab_context_menu(tab_index: int, tab_count: int) -> Gio.Menu:
    """Build the right-click context menu for a tab."""
    menu = Gio.Menu()
    menu.append_item(_item(_("Rename Tab…"), "win.rename-tab"))
    menu.append_item(_item(_("Duplicate Tab"), "win.duplicate-tab"))
    menu.append_item(_item(_("Move to New Window"), "win.move-to-new-window"))
    menu.append_item(_item(_("Close Tab"), "win.close-tab"))
    if tab_count > 1:
        menu.append_item(_item(_("Close Other Tabs"), "win.close-other-tabs"))
        menu.append_item(_item(_("Close Tabs to the Right"), "win.close-tabs-right"))
    return menu


def build_pane_context_menu() -> Gio.Menu:
    """Build the right-click context menu for a terminal pane."""
    menu = Gio.Menu()
    menu.append_item(_item(_("Split Right"), "win.split-right"))
    menu.append_item(_item(_("Split Down"), "win.split-down"))
    menu.append_item(_item(_("Close Pane"), "win.close-pane"))
    menu.append_item(_item(_("Focus Next Pane"), "win.focus-next-pane"))
    menu.append_item(_item(_("Focus Previous Pane"), "win.focus-prev-pane"))
    menu.append_item(_item(_("Equalize Panes"), "win.equalize-panes"))
    return menu


# Import GLib here
