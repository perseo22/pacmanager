"""Connection editor window (P5-01, restructured under P5-11).

Provides a window for creating and editing connection profiles. Sections
are ``Adw.PreferencesPage``s navigated with a ``Gtk.StackSidebar`` +
``Gtk.Stack`` inside a plain ``Adw.Window`` (libadwaita dialogs are
fixed-size and not resizable; an independent window is preferred for the
editor per D7).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from gettext import gettext as _
from typing import TYPE_CHECKING, Any

import gi

from pac_manager.secrets import SecretService

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.errors import ValidationError  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    AuthMethod,
    AuthSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    ExpectRule,
    ExpectSettings,
    ForwardKind,
    NetworkSettings,
    OpenIn,
    PortForward,
    ProxyType,
    Variable,
)
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_WIDTH,
    TALL_CONTENT_WINDOW_HEIGHT,
    EntryDialog,
    alert_dialog,
    clear_row_error,
    close_on_escape,
    present_dialog,
    show_row_error,
    wrap_with_headerbar,
)
from pac_manager.ui.master_password import ensure_for_save  # noqa: E402
from pac_manager.ui.regex_tester import show_regex_tester  # noqa: E402
from pac_manager.ui.variable_insert import TokenSection, sections_for_connection  # noqa: E402
from pac_manager.ui.widgets import (  # noqa: E402
    clear_string_list,
    iter_children,
    set_placeholder,
)
from pac_manager.ui.widgets.icon_color_picker import (  # noqa: E402
    attach_color_picker,
    attach_icon_picker,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)

#: Maximum port forwards per connection (mirrors the model's cap).
MAX_PORT_FORWARDS = 16


def _port_field(entry: Gtk.Entry, index: int, field: str) -> int:
    """Read a port entry; empty means "not set", garbage is an error.

    Reporting the row index matters once a connection has several forwards —
    "port must be a number" without it is useless.
    """
    text = entry.get_text().strip()
    if not text:
        return 0
    try:
        return int(text)
    except ValueError:
        raise ValidationError(
            f"forwards[{index}].{field}",
            "type",
            f"port forward {index + 1}: {field} must be a number",
        ) from None


class ConnectionEditor(Adw.Window):  # type: ignore[misc]
    """Connection editor window for creating/editing connections.

    A regular (resizable) ``Adw.Window`` rather than an ``Adw.Dialog``:
    libadwaita dialogs are fixed-size by design and users could not resize
    the editor ("sometimes I can't resize, and that's weird"). It is shown
    modal and transient-for the parent window by ``show_connection_editor``.
    """

    def __init__(
        self,
        parent: Gtk.Window,
        config_store: ConfigStore,
        connection: Connection | None = None,
        group_id: str | None = None,
        on_save: Callable[[Connection], None] | None = None,
        secret_service: SecretService | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, TALL_CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Connection Editor"))
        # True while _populate_form() fills the widgets: change handlers
        # wired during page building (e.g. the terminal-inherit switch) fire
        # notify signals on set_* and would otherwise make a freshly opened
        # editor dirty, prompting "discard changes?" on close (X or Escape).
        self._populating = False
        # A Gtk.Window has close-request (the titlebar X / wm close fire it);
        # the Adw.Dialog this replaced did not, so the dirty check that used
        # to live only on the Cancel button must also run here.
        self.connect("close-request", self._on_close_request)

        self._config_store = config_store
        self._original_connection = connection
        self._group_id = group_id or (connection.parent if connection else None)
        self._on_save_callback: Callable[[Connection], None] | None = on_save
        self._is_new = connection is None
        self._dirty = False
        self._secret_service = secret_service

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
                # P4-11: copied, not shared — _collect_forwards() builds new
                # PortForward objects, so the saved profile is never mutated
                # while the editor is open.
                forwards=list(connection.forwards),
                logging=connection.logging,
                wol=connection.wol,
                # _collect_form_data replaces this wholesale, so a reference
                # copy is safe (the original profile is never mutated).
                network=connection.network,
                cluster_ids=list(connection.cluster_ids),
                variables=list(connection.variables),
                options=ConnectionOptions(
                    extra_args=list(connection.options.extra_args),
                    env=dict(connection.options.env),
                    open_in=connection.options.open_in,
                    ask_before_close=connection.options.ask_before_close,
                    allow_local_commands=connection.options.allow_local_commands,
                    reconnect=connection.options.reconnect,
                ),
            )
        else:
            # New connection: the model requires a non-empty name, so the
            # draft starts with a translatable placeholder the user replaces;
            # saving is blocked while the name is empty (validation).
            self._connection = Connection(
                id=uuid.uuid4().hex,
                name=_("New Connection"),
                parent=self._group_id,
                type=ConnectionType.SSH,
            )

        self._build_ui()
        close_on_escape(self)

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

        # Pages with sidebar navigation. A nested Adw.PreferencesWindow is not
        # embeddable (GTK4 windows are top-level and it would crash on present).
        # StackSidebar + Stack provide the same section navigation inside this
        # independent window (D7: content windows are plain, non-modal).
        self._pages_stack = Gtk.Stack()
        self._pages_stack.set_vexpand(True)
        self._pages_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self._pages_sidebar = Gtk.StackSidebar()
        self._pages_sidebar.set_stack(self._pages_stack)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        nav.set_vexpand(True)
        nav.append(self._pages_sidebar)

        page_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        page_area.set_vexpand(True)
        page_area.set_hexpand(True)
        page_area.append(self._pages_stack)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", self._on_cancel_clicked)
        buttons.append(cancel_btn)

        self._save_btn = Gtk.Button(label=_("Save"))
        self._save_btn.add_css_class("pac-primary")
        self._save_btn.connect("clicked", self._on_save)
        buttons.append(self._save_btn)

        page_area.append(buttons)
        nav.append(page_area)
        content.append(nav)

        # General page
        self._build_general_page()
        self._add_page(self._general_page, "general")

        # Connection page (type-specific)
        self._build_connection_page()
        self._add_page(self._connection_page, "connection")

        # Terminal page
        self._build_terminal_page()
        self._add_page(self._terminal_page, "terminal")

        # Variables page
        self._build_variables_page()
        self._add_page(self._variables_page, "variables")

        # Automation page
        self._build_automation_page()
        self._add_page(self._automation_page, "automation")

        # Network page
        self._build_network_page()
        self._add_page(self._network_page, "network")

        # Logging page
        self._build_logging_page()
        self._add_page(self._logging_page, "logging")

        # Advanced page
        self._build_advanced_page()
        self._add_page(self._advanced_page, "advanced")

        wrap_with_headerbar(self, content)

        # Initialize form with connection data (guarded against dirty)
        self._populating = True
        try:
            self._populate_form()
        finally:
            self._populating = False

        # Watch for changes
        self._connect_signals()

    def _add_page(self, page: Adw.PreferencesPage, name: str) -> None:
        """Add a built preferences page to the navigable stack.

        Uses ``add_titled``: the ``add_titled_with_icon`` variant no longer
        exists in GTK 4.24, so sidebar entries show titles only.
        """
        self._pages_stack.add_titled(page, name, page.get_title() or name)

    def _on_cancel_clicked(self, _button: Gtk.Button) -> None:
        """Cancel button: confirm before discarding unsaved changes."""
        if self._dirty:
            self._show_discard_changes_dialog()
            return
        self.close()

    def _on_close_request(self, _window: Adw.Window) -> bool:
        """Window close request (titlebar X, wm close): same dirty guard.

        Returning True prevents the close so the discard dialog can run;
        confirming there clears ``_dirty`` and closes, which passes this
        check. Saved-then-closed paths clear ``_dirty`` too, so a clean
        editor never prompts.
        """
        if self._dirty:
            self._show_discard_changes_dialog()
            return True  # prevent close
        return False  # allow close

    def _build_general_page(self) -> None:
        """Build the General page."""
        self._general_page = Adw.PreferencesPage()
        self._general_page.set_title(_("General"))
        self._general_page.set_icon_name("preferences-system-symbolic")
        # Rows must live in a PreferencesGroup, never directly on the page.
        self._general_group = Adw.PreferencesGroup()
        self._general_page.add(self._general_group)

        # Name
        self._name_row = Adw.EntryRow()
        self._name_row.set_title(_("Name"))
        set_placeholder(self._name_row, _("e.g., Production Web Server"))
        self._general_group.add(self._name_row)

        # Parent group dropdown
        self._parent_combo = Adw.ComboRow()
        self._parent_combo.set_title(_("Parent Group"))
        self._parent_combo.set_subtitle(_("Select the parent group"))
        self._parent_model = Gtk.StringList()
        self._parent_model.append(_("Root"))
        self._parent_combo.set_model(self._parent_model)
        self._general_group.add(self._parent_combo)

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
        self._general_group.add(self._type_combo)

        # Icon
        self._icon_entry = Adw.EntryRow()
        self._icon_entry.set_title(_("Icon"))
        set_placeholder(self._icon_entry, _("e.g., server-symbolic, folder-symbolic"))
        self._icon_pick_button = attach_icon_picker(self._icon_entry, _("Pick icon…"))
        self._general_group.add(self._icon_entry)

        # Color
        self._color_entry = Adw.EntryRow()
        self._color_entry.set_title(_("Color"))
        set_placeholder(self._color_entry, _("CSS color (e.g., #ff0000, red)"))
        self._color_pick_button = attach_color_picker(self._color_entry, _("Pick color…"))
        self._general_group.add(self._color_entry)

        # Description
        self._description_entry = Adw.EntryRow()
        self._description_entry.set_title(_("Description"))
        set_placeholder(self._description_entry, _("Optional description"))
        self._general_group.add(self._description_entry)

        # Cluster membership (plan §5 P5-01: General page deliverable)
        self._cluster_group = Adw.PreferencesGroup()
        self._cluster_group.set_title(_("Clusters"))
        self._cluster_group.set_description(_("Include this connection in clusters"))
        self._general_page.add(self._cluster_group)
        # Populated in _populate_form from the config store's clusters.
        self._cluster_switches: dict[str, Adw.SwitchRow] = {}

    def _build_connection_page(self) -> None:
        """Build the Connection page with type-specific fields."""
        self._connection_page = Adw.PreferencesPage()
        self._connection_page.set_title(_("Connection"))
        self._connection_page.set_icon_name("network-server-symbolic")

        # All type-specific rows live in one group; rows that do not apply to
        # the current connection type are hidden. Adw rows must live inside a
        # group's list box — never in a plain box or stack (that combination
        # crashed construction and broke rendering).
        self._connection_group = Adw.PreferencesGroup()
        self._connection_page.add(self._connection_group)

        # Rows keyed by the field set they belong to, for visibility toggling
        self._type_rows: dict[str, list[Adw.PreferencesRow]] = {
            "ssh": [],
            "rdp": [],
            "vnc": [],
            "command": [],
        }

        # SSH/Local/MOSH/Telnet fields
        self._build_ssh_fields()

        # RDP fields
        self._build_rdp_fields()

        # VNC fields
        self._build_vnc_fields()

        # Custom Command fields
        self._build_command_fields()

        # Show only the rows for the current type
        self._update_type_row_visibility()

    def _build_ssh_fields(self) -> None:
        """Build fields for SSH/Local/MOSH/Telnet connections."""
        rows = self._type_rows["ssh"]

        def add(row: Adw.PreferencesRow) -> None:
            self._connection_group.add(row)
            rows.append(row)

        # Host
        self._host_entry = Adw.EntryRow()
        self._host_entry.set_title(_("Host"))
        set_placeholder(self._host_entry, _("e.g., example.com or 192.168.1.1"))
        add(self._host_entry)

        # Port
        self._port_entry = Adw.EntryRow()
        self._port_entry.set_title(_("Port"))
        set_placeholder(self._port_entry, _("22"))
        add(self._port_entry)

        # User
        self._user_entry = Adw.EntryRow()
        self._user_entry.set_title(_("User"))
        set_placeholder(self._user_entry, _("e.g., ubuntu"))
        add(self._user_entry)

        # Auth method
        self._auth_combo = Adw.ComboRow()
        self._auth_combo.set_title(_("Auth Method"))
        auth_model = Gtk.StringList()
        for auth in AuthMethod:
            auth_model.append(auth.value.capitalize())
        self._auth_combo.set_model(auth_model)
        add(self._auth_combo)

        # Key file (for key auth)
        self._key_file_entry = Adw.EntryRow()
        self._key_file_entry.set_title(_("Key File"))
        set_placeholder(self._key_file_entry, _("e.g., ~/.ssh/id_ed25519"))
        add(self._key_file_entry)

        # Password (for password/ask/keepass auth) — stored encrypted in the
        # secret store, never in the config.
        self._ssh_password_entry = Adw.PasswordEntryRow()
        self._ssh_password_entry.set_title(_("Password"))
        set_placeholder(self._ssh_password_entry, _("Stored encrypted — leave empty for none"))
        if hasattr(self._ssh_password_entry, "set_show_peek_icon"):
            self._ssh_password_entry.set_show_peek_icon(True)
        add(self._ssh_password_entry)
        self._ssh_password_row = self._ssh_password_entry

        # Reveal button: shows the typed text or, when the field is empty,
        # the SAVED secret from the store (desktop request: "the user should
        # be able to see what the hell the password is").
        self._ssh_reveal_btn = Gtk.Button(label=_("Reveal"))
        self._ssh_reveal_btn.set_tooltip_text(_("Reveal password"))
        self._ssh_reveal_btn.connect(
            "clicked", lambda _b: self._reveal_password(self._ssh_password_entry, _("Password"))
        )
        self._ssh_password_entry.add_suffix(self._ssh_reveal_btn)

    def _build_rdp_fields(self) -> None:
        """Build fields for RDP connections."""
        rows = self._type_rows["rdp"]

        def add(row: Adw.PreferencesRow) -> None:
            self._connection_group.add(row)
            rows.append(row)

        # Host
        self._rdp_host_entry = Adw.EntryRow()
        self._rdp_host_entry.set_title(_("Host"))
        set_placeholder(self._rdp_host_entry, _("e.g., 192.168.1.100"))
        add(self._rdp_host_entry)

        # Port
        self._rdp_port_entry = Adw.EntryRow()
        self._rdp_port_entry.set_title(_("Port"))
        set_placeholder(self._rdp_port_entry, _("3389"))
        add(self._rdp_port_entry)

        # User
        self._rdp_user_entry = Adw.EntryRow()
        self._rdp_user_entry.set_title(_("User"))
        set_placeholder(self._rdp_user_entry, _("e.g., Administrator"))
        add(self._rdp_user_entry)

        # Password
        self._rdp_password_entry = Adw.PasswordEntryRow()
        self._rdp_password_entry.set_title(_("Password"))
        set_placeholder(self._rdp_password_entry, _("Enter password"))
        # Some libadwaita typelibs do not expose show-peek-icon; the explicit
        # Reveal button below provides the same function either way.
        if hasattr(self._rdp_password_entry, "set_show_peek_icon"):
            self._rdp_password_entry.set_show_peek_icon(True)
        add(self._rdp_password_entry)

        # Reveal button for RDP password
        self._rdp_reveal_btn = Gtk.Button(label=_("Reveal"))
        self._rdp_reveal_btn.set_tooltip_text(_("Reveal password"))
        self._rdp_reveal_btn.connect("clicked", self._on_reveal_rdp_password)
        self._rdp_password_entry.add_suffix(self._rdp_reveal_btn)

    def _build_vnc_fields(self) -> None:
        """Build fields for VNC connections."""
        rows = self._type_rows["vnc"]

        def add(row: Adw.PreferencesRow) -> None:
            self._connection_group.add(row)
            rows.append(row)

        # Host
        self._vnc_host_entry = Adw.EntryRow()
        self._vnc_host_entry.set_title(_("Host"))
        set_placeholder(self._vnc_host_entry, _("e.g., 192.168.1.50"))
        add(self._vnc_host_entry)

        # Port
        self._vnc_port_entry = Adw.EntryRow()
        self._vnc_port_entry.set_title(_("Port"))
        set_placeholder(self._vnc_port_entry, _("5900"))
        add(self._vnc_port_entry)

        # Password
        self._vnc_password_entry = Adw.PasswordEntryRow()
        self._vnc_password_entry.set_title(_("Password (optional)"))
        set_placeholder(self._vnc_password_entry, _("Leave empty if no password"))
        if hasattr(self._vnc_password_entry, "set_show_peek_icon"):
            self._vnc_password_entry.set_show_peek_icon(True)
        add(self._vnc_password_entry)

        # Reveal button for VNC password
        self._vnc_reveal_btn = Gtk.Button(label=_("Reveal"))
        self._vnc_reveal_btn.set_tooltip_text(_("Reveal password"))
        self._vnc_reveal_btn.connect("clicked", self._on_reveal_vnc_password)
        self._vnc_password_entry.add_suffix(self._vnc_reveal_btn)

    def _build_command_fields(self) -> None:
        """Build fields for Custom Command connections."""
        rows = self._type_rows["command"]

        def add(row: Adw.PreferencesRow) -> None:
            self._connection_group.add(row)
            rows.append(row)

        # Command
        self._command_entry = Adw.EntryRow()
        self._command_entry.set_title(_("Command"))
        set_placeholder(self._command_entry, _("e.g., docker exec -it mycontainer /bin/bash"))
        add(self._command_entry)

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

        # Font — use Gtk.FontDialogButton for native font picker (GTK 4.10+)
        self._terminal_font_dialog = Gtk.FontDialog.new()
        self._terminal_font_dialog.set_title(_("Select Terminal Font"))
        self._terminal_font_button = Gtk.FontDialogButton.new(self._terminal_font_dialog)
        self._terminal_font_button.connect("notify::font-desc", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_font_button)

        # Theme
        self._terminal_theme_combo = Adw.ComboRow()
        self._terminal_theme_combo.set_title(_("Theme"))
        themes = [
            "System",
            "Tango",
            "Solarized Light",
            "Solarized Dark",
            "Dracula",
            "Nord",
            "One Dark",
        ]
        theme_labels = [
            _("System"),
            _("Tango"),
            _("Solarized Light"),
            _("Solarized Dark"),
            _("Dracula"),
            _("Nord"),
            _("One Dark"),
        ]
        self._terminal_theme_names = themes
        self._terminal_theme_combo.set_model(Gtk.StringList.new(theme_labels))
        self._terminal_theme_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_theme_combo)

        # Scrollback
        self._terminal_scrollback_entry = Adw.EntryRow()
        self._terminal_scrollback_entry.set_title(_("Scrollback"))
        set_placeholder(self._terminal_scrollback_entry, _("e.g., 10000"))
        self._terminal_scrollback_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_scrollback_entry)

        # Opacity (transparency)
        self._terminal_opacity_entry = Adw.SpinRow()
        self._terminal_opacity_entry.set_title(_("Background Opacity"))
        self._terminal_opacity_entry.set_subtitle(
            _("Terminal background opacity (1.0 = opaque, 0.0 = transparent)")
        )
        self._terminal_opacity_entry.set_adjustment(Gtk.Adjustment.new(1.0, 0.0, 1.0, 0.05, 0.1, 0))
        self._terminal_opacity_entry.set_digits(2)
        self._terminal_opacity_entry.connect("notify::value", lambda *_: self._mark_dirty())
        self._terminal_overrides_group.add(self._terminal_opacity_entry)

        self._terminal_page.add(self._terminal_overrides_group)

    def _on_terminal_inherit_changed(self, _switch: Adw.SwitchRow, _param: Any) -> None:
        """Handle terminal inherit toggle change."""
        inherit = self._terminal_inherit_switch.get_active()
        self._terminal_overrides_group.set_sensitive(not inherit)

    def _on_network_override_changed(self, _switch: Adw.SwitchRow, _param: Any) -> None:
        """Handle the network override toggle: enable/disable the override fields."""
        self._network_overrides_group.set_sensitive(self._network_override_switch.get_active())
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
        self._add_var_btn.add_css_class("pac-primary")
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

    def _build_automation_page(self) -> None:
        """Build the Automation page with Expect rules, pre/post commands, and proxy."""
        self._automation_page = Adw.PreferencesPage()
        self._automation_page.set_title(_("Automation"))
        self._automation_page.set_icon_name("preferences-system-symbolic")

        # Expect rules group
        expect_group = Adw.PreferencesGroup()
        expect_group.set_title(_("Expect Rules"))
        expect_group.set_description(_("Automate responses to prompts during connection"))

        self._expect_enabled_switch = Adw.SwitchRow()
        self._expect_enabled_switch.set_title(_("Enable Expect Rules"))
        self._expect_enabled_switch.set_subtitle(
            _("Automatically respond to prompts during connection")
        )
        self._expect_enabled_switch.connect("notify::active", self._on_expect_enabled_changed)
        expect_group.add(self._expect_enabled_switch)

        # Expect rules list
        self._expect_rules_list = Gtk.ListBox()
        self._expect_rules_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        expect_group.add(self._expect_rules_list)

        # Expect rules buttons
        expect_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        expect_buttons.set_margin_top(6)
        expect_buttons.set_halign(Gtk.Align.END)

        self._add_expect_btn = Gtk.Button(label=_("Add Rule"))
        self._add_expect_btn.add_css_class("pac-primary")
        self._add_expect_btn.connect("clicked", self._on_add_expect_rule)
        expect_buttons.append(self._add_expect_btn)

        self._edit_expect_btn = Gtk.Button(label=_("Edit"))
        self._edit_expect_btn.connect("clicked", self._on_edit_expect_rule)
        expect_buttons.append(self._edit_expect_btn)

        self._remove_expect_btn = Gtk.Button(label=_("Remove"))
        self._remove_expect_btn.add_css_class("destructive-action")
        self._remove_expect_btn.connect("clicked", self._on_remove_expect_rule)
        expect_buttons.append(self._remove_expect_btn)

        expect_group.add(expect_buttons)
        self._automation_page.add(expect_group)

        # Pre-commands and post-commands.
        #
        # Each gets its own group with the list box as *direct* content. They
        # used to be Gtk.ListBoxes nested inside an Adw.PreferencesRow inside a
        # shared group's list box, which rendered as two empty, undeletable
        # rows and — worse — the wrapper row swallowed the clicks that select
        # a command, so "Remove" always said "select an entry first".
        for kind, title, description, on_add, on_edit, on_remove in (
            (
                "pre",
                _("Pre-commands"),
                _("Local commands to run before connecting"),
                self._on_add_pre_command,
                self._on_edit_pre_command,
                self._on_remove_pre_command,
            ),
            (
                "post",
                _("Post-commands"),
                _("Local commands to run after disconnecting"),
                self._on_add_post_command,
                self._on_edit_post_command,
                self._on_remove_post_command,
            ),
        ):
            group = Adw.PreferencesGroup()
            group.set_title(title)
            group.set_description(description)

            listbox = Gtk.ListBox()
            listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            group.add(listbox)
            if kind == "pre":
                self._pre_commands_list = listbox
            else:
                self._post_commands_list = listbox

            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            buttons.set_halign(Gtk.Align.END)
            buttons.set_margin_top(6)
            for label, handler, destructive in (
                (_("Add"), on_add, False),
                (_("Edit"), on_edit, False),
                (_("Remove"), on_remove, True),
            ):
                button = Gtk.Button(label=label)
                if destructive:
                    button.add_css_class("destructive-action")
                button.connect("clicked", handler)
                button.connect("clicked", lambda *_: self._mark_dirty())
                buttons.append(button)
            group.add(buttons)

            self._automation_page.add(group)

        # Proxy/Jump group
        proxy_group = Adw.PreferencesGroup()
        proxy_group.set_title(_("Proxy / Jump"))
        proxy_group.set_description(_("Configure jump hosts or command proxies"))

        self._proxy_type_combo = Adw.ComboRow()
        self._proxy_type_combo.set_title(_("Proxy Type"))
        proxy_model = Gtk.StringList()
        for ptype in ProxyType:
            proxy_model.append(ptype.value.capitalize())
        self._proxy_type_combo.set_model(proxy_model)
        self._proxy_type_combo.connect("notify::selected", self._on_proxy_type_changed)
        proxy_group.add(self._proxy_type_combo)

        # Jump host combo
        self._jump_combo = Adw.ComboRow()
        self._jump_combo.set_title(_("Jump Host"))
        self._jump_combo.set_subtitle(_("Select an SSH connection to use as jump host"))
        self._jump_model = Gtk.StringList()
        self._jump_combo.set_model(self._jump_model)
        proxy_group.add(self._jump_combo)

        # Proxy command entry
        self._proxy_command_entry = Adw.EntryRow()
        self._proxy_command_entry.set_title(_("Proxy Command"))
        set_placeholder(self._proxy_command_entry, _("e.g., nc -X connect %h %p"))
        proxy_group.add(self._proxy_command_entry)

        self._automation_page.add(proxy_group)

    def _build_network_page(self) -> None:
        """Build the Network page with WOL settings."""
        self._network_page = Adw.PreferencesPage()
        self._network_page.set_title(_("Network"))
        self._network_page.set_icon_name("network-wired-symbolic")

        # WOL group
        wol_group = Adw.PreferencesGroup()
        wol_group.set_title(_("Wake-on-LAN"))
        wol_group.set_description(_("Send a magic packet to wake the host before connecting"))

        self._wol_enabled_switch = Adw.SwitchRow()
        self._wol_enabled_switch.set_title(_("Enable Wake-on-LAN"))
        self._wol_enabled_switch.set_subtitle(_("Send magic packet before connecting"))
        wol_group.add(self._wol_enabled_switch)

        # MAC address
        self._wol_mac_entry = Adw.EntryRow()
        self._wol_mac_entry.set_title(_("MAC Address"))
        set_placeholder(self._wol_mac_entry, _("e.g., aa:bb:cc:dd:ee:ff"))
        wol_group.add(self._wol_mac_entry)

        # Broadcast address
        self._wol_broadcast_entry = Adw.EntryRow()
        self._wol_broadcast_entry.set_title(_("Broadcast Address"))
        set_placeholder(self._wol_broadcast_entry, _("255.255.255.255"))
        self._wol_broadcast_entry.set_text("255.255.255.255")
        wol_group.add(self._wol_broadcast_entry)

        # Port
        self._wol_port_entry = Adw.EntryRow()
        self._wol_port_entry.set_title(_("Port"))
        set_placeholder(self._wol_port_entry, _("9"))
        self._wol_port_entry.set_text("9")
        wol_group.add(self._wol_port_entry)

        self._network_page.add(wol_group)

        # Connection & Timeouts overrides (2026-12-26): per-host connect and
        # keepalive timings. The switch off = inherit the global defaults from
        # Preferences; on = use the values below for this connection only.
        net_group = Adw.PreferencesGroup()
        # No bare "&": libadwaita parses group titles as markup.
        net_group.set_title(_("Connection and Timeouts"))
        net_group.set_description(_("Per-connection connect and keepalive overrides for this host"))
        self._network_override_switch = Adw.SwitchRow()
        self._network_override_switch.set_title(_("Override global network settings"))
        self._network_override_switch.set_subtitle(
            _("Use connection-specific timeouts instead of the global defaults")
        )
        self._network_override_switch.connect("notify::active", self._on_network_override_changed)
        net_group.add(self._network_override_switch)
        self._network_page.add(net_group)

        self._network_overrides_group = Adw.PreferencesGroup()
        self._network_overrides_group.set_title(_("Overrides"))
        self._network_overrides_group.set_description(
            _("These values override the global defaults when the switch above is on")
        )

        self._net_connect_timeout_row = Adw.SpinRow()
        self._net_connect_timeout_row.set_title(_("Connect Timeout"))
        self._net_connect_timeout_row.set_subtitle(_("Seconds before giving up on this host"))
        self._net_connect_timeout_row.set_adjustment(Gtk.Adjustment.new(10, 1, 300, 1, 10, 0))
        self._network_overrides_group.add(self._net_connect_timeout_row)

        self._net_alive_interval_row = Adw.SpinRow()
        self._net_alive_interval_row.set_title(_("Server Alive Interval"))
        self._net_alive_interval_row.set_subtitle(
            _("SSH keepalive probe interval in seconds; 0 disables keepalives")
        )
        self._net_alive_interval_row.set_adjustment(Gtk.Adjustment.new(60, 0, 600, 5, 30, 0))
        self._network_overrides_group.add(self._net_alive_interval_row)

        self._net_alive_count_row = Adw.SpinRow()
        self._net_alive_count_row.set_title(_("Server Alive Count Max"))
        self._net_alive_count_row.set_subtitle(_("Missed probes before SSH declares the link dead"))
        self._net_alive_count_row.set_adjustment(Gtk.Adjustment.new(3, 1, 20, 1, 5, 0))
        self._network_overrides_group.add(self._net_alive_count_row)

        self._net_password_prompt_row = Adw.EntryRow()
        self._net_password_prompt_row.set_title(_("Password Prompt Pattern"))
        # EntryRow has no subtitle in libadwaita 1.10; set_placeholder falls
        # back to a tooltip for it (the editor's convention for entry hints).
        set_placeholder(self._net_password_prompt_row, _("Leave empty to use the global pattern"))
        self._net_password_prompt_test_btn = self._pattern_test_button(
            self._net_password_prompt_row, _("Password Prompt Pattern")
        )
        self._net_password_prompt_row.add_suffix(self._net_password_prompt_test_btn)
        self._network_overrides_group.add(self._net_password_prompt_row)

        self._net_connected_pattern_row = Adw.EntryRow()
        self._net_connected_pattern_row.set_title(_("Connected Pattern"))
        # EntryRow has no subtitle in libadwaita 1.10; set_placeholder falls
        # back to a tooltip for it (the editor's convention for entry hints).
        set_placeholder(
            self._net_connected_pattern_row,
            _("Leave empty to use the global pattern (shell-prompt detection by default)"),
        )
        self._net_connected_pattern_test_btn = self._pattern_test_button(
            self._net_connected_pattern_row, _("Connected Pattern")
        )
        self._net_connected_pattern_row.add_suffix(self._net_connected_pattern_test_btn)
        self._network_overrides_group.add(self._net_connected_pattern_row)

        self._network_page.add(self._network_overrides_group)

        # Port forwards (P4-11): tunnels opened with the connection.
        forward_group = Adw.PreferencesGroup()
        forward_group.set_title(_("Port Forwards"))
        forward_group.set_description(
            _(
                "Tunnels opened with this SSH connection: local (-L), remote (-R) "
                "or a dynamic SOCKS proxy (-D)"
            )
        )
        add_button = Gtk.Button(label=_("Add…"))
        add_button.set_icon_name("list-add-symbolic")
        add_button.connect("clicked", self._on_add_forward)
        forward_group.set_header_suffix(add_button)

        self._forwards_list = Gtk.ListBox()
        self._forwards_list.set_selection_mode(Gtk.SelectionMode.NONE)
        forward_group.add(self._forwards_list)
        self._network_page.add(forward_group)

    # -- Port forwards (P4-11) -------------------------------------------------

    def _forward_kind_labels(self) -> list[str]:
        return [_("Local (-L)"), _("Remote (-R)"), _("Dynamic SOCKS (-D)")]

    def _forward_rows(self) -> list[Gtk.ListBoxRow]:
        rows: list[Gtk.ListBoxRow] = []
        index = 0
        row = self._forwards_list.get_row_at_index(index)
        while row is not None:
            rows.append(row)
            index += 1
            row = self._forwards_list.get_row_at_index(index)
        return rows

    def _populate_forwards(self) -> None:
        for row in self._forward_rows():
            self._forwards_list.remove(row)
        for forward in self._connection.forwards:
            self._append_forward_row(forward)

    def _on_add_forward(self, _button: Gtk.Button) -> None:
        if len(self._forward_rows()) >= MAX_PORT_FORWARDS:
            present_dialog(
                alert_dialog(
                    _("Too Many Port Forwards"),
                    _("A connection supports at most 16 port forwards."),
                    [("ok", _("OK"))],
                    suggested_response="ok",
                    close_response="ok",
                ),
                self,
            )
            return
        self._append_forward_row()
        self._mark_dirty()

    def _on_remove_forward(self, row: Gtk.ListBoxRow) -> None:
        self._forwards_list.remove(row)
        self._mark_dirty()

    def _append_forward_row(self, forward: PortForward | None = None) -> None:
        """Add one port-forward row, optionally pre-filled from *forward*."""
        forward = forward if forward is not None else PortForward()
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        kind = Gtk.DropDown.new_from_strings(self._forward_kind_labels())
        kind.set_selected(list(ForwardKind).index(forward.kind))
        kind.set_hexpand(True)
        top.append(kind)

        enabled = Gtk.Switch()
        enabled.set_active(forward.enabled)
        enabled.set_tooltip_text(_("Enable this forward"))
        enabled.set_valign(Gtk.Align.CENTER)
        top.append(enabled)

        remove = Gtk.Button()
        remove.set_icon_name("user-trash-symbolic")
        remove.set_tooltip_text(_("Remove this forward"))
        remove.add_css_class("flat")
        remove.connect("clicked", lambda _b, target=row: self._on_remove_forward(target))
        top.append(remove)

        fields = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        listen_host = Gtk.Entry()
        set_placeholder(listen_host, _("Bind address"))
        listen_host.set_text(forward.listen_host)
        listen_host.set_hexpand(True)
        listen_port = Gtk.Entry()
        set_placeholder(listen_port, _("Listen port"))
        listen_port.set_text(str(forward.listen_port) if forward.listen_port else "")
        listen_port.set_width_chars(8)
        arrow = Gtk.Label(label="→")
        target_host = Gtk.Entry()
        set_placeholder(target_host, _("Target host"))
        target_host.set_text(forward.target_host)
        target_host.set_hexpand(True)
        target_port = Gtk.Entry()
        set_placeholder(target_port, _("Target port"))
        target_port.set_text(str(forward.target_port) if forward.target_port else "")
        target_port.set_width_chars(8)
        for widget in (listen_host, listen_port, arrow, target_host, target_port):
            fields.append(widget)

        box.append(top)
        box.append(fields)
        row.set_child(box)

        # PyGObject forbids set_data on widgets; keep the row's widgets as
        # plain attributes (the same trick the tab→session link uses).
        row._pac_kind = kind
        row._pac_enabled = enabled
        row._pac_listen_host = listen_host
        row._pac_listen_port = listen_port
        row._pac_target_host = target_host
        row._pac_target_port = target_port
        row._pac_arrow = arrow

        for widget in (listen_host, listen_port, target_host, target_port):
            widget.connect("changed", lambda *_a: self._mark_dirty())
        kind.connect("notify::selected", lambda *_a: self._on_forward_kind_changed(row))
        enabled.connect("notify::active", lambda *_a: self._mark_dirty())

        self._forwards_list.append(row)
        self._update_forward_row_visibility(row)

    def _on_forward_kind_changed(self, row: Gtk.ListBoxRow) -> None:
        self._update_forward_row_visibility(row)
        self._mark_dirty()

    def _update_forward_row_visibility(self, row: Gtk.ListBoxRow) -> None:
        """A dynamic SOCKS forward has no target, so hide its fields."""
        kind = list(ForwardKind)[row._pac_kind.get_selected()]
        dynamic = kind == ForwardKind.DYNAMIC
        for widget in (
            row._pac_target_host,
            row._pac_target_port,
            row._pac_arrow,
        ):
            widget.set_visible(not dynamic)

    def _collect_forwards(self) -> list[PortForward]:
        """Read the rows back into validated :class:`PortForward` objects."""
        forwards: list[PortForward] = []
        for index, row in enumerate(self._forward_rows()):
            kind = list(ForwardKind)[row._pac_kind.get_selected()]
            dynamic = kind == ForwardKind.DYNAMIC
            forward = PortForward(
                kind=kind,
                listen_host=row._pac_listen_host.get_text().strip(),
                listen_port=_port_field(row._pac_listen_port, index, "listen_port"),
                target_host="" if dynamic else row._pac_target_host.get_text().strip(),
                target_port=0
                if dynamic
                else _port_field(row._pac_target_port, index, "target_port"),
                enabled=row._pac_enabled.get_active(),
            )
            forward.validate()
            forwards.append(forward)
        return forwards

    def _build_logging_page(self) -> None:
        """Build the Logging page with log path preview."""
        self._logging_page = Adw.PreferencesPage()
        self._logging_page.set_title(_("Logging"))
        self._logging_page.set_icon_name("document-save-symbolic")

        # Logging group
        log_group = Adw.PreferencesGroup()
        log_group.set_title(_("Session Logging"))
        log_group.set_description(_("Configure session log file output"))

        self._log_enabled_switch = Adw.SwitchRow()
        self._log_enabled_switch.set_title(_("Enable Session Logging"))
        self._log_enabled_switch.set_subtitle(_("Write session output to log file"))
        self._log_enabled_switch.connect("notify::active", self._on_log_enabled_changed)
        log_group.add(self._log_enabled_switch)

        # Log directory
        self._log_dir_entry = Adw.EntryRow()
        self._log_dir_entry.set_title(_("Log Directory"))
        set_placeholder(self._log_dir_entry, _("e.g., ~/.local/state/pac-manager/logs"))
        log_group.add(self._log_dir_entry)

        # Filename pattern
        self._log_pattern_entry = Adw.EntryRow()
        self._log_pattern_entry.set_title(_("Filename Pattern"))
        set_placeholder(self._log_pattern_entry, _("%n_%Y%m%d_%H%M%S.log"))
        log_group.add(self._log_pattern_entry)

        # Live preview
        self._log_preview_row = Adw.ActionRow()
        self._log_preview_row.set_title(_("Log Path Preview"))
        self._log_preview_row.set_subtitle(_("Preview will appear here"))
        log_group.add(self._log_preview_row)

        # Timestamp lines
        self._log_timestamp_switch = Adw.SwitchRow()
        self._log_timestamp_switch.set_title(_("Timestamp Each Line"))
        self._log_timestamp_switch.set_subtitle(_("Prefix each line with timestamp"))
        log_group.add(self._log_timestamp_switch)

        # Rotation
        self._log_rotate_entry = Adw.EntryRow()
        self._log_rotate_entry.set_title(_("Rotate Size (MB)"))
        set_placeholder(self._log_rotate_entry, _("0 = no rotation"))
        self._log_rotate_entry.set_text("0")
        log_group.add(self._log_rotate_entry)

        self._logging_page.add(log_group)

        # Connect signals for live preview
        self._log_pattern_entry.connect("notify::text", self._update_log_preview)
        self._log_dir_entry.connect("notify::text", self._update_log_preview)

    def _build_advanced_page(self) -> None:
        """Build the Advanced page with extra args, env, open-in, etc."""
        self._advanced_page = Adw.PreferencesPage()
        self._advanced_page.set_title(_("Advanced"))
        self._advanced_page.set_icon_name("preferences-other-symbolic")

        # Extra arguments group
        extra_group = Adw.PreferencesGroup()
        extra_group.set_title(_("Extra Arguments"))
        extra_group.set_description(_("Additional arguments passed to the connection command"))

        self._extra_args_list = Gtk.ListBox()
        self._extra_args_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        extra_group.add(Adw.PreferencesRow(title=_("Extra Arguments"), child=self._extra_args_list))

        extra_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        extra_btns.set_halign(Gtk.Align.END)
        extra_btns.set_margin_top(6)
        self._add_extra_arg_btn = Gtk.Button(label=_("Add"))
        self._add_extra_arg_btn.connect("clicked", self._on_add_extra_arg)
        extra_btns.append(self._add_extra_arg_btn)
        self._edit_extra_arg_btn = Gtk.Button(label=_("Edit"))
        self._edit_extra_arg_btn.connect("clicked", self._on_edit_extra_arg)
        extra_btns.append(self._edit_extra_arg_btn)
        self._remove_extra_arg_btn = Gtk.Button(label=_("Remove"))
        self._remove_extra_arg_btn.add_css_class("destructive-action")
        self._remove_extra_arg_btn.connect("clicked", self._on_remove_extra_arg)
        extra_btns.append(self._remove_extra_arg_btn)
        extra_group.add(extra_btns)

        self._advanced_page.add(extra_group)

        # Environment group
        env_group = Adw.PreferencesGroup()
        env_group.set_title(_("Environment Variables"))
        env_group.set_description(_("Additional environment variables for the connection"))

        self._env_list = Gtk.ListBox()
        self._env_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        env_group.add(Adw.PreferencesRow(title=_("Environment Variables"), child=self._env_list))

        env_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        env_btns.set_halign(Gtk.Align.END)
        env_btns.set_margin_top(6)
        self._add_env_btn = Gtk.Button(label=_("Add"))
        self._add_env_btn.connect("clicked", self._on_add_env)
        env_btns.append(self._add_env_btn)
        self._edit_env_btn = Gtk.Button(label=_("Edit"))
        self._edit_env_btn.connect("clicked", self._on_edit_env)
        env_btns.append(self._edit_env_btn)
        self._remove_env_btn = Gtk.Button(label=_("Remove"))
        self._remove_env_btn.add_css_class("destructive-action")
        self._remove_env_btn.connect("clicked", self._on_remove_env)
        env_btns.append(self._remove_env_btn)
        env_group.add(env_btns)

        self._advanced_page.add(env_group)

        # Open in group
        open_group = Adw.PreferencesGroup()
        open_group.set_title(_("Open In"))

        self._open_in_combo = Adw.ComboRow()
        self._open_in_combo.set_title(_("Open In"))
        self._open_in_combo.set_subtitle(_("Where to open the session"))
        open_model = Gtk.StringList()
        for opt in OpenIn:
            open_model.append(opt.value.capitalize())
        self._open_in_combo.set_model(open_model)
        open_group.add(self._open_in_combo)

        # Ask before close
        self._ask_before_close_switch = Adw.SwitchRow()
        self._ask_before_close_switch.set_title(_("Ask Before Close"))
        self._ask_before_close_switch.set_subtitle(
            _("Confirm before closing tab with active session")
        )
        open_group.add(self._ask_before_close_switch)

        # Allow local commands
        self._allow_local_cmds_switch = Adw.SwitchRow()
        self._allow_local_cmds_switch.set_title(_("Allow Local Commands"))
        self._allow_local_cmds_switch.set_subtitle(_("Allow pre/post commands to run"))
        open_group.add(self._allow_local_cmds_switch)

        self._advanced_page.add(open_group)

    def _on_type_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Handle connection type change."""
        self._update_type_row_visibility()
        self._mark_dirty()

    def _on_reveal_rdp_password(self, _button: Gtk.Button) -> None:
        """Reveal RDP password in a dialog."""
        self._reveal_password(self._rdp_password_entry, _("RDP Password"))

    def _on_reveal_vnc_password(self, _button: Gtk.Button) -> None:
        """Reveal VNC password in a dialog."""
        self._reveal_password(self._vnc_password_entry, _("VNC Password"))

    def _reveal_password(self, entry: Adw.PasswordEntryRow, title: str) -> None:
        """Show the typed password, falling back to the saved secret."""
        password = entry.get_text() or self._saved_password() or ""
        if not password:
            self._show_toast(_("No password set"))
            return
        self._show_reveal_dialog(title, password)

    def _saved_password(self) -> str | None:
        """The connection's stored password, or None when none/unavailable."""
        if self._config_store is None:
            return None
        from pac_manager.secrets import get_secret_store

        try:
            backend = self._config_store.config.settings.secrets.backend
            name = getattr(backend, "value", backend)
            if name == "encrypted":
                store = get_secret_store(name, path=self._config_store.path.parent / "secrets.enc")
            else:
                store = get_secret_store(name)
        except Exception:
            return None
        try:
            return store.get(f"pac-manager/{self._connection.id}/password")
        except Exception:
            return None

    def _show_reveal_dialog(self, title: str, password: str) -> None:
        """Show a dialog with the revealed password."""
        dialog = alert_dialog(
            title,
            password,
            [("ok", _("OK")), ("copy", _("Copy"))],
            suggested_response="copy",
            close_response="ok",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "copy":
                clipboard = self.get_clipboard()
                clipboard.set(password)
                self._show_toast(_("Password copied to clipboard"))

        dialog.connect("response", on_response)
        dialog.present(self)

    def _update_type_row_visibility(self) -> None:
        """Show only the rows that apply to the current connection type."""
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
                active = "ssh"
            elif conn_type == ConnectionType.RDP:
                active = "rdp"
            elif conn_type == ConnectionType.VNC:
                active = "vnc"
            elif conn_type == ConnectionType.COMMAND:
                active = "command"
            else:
                active = "ssh"
            for key, rows in self._type_rows.items():
                visible = key == active
                for row in rows:
                    row.set_visible(visible)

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
        # The SSH password field counts as an edit: without this, changing
        # only the password left the form "clean", and the Save click's
        # pre-validation greyed the button out (desktop report 2026-12-17).
        self._ssh_password_entry.connect("notify::text", lambda *_: self._mark_dirty())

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
        self._terminal_font_button.connect("notify::font-desc", lambda *_: self._mark_dirty())
        self._terminal_theme_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._terminal_scrollback_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # Automation fields
        self._expect_enabled_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._add_expect_btn.connect("clicked", lambda *_: self._mark_dirty())
        self._remove_expect_btn.connect("clicked", lambda *_: self._mark_dirty())
        # The pre/post command buttons mark the form dirty when they are built
        # (see _build_automation_page); they no longer exist as attributes.
        self._proxy_type_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._jump_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._proxy_command_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # Network fields
        self._wol_enabled_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._wol_mac_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._wol_broadcast_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._wol_port_entry.connect("notify::text", lambda *_: self._mark_dirty())
        # Network timeout overrides (2026-12-26)
        self._network_override_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._net_connect_timeout_row.connect("notify::value", lambda *_: self._mark_dirty())
        self._net_alive_interval_row.connect("notify::value", lambda *_: self._mark_dirty())
        self._net_alive_count_row.connect("notify::value", lambda *_: self._mark_dirty())
        self._net_password_prompt_row.connect("notify::text", lambda *_: self._mark_dirty())
        self._net_connected_pattern_row.connect("notify::text", lambda *_: self._mark_dirty())

        # Logging fields
        self._log_enabled_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._log_dir_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._log_pattern_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._log_timestamp_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._log_rotate_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # Advanced fields
        self._open_in_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        self._ask_before_close_switch.connect("notify::active", lambda *_: self._mark_dirty())
        self._allow_local_cmds_switch.connect("notify::active", lambda *_: self._mark_dirty())

    def _mark_dirty(self) -> None:
        """Mark the form as dirty.

        Ignored while the form is being initialized from an existing
        connection (see ``_populating`` in ``__init__``).
        """
        if self._populating:
            return
        self._dirty = True
        self._save_btn.set_sensitive(True)
        # Validate form on each change for inline errors
        self._validate_and_show_errors()

    def _validate_and_show_errors(self) -> None:
        """Validate form and show/hide inline errors."""
        self._clear_all_errors()
        self._validate_form_with_errors()

    def _clear_all_errors(self) -> None:
        """Clear all inline error messages."""
        # Clear errors from rows that have error labels
        for row_attr in [
            "_name_row",
            "_host_entry",
            "_port_entry",
            "_rdp_host_entry",
            "_rdp_port_entry",
            "_vnc_host_entry",
            "_vnc_port_entry",
            "_command_entry",
            "_terminal_font_button",
            "_terminal_scrollback_entry",
            "_wol_mac_entry",
            "_wol_broadcast_entry",
            "_wol_port_entry",
            "_log_dir_entry",
            "_log_pattern_entry",
            "_log_rotate_entry",
        ]:
            row = getattr(self, row_attr, None)
            if row is not None:
                clear_row_error(row)

    def _validate_form_with_errors(self) -> bool:
        """Validate form and show inline errors. Returns True if valid."""
        valid = True

        # Name required
        name = self._name_row.get_text().strip()
        if not name:
            show_row_error(self._name_row, _("Name is required"))
            valid = False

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
                    show_row_error(self._host_entry, _("Host is required for this connection type"))
                    valid = False

                port_text = self._port_entry.get_text().strip()
                if port_text:
                    try:
                        port = int(port_text)
                        if not (1 <= port <= 65535):
                            show_row_error(self._port_entry, _("Port must be between 1 and 65535"))
                            valid = False
                    except ValueError:
                        show_row_error(self._port_entry, _("Port must be a number"))
                        valid = False

            elif conn_type == ConnectionType.RDP:
                host = self._rdp_host_entry.get_text().strip()
                if not host:
                    show_row_error(self._rdp_host_entry, _("Host is required for RDP"))
                    valid = False

                port_text = self._rdp_port_entry.get_text().strip()
                if port_text:
                    try:
                        port = int(port_text)
                        if not (1 <= port <= 65535):
                            show_row_error(
                                self._rdp_port_entry, _("Port must be between 1 and 65535")
                            )
                            valid = False
                    except ValueError:
                        show_row_error(self._rdp_port_entry, _("Port must be a number"))
                        valid = False

            elif conn_type == ConnectionType.VNC:
                host = self._vnc_host_entry.get_text().strip()
                if not host:
                    show_row_error(self._vnc_host_entry, _("Host is required for VNC"))
                    valid = False

                port_text = self._vnc_port_entry.get_text().strip()
                if port_text:
                    try:
                        port = int(port_text)
                        if not (1 <= port <= 65535):
                            show_row_error(
                                self._vnc_port_entry, _("Port must be between 1 and 65535")
                            )
                            valid = False
                    except ValueError:
                        show_row_error(self._vnc_port_entry, _("Port must be a number"))
                        valid = False

            elif conn_type == ConnectionType.COMMAND:
                command = self._command_entry.get_text().strip()
                if not command:
                    show_row_error(self._command_entry, _("Command is required"))
                    valid = False

        # Update save button sensitivity based on validation
        self._save_btn.set_sensitive(self._dirty and valid)
        return valid

    def _populate_form(self) -> None:
        """Populate form with connection data."""
        conn = self._connection

        # Prefill the password row with the saved secret so the user can see
        # (peek icon) and edit it. Runs under the _populating guard, so this
        # does not mark the form dirty.
        saved_password = self._saved_password()
        if saved_password:
            if conn.type is ConnectionType.RDP:
                self._rdp_password_entry.set_text(saved_password)
            elif conn.type is ConnectionType.VNC:
                self._vnc_password_entry.set_text(saved_password)
            else:
                self._ssh_password_entry.set_text(saved_password)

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

        # Cluster membership switches
        self._populate_cluster_switches(conn.cluster_ids)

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
            # Indicate a STORED password. The field itself stays empty (the
            # secret is never loaded into the UI) and Adw.EntryRow in
            # libadwaita 1.10 has no subtitle/placeholder-text, so the title
            # carries the indicator: "Password (saved)". Without it the user
            # can't tell a password is stored ("doesn't show any ****").
            # Saving empty keeps the stored password; typing replaces it.
            if conn.auth.password_secret:
                self._ssh_password_row.set_title(_("Password (saved)"))
            else:
                self._ssh_password_row.set_title(_("Password"))

        elif conn.type == ConnectionType.RDP:
            self._rdp_host_entry.set_text(conn.host or "")
            self._rdp_port_entry.set_text(str(conn.port) if conn.port else "")
            self._rdp_user_entry.set_text(conn.user or "")

        elif conn.type == ConnectionType.VNC:
            self._vnc_host_entry.set_text(conn.host or "")
            self._vnc_port_entry.set_text(str(conn.port) if conn.port else "")

        elif conn.type == ConnectionType.COMMAND:
            if conn.options.extra_args:
                self._command_entry.set_text(" ".join(conn.options.extra_args))
            elif conn.host:
                self._command_entry.set_text(conn.host)

        # Update type-specific row visibility
        self._update_type_row_visibility()

        # Terminal page
        self._terminal_inherit_switch.set_active(conn.terminal.inherit)
        if conn.terminal.font:
            from gi.repository import Pango

            font_desc = Pango.FontDescription(conn.terminal.font)
            self._terminal_font_button.set_font_desc(font_desc)
        else:
            from gi.repository import Pango

            self._terminal_font_button.set_font_desc(Pango.FontDescription())
        # Reflect the connection's saved theme (map name -> combo index).
        theme = conn.terminal.theme
        if isinstance(theme, str) and theme in self._terminal_theme_names:
            self._terminal_theme_combo.set_selected(self._terminal_theme_names.index(theme))
        else:
            self._terminal_theme_combo.set_selected(0)
        scrollback = conn.terminal.scrollback
        self._terminal_scrollback_entry.set_text(str(scrollback) if scrollback else "")
        opacity = conn.terminal.opacity
        self._terminal_opacity_entry.set_value(opacity if opacity is not None else 1.0)
        self._terminal_overrides_group.set_sensitive(not conn.terminal.inherit)

        # Variables
        self._populate_variables()

        # Automation page
        self._expect_enabled_switch.set_active(conn.expect.enabled)
        self._populate_expect_rules()

        # Pre-commands
        self._populate_pre_commands()

        # Post-commands
        self._populate_post_commands()

        # Proxy
        self._proxy_type_combo.set_selected(list(ProxyType).index(conn.proxy.type))
        self._populate_jump_combo()
        if conn.proxy.jump:
            # Find and select the jump host
            for i in range(self._jump_model.get_n_items()):
                if self._jump_model.get_string(i) == conn.proxy.jump:
                    self._jump_combo.set_selected(i)
                    break
        self._proxy_command_entry.set_text(conn.proxy.command or "")

        # Network page
        self._wol_enabled_switch.set_active(conn.wol.enabled)
        self._wol_mac_entry.set_text(conn.wol.mac or "")
        self._wol_broadcast_entry.set_text(conn.wol.broadcast)
        self._wol_port_entry.set_text(str(conn.wol.port))
        # Network timeout overrides (2026-12-26): on when any field is set;
        # pre-fill from the connection's overrides, else the global defaults.
        net = conn.network
        behavior = self._config_store.config.settings.behavior if self._config_store else None
        override = any(
            v is not None
            for v in (
                net.connect_timeout,
                net.server_alive_interval,
                net.server_alive_count_max,
                net.password_prompt,
                net.connected_pattern,
            )
        )
        self._network_override_switch.set_active(override)
        self._net_connect_timeout_row.set_value(
            net.connect_timeout
            if net.connect_timeout is not None
            else (behavior.connect_timeout if behavior else 10)
        )
        self._net_alive_interval_row.set_value(
            net.server_alive_interval
            if net.server_alive_interval is not None
            else (behavior.server_alive_interval if behavior else 60)
        )
        self._net_alive_count_row.set_value(
            net.server_alive_count_max
            if net.server_alive_count_max is not None
            else (behavior.server_alive_count_max if behavior else 3)
        )
        self._net_password_prompt_row.set_text(
            net.password_prompt
            if net.password_prompt is not None
            else (behavior.password_prompt if behavior else "")
        )
        self._net_connected_pattern_row.set_text(
            net.connected_pattern
            if net.connected_pattern is not None
            else (behavior.connected_pattern if behavior else "")
        )
        self._network_overrides_group.set_sensitive(override)
        self._populate_forwards()

        # Logging page
        self._log_enabled_switch.set_active(conn.logging.enabled)
        self._log_dir_entry.set_text(conn.logging.directory or "")
        self._log_pattern_entry.set_text(conn.logging.pattern or "")
        self._log_timestamp_switch.set_active(conn.logging.header)
        # rotate_size_mb is in global settings, not per-connection
        if self._config_store:
            self._log_rotate_entry.set_text(
                str(self._config_store.config.settings.logging.rotate_size_mb)
            )
        else:
            self._log_rotate_entry.set_text("0")

        # Advanced page
        self._populate_extra_args()
        self._populate_env_vars()
        self._open_in_combo.set_selected(list(OpenIn).index(conn.options.open_in))
        self._ask_before_close_switch.set_active(conn.options.ask_before_close)
        self._allow_local_cmds_switch.set_active(conn.options.allow_local_commands)

    def _populate_expect_rules(self) -> None:
        """Populate expect rules list."""
        for child in iter_children(self._expect_rules_list):
            self._expect_rules_list.remove(child)

        if self._connection.expect and self._connection.expect.rules:
            for i, rule in enumerate(self._connection.expect.rules):
                self._add_expect_rule_row(rule, i)

    def _populate_pre_commands(self) -> None:
        """Populate pre-commands list."""
        for child in iter_children(self._pre_commands_list):
            self._pre_commands_list.remove(child)

        for cmd in self._connection.commands.pre:
            self._add_pre_command_row(cmd)

    def _populate_post_commands(self) -> None:
        """Populate post-commands list."""
        for child in iter_children(self._post_commands_list):
            self._post_commands_list.remove(child)

        for cmd in self._connection.commands.post:
            self._add_post_command_row(cmd)

    def _populate_extra_args(self) -> None:
        """Populate extra args list."""
        for child in iter_children(self._extra_args_list):
            self._extra_args_list.remove(child)

        for arg in self._connection.options.extra_args:
            self._add_extra_arg_row(arg)

    def _populate_env_vars(self) -> None:
        """Populate environment variables list."""
        for child in iter_children(self._env_list):
            self._env_list.remove(child)

        for key, value in self._connection.options.env.items():
            self._add_env_var_row(key, value)

    def _populate_jump_combo(self) -> None:
        """Populate jump host combo with available SSH connections."""
        # Parallel list: combo index -> connection id (proxy.jump stores the
        # id, not the display text — plan §5.2).
        self._jump_connection_ids: list[str] = []

        clear_string_list(self._jump_model)
        if not self._config_store:
            return

        from pac_manager.core.model import Connection

        current_id = self._connection.id if self._connection else None
        ssh_connections = [
            e
            for e in self._config_store.tree
            if isinstance(e, Connection)
            and e.type == ConnectionType.SSH
            and e.id != current_id  # cannot jump through oneself
        ]
        for conn in ssh_connections:
            self._jump_model.append(f"{conn.name} ({conn.host})")
            self._jump_connection_ids.append(conn.id)

        # Show the current jump as selected.
        jump_id = self._connection.proxy.jump if self._connection else None
        if jump_id and jump_id in self._jump_connection_ids:
            self._jump_combo.set_selected(self._jump_connection_ids.index(jump_id))

    def _on_proxy_type_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Handle proxy type change."""
        self._mark_dirty()

    def _on_expect_enabled_changed(self, _switch: Adw.SwitchRow, _param: Any) -> None:
        """Handle the Expect rules enabled toggle."""
        self._mark_dirty()

    def _on_log_enabled_changed(self, _switch: Adw.SwitchRow, _param: Any) -> None:
        """Handle log enabled toggle."""
        self._mark_dirty()

    def _update_log_preview(self, *_args: Any) -> None:
        """Update log path preview."""
        pattern = self._log_pattern_entry.get_text() or "%n_%Y%m%d_%H%M%S.log"
        directory = self._log_dir_entry.get_text() or "~/.local/state/pac-manager/logs"
        # Simple preview without full resolution
        preview = f"{directory}/{pattern}"
        self._log_preview_row.set_subtitle(preview)

    def _populate_variables(self) -> None:
        """Populate variables list from connection and inherited variables."""
        # Clear existing
        for child in iter_children(self._variables_list):
            self._variables_list.remove(child)
        for child in iter_children(self._inherited_vars_list):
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
            row.set_subtitle(_("{} (inherited)").format(var.value))
        row.add_css_class("dim-label")
        row.set_activatable(False)
        self._inherited_vars_list.append(row)

    def _on_add_variable(self, _button: Gtk.Button) -> None:
        """Add a new variable."""
        dialog = EntryDialog.new(
            self,
            _("Add Variable"),
            _("Enter variable name:"),
            "",
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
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

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_edit_variable(self, _button: Gtk.Button, var: Variable) -> None:
        """Edit an existing variable."""
        dialog = EntryDialog.new(
            self,
            _("Edit Variable"),
            _("Enter new value for '{}':").format(var.name),
            var.value,
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                value = dialog.get_text().strip()
                var.value = value
                self._refresh_variables_list()
                self._mark_dirty()

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_remove_variable(self, _button: Gtk.Button, var: Variable) -> None:
        """Remove a variable."""
        dialog = alert_dialog(
            _("Remove Variable"),
            _("Are you sure you want to remove variable '{}'?").format(var.name),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._connection.variables = [v for v in self._connection.variables if v != var]
                self._refresh_variables_list()
                self._mark_dirty()

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_variable_secret_toggled(self, switch: Gtk.Switch, var: Variable) -> None:
        """Toggle secret status of a variable."""
        var.secret = switch.get_active()
        self._refresh_variables_list()
        self._mark_dirty()

    # -- List helpers (expect rules, commands, args, env) --------------------

    def _selected_list_index(self, listbox: Gtk.ListBox) -> int | None:
        """Index of the selected row in *listbox*, or ``None``.

        ``Gtk.ListBox`` has **no** ``get_index()`` (only ``get_row_at_index``),
        so the obvious one-liner raised ``AttributeError`` on every call. GTK
        swallows exceptions from signal handlers, so every Edit/Remove button
        that goes through here — expect rules, pre/post commands, extra args,
        environment variables — silently did nothing. Walk the children
        instead.
        """
        row = listbox.get_selected_row()
        if row is None:
            return None
        index = 0
        child: Gtk.Widget | None = listbox.get_first_child()
        while child is not None:
            if child is row:
                return index
            index += 1
            child = child.get_next_sibling()
        return None

    def _append_text_row(self, listbox: Gtk.ListBox, text: str) -> None:
        """Append a simple text row to *listbox*."""
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        box.set_margin_start(8)
        box.set_margin_end(8)
        label = Gtk.Label()
        label.set_text(text)
        label.set_halign(Gtk.Align.START)
        label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        label.set_hexpand(True)
        box.append(label)
        row.set_child(box)
        # Keep the source text on the row for _listbox_texts: Gtk.ListBoxRow
        # has no text API of its own.
        setattr(row, "_pac_text", text)  # noqa: B010
        listbox.append(row)

    def _listbox_texts(self, listbox: Gtk.ListBox) -> list[str]:
        """Return the stored texts of *listbox*'s rows, in order."""
        texts: list[str] = []
        index = 0
        row = listbox.get_row_at_index(index)
        while row is not None:
            texts.append(str(getattr(row, "_pac_text", "")))
            index += 1
            row = listbox.get_row_at_index(index)
        return texts

    def _variable_tokens(self) -> list[TokenSection]:
        """Token catalogue for the command prompts (plan §9.1).

        Built fresh per prompt: the Variables page can change while the
        editor is open, and the catalogue is a handful of names — cheap
        enough that caching would only risk staleness.
        """
        return sections_for_connection(self._connection, self._config_store)

    def _prompt_new_command(
        self,
        title: str,
        target: list[str],
        repopulate: Callable[[], None],
        tokens: Sequence[TokenSection] | None = None,
    ) -> None:
        """Prompt for a new command line and append it to *target*."""
        dialog = EntryDialog.new(
            self,
            title,
            _("Enter command:"),
            "",
            default_response="ok",
            close_response="cancel",
            tokens=tokens,
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                command = dialog.get_text().strip()
                if command:
                    target.append(command)
                    repopulate()
                    self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _prompt_edit_command(
        self,
        listbox: Gtk.ListBox,
        target: list[str],
        title: str,
        repopulate: Callable[[], None],
        tokens: Sequence[TokenSection] | None = None,
    ) -> None:
        """Edit the selected command line in *target*."""
        index = self._selected_list_index(listbox)
        if index is None or index >= len(target):
            self._show_toast(_("Select an entry first"))
            return
        current = target[index]
        dialog = EntryDialog.new(
            self,
            title,
            _("Edit command:"),
            current,
            default_response="ok",
            close_response="cancel",
            tokens=tokens,
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                target[index] = dialog.get_text().strip()
                repopulate()
                self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _confirm_removal(self, title: str, message: str, action: Callable[[], None]) -> None:
        """Ask for confirmation, then run *action*."""
        dialog = alert_dialog(
            title,
            message,
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                action()

        dialog.connect("response", on_response)
        dialog.present(self)

    # -- Expect rules list ---------------------------------------------------

    def _add_expect_rule_row(self, rule: ExpectRule, _index: int) -> None:
        """Add one row to the expect rules list."""
        send_preview = (rule.send or "").split("\n")[0]
        self._append_text_row(
            self._expect_rules_list,
            _("Expect: {pattern}  →  Send: {send}").format(
                pattern=rule.expect or _("(no pattern)"),
                send=send_preview or _("(nothing)"),
            ),
        )

    def _on_add_expect_rule(self, _button: Gtk.Button) -> None:
        """Add a new expect rule (prompt for the pattern)."""
        dialog = EntryDialog.new(
            self,
            _("Add Expect Rule"),
            _("Pattern to match (regex):"),
            "",
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                pattern = dialog.get_text().strip()
                if pattern:
                    self._connection.expect.rules.append(ExpectRule(expect=pattern, send=""))
                    self._populate_expect_rules()
                    self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_edit_expect_rule(self, _button: Gtk.Button) -> None:
        """Open the full expect rules editor for this connection."""
        if self._config_store is None:
            self._show_toast(_("Config store unavailable"))
            return

        from pac_manager.ui.editor.expect_editor import show_expect_editor

        show_expect_editor(
            self,
            self._config_store,
            self._connection.expect,
            on_save=self._on_expect_rules_saved,
            connection=self._connection,
        )

    def _on_expect_rules_saved(self, settings: ExpectSettings) -> None:
        """Apply rules saved from the expect rules editor."""
        self._connection.expect = settings
        self._populate_expect_rules()
        self._mark_dirty()

    def _on_remove_expect_rule(self, _button: Gtk.Button) -> None:
        """Remove the selected expect rule."""
        index = self._selected_list_index(self._expect_rules_list)
        if index is None or index >= len(self._connection.expect.rules):
            self._show_toast(_("Select an entry first"))
            return
        rule = self._connection.expect.rules[index]

        def remove() -> None:
            self._connection.expect.rules.remove(rule)
            self._populate_expect_rules()
            self._mark_dirty()

        self._confirm_removal(
            _("Remove Expect Rule"),
            _("Remove the rule matching '{pattern}'?").format(pattern=rule.expect or ""),
            remove,
        )

    # -- Pre/post command lists ------------------------------------------------

    def _add_pre_command_row(self, command: str) -> None:
        """Add one row to the pre-commands list."""
        self._append_text_row(self._pre_commands_list, command)

    def _add_post_command_row(self, command: str) -> None:
        """Add one row to the post-commands list."""
        self._append_text_row(self._post_commands_list, command)

    def _on_add_pre_command(self, _button: Gtk.Button) -> None:
        """Add a pre-connect command."""
        self._prompt_new_command(
            _("Add Pre-Command"),
            self._connection.commands.pre,
            self._populate_pre_commands,
            tokens=self._variable_tokens(),
        )

    def _on_edit_pre_command(self, _button: Gtk.Button) -> None:
        """Edit the selected pre-connect command."""
        self._prompt_edit_command(
            self._pre_commands_list,
            self._connection.commands.pre,
            _("Edit Pre-Command"),
            self._populate_pre_commands,
            tokens=self._variable_tokens(),
        )

    def _on_remove_pre_command(self, _button: Gtk.Button) -> None:
        """Remove the selected pre-connect command."""
        index = self._selected_list_index(self._pre_commands_list)
        if index is None or index >= len(self._connection.commands.pre):
            self._show_toast(_("Select an entry first"))
            return
        command = self._connection.commands.pre[index]

        def remove() -> None:
            self._connection.commands.pre.remove(command)
            self._populate_pre_commands()
            self._mark_dirty()

        self._confirm_removal(
            _("Remove Pre-Command"),
            _("Remove '{command}'?").format(command=command),
            remove,
        )

    def _on_add_post_command(self, _button: Gtk.Button) -> None:
        """Add a post-disconnect command."""
        self._prompt_new_command(
            _("Add Post-Command"),
            self._connection.commands.post,
            self._populate_post_commands,
            tokens=self._variable_tokens(),
        )

    def _on_edit_post_command(self, _button: Gtk.Button) -> None:
        """Edit the selected post-disconnect command."""
        self._prompt_edit_command(
            self._post_commands_list,
            self._connection.commands.post,
            _("Edit Post-Command"),
            self._populate_post_commands,
            tokens=self._variable_tokens(),
        )

    def _on_remove_post_command(self, _button: Gtk.Button) -> None:
        """Remove the selected post-disconnect command."""
        index = self._selected_list_index(self._post_commands_list)
        if index is None or index >= len(self._connection.commands.post):
            self._show_toast(_("Select an entry first"))
            return
        command = self._connection.commands.post[index]

        def remove() -> None:
            self._connection.commands.post.remove(command)
            self._populate_post_commands()
            self._mark_dirty()

        self._confirm_removal(
            _("Remove Post-Command"),
            _("Remove '{command}'?").format(command=command),
            remove,
        )

    # -- Extra args list --------------------------------------------------------

    def _add_extra_arg_row(self, arg: str) -> None:
        """Add one row to the extra args list."""
        self._append_text_row(self._extra_args_list, arg)

    def _on_add_extra_arg(self, _button: Gtk.Button) -> None:
        """Add an extra argument (never shell-split; one argv element)."""
        self._prompt_new_command(
            _("Add Extra Argument"),
            self._connection.options.extra_args,
            self._populate_extra_args,
        )

    def _on_edit_extra_arg(self, _button: Gtk.Button) -> None:
        """Edit the selected extra argument."""
        self._prompt_edit_command(
            self._extra_args_list,
            self._connection.options.extra_args,
            _("Edit Extra Argument"),
            self._populate_extra_args,
        )

    def _on_remove_extra_arg(self, _button: Gtk.Button) -> None:
        """Remove the selected extra argument."""
        index = self._selected_list_index(self._extra_args_list)
        if index is None or index >= len(self._connection.options.extra_args):
            self._show_toast(_("Select an entry first"))
            return
        arg = self._connection.options.extra_args[index]

        def remove() -> None:
            self._connection.options.extra_args.remove(arg)
            self._populate_extra_args()
            self._mark_dirty()

        self._confirm_removal(
            _("Remove Extra Argument"),
            _("Remove '{arg}'?").format(arg=arg),
            remove,
        )

    # -- Environment variables list ---------------------------------------------

    def _add_env_var_row(self, key: str, value: str) -> None:
        """Add one row to the environment variables list."""
        self._append_text_row(self._env_list, f"{key}={value}")

    def _on_add_env(self, _button: Gtk.Button) -> None:
        """Add an environment variable (NAME=VALUE)."""
        dialog = EntryDialog.new(
            self,
            _("Add Environment Variable"),
            _("Enter NAME=VALUE:"),
            "",
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                text = dialog.get_text().strip()
                if "=" not in text:
                    self._show_error(_("Enter the variable as NAME=VALUE"))
                else:
                    key, _sep, value = text.partition("=")
                    key = key.strip()
                    if not key:
                        self._show_error(_("Variable name is empty"))
                    else:
                        self._connection.options.env[key] = value.strip()
                        self._populate_env_vars()
                        self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_edit_env(self, _button: Gtk.Button) -> None:
        """Edit the selected environment variable."""
        index = self._selected_list_index(self._env_list)
        keys = list(self._connection.options.env.keys())
        if index is None or index >= len(keys):
            self._show_toast(_("Select an entry first"))
            return
        old_key = keys[index]
        old_value = self._connection.options.env[old_key]
        dialog = EntryDialog.new(
            self,
            _("Edit Environment Variable"),
            _("Enter NAME=VALUE:"),
            f"{old_key}={old_value}",
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                text = dialog.get_text().strip()
                if "=" not in text:
                    self._show_error(_("Enter the variable as NAME=VALUE"))
                else:
                    key, _sep, value = text.partition("=")
                    key = key.strip()
                    if not key:
                        self._show_error(_("Variable name is empty"))
                    else:
                        env = self._connection.options.env
                        if key != old_key:
                            del env[old_key]
                        env[key] = value.strip()
                        self._populate_env_vars()
                        self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_remove_env(self, _button: Gtk.Button) -> None:
        """Remove the selected environment variable."""
        index = self._selected_list_index(self._env_list)
        keys = list(self._connection.options.env.keys())
        if index is None or index >= len(keys):
            self._show_toast(_("Select an entry first"))
            return
        key = keys[index]

        def remove() -> None:
            del self._connection.options.env[key]
            self._populate_env_vars()
            self._mark_dirty()

        self._confirm_removal(
            _("Remove Environment Variable"),
            _("Remove '{key}'?").format(key=key),
            remove,
        )

    def _refresh_variables_list(self) -> None:
        """Refresh the variables list display."""
        self._populate_variables()

    def _populate_parent_groups(self) -> None:
        """Populate parent group dropdown from config store."""
        # Parallel list: model index -> parent id (None = Root).
        self._parent_group_ids: list[str | None] = [None]

        clear_string_list(self._parent_model)
        self._parent_model.append(_("Root"))

        if not self._config_store:
            return

        # Get all groups
        groups = [e for e in self._config_store.tree if e.kind == "group"]

        for group in groups:
            self._parent_model.append(group.name)
            self._parent_group_ids.append(group.id)

        # Show the current parent as selected.
        parent_id = self._connection.parent if self._connection else None
        if parent_id and parent_id in self._parent_group_ids:
            self._parent_combo.set_selected(self._parent_group_ids.index(parent_id))

    def _populate_cluster_switches(self, active_ids: list[str]) -> None:
        """Build one switch row per cluster and set the active ones."""
        # Clear previous rows (editor may be repopulated).
        for row in self._cluster_switches.values():
            self._cluster_group.remove(row)
        self._cluster_switches.clear()

        if not self._config_store:
            return

        active = set(active_ids)
        for cluster in self._config_store.config.clusters:
            row = Adw.SwitchRow()
            row.set_title(cluster.name)
            row.set_active(cluster.id in active)
            row.connect("notify::active", lambda *_: self._mark_dirty())
            self._cluster_group.add(row)
            self._cluster_switches[cluster.id] = row

        if not self._cluster_switches:
            row = Adw.ActionRow()
            row.set_title(_("No clusters defined"))
            row.set_subtitle(_("Create clusters via the Clusters editor"))
            row.set_activatable(False)
            self._cluster_group.add(row)

    def _show_discard_changes_dialog(self) -> None:
        """Show dialog to confirm discarding unsaved changes."""
        dialog = alert_dialog(
            _("Discard unsaved changes?"),
            _("You have unsaved changes. Do you want to discard them?"),
            [("cancel", _("Cancel")), ("discard", _("Discard")), ("save", _("Save"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="discard",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "discard":
                self._dirty = False
                self.close()
            elif response == "save" and self._validate_form():
                # Try to save
                self._collect_form_data()
                if self._on_save_callback:
                    self._on_save_callback(self._connection)
                # Clear dirty BEFORE close(): close() now runs the window's
                # close-request dirty guard, which would re-prompt otherwise.
                self._dirty = False
                self.close()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_save(self, _button: Gtk.Button) -> None:
        """Handle save button click.

        If a password was entered and the encrypted store is locked (or not yet
        created), the master-password dialog runs first; the save completes in
        its callback. Cancelling the dialog aborts the save (edits are kept).
        """
        if not self._validate_form():
            return
        # Port forwards (P4-11) are validated here rather than on every
        # keystroke — see _validate_forwards. The network timeout overrides
        # (2026-12-26) validate the same way (the password-prompt regex).
        if not self._validate_forwards():
            return
        if not self._validate_network():
            return

        if self._needs_master_password():
            store = self._password_store()

            def on_ready(ok: bool) -> None:
                if ok:
                    self._finalize_save()
                # not ok: master password cancelled/wrong — abort, keep edits

            ensure_for_save(self, store, on_ready)
            return

        self._finalize_save()

    def _finalize_save(self) -> None:
        self._collect_form_data()
        if self._on_save_callback:
            self._on_save_callback(self._connection)
        # Clear dirty BEFORE close(): close() runs the close-request dirty
        # guard (the window X / wm close), which would re-prompt otherwise.
        self._dirty = False
        self.close()

    def _password_store(self) -> Any:
        """The store passwords are saved to for the configured backend.

        This is the same store connect-time resolution reads from — the shared
        per-path encrypted instance for the encrypted backend, the Secret
        Service / KeePass store otherwise — so a password saved here is found
        when the connection is opened. Returns None for the non-persistent
        backends (memory/none/ask), where nothing is stored.
        """
        from pac_manager.ui.master_password import get_active_password_store

        return get_active_password_store(self._config_store)

    def _active_password(self) -> str:
        """The password entered for the current connection type (if any)."""
        for attr in ("_ssh_password_entry", "_rdp_password_entry", "_vnc_password_entry"):
            entry = getattr(self, attr, None)
            if entry is not None:
                try:
                    text = entry.get_text()
                except Exception:
                    text = ""
                if text:
                    return str(text)
        return ""

    def _needs_master_password(self) -> bool:
        store = self._password_store()
        from pac_manager.secrets.encrypted_store import EncryptedConfigStore

        # Only the encrypted backend is gated by a master password; the
        # keyring/KeePass stores need no unlock prompt.
        if not isinstance(store, EncryptedConfigStore):
            return False
        return bool(not store.is_unlocked() and self._active_password())

    def _save_password(self, conn_id: str, password: str) -> None:
        """Persist a connection password to the (unlocked) secret store."""
        store = self._password_store()
        if store is None:
            return
        from pac_manager.secrets.encrypted_store import EncryptedConfigStore

        # The encrypted store must be unlocked first (the master-password step
        # in _on_save does that); the other backends are ready to write.
        if isinstance(store, EncryptedConfigStore) and not store.is_unlocked():
            return
        try:
            store.set(f"pac-manager/{conn_id}/password", password)
        except Exception:
            log.warning("Failed to save password for %s", conn_id, exc_info=True)

    def _validate_form(self) -> bool:
        """Validate form data."""
        # Use the new validation with inline errors
        return self._validate_form_with_errors()

    def _validate_forwards(self) -> bool:
        """Check the port-forward rows and report the first problem (P4-11).

        Deliberately *not* part of :meth:`_validate_form_with_errors`: that
        runs on every keystroke (``_mark_dirty``), and a modal dialog per
        character would be unbearable. The rows are plain widgets rather than
        ``Adw.PreferencesRow``s, so there is no inline error label to hang a
        message on either — Save is where the problem is reported, naming the
        exact row and field.
        """
        try:
            self._collect_forwards()
        except ValidationError as exc:
            dialog = alert_dialog(
                _("Invalid Port Forward"),
                str(exc),
                [("ok", _("OK"))],
                suggested_response="ok",
                close_response="ok",
            )
            dialog.present(self)
            return False
        return True

    def _pattern_test_button(self, row: Adw.EntryRow, title: str) -> Gtk.Button:
        """A "Test…" suffix button opening the regex tester for *row*.

        Applying in the tester writes the pattern back into the row; the
        row's ``notify::text`` handler marks the form dirty, and Save runs
        the usual ``_build_network_settings`` validation.
        """
        button = Gtk.Button(label=_("Test…"))
        button.add_css_class("flat")
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(_("Open the regular-expression tester"))
        button.connect(
            "clicked",
            lambda _btn: show_regex_tester(
                title,
                pattern=row.get_text(),
                on_apply=lambda pattern: row.set_text(pattern),
                parent=self,
            ),
        )
        return button

    def _build_network_settings(self) -> NetworkSettings:
        """Build the per-connection NetworkSettings from the override fields.

        Returns an all-``None`` (inherit) override when the switch is off.
        Raises ``ValidationError`` for an invalid password prompt or connected
        pattern; the spin rows clamp their ranges, so the regexes are the only
        realistic failure. Used by both :meth:`_validate_network` (at save time)
        and ``_collect_form_data``.
        """
        if not self._network_override_switch.get_active():
            return NetworkSettings()
        prompt = self._net_password_prompt_row.get_text().strip()
        connected = self._net_connected_pattern_row.get_text().strip()
        return NetworkSettings(
            connect_timeout=int(self._net_connect_timeout_row.get_value()),
            server_alive_interval=int(self._net_alive_interval_row.get_value()),
            server_alive_count_max=int(self._net_alive_count_row.get_value()),
            password_prompt=prompt or None,
            connected_pattern=connected or None,
        )

    def _validate_network(self) -> bool:
        """Validate the network overrides at save time (not per keystroke)."""
        try:
            self._build_network_settings()
        except ValidationError as exc:
            dialog = alert_dialog(
                _("Invalid Network Settings"),
                str(exc),
                [("ok", _("OK"))],
                suggested_response="ok",
                close_response="ok",
            )
            dialog.present(self)
            return False
        return True

    def _collect_form_data(self) -> None:
        """Collect form data into connection object."""
        conn = self._connection

        # General
        conn.name = self._name_row.get_text().strip()

        # Parent group: map the combo selection through the parallel id list
        selected = self._parent_combo.get_selected()
        if 0 <= selected < len(self._parent_group_ids):
            conn.parent = self._parent_group_ids[selected]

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

        # Cluster membership
        conn.cluster_ids = [cid for cid, row in self._cluster_switches.items() if row.get_active()]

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
                # Password: stored encrypted in the secret store (never the
                # config). The store is already unlocked by _on_save's
                # master-password step when a password was entered.
                ssh_password = self._ssh_password_entry.get_text()
                if ssh_password:
                    self._save_password(conn.id, ssh_password)
                    conn.auth.password_secret = True

            elif conn_type == ConnectionType.RDP:
                conn.host = self._rdp_host_entry.get_text().strip()
                port_text = self._rdp_port_entry.get_text().strip()
                conn.port = int(port_text) if port_text else None
                conn.user = self._rdp_user_entry.get_text().strip() or None
                # Password is stored in the secret store (encrypted backend).
                rdp_password = self._rdp_password_entry.get_text()
                if rdp_password:
                    self._save_password(conn.id, rdp_password)
                conn.auth.password_secret = bool(rdp_password)

            elif conn_type == ConnectionType.VNC:
                conn.host = self._vnc_host_entry.get_text().strip()
                port_text = self._vnc_port_entry.get_text().strip()
                conn.port = int(port_text) if port_text else None
                # Password is stored in the secret store (encrypted backend).
                vnc_password = self._vnc_password_entry.get_text()
                if vnc_password:
                    self._save_password(conn.id, vnc_password)
                conn.auth.password_secret = bool(vnc_password)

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
        font_desc = self._terminal_font_button.get_font_desc()
        conn.terminal.font = font_desc.to_string() if font_desc else None
        # Map the combo index back to a theme NAME. It used to store the raw
        # index (an int), which failed validation on reload and quarantined the
        # whole config — a data-loss loop on every connection save.
        conn.terminal.theme = self._terminal_theme_names[self._terminal_theme_combo.get_selected()]
        scrollback_text = self._terminal_scrollback_entry.get_text().strip()
        conn.terminal.scrollback = int(scrollback_text) if scrollback_text else None
        conn.terminal.opacity = self._terminal_opacity_entry.get_value()

        # Automation
        conn.expect.enabled = self._expect_enabled_switch.get_active()
        # Expect rules are already in self._connection.expect.rules

        # Pre-commands
        conn.commands.pre = self._listbox_texts(self._pre_commands_list)

        # Post-commands
        conn.commands.post = self._listbox_texts(self._post_commands_list)

        # Proxy
        conn.proxy.type = list(ProxyType)[self._proxy_type_combo.get_selected()]
        if conn.proxy.type == ProxyType.JUMP:
            jump_selected = self._jump_combo.get_selected()
            if 0 <= jump_selected < len(self._jump_connection_ids):
                # proxy.jump is a connection id, mapped through the parallel
                # list built by _populate_jump_combo (the old code extracted
                # the host from the display text — wrong field, and it
                # crashed on an empty model).
                conn.proxy.jump = self._jump_connection_ids[jump_selected]
        else:
            conn.proxy.jump = None
        conn.proxy.command = self._proxy_command_entry.get_text().strip() or None

        # Network
        conn.wol.enabled = self._wol_enabled_switch.get_active()
        conn.wol.mac = self._wol_mac_entry.get_text().strip() or None
        conn.wol.broadcast = self._wol_broadcast_entry.get_text().strip() or "255.255.255.255"
        wol_port = self._wol_port_entry.get_text().strip()
        conn.wol.port = int(wol_port) if wol_port else 9
        # Port forwards (P4-11); already validated by _validate_form_with_errors.
        conn.forwards = self._collect_forwards()
        # Network timeout overrides (2026-12-26); validated by _validate_network.
        conn.network = self._build_network_settings()

        # Logging
        conn.logging.enabled = self._log_enabled_switch.get_active()
        conn.logging.directory = self._log_dir_entry.get_text().strip() or None
        conn.logging.pattern = self._log_pattern_entry.get_text().strip() or None
        conn.logging.header = self._log_timestamp_switch.get_active()
        # rotate_size_mb is a global setting
        log_rotate = self._log_rotate_entry.get_text().strip()
        if self._config_store:
            self._config_store.config.settings.logging.rotate_size_mb = (
                int(log_rotate) if log_rotate else 0
            )

        # Advanced
        conn.options.extra_args = self._listbox_texts(self._extra_args_list)
        env: dict[str, str] = {}
        for text in self._listbox_texts(self._env_list):
            if "=" in text:
                key, _, value = text.partition("=")
                key = key.strip()
                if key:
                    env[key] = value
        conn.options.env = env
        conn.options.open_in = list(OpenIn)[self._open_in_combo.get_selected()]
        conn.options.ask_before_close = self._ask_before_close_switch.get_active()
        conn.options.allow_local_commands = self._allow_local_cmds_switch.get_active()

        # Variables - already stored in self._connection.variables
        # No additional collection needed

    def _show_error(self, message: str) -> None:
        """Show error dialog."""
        dialog = alert_dialog(
            _("Validation Error"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
            destructive_response="ok",
        )
        dialog.present(self)

    def _show_toast(self, message: str) -> None:
        """Show a transient notice.

        Editors are dialogs without a toast overlay, so this falls back to a
        dismissible dialog; the message is also logged for debugging.
        """
        log.debug("editor notice: %s", message)
        dialog = alert_dialog(
            _("Notice"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
        )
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
    """Show the connection editor as an independent, non-modal window (the
    caller's *parent* is kept for API compatibility and dialog parenting)."""
    editor = ConnectionEditor(parent, config_store, connection, group_id, on_save)
    editor.present()
