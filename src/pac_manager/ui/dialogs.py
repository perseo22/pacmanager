"""About, shortcuts, and diagnostics dialogs (P2-09).

Provides:
- ``create_about_dialog`` / ``show_about_dialog`` for version/license/credits
- ``ShortcutsWindow`` generated from action definitions
- ``DiagnosticsDialog`` with config path, versions, external binaries,
  secret backend status, log path
"""

from __future__ import annotations

import logging
import platform
import shutil
import sys
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    close_on_escape,
    present_dialog,
    wrap_with_headerbar,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


def create_about_dialog(parent: Gtk.Window | None = None) -> Adw.AboutDialog:
    """Create and configure the about dialog."""
    dialog = Adw.AboutDialog()
    dialog.set_application_name(constants.APP_NAME)
    dialog.set_version(constants.VERSION)
    dialog.set_application_icon("org.pacmanager.PACManager")
    dialog.set_developer_name("David")
    dialog.set_website("https://github.com/david/pac-manager")
    dialog.set_issue_url("https://github.com/david/pac-manager/issues")
    dialog.set_license_type(Gtk.License.GPL_3_0)
    dialog.set_comments(_("A modern Linux connection manager"))
    dialog.set_copyright("© 2026 David")
    dialog.set_license(
        _("""This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see https://www.gnu.org/licenses/.""")
    )

    # Add translator credits
    dialog.add_credit_section(_("Translators"), ["David"])

    return dialog


def show_about_dialog(parent: Gtk.Window | None = None) -> None:
    """Create and show the about dialog."""
    dialog = create_about_dialog(parent)
    present_dialog(dialog, parent)


#: Human-readable key names for GTK accelerator tokens.
_ACCEL_KEY_NAMES: dict[str, str] = {
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
    "plus": "+",
    "minus": "-",
    "space": "Space",
    "Return": "Enter",
    "KP_Enter": "Enter",
    "Tab": "Tab",
    "Page_Up": "Page Up",
    "Page_Down": "Page Down",
}


def _format_accelerator(accel: str) -> str:
    """Render a GTK accelerator string ("<Primary><Shift>n") readably."""
    modifiers: list[str] = []
    rest = accel
    while rest.startswith("<"):
        end = rest.find(">")
        if end == -1:
            break
        token = rest[1:end]
        modifiers.append(
            {
                "Primary": "Ctrl",
                "Control": "Ctrl",
                "Shift": "Shift",
                "Alt": "Alt",
                "Super": "Super",
                "Meta": "Meta",
            }.get(token, token)
        )
        rest = rest[end + 1 :]
    key = _ACCEL_KEY_NAMES.get(rest, rest if len(rest) <= 2 else rest.replace("_", " "))
    return "+".join([*modifiers, key])


def _shortcut_row(label: str, description: str | None, accelerator: str) -> Adw.ActionRow:
    """One shortcuts row: action label, description and its accelerator."""
    row = Adw.ActionRow()
    row.set_title(str(label))
    if description:
        row.set_subtitle(str(description))
    accel_label = Gtk.Label(label=_format_accelerator(accelerator))
    accel_label.add_css_class("dim-label")
    accel_label.add_css_class("monospace")
    row.add_suffix(accel_label)
    return row


class ShortcutsWindow(Adw.Window):  # type: ignore[misc]
    """Keyboard shortcuts window generated from action definitions.

    Was a ``Gtk.ShortcutsWindow`` — those widgets were removed from GTK
    4.24 (constructing them raises ``TypeError``), so this is a plain,
    resizable, independent ``Adw.Window`` with the same sections, rendered
    as ``Adw.PreferencesGroup`` rows. Like the other content windows it
    closes from the X button or Escape.
    """

    def __init__(self, parent: Gtk.Window | None = None) -> None:
        super().__init__()
        self.set_title(_("Keyboard Shortcuts"))
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        # *parent* is accepted for API compatibility; the window is
        # independent (not transient-for/modular) like the other editors.
        self._build_sections()
        close_on_escape(self)

    def _build_sections(self) -> None:
        """Build shortcut sections from action definitions."""
        from pac_manager.ui import actions

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        app_group = Adw.PreferencesGroup()
        app_group.set_title(_("Application"))
        for defn in actions._APP_ACTIONS:
            if defn.accelerator:
                app_group.add(_shortcut_row(defn.label, defn.tooltip, defn.accelerator))
        content.append(app_group)

        win_group = Adw.PreferencesGroup()
        win_group.set_title(_("Window"))
        for defn in actions._WIN_ACTIONS:
            if defn.accelerator:
                win_group.add(_shortcut_row(defn.label, defn.tooltip, defn.accelerator))
        content.append(win_group)

        tab_group = Adw.PreferencesGroup()
        tab_group.set_title(_("Tabs"))
        for accel, title, subtitle in (
            ("<Primary>Page_Down", _("Next Tab"), _("Switch to next tab")),
            ("<Primary>Page_Up", _("Previous Tab"), _("Switch to previous tab")),
            ("<Primary>w", _("Close Tab"), _("Close the current tab")),
            ("<Primary><Shift>o", _("Tab Overview"), _("Show tab overview")),
        ):
            tab_group.add(_shortcut_row(title, subtitle, accel))
        content.append(tab_group)

        pane_group = Adw.PreferencesGroup()
        pane_group.set_title(_("Panes"))
        for accel, title, subtitle in (
            ("<Primary><Shift>d", _("Split Right"), _("Split pane horizontally")),
            ("<Primary><Shift>e", _("Split Down"), _("Split pane vertically")),
            ("<Primary><Shift>w", _("Close Pane"), _("Close focused pane")),
            ("<Primary>Tab", _("Next Pane"), _("Focus next pane")),
            ("<Primary><Shift>Tab", _("Previous Pane"), _("Focus previous pane")),
        ):
            pane_group.add(_shortcut_row(title, subtitle, accel))
        content.append(pane_group)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(content)
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        wrap_with_headerbar(self, scrolled)

    @staticmethod
    def show(parent: Gtk.Window | None = None) -> None:
        """Create and show the shortcuts window."""
        dialog = ShortcutsWindow(parent)
        dialog.present()


class DiagnosticsDialog(Adw.Window):  # type: ignore[misc]
    """Diagnostics window showing system and application information.

    A regular (resizable), independent, non-modal ``Adw.Window`` —
    libadwaita dialogs are fixed-size by design.
    """

    def __init__(
        self,
        config_store: ConfigStore,
        parent: Gtk.Window | None = None,
    ) -> None:
        super().__init__()
        self._config_store = config_store
        self._parent = parent
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Diagnostics"))

        self._build_content()
        close_on_escape(self)

    def _build_content(self) -> None:
        """Build the diagnostics content."""
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(content)
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)
        wrap_with_headerbar(self, scrolled)

        # Application info
        self._add_section(
            content,
            _("Application"),
            [
                (_("Name"), constants.APP_NAME),
                (_("Version"), constants.VERSION),
                (_("App ID"), constants.APP_ID),
                (_("Python"), platform.python_version()),
                (_("Platform"), f"{platform.system()} {platform.release()}"),
            ],
        )

        # Config info
        config_path = self._config_store.path
        config_exists = config_path.exists()
        config_size = config_path.stat().st_size if config_exists else 0
        self._add_section(
            content,
            _("Configuration"),
            [
                (_("Config file"), str(config_path)),
                (_("Exists"), _("Yes") if config_exists else _("No")),
                (_("Size"), f"{config_size} bytes"),
                (
                    _("Permissions"),
                    oct(config_path.stat().st_mode & 0o777) if config_exists else _("N/A"),
                ),
            ],
        )

        # External binaries
        binaries = [
            ("ssh", "ssh"),
            ("mosh", "mosh"),
            ("telnet", "telnet"),
            ("xfreerdp", "xfreerdp"),
            ("wlfreerdp", "wlfreerdp"),
            ("vncviewer", "vncviewer"),
            ("gvncviewer", "gvncviewer"),
            ("keepassxc-cli", "keepassxc-cli"),
        ]
        binary_rows = []
        for name, cmd in binaries:
            path = shutil.which(cmd)
            status = _("Found") if path else _("Missing")
            binary_rows.append((name, f"{status} ({path})" if path else _("Not in PATH")))
        self._add_section(content, _("External Binaries"), binary_rows)

        # Secret backend
        secrets = self._config_store.config.settings.secrets
        backend_name = secrets.backend.value
        self._add_section(
            content,
            _("Secret Backend"),
            [
                (_("Backend"), backend_name),
                (_("KeePass Database"), secrets.keepass.database or _("Not configured")),
                (_("KeePass Keyfile"), secrets.keepass.keyfile or _("Not configured")),
                (_("KeePass Entry Group"), secrets.keepass.entry_group),
                (
                    _("Legacy Blowfish Migrated"),
                    _("Yes") if secrets.migration.legacy_blowfish_done else _("No"),
                ),
            ],
        )

        # Logging
        logging_settings = self._config_store.config.settings.logging
        log_dir = logging_settings.directory or constants.state_dir() / "logs"
        self._add_section(
            content,
            _("Logging"),
            [
                (_("Enabled"), _("Yes") if logging_settings.enabled else _("No")),
                (_("Directory"), str(log_dir)),
                (_("Pattern"), logging_settings.filename_pattern),
                (_("Timestamp Lines"), _("Yes") if logging_settings.timestamp_lines else _("No")),
                (_("Rotate Size (MB)"), str(logging_settings.rotate_size_mb)),
            ],
        )

        # System info
        gtk_ver = ".".join(
            map(str, [Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()])
        )
        glib_ver = ".".join(
            str(part) for part in (GLib.MAJOR_VERSION, GLib.MINOR_VERSION, GLib.MICRO_VERSION)
        )
        self._add_section(
            content,
            _("System"),
            [
                (_("Python"), f"{sys.version.split()[0]} ({sys.executable})"),
                (_("GTK"), gtk_ver),
                (_("GLib"), glib_ver),
                (_("Architecture"), platform.machine()),
            ],
        )

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        copy_btn = Gtk.Button(label=_("Copy to Clipboard"))
        copy_btn.add_css_class("pac-primary")
        copy_btn.connect("clicked", self._on_copy_clicked)
        buttons.append(copy_btn)

        close_btn = Gtk.Button(label=_("Close"))
        close_btn.connect("clicked", lambda _: self.close())
        buttons.append(close_btn)

        content.append(buttons)

    def _add_section(self, container: Gtk.Box, title: str, rows: list[tuple[str, str]]) -> None:
        """Add a section with a title and key-value rows."""
        # Section header
        header = Gtk.Label()
        header.set_markup(f"<b>{title}</b>")
        header.set_halign(Gtk.Align.START)
        header.set_margin_top(12)
        header.set_margin_bottom(6)
        container.append(header)

        # Grid for key-value pairs
        grid = Gtk.Grid()
        grid.set_row_spacing(4)
        grid.set_column_spacing(12)
        grid.set_margin_start(12)
        grid.set_margin_end(12)
        grid.set_margin_bottom(6)

        for i, (key, value) in enumerate(rows):
            key_label = Gtk.Label()
            key_label.set_markup(f"<b>{key}:</b>")
            key_label.set_halign(Gtk.Align.START)
            key_label.set_selectable(True)
            grid.attach(key_label, 0, i, 1, 1)

            value_label = Gtk.Label()
            value_label.set_label(value)
            value_label.set_halign(Gtk.Align.START)
            value_label.set_selectable(True)
            value_label.set_wrap(True)
            value_label.set_wrap_mode(3)  # Pango.WrapMode.WORD_CHAR
            value_label.set_max_width_chars(60)
            grid.attach(value_label, 1, i, 1, 1)

        container.append(grid)

    def _on_copy_clicked(self, _button: Gtk.Button) -> None:
        """Copy diagnostics to clipboard."""
        # Build text representation
        lines = [f"{constants.APP_NAME} Diagnostics", "=" * 50, ""]

        # Re-collect all info
        lines.append(f"Application: {constants.APP_NAME} {constants.VERSION}")
        lines.append(f"Config: {self._config_store.path}")
        lines.append("")

        # Binary status
        lines.append("External Binaries:")
        binaries = [
            "ssh",
            "mosh",
            "telnet",
            "xfreerdp",
            "wlfreerdp",
            "vncviewer",
            "gvncviewer",
            "keepassxc-cli",
        ]
        for name in binaries:
            path = shutil.which(name)
            status = "Found" if path else "Missing"
            lines.append(f"  {name}: {status} ({path if path else 'Not in PATH'})")
        lines.append("")

        # Get clipboard
        clipboard = self.get_clipboard()
        clipboard.set("\n".join(lines))

        # Show toast on the window that opened this one. (get_root() returned
        # the dialog itself, which is never a PacManagerWindow, so the toast
        # never showed; the owner now comes from the stored parent — the
        # window is independent and not transient.)
        from pac_manager.ui.main_window import PacManagerWindow

        parent = self._parent or self.get_transient_for()
        if isinstance(parent, PacManagerWindow):
            parent.toast(_("Diagnostics copied to clipboard"))

    @staticmethod
    def show(config_store: ConfigStore, parent: Gtk.Window | None = None) -> None:
        """Create and show the diagnostics window (independent, non-modal)."""
        dialog = DiagnosticsDialog(config_store, parent)
        dialog.present()
