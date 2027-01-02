"""Preferences window with all settings pages (P2-07).

Pages: Appearance, Behavior, Terminal, Logging, Secrets,
Clusters, Keybindings, Advanced.
Every setting maps 1:1 to ``settings.*`` and writes immediately
through ``ConfigStore.transaction()``.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, GLib, GObject, Gtk  # noqa: E402

from pac_manager.core.model import (  # noqa: E402
    BellMode,
    CursorShape,
    DoubleClickAction,
    SecretBackend,
    Settings,
    SidebarPosition,
)
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
    wrap_with_headerbar,
)
from pac_manager.ui.regex_tester import show_regex_tester  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.secrets.base import SecretStore
    from pac_manager.secrets.migration import MigrationResult

log = logging.getLogger(__name__)

#: (display name, locale code) for the Language selector. "" = follow the
#: system locale. Codes match the compiled translations in po/LINGUAS.
_LANGUAGES: list[tuple[str, str]] = [
    (_("System (default)"), ""),
    (_("English"), "en"),
    (_("Español"), "es"),
    (_("Français"), "fr"),
    (_("Italiano"), "it"),
    (_("Deutsch"), "de"),
    (_("中文 (Zhōngwén)"), "zh_CN"),
    (_("日本語 (Nihongo)"), "ja"),
]

#: Order of the secret-backend choices in the Preferences combo. The combo
#: index maps onto this list, so the row setup, the change handler and the
#: migration dialogs all agree on which index means which backend.
_SECRET_BACKEND_ORDER: list[SecretBackend] = [
    SecretBackend.AUTO,
    SecretBackend.ENCRYPTED,
    SecretBackend.LIBSECRET,
    SecretBackend.KEEPASS,
    SecretBackend.NONE,
]

#: Order of the sidebar-position choices in Preferences (index 0 = left).
_SIDEBAR_POSITION_ORDER: list[SidebarPosition] = [
    SidebarPosition.LEFT,
    SidebarPosition.RIGHT,
]


class PreferencesWindow(Adw.Window):  # type: ignore[misc]
    """Application preferences — an independent, non-modal window."""

    def __init__(self, config_store: ConfigStore, parent: Gtk.Window | None = None) -> None:
        super().__init__()
        self._config_store = config_store
        # Guards for the backend-switch flow: suppress re-entrancy while the
        # combo is moved programmatically, and ignore notifications while a
        # migration is running in the background.
        self._backend_row_suppress = False
        self._migration_busy = False
        self.set_title(_("Preferences"))
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self._build_ui()
        close_on_escape(self)

    def _build_ui(self) -> None:
        """Build the window shell and all preference pages.

        A plain ``Adw.Window`` with ``Gtk.StackSidebar`` + ``Gtk.Stack``:
        ``Adw.PreferencesWindow`` is deprecated since libadwaita 1.6, and
        ``Adw.PreferencesDialog`` is an in-window modal sheet — this screen
        is a plain independent, non-modal window.
        """
        self._pages_stack = Gtk.Stack()
        self._pages_stack.set_hexpand(True)
        self._pages_stack.set_vexpand(True)
        self._pages_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self._pages_sidebar = Gtk.StackSidebar()
        self._pages_sidebar.set_stack(self._pages_stack)
        self._pages_sidebar.set_size_request(200, -1)

        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        nav.set_hexpand(True)
        nav.set_vexpand(True)
        nav.append(self._pages_sidebar)
        nav.append(self._pages_stack)

        wrap_with_headerbar(self, nav)
        self._build_pages()

    def _add_page(self, page: Adw.PreferencesPage, name: str) -> None:
        """Add a preferences page to the sidebar stack."""
        self._pages_stack.add_titled(page, name, page.get_title() or name)

    def _build_pages(self) -> None:
        """Build all preference pages."""
        # Appearance page
        self._add_page(self._build_appearance_page(), "appearance")

        # Behavior page
        self._add_page(self._build_behavior_page(), "behavior")

        # Terminal page
        self._add_page(self._build_terminal_page(), "terminal")

        # Logging page
        self._add_page(self._build_logging_page(), "logging")

        # Secrets page
        self._add_page(self._build_secrets_page(), "secrets")

        # Clusters page
        self._add_page(self._build_clusters_page(), "clusters")

        # Keybindings page
        self._add_page(self._build_keybindings_page(), "keybindings")

        # Advanced page
        self._add_page(self._build_advanced_page(), "advanced")

    # -----------------------------------------------------------------------
    # Appearance page
    # -----------------------------------------------------------------------
    def _build_appearance_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Appearance"))
        page.set_icon_name("preferences-desktop-theme-symbolic")

        # Theme group
        theme_group = Adw.PreferencesGroup.new()
        theme_group.set_title(_("Theme"))
        theme_group.set_description(_("Application theme and language"))
        page.add(theme_group)

        # Theme
        self._theme_row = Adw.ComboRow.new()
        self._theme_row.set_title(_("Theme"))
        self._theme_row.set_subtitle(_("Application color theme"))
        themes = ["System", "Light", "Dark"]
        theme_labels = [_("System"), _("Light"), _("Dark")]
        self._theme_row.set_model(Gtk.StringList.new(theme_labels))
        ui = self._config_store.config.settings.ui
        self._theme_row.set_selected(themes.index(ui.theme) if ui.theme in themes else 0)
        self._theme_row.connect("notify::selected", self._on_theme_changed)
        theme_group.add(self._theme_row)

        # Language — a selector, not free text. NOTE: the chosen value is
        # stored in ui.language but is not yet applied to the UI locale
        # (setup_gettext uses the environment LANG/LC_ALL); wiring that up
        # (apply-on-restart) is a separate follow-up.
        self._language_row = Adw.ComboRow.new()
        self._language_row.set_title(_("Language"))
        self._language_row.set_subtitle(_("Interface language (applied after restart)"))
        self._language_row.set_model(Gtk.StringList.new([name for name, _code in _LANGUAGES]))
        current_code = ui.language or ""
        selected = next(
            (i for i, (_name, code) in enumerate(_LANGUAGES) if code == current_code), 0
        )
        self._language_row.set_selected(selected)
        self._language_row.connect("notify::selected", self._on_language_changed)
        theme_group.add(self._language_row)

        # Show recent
        self._show_recent_row = Adw.SwitchRow.new()
        self._show_recent_row.set_title(_("Show Recent Connections"))
        self._show_recent_row.set_active(ui.show_recent)
        self._show_recent_row.connect("notify::active", self._on_show_recent_changed)
        theme_group.add(self._show_recent_row)

        # Layout group
        layout_group = Adw.PreferencesGroup.new()
        layout_group.set_title(_("Layout"))
        layout_group.set_description(_("Window and sidebar layout"))
        page.add(layout_group)

        # Connections sidebar position (left or right)
        self._sidebar_position_row = Adw.ComboRow.new()
        self._sidebar_position_row.set_title(_("Connections Sidebar Position"))
        self._sidebar_position_row.set_subtitle(
            _("Place the connections sidebar on the left or right side of the window")
        )
        self._sidebar_position_row.set_model(Gtk.StringList.new([_("Left"), _("Right")]))
        selected = (
            _SIDEBAR_POSITION_ORDER.index(ui.window.sidebar_position)
            if ui.window.sidebar_position in _SIDEBAR_POSITION_ORDER
            else 0
        )
        self._sidebar_position_row.set_selected(selected)
        self._sidebar_position_row.connect("notify::selected", self._on_sidebar_position_changed)
        layout_group.add(self._sidebar_position_row)

        return page

    # -----------------------------------------------------------------------
    # Behavior page
    # -----------------------------------------------------------------------
    def _build_behavior_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Behavior"))
        page.set_icon_name("preferences-system-symbolic")

        behavior = self._config_store.config.settings.behavior

        # Tabs group
        tabs_group = Adw.PreferencesGroup.new()
        tabs_group.set_title(_("Tabs"))
        page.add(tabs_group)

        # Close tab on exit
        self._close_tab_on_exit_row = Adw.SwitchRow.new()
        self._close_tab_on_exit_row.set_title(_("Close Tab on Exit"))
        self._close_tab_on_exit_row.set_subtitle(_("Close the tab when the session ends"))
        self._close_tab_on_exit_row.set_active(behavior.close_tab_on_exit)
        self._close_tab_on_exit_row.connect("notify::active", self._on_close_tab_on_exit_changed)
        tabs_group.add(self._close_tab_on_exit_row)

        # Confirm close multiple tabs
        self._confirm_close_row = Adw.SwitchRow.new()
        self._confirm_close_row.set_title(_("Confirm Closing Multiple Tabs"))
        self._confirm_close_row.set_subtitle(_("Ask before closing multiple tabs at once"))
        self._confirm_close_row.set_active(behavior.confirm_close_multiple_tabs)
        self._confirm_close_row.connect("notify::active", self._on_confirm_close_changed)
        tabs_group.add(self._confirm_close_row)

        # Restore last session
        self._restore_session_row = Adw.SwitchRow.new()
        self._restore_session_row.set_title(_("Restore Last Session"))
        self._restore_session_row.set_subtitle(_("Reopen tabs from previous session on startup"))
        self._restore_session_row.set_active(behavior.restore_last_session)
        self._restore_session_row.connect("notify::active", self._on_restore_session_changed)
        tabs_group.add(self._restore_session_row)

        # Sessions outliving their window (P2-13). Off by default: closing the
        # main window then ends every session, so nothing lingers unnoticed in
        # a window the user did not ask for.
        self._sessions_outlive_window_row = Adw.SwitchRow.new()
        self._sessions_outlive_window_row.set_title(_("Keep Sessions in Other Windows"))
        self._sessions_outlive_window_row.set_subtitle(
            _(
                "Let tabs moved or exploded into another window keep running "
                "when this window is closed"
            )
        )
        self._sessions_outlive_window_row.set_active(behavior.sessions_outlive_window)
        self._sessions_outlive_window_row.connect(
            "notify::active", self._on_sessions_outlive_window_changed
        )
        tabs_group.add(self._sessions_outlive_window_row)

        # Double-click action
        self._double_click_row = Adw.ComboRow.new()
        self._double_click_row.set_title(_("Double-Click Action"))
        self._double_click_row.set_subtitle(_("Action on double-click in connection tree"))
        actions = [_("Connect"), _("Edit")]
        self._double_click_row.set_model(Gtk.StringList.new(actions))
        self._double_click_row.set_selected(
            0 if behavior.double_click_action == DoubleClickAction.CONNECT else 1
        )
        self._double_click_row.connect("notify::selected", self._on_double_click_changed)
        tabs_group.add(self._double_click_row)

        # General group
        general_group = Adw.PreferencesGroup.new()
        general_group.set_title(_("General"))
        page.add(general_group)

        # Max sessions
        self._max_sessions_row = Adw.SpinRow()
        self._max_sessions_row.set_title(_("Maximum Sessions"))
        self._max_sessions_row.set_subtitle(_("Maximum number of concurrent sessions"))
        self._max_sessions_row.set_adjustment(
            Gtk.Adjustment.new(behavior.max_sessions, 1, 1000, 1, 10, 0)
        )
        self._max_sessions_row.connect("notify::value", self._on_max_sessions_changed)
        general_group.add(self._max_sessions_row)

        # Allow local commands
        self._allow_local_cmd_row = Adw.SwitchRow.new()
        self._allow_local_cmd_row.set_title(_("Allow Local Commands"))
        # Angle brackets escaped: libadwaita parses row subtitles as markup.
        self._allow_local_cmd_row.set_subtitle(_("Allow &lt;CMD:&gt; variable substitution"))
        self._allow_local_cmd_row.set_active(behavior.allow_local_commands)
        self._allow_local_cmd_row.connect("notify::active", self._on_allow_local_cmd_changed)
        general_group.add(self._allow_local_cmd_row)

        # Connection & Timeouts (exposed 2026-12-26): the connect/keepalive,
        # detection, lifecycle and automation timings that used to be hard-coded
        # — or, for Connect Timeout, defined-but-never-consumed — are now real
        # settings. Per-host overrides live in the connection editor's Network
        # section.
        connection_group = Adw.PreferencesGroup.new()
        # No bare "&": libadwaita parses group titles as markup.
        connection_group.set_title(_("Connection and Timeouts"))
        connection_group.set_description(_("Connection detection, keepalives and timeout defaults"))
        page.add(connection_group)

        # Connect timeout (moved here from General; now actually consumed).
        self._connect_timeout_row = Adw.SpinRow()
        self._connect_timeout_row.set_title(_("Connect Timeout"))
        self._connect_timeout_row.set_subtitle(
            _("Seconds before giving up on a connection attempt")
        )
        self._connect_timeout_row.set_adjustment(
            Gtk.Adjustment.new(behavior.connect_timeout, 1, 300, 1, 10, 0)
        )
        self._connect_timeout_row.connect("notify::value", self._on_connect_timeout_changed)
        connection_group.add(self._connect_timeout_row)

        # Server alive interval
        self._server_alive_interval_row = Adw.SpinRow()
        self._server_alive_interval_row.set_title(_("Server Alive Interval"))
        self._server_alive_interval_row.set_subtitle(
            _("SSH keepalive probe interval in seconds; 0 disables keepalives")
        )
        self._server_alive_interval_row.set_adjustment(
            Gtk.Adjustment.new(behavior.server_alive_interval, 0, 600, 5, 30, 0)
        )
        self._server_alive_interval_row.connect(
            "notify::value", self._on_server_alive_interval_changed
        )
        connection_group.add(self._server_alive_interval_row)

        # Server alive count max
        self._server_alive_count_row = Adw.SpinRow()
        self._server_alive_count_row.set_title(_("Server Alive Count Max"))
        self._server_alive_count_row.set_subtitle(
            _("Missed keepalive probes before SSH declares the link dead")
        )
        self._server_alive_count_row.set_adjustment(
            Gtk.Adjustment.new(behavior.server_alive_count_max, 1, 20, 1, 5, 0)
        )
        self._server_alive_count_row.connect("notify::value", self._on_server_alive_count_changed)
        connection_group.add(self._server_alive_count_row)

        # Startup failure window (fractional seconds)
        self._startup_failure_row = Adw.SpinRow()
        self._startup_failure_row.set_title(_("Startup Failure Window"))
        self._startup_failure_row.set_subtitle(
            _("A fast non-zero exit within this many seconds counts as a connection failure")
        )
        self._startup_failure_row.set_adjustment(
            Gtk.Adjustment.new(behavior.startup_failure_seconds, 0.0, 60.0, 0.5, 5.0, 0.0)
        )
        self._startup_failure_row.set_digits(1)
        self._startup_failure_row.connect("notify::value", self._on_startup_failure_changed)
        connection_group.add(self._startup_failure_row)

        # Connecting spinner timeout
        self._connecting_timeout_row = Adw.SpinRow()
        self._connecting_timeout_row.set_title(_("Connecting Spinner Timeout"))
        self._connecting_timeout_row.set_subtitle(
            _("Stop the connecting indicator after this many seconds if no output arrives")
        )
        self._connecting_timeout_row.set_adjustment(
            Gtk.Adjustment.new(behavior.connecting_timeout_seconds, 0, 120, 5, 30, 0)
        )
        self._connecting_timeout_row.connect("notify::value", self._on_connecting_timeout_changed)
        connection_group.add(self._connecting_timeout_row)

        # Test connection timeout (fractional seconds)
        self._test_timeout_row = Adw.SpinRow()
        self._test_timeout_row.set_title(_("Test Connection Timeout"))
        self._test_timeout_row.set_subtitle(_("Timeout for the Test Connection probe"))
        self._test_timeout_row.set_adjustment(
            Gtk.Adjustment.new(behavior.test_timeout, 1.0, 120.0, 1.0, 10.0, 0.0)
        )
        self._test_timeout_row.set_digits(1)
        self._test_timeout_row.connect("notify::value", self._on_test_timeout_changed)
        connection_group.add(self._test_timeout_row)

        # Password prompt pattern (regex)
        self._password_prompt_row = Adw.EntryRow.new()
        self._password_prompt_row.set_title(_("Password Prompt Pattern"))
        # EntryRow has no subtitle in libadwaita 1.10; the hint goes in a tooltip.
        self._password_prompt_row.set_tooltip_text(
            _("Regular expression detecting a password prompt; invalid patterns are not saved")
        )
        self._password_prompt_row.set_text(behavior.password_prompt)
        self._password_prompt_row.connect("notify::text", self._on_password_prompt_changed)
        self._password_prompt_test_btn = self._pattern_test_button(
            self._password_prompt_row, _("Password Prompt Pattern")
        )
        self._password_prompt_row.add_suffix(self._password_prompt_test_btn)
        connection_group.add(self._password_prompt_row)

        # Connection-detection pattern (regex; empty = first output marks connected)
        self._connected_pattern_row = Adw.EntryRow.new()
        self._connected_pattern_row.set_title(_("Connected Pattern"))
        # EntryRow has no subtitle in libadwaita 1.10; the hint goes in a tooltip.
        self._connected_pattern_row.set_tooltip_text(
            _(
                "Regex marking a session connected when it appears in the output; "
                "empty = first output marks it connected. Invalid patterns are not saved"
            )
        )
        self._connected_pattern_row.set_text(behavior.connected_pattern)
        self._connected_pattern_row.connect("notify::text", self._on_connected_pattern_changed)
        self._connected_pattern_test_btn = self._pattern_test_button(
            self._connected_pattern_row, _("Connected Pattern")
        )
        self._connected_pattern_row.add_suffix(self._connected_pattern_test_btn)
        connection_group.add(self._connected_pattern_row)

        # Session close grace (ms)
        self._close_grace_row = Adw.SpinRow()
        self._close_grace_row.set_title(_("Session Close Grace"))
        self._close_grace_row.set_subtitle(
            _("Milliseconds to wait before force-killing a closing session")
        )
        self._close_grace_row.set_adjustment(
            Gtk.Adjustment.new(behavior.session_close_grace_ms, 0, 30000, 500, 5000, 0)
        )
        self._close_grace_row.connect("notify::value", self._on_close_grace_changed)
        connection_group.add(self._close_grace_row)

        # Shutdown grace (ms)
        self._shutdown_grace_row = Adw.SpinRow()
        self._shutdown_grace_row.set_title(_("Shutdown Grace"))
        self._shutdown_grace_row.set_subtitle(
            _("Milliseconds to wait before force-killing sessions when PAC quits")
        )
        self._shutdown_grace_row.set_adjustment(
            Gtk.Adjustment.new(behavior.session_shutdown_grace_ms, 0, 60000, 500, 5000, 0)
        )
        self._shutdown_grace_row.connect("notify::value", self._on_shutdown_grace_changed)
        connection_group.add(self._shutdown_grace_row)

        # Expect default timeout (ms)
        self._expect_timeout_row = Adw.SpinRow()
        self._expect_timeout_row.set_title(_("Expect Default Timeout"))
        self._expect_timeout_row.set_subtitle(
            _("Timeout in milliseconds for expect rules whose own timeout is 0")
        )
        self._expect_timeout_row.set_adjustment(
            Gtk.Adjustment.new(behavior.expect_default_timeout_ms, 0, 300000, 1000, 10000, 0)
        )
        self._expect_timeout_row.connect("notify::value", self._on_expect_timeout_changed)
        connection_group.add(self._expect_timeout_row)

        # Command timeout (fractional seconds)
        self._command_timeout_row = Adw.SpinRow()
        self._command_timeout_row.set_title(_("Command Timeout"))
        self._command_timeout_row.set_subtitle(
            _("Timeout in seconds for pre/post and local commands")
        )
        self._command_timeout_row.set_adjustment(
            Gtk.Adjustment.new(behavior.command_timeout_seconds, 1.0, 600.0, 5.0, 30.0, 0.0)
        )
        self._command_timeout_row.set_digits(1)
        self._command_timeout_row.connect("notify::value", self._on_command_timeout_changed)
        connection_group.add(self._command_timeout_row)

        return page

    # -----------------------------------------------------------------------
    # Terminal page
    # -----------------------------------------------------------------------
    def _build_terminal_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Terminal"))
        page.set_icon_name("utilities-terminal-symbolic")

        terminal = self._config_store.config.settings.terminal

        # Appearance group
        appearance_group = Adw.PreferencesGroup.new()
        appearance_group.set_title(_("Appearance"))
        page.add(appearance_group)

        # Font — use Gtk.FontDialogButton for native font picker (GTK 4.10+)
        self._font_dialog = Gtk.FontDialog.new()
        self._font_dialog.set_title(_("Select Terminal Font"))
        self._font_button = Gtk.FontDialogButton.new(self._font_dialog)
        # Set initial font from config
        if terminal.font:
            from gi.repository import Pango

            font_desc = Pango.FontDescription(terminal.font)
            self._font_button.set_font_desc(font_desc)
        self._font_button.connect("notify::font-desc", self._on_font_changed)
        appearance_group.add(self._font_button)

        # Theme
        self._terminal_theme_row = Adw.ComboRow.new()
        self._terminal_theme_row.set_title(_("Color Theme"))
        self._terminal_theme_row.set_subtitle(_("Terminal color palette"))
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
        self._terminal_theme_row.set_model(Gtk.StringList.new(theme_labels))
        self._terminal_theme_row.set_selected(
            themes.index(terminal.theme) if terminal.theme in themes else 0
        )
        self._terminal_theme_row.connect("notify::selected", self._on_terminal_theme_changed)
        appearance_group.add(self._terminal_theme_row)

        # Scrollback
        self._scrollback_row = Adw.SpinRow()
        self._scrollback_row.set_title(_("Scrollback Lines"))
        self._scrollback_row.set_subtitle(_("Number of lines to keep in scrollback buffer"))
        self._scrollback_row.set_adjustment(
            Gtk.Adjustment.new(terminal.scrollback, 100, 1000000, 100, 1000, 0)
        )
        self._scrollback_row.connect("notify::value", self._on_scrollback_changed)
        appearance_group.add(self._scrollback_row)

        # Cursor shape
        self._cursor_shape_row = Adw.ComboRow.new()
        self._cursor_shape_row.set_title(_("Cursor Shape"))
        shapes = [_("Block"), _("I-Beam"), _("Underline")]
        self._cursor_shape_row.set_model(Gtk.StringList.new(shapes))
        self._cursor_shape_row.set_selected(
            [CursorShape.BLOCK, CursorShape.IBEAM, CursorShape.UNDERLINE].index(
                terminal.cursor_shape
            )
        )
        self._cursor_shape_row.connect("notify::selected", self._on_cursor_shape_changed)
        appearance_group.add(self._cursor_shape_row)

        # Cursor blink
        self._cursor_blink_row = Adw.SwitchRow.new()
        self._cursor_blink_row.set_title(_("Cursor Blink"))
        self._cursor_blink_row.set_active(terminal.cursor_blink)
        self._cursor_blink_row.connect("notify::active", self._on_cursor_blink_changed)
        appearance_group.add(self._cursor_blink_row)

        # Bell mode
        self._bell_row = Adw.ComboRow.new()
        self._bell_row.set_title(_("Bell Mode"))
        bells = [_("Visual"), _("System"), _("None")]
        self._bell_row.set_model(Gtk.StringList.new(bells))
        self._bell_row.set_selected(
            [BellMode.VISUAL, BellMode.SYSTEM, BellMode.NONE].index(terminal.bell)
        )
        self._bell_row.connect("notify::selected", self._on_bell_changed)
        appearance_group.add(self._bell_row)

        # Copy on select
        self._copy_on_select_row = Adw.SwitchRow.new()
        self._copy_on_select_row.set_title(_("Copy on Select"))
        self._copy_on_select_row.set_subtitle(_("Automatically copy selected text to clipboard"))
        self._copy_on_select_row.set_active(terminal.copy_on_select)
        self._copy_on_select_row.connect("notify::active", self._on_copy_on_select_changed)
        appearance_group.add(self._copy_on_select_row)

        # Middle-click paste
        self._middle_click_row = Adw.SwitchRow.new()
        self._middle_click_row.set_title(_("Middle-Click Paste"))
        self._middle_click_row.set_subtitle(_("Paste clipboard on middle-click"))
        self._middle_click_row.set_active(terminal.middle_click_paste)
        self._middle_click_row.connect("notify::active", self._on_middle_click_changed)
        appearance_group.add(self._middle_click_row)

        # Word chars
        self._word_chars_row = Adw.EntryRow.new()
        self._word_chars_row.set_title(_("Word Characters"))
        self._word_chars_row.set_text(terminal.word_chars)
        self._word_chars_row.connect("notify::text", self._on_word_chars_changed)
        appearance_group.add(self._word_chars_row)

        # Opacity (transparency)
        self._opacity_row = Adw.SpinRow()
        self._opacity_row.set_title(_("Background Opacity"))
        self._opacity_row.set_subtitle(
            _("Terminal background opacity (1.0 = opaque, 0.0 = transparent)")
        )
        opacity_value = terminal.opacity if terminal.opacity is not None else 1.0
        self._opacity_row.set_adjustment(Gtk.Adjustment.new(opacity_value, 0.0, 1.0, 0.05, 0.1, 0))
        self._opacity_row.set_digits(2)
        self._opacity_row.connect("notify::value", self._on_opacity_changed)
        appearance_group.add(self._opacity_row)

        return page

    # -----------------------------------------------------------------------
    # Logging page
    # -----------------------------------------------------------------------
    def _build_logging_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Logging"))
        page.set_icon_name("preferences-system-symbolic")

        logging = self._config_store.config.settings.logging

        # Logging group
        log_group = Adw.PreferencesGroup.new()
        log_group.set_title(_("Session Logging"))
        page.add(log_group)

        # Enabled — recording itself is always on (P3-14); this decides whether
        # a recording is kept automatically or stays disposable.
        self._log_enabled_row = Adw.SwitchRow.new()
        self._log_enabled_row.set_title(_("Automatically Keep Session Logs"))
        self._log_enabled_row.set_subtitle(
            _(
                "Every session is recorded. With this off, recordings are temporary "
                "and are kept only with the Save Session Log action."
            )
        )
        self._log_enabled_row.set_active(logging.enabled)
        self._log_enabled_row.connect("notify::active", self._on_log_enabled_changed)
        log_group.add(self._log_enabled_row)

        # Directory
        self._log_dir_row = Adw.EntryRow.new()
        self._log_dir_row.set_title(_("Log Directory"))
        self._log_dir_row.set_text(logging.directory or "")
        self._log_dir_row.connect("notify::text", self._on_log_dir_changed)
        log_group.add(self._log_dir_row)

        # Filename pattern
        self._log_pattern_row = Adw.EntryRow.new()
        self._log_pattern_row.set_title(_("Filename Pattern"))
        self._log_pattern_row.set_text(logging.filename_pattern)
        self._log_pattern_row.connect("notify::text", self._on_log_pattern_changed)
        log_group.add(self._log_pattern_row)

        # Timestamp lines
        self._log_timestamp_row = Adw.SwitchRow.new()
        self._log_timestamp_row.set_title(_("Timestamp Lines"))
        self._log_timestamp_row.set_subtitle(_("Prefix each line with [YYYY-MM-DD HH:MM:SS]"))
        self._log_timestamp_row.set_active(logging.timestamp_lines)
        self._log_timestamp_row.connect("notify::active", self._on_log_timestamp_changed)
        log_group.add(self._log_timestamp_row)

        # Rotation
        self._log_rotate_row = Adw.SpinRow()
        self._log_rotate_row.set_title(_("Rotate Size (MB)"))
        self._log_rotate_row.set_subtitle(
            _("Rotate log file when it reaches this size (0 = disabled)")
        )
        self._log_rotate_row.set_adjustment(
            Gtk.Adjustment.new(logging.rotate_size_mb, 0, 1000, 1, 10, 0)
        )
        self._log_rotate_row.connect("notify::value", self._on_log_rotate_changed)
        log_group.add(self._log_rotate_row)

        return page

    # -----------------------------------------------------------------------
    # Secrets page
    # -----------------------------------------------------------------------
    def _build_secrets_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Secrets"))
        page.set_icon_name("preferences-desktop-encryption-symbolic")

        secrets = self._config_store.config.settings.secrets

        # Backend group
        backend_group = Adw.PreferencesGroup.new()
        backend_group.set_title(_("Secret Backend"))
        page.add(backend_group)

        # Backend
        self._secret_backend_row = Adw.ComboRow.new()
        self._secret_backend_row.set_title(_("Backend"))
        self._secret_backend_row.set_subtitle(_("Where to store passwords and passphrases"))
        self._secret_backend_row.set_model(
            Gtk.StringList.new([self._backend_label(backend) for backend in _SECRET_BACKEND_ORDER])
        )
        self._secret_backend_row.set_selected(_SECRET_BACKEND_ORDER.index(secrets.backend))
        self._secret_backend_row.connect("notify::selected", self._on_secret_backend_changed)
        backend_group.add(self._secret_backend_row)

        # KeePass group (shown conditionally)
        self._keepass_group = Adw.PreferencesGroup.new()
        self._keepass_group.set_title(_("KeePassXC Settings"))
        self._keepass_group.set_visible(secrets.backend == SecretBackend.KEEPASS)
        page.add(self._keepass_group)

        # Database
        self._keepass_db_row = Adw.EntryRow.new()
        self._keepass_db_row.set_title(_("Database File"))
        self._keepass_db_row.set_text(secrets.keepass.database or "")
        self._keepass_db_row.connect("notify::text", self._on_keepass_db_changed)
        self._keepass_group.add(self._keepass_db_row)

        # Keyfile
        self._keepass_keyfile_row = Adw.EntryRow.new()
        self._keepass_keyfile_row.set_title(_("Key File"))
        self._keepass_keyfile_row.set_text(secrets.keepass.keyfile or "")
        self._keepass_keyfile_row.connect("notify::text", self._on_keepass_keyfile_changed)
        self._keepass_group.add(self._keepass_keyfile_row)

        # Entry group
        self._keepass_group_row = Adw.EntryRow.new()
        self._keepass_group_row.set_title(_("Entry Group"))
        self._keepass_group_row.set_text(secrets.keepass.entry_group)
        self._keepass_group_row.connect("notify::text", self._on_keepass_group_changed)
        self._keepass_group.add(self._keepass_group_row)

        return page

    # -----------------------------------------------------------------------
    # Clusters page
    # -----------------------------------------------------------------------
    def _build_clusters_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Clusters"))
        page.set_icon_name("preferences-system-network-symbolic")

        cluster = self._config_store.config.settings.cluster

        # Cluster group
        cluster_group = Adw.PreferencesGroup.new()
        cluster_group.set_title(_("Cluster Defaults"))
        page.add(cluster_group)

        # Default broadcast
        self._cluster_broadcast_row = Adw.SwitchRow.new()
        self._cluster_broadcast_row.set_title(_("Default Broadcast"))
        self._cluster_broadcast_row.set_subtitle(_("Enable broadcast for new clusters by default"))
        self._cluster_broadcast_row.set_active(cluster.default_broadcast)
        self._cluster_broadcast_row.connect("notify::active", self._on_cluster_broadcast_changed)
        cluster_group.add(self._cluster_broadcast_row)

        # Badge on tabs
        self._cluster_badge_row = Adw.SwitchRow.new()
        self._cluster_badge_row.set_title(_("Show Badge on Tabs"))
        self._cluster_badge_row.set_subtitle(_("Show cluster badge on cluster member tabs"))
        self._cluster_badge_row.set_active(cluster.show_badge_on_tabs)
        self._cluster_badge_row.connect("notify::active", self._on_cluster_badge_changed)
        cluster_group.add(self._cluster_badge_row)

        return page

    # -----------------------------------------------------------------------
    # Keybindings page
    # -----------------------------------------------------------------------
    def _build_keybindings_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Keyboard Shortcuts"))
        page.set_icon_name("preferences-desktop-keyboard-symbolic")

        group = Adw.PreferencesGroup.new()
        group.set_title(_("Custom Shortcuts"))
        group.set_description(
            _("Override default keyboard shortcuts. Leave empty to use defaults.")
        )
        page.add(group)

        # Get action names from actions module
        from pac_manager.ui import actions

        self._keybinding_rows: dict[str, Adw.EntryRow] = {}

        for defn in actions.ALL_ACTIONS:
            if defn.accelerator:
                row = Adw.EntryRow.new()
                row.set_title(defn.label)
                current = self._config_store.config.settings.ui.keybindings.get(defn.name, "")
                row.set_text(current)
                row.connect("notify::text", self._make_keybinding_handler(defn.name))
                group.add(row)
                self._keybinding_rows[defn.name] = row

        return page

    def _make_keybinding_handler(
        self, action_name: str
    ) -> Callable[[Adw.EntryRow, GObject.ParamSpec], None]:
        def handler(row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
            text = row.get_text().strip()
            with self._config_store.transaction():
                kb = self._config_store.config.settings.ui.keybindings
                if text:
                    kb[action_name] = text
                elif action_name in kb:
                    del kb[action_name]
                self._config_store.save()

        return handler

    # -----------------------------------------------------------------------
    # Advanced page
    # -----------------------------------------------------------------------
    def _build_advanced_page(self) -> Adw.PreferencesPage:
        page = Adw.PreferencesPage.new()
        page.set_title(_("Advanced"))
        page.set_icon_name("preferences-system-symbolic")

        # Config group
        config_group = Adw.PreferencesGroup.new()
        config_group.set_title(_("Configuration"))
        page.add(config_group)

        # Config file path
        self._config_path_row = Adw.EntryRow.new()
        self._config_path_row.set_title(_("Config File"))
        from pac_manager import constants

        self._config_path_row.set_text(str(constants.config_file()))
        self._config_path_row.set_editable(False)
        config_group.add(self._config_path_row)

        # Open config folder button
        self._open_config_btn = Adw.ActionRow.new()
        self._open_config_btn.set_title(_("Open Config Folder"))
        self._open_config_btn.set_subtitle(_("Open the configuration directory in file manager"))
        self._open_config_btn.add_prefix(Gtk.Image.new_from_icon_name("folder-symbolic"))
        self._open_config_btn.set_activatable(True)
        self._open_config_btn.connect("activated", self._on_open_config_folder)
        config_group.add(self._open_config_btn)

        # Reset all button
        self._reset_all_btn = Adw.ActionRow.new()
        self._reset_all_btn.set_title(_("Reset All Preferences"))
        self._reset_all_btn.set_subtitle(_("Restore all settings to defaults"))
        self._reset_all_btn.add_suffix(Gtk.Image.new_from_icon_name("view-refresh-symbolic"))
        self._reset_all_btn.set_activatable(True)
        self._reset_all_btn.connect("activated", self._on_reset_all)
        config_group.add(self._reset_all_btn)

        return page

    # -----------------------------------------------------------------------
    # Change handlers
    # -----------------------------------------------------------------------
    def _on_theme_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        themes = ["System", "Light", "Dark"]
        with self._config_store.transaction():
            self._config_store.config.settings.ui.theme = themes[row.get_selected()]
            self._config_store.save()

    def _on_language_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            idx = row.get_selected()
            code = _LANGUAGES[idx][1] if 0 <= idx < len(_LANGUAGES) else ""
            self._config_store.config.settings.ui.language = code if code else None
            self._config_store.save()

    def _on_show_recent_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.ui.show_recent = row.get_active()
            self._config_store.save()

    def _on_sidebar_position_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        idx = row.get_selected()
        position = (
            _SIDEBAR_POSITION_ORDER[idx]
            if 0 <= idx < len(_SIDEBAR_POSITION_ORDER)
            else SidebarPosition.LEFT
        )
        with self._config_store.transaction():
            self._config_store.config.settings.ui.window.sidebar_position = position
            self._config_store.save()

    def _on_close_tab_on_exit_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.close_tab_on_exit = row.get_active()
            self._config_store.save()

    def _on_confirm_close_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.confirm_close_multiple_tabs = (
                row.get_active()
            )
            self._config_store.save()

    def _on_restore_session_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.restore_last_session = row.get_active()
            self._config_store.save()

    def _on_sessions_outlive_window_changed(
        self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec
    ) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.sessions_outlive_window = row.get_active()
            self._config_store.save()

    def _on_double_click_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.double_click_action = (
                DoubleClickAction.CONNECT if row.get_selected() == 0 else DoubleClickAction.EDIT
            )
            self._config_store.save()

    def _on_connect_timeout_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.connect_timeout = int(row.get_value())
            self._config_store.save()

    def _on_server_alive_interval_changed(
        self, row: Adw.SpinRow, _pspec: GObject.ParamSpec
    ) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.server_alive_interval = int(row.get_value())
            self._config_store.save()

    def _on_server_alive_count_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.server_alive_count_max = int(
                row.get_value()
            )
            self._config_store.save()

    def _on_startup_failure_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.startup_failure_seconds = float(
                row.get_value()
            )
            self._config_store.save()

    def _on_connecting_timeout_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.connecting_timeout_seconds = int(
                row.get_value()
            )
            self._config_store.save()

    def _on_test_timeout_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.test_timeout = float(row.get_value())
            self._config_store.save()

    def _pattern_test_button(self, row: Adw.EntryRow, title: str) -> Gtk.Button:
        """A "Test…" suffix button opening the regex tester for *row*.

        Applying in the tester writes the pattern back into the row, whose
        ``notify::text`` handler validates and persists it as usual.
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

    def _on_password_prompt_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        text = row.get_text()
        # Guard against persisting a pattern that would make the config fail to
        # load: empty or non-compiling values are not saved (the last valid
        # value stands), and the row keeps the user's text so they can keep
        # editing.
        if not text.strip():
            log.warning("ignoring empty password_prompt pattern")
            return
        try:
            re.compile(text)
        except re.error:
            log.warning("ignoring invalid password_prompt pattern %r", text)
            return
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.password_prompt = text
            self._config_store.save()

    def _on_connected_pattern_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        text = row.get_text()
        # Empty is a valid value here (it means "first output marks connected");
        # a non-empty value must compile. Invalid patterns are not saved (the
        # last valid value stands) so the config never fails to load.
        if text.strip():
            try:
                re.compile(text)
            except re.error:
                log.warning("ignoring invalid connected_pattern %r", text)
                return
            value = text
        else:
            value = ""
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.connected_pattern = value
            self._config_store.save()

    def _on_close_grace_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.session_close_grace_ms = int(
                row.get_value()
            )
            self._config_store.save()

    def _on_shutdown_grace_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.session_shutdown_grace_ms = int(
                row.get_value()
            )
            self._config_store.save()

    def _on_expect_timeout_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.expect_default_timeout_ms = int(
                row.get_value()
            )
            self._config_store.save()

    def _on_command_timeout_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.command_timeout_seconds = float(
                row.get_value()
            )
            self._config_store.save()

    def _on_max_sessions_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.max_sessions = int(row.get_value())
            self._config_store.save()

    def _on_allow_local_cmd_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.behavior.allow_local_commands = row.get_active()
            self._config_store.save()

    def _on_font_changed(self, button: Gtk.FontDialogButton, _pspec: GObject.ParamSpec) -> None:
        font_desc = button.get_font_desc()
        if font_desc:
            font_str = font_desc.to_string()
            with self._config_store.transaction():
                self._config_store.config.settings.terminal.font = font_str
                self._config_store.save()
            # Apply to all existing terminals in all windows
            self._apply_font_to_all_terminals(font_str)

    def _apply_font_to_all_terminals(self, font_str: str) -> None:
        """Apply font change to all existing terminals across all windows."""
        app = self.get_application()
        if not app:
            return
        for window in app.get_windows():
            if hasattr(window, "_tab_manager") and window._tab_manager:
                tm = window._tab_manager
                for i in range(tm._tab_view.get_n_pages()):
                    page = tm._tab_view.get_nth_page(i)
                    controller = tm.get_pane_controller(page)
                    if controller:
                        for terminal in controller.get_all_terminals():
                            terminal.set_font(font_str)

    def _on_terminal_theme_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        themes = [
            "System",
            "Tango",
            "Solarized Light",
            "Solarized Dark",
            "Dracula",
            "Nord",
            "One Dark",
        ]
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.theme = themes[row.get_selected()]
            self._config_store.save()

    def _on_scrollback_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.scrollback = int(row.get_value())
            self._config_store.save()

    def _on_cursor_shape_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        shapes = [CursorShape.BLOCK, CursorShape.IBEAM, CursorShape.UNDERLINE]
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.cursor_shape = shapes[row.get_selected()]
            self._config_store.save()

    def _on_cursor_blink_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.cursor_blink = row.get_active()
            self._config_store.save()

    def _on_bell_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        bells = [BellMode.VISUAL, BellMode.SYSTEM, BellMode.NONE]
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.bell = bells[row.get_selected()]
            self._config_store.save()

    def _on_copy_on_select_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.copy_on_select = row.get_active()
            self._config_store.save()

    def _on_middle_click_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.middle_click_paste = row.get_active()
            self._config_store.save()

    def _on_word_chars_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.word_chars = row.get_text()
            self._config_store.save()

    def _on_opacity_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.terminal.opacity = row.get_value()
            self._config_store.save()
        # Apply to all existing terminals
        self._apply_opacity_to_all_terminals(row.get_value())

    def _apply_opacity_to_all_terminals(self, opacity: float) -> None:
        """Apply opacity change to all existing terminals across all windows."""
        app = self.get_application()
        if not app:
            return
        for window in app.get_windows():
            if hasattr(window, "_tab_manager") and window._tab_manager:
                tm = window._tab_manager
                for i in range(tm._tab_view.get_n_pages()):
                    page = tm._tab_view.get_nth_page(i)
                    controller = tm.get_pane_controller(page)
                    if controller:
                        for terminal in controller.get_all_terminals():
                            terminal.set_opacity(opacity)

    def _on_log_enabled_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.logging.enabled = row.get_active()
            self._config_store.save()

    def _on_log_dir_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            text = row.get_text().strip()
            self._config_store.config.settings.logging.directory = text if text else None
            self._config_store.save()

    def _on_log_pattern_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.logging.filename_pattern = row.get_text()
            self._config_store.save()

    def _on_log_timestamp_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.logging.timestamp_lines = row.get_active()
            self._config_store.save()

    def _on_log_rotate_changed(self, row: Adw.SpinRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.logging.rotate_size_mb = int(row.get_value())
            self._config_store.save()

    @staticmethod
    def _backend_label(backend: SecretBackend) -> str:
        """Human-readable label for a secret backend (combo + switch dialogs)."""
        return {
            SecretBackend.AUTO: _("Auto"),
            SecretBackend.ENCRYPTED: _("Encrypted file (master password)"),
            SecretBackend.LIBSECRET: _("System keyring"),
            SecretBackend.KEEPASS: _("KeePassXC"),
            # NONE resolves to the in-memory store: nothing is persisted and
            # nothing is asked — say so plainly, the old "ask each time" label
            # promised a prompt that never happens.
            SecretBackend.NONE: _("None (secrets are not saved)"),
        }[backend]

    def _on_secret_backend_changed(self, row: Adw.ComboRow, _pspec: GObject.ParamSpec) -> None:
        # Ignore programmatic combo moves (revert) and any notification that
        # arrives while a migration is already running.
        if self._backend_row_suppress or self._migration_busy:
            return
        new_backend = _SECRET_BACKEND_ORDER[row.get_selected()]
        old_backend = self._config_store.config.settings.secrets.backend
        if new_backend == old_backend:
            self._keepass_group.set_visible(new_backend == SecretBackend.KEEPASS)
            return
        # Switching backends can orphan the passwords saved under the old one,
        # so the user explicitly decides before anything moves (user decision).
        self._confirm_backend_switch(row, old_backend, new_backend)

    def _confirm_backend_switch(
        self, row: Adw.ComboRow, old_backend: SecretBackend, new_backend: SecretBackend
    ) -> None:
        """Ask whether to migrate secrets before changing the backend."""
        body = _(
            "PAC Manager will store your passwords in a different place.\n"
            "\nFrom: {old}\nTo: {new}\n"
            "\nPasswords saved in the current backend can be copied to the new "
            "one. The copies in the old backend are never deleted."
        ).format(old=self._backend_label(old_backend), new=self._backend_label(new_backend))
        if new_backend == SecretBackend.NONE:
            # Be loud about the one choice that silently loses data.
            body += _(
                "\n\nWarning: the None backend keeps passwords in memory only; "
                "they will be lost when PAC Manager exits."
            )
        dialog = alert_dialog(
            _("Change Secret Backend?"),
            body,
            [
                ("cancel", _("Cancel")),
                ("skip", _("Switch without migrating")),
                ("migrate", _("Switch and migrate")),
            ],
            suggested_response="migrate",
            close_response="cancel",
        )

        dialog.connect(
            "response",
            lambda _d, response: self._handle_backend_switch_response(
                row, old_backend, new_backend, response
            ),
        )
        dialog.present(self)

    def _handle_backend_switch_response(
        self,
        row: Adw.ComboRow,
        old_backend: SecretBackend,
        new_backend: SecretBackend,
        response: str,
    ) -> None:
        """Act on the user's choice in the backend-switch confirmation dialog."""
        if response == "cancel":
            self._revert_backend_row(row, old_backend)
        elif response == "skip":
            self._apply_backend(new_backend)
        else:
            self._begin_backend_migration(row, old_backend, new_backend)

    def _apply_backend(self, backend: SecretBackend) -> None:
        """Persist *backend* as the configured secret backend."""
        with self._config_store.transaction():
            self._config_store.config.settings.secrets.backend = backend
            self._config_store.save()
        self._keepass_group.set_visible(backend == SecretBackend.KEEPASS)

    def _revert_backend_row(self, row: Adw.ComboRow, backend: SecretBackend) -> None:
        """Point the combo back at *backend* without re-triggering the handler."""
        self._backend_row_suppress = True
        try:
            row.set_selected(_SECRET_BACKEND_ORDER.index(backend))
        finally:
            self._backend_row_suppress = False

    def _build_store(self, backend: SecretBackend) -> SecretStore:
        """Build a store for *backend*, raising :class ValueError if unavailable."""
        from pac_manager.secrets import get_secret_store

        return get_secret_store(str(getattr(backend, "value", backend)))

    def _begin_backend_migration(
        self, row: Adw.ComboRow, old_backend: SecretBackend, new_backend: SecretBackend
    ) -> None:
        """Migrate secrets from *old_backend* to *new_backend*, then switch.

        The encrypted source must be unlocked first; the copy itself runs off
        the main loop (it can take a while for many secrets) and reports back
        through :func:`GLib.idle_add`.
        """
        try:
            source = self._build_store(old_backend)
        except Exception as e:
            self._show_migration_error(old_backend, new_backend, str(e))
            return

        from pac_manager.secrets.encrypted_store import EncryptedConfigStore

        if (
            isinstance(source, EncryptedConfigStore)
            and source.is_initialized()
            and not source.is_unlocked()
        ):
            from pac_manager.ui.master_password import ensure_unlocked

            ensure_unlocked(
                self,
                source,
                lambda ok: self._after_source_unlock(row, old_backend, new_backend, ok),
            )
            return

        self._run_backend_migration(row, old_backend, new_backend, source)

    def _after_source_unlock(
        self,
        row: Adw.ComboRow,
        old_backend: SecretBackend,
        new_backend: SecretBackend,
        ok: bool,
    ) -> None:
        if not ok:
            # Master password cancelled or wrong: leave the backend unchanged.
            self._revert_backend_row(row, old_backend)
            return
        try:
            source = self._build_store(old_backend)
        except Exception as e:
            self._show_migration_error(old_backend, new_backend, str(e))
            return
        self._run_backend_migration(row, old_backend, new_backend, source)

    def _run_backend_migration(
        self,
        row: Adw.ComboRow,
        old_backend: SecretBackend,
        new_backend: SecretBackend,
        source: SecretStore,
    ) -> None:
        self._migration_busy = True

        def work() -> None:
            try:
                target = self._build_store(new_backend)
                from pac_manager.secrets.migration import migrate_secrets

                result = migrate_secrets(source, target)
                GLib.idle_add(self._on_migration_done, row, old_backend, new_backend, result, None)
            except Exception as e:
                log.exception("secret migration failed")
                GLib.idle_add(self._on_migration_done, row, old_backend, new_backend, None, str(e))

        threading.Thread(target=work, daemon=True).start()

    def _on_migration_done(
        self,
        row: Adw.ComboRow,
        old_backend: SecretBackend,
        new_backend: SecretBackend,
        result: MigrationResult | None,
        error: str | None,
    ) -> bool:
        self._migration_busy = False
        if error is not None or result is None:
            self._show_migration_error(old_backend, new_backend, error or "migration failed")
            self._revert_backend_row(row, old_backend)
            return False
        # Switch the configured backend only now that the secrets are in place.
        self._apply_backend(new_backend)
        if result.errors:
            body = _(
                "Migrated {moved} of {total} secrets. {count} could not be copied; "
                "they are left in the old backend."
            ).format(moved=result.moved, total=result.total, count=len(result.errors))
        elif result.total == 0:
            body = _("There were no saved secrets to migrate.")
        else:
            body = _("Migrated {moved} secrets.").format(moved=result.moved)
        dialog = alert_dialog(
            _("Secret Backend Changed"),
            body,
            [("close", _("Close"))],
            suggested_response="close",
            close_response="close",
        )
        dialog.present(self)
        return False

    def _show_migration_error(
        self, old_backend: SecretBackend, new_backend: SecretBackend, error: str
    ) -> None:
        body = _("Could not migrate your secrets: {error}").format(error=error)
        dialog = alert_dialog(
            _("Migration Failed"),
            body,
            [("close", _("Close"))],
            suggested_response="close",
            close_response="close",
        )
        dialog.present(self)

    def _on_keepass_db_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            text = row.get_text().strip()
            self._config_store.config.settings.secrets.keepass.database = text if text else None
            self._config_store.save()

    def _on_keepass_keyfile_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            text = row.get_text().strip()
            self._config_store.config.settings.secrets.keepass.keyfile = text if text else None
            self._config_store.save()

    def _on_keepass_group_changed(self, row: Adw.EntryRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.secrets.keepass.entry_group = row.get_text()
            self._config_store.save()

    def _on_cluster_broadcast_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.cluster.default_broadcast = row.get_active()
            self._config_store.save()

    def _on_cluster_badge_changed(self, row: Adw.SwitchRow, _pspec: GObject.ParamSpec) -> None:
        with self._config_store.transaction():
            self._config_store.config.settings.cluster.show_badge_on_tabs = row.get_active()
            self._config_store.save()

    def _on_open_config_folder(self, _row: Adw.ActionRow) -> None:
        import subprocess

        from pac_manager import constants

        try:
            subprocess.Popen(["xdg-open", str(constants.config_file().parent)])
        except Exception as e:
            log.warning("Failed to open config folder: %s", e)

    def _on_reset_all(self, _row: Adw.ActionRow) -> None:
        dialog = alert_dialog(
            _("Reset All Preferences?"),
            _(
                "This will restore all settings to their default values. "
                "This action cannot be undone."
            ),
            [("cancel", _("Cancel")), ("reset", _("Reset"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="reset",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "reset":
                with self._config_store.transaction():
                    # Reset all settings to defaults
                    self._config_store.config.settings = Settings()
                    self._config_store.save()
                # Close and reopen to refresh
                self.close()

        dialog.connect("response", on_response)
        dialog.present(self)
