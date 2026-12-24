"""Keybindings editor (P7-10).

Provides a dialog for viewing and editing keyboard shortcuts for all actions.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from gettext import gettext as _
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pac_manager.ui import actions  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
    configure_dialog,
    wrap_with_headerbar,
)
from pac_manager.ui.widgets import set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


@dataclass
class KeybindingEntry:
    """Represents a single keybinding row."""

    action_name: str
    action_label: str
    action_tooltip: str | None
    default_accelerator: str | None
    current_accelerator: str | None
    scope: actions.ActionScope
    is_global_hotkey: bool = False
    _row: Any = None


class KeybindingRow(Adw.ActionRow):  # type: ignore[misc]
    """A single keybinding row in the list."""

    def __init__(
        self,
        entry: KeybindingEntry,
        *,
        on_changed: Callable[[str, str], None],
        on_reset: Callable[[str], None],
        on_capture: Callable[[str, Gtk.Widget], None],
    ) -> None:
        super().__init__()
        self._entry = entry
        self._on_changed = on_changed
        self._on_reset = on_reset
        self._on_capture = on_capture

        # Title: action label
        self.set_title(entry.action_label)
        self.set_subtitle(entry.action_tooltip or _("No description"))

        # Current accelerator display
        self._accel_label = Gtk.Label()
        self._accel_label.set_text(entry.current_accelerator or _("(none)"))
        self._accel_label.add_css_class("monospace")
        self.add_suffix(self._accel_label)

        # Edit button (capture new accelerator)
        self._edit_btn = Gtk.Button(label=_("Edit…"))
        self._edit_btn.connect(
            "clicked", lambda _: self._on_capture(entry.action_name, self._edit_btn)
        )
        self.add_suffix(self._edit_btn)

        # Reset button
        if entry.default_accelerator:
            self._reset_btn = Gtk.Button(label=_("Reset"))
            self._reset_btn.connect("clicked", lambda _: self._on_reset(entry.action_name))
            self.add_suffix(self._reset_btn)

        # Warning for global hotkeys on Wayland
        if entry.is_global_hotkey:
            self._wayland_banner = Gtk.Label()
            self._wayland_banner.set_text(_("Global hotkeys are X11 only"))
            self._wayland_banner.add_css_class("dim-label")
            self._wayland_banner.set_wrap(True)
            # Will be added conditionally in _update_wayland_warning

    def _update_wayland_warning(self, is_wayland: bool) -> None:
        """Show/hide Wayland warning for global hotkeys."""
        if not self._entry.is_global_hotkey:
            return
        # Remove existing warning if any
        if hasattr(self, "_wayland_banner") and self._wayland_banner.get_parent():
            self.remove(self._wayland_banner)
        if is_wayland:
            self.add_suffix(self._wayland_banner)


class KeybindingsEditor(Adw.Window):  # type: ignore[misc]
    """Keybindings editor window (regular, resizable; was a fixed-size
    dialog)."""

    def __init__(
        self,
        parent: Gtk.Window,
        config_store: ConfigStore,
        on_save: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Keyboard Shortcuts"))

        self._config_store = config_store
        self._on_save_callback: Callable[[dict[str, str]], None] | None = on_save

        # Working copy of keybindings
        self._original_bindings = dict(config_store.config.settings.ui.keybindings)
        self._bindings = dict(self._original_bindings)

        # Detect Wayland
        import os

        self._is_wayland = os.environ.get("WAYLAND_DISPLAY") is not None

        self._build_ui()
        close_on_escape(self)
        self._populate_bindings()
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
        title.set_markup("<b><big>{}</big></b>".format(_("Keyboard Shortcuts")))
        title.set_halign(Gtk.Align.START)
        content.append(title)

        # Description
        desc = Gtk.Label()
        desc.set_label(
            _(
                "Customize keyboard shortcuts for all actions. "
                'Click "Edit" to press a new key combination. '
                "Conflicts are shown in red."
            )
        )
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        content.append(desc)

        # Search entry
        self._search_entry = Gtk.SearchEntry()
        set_placeholder(self._search_entry, _("Search shortcuts…"))
        self._search_entry.connect("search-changed", self._on_search_changed)
        content.append(self._search_entry)

        # Wayland warning banner (Adw.Banner has a single text slot: "title")
        self._wayland_banner = Adw.Banner()
        self._wayland_banner.set_title(
            _(
                "Global hotkeys require X11 and are not available on Wayland. "
                "In-app shortcuts work on all platforms."
            )
        )
        self._wayland_banner.set_revealed(False)
        content.append(self._wayland_banner)

        # Bindings list grouped by scope. With ~60 actions the two groups are
        # far taller than the dialog, so they live in a ScrolledWindow —
        # otherwise the Adw.Dialog content overflows its breakpoint bin
        # (Adwaita "exceeds height" warning) and the list cannot be scrolled.
        list_scroll = Gtk.ScrolledWindow()
        list_scroll.set_vexpand(True)
        list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_scroll.set_margin_top(6)
        list_scroll.set_margin_bottom(6)
        list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        self._app_group = Adw.PreferencesGroup()
        self._app_group.set_title(_("Application Actions"))
        self._app_group.set_description(_("Global application-wide shortcuts"))
        list_box.append(self._app_group)

        self._win_group = Adw.PreferencesGroup()
        self._win_group.set_title(_("Window Actions"))
        self._win_group.set_description(_("Shortcuts active when a window is focused"))
        list_box.append(self._win_group)

        # Rows are tracked explicitly: AdwPreferencesGroup nests added rows
        # inside its internal list box, so iter_children() over the group
        # never sees them. Without this list, repopulating could not remove
        # the old rows (they piled up, duplicating every action) and the
        # search filter / conflict highlighting matched nothing.
        self._app_rows: list[KeybindingRow] = []
        self._win_rows: list[KeybindingRow] = []

        list_scroll.set_child(list_box)
        content.append(list_scroll)

        # Conflict warning (Adw.Banner has a single text slot: "title")
        self._conflict_banner = Adw.Banner()
        self._conflict_banner.set_title(
            _(
                "Some shortcuts conflict with each other or system shortcuts. "
                "Conflicting items are highlighted in red."
            )
        )
        self._conflict_banner.set_revealed(False)
        content.append(self._conflict_banner)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        reset_all_btn = Gtk.Button(label=_("Reset All to Defaults"))
        reset_all_btn.add_css_class("destructive-action")
        reset_all_btn.connect("clicked", self._on_reset_all)
        buttons.append(reset_all_btn)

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
        """Connect signals."""
        # Update Wayland banner visibility
        if self._is_wayland:
            self._wayland_banner.set_revealed(True)

    def _populate_bindings(self) -> None:
        """Populate the keybindings list."""
        # Clear existing rows via the tracked lists (see the note on
        # _app_rows/_win_rows: the groups' internal structure hides them).
        for row in self._app_rows:
            self._app_group.remove(row)
        for row in self._win_rows:
            self._win_group.remove(row)
        self._app_rows.clear()
        self._win_rows.clear()

        # Build action entries
        entries = self._build_entries()

        # Check for conflicts
        conflicts = self._check_conflicts(entries)

        # Add rows
        for entry in entries:
            entry.is_global_hotkey = entry.action_name in ("toggle-fullscreen",)  # Example
            row = KeybindingRow(
                entry,
                on_changed=self._on_binding_changed,
                on_reset=self._on_binding_reset,
                on_capture=self._on_capture_accelerator,
            )
            if entry.scope == actions.ActionScope.APP:
                self._app_group.add(row)
                self._app_rows.append(row)
            else:
                self._win_group.add(row)
                self._win_rows.append(row)
            entry._row = row  # Store reference for conflict highlighting

        self._update_conflicts_ui(conflicts)

        # Re-apply an active search filter: the rebuild above recreates every
        # row visible, so without this the filter silently drops whenever the
        # list is repopulated (binding change, reset, capture, Reset All) and
        # previously-hidden rows pop back into view.
        if self._search_entry.get_text():
            self._on_search_changed(self._search_entry)

    def _build_entries(self) -> list[KeybindingEntry]:
        """Build keybinding entries from action definitions."""
        entries: list[KeybindingEntry] = []

        # Get all actions
        all_actions = actions.ALL_ACTIONS

        for defn in all_actions:
            current = self._bindings.get(defn.name, defn.accelerator)

            entry = KeybindingEntry(
                action_name=defn.name,
                action_label=defn.label,
                action_tooltip=defn.tooltip,
                default_accelerator=defn.accelerator,
                current_accelerator=current,
                scope=defn.scope,
            )
            entries.append(entry)

        return entries

    def _check_conflicts(self, entries: list[KeybindingEntry]) -> dict[str, list[str]]:
        """Check for accelerator conflicts.

        Returns:
            Dict mapping accelerator to list of action names that use it.
        """
        accel_map: dict[str, list[str]] = {}
        for entry in entries:
            accel = entry.current_accelerator or entry.default_accelerator
            if accel:
                if accel not in accel_map:
                    accel_map[accel] = []
                accel_map[accel].append(entry.action_name)

        # Filter to only conflicts
        return {accel: actions for accel, actions in accel_map.items() if len(actions) > 1}

    def _update_conflicts_ui(self, conflicts: dict[str, list[str]]) -> None:
        """Update UI to show conflicts."""
        has_conflicts = len(conflicts) > 0
        self._conflict_banner.set_revealed(has_conflicts)

        # Apply conflict styling to rows
        conflict_actions = set()
        for action_list in conflicts.values():
            conflict_actions.update(action_list)

        # Style every tracked row (the groups' internal structure hides the
        # rows from iter_children, so walk the tracked lists instead).
        for row in [*self._app_rows, *self._win_rows]:
            action_name = row._entry.action_name
            if action_name in conflict_actions:
                row.add_css_class("error")
            else:
                row.remove_css_class("error")

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        """Filter bindings by search text."""
        text = entry.get_text().lower()

        for row in [*self._app_rows, *self._win_rows]:
            label = row.get_title().lower()
            subtitle = (row.get_subtitle() or "").lower()
            row.set_visible(text in label or text in subtitle)

    def _on_binding_changed(self, action_name: str, new_accelerator: str) -> None:
        """Handle binding change."""
        self._bindings[action_name] = new_accelerator
        self._populate_bindings()  # Refresh to update conflicts

    def _on_binding_reset(self, action_name: str) -> None:
        """Handle binding reset to default."""
        defn = next((d for d in actions.ALL_ACTIONS if d.name == action_name), None)
        if defn and defn.accelerator:
            self._bindings[action_name] = defn.accelerator
        else:
            self._bindings.pop(action_name, None)
        self._populate_bindings()

    def _on_capture_accelerator(self, action_name: str, widget: Gtk.Widget) -> None:
        """Capture a new accelerator from keyboard."""
        dialog = AcceleratorCaptureDialog(self, action_name, self._bindings.get(action_name))
        dialog.connect(
            "captured", lambda _, accel: self._on_accelerator_captured(action_name, accel)
        )
        dialog.present(self)

    def _on_accelerator_captured(self, action_name: str, accelerator: str | None) -> None:
        """Handle captured accelerator."""
        if accelerator:
            self._bindings[action_name] = accelerator
        else:
            self._bindings.pop(action_name, None)
        self._populate_bindings()

    def _on_reset_all(self, _btn: Gtk.Button) -> None:
        """Reset all bindings to defaults."""
        dialog = alert_dialog(
            _("Reset All Shortcuts"),
            _("Are you sure you want to reset all keyboard shortcuts to their default values?"),
            [("cancel", _("Cancel")), ("reset", _("Reset All"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="reset",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "reset":
                self._bindings.clear()
                self._populate_bindings()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_save(self, _btn: Gtk.Button) -> None:
        """Save keybindings."""
        if self._on_save_callback:
            self._on_save_callback(self._bindings)
        self.close()


class AcceleratorCaptureDialog(Adw.Dialog):  # type: ignore[misc]
    """Dialog for capturing a new accelerator from keyboard input."""

    def __init__(
        self,
        parent: Gtk.Window,
        action_name: str,
        current_accelerator: str | None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 400, 200)
        self.set_title(_("Capture Shortcut"))

        self._action_name = action_name
        self._current = current_accelerator

        self._build_ui()

    def _build_ui(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Instruction
        label = Gtk.Label()
        label.set_label(
            _(
                "Press the key combination you want to assign.\n"
                "Press Escape to cancel, Backspace to clear."
            )
        )
        label.set_wrap(True)
        label.set_halign(Gtk.Align.START)
        content.append(label)

        # Current accelerator display
        self._current_label = Gtk.Label()
        current = self._current or _("(none)")
        self._current_label.set_markup(f"<b>{_('Current:')}</b> {current}")
        self._current_label.set_halign(Gtk.Align.START)
        content.append(self._current_label)

        # Captured accelerator display
        self._captured_label = Gtk.Label()
        self._captured_label.set_markup(f"<b>{_('Captured:')}</b> {_('(none)')}")
        self._captured_label.set_halign(Gtk.Align.START)
        self._captured_label.add_css_class("monospace")
        self._captured_label.add_css_class("title-2")
        content.append(self._captured_label)

        # Buttons
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: self.close())
        buttons.append(cancel_btn)

        self._clear_btn = Gtk.Button(label=_("Clear"))
        self._clear_btn.connect("clicked", self._on_clear)
        buttons.append(self._clear_btn)

        self._assign_btn = Gtk.Button(label=_("Assign"))
        self._assign_btn.add_css_class("pac-primary")
        self._assign_btn.set_sensitive(False)
        self._assign_btn.connect("clicked", self._on_assign)
        buttons.append(self._assign_btn)

        content.append(buttons)

        self.set_child(content)

        # Key controller for capturing
        self._key_controller = Gtk.EventControllerKey()
        self._key_controller.connect("key-pressed", self._on_key_pressed)
        self._key_controller.connect("key-released", self._on_key_released)
        self.add_controller(self._key_controller)

        self._pressed_keys: set[int] = set()
        self._modifiers: int = 0

    def _on_key_pressed(
        self, controller: Gtk.EventControllerKey, keyval: int, keycode: int, state: Gdk.ModifierType
    ) -> bool:
        """Handle key press."""
        # Track modifiers
        self._modifiers = int(
            state
            & (
                Gdk.ModifierType.CONTROL_MASK
                | Gdk.ModifierType.SHIFT_MASK
                | Gdk.ModifierType.ALT_MASK
                | Gdk.ModifierType.META_MASK
            )
        )

        # Track pressed keys
        self._pressed_keys.add(keyval)

        # Handle special keys
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True

        if keyval == Gdk.KEY_BackSpace:
            self._captured_label.set_markup(f"<b>{_('Captured:')}</b> {_('(none)')}")
            self._assign_btn.set_sensitive(False)
            return True

        # Build accelerator string
        accelerator = self._build_accelerator_string()
        if accelerator:
            self._captured_label.set_markup(f"<b>{_('Captured:')}</b> {accelerator}")
            self._assign_btn.set_sensitive(True)

        return True

    def _on_key_released(
        self, controller: Gtk.EventControllerKey, keyval: int, keycode: int, state: Gdk.ModifierType
    ) -> bool:
        """Handle key release."""
        self._pressed_keys.discard(keyval)
        return True

    def _build_accelerator_string(self) -> str | None:
        """Build accelerator string from current state."""
        if not self._pressed_keys:
            return None

        parts = []
        if self._modifiers & Gdk.ModifierType.CONTROL_MASK:
            parts.append("Primary")
        if self._modifiers & Gdk.ModifierType.SHIFT_MASK:
            parts.append("Shift")
        if self._modifiers & Gdk.ModifierType.ALT_MASK:
            parts.append("Alt")
        if self._modifiers & Gdk.ModifierType.META_MASK:
            parts.append("Meta")

        # Get the non-modifier key
        for keyval in self._pressed_keys:
            if keyval not in (
                Gdk.KEY_Control_L,
                Gdk.KEY_Control_R,
                Gdk.KEY_Shift_L,
                Gdk.KEY_Shift_R,
                Gdk.KEY_Alt_L,
                Gdk.KEY_Alt_R,
                Gdk.KEY_Meta_L,
                Gdk.KEY_Meta_R,
            ):
                key_name = Gdk.keyval_name(keyval)
                if key_name:
                    parts.append(key_name)
                break
        else:
            # Only modifiers pressed
            return None

        return "<" + "><".join(parts) + ">"

    def _on_clear(self, _btn: Gtk.Button) -> None:
        """Clear the captured accelerator."""
        self._captured_label.set_markup(f"<b>{_('Captured:')}</b> {_('(none)')}")
        self._assign_btn.set_sensitive(False)

    def _on_assign(self, _btn: Gtk.Button) -> None:
        """Assign the captured accelerator."""
        accelerator = self._build_accelerator_string()
        self.emit("captured", accelerator)
        self.close()


def show_keybindings_editor(
    parent: Gtk.Window,
    config_store: ConfigStore,
    on_save: Callable[[dict[str, str]], None] | None = None,
) -> None:
    """Show the keybindings editor as an independent, non-modal window."""
    editor = KeybindingsEditor(parent, config_store, on_save)
    editor.present()
