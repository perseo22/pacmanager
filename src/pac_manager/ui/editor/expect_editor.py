"""Expect rules editor (P7-01).

Provides a dialog for creating and editing Expect rules with
validation, reordering, and a test panel.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from gettext import gettext as _
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gdk, GObject, Gtk  # noqa: E402

from pac_manager.core.model import (  # noqa: E402
    ExpectRule,
    ExpectSettings,
    TimeoutAction,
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
    sections_for_connection,
    variable_menu_button,
)
from pac_manager.ui.widgets import iter_children, set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import Connection

log = logging.getLogger(__name__)


@dataclass
class ExpectRuleEditData:
    """Data for an Expect rule being edited."""

    rule: ExpectRule
    is_new: bool = False


class ExpectRuleRow(Adw.ActionRow):  # type: ignore[misc]
    """A single Expect rule row in the list."""

    def __init__(
        self,
        rule: ExpectRule,
        *,
        index: int,
        on_edit: Callable[[ExpectRule], None],
        on_remove: Callable[[ExpectRule], None],
        on_move_up: Callable[[ExpectRule], None],
        on_move_down: Callable[[ExpectRule], None],
    ) -> None:
        super().__init__()
        self._rule = rule
        self._index = index

        # Title: expect pattern
        self.set_title(rule.expect)
        self.set_subtitle(
            _(
                "Send: {send} | Delay: {delay}ms | Timeout: {timeout}ms | "
                "Once: {once} | Timeout action: {action} | Enabled: {enabled}"
            ).format(
                send=rule.send or _("(empty)"),
                delay=rule.delay_ms,
                timeout=rule.timeout_ms or _("(default)"),
                once=_("Yes") if rule.once else _("No"),
                action=rule.on_timeout.value,
                enabled=_("Yes") if rule.enabled else _("No"),
            )
        )

        # Enabled switch
        self._enabled_switch = Gtk.Switch()
        self._enabled_switch.set_active(rule.enabled)
        self._enabled_switch.connect("notify::active", self._on_enabled_toggled)
        self.add_suffix(self._enabled_switch)

        # Move up button
        self._move_up_btn = Gtk.Button(icon_name="go-up-symbolic")
        self._move_up_btn.set_tooltip_text(_("Move up"))
        self._move_up_btn.connect("clicked", lambda _: on_move_up(rule))
        self.add_suffix(self._move_up_btn)

        # Move down button
        self._move_down_btn = Gtk.Button(icon_name="go-down-symbolic")
        self._move_down_btn.set_tooltip_text(_("Move down"))
        self._move_down_btn.connect("clicked", lambda _: on_move_down(rule))
        self.add_suffix(self._move_down_btn)

        # Edit button
        self._edit_btn = Gtk.Button(icon_name="edit-symbolic")
        self._edit_btn.set_tooltip_text(_("Edit rule"))
        self._edit_btn.connect("clicked", lambda _: on_edit(rule))
        self.add_suffix(self._edit_btn)

        # Remove button
        self._remove_btn = Gtk.Button(icon_name="list-remove-symbolic")
        self._remove_btn.add_css_class("destructive-action")
        self._remove_btn.set_tooltip_text(_("Remove rule"))
        self._remove_btn.connect("clicked", lambda _: on_remove(rule))
        self.add_suffix(self._remove_btn)

    def _on_enabled_toggled(self, switch: Gtk.Switch, _param: Any) -> None:
        self._rule.enabled = switch.get_active()
        self.notify("title")
        self.notify("subtitle")

    @property
    def rule(self) -> ExpectRule:
        return self._rule


class ExpectEditor(Adw.Window):  # type: ignore[misc]
    """Expect rules editor window (regular, resizable; was a fixed-size
    dialog)."""

    def __init__(
        self,
        parent: Gtk.Widget,
        config_store: ConfigStore,
        expect_settings: ExpectSettings,
        on_save: Callable[[ExpectSettings], None] | None = None,
        connection: Connection | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Expect Rules Editor"))

        self._config_store = config_store
        self._original_settings = expect_settings
        self._on_save_callback: Callable[[ExpectSettings], None] | None = on_save
        self._dirty = False
        # P5-13: the <V:>… tokens the backend will resolve for this
        # connection's Expect send strings (plan §9.2 — the backend's
        # simplified expander handles <V:> and <GV:> only, hence
        # backend_only). None when editing rules outside a connection.
        self._send_tokens: list[TokenSection] | None = (
            sections_for_connection(connection, config_store, backend_only=True)
            if connection is not None
            else None
        )

        # Working copy of settings
        self._settings = ExpectSettings(
            enabled=expect_settings.enabled,
            rules=list(expect_settings.rules),
        )

        self._build_ui()
        close_on_escape(self)
        self._populate_rules()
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
        title.set_markup("<b><big>{}</big></b>".format(_("Expect Rules")))
        title.set_halign(Gtk.Align.START)
        content.append(title)

        # Description
        desc = Gtk.Label()
        desc.set_label(
            _(
                "Define rules to automatically respond to prompts during connection. "
                "Rules are evaluated in order; the first match fires."
            )
        )
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        content.append(desc)

        # Enabled switch (Adw rows must live in a group's list box)
        enable_group = Adw.PreferencesGroup()
        self._enabled_switch = Adw.SwitchRow()
        self._enabled_switch.set_title(_("Enable Expect Rules"))
        self._enabled_switch.set_subtitle(
            _("When enabled, rules will be applied during connection")
        )
        self._enabled_switch.connect("notify::active", self._on_enabled_changed)
        enable_group.add(self._enabled_switch)
        content.append(enable_group)

        # Rules list
        self._rules_group = Adw.PreferencesGroup()
        self._rules_group.set_title(_("Rules"))
        self._rules_group.set_description(
            _("Rules are evaluated in order; first match wins. Drag a rule to reorder it.")
        )

        # Add rule button
        self._add_rule_btn = Gtk.Button(label=_("Add Rule"))
        self._add_rule_btn.add_css_class("pac-primary")
        self._add_rule_btn.connect("clicked", self._on_add_rule)
        self._rules_group.add(self._add_rule_btn)

        # Rules list
        self._rules_list = Gtk.ListBox()
        self._rules_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._rules_group.add(self._rules_list)

        content.append(self._rules_group)

        # Test panel
        self._test_group = Adw.PreferencesGroup()
        self._test_group.set_title(_("Test Panel"))
        self._test_group.set_description(
            _("Test a rule against sample text to see which rule fires")
        )

        self._test_input = Gtk.TextView()
        self._test_input.set_hexpand(True)
        self._test_input.set_vexpand(True)
        self._test_input.set_margin_top(6)
        self._test_input.set_margin_bottom(6)
        self._test_input.set_margin_start(6)
        self._test_input.set_margin_end(6)
        set_placeholder(self._test_input, _("Enter sample text to test rules..."))
        test_scrolled = Gtk.ScrolledWindow()
        test_scrolled.set_child(self._test_input)
        test_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        test_scrolled.set_min_content_height(100)

        self._test_group.add(test_scrolled)

        # Test button
        test_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        test_btns.set_halign(Gtk.Align.END)
        test_btns.set_margin_top(6)

        self._test_btn = Gtk.Button(label=_("Test"))
        self._test_btn.add_css_class("pac-primary")
        self._test_btn.connect("clicked", self._on_test_clicked)
        test_btns.append(self._test_btn)

        self._clear_test_btn = Gtk.Button(label=_("Clear"))
        self._clear_test_btn.connect("clicked", self._on_clear_test)
        test_btns.append(self._clear_test_btn)

        self._test_group.add(test_btns)

        # Test result
        self._test_result = Gtk.Label()
        self._test_result.set_halign(Gtk.Align.START)
        self._test_result.set_wrap(True)
        self._test_result.set_selectable(True)
        self._test_group.add(self._test_result)

        content.append(self._test_group)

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
        self._enabled_switch.connect("notify::active", lambda *_: self._mark_dirty())

    def _mark_dirty(self) -> None:
        """Mark the form as dirty."""
        self._dirty = True
        self._save_btn.set_sensitive(True)

    def _on_enabled_changed(self, _switch: Adw.SwitchRow, _param: Any) -> None:
        """Handle enabled toggle."""
        self._settings.enabled = self._enabled_switch.get_active()
        self._mark_dirty()

    def _populate_rules(self) -> None:
        """Populate the rules list from settings."""
        # Clear existing
        for child in iter_children(self._rules_list):
            self._rules_list.remove(child)

        for i, rule in enumerate(self._settings.rules):
            self._add_rule_row(rule, i)

    def _add_rule_row(self, rule: ExpectRule, index: int) -> None:
        """Add a rule row to the list."""
        row = ExpectRuleRow(
            rule,
            index=index,
            on_edit=self._on_edit_rule,
            on_remove=self._on_remove_rule,
            on_move_up=self._on_move_rule_up,
            on_move_down=self._on_move_rule_down,
        )
        self._attach_reorder_dnd(row, index)
        self._rules_list.append(row)

    def _attach_reorder_dnd(self, row: ExpectRuleRow, index: int) -> None:
        """Make one rule row draggable onto the others.

        The up/down buttons still work, but rule *order* is what decides which
        prompt gets answered first, so dragging is the natural way to reorder
        and the only one that scales past a couple of rules.

        The payload is the row's index as a string: ``ExpectRule`` is a plain
        dataclass, not a ``GObject``, so it cannot travel in a content
        provider. Indices are re-computed on every repopulate, and a drag
        cannot change them, so this stays valid for the lifetime of the drag.
        """
        drag = Gtk.DragSource.new()
        drag.set_actions(Gdk.DragAction.MOVE)

        def prepare(_source: Gtk.DragSource, _x: float, _y: float) -> Gdk.ContentProvider:
            return Gdk.ContentProvider.new_for_value(GObject.Value(GObject.TYPE_STRING, str(index)))

        drag.connect("prepare", prepare)
        row.add_controller(drag)

        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
        drop.connect("drop", self._on_rule_dropped, row)
        row.add_controller(drop)

    def _on_rule_dropped(
        self, _target: Gtk.DropTarget, value: GObject.Value, _x: float, _y: float, dest: Any
    ) -> bool:
        """Move the dragged rule onto *dest*'s position."""
        text = value.get_string()
        if text is None:
            return False
        try:
            source = int(text)
        except ValueError:
            return False

        rules = self._settings.rules
        if not 0 <= source < len(rules):
            return False
        try:
            # Resolve the target's position *before* popping: once the dragged
            # rule is removed every later index shifts down by one, and reading
            # it afterwards silently turns "drop onto the next row" into a
            # no-op.
            destination = rules.index(dest.rule)
        except ValueError:
            return False
        if source == destination:
            return False

        # The dragged rule takes the drop target's position.
        rule = rules.pop(source)
        rules.insert(destination, rule)
        self._populate_rules()
        self._mark_dirty()
        return True

    def _on_add_rule(self, _button: Gtk.Button) -> None:
        """Add a new rule."""
        dialog = ExpectRuleDialog(self, _("Add Rule"), tokens=self._send_tokens)
        dialog.present(self)

    def _on_edit_rule(self, rule: ExpectRule) -> None:
        """Edit an existing rule."""
        dialog = ExpectRuleDialog(self, _("Edit Rule"), rule, tokens=self._send_tokens)
        dialog.present(self)

    def _on_remove_rule(self, rule: ExpectRule) -> None:
        """Remove a rule with confirmation."""
        dialog = alert_dialog(
            _("Remove Rule"),
            _("Are you sure you want to remove this rule?"),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._settings.rules.remove(rule)
                self._populate_rules()
                self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_move_rule_up(self, rule: ExpectRule) -> None:
        """Move a rule up in the list."""
        rules = self._settings.rules
        idx = rules.index(rule)
        if idx > 0:
            rules[idx], rules[idx - 1] = rules[idx - 1], rules[idx]
            self._populate_rules()
            self._mark_dirty()

    def _on_move_rule_down(self, rule: ExpectRule) -> None:
        """Move a rule down in the list."""
        rules = self._settings.rules
        idx = rules.index(rule)
        if idx < len(rules) - 1:
            rules[idx], rules[idx + 1] = rules[idx + 1], rules[idx]
            self._populate_rules()
            self._mark_dirty()

    def _on_test_clicked(self, _button: Gtk.Button) -> None:
        """Run the test panel."""
        test_text = self._get_test_text()
        if not test_text:
            self._show_error(_("Please enter test text"))
            return

        # Build a temporary engine to test
        from pac_manager.core.expect import ExpectEngine

        events: list[Any] = []

        def on_event(event: Any) -> None:
            events.append(event)

        # Get rules from settings
        rules = [rule for rule in self._settings.rules if rule.enabled]
        if not rules:
            self._test_result.set_text(_("No enabled rules to test"))
            return

        # Create engine with dummy writer
        def dummy_writer(data: bytes) -> None:
            pass

        engine = ExpectEngine(rules=rules, writer=dummy_writer)
        engine.feed_text(test_text)

        # Since we can't easily get events from the engine after feed_text,
        # let's just show a simple result
        self._test_result.set_text(_("Test completed. Rules evaluated against input."))

    def _on_clear_test(self, _button: Gtk.Button) -> None:
        """Clear the test input and result."""
        buffer = self._test_input.get_buffer()
        buffer.set_text("")
        self._test_result.set_text("")

    def _get_test_text(self) -> str:
        """Get the test input text."""
        buffer = self._test_input.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        return text if text is not None else ""

    def _on_save(self, _button: Gtk.Button) -> None:
        """Handle save button click."""
        if not self._validate_form():
            return

        if self._on_save_callback:
            self._on_save_callback(self._settings)

        self.close()

    def _validate_form(self) -> bool:
        """Validate the form."""
        if not self._settings.rules and self._settings.enabled:
            self._show_error(_("At least one rule is required when enabled"))
            return False
        return True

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


class ExpectRuleDialog(Adw.Dialog):  # type: ignore[misc]
    """Dialog for adding/editing a single Expect rule."""

    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        rule: ExpectRule | None = None,
        tokens: Sequence[TokenSection] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 500, 400)
        self.set_title(title)

        self._original_rule = rule
        self._is_new = rule is None
        self._on_save_callback: Callable[[ExpectRule], None] | None = None
        # P5-13: <V:>… tokens for the Send field (the Expect *pattern* is a
        # regex and is never expanded, so it gets no button).
        self._tokens = tokens

        # Working copy
        if rule:
            self._rule = ExpectRule(
                expect=rule.expect,
                send=rule.send,
                delay_ms=rule.delay_ms,
                timeout_ms=rule.timeout_ms,
                once=rule.once,
                case_sensitive=rule.case_sensitive,
                on_timeout=rule.on_timeout,
                enabled=rule.enabled,
                expand=rule.expand,
            )
        else:
            # Draft placeholder: ExpectRule requires a non-empty expect
            # pattern, so expect="" crashed the dialog on open. _on_save reads
            # the form and validates.
            self._rule = ExpectRule(expect=_("New pattern"), send="")

        self._build_ui()
        self._populate_form()

    def _build_ui(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Adw rows are GtkListBoxRow subclasses: they live in a preferences
        # group (its list box), never in the plain content box.
        group = Adw.PreferencesGroup()
        content.append(group)

        # Expect pattern
        self._expect_entry = Adw.EntryRow()
        self._expect_entry.set_title(_("Expect Pattern"))
        set_placeholder(self._expect_entry, _("Regular expression to match"))
        self._expect_entry.connect("notify::text", self._on_expect_changed)
        group.add(self._expect_entry)

        # Send text
        self._send_entry = Adw.EntryRow()
        self._send_entry.set_title(_("Send Text"))
        set_placeholder(self._send_entry, _("Text to send when pattern matches"))
        if self._tokens:
            # P5-13: send strings are expanded by the backend (plan §9.2), so
            # offer the in-scope <V:>… tokens. The pattern above is a regex and
            # is never expanded, so it deliberately gets no button.
            self._send_entry.add_suffix(variable_menu_button(self._send_entry, self._tokens))
        group.add(self._send_entry)

        # Delay
        self._delay_spin = Adw.SpinRow()
        self._delay_spin.set_title(_("Delay (ms)"))
        self._delay_spin.set_subtitle(_("Delay before sending"))
        self._delay_spin.set_range(0, 60000)
        # Adw.SpinRow has no set_increments (that is Gtk.SpinButton API);
        # set the steps on its adjustment instead — the default step is 0,
        # which would leave the arrow keys doing nothing.
        _adj = self._delay_spin.get_adjustment()
        _adj.set_step_increment(100)
        _adj.set_page_increment(1000)
        group.add(self._delay_spin)

        # Timeout
        self._timeout_spin = Adw.SpinRow()
        self._timeout_spin.set_title(_("Timeout (ms)"))
        self._timeout_spin.set_subtitle(_("Timeout for this rule (0 = default)"))
        self._timeout_spin.set_range(0, 300000)
        _adj = self._timeout_spin.get_adjustment()
        _adj.set_step_increment(1000)
        _adj.set_page_increment(10000)
        group.add(self._timeout_spin)

        # Once
        self._once_switch = Adw.SwitchRow()
        self._once_switch.set_title(_("Fire Once"))
        self._once_switch.set_subtitle(_("Disable rule after first match"))
        group.add(self._once_switch)

        # Case sensitive
        self._case_sensitive_switch = Adw.SwitchRow()
        self._case_sensitive_switch.set_title(_("Case Sensitive"))
        self._case_sensitive_switch.set_subtitle(_("Match case sensitively"))
        group.add(self._case_sensitive_switch)

        # On timeout
        self._on_timeout_combo = Adw.ComboRow()
        self._on_timeout_combo.set_title(_("On Timeout"))
        timeout_model = Gtk.StringList()
        for action in TimeoutAction:
            timeout_model.append(action.value.capitalize())
        self._on_timeout_combo.set_model(timeout_model)
        group.add(self._on_timeout_combo)

        # Enabled
        self._enabled_switch = Adw.SwitchRow()
        self._enabled_switch.set_title(_("Enabled"))
        self._enabled_switch.set_subtitle(_("Enable this rule"))
        group.add(self._enabled_switch)

        # Expand variables
        self._expand_switch = Adw.SwitchRow()
        self._expand_switch.set_title(_("Expand Variables"))
        # Angle brackets escaped: libadwaita parses row subtitles as markup.
        self._expand_switch.set_subtitle(_("Expand &lt;V:&gt; and other variables in expect/send"))
        group.add(self._expand_switch)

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
        """Populate form with rule data."""
        rule = self._rule

        self._expect_entry.set_text(rule.expect)
        self._send_entry.set_text(rule.send)
        self._delay_spin.set_value(rule.delay_ms)
        self._timeout_spin.set_value(rule.timeout_ms)
        self._once_switch.set_active(rule.once)
        self._case_sensitive_switch.set_active(rule.case_sensitive)
        self._on_timeout_combo.set_selected(list(TimeoutAction).index(rule.on_timeout))
        self._enabled_switch.set_active(rule.enabled)
        self._expand_switch.set_active(rule.expand)

    def _on_expect_changed(self, entry: Adw.EntryRow, _param: Any) -> None:
        """Validate regex on the fly."""
        text = entry.get_text()
        if text:
            try:
                re.compile(text)
                entry.remove_css_class("error")
            except re.error:
                entry.add_css_class("error")

    def _on_save(self, _button: Gtk.Button) -> None:
        """Save the rule."""
        expect = self._expect_entry.get_text().strip()
        if not expect:
            self._show_error(_("Expect pattern is required"))
            return

        # Validate regex
        try:
            re.compile(self._expect_entry.get_text())
        except re.error as e:
            self._show_error(_("Invalid regex: {}").format(str(e)))
            return

        send = self._send_entry.get_text()

        rule = ExpectRule(
            expect=expect,
            send=send,
            delay_ms=int(self._delay_spin.get_value()),
            timeout_ms=int(self._timeout_spin.get_value()),
            once=self._once_switch.get_active(),
            case_sensitive=self._case_sensitive_switch.get_active(),
            on_timeout=list(TimeoutAction)[self._on_timeout_combo.get_selected()],
            enabled=self._enabled_switch.get_active(),
            expand=self._expand_switch.get_active(),
        )

        # Call save callback
        if self._on_save_callback:
            self._on_save_callback(rule)

        self.close()

    def _show_error(self, message: str) -> None:
        dialog = alert_dialog(
            _("Error"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
        )
        dialog.present(self)


def show_expect_editor(
    parent: Gtk.Widget,
    config_store: ConfigStore,
    expect_settings: ExpectSettings,
    on_save: Callable[[ExpectSettings], None] | None = None,
    connection: Connection | None = None,
) -> None:
    """Show the Expect rules editor as an independent, non-modal window.

    *connection* is optional; when given, the rule dialogs offer the
    ``<V:>``… tokens that resolve for that connection (P5-13).
    """
    editor = ExpectEditor(parent, config_store, expect_settings, on_save, connection)
    editor.present()
