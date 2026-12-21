"""Rich command/script editor for cluster scripts (GtkSourceView).

The cluster script editor used to be a single-line ``Adw.EntryRow``. Scripts
are shell commands that benefit from syntax colouring, multi-line editing,
and completion/insertion of the variable tokens that cluster scripts expand
at run time (plan §9.1/§9.2, P5-13).

When **GtkSourceView 5** (the GTK 4 build) is installed, the editor is a
``GtkSource.View`` with shell syntax highlighting. It is present in the
GNOME Flatpak runtime and packaged as ``gtksourceview5`` on most distros.
If the typelib is unavailable the editor degrades gracefully to a
plain monospaced ``Gtk.TextView`` — variables, completion and saving all
still work, only syntax colouring is absent (recorded in plan §2.5 ADR-005).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from gettext import gettext as _

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, Gtk  # noqa: E402

try:
    gi.require_version("GtkSource", "5")
    from gi.repository import GtkSource

    HAS_GTKSOURCE = True
except (ImportError, ValueError):  # pragma: no cover - depends on system typelib
    GtkSource = None
    HAS_GTKSOURCE = False

from pac_manager.ui.variable_insert import (  # noqa: E402
    TokenChoice,
    TokenSection,
    insert_token,
    variable_menu_button,
)

log = logging.getLogger(__name__)

#: Token prefix typed before the cursor that triggers completion, e.g. ``<V``
#: or ``<CTRL_``. Matching is case-sensitive because tokens are.
_COMPLETION_PREFIX = re.compile(r"<[A-Z_][A-Z0-9_]*(?::[A-Za-z0-9_]*)?$")
_MAX_COMPLETION_ITEMS = 80


class ScriptEditor(Gtk.Box):  # type: ignore[misc]
    """A multi-line command editor with variable tokens and completion."""

    def __init__(
        self,
        sections: Sequence[TokenSection],
        text: str = "",
        *,
        placeholder: str = "",
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._sections = list(sections)
        self._tokens: list[TokenChoice] = [
            choice for section in self._sections for choice in section.choices
        ]
        self._completion_choices: list[TokenChoice] = []
        self._completion_start: int | None = None
        self._completion_end: int | None = None
        self._suppress_completion = False

        self._buffer, self._view = self._build_view(placeholder)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        label = Gtk.Label(label=_("Command"), xalign=0)
        label.set_hexpand(True)
        header.append(label)
        self._variable_button = variable_menu_button(self._buffer, self._sections)
        header.append(self._variable_button)
        self.append(header)

        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._scrolled.set_min_content_height(150)
        self._scrolled.set_vexpand(True)
        self._scrolled.add_css_class("script-editor")
        self._scrolled.set_child(self._view)
        self.append(self._scrolled)

        self._build_completion()

        self._buffer.connect("changed", self._on_buffer_changed)
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_key_pressed)
        self._view.add_controller(controller)

        self.set_text(text)

    # -- construction ------------------------------------------------------

    def _build_view(self, placeholder: str) -> tuple[Gtk.TextBuffer, Gtk.TextView]:
        """Create the buffer/view pair, using GtkSourceView when available."""
        if HAS_GTKSOURCE and GtkSource is not None:
            buffer = GtkSource.Buffer()
            view = GtkSource.View()
            view.set_buffer(buffer)
            language = GtkSource.LanguageManager.get_default().get_language("sh")
            if language is not None:
                buffer.set_language(language)
            buffer.set_highlight_syntax(True)
            try:
                scheme = GtkSource.StyleSchemeManager.get_default().get_scheme("Adwaita")
                if scheme is not None:
                    buffer.set_style_scheme(scheme)
            except Exception:  # pragma: no cover - optional style scheme
                log.debug("Could not apply the Adwaita GtkSource style scheme", exc_info=True)
            view.set_auto_indent(True)
            view.set_smart_backspace(True)
            view.set_highlight_current_line(True)
            view.set_tab_width(4)
            view.set_insert_spaces_instead_of_tabs(True)
            buffer_type: Gtk.TextBuffer = buffer
        else:
            buffer = Gtk.TextBuffer()
            view = Gtk.TextView.new_with_buffer(buffer)
            buffer_type = buffer

        view.set_monospace(True)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_left_margin(10)
        view.set_right_margin(10)
        view.set_top_margin(8)
        view.set_bottom_margin(8)
        if placeholder:
            view.set_tooltip_text(placeholder)
        return buffer_type, view

    def _build_completion(self) -> None:
        """Create the inline token-completion popover."""
        self._completion_popover = Gtk.Popover(has_arrow=False)
        self._completion_popover.set_parent(self._view)
        self._completion_popover.set_autohide(True)
        self._completion_popover.connect("closed", self._on_completion_closed)

        self._completion_list = Gtk.ListBox()
        self._completion_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._completion_list.connect("row-activated", self._on_completion_row_activated)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_max_content_height(260)
        scroll.set_propagate_natural_height(True)
        scroll.set_child(self._completion_list)
        self._completion_popover.set_child(scroll)

    # -- text --------------------------------------------------------------

    def get_text(self) -> str:
        """Return the editor's current text."""
        start, end = self._buffer.get_bounds()
        return str(self._buffer.get_text(start, end, True))

    def set_text(self, text: str) -> None:
        """Replace the editor's content and put the cursor at the end."""
        self._suppress_completion = True
        try:
            self._buffer.set_text(text)
            self._buffer.place_cursor(self._buffer.get_end_iter())
            self._buffer.set_modified(False)
        finally:
            self._suppress_completion = False

    # -- completion --------------------------------------------------------

    def _prefix_at_cursor(self) -> str | None:
        offset = self._buffer.get_iter_at_mark(self._buffer.get_insert()).get_offset()
        start = self._buffer.get_start_iter()
        insert = self._buffer.get_iter_at_offset(offset)
        text = str(self._buffer.get_text(start, insert, True))
        match = _COMPLETION_PREFIX.search(text[-128:])
        return match.group(0) if match else None

    def _matching_choices(self, prefix: str) -> list[TokenChoice]:
        if not prefix:
            return list(self._tokens)
        return [choice for choice in self._tokens if choice.token.startswith(prefix)]

    def show_completion(self, prefix: str | None = None) -> bool:
        """Show token completion for *prefix* (or the text at the cursor).

        Passing an explicit ``""`` lists every available token (what
        Ctrl+Space does). Returns whether the completion popover is showing.
        """
        if prefix is None:
            prefix = self._prefix_at_cursor()
            if prefix is None:
                return False
        choices = self._matching_choices(prefix)
        if not choices:
            self._popdown_completion()
            return False
        choices = choices[:_MAX_COMPLETION_ITEMS]
        offset = self._buffer.get_iter_at_mark(self._buffer.get_insert()).get_offset()
        self._completion_start = max(0, offset - len(prefix))
        self._completion_end = offset
        self._completion_choices = choices

        self._completion_list.remove_all()
        rows: list[Gtk.ListBoxRow] = []
        for choice in choices:
            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_margin_top(4)
            box.set_margin_bottom(4)
            box.set_margin_start(8)
            box.set_margin_end(8)
            token_label = Gtk.Label(label=choice.token, xalign=0)
            box.append(token_label)
            if choice.detail:
                detail = Gtk.Label(label=choice.detail, xalign=1)
                detail.add_css_class("dim-label")
                detail.add_css_class("caption")
                detail.set_hexpand(True)
                detail.set_ellipsize(3)  # Pango.EllipsizeMode.END
                box.append(detail)
            row.set_child(box)
            self._completion_list.append(row)
            rows.append(row)
        self._completion_list.select_row(rows[0])
        self._completion_popover.popup()
        return True

    def _on_buffer_changed(self, _buffer: Gtk.TextBuffer) -> None:
        if self._suppress_completion:
            return
        prefix = self._prefix_at_cursor()
        if prefix is not None and len(prefix) >= 2:
            self.show_completion(prefix)
        elif self._completion_popover.get_visible():
            self._popdown_completion()

    def _popdown_completion(self) -> None:
        if self._completion_popover.get_visible():
            self._completion_popover.popdown()
        self._completion_start = None
        self._completion_end = None
        self._completion_choices = []
        self._completion_list.remove_all()

    def _on_completion_closed(self, _popover: Gtk.Popover) -> None:
        self._completion_start = None
        self._completion_end = None
        self._completion_choices = []
        self._completion_list.remove_all()

    def _on_completion_row_activated(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        index = row.get_index()
        if 0 <= index < len(self._completion_choices):
            self._accept_completion(self._completion_choices[index])

    def _accept_completion(self, choice: TokenChoice) -> None:
        start = self._completion_start
        end = self._completion_end
        buffer = self._buffer
        self._suppress_completion = True
        try:
            buffer.begin_user_action()
            if start is not None and end is not None and end >= start:
                buffer.delete(buffer.get_iter_at_offset(start), buffer.get_iter_at_offset(end))
                buffer.place_cursor(buffer.get_iter_at_offset(start))
            insert_token(buffer, choice)
            buffer.end_user_action()
        finally:
            self._suppress_completion = False
        self._popdown_completion()
        self._view.grab_focus()

    def _move_completion_selection(self, delta: int) -> None:
        count = len(self._completion_choices)
        if count == 0:
            return
        selected = self._completion_list.get_selected_row()
        index = selected.get_index() if selected is not None else 0
        new_index = max(0, min(count - 1, index + delta))
        row = self._completion_list.get_row_at_index(new_index)
        if row is not None:
            self._completion_list.select_row(row)

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        visible = self._completion_popover.get_visible()
        if visible:
            if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
                self._move_completion_selection(1)
                return True
            if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
                self._move_completion_selection(-1)
                return True
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab):
                selected = self._completion_list.get_selected_row()
                if selected is not None:
                    index = selected.get_index()
                    if 0 <= index < len(self._completion_choices):
                        self._accept_completion(self._completion_choices[index])
                return True
            if keyval == Gdk.KEY_Escape:
                self._popdown_completion()
                return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and keyval == Gdk.KEY_space:
            return self.show_completion("")
        return False

    # -- cleanup / properties ---------------------------------------------

    def do_destroy(self) -> None:
        """Detach the popover so nothing keeps the view alive."""
        parent = self._completion_popover.get_parent()
        if parent is not None:
            self._completion_popover.popdown()
            self._completion_popover.unparent()
        super().do_destroy()

    @property
    def view(self) -> Gtk.TextView:
        return self._view

    @property
    def buffer(self) -> Gtk.TextBuffer:
        return self._buffer

    @property
    def variable_button(self) -> Gtk.MenuButton:
        return self._variable_button

    @property
    def completion_popover(self) -> Gtk.Popover:
        return self._completion_popover

    @property
    def completion_list(self) -> Gtk.ListBox:
        return self._completion_list

    @property
    def completion_choices(self) -> list[TokenChoice]:
        return list(self._completion_choices)


__all__ = ["HAS_GTKSOURCE", "ScriptEditor"]
