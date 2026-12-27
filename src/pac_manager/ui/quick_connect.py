"""Quick Connect dialog (P3-13).

Allows opening an ad-hoc connection without saving a profile.
Supports SSH, Local Shell, RDP, VNC, Telnet, MOSH, and Custom Command.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, GObject, Gtk  # noqa: E402

from pac_manager.core.model import AuthMethod, ConnectionType  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    alert_dialog,
    configure_dialog,
    present_dialog,
)
from pac_manager.ui.widgets import iter_children, set_placeholder  # noqa: E402  # noqa: E402
from pac_manager.util.test_connection import (  # noqa: E402
    ConnectionTester,
    TestResult,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


class QuickConnectDialog(Adw.Dialog):  # type: ignore[misc]
    """Quick Connect dialog for ad-hoc connections."""

    def __init__(
        self,
        parent: Gtk.Window | None = None,
        config_store: ConfigStore | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 480, 500)
        self.set_title(_("Quick Connect"))

        self._config_store = config_store
        self._result: dict[str, Any] | None = None
        self._on_closed = on_closed
        self._closed_notified = False

        self._build_content()

    def close(self) -> None:
        """Close the dialog and notify the owner exactly once.

        ``Adw.Dialog`` has no ``close`` signal, so the notification lives on
        the close path itself (Cancel button and the connect flow both go
        through here).
        """
        super().close()
        if not self._closed_notified:
            self._closed_notified = True
            if self._on_closed is not None:
                self._on_closed()

    def _build_content(self) -> None:
        """Build the dialog content."""
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Description
        desc = Gtk.Label()
        desc.set_markup(
            _(
                "<b>Quick Connect</b>\n\n"
                "Enter connection details to open an ad-hoc session. "
                'These settings will not be saved unless you check "Save as connection".'
            )
        )
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        content.append(desc)

        # Connection type and the type-specific fields live in one
        # preferences group: Adw rows are GtkListBoxRow subclasses and must
        # never sit in a plain box (bare rows misrender and trip focus
        # assertions). Rows that do not apply to the current type are hidden.
        self._fields_group = Adw.PreferencesGroup()
        content.append(self._fields_group)

        # Connection type
        self._type_combo = Adw.ComboRow()
        self._type_combo.set_title(_("Connection Type"))
        self._type_combo.set_subtitle(_("Select the type of connection"))

        type_model = Gtk.StringList()
        for conn_type in ConnectionType:
            if conn_type == ConnectionType.COMMAND:
                type_model.append(_("Custom Command"))
            else:
                type_model.append(conn_type.value.upper())
        self._type_combo.set_model(type_model)
        self._type_combo.set_selected(0)  # SSH by default
        self._type_combo.connect("notify::selected", self._on_type_changed)
        self._fields_group.add(self._type_combo)

        # Rows keyed by the field set they belong to, for visibility toggling
        self._type_rows: dict[str, list[Adw.PreferencesRow]] = {
            "ssh": [],
            "rdp": [],
            "vnc": [],
            "command": [],
        }

        # SSH/Local/MOSH/Telnet/Command fields
        self._build_ssh_fields()
        self._build_rdp_fields()
        self._build_vnc_fields()
        self._build_command_fields()

        # Apply the initial type's visibility (set_selected above happened
        # before the signal was connected).
        self._update_type_row_visibility()

        # Save as connection checkbox
        self._save_check = Gtk.CheckButton()
        self._save_check.set_label(_("Save as connection"))
        self._save_check.set_halign(Gtk.Align.START)
        self._save_check.set_margin_top(12)
        content.append(self._save_check)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: self.close())
        buttons.append(cancel_btn)

        test_btn = Gtk.Button(label=_("Test"))
        test_btn.connect("clicked", self._on_test)
        buttons.append(test_btn)

        connect_btn = Gtk.Button(label=_("Connect"))
        connect_btn.add_css_class("pac-primary")
        connect_btn.connect("clicked", self._on_connect)
        buttons.append(connect_btn)

        content.append(buttons)

        self.set_child(content)

        # Test state
        self._test_in_progress = False
        self._test_tester: ConnectionTester | None = None

    def _build_ssh_fields(self) -> None:
        """Build fields for SSH/Local/MOSH/Telnet connections."""
        rows = self._type_rows["ssh"]

        def add(row: Adw.PreferencesRow) -> None:
            self._fields_group.add(row)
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
        self._auth_combo.set_selected(0)  # Password by default
        add(self._auth_combo)

        # Key file (only for key auth)
        self._key_file_entry = Adw.EntryRow()
        self._key_file_entry.set_title(_("Key File"))
        set_placeholder(self._key_file_entry, _("e.g., ~/.ssh/id_ed25519"))
        add(self._key_file_entry)

    def _build_rdp_fields(self) -> None:
        """Build fields for RDP connections."""
        rows = self._type_rows["rdp"]

        def add(row: Adw.PreferencesRow) -> None:
            self._fields_group.add(row)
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

        # Password (for RDP) — masked entry, matching the connection editor
        self._rdp_password_entry = Adw.PasswordEntryRow()
        self._rdp_password_entry.set_title(_("Password"))
        set_placeholder(self._rdp_password_entry, _("Enter password"))
        if hasattr(self._rdp_password_entry, "set_show_peek_icon"):
            self._rdp_password_entry.set_show_peek_icon(True)
        add(self._rdp_password_entry)

    def _build_vnc_fields(self) -> None:
        """Build fields for VNC connections."""
        rows = self._type_rows["vnc"]

        def add(row: Adw.PreferencesRow) -> None:
            self._fields_group.add(row)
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

        # Password (optional) — masked entry
        self._vnc_password_entry = Adw.PasswordEntryRow()
        self._vnc_password_entry.set_title(_("Password (optional)"))
        set_placeholder(self._vnc_password_entry, _("Leave empty if no password"))
        if hasattr(self._vnc_password_entry, "set_show_peek_icon"):
            self._vnc_password_entry.set_show_peek_icon(True)
        add(self._vnc_password_entry)

    def _build_command_fields(self) -> None:
        """Build fields for Custom Command connections."""
        rows = self._type_rows["command"]

        def add(row: Adw.PreferencesRow) -> None:
            self._fields_group.add(row)
            rows.append(row)

        # Command
        self._command_entry = Adw.EntryRow()
        self._command_entry.set_title(_("Command"))
        set_placeholder(self._command_entry, _("e.g., docker exec -it mycontainer /bin/bash"))
        add(self._command_entry)

    def _update_type_row_visibility(self) -> None:
        """Show only the rows that apply to the current connection type."""
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)
        if selected >= len(conn_types):
            return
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

    def _on_type_changed(self, _combo: Adw.ComboRow, _param: GObject.ParamSpec | None) -> None:
        """Handle connection type change."""
        self._update_type_row_visibility()

    def _on_connect(self, _button: Gtk.Button) -> None:
        """Handle connect button click."""
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)

        if selected >= len(conn_types):
            return

        conn_type = conn_types[selected]

        # Build connection dict
        result = {
            "type": conn_type.value,
            "save": self._save_check.get_active(),
        }

        if conn_type in (
            ConnectionType.SSH,
            ConnectionType.LOCAL,
            ConnectionType.TELNET,
            ConnectionType.MOSH,
        ):
            host = self._host_entry.get_text().strip()
            if not host:
                self._show_error(_("Host is required"))
                return
            result["host"] = host

            port_text = self._port_entry.get_text().strip()
            if port_text:
                try:
                    result["port"] = int(port_text)
                except ValueError:
                    self._show_error(_("Port must be a number"))
                    return

            user = self._user_entry.get_text().strip()
            if user:
                result["user"] = user

            auth_method = list(AuthMethod)[self._auth_combo.get_selected()]
            result["auth_method"] = auth_method.value

            if auth_method == AuthMethod.KEY:
                key_file = self._key_file_entry.get_text().strip()
                if key_file:
                    result["key_file"] = key_file

        elif conn_type == ConnectionType.RDP:
            host = self._rdp_host_entry.get_text().strip()
            if not host:
                self._show_error(_("Host is required"))
                return
            result["host"] = host

            port_text = self._rdp_port_entry.get_text().strip()
            if port_text:
                try:
                    result["port"] = int(port_text)
                except ValueError:
                    self._show_error(_("Port must be a number"))
                    return

            user = self._rdp_user_entry.get_text().strip()
            if user:
                result["user"] = user

            password = self._rdp_password_entry.get_text()
            if password:
                result["password"] = password

        elif conn_type == ConnectionType.VNC:
            host = self._vnc_host_entry.get_text().strip()
            if not host:
                self._show_error(_("Host is required"))
                return
            result["host"] = host

            port_text = self._vnc_port_entry.get_text().strip()
            if port_text:
                try:
                    result["port"] = int(port_text)
                except ValueError:
                    self._show_error(_("Port must be a number"))
                    return

            password = self._vnc_password_entry.get_text()
            if password:
                result["password"] = password

        elif conn_type == ConnectionType.COMMAND:
            command = self._command_entry.get_text().strip()
            if not command:
                self._show_error(_("Command is required"))
                return
            result["command"] = command

        self._result = result
        self.close()

    def _on_test(self, _button: Gtk.Button) -> None:
        """Handle test button click - test the connection asynchronously."""
        if self._test_in_progress:
            return

        # Build connection dict from current form state
        selected = self._type_combo.get_selected()
        conn_types = list(ConnectionType)

        if selected >= len(conn_types):
            return

        conn_type = conn_types[selected]

        # Build connection kwargs based on type
        kwargs: dict[str, Any] = {}

        if conn_type in (
            ConnectionType.SSH,
            ConnectionType.LOCAL,
            ConnectionType.TELNET,
            ConnectionType.MOSH,
        ):
            host = self._host_entry.get_text().strip()
            if not host:
                self._show_error(_("Host is required"))
                return
            kwargs["host"] = host

            port_text = self._port_entry.get_text().strip()
            if port_text:
                try:
                    kwargs["port"] = int(port_text)
                except ValueError:
                    self._show_error(_("Port must be a number"))
                    return

            user = self._user_entry.get_text().strip()
            if user:
                kwargs["user"] = user

            auth_method = list(AuthMethod)[self._auth_combo.get_selected()]
            kwargs["auth_method"] = auth_method.value

            if auth_method == AuthMethod.KEY:
                key_file = self._key_file_entry.get_text().strip()
                if key_file:
                    kwargs["key_file"] = key_file

        elif conn_type == ConnectionType.RDP:
            host = self._rdp_host_entry.get_text().strip()
            if not host:
                self._show_error(_("Host is required"))
                return
            kwargs["host"] = host

            port_text = self._rdp_port_entry.get_text().strip()
            if port_text:
                try:
                    kwargs["port"] = int(port_text)
                except ValueError:
                    self._show_error(_("Port must be a number"))
                    return

            user = self._rdp_user_entry.get_text().strip()
            if user:
                kwargs["user"] = user

            password = self._rdp_password_entry.get_text()
            if password:
                kwargs["password"] = password

        elif conn_type == ConnectionType.VNC:
            host = self._vnc_host_entry.get_text().strip()
            if not host:
                self._show_error(_("Host is required"))
                return
            kwargs["host"] = host

            port_text = self._vnc_port_entry.get_text().strip()
            if port_text:
                try:
                    kwargs["port"] = int(port_text)
                except ValueError:
                    self._show_error(_("Port must be a number"))
                    return

            password = self._vnc_password_entry.get_text()
            if password:
                kwargs["password"] = password

        elif conn_type == ConnectionType.COMMAND:
            command = self._command_entry.get_text().strip()
            if not command:
                self._show_error(_("Command is required"))
                return
            kwargs["command"] = command

        # Start async test. The probe timeout honours the configured
        # behavior.test_timeout (2026-12-26: previously a hard-coded 10 s).
        self._test_in_progress = True
        test_timeout = 10.0
        if self._config_store is not None:
            with contextlib.suppress(AttributeError, TypeError, ValueError):
                test_timeout = float(self._config_store.config.settings.behavior.test_timeout)
        self._test_tester = ConnectionTester(timeout=test_timeout)

        # Disable test button during test
        test_btn = _button
        test_btn.set_sensitive(False)
        test_btn.set_label(_("Testing..."))

        # Run test in background thread
        def run_test() -> None:
            tester = self._test_tester
            if tester is None:
                return
            try:
                result = tester.test_connection(conn_type, **kwargs)
                # Update UI on main thread
                GObject.idle_add(self._on_test_complete, result)
            except Exception as e:
                log.exception("Error in test thread")
                GObject.idle_add(self._on_test_error, str(e))

        thread = threading.Thread(target=run_test, daemon=True)
        thread.start()

    def _on_test_complete(self, result: TestResult) -> None:
        """Handle test completion on main thread."""
        self._test_in_progress = False
        self._test_tester = None

        # Re-enable test button
        test_label = _("Test")
        testing_label = _("Testing...")
        for child in iter_children(self.get_child().get_last_child()):
            if isinstance(child, Gtk.Box):
                for btn in iter_children(child):
                    label = btn.get_label()
                    if isinstance(btn, Gtk.Button) and label in (test_label, testing_label):
                        btn.set_sensitive(True)
                        btn.set_label(test_label)
                        break

        if result.success:
            self._show_info(_("Test Successful"), result.message)
        else:
            self._show_error(result.message)

    def _on_test_error(self, error_msg: str) -> None:
        """Handle test error on main thread."""
        self._test_in_progress = False
        self._test_tester = None

        # Re-enable test button
        test_label = _("Test")
        testing_label = _("Testing...")
        for child in iter_children(self.get_child().get_last_child()):
            if isinstance(child, Gtk.Box):
                for btn in iter_children(child):
                    label = btn.get_label()
                    if isinstance(btn, Gtk.Button) and label in (test_label, testing_label):
                        btn.set_sensitive(True)
                        btn.set_label(test_label)
                        break

        self._show_error(_("Test error: {}").format(error_msg))

    def _show_info(self, title: str, message: str) -> None:
        """Show info message."""
        dialog = alert_dialog(
            title,
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
        )
        dialog.present(self)

    def _show_error(self, message: str) -> None:
        """Show error message."""
        dialog = alert_dialog(
            _("Error"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
            destructive_response="ok",
        )
        dialog.present(self)

    def get_result(self) -> dict[str, Any] | None:
        """Return the connection result if dialog was confirmed."""
        return self._result


def show_quick_connect_dialog(
    parent: Gtk.Window | None = None,
    config_store: ConfigStore | None = None,
) -> dict[str, Any] | None:
    """Show the quick connect dialog and return the result."""
    dialog = QuickConnectDialog(parent, config_store)
    present_dialog(dialog, parent)
    # Note: In GTK4, dialog is async. The result is stored and can be retrieved
    # via a callback. For simplicity, we return None here and use a callback pattern.
    return None


def show_quick_connect_dialog_async(
    parent: Gtk.Window | None = None,
    config_store: ConfigStore | None = None,
    callback: Callable[[dict[str, Any] | None], None] | None = None,
) -> None:
    """Show the quick connect dialog asynchronously with a callback."""

    def on_closed() -> None:
        if callback:
            callback(dialog.get_result())

    dialog = QuickConnectDialog(parent, config_store, on_closed=on_closed)
    present_dialog(dialog, parent)
