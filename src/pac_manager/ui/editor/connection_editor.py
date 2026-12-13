"""Connection editor dialog (P5-01).

Provides a dialog for creating and editing connection profiles with
General and Connection pages using Adw.PreferencesWindow.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.model import (  # noqa: E402
    AuthMethod,
    AuthSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    Variable,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


class ConnectionEditor(Adw.Dialog):  # type: ignore[misc]
    """Connection editor dialog for creating/editing connections."""

    def __init__(
        self,
        parent: Gtk.Window,
        config_store: ConfigStore,
        connection: Connection | None = None,
        group_id: str | None = None,
        on_save: Callable[[Connection], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_transient_for(parent)
        self.set_modal(True)
        self.set_title(_("Connection Editor"))
        self.set_default_size(600, 700)

        self._config_store = config_store
        self._original_connection = connection
        self._group_id = group_id or (connection.parent if connection else None)
        self._on_save_callback: Callable[[Connection], None] | None = on_save
        self._is_new = connection is None
        self._dirty = False
        # Temporary storage for passwords (stored in secret store, not in model)
        self._rdp_password: str | None = None
        self._vnc_password: str | None = None

        # Build the connection object being edited
        if connection:
            self._connection = Connection(
                id=connection.id,
                name=connection.name,
                parent=connection.parent,
                position=connection.position,
                description=connection.description,
                icon=connection.icon,
                color=connection.color,
                type=connection.type,
                host=connection.host,
                port=connection.port,
                user=connection.user,
                auth=AuthSettings(
                    method=connection.auth.method,
                    key_file=connection.auth.key_file,
                    key_passphrase_secret=connection.auth.key_passphrase_secret,
                    password_secret=connection.auth.password_secret,
                    keepass_entry=connection.auth.keepass_entry,
                    keepass_query=connection.auth.keepass_query,
                ),
                terminal=connection.terminal,
                expect=connection.expect,
                commands=connection.commands,
                proxy=connection.proxy,
                logging=connection.logging,
                wol=connection.wol,
                cluster_ids=list(connection.cluster_ids),
                options=ConnectionOptions(
                    extra_args=list(connection.options.extra_args),
                    env=dict(connection.options.env),
                    open_in=connection.options.open_in,
                    ask_before_close=connection.options.ask_before_close,
                    allow_local_commands=connection.options.allow_local_commands,
                    preflight_ping=connection.options.preflight_ping,
                    reconnect=connection.options.reconnect,
                ),
            )
        else:
            # New connection
            self._connection = Connection(
                id=uuid.uuid4().hex,
                name="",
                parent=self._group_id,
                type=ConnectionType.SSH,
            )

        self._build_ui()

    def _build_ui(self) -> None:
        """Build the dialog UI."""
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Title label
        if self._is_new:
            title_text = _("Create New Connection")
        else:
            title_text = _("Edit Connection: {name}").format(name=self._connection.name)
        title = Gtk.Label()
        title.set_markup(f"<b><big>{title_text}</big></b>")
        title.set_halign(Gtk.Align.START)
        content.append(title)

        # Notebook/pages
        self._prefs_window = Adw.PreferencesWindow()
        self._prefs_window.set_can_close(False)

        # General page
        self._build_general_page()

        # Connection page (type-specific)
        self._build_connection_page()

        # Add pages to window
        self._prefs_window.add(self._general_page)
        self._prefs_window.add(self._connection_page)

        # Terminal page
        self._build_terminal_page()
        self._prefs_window.add(self._terminal_page)

        # Variables page
        self._build_variables_page()
        self._prefs_window.add(self._variables_page)

        content.append(self._prefs_window)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: self.close())
        buttons.append(cancel_btn)

        self._save_btn = Gtk.Button(label=_("Save"))
        self._save_btn.add_css_class("suggested-action")
        self._save_btn.connect("clicked", self._on_save)
        buttons.append(self._save_btn)

        content.append(buttons)

        self.set_child(content)

        # Initialize form with connection data
        self._populate_form()

        # Watch for changes
        self._connect_signals()

    def _build_general_page(self) -> None:
        """Build the General page."""
        self._general_page = Adw.PreferencesPage()
        self._general_page.set_title(_("General"))
        self._general_page.set_icon_name("preferences-system-symbolic")

        # Name
        self._name_row = Adw.EntryRow()
        self._name_row.set_title(_("Name"))
        self._name_row.set_placeholder_text(_("e.g., Production Web Server"))
        self._general_page.add(self._name_row)

        # Parent group dropdown
        self._parent_combo = Adw.ComboRow()
        self._parent_combo.set_title(_("Parent Group"))
        self._parent_combo.set_subtitle(_("Select the parent group"))
        self._parent_model = Gtk.StringList()
        self._parent_model.append(_("Root"))
        self._parent_combo.set_model(self._parent_model)
        self._general_page.add(self._parent_combo)

        # Type
        self._type_combo = Adw.ComboRow()
        self._type_combo.set_title(_("Connection Type"))
        self._type_combo.set_subtitle(_("Select the connection type"))
        self._type_model = Gtk.StringList()
        for conn_type in ConnectionType:
            if conn_type == ConnectionType.COMMAND:
                self._type_model.append(_("Custom Command"))
            else:
                self._type_model.append(conn_type.value.upper())
        self._type_combo.set_model(self._type_model)
        self._type_combo.connect("notify::selected", self._on_type_changed)
        self._general_page.add(self._type_combo)

        # Icon
        self._icon_entry = Adw.EntryRow()
        self._icon_entry.set_title(_("Icon"))
        self._icon_entry.set_placeholder_text(_("e.g., server-symbolic, folder-symbolic"))
        self._general_page.add(self._icon_entry)

        # Color
        self._color_entry = Adw.EntryRow()
        self._color_entry.set_title(_("Color"))
        self._color_entry.set_placeholder_text(_("CSS color (e.g., #ff0000, red)"))
        self._general_page.add(self._color_entry)

        # Description
        self._description_entry = Adw.EntryRow()
        self._description_entry.set_title(_("Description"))
        self._description_entry.set_placeholder_text(_("Optional description"))
        self._general_page.add(self._description_entry)

    def _build_connection_page(self) -> None:
        """Build the Connection page with type-specific fields."""
        self._connection_page = Adw.PreferencesPage()
        self._connection_page.set_title(_("Connection"))
        self._connection_page.set_icon_name("network-server-symbolic")

        # Stack for type-specific fields
        self._conn_stack = Gtk.Stack()
        self._conn_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._connection_page.add(self._conn_stack)

        # SSH/Local/MOSH/Telnet fields
        self._build_ssh_fields()

        # RDP fields
        self._build_rdp_fields()

        # VNC fields
        self._build_vnc_fields()

        # Custom Command fields
        self._build_command_fields()

        # Set initial visible child
        self._update_stack_visibility()

    def _build_ssh_fields(self) -> None:
        """Build fields for SSH/Local/MOSH/Telnet connections."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        # Host
        self._host_entry = Adw.EntryRow()
        self._host_entry.set_title(_("Host"))
        self._host_entry.set_placeholder_text(_("e.g., example.com or 192.168.1.1"))
        box.append(self._host_entry)

        # Port
        self._port_entry = Adw.EntryRow()
        self._port_entry.set_title(_("Port"))
        self._port_entry.set_placeholder_text(_("22"))
        box.append(self._port_entry)

        # User
        self._user_entry = Adw.EntryRow()
        self._user_entry.set_title(_("User"))
        self._user_entry.set_placeholder_text(_("e.g., ubuntu"))
        box.append(self._user_entry)

        # Auth method
        self._auth_combo = Adw.ComboRow()
        self._auth_combo.set_title(_("Auth Method"))
        auth_model = Gtk.StringList()
        for auth in AuthMethod:
            auth_model.append(auth.value.capitalize())
        self._auth_combo.set_model(auth_model)
        box.append(self._auth_combo)

        # Key file (for key auth)
        self._key_file_entry = Adw.EntryRow()
        self._key_file_entry.set_title(_("Key File"))
        self._key_file_entry.set_placeholder_text(_("e.g., ~/.ssh/id_ed25519"))
        box.append(self._key_file_entry)

        self._conn_stack.add_titled(box, "ssh", "SSH")

    def _build_rdp_fields(self) -> None:
        """Build fields for RDP connections."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        # Host
        self._rdp_host_entry = Adw.EntryRow()
        self._rdp_host_entry.set_title(_("Host"))
        self._rdp_host_entry.set_placeholder_text(_("e.g., 192.168.1.100"))
        box.append(self._rdp_host_entry)

        # Port
        self._rdp_port_entry = Adw.EntryRow()
        self._rdp_port_entry.set_title(_("Port"))
        self._rdp_port_entry.set_placeholder_text(_("3389"))
        box.append(self._rdp_port_entry)

        # User
        self._rdp_user_entry = Adw.EntryRow()
        self._rdp_user_entry.set_title(_("User"))
        self._rdp_user_entry.set_placeholder_text(_("e.g., Administrator"))
        box.append(self._rdp_user_entry)

        # Password
        self._rdp_password_entry = Adw.PasswordEntryRow()
        self._rdp_password_entry.set_title(_("Password"))
        self._rdp_password_entry.set_placeholder_text(_("Enter password"))
        self._rdp_password_entry.set_show_peek_icon(True)
        box.append(self._rdp_password_entry)

        self._conn_stack.add_titled(box, "rdp", "RDP")

    def _build_vnc_fields(self) -> None:
        """Build fields for VNC connections."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        # Host
        self._vnc_host_entry = Adw.EntryRow()
        self._vnc_host_entry.set_title(_("Host"))
        self._vnc_host_entry.set_placeholder_text(_("e.g., 192.168.1.50"))
        box.append(self._vnc_host_entry)

        # Port
        self._vnc_port_entry = Adw.EntryRow()
        self._vnc_port_entry.set_title(_("Port"))
        self._vnc_port_entry.set_placeholder_text(_("5900"))
        box.append(self._vnc_port_entry)

        # Password
        self._vnc_password_entry = Adw.PasswordEntryRow()
        self._vnc_password_entry.set_title(_("Password (optional)"))
        self._vnc_password_entry.set_placeholder_text(_("Leave empty if no password"))
        self._vnc_password_entry.set_show_peek_icon(True)
        box.append(self._vnc_password_entry)

        self._conn_stack.add_titled(box, "vnc", "VNC")

    def _build_command_fields(self) -> None:
        """Build fields for Custom Command connections."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        # Command
        self._command_entry = Adw.EntryRow()
        self._command_entry.set_title(_("Command"))
        self._command_entry.set_placeholder_text(_("e.g., docker exec -it mycontainer /bin/bash"))
        box.append(self._command_entry)

        self._conn_stack.add_titled(box, "command", "Command")

    def _build_terminal_page(self) -> None:
        """Build the Terminal page with inherit toggle and overrides."""
        self._terminal_page = Adw.PreferencesPage()
        self._terminal_page.set_title(_("Terminal"))
        self._terminal_page.set_icon_name("utilities-terminal-symbolic")

        # Inherit toggle group
        inherit_group = Adw.PreferencesGroup()
        inherit_group.set_title(_("Terminal Appearance"))
        inherit_group.set_description(
            _("Configure terminal appearance. When inherit is enabled, global settings are used.")
        )

        # Inherit toggle
        self._terminal_inherit_switch = Adw.SwitchRow()
        self._terminal_inherit_switch.set_title(_("Inherit global terminal settings"))
        self._terminal_inherit_switch.set_subtitle(
            _("When enabled, uses global terminal settings; when disabled, uses overrides below")
        )
        self._terminal_inherit_switch.connect("notify::active", self._on_terminal_inherit_changed)
        inherit_group.add(self._terminal_inherit_switch)

        self._terminal_page.add(inherit_group)

        # Overrides group
        self._terminal_overrides_group = Adw.PreferencesGroup()
        self._terminal_overrides_group.set_title(_("Overrides"))
        self._terminal_overrides_group.set_description(
            _("These settings override global settings when inherit is disabled")
        )

        # Font
        self._terminal_font_entry = Adw.EntryRow()
        self._terminal_font_entry.set_title(_("Font"))
        self._terminal_font_entry.set_placeholder_text(_("e.g., Monospace 11"))
        self._terminal_font_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_font_entry)

        # Theme
        self._terminal_theme_combo = Adw.ComboRow()
        self._terminal_theme_combo.set_title(_("Theme"))
        theme_model = Gtk.StringList()
        themes = [
            "System",
            "Tango",
            "Solarized Light",
            "Solarized Dark",
            "Dracula",
            "Nord",
            "One Dark",
        ]
        for theme in themes:
            theme_model.append(theme)
        self._terminal_theme_combo.set_model(theme_model)
        self._terminal_theme_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_theme_combo)

        # Scrollback
        self._terminal_scrollback_entry = Adw.EntryRow()
        self._terminal_scrollback_entry.set_title(_("Scrollback"))
        self._terminal_scrollback_entry.set_placeholder_text(_("e.g., 10000"))
        self._terminal_scrollback_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_scrollback_entry)

        self._terminal_page.add(self._terminal_overrides_group)

    def _on_terminal_inherit_changed(self, _switch: Adw.SwitchRow, _param: Any) -> None:
        """Handle terminal inherit toggle change."""
        inherit = self._terminal_inherit_switch.get_active()
        self._terminal_overrides_group.set_sensitive(not inherit)
        self._mark_dirty()

    def _build_variables_page(self) -> None:
        """Build the Variables page with add/remove/reorder, secret toggle."""
        self._variables_page = Adw.PreferencesPage()
        self._variables_page.set_title(_("Variables"))
        self._variables_page.set_icon_name("preferences-system-symbolic")

        # Variables list group
        self._variables_group = Adw.PreferencesGroup()
        self._variables_group.set_title(_("Connection Variables"))

        # Add variable button
        self._add_var_btn = Gtk.Button(label=_("Add Variable"))
        self._add_var_btn.add_css_class("suggested-action")
        self._add_var_btn.connect("clicked", self._on_add_variable)
        self._variables_group.add(self._add_var_btn)

        # Variables list
        self._variables_list = Gtk.ListBox()
        self._variables_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._variables_group.add(self._variables_list)

        self._variables_page.add(self._variables_group)

        # Inherited variables group (read-only)
        self._inherited_vars_group = Adw.PreferencesGroup()
        self._inherited_vars_group.set_title(_("Inherited Variables"))
        self._inherited_vars_group.set_description(
            _("Variables inherited from parent groups (read-only)")
        )

        self._inherited_vars_list = Gtk.ListBox()
        self._inherited_vars_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._inherited_vars_group.add(self._inherited_vars_list)

        self._variables_page.add(self._inherited_vars_group)

    def _on_type_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Handle connection type change."""
        self._update_stack_visibility()
        self._mark_dirty()

    def _update_stack_visibility(self) -> None:
        """Update the stack visible child based on connection type."""
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)
        if selected < len(conn_types):
            conn_type = conn_types[selected]
            if conn_type in (
                ConnectionType.SSH,
                ConnectionType.LOCAL,
                ConnectionType.TELNET,
                ConnectionType.MOSH,
            ):
                page = "ssh"
            elif conn_type == ConnectionType.RDP:
                page = "rdp"
            elif conn_type == ConnectionType.VNC:
                page = "vnc"
            elif conn_type == ConnectionType.COMMAND:
                page = "command"
            else:
                page = "ssh"
            self._conn_stack.set_visible_child_name(page)

    def _connect_signals(self) -> None:
        """Connect form change signals for dirty tracking."""
        # Name
        self._name_row.connect("notify::text", lambda *_: self._mark_dirty())
        # Parent
        self._parent_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        # Type
        self._type_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        # Icon
        self._icon_entry.connect("notify::text", lambda *_: self._mark_dirty())
        # Color
        self._color_entry.connect("notify::text", lambda *_: self._mark_dirty())
        # Description
        self._description_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # SSH fields
        self._host_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._port_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._user_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._auth_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._key_file_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # RDP fields
        self._rdp_host_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._rdp_port_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._rdp_user_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._rdp_password_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # VNC fields
        self._vnc_host_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._vnc_port_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._vnc_password_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # Command fields
        self._command_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # Terminal fields
        self._terminal_inherit_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._terminal_font_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._terminal_theme_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._terminal_scrollback_entry.connect("notify::text", lambda *_: self._mark_dirty())

    def _mark_dirty(self) -> None:
        """Mark the form as dirty."""
        self._dirty = True
        self._save_btn.set_sensitive(True)

    def _populate_form(self) -> None:
        """Populate form with connection data."""
        conn = self._connection

        # General
        self._name_row.set_text(conn.name or "")

        # Parent groups - populate from config store
        self._populate_parent_groups()
        if conn.parent:
            # Find the parent in the model
            for _i in range(self._parent_model.get_n_items()):
                # We'd need to map group IDs to positions
                pass

        # Type
        type_idx = list(ConnectionType).index(conn.type) if conn.type in ConnectionType else 0
        self._type_combo.set_selected(type_idx)

        # Icon
        self._icon_entry.set_text(conn.icon or "")

        # Color
        self._color_entry.set_text(conn.color or "")

        # Description
        self._description_entry.set_text(conn.description or "")

        # Type-specific fields
        if conn.type in (
            ConnectionType.SSH,
            ConnectionType.LOCAL,
            ConnectionType.TELNET,
            ConnectionType.MOSH,
        ):
            self._host_entry.set_text(conn.host or "")
            self._port_entry.set_text(str(conn.port) if conn.port else "")
            self._user_entry.set_text(conn.user or "")
            self._auth_combo.set_selected(list(AuthMethod).index(conn.auth.method))
            self._key_file_entry.set_text(conn.auth.key_file or "")

        elif conn.type == ConnectionType.RDP:
            self._rdp_host_entry.set_text(conn.host or "")
            self._rdp_port_entry.set_text(str(conn.port) if conn.port else "")
            self._rdp_user_entry.set_text(conn.user or "")
            # Password is stored in secret store, not in model
            self._rdp_password = None  # Would be loaded from secret store in real implementation
            self._rdp_password_entry.set_text("")

        elif conn.type == ConnectionType.VNC:
            self._vnc_host_entry.set_text(conn.host or "")
            self._vnc_port_entry.set_text(str(conn.port) if conn.port else "")
            self._vnc_password = None  # Would be loaded from secret store in real implementation
            self._vnc_password_entry.set_text("")

        elif conn.type == ConnectionType.COMMAND:
            if conn.options.extra_args:
                self._command_entry.set_text(" ".join(conn.options.extra_args))
            elif conn.host:
                self._command_entry.set_text(conn.host)

        # Update stack visibility
        self._update_stack_visibility()

        # Terminal page
        self._terminal_inherit_switch.set_active(conn.terminal.inherit)
        self._terminal_font_entry.set_text(conn.terminal.font or "")
        self._terminal_theme_combo.set_selected(0)  # Default to first theme
        scrollback = conn.terminal.scrollback
        self._terminal_scrollback_entry.set_text(str(scrollback) if scrollback else "")
        self._terminal_overrides_group.set_sensitive(not conn.terminal.inherit)

        # Variables
        self._populate_variables()

    def _populate_variables(self) -> None:
        """Populate variables list from connection and inherited variables."""
        # Clear existing
        for child in self._variables_list.get_children():
            self._variables_list.remove(child)
        for child in self._inherited_vars_list.get_children():
            self._inherited_vars_list.remove(child)

        # Connection variables
        for var in self._connection.variables:
            self._add_variable_row(var, editable=True)

        # Inherited variables (read-only)
        if self._config_store and self._connection.parent:
            inherited_vars = self._get_inherited_variables(self._connection.parent)
            for var in inherited_vars:
                self._add_inherited_variable_row(var)

    def _get_inherited_variables(self, group_id: str) -> list[Variable]:
        """Get inherited variables from parent groups."""
        inherited: list[Variable] = []
        current_id: str | None = group_id
        while current_id:
            entity = self._config_store.tree.get(current_id)
            if entity and entity.kind == "group":
                for var in entity.variables:  # type: Variable
                    inherited.append(var)
                current_id = entity.parent
            else:
                break
        return inherited

    def _add_variable_row(self, var: Variable, editable: bool = True) -> None:
        """Add a variable row to the variables list."""
        row = Adw.ActionRow()
        row.set_title(var.name)
        if var.secret:
            row.set_subtitle(_("Secret (stored in secret store)"))
        else:
            row.set_subtitle(var.value or "")

        if editable:
            # Secret toggle
            secret_switch = Gtk.Switch()
            secret_switch.set_active(var.secret)
            secret_switch.connect("notify::active", self._on_variable_secret_toggled, var)
            row.add_suffix(secret_switch)

            # Edit button
            edit_btn = Gtk.Button(icon_name="edit-symbolic")
            edit_btn.connect("clicked", self._on_edit_variable, var)
            row.add_suffix(edit_btn)

            # Remove button
            remove_btn = Gtk.Button(icon_name="list-remove-symbolic")
            remove_btn.add_css_class("destructive-action")
            remove_btn.connect("clicked", self._on_remove_variable, var)
            row.add_suffix(remove_btn)
        else:
            row.add_css_class("dim-label")

        row.set_activatable(False)
        self._variables_list.append(row)

    def _add_inherited_variable_row(self, var: Variable) -> None:
        """Add an inherited (read-only) variable row."""
        row = Adw.ActionRow()
        row.set_title(var.name)
        if var.secret:
            row.set_subtitle(_("Secret (inherited)"))
        else:
            row.set_subtitle(f"{var.value} (inherited)")
        row.add_css_class("dim-label")
        row.set_activatable(False)
        self._inherited_vars_list.append(row)

    def _on_add_variable(self, _button: Gtk.Button) -> None:
        """Add a new variable."""
        dialog = Adw.EntryDialog.new(
            self,
            _("Add Variable"),
            _("Enter variable name:"),
            "",
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("ok", _("OK"))
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")

        def on_response(dialog: Adw.EntryDialog, response: str) -> None:
            if response == "ok":
                name = dialog.get_text().strip()
                if name:
                    # Check for duplicates
                    for var in self._connection.variables:
                        if var.name == name:
                            self._show_error(_("Variable '{}' already exists").format(name))
                            return
                    # Check inherited
                    if self._connection.parent:
                        inherited = self._get_inherited_variables(self._connection.parent)
                    else:
                        inherited = []
                    for var in inherited:
                        if var.name == name:
                            self._show_error(
                                _("Variable '{}' is inherited from parent group").format(name)
                            )
                            return
                    # Add new variable
                    new_var = Variable(name=name, value="", secret=False)
                    self._connection.variables.append(new_var)
                    self._add_variable_row(new_var)
                    self._mark_dirty()
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _on_edit_variable(self, _button: Gtk.Button, var: Variable) -> None:
        """Edit an existing variable."""
        dialog = Adw.EntryDialog.new(
            self,
            _("Edit Variable"),
            _("Enter new value for '{}':").format(var.name),
            var.value,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("ok", _("OK"))
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")

        def on_response(dialog: Adw.EntryDialog, response: str) -> None:
            if response == "ok":
                value = dialog.get_text().strip()
                var.value = value
                self._refresh_variables_list()
                self._mark_dirty()
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _on_remove_variable(self, _button: Gtk.Button, var: Variable) -> None:
        """Remove a variable."""
        dialog = Adw.AlertDialog.new(
            _("Remove Variable"),
            _("Are you sure you want to remove variable '{}'?").format(var.name),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._connection.variables = [v for v in self._connection.variables if v != var]
                self._refresh_variables_list()
                self._mark_dirty()
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_variable_secret_toggled(self, switch: Gtk.Switch, var: Variable) -> None:
        """Toggle secret status of a variable."""
        var.secret = switch.get_active()
        self._refresh_variables_list()
        self._mark_dirty()

    def _refresh_variables_list(self) -> None:
        """Refresh the variables list display."""
        self._populate_variables()

    def _populate_parent_groups(self) -> None:
        """Populate parent group dropdown from config store."""
        if not self._config_store:
            return

        self._parent_model.remove_all()
        self._parent_model.append(_("Root"))

        # Get all groups
        groups = [e for e in self._config_store.tree if e.kind == "group"]

        for group in groups:
            self._parent_model.append(group.name)
            # Store group ID in a parallel array or use a custom model
            # For simplicity, we'll store the group ID as the item data
            # In a real implementation, we'd use a GObject list model

    def _on_save(self, _button: Gtk.Button) -> None:
        """Handle save button click."""
        if not self._validate_form():
            return

        self._collect_form_data()

        if self._on_save_callback:
            self._on_save_callback(self._connection)

        self.close()

    def _validate_form(self) -> bool:
        """Validate form data."""
        # Name required
        name = self._name_row.get_text().strip()
        if not name:
            self._show_error(_("Name is required"))
            return False

        # Type-specific validation
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)
        if selected < len(conn_types):
            conn_type = conn_types[selected]

            if conn_type in (
                ConnectionType.SSH,
                ConnectionType.LOCAL,
                ConnectionType.TELNET,
                ConnectionType.MOSH,
            ):
                host = self._host_entry.get_text().strip()
                if not host:
                    self._show_error(_("Host is required for this connection type"))
                    return False

                port_text = self._port_entry.get_text().strip()
                if port_text:
                    try:
                        port = int(port_text)
                        if not (1 <= port <= 65535):
                            self._show_error(_("Port must be between 1 and 65535"))
                            return False
                    except ValueError:
                        self._show_error(_("Port must be a number"))
                        return False

            elif conn_type == ConnectionType.RDP:
                host = self._rdp_host_entry.get_text().strip()
                if not host:
                    self._show_error(_("Host is required for RDP"))
                    return False

                port_text = self._rdp_port_entry.get_text().strip()
                if port_text:
                    try:
                        port = int(port_text)
                        if not (1 <= port <= 65535):
                            self._show_error(_("Port must be between 1 and 65535"))
                            return False
                    except ValueError:
                        self._show_error(_("Port must be a number"))
                        return False

            elif conn_type == ConnectionType.VNC:
                host = self._vnc_host_entry.get_text().strip()
                if not host:
                    self._show_error(_("Host is required for VNC"))
                    return False

                port_text = self._vnc_port_entry.get_text().strip()
                if port_text:
                    try:
                        port = int(port_text)
                        if not (1 <= port <= 65535):
                            self._show_error(_("Port must be between 1 and 65535"))
                            return False
                    except ValueError:
                        self._show_error(_("Port must be a number"))
                        return False

            elif conn_type == ConnectionType.COMMAND:
                command = self._command_entry.get_text().strip()
                if not command:
                    self._show_error(_("Command is required"))
                    return False

        return True

    def _collect_form_data(self) -> None:
        """Collect form data into connection object."""
        conn = self._connection

        # General
        conn.name = self._name_row.get_text().strip()

        # Parent - simplified for now
        # In a full implementation, we'd map the selected group name to its ID

        # Type
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)
        if selected < len(conn_types):
            conn.type = conn_types[selected]

        # Icon
        icon_text = self._icon_entry.get_text().strip()
        conn.icon = icon_text if icon_text else None

        # Color
        color_text = self._color_entry.get_text().strip()
        conn.color = color_text if color_text else None

        # Description
        conn.description = self._description_entry.get_text().strip()

        # Type-specific fields
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)
        if selected < len(conn_types):
            conn_type = conn_types[selected]

            if conn_type in (
                ConnectionType.SSH,
                ConnectionType.LOCAL,
                ConnectionType.TELNET,
                ConnectionType.MOSH,
            ):
                conn.host = self._host_entry.get_text().strip()
                port_text = self._port_entry.get_text().strip()
                conn.port = int(port_text) if port_text else None
                conn.user = self._user_entry.get_text().strip() or None
                conn.auth.method = list(AuthMethod)[self._auth_combo.get_selected()]
                key_file = self._key_file_entry.get_text().strip()
                conn.auth.key_file = key_file if key_file else None

            elif conn_type == ConnectionType.RDP:
                conn.host = self._rdp_host_entry.get_text().strip()
                port_text = self._rdp_port_entry.get_text().strip()
                conn.port = int(port_text) if port_text else None
                conn.user = self._rdp_user_entry.get_text().strip() or None
                # Password is stored in secret store; mark as secret
                self._rdp_password = self._rdp_password_entry.get_text()
                conn.auth.password_secret = True

            elif conn_type == ConnectionType.VNC:
                conn.host = self._vnc_host_entry.get_text().strip()
                port_text = self._vnc_port_entry.get_text().strip()
                conn.port = int(port_text) if port_text else None
                # Password is stored in secret store
                self._vnc_password = self._vnc_password_entry.get_text()
                conn.auth.password_secret = True

            elif conn_type == ConnectionType.COMMAND:
                command = self._command_entry.get_text().strip()
                # Split command into args
                import shlex

                try:
                    args = shlex.split(command, posix=True)
                    conn.options.extra_args = args
                except ValueError:
                    conn.options.extra_args = [command]
                conn.host = command

        # Terminal
        conn.terminal.inherit = self._terminal_inherit_switch.get_active()
        conn.terminal.font = self._terminal_font_entry.get_text().strip() or None
        conn.terminal.theme = self._terminal_theme_combo.get_selected()
        scrollback_text = self._terminal_scrollback_entry.get_text().strip()
        conn.terminal.scrollback = int(scrollback_text) if scrollback_text else None

        # Variables - already stored in self._connection.variables
        # No additional collection needed

    def _show_error(self, message: str) -> None:
        """Show error dialog."""
        dialog = Adw.AlertDialog.new(_("Validation Error"), message)
        dialog.add_response("ok", _("OK"))
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.present(self)

    def get_connection(self) -> Connection:
        """Return the edited connection."""
        return self._connection


def show_connection_editor(
    parent: Gtk.Window,
    config_store: ConfigStore,
    connection: Connection | None = None,
    group_id: str | None = None,
    on_save: Callable[[Connection], None] | None = None,
) -> None:
    """Show the connection editor dialog."""
    dialog = ConnectionEditor(parent, config_store, connection, group_id, on_save)
    dialog.present()
