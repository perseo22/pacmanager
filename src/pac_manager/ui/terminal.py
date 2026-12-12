"""VTE terminal widget wrapper (P3-01/P3-09).

Wraps ``Vte.Terminal`` with configuration from settings/profile:
font, scrollback, cursor, bell, colors from themes, selection clipboard,
hyperlink handling, ``Gtk.ScrolledWindow`` integration, focus on click.
Terminal search, clipboard, zoom, clear, reset (P3-09).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import gi

gi.require_version("Vte", "3.91")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk, Gtk, Vte  # noqa: E402

from pac_manager.core.model import TerminalSettings  # noqa: E402
from pac_manager.ui.terminal_themes import apply_theme  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


class TerminalWidget(Gtk.ScrolledWindow):  # type: ignore[misc]
    """A configured VTE terminal wrapped in a scrolled window."""

    def __init__(
        self,
        settings: TerminalSettings | None = None,
        config_store: ConfigStore | None = None,
    ) -> None:
        super().__init__()
        self._settings = settings or TerminalSettings()
        self._config_store = config_store
        self._font_size = 10  # Base font size for zoom
        self._zoom_level = 0  # Zoom level (0 = default)

        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        # Create VTE terminal
        self.terminal = Vte.Terminal()
        self.terminal.set_hexpand(True)
        self.terminal.set_vexpand(True)

        # Configure terminal
        self._apply_settings()

        # Add to scrolled window
        self.set_child(self.terminal)

        # Focus on click (GTK 4 uses GestureClick)
        click_gesture = Gtk.GestureClick.new()
        click_gesture.connect("pressed", self._on_button_press)
        self.terminal.add_controller(click_gesture)

        # Hyperlink handling - VTE 3.91 API changed, skip for now
        # TODO: Implement hyperlink handling for VTE 3.91

        # Selection clipboard
        self.terminal.set_mouse_autohide(True)

    def _apply_settings(self) -> None:
        """Apply all terminal settings from the settings object."""
        # Font
        font_desc = self._settings.font
        if font_desc:
            from gi.repository import Pango

            font = Pango.FontDescription(font_desc)
            self.terminal.set_font(font)

        # Scrollback
        self.terminal.set_scrollback_lines(self._settings.scrollback)

        # Cursor
        cursor_shape = self._settings.cursor_shape.value
        if cursor_shape == "block":
            self.terminal.set_cursor_shape(Vte.CursorShape.BLOCK)
        elif cursor_shape == "ibeam":
            self.terminal.set_cursor_shape(Vte.CursorShape.IBEAM)
        elif cursor_shape == "underline":
            self.terminal.set_cursor_shape(Vte.CursorShape.UNDERLINE)
        self.terminal.set_cursor_blink_mode(
            Vte.CursorBlinkMode.ON if self._settings.cursor_blink else Vte.CursorBlinkMode.OFF
        )

        # Bell - VTE 3.91 (0.84+) only has audible-bell property
        # Visual bell is automatic when audible bell is disabled
        bell_mode = self._settings.bell.value
        if bell_mode == "visual":
            self.terminal.set_audible_bell(False)
        elif bell_mode == "system":
            self.terminal.set_audible_bell(True)
        else:  # none
            self.terminal.set_audible_bell(False)

        # Theme / Colors
        if self._settings.theme and self._settings.theme != "System":
            apply_theme(self.terminal, self._settings.theme)
        elif self._settings.palette:
            # Custom palette
            self._apply_custom_palette()

        # Word chars for selection (VTE 3.91 uses word-char-exceptions property)
        if self._settings.word_chars:
            self.terminal.set_word_char_exceptions(self._settings.word_chars)

    def _apply_custom_palette(self) -> None:
        """Apply custom color palette from settings."""
        from gi.repository import Gdk

        if not self._settings.palette:
            return

        colors = []
        for color_hex in self._settings.palette.values():
            color = Gdk.RGBA()
            color.parse(color_hex)
            colors.append(color)
        self.terminal.set_colors(None, None, colors)

    def _on_button_press(
        self, _gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float
    ) -> None:
        """Focus terminal on click (GTK 4 GestureClick)."""
        self.terminal.grab_focus()

    def _on_hyperlink_hover(self, _terminal: Vte.Terminal, uri: str | None) -> None:
        """Handle hyperlink hover - could show tooltip or change cursor."""
        if uri:
            self.terminal.set_cursor(Gdk.Cursor.new_from_name("pointer", None))
        else:
            self.terminal.set_cursor(None)

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def feed(self, data: bytes) -> None:
        """Feed raw bytes to the terminal."""
        # VTE 3.91 expects a list of integers (bytes)
        self.terminal.feed(list(data))

    def feed_child(self, data: bytes) -> None:
        """Feed data to the child process (alias for feed)."""
        self.feed(data)

    def get_terminal(self) -> Vte.Terminal:
        """Return the underlying VTE terminal."""
        return self.terminal

    def set_font(self, font_desc: str) -> None:
        """Set terminal font."""
        from gi.repository import Pango

        font = Pango.FontDescription(font_desc)
        self.terminal.set_font(font)
        self._settings.font = font_desc

    def zoom_in(self) -> None:
        """Increase font size."""
        self._zoom_level += 1
        self._update_font_size()

    def zoom_out(self) -> None:
        """Decrease font size."""
        self._zoom_level -= 1
        self._update_font_size()

    def zoom_reset(self) -> None:
        """Reset font size to default."""
        self._zoom_level = 0
        self._update_font_size()

    def _update_font_size(self) -> None:
        """Update font size based on zoom level."""
        from gi.repository import Pango

        # Parse base font to get family and base size
        font_desc = self._settings.font
        if font_desc:
            import re

            # Parse font description like "Monospace 11" or "Monospace 11 Bold"
            match = re.match(r"^(.+?)\s+(\d+)(?:\s+(Bold|Italic|Oblique))?$", font_desc)
            if match:
                family = match.group(1)
                base_size = int(match.group(2))
                style = match.group(3) or ""
                new_size = max(1, base_size + self._zoom_level)
                new_desc = f"{family} {new_size}"
                if style:
                    new_desc += f" {style}"
            else:
                # Fallback: just adjust size
                new_desc = font_desc
        else:
            new_desc = f"Monospace {10 + self._zoom_level}"

        font = Pango.FontDescription(new_desc)
        self.terminal.set_font(font)
        self._settings.font = new_desc

    def set_theme(self, theme_name: str) -> bool:
        """Set terminal color theme."""
        if apply_theme(self.terminal, theme_name):
            self._settings.theme = theme_name
            return True
        return False

    def set_colors(
        self,
        foreground: str | None,
        background: str | None,
        palette: list[str] | None = None,
    ) -> None:
        """Set terminal colors directly."""
        from gi.repository import Gdk

        if foreground:
            fg = Gdk.RGBA()
            fg.parse(foreground)
            self.terminal.set_color_foreground(fg)
        if background:
            bg = Gdk.RGBA()
            bg.parse(background)
            self.terminal.set_color_background(bg)
        if palette:
            colors = []
            for color_hex in palette:
                color = Gdk.RGBA()
                color.parse(color_hex)
                colors.append(color)
            self.terminal.set_colors(None, None, colors)

    def copy_selection(self) -> None:
        """Copy current selection to clipboard."""
        self.terminal.copy_clipboard_format(Vte.CopyFormat.TEXT)

    def paste_clipboard(self) -> None:
        """Paste clipboard contents to terminal."""
        self.terminal.paste_clipboard()

    def clear(self) -> None:
        """Clear terminal screen and scrollback."""
        self.terminal.reset(True, True)

    def reset(self) -> None:
        """Reset terminal state (soft reset)."""
        self.terminal.reset(False, True)

    def get_selection(self) -> str:
        """Get current text selection."""
        has_selection, text = self.terminal.get_selection()
        return text if has_selection else ""

    def has_selection(self) -> bool:
        """Check if there's a text selection."""
        has_selection, _ = self.terminal.get_selection()
        return bool(has_selection)

    # -----------------------------------------------------------------------
    # Search (P3-09)
    # -----------------------------------------------------------------------

    def search_init(self, pattern: str, regex: bool = False, case_sensitive: bool = False) -> bool:
        """Initialize terminal search with a pattern.

        Args:
            pattern: Search pattern string
            regex: Whether to treat pattern as regex
            case_sensitive: Whether search is case sensitive

        Returns:
            True if search was initialized and found a match, False otherwise
        """
        if not pattern:
            return False

        # Clear any existing search
        self.terminal.search_set_regex(None, 0)

        flags = 0
        if regex:
            flags |= Vte.RegexFlags.PCRE2
        if not case_sensitive:
            flags |= Vte.RegexFlags.CASELESS

        # Create regex for search
        search_regex = Vte.Regex.new_for_search(pattern, len(pattern), flags)
        self.terminal.search_set_regex(search_regex, flags)
        self.terminal.search_set_wrap_around(True)

        # Find first match
        return bool(self.terminal.search_find_next())

    def search_next(self) -> bool:
        """Find next search match.

        Returns:
            True if a match was found, False otherwise
        """
        return bool(self.terminal.search_find_next())

    def search_prev(self) -> bool:
        """Find previous search match.

        Returns:
            True if a match was found, False otherwise
        """
        return bool(self.terminal.search_find_previous())

    def search_clear(self) -> None:
        """Clear search highlighting."""
        self.terminal.search_set_regex(None, 0)

    # -----------------------------------------------------------------------
    # Lifecycle
    # -----------------------------------------------------------------------

    def do_destroy(self) -> None:
        """Clean up on destroy."""
        super().do_destroy()
