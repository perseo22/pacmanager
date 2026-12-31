"""Group editor window (P5-04).

Provides a window for creating and editing group profiles with
General, Variables, and Defaults pages using ``Gtk.StackSidebar`` +
``Gtk.Stack`` inside a plain ``Adw.Window`` (D7: content windows are
independent, non-modal, non-transient).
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
    Group,
    GroupDefaults,
    TerminalOverrides,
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


class GroupEditor(Adw.Window):  # type: ignore[misc]
    """Group editor window for creating/editing groups.

    A regular (resizable) ``Adw.Window`` — libadwaita dialogs are fixed-size
    by design; shown modal and transient-for the parent window.
    """

    def __init__(
        self,
        parent: Gtk.Window,
        config_store: ConfigStore,
        group: Group | None = None,
        parent_group_id: str | None = None,
        on_save: Callable[[Group], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, TALL_CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Group Editor"))

        self._config_store = config_store
        self._original_group = group
        self._parent_group_id = parent_group_id or (group.parent if group else None)
        self._on_save_callback: Callable[[Group], None] | None = on_save
        self._is_new = group is None
        self._dirty = False

        # Build the group object being edited
        if group:
            self._group = Group(
                id=group.id,
                name=group.name,
                parent=group.parent,
                position=group.position,
                description=group.description,
                icon=group.icon,
                color=group.color,
                expanded=group.expanded,
                variables=list(group.variables),
                defaults=GroupDefaults(
                    user=group.defaults.user,
                    port=group.defaults.port,
                    terminal=TerminalOverrides(
                        inherit=group.defaults.terminal.inherit
                        if group.defaults.terminal
                        else True,
                        font=group.defaults.terminal.font if group.defaults.terminal else None,
                        theme=group.defaults.terminal.theme if group.defaults.terminal else None,
                        scrollback=group.defaults.terminal.scrollback
                        if group.defaults.terminal
                        else None,
                    )
                    if group.defaults.terminal
                    else None,
                ),
            )
        else:
            # New group: the model requires a non-empty name, so the draft
            # starts with a translatable placeholder the user replaces.
            self._group = Group(
                id=uuid.uuid4().hex,
                name=_("New Group"),
                parent=self._parent_group_id,
                expanded=True,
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
            title_text = _("Create New Group")
        else:
            title_text = _("Edit Group: {name}").format(name=self._group.name)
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

        # Variables page
        self._build_variables_page()
        self._add_page(self._variables_page, "variables")

        # Defaults page
        self._build_defaults_page()
        self._add_page(self._defaults_page, "defaults")

        wrap_with_headerbar(self, content)

        # Initialize form with group data
        self._populate_form()

        # Watch for changes
        self._connect_signals()

    def _add_page(self, page: Adw.PreferencesPage, name: str) -> None:
        """Add a built preferences page to the navigable stack.

        Uses ``add_titled``: the ``add_titled_with_icon`` variant no longer
        exists in GTK 4.24, so sidebar entries show titles only.
        """
        self._pages_stack.add_titled(page, name, page.get_title() or name)

    def _on_cancel_clicked(self, _button: Gtk.Button) -> None:
        """Cancel button: confirm before discarding unsaved changes.

        ``Adw.Dialog`` has no ``close-request`` signal, so the dirty check
        lives on the Cancel button (the only user-initiated close path).
        """
        if self._dirty:
            self._show_discard_changes_dialog()
            return
        self.close()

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
                    self._on_save_callback(self._group)
                self.close()

        dialog.connect("response", on_response)
        dialog.present(self)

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
        set_placeholder(self._name_row, _("e.g., Production Servers"))
        self._general_group.add(self._name_row)

        # Parent group dropdown
        self._parent_combo = Adw.ComboRow()
        self._parent_combo.set_title(_("Parent Group"))
        self._parent_combo.set_subtitle(_("Select the parent group"))
        self._parent_model = Gtk.StringList()
        self._parent_model.append(_("Root"))
        self._parent_combo.set_model(self._parent_model)
        self._general_group.add(self._parent_combo)

        # Icon
        self._icon_entry = Adw.EntryRow()
        self._icon_entry.set_title(_("Icon"))
        set_placeholder(self._icon_entry, _("e.g., folder-symbolic, server-symbolic"))
        self._icon_pick_button = attach_icon_picker(self._icon_entry, _("Pick icon…"))
        self._general_group.add(self._icon_entry)

        # Color
        self._color_entry = Adw.EntryRow()
        self._color_entry.set_title(_("Color"))
        set_placeholder(self._color_entry, _("CSS color (e.g., #ff0000, red)"))
        self._color_pick_button = attach_color_picker(self._color_entry, _("Pick color…"))
        self._general_group.add(self._color_entry)

        # Expanded state
        self._expanded_switch = Adw.SwitchRow()
        self._expanded_switch.set_title(_("Expanded by Default"))
        self._expanded_switch.set_subtitle(_("Show this group expanded when the tree loads"))
        self._general_group.add(self._expanded_switch)

        # Description
        self._description_entry = Adw.EntryRow()
        self._description_entry.set_title(_("Description"))
        set_placeholder(self._description_entry, _("Optional description"))
        self._general_group.add(self._description_entry)

    def _build_variables_page(self) -> None:
        """Build the Variables page with add/remove/reorder, secret toggle."""
        self._variables_page = Adw.PreferencesPage()
        self._variables_page.set_title(_("Variables"))
        self._variables_page.set_icon_name("preferences-system-symbolic")

        # Variables list group
        self._variables_group = Adw.PreferencesGroup()
        self._variables_group.set_title(_("Group Variables"))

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

    def _build_defaults_page(self) -> None:
        """Build the Defaults page with inherit tri-state for user, port, terminal."""
        self._defaults_page = Adw.PreferencesPage()
        self._defaults_page.set_title(_("Defaults"))
        self._defaults_page.set_icon_name("preferences-other-symbolic")

        # Default User group
        user_group = Adw.PreferencesGroup()
        user_group.set_title(_("Default User"))
        user_group.set_description(_("Default SSH user for connections in this group"))

        self._default_user_combo = Adw.ComboRow()
        self._default_user_combo.set_title(_("User Override"))
        user_model = Gtk.StringList()
        user_model.append(_("Inherit from parent"))
        user_model.append(_("No default (use connection setting)"))
        self._default_user_combo.set_model(user_model)
        self._default_user_combo.connect("notify::selected", self._on_default_user_changed)
        user_group.add(self._default_user_combo)

        self._default_user_entry = Adw.EntryRow()
        self._default_user_entry.set_title(_("Custom User"))
        set_placeholder(self._default_user_entry, _("e.g., ubuntu, admin"))
        self._default_user_entry.set_sensitive(False)
        user_group.add(self._default_user_entry)

        self._defaults_page.add(user_group)

        # Default Port group
        port_group = Adw.PreferencesGroup()
        port_group.set_title(_("Default Port"))
        port_group.set_description(_("Default port for connections in this group"))

        self._default_port_combo = Adw.ComboRow()
        self._default_port_combo.set_title(_("Port Override"))
        port_model = Gtk.StringList()
        port_model.append(_("Inherit from parent"))
        port_model.append(_("No default (use connection setting)"))
        self._default_port_combo.set_model(port_model)
        self._default_port_combo.connect("notify::selected", self._on_default_port_changed)
        port_group.add(self._default_port_combo)

        self._default_port_entry = Adw.EntryRow()
        self._default_port_entry.set_title(_("Custom Port"))
        set_placeholder(self._default_port_entry, _("e.g., 22, 2222"))
        self._default_port_entry.set_sensitive(False)
        port_group.add(self._default_port_entry)

        self._defaults_page.add(port_group)

        # Default Terminal group
        terminal_group = Adw.PreferencesGroup()
        terminal_group.set_title(_("Default Terminal"))
        terminal_group.set_description(_("Default terminal settings for connections in this group"))

        self._default_terminal_combo = Adw.ComboRow()
        self._default_terminal_combo.set_title(_("Terminal Override"))
        terminal_model = Gtk.StringList()
        terminal_model.append(_("Inherit from parent"))
        terminal_model.append(_("No default (use connection setting)"))
        self._default_terminal_combo.set_model(terminal_model)
        self._default_terminal_combo.connect("notify::selected", self._on_default_terminal_changed)
        terminal_group.add(self._default_terminal_combo)

        # Terminal overrides (when not inheriting)
        self._terminal_overrides_group = Adw.PreferencesGroup()
        self._terminal_overrides_group.set_title(_("Terminal Overrides"))
        self._terminal_overrides_group.set_description(
            _("These settings are used when a custom terminal override is selected")
        )
        self._terminal_overrides_group.set_sensitive(False)

        # Font — use Gtk.FontDialogButton for native font picker (GTK 4.10+)
        self._default_terminal_font_dialog = Gtk.FontDialog.new()
        self._default_terminal_font_dialog.set_title(_("Select Terminal Font"))
        self._default_terminal_font_button = Gtk.FontDialogButton.new(
            self._default_terminal_font_dialog
        )
        self._default_terminal_font_button.connect(
            "notify::font-desc", lambda *_: self._mark_dirty()
        )
        self._terminal_overrides_group.add(self._default_terminal_font_button)

        # Theme
        self._default_terminal_theme_combo = Adw.ComboRow()
        self._default_terminal_theme_combo.set_title(_("Theme"))
        theme_labels = [
            _("System"),
            _("Tango"),
            _("Solarized Light"),
            _("Solarized Dark"),
            _("Dracula"),
            _("Nord"),
            _("One Dark"),
        ]
        self._default_terminal_theme_combo.set_model(Gtk.StringList.new(theme_labels))
        self._terminal_overrides_group.add(self._default_terminal_theme_combo)

        # Scrollback
        self._default_terminal_scrollback_entry = Adw.EntryRow()
        self._default_terminal_scrollback_entry.set_title(_("Scrollback"))
        set_placeholder(self._default_terminal_scrollback_entry, _("e.g., 10000"))
        self._terminal_overrides_group.add(self._default_terminal_scrollback_entry)

        # Opacity (transparency)
        self._default_terminal_opacity_entry = Adw.SpinRow()
        self._default_terminal_opacity_entry.set_title(_("Background Opacity"))
        self._default_terminal_opacity_entry.set_subtitle(
            _("Terminal background opacity (1.0 = opaque, 0.0 = transparent)")
        )
        self._default_terminal_opacity_entry.set_adjustment(
            Gtk.Adjustment.new(1.0, 0.0, 1.0, 0.05, 0.1, 0)
        )
        self._default_terminal_opacity_entry.set_digits(2)
        self._terminal_overrides_group.add(self._default_terminal_opacity_entry)

        self._defaults_page.add(terminal_group)
        self._defaults_page.add(self._terminal_overrides_group)

    def _on_default_user_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Handle default user combo change."""
        selected = self._default_user_combo.get_selected()
        # 0 = inherit, 1 = no default, 2+ = custom (not used here, we use entry)
        self._default_user_entry.set_sensitive(selected == 1)
        self._mark_dirty()

    def _on_default_port_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Handle default port combo change."""
        selected = self._default_port_combo.get_selected()
        self._default_port_entry.set_sensitive(selected == 1)
        self._mark_dirty()

    def _on_default_terminal_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Handle default terminal combo change."""
        selected = self._default_terminal_combo.get_selected()
        self._terminal_overrides_group.set_sensitive(selected == 1)
        self._mark_dirty()

    def _connect_signals(self) -> None:
        """Connect form change signals for dirty tracking."""
        # Name
        self._name_row.connect("notify::text", lambda *_: self._mark_dirty())
        # Parent
        self._parent_combo.connect("notify::selected", lambda *_: self._mark_dirty())
        # Icon
        self._icon_entry.connect("notify::text", lambda *_: self._mark_dirty())
        # Color
        self._color_entry.connect("notify::text", lambda *_: self._mark_dirty())
        # Expanded
        self._expanded_switch.connect("notify::active", lambda *_: self._mark_dirty())
        # Description
        self._description_entry.connect("notify::text", lambda *_: self._mark_dirty())

        # Defaults
        self._default_user_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._default_port_entry.connect("notify::text", lambda *_: self._mark_dirty())
        self._default_terminal_font_button.connect(
            "notify::font-desc", lambda *_: self._mark_dirty()
        )
        self._default_terminal_theme_combo.connect(
            "notify::selected", lambda *_: self._mark_dirty()
        )
        self._default_terminal_scrollback_entry.connect(
            "notify::text", lambda *_: self._mark_dirty()
        )
        self._default_terminal_opacity_entry.connect("notify::value", lambda *_: self._mark_dirty())

    def _mark_dirty(self) -> None:
        """Mark the form as dirty."""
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
        for row_attr in [
            "_name_row",
            "_default_user_entry",
            "_default_port_entry",
            "_default_terminal_font_entry",
            "_default_terminal_scrollback_entry",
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
            show_row_error(self._name_row, _("Group name is required"))
            valid = False

        # Default User validation
        user_selected = self._default_user_combo.get_selected()
        if user_selected == 1:  # Custom
            user_text = self._default_user_entry.get_text().strip()
            if not user_text:
                show_row_error(self._default_user_entry, _("User is required when custom"))
                valid = False

        # Default Port validation
        port_selected = self._default_port_combo.get_selected()
        if port_selected == 1:  # Custom
            port_text = self._default_port_entry.get_text().strip()
            if port_text:
                try:
                    port = int(port_text)
                    if not (1 <= port <= 65535):
                        show_row_error(
                            self._default_port_entry, _("Port must be between 1 and 65535")
                        )
                        valid = False
                except ValueError:
                    show_row_error(self._default_port_entry, _("Port must be a number"))
                    valid = False

        # Default Terminal validation
        terminal_selected = self._default_terminal_combo.get_selected()
        if terminal_selected == 1:  # Custom
            scrollback_text = self._default_terminal_scrollback_entry.get_text().strip()
            if scrollback_text:
                try:
                    scrollback = int(scrollback_text)
                    if scrollback < 0:
                        show_row_error(
                            self._default_terminal_scrollback_entry, _("Scrollback must be >= 0")
                        )
                        valid = False
                except ValueError:
                    show_row_error(
                        self._default_terminal_scrollback_entry, _("Scrollback must be a number")
                    )
                    valid = False

        # Update save button sensitivity based on validation
        self._save_btn.set_sensitive(self._dirty and valid)
        return valid

    def _populate_form(self) -> None:
        """Populate form with group data."""
        group = self._group

        # General
        self._name_row.set_text(group.name or "")

        # Parent groups - populate from config store
        self._populate_parent_groups()
        if group.parent:
            # Find the parent in the model
            for _i in range(self._parent_model.get_n_items()):
                # We'd need to map group IDs to positions - simplified for now
                pass

        # Icon
        self._icon_entry.set_text(group.icon or "")

        # Color
        self._color_entry.set_text(group.color or "")

        # Expanded
        self._expanded_switch.set_active(group.expanded)

        # Description
        self._description_entry.set_text(group.description or "")

        # Variables
        self._populate_variables()

        # Defaults page
        defaults = group.defaults

        # Default User
        if defaults.user is not None:
            self._default_user_combo.set_selected(1)  # Custom
            self._default_user_entry.set_text(defaults.user)
            self._default_user_entry.set_sensitive(True)
        else:
            self._default_user_combo.set_selected(0)  # Inherit
            self._default_user_entry.set_text("")
            self._default_user_entry.set_sensitive(False)

        # Default Port
        if defaults.port is not None:
            self._default_port_combo.set_selected(1)  # Custom
            self._default_port_entry.set_text(str(defaults.port))
            self._default_port_entry.set_sensitive(True)
        else:
            self._default_port_combo.set_selected(0)  # Inherit
            self._default_port_entry.set_text("")
            self._default_port_entry.set_sensitive(False)

        # Default Terminal
        if defaults.terminal is not None:
            self._default_terminal_combo.set_selected(1)  # Custom
            self._terminal_overrides_group.set_sensitive(True)

            terminal = defaults.terminal
            # Set every field unconditionally (empty/first item when absent)
            # so a repopulated form never keeps a stale override from a
            # previous value — the user/port pairs above already do this.
            if terminal.font:
                from gi.repository import Pango

                font_desc = Pango.FontDescription(terminal.font)
                self._default_terminal_font_button.set_font_desc(font_desc)
            else:
                from gi.repository import Pango

                self._default_terminal_font_button.set_font_desc(Pango.FontDescription())
            themes = [
                "System",
                "Tango",
                "Solarized Light",
                "Solarized Dark",
                "Dracula",
                "Nord",
                "One Dark",
            ]
            theme_idx = 0
            if terminal.theme:
                try:
                    theme_idx = themes.index(terminal.theme)
                except ValueError:
                    theme_idx = 0
            self._default_terminal_theme_combo.set_selected(theme_idx)
            self._default_terminal_scrollback_entry.set_text(
                str(terminal.scrollback) if terminal.scrollback is not None else ""
            )
            self._default_terminal_opacity_entry.set_value(
                terminal.opacity if terminal.opacity is not None else 1.0
            )
        else:
            self._default_terminal_combo.set_selected(0)  # Inherit
            self._terminal_overrides_group.set_sensitive(False)
            # Reset the override fields too: they stay readable while the
            # group is disabled, so stale text would still be visible.
            from gi.repository import Pango

            self._default_terminal_font_button.set_font_desc(Pango.FontDescription())
            self._default_terminal_theme_combo.set_selected(0)
            self._default_terminal_scrollback_entry.set_text("")
            self._default_terminal_opacity_entry.set_value(1.0)

    def _populate_parent_groups(self) -> None:
        """Populate parent group combo with available groups."""
        # Parallel list: model index -> parent id (None = Root).
        self._parent_group_ids: list[str | None] = [None]

        clear_string_list(self._parent_model)
        self._parent_model.append(_("Root"))

        if not self._config_store:
            return

        from pac_manager.core.model import Group as GroupModel

        # Exclude the group being edited and its descendants: moving a group
        # into itself or a child would break the tree's no-cycle invariant.
        current_id = self._group.id if self._group else None
        groups = [
            e
            for e in self._config_store.tree
            if isinstance(e, GroupModel)
            and not (
                current_id
                and (e.id == current_id or self._config_store.tree.is_descendant(e.id, current_id))
            )
        ]
        for grp in groups:
            self._parent_model.append(f"{grp.name} ({grp.id[:8]})")
            self._parent_group_ids.append(grp.id)

        # Show the current parent as selected.
        parent_id = self._group.parent if self._group else None
        if parent_id and parent_id in self._parent_group_ids:
            self._parent_combo.set_selected(self._parent_group_ids.index(parent_id))

    def _populate_variables(self) -> None:
        """Populate variables list from group and inherited variables."""
        # Clear existing
        for child in iter_children(self._variables_list):
            self._variables_list.remove(child)
        for child in iter_children(self._inherited_vars_list):
            self._inherited_vars_list.remove(child)

        # Group variables
        for var in self._group.variables:
            self._add_variable_row(var, editable=True)

        # Inherited variables (read-only)
        if self._config_store and self._group.parent:
            inherited_vars = self._get_inherited_variables(self._group.parent)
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
                    # Check for duplicates in group variables
                    for var in self._group.variables:
                        if var.name == name:
                            self._show_error(_("Variable '{}' already exists").format(name))
                            return
                    # Check inherited
                    if self._group.parent:
                        inherited = self._get_inherited_variables(self._group.parent)
                    else:
                        inherited = []
                    for var in inherited:
                        if var.name == name:
                            self._show_error(
                                _("Variable '{}' is inherited from parent group").format(name)
                            )
                            return
                    # Add new variable
                    new_var = Variable(name=name, value="", secret=False, description="")
                    self._group.variables.append(new_var)
                    self._add_variable_row(new_var, editable=True)
                    self._mark_dirty()

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_variable_secret_toggled(self, switch: Gtk.Switch, _param: Any, var: Variable) -> None:
        """Handle secret toggle for a variable."""
        var.secret = switch.get_active()
        self._mark_dirty()

    def _on_edit_variable(self, _button: Gtk.Button, var: Variable) -> None:
        """Edit a variable."""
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
                new_value = dialog.get_text()
                var.value = new_value
                self._populate_variables()  # Refresh to update subtitle
                self._mark_dirty()

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_remove_variable(self, _button: Gtk.Button, var: Variable) -> None:
        """Remove a variable."""
        self._group.variables.remove(var)
        self._populate_variables()
        self._mark_dirty()

    def _on_save(self, _button: Gtk.Button) -> None:
        """Handle save button click."""
        if not self._validate_form():
            return

        # Collect form data into group object
        self._collect_form_data()

        # Call save callback
        if self._on_save_callback:
            self._on_save_callback(self._group)

        self.close()

    def _validate_form(self) -> bool:
        """Validate form fields."""
        # Use the new validation with inline errors
        return self._validate_form_with_errors()

    def _collect_form_data(self) -> None:
        """Collect form data into the group object."""
        # General
        self._group.name = self._name_row.get_text().strip()
        self._group.icon = self._icon_entry.get_text().strip() or None
        self._group.color = self._color_entry.get_text().strip() or None
        self._group.expanded = self._expanded_switch.get_active()
        self._group.description = self._description_entry.get_text().strip() or ""

        # Parent group: map the combo selection through the parallel id list
        selected = self._parent_combo.get_selected()
        if 0 <= selected < len(self._parent_group_ids):
            self._group.parent = self._parent_group_ids[selected]

        # Variables - already updated in the list

        # Defaults
        defaults = self._group.defaults

        # Default User
        user_selected = self._default_user_combo.get_selected()
        if user_selected == 1:  # Custom
            defaults.user = self._default_user_entry.get_text().strip() or None
        else:
            defaults.user = None

        # Default Port
        port_selected = self._default_port_combo.get_selected()
        if port_selected == 1:  # Custom
            port_text = self._default_port_entry.get_text().strip()
            if port_text:
                try:
                    defaults.port = int(port_text)
                except ValueError:
                    defaults.port = None
            else:
                defaults.port = None
        else:
            defaults.port = None

        # Default Terminal
        terminal_selected = self._default_terminal_combo.get_selected()
        if terminal_selected == 1:  # Custom
            if defaults.terminal is None:
                defaults.terminal = TerminalOverrides()
            terminal = defaults.terminal
            terminal.inherit = False
            font_desc = self._default_terminal_font_button.get_font_desc()
            terminal.font = font_desc.to_string() if font_desc else None
            theme_idx = self._default_terminal_theme_combo.get_selected()
            themes = [
                "System",
                "Tango",
                "Solarized Light",
                "Solarized Dark",
                "Dracula",
                "Nord",
                "One Dark",
            ]
            if 0 <= theme_idx < len(themes):
                terminal.theme = themes[theme_idx]
            scrollback_text = self._default_terminal_scrollback_entry.get_text().strip()
            if scrollback_text:
                try:
                    terminal.scrollback = int(scrollback_text)
                except ValueError:
                    terminal.scrollback = None
            else:
                terminal.scrollback = None
            terminal.opacity = self._default_terminal_opacity_entry.get_value()
        else:
            defaults.terminal = None

    def _show_error(self, message: str) -> None:
        """Show an error dialog."""
        window = self.get_root()
        if not isinstance(window, Gtk.Window):
            return
        dialog = alert_dialog(
            _("Error"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
            destructive_response="ok",
        )
        dialog.present(window)

    def get_group(self) -> Group:
        """Return the group being edited."""
        return self._group


def show_group_editor(
    parent: Gtk.Window,
    config_store: ConfigStore,
    group: Group | None = None,
    parent_group_id: str | None = None,
    on_save: Callable[[Group], None] | None = None,
) -> None:
    """Show the group editor as an independent, non-modal window."""
    editor = GroupEditor(parent, config_store, group, parent_group_id, on_save)
    editor.present()
