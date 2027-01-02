"""VTE terminal widget wrapper (P3-01/P3-09).

Wraps ``Vte.Terminal`` with configuration from settings/profile:
font, scrollback, cursor, bell, colors from themes, selection clipboard,
hyperlink handling, ``Gtk.ScrolledWindow`` integration, focus on click.
Terminal search, clipboard, zoom, clear, reset (P3-09).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Vte", "3.91")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Vte  # noqa: E402

from pac_manager.core.model import TerminalSettings  # noqa: E402
from pac_manager.ui.terminal_themes import apply_theme  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# libvte (3.91 / GTK4) search regex flags.
#
# The old ``Vte.RegexFlags`` enum is gone in this libvte; ``Vte.Regex`` is
# compiled with raw PCRE2 option bits (see <pcre2.h>).  ``Vte.REGEX_FLAGS_DEFAULT``
# already carries UTF / no-UTF-check / never-backslash-C.  Two more bits matter
# here:
#
#   * ``PCRE2_MULTILINE`` (0x400) — ``vte_terminal_search_set_regex`` has a
#     runtime check requiring it (the search runs over the whole scrollback,
#     where ``^``/``$`` must match at line boundaries).  Without it VTE logs
#     "runtime check failed: … _vte_regex_has_multiline_compile_flag".
#   * ``PCRE2_CASELESS`` (0x8) — case-insensitive search.
#
# These values are stable PCRE2 API constants (since 10.37); libvte exports no
# Python enum for them, hence the literals.
# ---------------------------------------------------------------------------
_PCRE2_MULTILINE = 0x400
_PCRE2_CASELESS = 0x8
_VTE_SEARCH_FLAGS = Vte.REGEX_FLAGS_DEFAULT | _PCRE2_MULTILINE


class TerminalWidget(Gtk.ScrolledWindow):  # type: ignore[misc]
    """A configured VTE terminal wrapped in a scrolled window."""

    def __init__(
        self,
        settings: TerminalSettings | None = None,
        config_store: ConfigStore | None = None,
    ) -> None:
        super().__init__()
        self._settings = settings or TerminalSettings()
        self._base_font = self._settings.font
        self._config_store = config_store
        self._font_size = 10  # Base font size for zoom
        self._zoom_level = 0  # Zoom level (0 = default)
        self._exit_page_shown: bool = False
        self._original_container: Gtk.Widget | None = None

        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_vexpand(True)
        self.set_hexpand(True)

        # Create VTE terminal
        self.terminal = Vte.Terminal()
        self.terminal.set_hexpand(True)
        self.terminal.set_vexpand(True)

        # Configure terminal
        self._apply_settings()

        # The scrolled window accepts exactly one child: wrap the terminal in
        # an Overlay so the floating search bar can sit above it.
        self._build_search_bar()
        overlay = Gtk.Overlay()
        overlay.set_child(self.terminal)
        overlay.add_overlay(self._search_revealer)
        # …and the "Connecting…" indicator, centred over the terminal while a
        # session is being established (the tab spinner alone is easy to miss).
        self._connecting_overlay = self._build_connecting_overlay()
        overlay.add_overlay(self._connecting_overlay)

        # Vertical scrollbar for the VTE scrollback. VTE manages its scrollback
        # buffer internally, so this ScrolledWindow never overflows and its own
        # scrollbar never appeared ("why is there no vertical scrollbar?").
        # VTE exposes the live scroll state through get_vadjustment() (it
        # updates it as the buffer scrolls — probe-verified); sharing that
        # adjustment with a real Gtk.Scrollbar makes the thumb follow wheel /
        # keyboard scrolling and lets dragging scroll the buffer.
        container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        container.append(overlay)
        self._scrollbar = Gtk.Scrollbar(orientation=Gtk.Orientation.VERTICAL)
        v_adjustment = self.terminal.get_vadjustment()
        if v_adjustment is not None:
            self._scrollbar.set_adjustment(v_adjustment)
        container.append(self._scrollbar)
        self.set_child(container)

        # Focus on click (GTK 4 uses GestureClick)
        click_gesture = Gtk.GestureClick.new()
        click_gesture.connect("pressed", self._on_button_press)
        self.terminal.add_controller(click_gesture)

        # Right-click context menu (button 3). VTE has no built-in menu, so the
        # app provides one; it reuses the window's terminal actions.
        right_click = Gtk.GestureClick.new()
        right_click.set_button(3)
        right_click.connect("pressed", self._on_right_click)
        self.terminal.add_controller(right_click)

        # Focus ring (CSS fades it in/out): the class toggles with keyboard or
        # pointer focus entering/leaving the VTE terminal.
        self.add_css_class("terminal-focus-ring")
        focus_controller = Gtk.EventControllerFocus.new()
        focus_controller.connect("enter", self._on_focus_enter)
        focus_controller.connect("leave", self._on_focus_leave)
        self.terminal.add_controller(focus_controller)

        # Hyperlinks (plan §3.3): detect them, show a pointer cursor on
        # hover, open with Ctrl+click via Gtk.UriLauncher.
        self._over_link = False
        self.terminal.set_allow_hyperlink(True)
        link_click = Gtk.GestureClick.new()
        link_click.set_button(1)
        link_click.connect("pressed", self._on_link_click)
        self.terminal.add_controller(link_click)
        link_motion = Gtk.EventControllerMotion.new()
        link_motion.connect("motion", self._on_link_motion)
        self.terminal.add_controller(link_motion)

        # Ctrl+Wheel to zoom font size (Ctrl+Wheel Up = zoom in, Ctrl+Wheel Down = zoom out)
        scroll_controller = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll_controller.connect("scroll", self._on_scroll_zoom)
        self.terminal.add_controller(scroll_controller)

        # Selection clipboard
        self.terminal.set_mouse_autohide(True)

        # PRIMARY selection (middle-click paste): VTE pastes
        # GDK_SELECTION_PRIMARY when the user clicks the middle mouse button,
        # but leaves *populating* PRIMARY to the application — so without this
        # the middle-click paste finds an empty PRIMARY and nothing happens.
        # Mirror the selection into PRIMARY as it changes (and in other apps).
        self.terminal.connect("selection-changed", self._on_selection_changed_primary)

    def _build_search_bar(self) -> None:
        """Build the floating incremental-search bar (hidden by default)."""
        self._search_revealer = Gtk.Revealer()
        self._search_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self._search_revealer.set_halign(Gtk.Align.END)
        self._search_revealer.set_valign(Gtk.Align.START)
        self._search_revealer.set_reveal_child(False)

        search_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        search_box.add_css_class("osd")
        search_box.set_margin_top(6)
        search_box.set_margin_end(6)

        # SearchEntry (not Entry): only SearchEntry has the search-changed
        # signal and search-appropriate styling.
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text(_("Search terminal…"))
        self._search_entry.set_width_chars(28)
        self._search_entry.connect("search-changed", self._on_search_changed)
        search_box.append(self._search_entry)

        close_btn = Gtk.Button(icon_name="window-close-symbolic")
        close_btn.set_valign(Gtk.Align.CENTER)
        close_btn.set_tooltip_text(_("Close search (Esc)"))
        close_btn.connect("clicked", lambda _: self.hide_search_bar())
        search_box.append(close_btn)

        self._search_revealer.set_child(search_box)

        # Capture-phase key handling: Enter/Shift+Enter cycle matches, Esc
        # closes. Consuming the keys here also prevents the entry's default
        # activate handling from double-firing.
        key_controller = Gtk.EventControllerKey.new()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_search_key)
        self._search_entry.add_controller(key_controller)

    def _build_connecting_overlay(self) -> Gtk.Widget:
        """Build the centred "Connecting…" indicator (hidden by default).

        The tab's loading spinner alone is easy to miss — the user reported
        seeing *no* feedback while a connection was being established. This
        sits centred over the terminal: an OSD pill with a spinner and a
        "Connecting…" label. The spinner is only started while shown, so it
        never burns CPU in the background.
        """
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.add_css_class("osd")
        box.add_css_class("terminal-connecting")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)

        self._connecting_spinner = Gtk.Spinner()
        self._connecting_spinner.set_size_request(16, 16)
        box.append(self._connecting_spinner)

        box.append(Gtk.Label(label=_("Connecting…")))
        box.set_visible(False)
        return box

    def show_connecting(self) -> None:
        """Show the centred "Connecting…" indicator while a session opens."""
        self._connecting_spinner.start()
        self._connecting_overlay.set_visible(True)

    def hide_connecting(self) -> None:
        """Hide the connecting indicator and stop its spinner."""
        self._connecting_overlay.set_visible(False)
        self._connecting_spinner.stop()

    def _on_search_changed(self, entry: Gtk.Entry) -> None:
        """Incremental search as the user types."""
        text = entry.get_text()
        if text:
            self.search_init(text)
        else:
            self.search_clear()

    def _on_search_key(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.hide_search_bar()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if state & Gdk.ModifierType.SHIFT_MASK:
                self.search_prev()
            else:
                self.search_next()
            return True
        return False

    def show_search_bar(self) -> None:
        """Reveal the search bar and focus it."""
        self._search_revealer.set_reveal_child(True)
        self._search_entry.grab_focus()

    def hide_search_bar(self) -> None:
        """Hide the search bar, clear highlighting, refocus the terminal."""
        self._search_revealer.set_reveal_child(False)
        self._search_entry.set_text("")
        self.search_clear()
        self.terminal.grab_focus()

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

        # Opacity (transparency) - VTE property range 0.0 (transparent) to 1.0 (opaque)
        if self._settings.opacity is not None:
            self.terminal.set_opacity(self._settings.opacity)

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

    def _on_right_click(
        self, _gesture: Gtk.GestureClick, _n_press: int, x: float, y: float
    ) -> None:
        """Show the terminal context menu on right-click (button 3).

        Focuses this terminal first: the menu's ``win.*`` actions resolve the
        *focused* terminal (``TabViewManager.get_focused_terminal``), so without
        this the menu could act on a different pane than the one clicked.
        """
        from pac_manager.ui.menus import build_terminal_context_menu

        self.terminal.grab_focus()
        # Offer only what makes sense here: a detached window already is the
        # tab's own window (no "Move to New Window"), and "Close Pane" needs a
        # split. get_root() is the hosting PacManagerWindow.
        window = self.get_root()
        is_detached = bool(getattr(window, "_is_detached", False))
        is_primary = bool(getattr(window, "is_primary_window", True))
        tab_manager = getattr(window, "_tab_manager", None)
        controller = tab_manager.get_pane_controller() if tab_manager is not None else None
        has_split = controller is not None and len(controller.leaves) > 1
        self._popup_menu(
            build_terminal_context_menu(
                show_move_to_new=not is_detached,
                show_move_to_main=not is_primary,
                show_close_pane=has_split,
            ),
            x,
            y,
        )

    def _popup_menu(self, menu: Gio.Menu, x: float, y: float) -> None:
        """Pop *menu* up at terminal coordinates (x, y)."""
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self.terminal)
        # Gdk.Rectangle is a Boxed struct: build it empty and set the fields
        # (the constructor-with-args form is deprecated and ignored).
        pointing = Gdk.Rectangle()
        pointing.x = int(x)
        pointing.y = int(y)
        pointing.width = 1
        pointing.height = 1
        popover.set_pointing_to(pointing)
        popover.popup()

    def _on_focus_enter(self, _controller: Gtk.EventControllerFocus) -> None:
        """Show the soft focus ring while the terminal owns keyboard focus."""
        self.add_css_class("pac-focused")

    def _on_focus_leave(self, _controller: Gtk.EventControllerFocus) -> None:
        """Fade the focus ring out when focus moves elsewhere."""
        self.remove_css_class("pac-focused")

    #: URI schemes Ctrl+click will open (VTE does not validate returned
    #: strings, so filter to schemes a desktop can handle safely).
    _SAFE_URI_SCHEMES = ("http://", "https://", "file://", "mailto:")

    def _link_at(self, x: float, y: float) -> str | None:
        """Return the safe hyperlink URI at terminal coords, else None."""
        try:
            uri = self.terminal.check_hyperlink_at(x, y)
        except Exception:
            return None
        if not uri:
            return None
        if not uri.lower().startswith(self._SAFE_URI_SCHEMES):
            return None
        return str(uri)

    def _on_link_click(
        self,
        gesture: Gtk.GestureClick,
        _n_press: int,
        x: float,
        y: float,
    ) -> None:
        """Open the hyperlink under the cursor on Ctrl+click."""
        state = gesture.get_current_event_state()
        if state & Gdk.ModifierType.CONTROL_MASK:
            uri = self._link_at(x, y)
            if uri:
                self._open_uri(uri)

    def _on_link_motion(self, _controller: Gtk.EventControllerMotion, x: float, y: float) -> None:
        """Pointer-cursor feedback while hovering a hyperlink."""
        over_link = self._link_at(x, y) is not None
        if over_link != self._over_link:
            self._over_link = over_link
            self.terminal.set_cursor(
                Gdk.Cursor.new_from_name("pointer", None) if over_link else None
            )

    def _on_scroll_zoom(self, _controller: Gtk.EventControllerScroll, dx: float, dy: float) -> bool:
        """Handle Ctrl+Wheel for font zoom.

        Returns True to stop propagation when Ctrl is held (we handled the zoom),
        False otherwise to let the normal scroll behaviour pass through.
        """
        # Gtk.EventController owns the current event state (Vte.Terminal does
        # not expose get_current_event_state).
        state = _controller.get_current_event_state()
        if state & Gdk.ModifierType.CONTROL_MASK:
            if dy < 0:
                # Wheel up = zoom in
                self.zoom_in()
            elif dy > 0:
                # Wheel down = zoom out
                self.zoom_out()
            return True  # Event handled
        return False  # Let normal scrolling happen

    def _open_uri(self, uri: str) -> None:
        """Open *uri* with the desktop default handler."""
        launcher = Gtk.UriLauncher.new(uri)
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None

        def on_result(_launcher: Gtk.UriLauncher, result: Gio.AsyncResult) -> None:
            try:
                _launcher.launch_finish(result)
            except GLib.Error as exc:
                log.warning("could not open hyperlink %r: %s", uri, exc)

        launcher.launch(parent, None, on_result)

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
        self._base_font = font_desc
        self._zoom_level = 0
        self.terminal.set_font(font)
        self._settings.font = font_desc

    def set_opacity(self, opacity: float) -> None:
        """Set terminal opacity (transparency). 0.0 = transparent, 1.0 = opaque."""
        self.terminal.set_opacity(opacity)
        self._settings.opacity = opacity

    def show_exit_page(
        self,
        title: str,
        description: str,
        on_reconnect: Callable[[], None] | None = None,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        """Show an exit page with Reconnect/Close buttons, replacing the terminal.

        Stores the original container to restore later via hide_exit_page().
        """
        if hasattr(self, "_exit_page_shown") and self._exit_page_shown:
            return
        # Store original container
        self._original_container = self.get_child()
        # Create exit page
        placeholder = Adw.StatusPage()
        placeholder.set_icon_name("dialog-warning-symbolic")
        placeholder.set_title(title)
        placeholder.set_description(description)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_top(12)

        if on_reconnect:
            btn_reconnect = Gtk.Button(label=_("Reconnect"))
            btn_reconnect.add_css_class("pac-primary")
            btn_reconnect.connect("clicked", lambda _: on_reconnect())
            box.append(btn_reconnect)

        if on_close:
            btn_close = Gtk.Button(label=_("Close"))
            btn_close.connect("clicked", lambda _: on_close())
            box.append(btn_close)

        placeholder.set_child(box)
        placeholder.set_vexpand(True)

        self.set_child(placeholder)
        self._exit_page_shown = True

    def hide_exit_page(self) -> None:
        """Restore the original terminal container."""
        if not getattr(self, "_exit_page_shown", False):
            return
        if self._original_container is not None:
            self.set_child(self._original_container)
        self._exit_page_shown = False
        self._original_container = None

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

        # Parse the base font (not the previous zoom result) so repeated zoom
        # steps are linear and zoom_reset restores the original size.
        font_desc = self._base_font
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

    def _on_selection_changed_primary(self, _terminal: Vte.Terminal) -> None:
        """Mirror the current selection into the PRIMARY clipboard.

        VTE pastes PRIMARY on a middle-click (``vte_terminal_paste_primary``)
        but does not populate PRIMARY from the terminal's own selection, so
        middle-click paste would find it empty. Copying on selection makes
        middle-click paste work in the terminal and in other applications.
        """
        if self.terminal.get_has_selection():
            self.terminal.copy_primary()

    def copy_selection(self) -> None:
        """Copy current selection to clipboard."""
        # VTE's enum is ``Vte.Format`` (TEXT/HTML); ``Vte.CopyFormat`` does
        # not exist and raised AttributeError on every copy.
        self.terminal.copy_clipboard_format(Vte.Format.TEXT)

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
        """Get current text selection.

        VTE 0.84 has no ``get_selection()`` (that was the old API); the
        selection is read via ``get_has_selection()`` + ``get_text_selected()``
        (which takes a ``Vte.Format``). Calling the old method raised
        ``AttributeError``.
        """
        if not self.terminal.get_has_selection():
            return ""
        text = self.terminal.get_text_selected(Vte.Format.TEXT)
        return text or ""

    def has_selection(self) -> bool:
        """Check if there's a text selection."""
        return bool(self.terminal.get_has_selection())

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

        # libvte 3.91 dropped Vte.RegexFlags: the regex is compiled with raw
        # PCRE2 bits (see _VTE_SEARCH_FLAGS above).  Multiline is always
        # required by the search runtime check; caseless is added when the
        # search is case-insensitive (the default).
        flags = _VTE_SEARCH_FLAGS
        if not case_sensitive:
            flags |= _PCRE2_CASELESS

        # A literal search must escape regex metacharacters, or "hello (world"
        # would fail to compile (unbalanced group) or match the wrong things.
        needle = pattern if regex else re.escape(pattern)

        try:
            search_regex = Vte.Regex.new_for_search(needle, -1, flags)
        except GLib.Error as exc:
            # An invalid regex (only reachable when *regex* is True) should not
            # crash the search-as-you-type handler.
            log.debug("terminal search: invalid pattern %r: %s", pattern, exc)
            return False

        self.terminal.search_set_regex(search_regex, 0)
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
