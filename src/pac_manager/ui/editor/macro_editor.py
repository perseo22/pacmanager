"""Macro editor (P7-03).

Provides a dialog for creating and editing macros with
validation, keybinding assignment, and confirmation options.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.model import (  # noqa: E402
    Macro,
    MacroScope,
    Variable,
)
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
    configure_dialog,
    wrap_with_headerbar,
)
from pac_manager.ui.variable_insert import (  # noqa: E402
    TokenSection,
    variable_menu_button,
    variable_sections,
)
from pac_manager.ui.widgets import iter_children, set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


@dataclass
class MacroEditData:
    """Data for a macro being edited."""

    macro: Macro
    is_new: bool = False


class MacroRow(Adw.ActionRow):  # type: ignore[misc]
    """A single macro row in the list."""

    def __init__(
        self,
        macro: Macro,
        *,
        index: int,
        on_edit: Callable[[Macro], None],
        on_remove: Callable[[Macro], None],
        on_move_up: Callable[[Macro], None],
        on_move_down: Callable[[Macro], None],
    ) -> None:
        super().__init__()
        self._macro = macro
        self._index = index

        # Title: macro name
        self.set_title(macro.name)
        self.set_subtitle(
            _(
                "Command: {command} | Scope: {scope} | "
                "Keybinding: {keybinding} | Confirm: {confirm}"
            ).format(
                command=macro.command[:50] + ("…" if len(macro.command) > 50 else ""),
                scope={
                    MacroScope.GLOBAL: _("Global"),
                    MacroScope.CONNECTION: _("Connection"),
                    MacroScope.CLUSTER: _("Cluster"),
                }[macro.scope],
                keybinding=macro.keybinding or _("(none)"),
                confirm=_("Yes") if macro.confirm else _("No"),
            )
        )

        # Move up button
        self._move_up_btn = Gtk.Button(icon_name="go-up-symbolic")
        self._move_up_btn.set_tooltip_text(_("Move up"))
        self._move_up_btn.connect("clicked", lambda _: on_move_up(macro))
        self.add_suffix(self._move_up_btn)

        # Move down button
        self._move_down_btn = Gtk.Button(icon_name="go-down-symbolic")
        self._move_down_btn.set_tooltip_text(_("Move down"))
        self._move_down_btn.connect("clicked", lambda _: on_move_down(macro))
        self.add_suffix(self._move_down_btn)

        # Edit button
        self._edit_btn = Gtk.Button(icon_name="edit-symbolic")
        self._edit_btn.set_tooltip_text(_("Edit macro"))
        self._edit_btn.connect("clicked", lambda _: on_edit(macro))
        self.add_suffix(self._edit_btn)

        # Remove button
        self._remove_btn = Gtk.Button(icon_name="list-remove-symbolic")
        self._remove_btn.add_css_class("destructive-action")
        self._remove_btn.set_tooltip_text(_("Remove macro"))
        self._remove_btn.connect("clicked", lambda _: on_remove(macro))
        self.add_suffix(self._remove_btn)

    @property
    def macro(self) -> Macro:
        return self._macro


class MacroEditor(Adw.Window):  # type: ignore[misc]
    """Macro editor window (regular, resizable; was a fixed-size dialog)."""

    def __init__(
        self,
        parent: Gtk.Window,
        config_store: ConfigStore,
        macros: list[Macro],
        on_save: Callable[[list[Macro]], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Macros"))

        self._config_store = config_store
        self._original_macros = macros
        self._on_save_callback: Callable[[list[Macro]], None] | None = on_save
        self._dirty = False

        # Working copy of macros
        self._macros = [
            Macro(
                id=m.id,
                name=m.name,
                command=m.command,
                scope=m.scope,
                keybinding=m.keybinding,
                confirm=m.confirm,
            )
            for m in macros
        ]

        self._build_ui()
        close_on_escape(self)
        self._populate_macros()
        self._connect_signals()

    def _build_ui(self) -> None:
        """Build the dialog UI."""
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Title
        title = Gtk.Label()
        title.set_markup("<b><big>{}</big></b>".format(_("Macros")))
        title.set_halign(Gtk.Align.START)
        content.append(title)

        # Description
        desc = Gtk.Label()
        desc.set_label(
            _(
                "Define reusable commands that can be sent to the focused terminal. "
                "Macros can be triggered from the Tools menu or via keybindings."
            )
        )
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        content.append(desc)

        # Macros list
        self._macros_group = Adw.PreferencesGroup()
        self._macros_group.set_title(_("Macros"))
        self._macros_group.set_description(_("Macros are evaluated in order; you can reorder them"))

        # Add macro button
        self._add_macro_btn = Gtk.Button(label=_("Add Macro"))
        self._add_macro_btn.add_css_class("pac-primary")
        self._add_macro_btn.connect("clicked", self._on_add_macro)
        self._macros_group.add(self._add_macro_btn)

        # Macros list
        self._macros_list = Gtk.ListBox()
        self._macros_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._macros_group.add(self._macros_list)

        content.append(self._macros_group)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: self.close())
        buttons.append(cancel_btn)

        self._save_btn = Gtk.Button(label=_("Save"))
        self._save_btn.add_css_class("pac-primary")
        self._save_btn.connect("clicked", self._on_save)
        buttons.append(self._save_btn)

        content.append(buttons)

        wrap_with_headerbar(self, content)

    def _connect_signals(self) -> None:
        """Connect signals for dirty tracking."""
        pass

    def _mark_dirty(self) -> None:
        """Mark the form as dirty."""
        self._dirty = True
        self._save_btn.set_sensitive(True)

    def _populate_macros(self) -> None:
        """Populate the macros list."""
        # Clear existing
        for child in iter_children(self._macros_list):
            self._macros_list.remove(child)

        for i, macro in enumerate(self._macros):
            self._add_macro_row(macro, i)

    def _add_macro_row(self, macro: Macro, index: int) -> None:
        """Add a macro row to the list."""
        row = MacroRow(
            macro,
            index=index,
            on_edit=self._on_edit_macro,
            on_remove=self._on_remove_macro,
            on_move_up=self._on_move_macro_up,
            on_move_down=self._on_move_macro_down,
        )
        self._macros_list.append(row)

    def _on_add_macro(self, _button: Gtk.Button) -> None:
        """Add a new macro."""
        dialog = MacroDialog(
            self, _("Add Macro"), global_variables=self._config_store.config.global_variables
        )
        dialog.present(self)

    def _on_edit_macro(self, macro: Macro) -> None:
        """Edit an existing macro."""
        dialog = MacroDialog(
            self,
            _("Edit Macro"),
            macro,
            global_variables=self._config_store.config.global_variables,
        )
        dialog.present(self)

    def _on_remove_macro(self, macro: Macro) -> None:
        """Remove a macro with confirmation."""
        dialog = alert_dialog(
            _("Remove Macro"),
            _("Are you sure you want to remove this macro?"),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._macros.remove(macro)
                self._populate_macros()
                self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_move_macro_up(self, macro: Macro) -> None:
        """Move a macro up in the list."""
        macros = self._macros
        idx = macros.index(macro)
        if idx > 0:
            macros[idx], macros[idx - 1] = macros[idx - 1], macros[idx]
            self._populate_macros()
            self._mark_dirty()

    def _on_move_macro_down(self, macro: Macro) -> None:
        """Move a macro down in the list."""
        macros = self._macros
        idx = macros.index(macro)
        if idx < len(macros) - 1:
            macros[idx], macros[idx + 1] = macros[idx + 1], macros[idx]
            self._populate_macros()
            self._mark_dirty()

    def _on_save(self, _button: Gtk.Button) -> None:
        """Handle save button click."""
        if self._on_save_callback:
            self._on_save_callback(self._macros)
        self.close()


class MacroDialog(Adw.Dialog):  # type: ignore[misc]
    """Dialog for adding/editing a single macro."""

    # None for a new macro (the model rejects empty drafts; _on_save builds
    # the Macro from the form entries).
    _macro: Macro | None

    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        macro: Macro | None = None,
        global_variables: Sequence[Variable] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 500, 400)
        self.set_title(title)

        self._original_macro = macro
        self._is_new = macro is None
        self._on_save_callback: Callable[[Macro], None] | None = None
        # P5-13: macros are global (not tied to a connection), so at runtime
        # their command is expanded with the global variables and the literal
        # set — there are no <V:> connection variables to offer.
        self._tokens: list[TokenSection] = variable_sections(None, global_variables or [])

        # Working copy. The Macro model requires non-empty id/name/command,
        # so a new macro has no working copy; _populate_form handles None and
        # _on_save builds the Macro from the entries (generating an id).
        if macro:
            self._macro = Macro(
                id=macro.id,
                name=macro.name,
                command=macro.command,
                scope=macro.scope,
                keybinding=macro.keybinding,
                confirm=macro.confirm,
            )
        else:
            self._macro = None

        self._build_ui()
        self._populate_form()

    def _build_ui(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Adw rows are GtkListBoxRow subclasses: they live in a preferences
        # group (which brings its own list box), never in the plain box.
        group = Adw.PreferencesGroup()
        content.append(group)

        # ID (only for new macros)
        self._id_entry = Adw.EntryRow()
        self._id_entry.set_title(_("ID"))
        set_placeholder(self._id_entry, _("Unique identifier (auto-generated if empty)"))
        group.add(self._id_entry)

        # Name
        self._name_entry = Adw.EntryRow()
        self._name_entry.set_title(_("Name"))
        set_placeholder(self._name_entry, _("Display name in the menu"))
        group.add(self._name_entry)

        # Command
        self._command_entry = Adw.EntryRow()
        self._command_entry.set_title(_("Command"))
        set_placeholder(
            self._command_entry, _("Command to send to the terminal (supports variable expansion)")
        )
        # P5-13: macro commands are expanded at run time, so offer the tokens.
        self._command_entry.add_suffix(variable_menu_button(self._command_entry, self._tokens))
        group.add(self._command_entry)

        # Scope
        self._scope_combo = Adw.ComboRow()
        self._scope_combo.set_title(_("Scope"))
        self._scope_combo.set_subtitle(_("Where this macro is available"))
        scope_labels = [
            _("Global"),
            _("Connection"),
            _("Cluster"),
        ]
        self._scope_combo.set_model(Gtk.StringList.new(scope_labels))
        group.add(self._scope_combo)

        # Keybinding
        self._keybinding_entry = Adw.EntryRow()
        self._keybinding_entry.set_title(_("Keybinding"))
        # Angle brackets escaped: libadwaita parses row subtitles as markup.
        set_placeholder(
            self._keybinding_entry,
            _("Optional accelerator (e.g. &lt;Primary&gt;F1, &lt;Shift&gt;F2)"),
        )
        group.add(self._keybinding_entry)

        # Confirm
        self._confirm_switch = Adw.SwitchRow()
        self._confirm_switch.set_title(_("Confirm before executing"))
        self._confirm_switch.set_subtitle(_("Show a confirmation dialog with the expanded command"))
        group.add(self._confirm_switch)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: self.close())
        buttons.append(cancel_btn)

        self._save_btn = Gtk.Button(label=_("Save"))
        self._save_btn.add_css_class("pac-primary")
        self._save_btn.connect("clicked", self._on_save)
        buttons.append(self._save_btn)

        content.append(buttons)

        self.set_child(content)

    def _populate_form(self) -> None:
        """Populate form with macro data (empty fields for a new macro)."""
        macro = self._macro

        if macro is None:
            self._id_entry.set_text("")
            self._name_entry.set_text("")
            self._command_entry.set_text("")
            self._scope_combo.set_selected(0)
            self._keybinding_entry.set_text("")
            self._confirm_switch.set_active(True)
            return

        self._id_entry.set_text(macro.id)
        self._name_entry.set_text(macro.name)
        self._command_entry.set_text(macro.command)
        self._scope_combo.set_selected(list(MacroScope).index(macro.scope))
        self._keybinding_entry.set_text(macro.keybinding or "")
        self._confirm_switch.set_active(macro.confirm)

    def _on_save(self, _button: Gtk.Button) -> None:
        """Save the macro."""
        id_text = self._id_entry.get_text().strip()
        name = self._name_entry.get_text().strip()
        command = self._command_entry.get_text()
        scope = list(MacroScope)[self._scope_combo.get_selected()]
        keybinding = self._keybinding_entry.get_text().strip() or None
        confirm = self._confirm_switch.get_active()

        if not name:
            self._show_error(_("Name is required"))
            return

        if not command:
            self._show_error(_("Command is required"))
            return

        # Generate ID if empty
        if not id_text:
            import uuid

            id_text = "m" + uuid.uuid4().hex[:7]

        macro = Macro(
            id=id_text,
            name=name,
            command=command,
            scope=scope,
            keybinding=keybinding,
            confirm=confirm,
        )

        # Call save callback
        if self._on_save_callback:
            self._on_save_callback(macro)

        self.close()

    def _show_error(self, message: str) -> None:
        """Show an error dialog."""
        dialog = alert_dialog(
            _("Error"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
        )
        dialog.present(self)


def show_macro_editor(
    parent: Gtk.Window,
    config_store: ConfigStore,
    macros: list[Macro],
    on_save: Callable[[list[Macro]], None] | None = None,
) -> None:
    """Show the Macro editor as an independent, non-modal window."""
    editor = MacroEditor(parent, config_store, macros, on_save)
    editor.present()
