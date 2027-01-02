"""Main application window (P2-01/02/03).

Sidebar + tab area + header bar, backed by a real ``ConfigStore``. Persists
sidebar width, visibility and side in ``settings.ui``. Registers window
actions and menu models. Uses ConnectionSidebar with tree view.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.core.commands import external_client_missing_error  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.errors import ConfigConflictError, ConfigLockError  # noqa: E402
from pac_manager.core.model import SidebarPosition  # noqa: E402
from pac_manager.sessions import (  # noqa: E402
    delete_session_log,
    save_session_log,
    shared_session_manager,
    tab_page_owner,
)
from pac_manager.ui import actions, menus, window_layout  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    EntryDialog,
    alert_dialog,
    configure_dialog,
    present_dialog,
)
from pac_manager.ui.dialogs import DiagnosticsDialog, show_about_dialog  # noqa: E402
from pac_manager.ui.editor.ask_dialog import (  # noqa: E402
    AskPrompt,
    collect_all_ask_prompts,
    show_ask_dialog,
)
from pac_manager.ui.editor.cluster_editor import show_cluster_editor  # noqa: E402
from pac_manager.ui.editor.connection_editor import show_connection_editor  # noqa: E402
from pac_manager.ui.editor.expect_editor import show_expect_editor  # noqa: E402
from pac_manager.ui.editor.keybindings_editor import show_keybindings_editor  # noqa: E402
from pac_manager.ui.editor.macro_editor import show_macro_editor  # noqa: E402
from pac_manager.ui.feedback import FeedbackManager  # noqa: E402
from pac_manager.ui.pcc import show_pcc_window  # noqa: E402
from pac_manager.ui.pipe_view import show_pipe_view  # noqa: E402
from pac_manager.ui.preferences import PreferencesWindow  # noqa: E402
from pac_manager.ui.quick_connect import show_quick_connect_dialog_async  # noqa: E402
from pac_manager.ui.tab_view import TabViewManager  # noqa: E402
from pac_manager.ui.tree_view import ConnectionSidebar  # noqa: E402
from pac_manager.ui.widgets import set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.model import (
        Cluster,
        ClusterScript,
        Connection,
        Entity,
        ExpectSettings,
        Group,
        Macro,
    )
    from pac_manager.sessions import SessionRecord
    from pac_manager.ui.terminal import TerminalWidget

log = logging.getLogger(__name__)

# The application uses one display for its lifetime, so a single provider
# is enough; this also avoids duplicate providers across windows/tests.
_STYLE_PROVIDER: Gtk.CssProvider | None = None
DEFAULT_WIDTH = 1100
DEFAULT_HEIGHT = 720
MIN_SIDEBAR_WIDTH = 180
MAX_SIDEBAR_WIDTH = 480
# Width of the drag-to-resize grip on the sidebar's content-facing edge
# (right for a left sidebar, left for a right sidebar). Adw.OverlaySplitView
# has NO built-in sidebar resize (and no sidebar-width property in libadwaita
# 1.10), so a grip adjusting sidebar-width-fraction is how the connection list
# becomes resizable.
SIDEBAR_GRIP_WIDTH = 6
# External-modification check interval (plan P5-12): how often the window
# asks the store whether the config file changed on disk.
CONFIG_CONFLICT_CHECK_SECONDS = 10
# Safety timeout for the "connecting" tab spinner if no output/end arrives.
CONNECTING_TIMEOUT_SECONDS = 10
# A non-zero exit this soon after the session opened is a startup/connection
# failure (ssh auth, refused host, bad key) even though the pty became
# "ready" first — keep the tab and explain, instead of closing it silently.
# A user disconnect (ctrl-d / `exit`) happens later and stays a normal exit.
# (Desktop report 2026-12-22: a cluster member whose ssh failed auth ~0.6 s
# after opening had its tab closed because ``was_ready`` was already True.)
SESSION_STARTUP_FAILURE_SECONDS = 3.0

# Icon shown at the start of a tab whose session is broadcasting (the
# AdwTabPage indicator slot). Matches the Clusters sidebar icon and is
# available across Adwaita, Breeze, and Papirus icon themes.
_BROADCAST_BADGE_ICON = "view-grid-symbolic"
# Placeholder in a page's connecting set for a page-level load with no pane
# terminal yet (stub pages); never matches a real terminal widget.
_PAGE_LOADING = object()


@dataclass
class _PendingClusterScripts:
    """A cluster's "send on open" scripts awaiting their member sessions.

    Set when a cluster is opened and cleared per session as each member's
    first output arrives (``_on_cluster_connected``); the entry is dropped
    once every member connection has received the scripts.
    """

    scripts: list[ClusterScript]
    conn_ids: set[str]
    sent_sessions: set[str] = field(default_factory=set)
    covered: set[str] = field(default_factory=set)


def _tab_page_root(tab_page: Any) -> Any | None:
    """Return the window (``Gtk.Root``) that *tab_page* belongs to, if any.

    Used to decide which window owns a session once the session manager is
    shared by every window of the application (P2-12). The page follows tab
    transfers, so its root is the authoritative owner.
    """
    return tab_page_owner(tab_page)


def _is_live_window(window: Any) -> bool:
    """True when *window* is a ``PacManagerWindow`` that is still open.

    Used by the explode/gather bookkeeping (P2-12): a window the user closed
    must never be gathered into, sized or reaped again.
    """
    return (
        isinstance(window, PacManagerWindow)
        and not getattr(window, "_closing", False)
        and getattr(window, "_tab_manager", None) is not None
    )


def style_file() -> Path:
    """Return the stylesheet path, preferring the in-tree development copy.

    Packaged builds install the file to ``$prefix/share/pac-manager/styles``
    (or ``$PAC_MANAGER_DATA_DIR/styles`` inside AppImage/Flatpak bundles).
    Falls back to the in-tree path when none of the installed locations exist
    so the warning in :func:`install_styles` still names a useful path.
    """
    dev_path = Path(__file__).resolve().parents[3] / "data" / "styles" / "pac-manager.css"
    candidates = [dev_path]
    data_dir = os.environ.get("PAC_MANAGER_DATA_DIR", "").strip()
    if data_dir:
        candidates.append(Path(data_dir) / "pac-manager" / "styles" / "pac-manager.css")
    candidates.append(Path(sys.prefix) / "share" / "pac-manager" / "styles" / "pac-manager.css")
    for raw in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
        if raw.strip():
            candidates.append(Path(raw.strip()) / "pac-manager" / "styles" / "pac-manager.css")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return dev_path


# libadwaita color names -> the Breeze variables kde-gtk-config generates.
# Mirrors the mapping in ~/.config/gtk-4.0/gtk.css; the app re-asserts it
# because libadwaita recomputes its accent from the system at runtime and
# overrides the user gtk.css (probe-verified: pure-libadwaita apps pick the
# mapped accent up, but once this app adds its own provider the accent
# reverts to libadwaita's system default).
_KDE_ACCENT_MAPPING = """
@define-color accent_color @theme_button_decoration_focus_breeze;
@define-color accent_bg_color @theme_button_decoration_focus_breeze;
@define-color accent_fg_color @theme_button_foreground_active_breeze;
@define-color window_bg_color @theme_bg_color_breeze;
@define-color window_fg_color @theme_fg_color_breeze;
@define-color view_bg_color @theme_base_color_breeze;
@define-color view_fg_color @theme_fg_color_breeze;
@define-color headerbar_bg_color @theme_header_background_breeze;
@define-color headerbar_fg_color @theme_header_foreground_breeze;
@define-color headerbar_border_color @borders_breeze;
@define-color headerbar_backdrop_color @theme_header_background_backdrop_breeze;
@define-color popover_bg_color @tooltip_background_breeze;
@define-color popover_fg_color @tooltip_text_breeze;
@define-color dialog_bg_color @popover_bg_color;
@define-color dialog_fg_color @popover_fg_color;
@define-color card_bg_color @theme_button_background_normal_breeze;
@define-color card_fg_color @theme_fg_color_breeze;
@define-color sidebar_bg_color @theme_bg_color_breeze;
@define-color sidebar_fg_color @theme_fg_color_breeze;
@define-color sidebar_backdrop_color @theme_bg_color_breeze;
@define-color sidebar_border_color @borders_breeze;
"""


def kde_colors_css() -> str | None:
    """Return the KDE Breeze colors plus the libadwaita mapping, or None.

    kde-gtk-config generates ``~/.config/gtk-4.0/colors.css`` from the
    current Plasma color scheme. When it exists, the app re-asserts the
    libadwaita color-name mapping on top of it (see _KDE_ACCENT_MAPPING) so
    PAC Manager follows the Plasma scheme — accent included — on KDE.
    Elsewhere (no colors.css) this returns None and libadwaita's defaults
    stand.
    """
    colors_path = Path.home() / ".config" / "gtk-4.0" / "colors.css"
    if not colors_path.exists():
        return None
    try:
        body = colors_path.read_text(encoding="utf-8")
    except OSError:
        log.warning("could not read %s", colors_path)
        return None
    return body + _KDE_ACCENT_MAPPING


# Accent-bearing widgets, re-asserted at USER provider priority (800 >
# libadwaita's 600): priority dominates specificity, so these beat every
# libadwaita rule regardless of selector order — libadwaita recomputes its
# accent from the system at runtime and re-adds its stylesheet after ours,
# which made plain/specificity-matched overrides lose (probe-verified:
# selection and nav items took the mapped accent, `.suggested-action`
# buttons did not). The app's own primary buttons therefore carry a
# `pac-primary` class instead of libadwaita's `suggested-action`, so NO
# libadwaita rule matches them at all and these rules apply unopposed.
_ACCENT_ASSERT_CSS = """
button.pac-primary {
  background-color: @accent_bg_color;
  color: @accent_fg_color;
  border-radius: 7px;
  font-weight: 500;
}
button.pac-primary:hover {
  background-color: shade(@accent_bg_color, 1.1);
}
button.pac-primary:active {
  background-color: shade(@accent_bg_color, 0.9);
}
button.pac-primary:disabled {
  background-color: alpha(@accent_bg_color, 0.4);
  color: alpha(@accent_fg_color, 0.6);
}
window button.suggested-action {
  background-color: @accent_bg_color;
  color: @accent_fg_color;
}
window button.suggested-action:hover {
  background-color: shade(@accent_bg_color, 1.1);
}
window button.suggested-action:active {
  background-color: shade(@accent_bg_color, 0.9);
}
row:selected,
listview row:selected {
  background-color: @accent_bg_color;
  color: @accent_fg_color;
}
"""


def install_styles(display: Gdk.Display | None = None) -> Gtk.CssProvider | None:
    """Load the application stylesheet once per display."""
    global _STYLE_PROVIDER
    active = display if display is not None else Gdk.Display.get_default()
    if active is None:
        return None
    if _STYLE_PROVIDER is not None:
        return _STYLE_PROVIDER

    # KDE/Plasma accent mapping first, so the stylesheets below resolve the
    # theme accent names (libadwaita's runtime accent recompute would
    # otherwise win — see _KDE_ACCENT_MAPPING).
    kde_css = kde_colors_css()
    if kde_css is not None:
        kde_provider = Gtk.CssProvider()
        try:
            kde_provider.load_from_string(kde_css)
        except GLib.Error as exc:
            log.warning("could not load KDE color mapping: %s", exc)
        else:
            Gtk.StyleContext.add_provider_for_display(
                active,
                kde_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    path = style_file()
    provider = Gtk.CssProvider()
    try:
        provider.load_from_path(str(path))
    except GLib.Error as exc:
        log.warning("could not load stylesheet %s: %s", path, exc)
        return None

    Gtk.StyleContext.add_provider_for_display(
        active,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )

    # Accent assertions at USER priority (see _ACCENT_ASSERT_CSS).
    accent_provider = Gtk.CssProvider()
    try:
        accent_provider.load_from_string(_ACCENT_ASSERT_CSS)
    except GLib.Error as exc:
        log.warning("could not load accent assertions: %s", exc)
    else:
        Gtk.StyleContext.add_provider_for_display(
            active,
            accent_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_USER,
        )

    _STYLE_PROVIDER = provider
    return provider


class PacManagerWindow(Adw.ApplicationWindow):  # type: ignore[misc]
    """Top-level window with sidebar, tab view, actions, and menus."""

    def __init__(
        self,
        *,
        application: Adw.Application,
        config_store: ConfigStore | None = None,
        accelerator_overrides: dict[str, str] | None = None,
        is_secondary: bool = False,
        window_id: str | None = None,
    ) -> None:
        super().__init__(application=application, title=constants.APP_NAME)
        # Secondary windows (created via PacManagerApplication.create_window:
        # "open in new window", "move tab to new window") are runtime-only:
        # they must not RESTORE the previous session (they would duplicate
        # every tab on top of themselves) and must not SAVE it (they would
        # clobber the primary window's layout in the single session.json —
        # last-closed-window-wins). Set before _build_content runs.
        self._is_secondary = is_secondary
        # window_id uniquely identifies this window for session restore.
        # Main window gets "main"; secondary windows get a generated UUID.
        self._window_id = window_id or ("main" if not is_secondary else uuid.uuid4().hex[:8])
        self._config_store = config_store
        self._sidebar_width = DEFAULT_WIDTH // 4  # default fraction ~0.25
        self._sidebar_visible = True
        self._sidebar_position = SidebarPosition.LEFT
        self._win_actions: dict[str, Gio.SimpleAction] = {}
        self._accel_overrides: dict[str, str] = accelerator_overrides or {}

        # Session manager for running sessions (P3-11, P4-06). One manager is
        # shared by every window of this application + config store (P2-12):
        # sessions are an application-wide resource, so a tab moved or
        # exploded into another window keeps its live session even when the
        # window that opened it closes. The manager routes its UI callbacks to
        # the window that owns each record's tab page.
        max_sessions = config_store.config.settings.behavior.max_sessions if config_store else 200
        self._session_manager = shared_session_manager(
            application,
            config_store,
            max_sessions=max_sessions,
        )
        # Tab pages currently showing the connecting spinner. Cleared on first
        # output / session end / error (plus a safety timeout).
        self._connecting_pages: set[Any] = set()
        # Per page (keyed by id(page) so test stubs need not be hashable), the
        # terminals still waiting for their session to connect (keyed by
        # id(terminal), value is the terminal itself; _PAGE_LOADING when the
        # page has no terminal/pane yet). The overlay is per pane: in a split
        # tab each session's first output must clear only its own pane, never
        # whichever pane happens to have focus.
        self._connecting_terminals: dict[int, dict[int, Any]] = {}
        # Per page, per target (same keys as _connecting_terminals): the safety
        # timeout source for that pane so one pane's timeout never clears a
        # sibling that started later, and closing a pane/page cancels it.
        self._connecting_timers: dict[int, dict[int, int]] = {}

        # Broadcast state changes fan out to every live window (P2-12).
        self._session_manager.cluster_coordinator.add_broadcast_callback(
            self._on_broadcast_state_changed
        )
        # ... and so do session running-state changes, so a sidebar badge
        # never goes stale when its session moves to another window.
        self._session_manager.add_ui_listener(self)

        # Config changes refresh the broadcast tab badges, so toggling the
        # "Show Badge on Tabs" preference in Preferences takes effect
        # immediately (the badges are otherwise event-driven).
        self._config_badge_unsubscribe: Callable[[], None] | None = None
        if config_store is not None:
            self._config_badge_unsubscribe = config_store.subscribe(self._on_config_changed_badges)

        # Cluster "send on open" auto-send (P7-04). The shared manager fires
        # the connected hook on a session's first output, so the scripts land
        # even when the tab lives in another window (separate-window open,
        # explode, P2-12).
        self._cluster_script_pending: dict[str, _PendingClusterScripts] = {}
        self._session_manager.add_connected_callback(self._on_cluster_connected)

        # Keep-alive for transient dialogs shown by this window. An Adw.Dialog
        # that only exists as a local variable can be garbage-collected while
        # still open (Python's cyclic GC collects the dialog↔callback cycle and
        # destroys the window underneath the user); the set holds a reference
        # until the dialog emits ``closed``. See dialog_utils.present_dialog.
        self._transient_dialogs: set[Gtk.Window] = set()

        # Explode/gather state (P2-12). ``_is_detached`` marks a transient
        # window created by "explode tabs into windows": it hides its chrome,
        # persists nothing, and is tracked by the window it was exploded from.
        self._is_detached = False
        self._closing = False
        self._suppress_sidebar_persist = False
        self._pre_detach_sidebar_visible = True
        self._exploded_windows: list[PacManagerWindow] = []
        self._explode_group_id: str | None = None
        self._explode_origin_window: PacManagerWindow | None = None
        self._explode_origin_group: str | None = None
        self._explode_origin_order = 0

        # Load persisted UI state from config (includes window geometry)
        self._load_ui_state()

        self.set_default_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)
        self.add_css_class("pac-manager-window")
        self.add_css_class("pac-window")
        self.style_provider = install_styles(self.get_display())

        # Register window actions
        self._win_actions = actions.register_window_actions(
            self, accelerator_overrides=accelerator_overrides, application=application
        )
        # Application-scoped actions are dispatched by PacManagerApplication to
        # the active window through run_app_action(); this map holds the target
        # method for each one.
        self._app_handlers: dict[str, Callable[..., None]] = {}

        self.header_bar = self._build_header()
        self._setup_menus()

        self.split_view = Adw.OverlaySplitView()
        self.split_view.set_show_sidebar(self._sidebar_visible)
        self.split_view.set_sidebar_position(self._sidebar_pack_type())
        self.split_view.set_min_sidebar_width(MIN_SIDEBAR_WIDTH)
        self.split_view.set_max_sidebar_width(MAX_SIDEBAR_WIDTH)
        target_win_width = DEFAULT_WIDTH
        if self._config_store is not None:
            saved_w = self._config_store.config.settings.ui.window.width
            if saved_w > 0:
                target_win_width = saved_w
        self.split_view.set_sidebar_width_fraction(self._sidebar_width / target_win_width)

        # Enable adaptive behavior: sidebar becomes overlay below 700px
        self.split_view.set_collapsed(self._should_collapse_sidebar())

        self.sidebar = self._build_sidebar()
        self.content = self._build_content()
        # Wrap the sidebar with a drag-to-resize grip on its content-facing
        # edge. Adw.OverlaySplitView has no built-in resize, so the grip
        # adjusts sidebar-width-fraction. self.sidebar / self._sidebar stay
        # the ConnectionSidebar (callers use .tree_view); the split view gets
        # the host box.
        self._sidebar_host = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        if hasattr(self.sidebar, "set_hexpand"):
            self.sidebar.set_hexpand(True)
        self._sidebar_grip = self._build_sidebar_resize_grip()
        self._sidebar_host.append(self.sidebar)
        self._sidebar_host.append(self._sidebar_grip)
        self._apply_sidebar_position(self._sidebar_position)
        self.split_view.set_sidebar(self._sidebar_host)
        self.split_view.set_content(self.content)

        # Connect sidebar tree view entity-activated signal (after sidebar is built)
        if self.sidebar and hasattr(self.sidebar, "tree_view"):
            self.sidebar.tree_view.connect("entity-activated", self._on_entity_activated)
        # Favourites/Clusters tabs and empty-state buttons report via signals
        sidebar = getattr(self, "_sidebar", None)
        if sidebar is not None and hasattr(sidebar, "connect"):
            sidebar.connect("connection-activated", self._on_sidebar_connection_activated)
            sidebar.connect("cluster-activated", self._on_sidebar_cluster_activated)
            sidebar.connect("action-requested", self._on_sidebar_action_requested)
            sidebar.connect("cluster-action-requested", self._on_sidebar_cluster_action)

        # Now connect action handlers (after _tab_manager is created)
        self._connect_action_handlers()

        self.toolbar_view = Adw.ToolbarView()
        self.toolbar_view.add_top_bar(self.header_bar)
        self.toolbar_view.set_content(self.split_view)

        # Add toast overlay for notifications
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(self.toolbar_view)
        self.set_content(self.toast_overlay)

        # Initialize feedback manager
        self.feedback = FeedbackManager(self)
        self.feedback.set_toast_overlay(self.toast_overlay)

        # Persist sidebar width changes (debounced)
        self._width_change_id: int | None = None
        self.split_view.connect("notify::sidebar-width", self._on_sidebar_width_changed)

        # Persist sidebar visibility changes
        self.split_view.connect("notify::show-sidebar", self._on_sidebar_visibility_changed)

        # Handle window size changes for adaptive behavior
        self.connect("notify::default-width", self._on_window_size_changed)
        self.connect("notify::default-height", self._on_window_size_changed)

        # Set default size after loading geometry (may be overridden by saved geometry)
        self.set_default_size(DEFAULT_WIDTH, DEFAULT_HEIGHT)

        # Load window geometry after setting defaults (so it can be overridden)
        self._load_window_geometry()
        self._sidebar_width_applied = False
        self.split_view.connect("map", self._on_split_view_mapped)

        # Save window geometry on close
        self.connect("close-request", self._on_close_request)

        # Periodic external-modification check (P5-12): the config file can
        # change on disk while the app runs; surface a conflict dialog once
        # per conflict state instead of silently clobbering on the next save.
        self._conflict_dialog_shown = False
        self._conflict_check_id: int | None = GLib.timeout_add_seconds(
            CONFIG_CONFLICT_CHECK_SECONDS, self._on_config_check_timeout
        )

    def _connect_action_handlers(self) -> None:
        """Connect window action callbacks and publish app-action targets.

        Application-scoped actions (``app.*``) are owned by
        :class:`PacManagerApplication`, which dispatches them to the active
        window through :meth:`run_app_action`. Window-scoped actions
        (``win.*``) are connected here. Actions with no real handler get a
        warning stub so they fail loudly instead of silently doing nothing.
        """

        # Application actions -> bound methods on this window.
        self._app_handlers = {
            "new-connection": self._on_new_connection_action,
            "new-group": self._on_new_group_action,
            "new-local-shell": self._on_new_local_shell_action,
            "quick-connect": self._on_quick_connect,
            "open-recent": self._on_open_recent,
            "clear-recent": self._on_clear_recent,
            "import": self._on_import_action,
            "import-pac-export": self._on_import_pac_export_action,
            "export": self._on_export_all_action,
            "pcc": self._on_pcc_action,
            "pipe": self._on_pipe_action,
            "recordings": self._on_recordings_action,
            "preferences": self._on_preferences,
            "shortcuts": self._on_shortcuts,
            "diagnostics": self._on_diagnostics,
            "about": self._on_about,
            "open-connection": self._on_open_connection_action,
            "open-cluster": self._on_open_cluster_action,
            "macro": self._on_macro_action,
            "edit-macros": self._on_edit_macros_action,
            "edit-clusters": self._on_edit_clusters_action,
            "toggle-sidebar": self._on_toggle_sidebar_state,
            "toggle-fullscreen": self._on_toggle_fullscreen_state,
        }

        win_handlers: dict[str, Callable[..., None]] = {
            "connect": self._on_connect_action,
            "toggle-favourite": self._on_toggle_favourite_action,
            "search": self._on_search_toggle,
            "command-palette": self._on_command_palette,
            "edit": self._on_edit_action,
            "edit-expect": self._on_edit_expect_action,
            "duplicate": self._on_duplicate_action,
            "delete": self._on_delete_action,
            "rename": self._on_rename_action,
            "delete-selected": self._on_delete_selected_action,
            "export": self._on_export_action,
            "export-group": self._on_export_group_action,
            "copy-id": self._on_copy_id_action,
            "assign-cluster": self._on_assign_cluster_action,
            "assign-cluster-multi": self._on_assign_cluster_multi_action,
            "connect-all": self._on_connect_all_action,
            "open-in-cluster": self._on_open_in_cluster_action,
            "assign-session-cluster": self._on_assign_session_cluster_action,
            "toggle-broadcast": self._on_toggle_broadcast_action,
            "reconnect": self._on_reconnect_action,
            "save-session-log": self._on_save_session_log_action,
            "explode-tabs": self._on_explode_tabs,
            "gather-windows": self._on_gather_windows,
            "toggle-logging": self._on_toggle_logging_action,
            "open-log-folder": self._on_open_log_folder_action,
            "test-connection": self._on_test_connection_action,
        }

        connected: set[str] = set()
        for name, handler in win_handlers.items():
            action = self.lookup_action(name)
            if action is not None:
                action.connect("activate", handler)
                connected.add(name)

        def not_implemented(action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
            log.warning("Action '%s' has no handler", action.get_name())

        # Tab, pane, and terminal actions.
        connected |= self._connect_tab_actions()

        # Only actions with no real handler get the warning stub.
        for qualified, action in self._win_actions.items():
            short_name = qualified.split(".", 1)[-1]
            if short_name not in connected:
                action.connect("activate", not_implemented)

    def run_app_action(
        self,
        name: str,
        param: GLib.Variant | None = None,
        action: Gio.SimpleAction | None = None,
    ) -> None:
        """Execute an application action on behalf of the application.

        Called by :class:`PacManagerApplication` after it receives an
        ``app.*`` activation, so the handler always runs against the window on
        which the user is working.  Stateful actions receive the real
        ``Gio.SimpleAction`` so their handler can store the new state.
        """
        handler = self._app_handlers.get(name)
        if handler is None:
            log.warning("Application action 'app.%s' has no handler", name)
            return
        handler(action, param)

    # -- Command palette (proposal #1) ---------------------------------------

    def _on_command_palette(
        self, _action: Gio.SimpleAction | None, _param: GLib.Variant | None
    ) -> None:
        """Open the command palette (``win.command-palette``, Ctrl+Shift+P)."""
        from pac_manager.ui.command_palette import CommandPaletteDialog

        dialog = CommandPaletteDialog(
            parent=self,
            items=self._palette_items(),
            on_activate=self._palette_activate,
        )
        dialog.present()

    def _palette_items(self) -> list[Any]:
        """Build the palette entries: every parameterless action + entities.

        Parameterized actions need a target (a sidebar selection or an id)
        the palette cannot supply, so they are skipped; connections and
        clusters cover the main parameterized flows (open-connection /
        open-cluster) directly.
        """
        from pac_manager.ui.actions import ALL_ACTIONS
        from pac_manager.ui.command_palette import PaletteItem

        items: list[PaletteItem] = []
        for defn in ALL_ACTIONS:
            if defn.parameter_type is not None:
                continue
            items.append(
                PaletteItem(
                    label=defn.label,
                    kind="action",
                    payload=f"{defn.scope.value}.{defn.name}",
                    subtitle=defn.tooltip or "",
                    accelerator=defn.accelerator or "",
                )
            )
        if self._config_store is not None:
            for entity in self._config_store.tree:
                if entity.kind != "connection":
                    continue
                host = getattr(entity, "host", None) or ""
                items.append(
                    PaletteItem(
                        label=entity.name,
                        kind="connection",
                        payload=entity.id,
                        subtitle=host,
                    )
                )
            for cluster in self._config_store.config.clusters:
                items.append(
                    PaletteItem(
                        label=cluster.name,
                        kind="cluster",
                        payload=cluster.id,
                        subtitle=f"{_('Cluster')} · {len(cluster.members)}",
                    )
                )
        return items

    def _palette_activate(self, item: Any) -> None:
        """Run the palette entry: entity opens, action activates on this window.

        App-scoped actions go through :meth:`run_app_action` so the handler
        runs against *this* window even when the palette (a separate, modal
        window) is the active one.
        """
        kind, payload = item.kind, item.payload
        if kind == "connection":
            self.run_app_action("open-connection", GLib.Variant("s", payload))
        elif kind == "cluster":
            self.run_app_action("open-cluster", GLib.Variant("s", payload))
        elif kind == "action":
            scope, _, name = payload.partition(".")
            if scope == "app":
                self.run_app_action(name, None)
            else:
                action = self.lookup_action(name)
                if action is not None:
                    action.activate(None)
                else:
                    log.warning("palette: unknown window action %r", name)

    def _connect_tab_actions(self) -> set[str]:
        """Connect tab-specific action handlers and return their names."""
        tab_actions = {
            "close-tab": lambda a, p: (
                self._tab_manager._close_current_tab() if self._tab_manager else None
            ),
            "next-tab": lambda a, p: self._tab_manager._next_tab() if self._tab_manager else None,
            "prev-tab": lambda a, p: self._tab_manager._prev_tab() if self._tab_manager else None,
            "duplicate-tab": lambda a, p: (
                self._tab_manager.duplicate_current_tab() if self._tab_manager else None
            ),
            "close-other-tabs": lambda a, p: (
                self._close_other_tabs() if self._tab_manager else None
            ),
            "close-tabs-right": lambda a, p: (
                self._close_tabs_right() if self._tab_manager else None
            ),
            "move-to-new-window": lambda a, p: (
                self._move_tab_to_new_window() if self._tab_manager else None
            ),
            "move-to-main-window": lambda a, p: (
                self._move_tab_to_main_window() if self._tab_manager else None
            ),
            "rename-tab": lambda a, p: self._rename_tab() if self._tab_manager else None,
        }

        connected: set[str] = set()
        for action_name, handler in tab_actions.items():
            action = self.lookup_action(action_name)
            if action:
                action.connect("activate", handler)
                connected.add(action_name)

        # Pane actions (P3-08)
        connected |= self._connect_pane_actions()

        # Terminal actions (P3-09)
        connected |= self._connect_terminal_actions()
        return connected

    def _connect_pane_actions(self) -> set[str]:
        """Connect pane-specific action handlers and return their names."""
        if not self._tab_manager:
            return set()

        tm = self._tab_manager
        pane_actions = {
            # Splits also attach a live session to the new pane (#9) — a bare
            # split terminal would be dead.
            "split-right": lambda a, p: self._on_split(horizontal=True),
            "split-down": lambda a, p: self._on_split(horizontal=False),
            "close-pane": lambda a, p: self._on_close_pane(),
            "focus-next-pane": lambda a, p: tm.focus_next_pane(),
            "focus-prev-pane": lambda a, p: tm.focus_prev_pane(),
            "equalize-panes": lambda a, p: tm.equalize_panes(),
        }

        connected: set[str] = set()
        for action_name, handler in pane_actions.items():
            action = self.lookup_action(action_name)
            if action:
                action.connect("activate", handler)
                connected.add(action_name)
        return connected

    def _connect_terminal_actions(self) -> set[str]:
        """Connect terminal-specific action handlers and return their names."""
        if not self._tab_manager:
            return set()

        tm = self._tab_manager

        def get_terminal() -> TerminalWidget | None:
            return tm.get_focused_terminal()

        terminal_actions: dict[str, Callable[[Gio.SimpleAction, GLib.Variant | None], None]] = {
            "terminal-search": lambda a, p: self._on_terminal_search(get_terminal),
            "copy": lambda a, p: self._on_terminal_copy(get_terminal),
            "paste": lambda a, p: self._on_terminal_paste(get_terminal),
            "zoom-in": lambda a, p: self._on_terminal_zoom_in(get_terminal),
            "zoom-out": lambda a, p: self._on_terminal_zoom_out(get_terminal),
            "zoom-reset": lambda a, p: self._on_terminal_zoom_reset(get_terminal),
            "clear": lambda a, p: self._on_terminal_clear(get_terminal),
            "reset": lambda a, p: self._on_terminal_reset(get_terminal),
        }

        connected: set[str] = set()
        for action_name, handler in terminal_actions.items():
            action = self.lookup_action(action_name)
            if action:
                action.connect("activate", handler)
                connected.add(action_name)
        return connected

    def _on_terminal_search(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Open the floating terminal search bar (Ctrl+Shift+F)."""
        terminal = terminal_getter()
        if terminal is None:
            return
        terminal.show_search_bar()

    def _on_terminal_copy(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Copy selection to clipboard."""
        terminal = terminal_getter()
        if terminal:
            terminal.copy_selection()

    def _on_terminal_paste(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Paste clipboard to terminal."""
        terminal = terminal_getter()
        if terminal:
            terminal.paste_clipboard()

    def _on_terminal_zoom_in(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Zoom in (increase font size)."""
        terminal = terminal_getter()
        if terminal:
            terminal.zoom_in()

    def _on_terminal_zoom_out(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Zoom out (decrease font size)."""
        terminal = terminal_getter()
        if terminal:
            terminal.zoom_out()

    def _on_terminal_zoom_reset(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Reset zoom to default."""
        terminal = terminal_getter()
        if terminal:
            terminal.zoom_reset()

    def _on_terminal_clear(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Clear terminal screen and scrollback."""
        terminal = terminal_getter()
        if terminal:
            terminal.clear()

    def _on_terminal_reset(self, terminal_getter: Callable[[], TerminalWidget | None]) -> None:
        """Reset terminal state (soft reset)."""
        terminal = terminal_getter()
        if terminal:
            terminal.reset()

    # Session manager callbacks (P3-11)

    def _terminal_for_page(self, page: Any) -> TerminalWidget | None:
        """The focused terminal of *page*, or None for stub/pane-less pages."""
        tm = self._tab_manager
        if tm is None:
            return None
        with contextlib.suppress(Exception):
            controller = tm.get_pane_controller(page)
            if controller is not None and controller.focused_leaf is not None:
                return controller.focused_leaf.terminal
        return None

    @staticmethod
    def _set_terminal_connecting(terminal: Any, loading: bool) -> None:
        """Toggle one terminal's "Connecting…" overlay, tolerating stubs."""
        method = getattr(terminal, "show_connecting" if loading else "hide_connecting", None)
        if callable(method):
            with contextlib.suppress(Exception):
                method()

    def _set_tab_loading(self, page: Any, loading: bool, terminal: Any = None) -> None:
        """Show/hide the "connecting" state for *page* (and one pane).

        Drives two indicators: the centred "Connecting…" overlay on the
        terminal actually opening and the tab's loading spinner. In a split
        tab each pane has its own session; *terminal* (when given) is the pane
        whose session is connecting/connected/ended, so one pane's first
        output never hides another's overlay and is not tied to keyboard
        focus. The page spinner stays on while ANY pane on the page is still
        connecting. Without *terminal* the focused pane is targeted
        (new-tab open paths). Tolerates stub pages in tests and pages without
        Adw.TabPage's loading property. Each connecting pane gets its own
        safety timeout, cancelled when that pane connects/ends or the page
        closes.
        """
        if page is None:
            return
        target = terminal if terminal is not None else self._terminal_for_page(page)
        target_key = id(target) if target is not None else id(_PAGE_LOADING)
        tracked_map = getattr(self, "_connecting_terminals", None)
        timers_map: dict[int, dict[int, int]] | None = getattr(self, "_connecting_timers", None)
        if timers_map is None:
            timers_map = {}
            self._connecting_timers = timers_map
        page_key = id(page)
        tracked: dict[int, Any] = {}
        if tracked_map is not None:
            tracked = tracked_map.setdefault(page_key, {})
        if loading:
            if target is not None:
                self._set_terminal_connecting(target, True)
                tracked[target_key] = target
            else:
                tracked[target_key] = _PAGE_LOADING
            page_loading = True
        else:
            if target is not None:
                self._set_terminal_connecting(target, False)
            tracked.pop(target_key, None)
            timer_id = timers_map.get(page_key, {}).pop(target_key, None)
            if timer_id is not None:
                with contextlib.suppress(Exception):
                    GLib.source_remove(timer_id)
            # A pane-targeted stop leaves the tab spinner up while sibling
            # panes are still connecting; a page-level stop with no targets
            # left clears it (also the stub-page path).
            page_loading = bool(tracked)
        if tracked_map is not None and not tracked:
            tracked_map.pop(page_key, None)
        if not page_loading:
            timers_map.pop(page_key, None)
        setter = getattr(page, "set_loading", None)
        if not callable(setter):
            return
        with contextlib.suppress(Exception):
            if hasattr(self, "_connecting_pages"):
                if page_loading:
                    self._connecting_pages.add(page)
                else:
                    self._connecting_pages.discard(page)
                if loading:
                    # One timeout per connecting pane; reset this pane's timer
                    # if loading is re-armed for the same target.
                    timers = timers_map.setdefault(page_key, {})
                    old_timer = timers.pop(target_key, None)
                    if old_timer is not None:
                        GLib.source_remove(old_timer)
                    timers[target_key] = GLib.timeout_add_seconds(
                        int(
                            self._behavior_number(
                                "connecting_timeout_seconds", CONNECTING_TIMEOUT_SECONDS
                            )
                        ),
                        self._clear_connecting_timeout,
                        page,
                        target_key,
                    )
            setter(page_loading)

    def _behavior_number(self, name: str, fallback: float) -> float:
        """Read a numeric ``settings.behavior`` value, falling back if absent.

        Used by the connection-detection knobs that used to be module-level
        constants (2026-12-26); the constant is the fallback, so headless/test
        paths and stores without the field keep working.
        """
        store = self._config_store
        if store is None:
            return fallback
        try:
            return float(getattr(store.config.settings.behavior, name))
        except (AttributeError, TypeError, ValueError):
            return fallback

    def _clear_connecting_timeout(self, page: Any, target_key: int | None = None) -> bool:
        """Safety net: stop a spinner that somehow never got its first output.

        With *target_key* only that pane's overlay clears (and the tab spinner
        stays while any sibling pane is still connecting); without it every
        tracked target on the page clears.
        """
        if not hasattr(self, "_connecting_pages") or page in self._connecting_pages:
            page_key = id(page)
            tracked_map = getattr(self, "_connecting_terminals", {})
            timers_map = getattr(self, "_connecting_timers", {})
            tracked = tracked_map.get(page_key, {})
            keys = list(tracked) if target_key is None else [target_key]
            timers = timers_map.get(page_key, {})
            for key in keys:
                timers.pop(key, None)
                target = tracked.pop(key, None)
                if target is not None and target is not _PAGE_LOADING:
                    self._set_terminal_connecting(target, False)
            if tracked:
                # Siblings are still connecting; keep the page spinner on.
                return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]
            tracked_map.pop(page_key, None)
            timers_map.pop(page_key, None)
            self._connecting_pages.discard(page)
            setter = getattr(page, "set_loading", None)
            if callable(setter):
                with contextlib.suppress(Exception):
                    setter(False)
        return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

    def _drop_page_connecting(self, page: Any) -> None:
        """Cancel per-pane connecting timers and bookkeeping for a closed page."""
        page_key = id(page)
        timers_map = getattr(self, "_connecting_timers", {})
        for timer_id in timers_map.pop(page_key, {}).values():
            if timer_id is not None:
                with contextlib.suppress(Exception):
                    GLib.source_remove(timer_id)
        if hasattr(self, "_connecting_terminals"):
            self._connecting_terminals.pop(page_key, None)
        if hasattr(self, "_connecting_pages"):
            self._connecting_pages.discard(page)

    def _on_session_connected(self, record: SessionRecord) -> None:
        """Handle first output: the connection is live, stop the spinner."""
        if self._closing:
            return
        self._set_tab_loading(record.tab_page, False, record.terminal_widget)

    def _on_cluster_connected(self, record: SessionRecord) -> None:
        """Send a cluster's "send on open" scripts once a member goes live.

        Registered as an app-level connected hook on the shared session
        manager, so it fires even when the member's tab lives in another
        window. Each session is sent to at most once per open.
        """
        pending = self._cluster_script_pending
        if not pending:
            return
        for cluster_id, entry in list(pending.items()):
            if (
                record.connection_id not in entry.conn_ids
                or record.session_id in entry.sent_sessions
            ):
                continue
            entry.sent_sessions.add(record.session_id)
            entry.covered.add(record.connection_id)
            from pac_manager.ui.cluster_scripts import send_scripts_to_sessions

            send_scripts_to_sessions(entry.scripts, [record], self._config_store)
            if entry.conn_ids <= entry.covered:
                del pending[cluster_id]

    def _refresh_connection_running(self, connection_id: str) -> None:
        """Update the tree's running colour and launched-count for a connection.

        The count is how many sessions are open for that connection right now
        (the session registry is application-level, so it spans every window) —
        opening the same connection twice shows e.g. "localhost (2)". The
        colour and badge used to be driven off a hardcoded ``1``, so the count
        badge (shown only when count > 1) never appeared and the number was
        always wrong; passing the live count fixes both.
        """
        sidebar = getattr(self, "_sidebar", None)
        if sidebar is None or not hasattr(sidebar, "tree_view"):
            return
        count = 0
        if self._session_manager is not None:
            count = len(self._session_manager.get_sessions_for_connection(connection_id))
        sidebar.tree_view.set_running(connection_id, count > 0, count)

    def _on_session_running_changed(self, record: SessionRecord, _running: bool) -> None:
        """Sidebar running badge for a session owned here *or* elsewhere.

        The shared manager fans running-state changes out to every window, so
        a badge never goes stale when its session was exploded or moved into
        another window (P2-12). The owning window also updates its own tab
        state through ``_on_session_started``/``_on_session_ended``; marking
        the same row twice is harmless. The per-session ``running`` flag is
        unused: the tree row is per-connection, so the colour/count come from
        how many of its sessions are open (``_refresh_connection_running``).
        """
        if self._closing:
            return
        self._refresh_connection_running(record.connection_id)

    def _set_terminal_disconnected(self, terminal: Any, disconnected: bool) -> None:
        """Dim/restore the terminal pane whose session ends or reconnects.

        The class goes on the terminal widget, not the page container: in a
        split tab only the pane whose session ended may look disconnected —
        its live siblings must stay at full strength and keep taking input.
        (The page-container class dimmed the entire tab when one split pane
        disconnected.) Stub terminals in tests without CSS methods are
        ignored.
        """
        if terminal is None:
            return
        adder = getattr(terminal, "add_css_class", None)
        remover = getattr(terminal, "remove_css_class", None)
        if not callable(adder) or not callable(remover):
            return
        with contextlib.suppress(Exception):
            if disconnected:
                adder("pac-disconnected")
            else:
                remover("pac-disconnected")

    def _on_session_started(self, record: SessionRecord) -> None:
        """Handle session started callback."""
        if self._closing:
            return
        # A (re)started session restores its pane from the dimmed ended state.
        self._set_terminal_disconnected(record.terminal_widget, False)
        # Update tree view running indicator (colour + launched count)
        self._refresh_connection_running(record.connection_id)

        # External clients (RDP/VNC) have no PTY output, so the spawn itself
        # is the connection point and the tab spinner stops here.
        if getattr(record, "is_external", False):
            self._set_tab_loading(record.tab_page, False, record.terminal_widget)

        # Update tab title with user@host
        if record.tab_page and record.connection:
            host = record.connection.host or ""
            user_host = f"{record.connection.user}@{host}" if record.connection.user else host
            record.tab_page.set_tooltip(user_host)

        # The session may have joined an active broadcast cluster at start-up
        # (the coordinator's re-join path); its tab needs the badge.
        self._update_broadcast_badges()

    def _on_session_ended(self, record: SessionRecord) -> None:
        """Handle session ended callback."""
        # A window that is already on its way out must not touch widgets that
        # are being torn down (P2-12: closing a window terminates its sessions,
        # and the backend's exit event lands asynchronously).
        if self._closing:
            return
        # Stop the connecting spinner for THIS pane if its session ended
        # before output (never another split pane's overlay).
        self._set_tab_loading(record.tab_page, False, record.terminal_widget)
        # Subtle disconnect cue: only the terminal pane whose session ended
        # dims (a split tab's live siblings stay normal); a reconnect fades it
        # back in (_on_session_started).
        self._set_terminal_disconnected(record.terminal_widget, True)
        # Update tree view running indicator (colour + launched count)
        self._refresh_connection_running(record.connection_id)

        # Honor "Close Tab on Exit" (default True). Before this, the True case
        # did *nothing*: the tab stayed as a dead terminal with zero feedback,
        # which read as "the app froze / I cannot reconnect after disconnecting"
        # (desktop report 2026-12-16). The record is already cleaned up by the
        # session manager, so closing the tab is a no-op for the session.
        behavior = self._config_store.config.settings.behavior if self._config_store else None
        close_on_exit = behavior.close_tab_on_exit if behavior else True
        page = record.tab_page
        # A tab can host several sessions (split panes). The ended record was
        # already popped from the manager, so the records still attached to
        # this page are its live siblings. Keep ``_pac_session_record``
        # pointing at one of them when any remain (the tab-close confirmation
        # heuristic must still protect live sessions); clear it when the page
        # has no live session left, so the dead tab is not treated as running
        # and can be auto-closed. (Split cleanup below uses this list too.)
        live_on_page = (
            [
                r
                for r in (self._session_manager.get_all_sessions() if self._session_manager else [])
                if r.tab_page is page
            ]
            if page is not None
            else []
        )
        if page is not None:
            page_record = live_on_page[-1] if live_on_page else None
            setattr(page, "_pac_session_record", page_record)  # noqa: B010
        # An ended session leaves its broadcast clusters; the tab keeps its
        # badge while a live sibling pane is still broadcasting, and clears it
        # otherwise.
        coordinator = (
            self._session_manager.cluster_coordinator if self._session_manager is not None else None
        )
        still_broadcasting = bool(
            coordinator is not None
            and any(coordinator.is_session_broadcasting(r.session_id) for r in live_on_page)
        )
        self._set_tab_broadcast_badge(page, still_broadcasting)
        self._set_tab_cluster_title(page, self._cluster_name_for_records(live_on_page))

        # A FAILED session (backend error or non-zero exit) keeps its tab: the
        # terminal still shows the client's stderr and a dialog explains the
        # failure. Auto-closing hid errors from the user entirely (desktop
        # report 2026-12-17).
        exit_code = record.exit_code
        # A session that connected and then exited (ctrl-d / exit / remote
        # shutdown) ended normally however odd the exit code looks; only
        # startup failures (never ready, or an explicit backend error) are
        # reported as connection failures.
        #
        # Exception: a non-zero exit that lands almost immediately after the
        # session opened is a startup/connection failure (ssh auth, refused
        # host, bad key) even though the pty became "ready" first — ssh sets
        # up the pty before authenticating, so ``was_ready`` is already True
        # by the time a 255 arrives. A user disconnect happens later and is
        # still a normal exit. (Desktop report 2026-12-22.)
        startup_elapsed = time.monotonic() - record.start_time if record.start_time else None
        fast_startup_failure = (
            exit_code is not None
            and exit_code != 0
            and startup_elapsed is not None
            and startup_elapsed
            < self._behavior_number("startup_failure_seconds", SESSION_STARTUP_FAILURE_SECONDS)
        )
        failed = (
            bool(record.error_message)
            or (exit_code is not None and exit_code != 0 and not record.was_ready)
            or fast_startup_failure
        ) and not record.user_closed
        if failed:
            log.info("session %s failed (exit=%s); keeping tab open", record.session_id, exit_code)
            # The tab stays open and the terminal still shows the client's own
            # stderr (e.g. "Permission denied (publickey)"), so a transient
            # toast is enough here — an earlier modal dialog had to be
            # dismissed by hand and blocked the window (desktop report
            # 2026-12-22). The toast disappears on its own.
            detail = record.error_message or _("The session exited with code {code}.").format(
                code=exit_code
            )
            self._show_toast(_("Connection failed: {detail}").format(detail=detail), timeout=6)
            return
        if record.pane_closed:
            # The pane is already gone (manual Close Pane): the tab's
            # remaining panes must survive its deferred exit event, and no
            # "Session ended" toast is due for a deliberate pane close.
            return
        if close_on_exit and page is not None:
            if not live_on_page:
                # Last session on the page: close the tab. Defer out of the
                # exit dispatch (we are inside a GLib callback fired by the
                # backend client); closing widgets mid-dispatch is safer once
                # the stack has unwound. Bypass confirmation: the session is
                # already gone, so there is nothing to protect.
                if self._tab_manager is not None:
                    GLib.idle_add(self._tab_manager.close_page_without_confirmation, page)
            else:
                # Split tab: close ONLY the pane whose session ended. Leaving
                # it there showed a dead split pane forever; closing the whole
                # tab would kill the live siblings.
                terminal = record.terminal_widget
                if terminal is not None and not any(
                    r.terminal_widget is terminal for r in live_on_page
                ):
                    GLib.idle_add(self._close_pane_for_terminal, page, terminal)
            return

        # Tab kept open: show the exit page (Reconnect/Close).
        self._show_exit_page(record)

    def _close_pane_for_terminal(self, page: Any, terminal: Any) -> bool:
        """Close the split pane showing *terminal* (one-shot idle callback).

        Deferred out of the session-exit dispatch, like the tab close above.
        Guarded: the page may have been closed, or the pane removed by hand,
        before this idle callback runs.
        """
        if self._tab_manager is None or page is None or terminal is None:
            return False
        controller = self._tab_manager.get_pane_controller(page)
        if controller is None:
            return False
        leaf = next((leaf for leaf in controller.leaves if leaf.terminal is terminal), None)
        if leaf is None:
            return False
        # Only a pane on the currently shown tab may take keyboard focus when
        # it closes; a session ending in a background split tab must not yank
        # focus away from the user's active tab.
        selected = False
        with contextlib.suppress(Exception):
            selected = self._tab_manager._tab_view.get_selected_page() is page
        controller.close_leaf(leaf, focus=selected)
        return False

    def _on_session_error(self, record: SessionRecord, code: str, message: str) -> None:
        """Handle session error callback."""
        # Remember why the session failed so _on_session_ended can keep the
        # tab open and explain it instead of closing on the user's nose.
        record.error_message = message
        if self._closing:
            return
        self._set_tab_loading(record.tab_page, False, record.terminal_widget)
        self.feedback.show_error(f"Session error: {message}", message)

    def _on_config_changed_badges(self, _store: Any) -> None:
        """Config changed: refresh UI that follows preference toggles."""
        if self._closing:
            return
        self._apply_sidebar_position_from_config()
        self._update_broadcast_badges()

    def _on_broadcast_state_changed(self, cluster_id: str, is_active: bool) -> None:
        """Handle broadcast state change for a cluster."""
        if self._closing:
            return
        self._update_broadcast_badges()
        if is_active:
            self._show_toast(
                _("Broadcast enabled — typing in a member terminal mirrors to the others")
            )
        else:
            self._show_toast(_("Broadcast disabled for this cluster"))

    def _on_entity_activated(self, _tree_view: Any, entity_id: str) -> None:
        """Handle entity activated (double-click/Enter on connection)."""
        log.debug("Entity activated: %s", entity_id)
        if not self._config_store:
            log.debug("Entity activated: no config store; ignoring")
            return

        entity = self._config_store.tree.get(entity_id)
        if not entity:
            log.debug("Entity activated: %s not found in config; ignoring", entity_id)
            return

        # Only connections can be activated
        from pac_manager.core.model import Connection

        if not isinstance(entity, Connection):
            log.debug("Entity activated: %s is not a connection; ignoring", entity_id)
            return

        self._open_connection(entity)

    def _on_sidebar_connection_activated(self, _sidebar: Any, connection_id: str) -> None:
        """Open a connection activated from the Favourites tab."""
        if self._config_store is None:
            return
        from pac_manager.core.model import Connection

        if connection_id not in self._config_store.tree:
            return
        entity = self._config_store.tree.get(connection_id)
        if isinstance(entity, Connection):
            self._open_connection(entity)

    def _on_sidebar_cluster_activated(self, _sidebar: Any, cluster_id: str) -> None:
        """Open a cluster activated from the Clusters tab."""
        self._open_cluster(cluster_id)

    def _on_sidebar_cluster_action(self, _sidebar: Any, cluster_id: str, action: str) -> None:
        """Handle the right-click menu on a Clusters-tab row."""
        if action == "open":
            self._open_cluster(cluster_id)
        elif action == "open-windows":
            self._open_cluster(cluster_id, separate_windows=True)
        elif action == "broadcast":
            self._toggle_broadcast_for_cluster_id(cluster_id)
        elif action == "edit":
            self._on_edit_clusters_action(None, None)

    def _cluster_broadcasting(self, cluster_id: str) -> bool:
        """Whether *cluster_id* currently has broadcast enabled (menu labels)."""
        if self._session_manager is None:
            return False
        return self._session_manager.cluster_coordinator.is_broadcasting(cluster_id)

    def _toggle_broadcast_for_cluster_id(self, cluster_id: str) -> None:
        """Toggle broadcast for the cluster with *cluster_id*."""
        if self._config_store is None or self._session_manager is None:
            return
        # all_clusters includes ephemeral ("Open in Cluster") groups.
        cluster = None
        for c in self._config_store.all_clusters:
            if c.id == cluster_id:
                cluster = c
                break
        if cluster is None:
            self._show_error(_("Cluster not found: {}").format(cluster_id))
            return
        self._toggle_broadcast_for_cluster(cluster)

    def _enable_broadcast_for(self, cluster: Cluster) -> None:
        """Enable broadcast for *cluster*'s open member sessions.

        Used for ephemeral "Open in Cluster" groups, which are born
        broadcasting, and for a saved cluster opened with Default Broadcast
        on. Members whose session has not started (or failed to start) are
        skipped by the coordinator; with nothing running this is a no-op. The
        state-change callback toasts and refreshes the tab badges.
        """
        if self._session_manager is None:
            return
        coordinator = self._session_manager.cluster_coordinator
        if coordinator.is_broadcasting(cluster.id):
            return
        sessions = [
            record
            for record in self._session_manager.get_all_sessions()
            if record.connection_id in cluster.members
        ]
        if not sessions:
            return
        coordinator.enable_broadcast(cluster, sessions)

    def _sync_broadcast_after_membership_gain(self, cluster_ids: list[str]) -> None:
        """Broadcast live member sessions after connections join clusters.

        Assigning an already-running connection to a saved cluster (or adding
        members through an editor) must start mirroring its open sessions
        right away, and adding a third running connection to an already
        broadcasting cluster must pull it in. Clusters without running member
        sessions stay untouched; explicit Disable Broadcast is never undone by
        unrelated config changes (only membership-gain paths call this).
        """
        if self._session_manager is None or self._config_store is None:
            return
        coordinator = self._session_manager.cluster_coordinator
        sessions = self._session_manager.get_all_sessions()
        for cluster_id in dict.fromkeys(cluster_ids):
            cluster = next((c for c in self._config_store.all_clusters if c.id == cluster_id), None)
            if cluster is None:
                continue
            member_sessions = [r for r in sessions if r.connection_id in cluster.members]
            if not member_sessions:
                continue
            if coordinator.is_broadcasting(cluster.id):
                coordinator.reconcile_active(sessions)
            else:
                coordinator.enable_broadcast(cluster, member_sessions)
        self._update_broadcast_badges()

    def _cluster_id_for_record(self, record: SessionRecord) -> str | None:
        """The saved cluster a session was opened through, if it still exists."""
        profile = record.profile
        cluster_id = profile.cluster_id if profile is not None else None
        if cluster_id is None or self._config_store is None:
            return None
        if any(c.id == cluster_id for c in self._config_store.config.clusters):
            return cluster_id
        return None

    def _toggle_broadcast_for_cluster(self, cluster: Cluster) -> None:
        """Toggle broadcast for *cluster*'s open member sessions."""
        if self._session_manager is None:
            return
        sessions = [
            record
            for record in self._session_manager.get_all_sessions()
            if record.connection_id in cluster.members
        ]
        if not sessions:
            self._show_toast(_("No active sessions for cluster members"))
            return
        new_state = self._session_manager.cluster_coordinator.toggle_broadcast(cluster, sessions)
        if new_state:
            self._show_toast(_("Broadcast enabled for cluster '{name}'").format(name=cluster.name))
        else:
            self._show_toast(_("Broadcast disabled for cluster '{name}'").format(name=cluster.name))
        self._update_broadcast_badges()

    def _on_sidebar_action_requested(self, _sidebar: Any, action_name: str) -> None:
        """Run an app action requested by a sidebar empty-state button."""
        self._activate_action(action_name)

    def _on_toggle_favourite_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Pin or unpin the selected connection in the Favourites tab."""
        config_store = self._config_store
        if config_store is None:
            return
        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return
        if entity_id not in config_store.tree:
            return
        entity = config_store.tree.get(entity_id)
        from pac_manager.core.model import Connection

        if not isinstance(entity, Connection):
            self._show_toast(_("Favourites apply to connections only"))
            return
        with config_store.transaction():
            entity.favourite = not entity.favourite
        self._save_config()
        if entity.favourite:
            self._show_toast(_("Added {name} to Favourites").format(name=entity.name))
        else:
            self._show_toast(_("Removed {name} from Favourites").format(name=entity.name))

    def _on_connect_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle connect action (Enter on selected connection or menu item)."""
        # Get the selected connection from the tree view
        if not self._sidebar or not hasattr(self._sidebar, "tree_view"):
            return

        selected_ids = self._sidebar.tree_view.get_selected_entity_ids()
        if not selected_ids:
            return

        # Only handle the first selected connection
        entity_id = selected_ids[0]
        if not self._config_store:
            return

        entity = self._config_store.tree.get(entity_id)
        if not entity:
            return

        from pac_manager.core.model import Connection

        if isinstance(entity, Connection):
            self._open_connection(entity)

    def _selected_entity_ids(self) -> list[str]:
        """The tree's current selection (empty when there is no sidebar)."""
        if self._sidebar is None or not hasattr(self._sidebar, "tree_view"):
            return []
        return self._sidebar.tree_view.get_selected_entity_ids()

    def _on_connect_all_action(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Open every selected connection (win.connect-all).

        Groups in the selection expand to their members (recursively), like
        cluster members do; the result is summarised once instead of popping a
        dialog per failed connection.
        """
        config_store = self._config_store
        if config_store is None:
            return
        from pac_manager.core.model import Connection

        conn_ids = config_store.tree.collect_connections(self._selected_entity_ids())
        if not conn_ids:
            return

        opened = 0
        failed = 0
        for conn_id in conn_ids:
            entity = config_store.tree.get(conn_id)
            if not isinstance(entity, Connection):
                continue
            # A bulk open summarises its own result, so suppress the
            # per-connection error dialog (same contract as cluster open).
            if self._open_connection(entity, announce_errors=False):
                opened += 1
            else:
                failed += 1

        if failed:
            self._show_error(
                _("Opened {opened} of {total} connection(s); {failed} failed to start").format(
                    opened=opened, total=len(conn_ids), failed=failed
                )
            )
        else:
            self._show_toast(_("Opened {count} connection(s)").format(count=opened))

    def _on_edit_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle edit action (F4 on selected connection/group or context menu)."""
        config_store = self._config_store
        if not config_store:
            return

        # Get entity ID from parameter or selection
        entity_id = None
        if param:
            entity_id = param.get_string()
        else:
            # Fall back to selection
            if not self._sidebar or not hasattr(self._sidebar, "tree_view"):
                return
            selected_ids = self._sidebar.tree_view.get_selected_entity_ids()
            if not selected_ids:
                return
            entity_id = selected_ids[0]

        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity:
            return

        from pac_manager.core.model import Connection, Group

        if isinstance(entity, Connection):
            self._show_connection_editor(entity)
        elif isinstance(entity, Group):
            self._show_group_editor(entity)

    def _on_edit_expect_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle edit expect rules action for a connection."""
        config_store = self._config_store
        if not config_store:
            return

        # Get entity ID from parameter or selection
        entity_id = None
        if param:
            entity_id = param.get_string()
        else:
            # Fall back to selection
            if not self._sidebar or not hasattr(self._sidebar, "tree_view"):
                return
            selected_ids = self._sidebar.tree_view.get_selected_entity_ids()
            if not selected_ids:
                return
            entity_id = selected_ids[0]

        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity:
            return

        from pac_manager.core.model import Connection

        if isinstance(entity, Connection):
            self._show_expect_editor(entity)
        else:
            # Expect rules are a connection concept. The tree menu no longer
            # offers this on a group; say so instead of doing nothing if it is
            # ever reached another way (palette, accelerator, keybinding).
            self._show_toast(_("Expect rules belong to a connection, not to a group"))

    def _show_expect_editor(self, connection: Connection) -> None:
        """Show the Expect rules editor dialog for a connection."""
        config_store = self._config_store
        if not config_store:
            return

        # Runtime import: Connection/Group are TYPE_CHECKING-only at module
        # level, so the isinstance() below needs it in scope (NameError otherwise).
        from pac_manager.core.model import Connection

        def on_save(expect_settings: ExpectSettings) -> None:
            """Handle save callback from editor."""
            with config_store.transaction():
                # Update the connection's expect settings
                old_entity = config_store.tree.get(connection.id)
                if old_entity and isinstance(old_entity, Connection):
                    old_entity.expect = expect_settings

            self._save_config()
            log.info("Expect settings updated for %s", connection.name)

        show_expect_editor(
            self, config_store, connection.expect, on_save=on_save, connection=connection
        )

    def _show_connection_editor(self, connection: Connection) -> None:
        """Show the connection editor dialog for an existing connection."""
        config_store = self._config_store
        if not config_store:
            return

        # Runtime import: Connection is TYPE_CHECKING-only at module level (the
        # isinstance() in on_save needs it; NameError otherwise).
        from pac_manager.core.model import Connection

        def on_save(edited_connection: Connection) -> None:
            """Handle save callback from editor."""
            old_entity = config_store.tree.get(connection.id)
            previous_cluster_ids: list[str] = []
            if isinstance(old_entity, Connection):
                previous_cluster_ids = list(old_entity.cluster_ids)
                for cluster in config_store.config.clusters:
                    if connection.id in cluster.members and cluster.id not in previous_cluster_ids:
                        previous_cluster_ids.append(cluster.id)
            added_cluster_ids = [
                cid for cid in edited_connection.cluster_ids if cid not in previous_cluster_ids
            ]
            with config_store.transaction():
                # Update the existing connection
                # Find and replace in tree
                if old_entity and isinstance(old_entity, Connection):
                    # Copy from the EDITED copy the callback received, not the
                    # original `connection` — the editor works on a copy, so
                    # copying from `connection` wrote the original values back
                    # (a no-op self-assignment) and silently discarded every
                    # edit. (Desktop 2026-12-16: saved edits did not persist.)
                    old_entity.name = edited_connection.name
                    old_entity.parent = edited_connection.parent
                    old_entity.position = edited_connection.position
                    old_entity.description = edited_connection.description
                    old_entity.icon = edited_connection.icon
                    old_entity.color = edited_connection.color
                    old_entity.type = edited_connection.type
                    old_entity.host = edited_connection.host
                    old_entity.port = edited_connection.port
                    old_entity.user = edited_connection.user
                    old_entity.auth = edited_connection.auth
                    old_entity.terminal = edited_connection.terminal
                    old_entity.expect = edited_connection.expect
                    old_entity.commands = edited_connection.commands
                    old_entity.proxy = edited_connection.proxy
                    old_entity.logging = edited_connection.logging
                    old_entity.wol = edited_connection.wol
                    # forwards: the editor collects (and validates) them, but
                    # this whitelist never wrote them back, so edited port
                    # forwards were silently dropped on save (pre-existing).
                    old_entity.forwards = edited_connection.forwards
                    # network: per-connection timeout/keepalive overrides
                    # (2026-12-26); the editor validates them at save time.
                    old_entity.network = edited_connection.network
                    old_entity.options = edited_connection.options
                    old_entity.variables = edited_connection.variables
                    # Update both membership representations (connection
                    # cluster_ids *and* Cluster.members), and let live
                    # broadcasts join/leave through the config subscriber.
                    config_store.set_connection_clusters(
                        connection.id, edited_connection.cluster_ids
                    )

            self._save_config()
            self._sync_broadcast_after_membership_gain(added_cluster_ids)
            log.info("Connection %s updated", edited_connection.name)

        show_connection_editor(self, config_store, connection, on_save=on_save)

    def _show_group_editor(self, group: Group) -> None:
        """Show the group editor dialog for an existing group."""
        config_store = self._config_store
        if not config_store:
            return

        # Runtime import: Group is TYPE_CHECKING-only at module level (the
        # isinstance() in on_save needs it; NameError otherwise).
        from pac_manager.core.model import Group

        def on_save(edited_group: Group) -> None:
            """Handle save callback from editor."""
            with config_store.transaction():
                # Update the existing group
                old_entity = config_store.tree.get(group.id)
                if old_entity and isinstance(old_entity, Group):
                    # Copy from the EDITED copy (the editor works on one); the
                    # original `group` would be a no-op self-assignment that
                    # discards every edit.
                    old_entity.name = edited_group.name
                    old_entity.parent = edited_group.parent
                    old_entity.position = edited_group.position
                    old_entity.description = edited_group.description
                    old_entity.icon = edited_group.icon
                    old_entity.color = edited_group.color
                    old_entity.expanded = edited_group.expanded
                    old_entity.variables = edited_group.variables
                    old_entity.defaults = edited_group.defaults

            self._save_config()
            log.info("Group %s updated", edited_group.name)

        from pac_manager.ui.editor.group_editor import show_group_editor

        show_group_editor(self, config_store, group, on_save=on_save)

    def _on_new_connection_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Handle new connection action."""
        if not self._config_store:
            return
        # Parent group: explicit parameter (context menu on a group), else the
        # tree selection (selected group / selected connection's parent), else
        # root.
        if param is not None:
            group_id = param.get_string()
        else:
            group_id = self._parent_group_id_for_new_entity()
        self._show_new_connection_editor(group_id)

    def _show_new_connection_editor(self, group_id: str | None = None) -> None:
        """Show the connection editor for a new connection."""
        config_store = self._config_store
        if not config_store:
            return

        def on_save(connection: Connection) -> None:
            with config_store.transaction():
                config_store.add_connection(connection)
            self._save_config()
            log.info("Connection %s created", connection.name)

        show_connection_editor(self, config_store, None, group_id, on_save)

    def _on_new_group_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle new group action (app.new-group)."""
        if not self._config_store:
            return
        # Parent group: explicit parameter, else the tree selection, else root.
        if param is not None:
            group_id = param.get_string()
        else:
            group_id = self._parent_group_id_for_new_entity()
        self._show_new_group_editor(group_id)

    def _show_new_group_editor(self, parent_group_id: str | None = None) -> None:
        """Show the group editor for a new group."""
        config_store = self._config_store
        if not config_store:
            return

        def on_save(group: Group) -> None:
            with config_store.transaction():
                config_store.add_group(group)
            self._save_config()
            log.info("Group %s created", group.name)

        from pac_manager.ui.editor.group_editor import show_group_editor

        show_group_editor(self, config_store, None, parent_group_id, on_save)

    # -- CRUD handlers for connections and groups --------------------------

    def _get_selected_entity_id(self) -> str | None:
        """Get the first selected entity ID from the tree view."""
        if not self._sidebar or not hasattr(self._sidebar, "tree_view"):
            return None
        selected_ids = self._sidebar.tree_view.get_selected_entity_ids()
        return selected_ids[0] if selected_ids else None

    def _parent_group_id_for_new_entity(self) -> str | None:
        """Parent group for a new connection/group created from the menu,
        toolbar, or accelerator (those pass no action parameter).

        Returns the selected group's id (the new entity lands *inside* it), or
        the selected connection's parent (the new entity becomes a *sibling*),
        or None (root). Without this, "New Connection"/"New Group" always
        created at the root and ignored the tree selection — the desktop
        report "creating a new connection doesn't put it inside the selected
        group".
        """
        if not self._config_store:
            return None
        entity_id = self._get_selected_entity_id()
        if not entity_id:
            return None
        entity = self._config_store.tree.get(entity_id)
        if entity is None:
            return None
        from pac_manager.core.model import Connection, Group

        if isinstance(entity, Group):
            return entity.id
        if isinstance(entity, Connection):
            return entity.parent
        return None

    def _on_duplicate_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle duplicate action (win.duplicate)."""
        config_store = self._config_store
        if not config_store:
            return

        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity:
            return

        # Duplicate the entity
        new_id = config_store.duplicate(entity_id, copy_secrets=False)
        self._save_config()

        # Show toast with undo option
        self._show_undo_toast(
            _("Duplicated {name}").format(name=entity.name),
            _("Undo"),
            lambda: self._undo_duplicate(new_id, entity_id),
        )
        log.info("Duplicated %s as %s", entity.name, new_id)

    def _undo_duplicate(self, new_id: str, original_id: str) -> None:
        """Undo a duplicate operation."""
        config_store = self._config_store
        if not config_store:
            return
        with config_store.transaction():
            config_store.delete(new_id, recursive=True)
        self._save_config()
        log.info("Undo duplicate of %s", new_id)

    def _on_delete_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle delete action (win.delete)."""
        config_store = self._config_store
        if not config_store:
            return

        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity:
            return

        # Show confirmation dialog with count
        self._show_delete_confirmation(entity)

    def _show_delete_confirmation(self, entity: Entity) -> None:
        """Show delete confirmation dialog with entity details."""
        from pac_manager.core.model import Connection, Group

        config_store = self._config_store
        if not config_store:
            return

        if isinstance(entity, Connection):
            count = 1
            name = entity.name
            has_secrets = any(v.secret for v in entity.variables)
            has_auth_secret = entity.auth.password_secret or entity.auth.key_passphrase_secret
        else:
            # Group - count children
            children = config_store.tree.flatten(entity.id)
            count = len(children) + 1  # +1 for the group itself
            name = entity.name
            has_secrets = any(
                v.secret
                for child in children
                if isinstance(child, Connection)
                for v in child.variables
            )
            has_auth_secret = any(
                child.auth.password_secret or child.auth.key_passphrase_secret
                for child in children
                if isinstance(child, Connection)
            )

        dialog = alert_dialog(
            _("Delete {name}?").format(name=name),
            self._build_delete_message(
                count, has_secrets, has_auth_secret, isinstance(entity, Group)
            ),
            [("cancel", _("Cancel")), ("delete", _("Delete"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="delete",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "delete":
                self._perform_delete_with_undo(entity)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _build_delete_message(
        self, count: int, has_secrets: bool, has_auth_secret: bool, is_group: bool
    ) -> str:
        """Build the delete confirmation message."""
        if is_group:
            msg = _("{count} item(s) will be deleted (the group and its children).").format(
                count=count
            )
        else:
            msg = _("This connection will be deleted.")

        warnings = []
        if has_secrets:
            warnings.append(_("Some variables are stored as secrets."))
        if has_auth_secret:
            warnings.append(_("Authentication secrets will be removed from the secret store."))

        if warnings:
            msg += "\n\n" + "\n".join(warnings)

        msg += "\n\n" + _("This action can be undone for 10 seconds.")
        return msg

    def _perform_delete_with_undo(self, entity: Entity) -> None:
        """Delete entity and show undo toast."""
        config_store = self._config_store
        if not config_store:
            return

        entity_id = entity.id
        entity_name = entity.name
        parent_id = entity.parent
        position = entity.position

        # Store entity for undo
        entity_copy = entity  # Will be deep copied by the closure

        # Perform delete
        config_store.delete(entity_id, recursive=True)
        self._save_config()

        log.info("Deleted %s (%s)", entity_name, entity_id)

        # Show toast with undo
        self._show_undo_toast(
            _("Deleted {name}").format(name=entity_name),
            _("Undo"),
            lambda: self._undo_delete(entity_copy, parent_id, position),
        )

    def _undo_delete(self, entity: Entity, parent_id: str | None, position: int) -> None:
        """Undo a delete operation by restoring the entity."""
        config_store = self._config_store
        if not config_store:
            return

        # Restore the entity
        with config_store.transaction():
            if entity.kind == "connection":
                config_store.add_connection(cast("Connection", entity))
            else:
                config_store.add_group(cast("Group", entity))
            # Restore position
            if entity.parent != parent_id:
                config_store.move(entity.id, parent_id, position)
        self._save_config()

        log.info("Undo delete of %s", entity.name)

    def _on_rename_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle rename action (win.rename)."""
        config_store = self._config_store
        if not config_store:
            return

        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity:
            return

        # Show rename dialog
        dialog = EntryDialog.new(
            self,
            _("Rename"),
            _("Enter a new name for {name}:").format(name=entity.name),
            entity.name,
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                new_name = dialog.get_text().strip()
                if new_name and new_name != entity.name:
                    with config_store.transaction():
                        entity.name = new_name
                    self._save_config()
                    log.info("Renamed %s to %s", entity_id, new_name)
                    self._show_toast(_("Renamed to {name}").format(name=new_name))

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_delete_selected_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Handle multi-select delete action (win.delete-selected)."""
        if not self._sidebar or not hasattr(self._sidebar, "tree_view"):
            return

        selected_ids = self._sidebar.tree_view.get_selected_entity_ids()
        if not selected_ids:
            return

        config_store = self._config_store
        if not config_store:
            return

        # Runtime import: Connection is TYPE_CHECKING-only at module level; the
        # isinstance() checks below need it (NameError otherwise — same bug class
        # as the editor on_save closures).
        from pac_manager.core.model import Connection

        entities = [config_store.tree.get(eid) for eid in selected_ids]
        entities = [e for e in entities if e is not None]

        if not entities:
            return

        # Count secrets
        has_secrets = False
        has_auth_secret = False
        for entity in entities:
            if isinstance(entity, Connection):
                if any(v.secret for v in entity.variables):
                    has_secrets = True
                if entity.auth.password_secret or entity.auth.key_passphrase_secret:
                    has_auth_secret = True
            else:
                children = config_store.tree.flatten(entity.id)
                for child in children:
                    if isinstance(child, Connection):
                        if any(v.secret for v in child.variables):
                            has_secrets = True
                        if child.auth.password_secret or child.auth.key_passphrase_secret:
                            has_auth_secret = True

        count = len(selected_ids)
        dialog = alert_dialog(
            _("Delete {count} item(s)?").format(count=count),
            self._build_delete_message(count, has_secrets, has_auth_secret, True),
            [("cancel", _("Cancel")), ("delete", _("Delete"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="delete",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "delete":
                self._perform_multi_delete(selected_ids)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _perform_multi_delete(self, entity_ids: list[str]) -> None:
        """Delete multiple entities and show undo toast."""
        config_store = self._config_store
        if not config_store:
            return

        # Store copies for undo
        entity_copies = []
        for eid in entity_ids:
            entity = config_store.tree.get(eid)
            if entity:
                entity_copies.append(entity)

        # Perform delete
        with config_store.transaction():
            for eid in entity_ids:
                try:
                    config_store.delete(eid, recursive=True)
                except Exception as e:
                    log.warning("Failed to delete %s: %s", eid, e)
        self._save_config()

        log.info("Deleted %d items", len(entity_ids))

        # Show toast with undo
        self._show_undo_toast(
            _("Deleted {count} item(s)").format(count=len(entity_ids)),
            _("Undo"),
            lambda: self._undo_multi_delete(entity_copies),
        )

    def _undo_multi_delete(self, entities: list[Entity]) -> None:
        """Undo a multi-delete operation."""
        config_store = self._config_store
        if not config_store:
            return

        with config_store.transaction():
            for entity in entities:
                if entity.kind == "connection":
                    config_store.add_connection(cast("Connection", entity))
                else:
                    config_store.add_group(cast("Group", entity))
        self._save_config()

        log.info("Undo multi-delete of %d items", len(entities))

    # -- Import/Export handlers -------------------------------------------

    def _on_export_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle export action for single connection (win.export)."""
        config_store = self._config_store
        if not config_store:
            return

        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity or entity.kind != "connection":
            return

        self._show_export_dialog([entity_id])

    def _on_export_group_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle export group action (win.export-group)."""
        config_store = self._config_store
        if not config_store:
            return

        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return

        entity = config_store.tree.get(entity_id)
        if not entity or entity.kind != "group":
            return

        # Export group and all descendants
        entity_ids = [entity_id] + [e.id for e in config_store.tree.flatten(entity_id)]
        self._show_export_dialog(entity_ids)

    def _show_export_dialog(self, entity_ids: list[str]) -> None:
        """Show file chooser dialog for export."""
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Export Connections"))
        dialog.set_initial_name("connections.pac")

        # Add file filters
        filters = Gtk.FileFilter()
        filters.set_name(_("PAC Manager Export (*.pac)"))
        filters.add_suffix("pac")
        filter_model = Gio.ListStore.new(Gtk.FileFilter)
        filter_model.append(filters)
        dialog.set_filters(filter_model)

        dialog.save(self, None, self._on_export_dialog_response, entity_ids)

    def _on_export_dialog_response(
        self, dialog: Gtk.FileDialog, result: Gio.Task, entity_ids: list[str]
    ) -> None:
        """Handle export dialog response."""
        try:
            file = dialog.save_finish(result)
            if file is None:
                return

            path = file.get_path()
            if not path:
                return

            config_store = self._config_store
            if not config_store:
                return

            # Export the subtree
            config_store.export_subtree(entity_ids[0], Path(path))
            self._show_toast(_("Exported {count} item(s)").format(count=len(entity_ids)))
            log.info("Exported %d items to %s", len(entity_ids), path)

        except GLib.Error as e:
            log.info("Export dialog dismissed by user (%s); nothing exported", e.message)
        except Exception as e:
            log.error("Export failed: %s", e)
            self._show_error(_("Export failed: {error}").format(error=str(e)))

    def _on_import_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle import action (app.import): the multi-source import wizard."""
        from pac_manager.ui.import_dialog import show_import_dialog

        show_import_dialog(self, self._config_store)

    def open_import_file(self, path: Path) -> None:
        """Open the import wizard with *path* already chosen (P2-16).

        Reached when a connection file is opened from the desktop ("Open with
        PAC Manager", i.e. the desktop entry's ``Exec=pac %F``): the wizard
        sniffs which source the file is and lands on the dry-run page instead
        of making the user pick the file again.
        """
        from pac_manager.ui.import_dialog import show_import_dialog

        log.info("opening connection file %s in the import wizard", path)
        show_import_dialog(self, self._config_store, open_path=path)

    def _on_import_pac_export_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Handle app.import-pac-export: merge a PAC export via file chooser."""
        self._show_import_dialog()

    def _show_import_dialog(self) -> None:
        """Show file chooser dialog for import."""
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Import Connections"))

        filters = Gtk.FileFilter()
        filters.set_name(_("PAC Manager Export (*.pac)"))
        filters.add_suffix("pac")
        dialog.set_filters(Gio.ListStore.new(filters))

        dialog.open(self, None, self._on_import_dialog_response, None)

    def _on_import_dialog_response(
        self, dialog: Gtk.FileDialog, result: Gio.Task, _user_data: object
    ) -> None:
        """Handle import dialog response."""
        try:
            file = dialog.open_finish(result)
            if file is None:
                return

            path = file.get_path()
            if not path:
                return

            config_store = self._config_store
            if not config_store:
                return

            # Get parent group from current selection or use None
            parent_id = self._get_selected_entity_id()
            if parent_id:
                entity = config_store.tree.get(parent_id)
                if entity and entity.kind != "group":
                    parent_id = None

            # Import the subtree
            report = config_store.import_subtree(Path(path), parent_id)
            self._save_config()

            imported_count = len(report.imported)
            self._show_toast(_("Imported {count} item(s)").format(count=imported_count))

            if report.warnings:
                for warning in report.warnings:
                    log.warning("Import warning: %s", warning.message)

            log.info("Imported %d items from %s", imported_count, path)

        except GLib.Error as e:
            # open_finish only fails when the chooser was dismissed (ESC /
            # Cancel); that is a normal outcome, not an error popup.
            log.info("Import dialog dismissed by user (%s); nothing imported", e.message)
        except Exception as e:
            log.error("Import failed: %s", e)
            self._show_error(_("Import failed: {error}").format(error=str(e)))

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

    def _show_undo_toast(
        self, message: str, action_label: str, callback: Callable[[], None]
    ) -> None:
        """Show a toast with an undo action that expires after 10 seconds."""
        toast = Adw.Toast.new(message)
        toast.set_timeout(10)  # 10 seconds
        toast.set_button_label(action_label)
        toast.connect("button-clicked", lambda _: callback())
        if hasattr(self, "toast_overlay") and self.toast_overlay:
            self.toast_overlay.add_toast(toast)

    def _show_toast(self, message: str, timeout: int = 3) -> None:
        """Show a simple toast message that disappears after *timeout* seconds."""
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        if hasattr(self, "toast_overlay") and self.toast_overlay:
            self.toast_overlay.add_toast(toast)

    def _open_connection(
        self,
        connection: Connection,
        *,
        announce_errors: bool = True,
        cluster_id: str | None = None,
    ) -> bool:
        """Open a connection in a new tab with a real session.

        Returns True when the open was started (a tab was created, or an ASK
        dialog will continue it), False when it could not be started. Used by
        cluster open to report per-member failures instead of silently
        closing dead tabs.

        *announce_errors* controls whether a failed open pops an explanatory
        dialog. Cluster open sets it False (it summarises member failures
        itself); a direct user open leaves it True so a missing executable etc.
        is surfaced instead of the tab just vanishing. *cluster_id* carries
        the saved cluster whose variables apply when opened through a cluster.
        """
        if not self._tab_manager or not self._session_manager:
            return False

        # Collect ASK prompts before creating tab
        ask_prompts = collect_all_ask_prompts(connection)
        if ask_prompts:
            # Show ASK dialog and wait for user response
            self._show_ask_dialog_and_connect(connection, ask_prompts, cluster_id=cluster_id)
            return True

        return self._open_connection_impl(
            connection, announce_errors=announce_errors, cluster_id=cluster_id
        )

    def _show_ask_dialog_and_connect(
        self,
        connection: Connection,
        prompts: list[AskPrompt],
        *,
        cluster_id: str | None = None,
    ) -> None:
        """Show ASK dialog and proceed with connection on submit."""

        def on_submit(values: dict[str, str]) -> None:
            self._open_connection_impl(connection, ask_values=values, cluster_id=cluster_id)

        def on_cancel() -> None:
            self._show_toast(_("Connection cancelled"))

        show_ask_dialog(self, prompts, on_submit=on_submit, on_cancel=on_cancel)

    def _open_connection_in_new_window(
        self,
        connection: Connection,
        ask_values: dict[str, str] | None = None,
        *,
        cluster_id: str | None = None,
    ) -> bool:
        """Open *connection* in its own dedicated window.

        Used for connections with ``open_in: window`` (the editor's "Open
        In" option) and for the CLI's ``--separate-window``. The new window
        owns the session through its own SessionManager, so closing that
        window terminates the session — unlike a moved tab, which the
        original window still owns.

        Returns False when no separate window can be created; the caller
        then falls back to a tab in this window.
        """
        app = self.get_application()
        create_window = getattr(app, "create_window", None)
        if create_window is None:
            log.warning(
                "application does not support create_window(); opening %s in a tab instead",
                connection.name,
            )
            return False
        try:
            new_window = create_window()
        except Exception:
            log.exception("failed to create a separate window for %s", connection.name)
            return False

        new_window.present()
        # The new window must not spawn yet another window for the same
        # connection, so hand it the impl directly with the dedicated-window
        # guard. ASK prompts (if any) were already collected by the caller.
        new_window._open_connection_impl(
            connection,
            ask_values,
            in_dedicated_window=True,
            cluster_id=cluster_id,
        )
        return True

    def open_connection_in_new_window_by_id(
        self, entity_id: str, cluster_id: str | None = None
    ) -> bool:
        """Resolve *entity_id* to a connection and open it in its own window.

        Used by the CLI's ``--separate-window`` (app drains pending
        commands). Returns False when the id is unknown or no separate
        window can be created, so the caller can fall back to the normal
        open path.
        """
        if self._config_store is None:
            return False
        from pac_manager.core.model import Connection

        if entity_id not in self._config_store.tree:
            return False
        entity = self._config_store.tree.get(entity_id)
        if not isinstance(entity, Connection):
            return False
        return self._open_connection_in_new_window(entity, cluster_id=cluster_id)

    def _open_connection_impl(
        self,
        connection: Connection,
        ask_values: dict[str, str] | None = None,
        *,
        in_dedicated_window: bool = False,
        announce_errors: bool = True,
        cluster_id: str | None = None,
    ) -> bool:
        """Open a connection in a new tab with a real session (internal implementation).

        Returns True when a session was opened (or delegated to a dedicated
        window), False when the open failed and the empty tab was closed.
        """
        if not self._tab_manager or not self._session_manager:
            return False

        # An external client (RDP/VNC) that is not installed would fail at
        # launch. Report it here — before creating a tab or window — so there is
        # no flash of a dead tab (and no empty dedicated window); the launcher
        # would otherwise only log it. Cluster open (announce_errors=False) stays
        # quiet and simply counts the member as failed.
        missing_client = external_client_missing_error(connection)
        if missing_client:
            if announce_errors:
                self._show_error(
                    _("Could not open '{name}': {reason}").format(
                        name=connection.name, reason=missing_client
                    )
                )
            return False

        # "Open In: Window" (and --separate-window): give the session its
        # own window. The option existed in the model and the editor but
        # nothing read it, so selecting "Window" silently opened a tab.
        # The guard stops the dedicated window from recursing into yet
        # another window; failure falls back to a tab here.
        from pac_manager.core.model import OpenIn

        if (
            connection.options.open_in == OpenIn.WINDOW
            and not in_dedicated_window
            and self._open_connection_in_new_window(connection, ask_values, cluster_id=cluster_id)
        ):
            return True

        # Add to recent connections
        self._add_to_recent(connection.id)

        # Create a new tab with a terminal
        host = connection.host or ""
        page = self._tab_manager.new_connection_tab(connection.name, host, connection.user)
        # Subtle connecting feedback: spinner in the tab until the first
        # output arrives (or the session fails/ends).
        self._set_tab_loading(page, True)

        # Get the terminal widget for this tab
        controller = self._tab_manager.get_pane_controller(page)
        if not controller or not controller.focused_leaf:
            log.warning(
                "No pane controller/focused leaf for the new tab of %s; "
                "closing it instead of opening a dead session",
                connection.name,
            )
            self._set_tab_loading(page, False)
            self._tab_manager.close_page_without_confirmation(page)
            return False

        terminal_widget = controller.focused_leaf.terminal

        # Open the session with ASK values
        record = self._session_manager.open_connection(
            connection,
            terminal_widget=terminal_widget,
            tab_page=page,
            config_store=self._config_store,
            ask_values=ask_values,
            cluster_id=cluster_id,
        )

        if not record:
            # Session couldn't be opened (max sessions reached, profile/command
            # error, pre-command failure, start failure — the manager logged
            # the specific reason). Close the empty tab instead of leaving a
            # dead one behind (bypass confirmation: nothing ran in it).
            log.warning("Could not open a session for %s; closing the empty tab", connection.name)
            self._set_tab_loading(page, False, terminal_widget)
            self._tab_manager.close_page_without_confirmation(page)
            # Explain a user-initiated open that could not start (e.g. an
            # external client's executable is missing) instead of the tab just
            # vanishing. The reason is consumed whether or not we announce it,
            # so a stale entry never lingers.
            reason = (
                self._session_manager.take_open_error(connection.id)
                if self._session_manager is not None
                else None
            )
            if announce_errors and reason:
                self._show_error(
                    _("Could not open '{name}': {reason}").format(
                        name=connection.name, reason=reason
                    )
                )
            return False

        # Store the session record in the tab page for later reference
        # PyGObject forbids set_data/get_data on widgets; keep the tab→record
        # link as a plain attribute instead.
        # PyGObject forbids set_data on widgets; mypy cannot declare
        # attributes on GI widget types, hence setattr (B010 accepted).
        setattr(page, "_pac_session_record", record)  # noqa: B010

        # Set up tab close handler to clean up session
        self._setup_tab_session_close(page)
        return True

    def _show_exit_page(self, record: SessionRecord) -> None:
        """Show an exit page with Reconnect/Close options on the terminal."""
        if not record.tab_page or not record.terminal_widget:
            return

        exit_code = "unknown"
        if record.client and record.client._process:
            exit_code = str(record.client._process.poll() or "unknown")

        terminal = record.terminal_widget
        terminal.show_exit_page(
            title=_("Session Ended"),
            description=_("The session has ended (exit code: {}).").format(exit_code),
            on_reconnect=lambda: self._reconnect_session(record),
            on_close=lambda: self._close_session_tab(record.tab_page),
        )

    def _reconnect_session(self, record: SessionRecord) -> None:
        """Reconnect a session (spawn a new child).

        Uses the record's own terminal_widget (not the focused leaf) so that
        split panes reconnect on the correct terminal. Also guards against
        creating a duplicate session if one is already alive on that terminal.
        """
        if not record.connection or not self._tab_manager or not self._session_manager:
            return

        terminal_widget = record.terminal_widget
        if terminal_widget is None:
            return

        # Hide exit page if shown (from a previous session end)
        terminal_widget.hide_exit_page()

        # If there's already a live session on this terminal, don't duplicate it.
        if self._session_manager is not None:
            for live_record in self._session_manager.get_all_sessions():
                if live_record.terminal_widget is terminal_widget:
                    # Session already alive on this terminal — nothing to do.
                    return

        self._set_tab_loading(record.tab_page, True, terminal_widget)

        # Open a new session for the same connection, keeping the saved
        # cluster context (cluster variables) of the original open.
        new_record = self._session_manager.open_connection(
            record.connection,
            terminal_widget=terminal_widget,
            tab_page=record.tab_page,
            config_store=self._config_store,
            cluster_id=self._cluster_id_for_record(record),
        )

        if new_record:
            # Update the tab page's session record
            setattr(record.tab_page, "_pac_session_record", new_record)  # noqa: B010
        else:
            self._set_tab_loading(record.tab_page, False, terminal_widget)

    # -- Session restore (proposal #2) ---------------------------------------

    def _terminal_connection_id(self, terminal: TerminalWidget) -> str | None:
        """Return the connection id of the live session on *terminal*, if any."""
        if self._session_manager is None:
            return None
        for record in self._session_manager.get_all_sessions():
            if record.terminal_widget is terminal:
                return record.connection_id
        return None

    def _restore_leaf_session(self, tab_page: Any, leaf: Any, connection_id: str) -> None:
        """Re-attach a saved connection to a restored pane's terminal."""
        self._attach_session_to_leaf(tab_page, leaf, connection_id)

    def _attach_session_to_leaf(self, tab_page: Any, leaf: Any, connection_id: str | None) -> None:
        """Open a live session in *leaf*'s terminal.

        Uses the connection *connection_id* when it resolves in the config and
        needs no ASK prompts; otherwise (missing connection, prompts required,
        open failure, or *connection_id* is None) falls back to a fresh local
        shell so the pane is a working terminal instead of a dead one.

        Best-effort and never prompts — safe to call at startup (session
        restore) and mid-session (splitting a pane, proposal #9).
        """
        if (
            self._session_manager is None
            or self._config_store is None
            or leaf is None
            or leaf.terminal is None
        ):
            return

        import uuid

        from pac_manager.core.model import Connection, ConnectionType

        self._set_tab_loading(tab_page, True, leaf.terminal)
        connection: Connection | None = None
        if connection_id is not None and connection_id in self._config_store.tree:
            entity = self._config_store.tree.get(connection_id)
            if isinstance(entity, Connection):
                connection = entity

        if connection is not None and not collect_all_ask_prompts(connection):
            record = self._session_manager.open_connection(
                connection,
                terminal_widget=leaf.terminal,
                tab_page=tab_page,
                config_store=self._config_store,
            )
            if record is not None:
                setattr(tab_page, "_pac_session_record", record)  # noqa: B010
                return
            log.warning("could not open connection %r; using a local shell", connection_id)

        # Fallback: a fresh local shell keeps the pane usable.
        local = Connection(
            id=uuid.uuid4().hex,
            name=_("Local Shell"),
            type=ConnectionType.LOCAL,
        )
        record = self._session_manager.open_connection(
            local,
            terminal_widget=leaf.terminal,
            tab_page=tab_page,
            config_store=self._config_store,
        )
        if record is not None:
            setattr(tab_page, "_pac_session_record", record)  # noqa: B010
        else:
            self._set_tab_loading(tab_page, False, leaf.terminal)
        if connection_id is not None:
            log.info("pane for %r fell back to a local shell", connection_id)

    def _on_split(self, horizontal: bool) -> None:
        """Split the focused pane and give the new pane a live session (#9).

        ``PaneController.split_*`` creates a bare terminal with no backend, so
        without this the new pane is a dead terminal. The new pane mirrors the
        focused pane's connection when it has one (a second session of the same
        host), otherwise it gets a fresh local shell.
        """
        tm = self._tab_manager
        if tm is None:
            return
        controller = tm.get_pane_controller()

        # Remember the focused pane's connection before the split moves focus.
        old_leaf = controller.focused_leaf if controller is not None else None
        old_conn_id: str | None = None
        if old_leaf is not None and old_leaf.terminal is not None:
            old_conn_id = self._terminal_connection_id(old_leaf.terminal)

        split_ok = tm.split_right() if horizontal else tm.split_down()
        if not split_ok or controller is None:
            return

        page = tm._tab_view.get_selected_page()
        if page is None:
            return
        # After a split the controller focuses the new leaf.
        self._attach_session_to_leaf(page, controller.focused_leaf, old_conn_id)

    def _on_close_pane(self) -> bool:
        """Close the focused pane and terminate only its session.

        Closing the pane used to just drop the widget: the pane's backend kept
        running with no terminal attached (a leaked process and session
        record). Terminate the session tied to that pane's terminal first.
        Sibling panes and their sessions are left alone.
        """
        tm = self._tab_manager
        if tm is None:
            return False
        page = tm._tab_view.get_selected_page()
        controller = tm.get_pane_controller(page)
        if page is None or controller is None or len(controller.leaves) <= 1:
            return False
        leaf = controller.focused_leaf
        terminal = leaf.terminal if leaf is not None else None
        if not tm.close_pane():
            return False
        # The closed pane can no longer be "connecting": drop its overlay and
        # per-pane timeout without touching its live siblings.
        self._set_tab_loading(page, False, terminal)
        manager = self._session_manager
        if manager is not None and terminal is not None:
            manager.cancel_reconnects_for_terminal(terminal)
            for record in list(manager.get_all_sessions()):
                if record.tab_page is page and record.terminal_widget is terminal:
                    record.pane_closed = True
                    log.info("pane closed; terminating session %s", record.session_id)
                    delete_session_log(record)
                    manager.close_session(record.session_id)
        return True

    def _close_session_tab(self, tab_page: Any) -> None:
        """Close a tab and its session."""
        if self._tab_manager and tab_page:
            self._tab_manager._tab_view.close_page(tab_page)

    def _setup_tab_session_close(self, tab_page: Any) -> None:
        """Set up close handler for a tab with a session."""
        # Handled centrally: TabViewManager.on_page_closed -> below. The
        # session record travels on the page as ``_pac_session_record``.
        pass

    def _owns_session(self, record: SessionRecord) -> bool:
        """True when *record*'s tab belongs to this window.

        With the shared, application-level session manager (P2-12) several
        windows share one registry, so every reaping path has to ask who owns
        a session before killing it. The tab page's root is the source of
        truth — it follows the page across window transfers — with the owner
        recorded at open time as the fallback for pages that have no root.
        """
        root = _tab_page_root(record.tab_page)
        if root is not None:
            return root is self
        owner = getattr(record, "owner_window", None)
        if owner is not None:
            return owner is self
        # Unattributed record: prefer cleaning it up over leaking a process.
        return True

    def _sessions_outlive_window(self) -> bool:
        """The user's preference, read live so it applies without a restart."""
        if self._config_store is None:
            return False
        return bool(self._config_store.config.settings.behavior.sessions_outlive_window)

    def _reap_all_sessions_on_close(self) -> bool:
        """True when closing this window must end *every* session (P2-13).

        ``behavior.sessions_outlive_window`` is **off by default**: closing the
        main window — or any window that spawned exploded windows — then ends
        every session in the application, so no connection lingers in a window
        the user never asked for. With the setting on, a close reaps only the
        sessions whose tabs this window owns, and tabs moved or exploded
        elsewhere keep running in their own window.
        """
        if self._sessions_outlive_window():
            return False
        return (not self._is_secondary) or bool(self._exploded_windows)

    def _terminate_owned_sessions(self, grace_ms: int = 1000) -> None:
        """Close the sessions this window may reap (golden rule 12).

        By default that is every session in the application when the closing
        window is the main one or spawned exploded windows (P2-13); otherwise
        only the sessions whose tabs belong to this window. Sessions that were
        moved or exploded into another window are left alone in the second
        case: their page — and therefore their ownership — moved with them.
        """
        manager = self._session_manager
        if manager is None:
            return
        reap_all = self._reap_all_sessions_on_close()
        for record in manager.get_all_sessions():
            if not reap_all and not self._owns_session(record):
                continue
            log.info("window closing; terminating session %s", record.session_id)
            delete_session_log(record)
            with contextlib.suppress(Exception):
                manager.close_session(record.session_id, grace_ms=grace_ms)
        for record in manager.get_pending_reconnects():
            if not reap_all and not self._owns_session(record):
                continue
            with contextlib.suppress(Exception):
                manager.cancel_reconnect(record.session_id)

    def _release_shared_resources(self) -> None:
        """Detach this window from the shared, application-level resources."""
        if self._config_badge_unsubscribe is not None:
            with contextlib.suppress(Exception):
                self._config_badge_unsubscribe()
            self._config_badge_unsubscribe = None
        manager = self._session_manager
        if manager is not None:
            with contextlib.suppress(Exception):
                manager.cluster_coordinator.remove_broadcast_callback(
                    self._on_broadcast_state_changed
                )
            with contextlib.suppress(Exception):
                manager.remove_ui_listener(self)
            with contextlib.suppress(Exception):
                manager.remove_connected_callback(self._on_cluster_connected)
        self._cluster_script_pending.clear()
        self._terminate_owned_sessions()
        # Forget the explode group. The windows we created keep running with
        # their sessions; they are simply no longer tracked from here, and a
        # later gather falls back to another live window (P2-12).
        self._exploded_windows = []
        self._explode_group_id = None

    def _on_tab_page_closed(self, page: Any) -> None:
        """Terminate every session attached to a closing tab (golden rule 12).

        Without this, closing a tab orphaned the backend process and leaked
        the session record. A tab can host more than one session (split panes
        restored from a session), so scan all sessions rather than relying on
        the single ``_pac_session_record`` attribute. The shared manager holds
        records for every window, so only pages owned by *this* window are
        reaped here.
        """
        manager = self._session_manager
        if manager is None:
            return
        for record in manager.get_all_sessions():
            if record.tab_page is not page:
                continue
            if not self._owns_session(record):
                continue
            log.info("tab closed; terminating session %s", record.session_id)
            # The disposable recording goes with the tab (P3-14) unless the
            # user saved it.
            delete_session_log(record)
            manager.close_session(record.session_id)
        # ... and so do the recordings of sessions that already ended while
        # this tab stayed open.
        manager.discard_scratch_logs_for_page(page)
        # A pending auto-reconnect on this tab must not fire into a dead page.
        manager.cancel_reconnects_for_page(page)
        # Drop any per-pane connecting bookkeeping/timers for the closed page.
        self._drop_page_connecting(page)

        # A detached window exists for the session it was exploded from. When
        # its last tab goes — the session ended and "close tab on exit" took
        # it, or the user closed it — the window has no reason to stay open
        # showing "No sessions". Deferred: this runs inside the close-page
        # dispatch, before the page has actually left the view.
        if self._is_detached:
            GLib.idle_add(self._maybe_close_detached_window)

    def _maybe_close_detached_window(self) -> bool:
        """Close a detached window once its last tab is gone. False: one-shot."""
        if not self._is_detached or self._closing:
            return False
        if self.tab_view is not None and self.tab_view.get_n_pages() == 0:
            log.info("detached window %s has no tabs left; closing", self._window_id)
            self._close_detached_window()
        return False

    def _on_toggle_sidebar_state(
        self, action: Gio.SimpleAction | None, value: GLib.Variant | None
    ) -> None:
        """Handle toggle-sidebar state change from menu/accelerator."""
        if value is not None:
            visible = value.get_boolean()
        else:
            visible = not self.split_view.get_show_sidebar()
        self.split_view.set_show_sidebar(visible)
        self._sync_sidebar_action_state(visible, action)

    def _sync_sidebar_action_state(
        self, visible: bool, action: Gio.SimpleAction | None = None
    ) -> None:
        """Keep ``app.toggle-sidebar``'s state in step with the sidebar.

        The action is stateful and drives the F9/menu toggle: its state must
        reflect what is actually on screen so the next activation asks for
        the opposite.  Without this it stayed at its default ``true`` after
        the sidebar was hidden and every F9/menu press kept requesting
        ``false``.
        """
        target = action
        if target is None:
            app = self.get_application()
            if app is not None:
                target = app.lookup_action("toggle-sidebar")
        if target is None:
            return
        current = target.get_state()
        if current is None or current.get_boolean() != visible:
            target.set_state(GLib.Variant("b", visible))

    def _on_search_toggle(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Toggle search entry visibility."""
        if self.search_entry.get_visible():
            self._hide_search()
        else:
            self._show_search()

    def _show_search(self) -> None:
        """Show the search entry and focus it."""
        self.search_entry.set_visible(True)
        self.search_entry.grab_focus()

    def _hide_search(self) -> None:
        """Hide the search entry and clear it."""
        self.search_entry.set_text("")
        self.search_entry.set_visible(False)
        if self._sidebar is not None and hasattr(self._sidebar, "tree_view"):
            tree_view = self._sidebar.tree_view
            # set_text() does not emit "search-changed", so the tree filter
            # would keep the old query and rows would stay hidden with no
            # visible cause once the entry is gone. Clear it explicitly.
            tree_view.set_filter_text("")
            # Restore focus to the tree view if possible
            tree_view.grab_focus()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        """Handle search text changes (debounced via tree view)."""
        if self._sidebar is not None and hasattr(self._sidebar, "tree_view"):
            self._sidebar.tree_view.set_filter_text(entry.get_text())

    def _on_sidebar_filter_changed(self, _sidebar: Any, text: str) -> None:
        """Sync header search entry when sidebar filter changes."""
        if self.search_entry.get_text() != text:
            self.search_entry.set_text(text)

    def _on_search_activate(self, entry: Gtk.SearchEntry) -> None:
        """Handle Enter in search - focus first result."""
        if self._sidebar is not None and hasattr(self._sidebar, "tree_view"):
            tree_view = self._sidebar.tree_view
            model = tree_view._selection_model.get_model()
            if model.get_n_items() > 0:
                tree_view._selection_model.select_item(0, True)
                tree_view.grab_focus()

    def _on_search_stop(self, entry: Gtk.SearchEntry) -> None:
        """Handle Escape in search - hide search entry."""
        self._hide_search()

    def _on_preferences(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Open the preferences window."""
        if self._config_store is None:
            return
        prefs = PreferencesWindow(self._config_store, self)
        prefs.present()

    def _on_about(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the about dialog."""
        show_about_dialog(self)

    def _on_shortcuts(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the keyboard shortcuts editor."""
        if self._config_store is None:
            return
        show_keybindings_editor(
            self,
            self._config_store,
            on_save=self._on_keybindings_saved,
        )

    def _on_keybindings_saved(self, bindings: dict[str, str]) -> None:
        """Handle keybindings editor save."""
        if self._config_store is None:
            return
        self._config_store.config.settings.ui.keybindings = bindings
        self._save_config()
        # Update accelerator overrides for current session
        self._accel_overrides = {k: v for k, v in bindings.items() if isinstance(v, str)}
        # Re-register actions with new accelerators
        actions.register_window_actions(
            self, accelerator_overrides=self._accel_overrides, application=self.get_application()
        )
        actions.register_application_actions(
            self.get_application(), accelerator_overrides=self._accel_overrides
        )
        self._show_toast(_("Keyboard shortcuts saved"))

    def _on_diagnostics(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the diagnostics dialog."""
        if self._config_store is None:
            return
        DiagnosticsDialog.show(self._config_store, self)

    def _on_quick_connect(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the quick connect dialog."""
        if self._config_store is None:
            return
        show_quick_connect_dialog_async(self, self._config_store, self._on_quick_connect_result)

    # -- Application-action handlers (dispatched via run_app_action) ------

    def _on_new_local_shell_action(
        self, action: Gio.SimpleAction | None, param: GLib.Variant | None
    ) -> None:
        """Open a local shell tab (``app.new-local-shell``)."""
        if self._config_store is None:
            return
        import uuid

        from pac_manager.core.model import Connection, ConnectionType

        connection = Connection(
            id=uuid.uuid4().hex,
            name=_("Local Shell"),
            type=ConnectionType.LOCAL,
        )
        self._open_connection(connection)

    def _on_open_connection_action(
        self, action: Gio.SimpleAction | None, param: GLib.Variant | None
    ) -> None:
        """Open a saved connection by id (``app.open-connection``)."""
        if self._config_store is None or param is None:
            return
        from pac_manager.core.model import Connection

        entity_id = param.get_string()
        if entity_id not in self._config_store.tree:
            return
        entity = self._config_store.tree.get(entity_id)
        if isinstance(entity, Connection):
            self._open_connection(entity)

    def _on_toggle_fullscreen_state(
        self, action: Gio.SimpleAction | None, value: GLib.Variant | None
    ) -> None:
        """Toggle fullscreen (``app.toggle-fullscreen``)."""
        if value is None:
            return
        if value.get_boolean():
            self.fullscreen()
        else:
            self.unfullscreen()
        if action is not None:
            action.set_state(value)

    def _on_export_all_action(
        self, action: Gio.SimpleAction | None, param: GLib.Variant | None
    ) -> None:
        """Export every connection to a v5 document (``app.export``)."""
        if self._config_store is None:
            return
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Export Configuration"))
        dialog.set_initial_name("pac-manager-export.yml")
        file_filter = Gtk.FileFilter()
        file_filter.set_name(_("PAC Manager Export (*.yml)"))
        file_filter.add_suffix("yml")
        file_filter.add_suffix("yaml")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(file_filter)
        dialog.set_filters(filters)
        dialog.save(self, None, self._on_export_all_dialog_response)

    def _on_export_all_dialog_response(self, dialog: Gtk.FileDialog, result: Gio.Task) -> None:
        """Handle the export-all file dialog response."""
        try:
            file = dialog.save_finish(result)
            if file is None or not file.get_path():
                return
            config_store = self._config_store
            if config_store is None:
                return
            config_store.export_all(Path(file.get_path()))
            self._show_toast(_("Configuration exported"))
        except GLib.Error as e:
            log.info("Export dialog dismissed by user (%s); nothing exported", e.message)
        except Exception as exc:
            log.error("Export failed: %s", exc)
            self._show_error(_("Export failed: {error}").format(error=str(exc)))

    # -- Window-action handlers added for the remaining action registry ----

    def _on_copy_id_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Copy an entity id to the clipboard (``win.copy-id``)."""
        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(entity_id)
            self._show_toast(_("ID copied to clipboard"))

    def _focused_session_record(self) -> Any | None:
        """Return the session record for the focused terminal, if any.

        Checks live sessions first, then falls back to the tab page's
        ``_pac_session_record`` attribute (which persists for ended sessions
        with an exit page).
        """
        if self._tab_manager is None or self._session_manager is None:
            return None
        terminal = self._tab_manager.get_focused_terminal()
        if terminal is None:
            return None
        # Check live sessions first
        record = self._find_session_for_terminal(terminal)
        if record is not None:
            return record
        # Fallback: check the tab page's stored record (works for ended sessions)
        page = self._tab_manager._tab_view.get_selected_page()
        if page is not None:
            return getattr(page, "_pac_session_record", None)
        return None

    def _on_reconnect_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Reconnect the focused session (``win.reconnect``)."""
        record = self._focused_session_record()
        if record is None:
            self._show_toast(_("No active session for focused terminal"))
            return
        self._reconnect_session(record)

    def _on_toggle_logging_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Start/stop logging for the focused session (``win.toggle-logging``)."""
        record = self._focused_session_record()
        if record is None or self._session_manager is None:
            self._show_toast(_("No active session for focused terminal"))
            return
        enabled = self._session_manager.toggle_logging(record.session_id)
        if enabled:
            self._show_toast(_("Logging disabled"))
        else:
            self._show_toast(_("Logging could not be changed for this session"))

    def _on_save_session_log_action(
        self, action: Gio.SimpleAction | None = None, param: GLib.Variant | None = None
    ) -> None:
        """Keep the focused session's recording (``win.save-session-log``).

        Every terminal session is recorded to a disposable file (P3-14) that is
        deleted with the tab, at program stop and at the next startup. This
        moves it into the configured log folder so the user keeps it.
        """
        record = self._focused_session_record()
        if record is None:
            self._show_toast(_("No active session for focused terminal"))
            return
        if not getattr(record, "log_path", None):
            self._show_toast(_("This session has no recording to save"))
            return
        if not getattr(record, "log_scratch", False):
            self._show_toast(_("This session's recording is already saved"))
            return
        if self._config_store is None:
            return

        logging_settings = self._config_store.config.settings.logging
        directory = logging_settings.directory or str(constants.logs_dir())
        manager = self._session_manager
        try:
            destination = save_session_log(
                record,
                directory=directory,
                pattern=logging_settings.filename_pattern,
            )
        except Exception as exc:
            log.exception("could not save the session recording")
            self._show_error(_("Could not save the session log: {error}").format(error=exc))
            return

        log.info("saved session recording %s to %s", record.session_id, destination)
        if manager is None:
            self._show_toast(_("Session log saved"))
            return

        def open_folder() -> None:
            manager.open_log_folder(record.session_id)

        self.feedback.toast(
            _("Session log saved"),
            action_label=_("Open Folder"),
            callback=open_folder,
        )

    def _on_open_log_folder_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Open the focused session's log folder (``win.open-log-folder``)."""
        record = self._focused_session_record()
        if record is None or self._session_manager is None:
            self._show_toast(_("No active session for focused terminal"))
            return
        if not self._session_manager.open_log_folder(record.session_id):
            self._show_toast(_("No log file for this session"))

    def _on_test_connection_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Test a saved connection asynchronously (``win.test-connection``)."""
        if self._config_store is None:
            return
        from pac_manager.core.model import Connection

        entity_id = param.get_string() if param else self._get_selected_entity_id()
        if not entity_id:
            return
        entity = self._config_store.tree.get(entity_id)
        if not isinstance(entity, Connection):
            return

        import threading

        from pac_manager.util.test_connection import run_connection_test

        kwargs: dict[str, Any] = {}
        if entity.type.value in ("ssh", "telnet", "mosh"):
            kwargs.update(
                host=entity.host or "",
                port=entity.port or 22,
                user=entity.user,
                auth_method=entity.auth.method.value,
                key_file=entity.auth.key_file,
            )
        elif entity.type.value == "local":
            settings = (
                self._config_store.config.settings.local_shell if self._config_store else None
            )
            kwargs["binary"] = settings.binary if settings else "/bin/bash"
        elif entity.type.value == "command":
            import shlex

            argv = entity.options.extra_args or ([entity.host] if entity.host else [])
            kwargs["command"] = " ".join(shlex.quote(part) for part in argv)

        def run() -> None:
            try:
                result = run_connection_test(
                    entity.type, timeout=self._behavior_number("test_timeout", 10.0), **kwargs
                )
            except Exception as exc:
                log.exception("Connection test failed")
                GLib.idle_add(self._show_error, _("Test failed: {error}").format(error=str(exc)))
                return
            GLib.idle_add(self._show_test_result, result, entity.name)

        threading.Thread(target=run, daemon=True).start()
        self._show_toast(_("Testing {name}…").format(name=entity.name))

    def _show_test_result(self, result: Any, name: str) -> bool:
        """Show the result of a connection test."""
        if result.success:
            self.feedback.toast(_("Test succeeded: {name}").format(name=name))
        else:
            self._show_error(_("Test failed: {message}").format(message=result.message))
        return False

    def _on_pcc_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the Power Cluster Controller window."""
        if self._config_store is None or self._session_manager is None:
            return
        show_pcc_window(self, self._session_manager, self._config_store)

    def _on_recordings_action(
        self, action: Gio.SimpleAction | None = None, param: GLib.Variant | None = None
    ) -> None:
        """Open the session recording browser (``app.recordings``)."""
        from pac_manager.ui.recording_browser import show_recording_browser

        show_recording_browser(self._config_store, self._session_manager)

    def _on_pipe_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the Pipe Output window."""
        if self._config_store is None or self._session_manager is None:
            return
        # Get focused terminal
        terminal = self._tab_manager.get_focused_terminal() if self._tab_manager else None
        show_pipe_view(self, self._session_manager, self._config_store, terminal)

    def _on_open_recent(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle open recent connection action."""
        if self._config_store is None or param is None:
            return
        conn_id = param.get_string()
        if conn_id not in self._config_store.tree:
            return
        entity = self._config_store.tree.get(conn_id)
        if entity.kind == "connection":
            self._open_connection(entity)  # type: ignore[arg-type]

    def _on_clear_recent(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle clear recent connections action."""
        if self._config_store is None:
            return
        ui = self._config_store.config.settings.ui
        ui.recent = []
        self._save_config()
        self._refresh_menus()
        self._show_toast(_("Recent connections cleared"))

    def _on_macro_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle macro execution action."""
        if self._config_store is None or param is None:
            return
        macro_id = param.get_string()
        self._execute_macro(macro_id)

    def _on_edit_macros_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Show the macro editor dialog."""
        if self._config_store is None:
            return
        show_macro_editor(
            self,
            self._config_store,
            self._config_store.config.macros,
            on_save=self._on_macros_saved,
        )

    def _on_macros_saved(self, macros: list[Macro]) -> None:
        """Handle macro editor save."""
        if self._config_store is None:
            return
        self._config_store.config.macros = macros
        self._save_config()
        self._refresh_menus()
        self._show_toast(_("Macros saved"))

    def _on_open_cluster_action(self, action: Gio.SimpleAction, param: GLib.Variant | None) -> None:
        """Handle open cluster action."""
        if self._config_store is None or param is None:
            return
        cluster_id = param.get_string()
        self._open_cluster(cluster_id)

    def _open_cluster(
        self,
        cluster_id: str,
        *,
        separate_windows: bool = False,
        only_ids: list[str] | None = None,
    ) -> None:
        """Open a cluster's members — in tabs, or one window each.

        Resolves saved *and* ephemeral ("Open in Cluster") clusters. By default
        opens every member (the "Open Cluster" action); *only_ids* restricts
        the launch to that subset.
        """
        if self._config_store is None:
            return

        # all_clusters includes ephemeral ("Open in Cluster") groups.
        cluster = None
        for c in self._config_store.all_clusters:
            if c.id == cluster_id:
                cluster = c
                break

        if cluster is None:
            self._show_error(_("Cluster not found: {}").format(cluster_id))
            return

        ids_to_open = list(only_ids) if only_ids is not None else list(cluster.members)
        if not ids_to_open:
            self._show_toast(_("Cluster has no members"))
            return

        # Get connection entities for each member. _open_connection() reports
        # whether the session actually started; a failed member no longer
        # disappears silently (its dead tab is closed), so the summary can be
        # honest about how many connections really opened.
        from pac_manager.core.model import Connection

        opened = 0
        failed = 0
        missing: list[str] = []
        opened_ids: list[str] = []
        for conn_id in ids_to_open:
            if conn_id not in self._config_store.tree:
                missing.append(conn_id)
                continue
            entity = self._config_store.tree.get(conn_id)
            if not isinstance(entity, Connection):
                missing.append(conn_id)
                continue
            started = False
            if separate_windows and not collect_all_ask_prompts(entity):
                # Members with pending ASK prompts stay on the tab path — the
                # prompt dialog is collected there, not per dedicated window.
                started = self._open_connection_in_new_window(entity, cluster_id=cluster.id)
            if not started:
                # Cluster open summarises member failures itself, so suppress
                # the per-member error dialog (announce_errors=False).
                started = self._open_connection(
                    entity, announce_errors=False, cluster_id=cluster.id
                )
            if started:
                opened += 1
                opened_ids.append(conn_id)
            else:
                failed += 1

        # Cluster defaults: a saved cluster opened with "Default Broadcast"
        # enabled starts broadcasting its running members right away (the
        # effective profile carries the flag; read the setting directly too
        # so the behaviour does not depend on any member record).
        if opened_ids and self._session_manager is not None:
            is_saved = any(saved.id == cluster.id for saved in self._config_store.config.clusters)
            if is_saved:
                default_broadcast = bool(
                    self._config_store.config.settings.cluster.default_broadcast
                )
                if not default_broadcast:
                    opened_connection_ids = set(opened_ids)
                    default_broadcast = any(
                        record.profile is not None and record.profile.broadcast
                        for record in self._session_manager.get_all_sessions()
                        if record.connection_id in opened_connection_ids
                    )
                if default_broadcast:
                    self._enable_broadcast_for(cluster)

        # "Send on Open" scripts go out when each member session first
        # produces output (see _on_cluster_connected).
        scripts = [s for s in cluster.scripts if s.send_on_open]
        if scripts and opened_ids:
            self._cluster_script_pending[cluster.id] = _PendingClusterScripts(
                scripts=scripts, conn_ids=set(opened_ids)
            )

        if missing or failed:
            self._show_error(
                _(
                    "Cluster '{name}' opened with {opened} connection(s); "
                    "{missing} member(s) not found, {failed} failed to start"
                ).format(name=cluster.name, opened=opened, missing=len(missing), failed=failed)
            )
        else:
            self._show_toast(
                _("Opened cluster '{name}' with {count} connections").format(
                    name=cluster.name, count=opened
                )
            )

    def _on_assign_cluster_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Handle assign cluster action for single connection."""
        if self._config_store is None:
            return
        # Param or selection: the action is also reachable via the context
        # menu / palette without a target value (GLib forbids activating a
        # parameterized action without one), so fall back to the selection.
        conn_id = param.get_string() if param else self._get_selected_entity_id()
        if not conn_id:
            return
        self._show_assign_cluster_dialog([conn_id])

    def _focused_session_connection_id(self) -> str | None:
        """The saved connection id behind the focused terminal's session.

        Returns None when there is no focused terminal, no session on it, or
        the session is ad-hoc (Quick Connect / local shell) — those have no
        saved connection for a cluster to reference.
        """
        tm = self._tab_manager
        if tm is None or self._session_manager is None or self._config_store is None:
            return None
        terminal = tm.get_focused_terminal()
        if terminal is None:
            return None
        for record in self._session_manager.get_all_sessions():
            if record.terminal_widget is terminal:
                conn = record.connection
                if conn is not None and conn.id in self._config_store.tree:
                    return conn.id
                return None
        return None

    def _on_assign_session_cluster_action(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Assign the focused terminal's open session (its connection) to a cluster."""
        if self._config_store is None:
            return
        conn_id = self._focused_session_connection_id()
        if not conn_id:
            self._show_toast(_("No saved connection for this session to assign"))
            return
        self._show_assign_cluster_dialog([conn_id])

    def _on_assign_cluster_multi_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Handle assign cluster action for multiple connections."""
        if self._config_store is None:
            return
        # Get the selected connections from the sidebar tree (the sidebar
        # wrapper has no selection API of its own).
        if self._sidebar is None or not hasattr(self._sidebar, "tree_view"):
            return
        selected_ids = self._sidebar.tree_view.get_selected_entity_ids()
        selected = [
            entity_id
            for entity_id in selected_ids
            if entity_id in self._config_store.tree
            and self._config_store.tree.get(entity_id).kind == "connection"
        ]
        if not selected:
            return
        self._show_assign_cluster_dialog(selected)

    def _keep_dialog_alive(self, dialog: Adw.Dialog) -> None:
        """Hold *dialog* against GC until it closes (see _transient_dialogs).

        Without an external reference, Python's cyclic GC can collect a
        dialog↔its-own-callbacks cycle while the dialog is still open and
        destroy the window underneath the user — the occasional "my dialog
        vanished" glitch.
        """
        self._transient_dialogs.add(dialog)

        def _forget(_closed: Adw.Dialog) -> None:
            self._transient_dialogs.discard(dialog)

        dialog.connect("closed", _forget)

    def _show_assign_cluster_dialog(self, conn_ids: list[str]) -> None:
        """Show dialog to assign connections to a cluster.

        The list covers every cluster this session can see: the saved
        clusters, the live ephemeral ("temporary") groups from
        ``all_clusters``, and a "New Temporary Cluster…" entry that creates
        a fresh ephemeral group holding exactly this selection. Assigning
        into a temporary group never touches the config file — the group is
        runtime-only and is forgotten when its last member session ends (or
        when PAC closes) — which makes this dialog a quick way to group
        terminals for one work session without opening the cluster editor.
        """
        if self._config_store is None:
            return
        config_store = self._config_store

        # Combo entries: (label, cluster). ``None`` is the create-new entry.
        # Saved clusters come first, then the live ephemeral groups (marked
        # so the two kinds stay distinguishable), then the new one.
        entries: list[tuple[str, Cluster | None]] = []
        ephemeral_ids = {c.id for c in config_store.ephemeral_clusters}
        for cluster in config_store.config.clusters:
            entries.append((cluster.name, cluster))
        for cluster in config_store.ephemeral_clusters:
            entries.append((_("{name} · temporary").format(name=cluster.name), cluster))
        entries.append((_("New Temporary Cluster…"), None))

        combo = Adw.ComboRow()
        combo.set_title(_("Cluster"))
        model = Gtk.StringList()
        for label, _cluster in entries:
            model.append(label)
        combo.set_model(model)
        combo.set_selected(0)

        # Name for a new temporary cluster; only visible while the
        # create-new entry is selected. Prefilled from the selection, like
        # the "Open in Cluster" dialog does.
        name_row = Adw.EntryRow()
        name_row.set_title(_("Name"))
        name_row.set_text(self._suggest_ephemeral_cluster_name(conn_ids))
        name_row.set_visible(entries[0][1] is None)

        def _sync_name_row(_combo: Adw.ComboRow, _param: object) -> None:
            idx = combo.get_selected()
            name_row.set_visible(0 <= idx < len(entries) and entries[idx][1] is None)

        combo.connect("notify::selected", _sync_name_row)

        # Use a custom dialog with the combo
        custom_dialog = Adw.Dialog()
        configure_dialog(custom_dialog, 400, 0)
        custom_dialog.set_title(_("Assign to Cluster"))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        content.append(Gtk.Label(label=_("Select a cluster:")))
        # ComboRow/EntryRow are list-box rows: they must live in a ListBox.
        combo_list = Gtk.ListBox()
        combo_list.set_selection_mode(Gtk.SelectionMode.NONE)
        combo_list.append(combo)
        combo_list.append(name_row)
        content.append(combo_list)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: custom_dialog.close())
        buttons.append(cancel_btn)

        assign_btn = Gtk.Button(label=_("Assign"))
        assign_btn.add_css_class("pac-primary")
        buttons.append(assign_btn)

        content.append(buttons)
        custom_dialog.set_child(content)

        def on_assign(_btn: Gtk.Button) -> None:
            selected_idx = combo.get_selected()
            if not 0 <= selected_idx < len(entries):
                return
            _label, cluster = entries[selected_idx]
            from pac_manager.core.model import Connection

            # Only saved connections can be members; drop anything else
            # (groups, stale ids) before touching any cluster.
            connections: list[Connection] = []
            for conn_id in conn_ids:
                if conn_id in config_store.tree:
                    entity = config_store.tree.get(conn_id)
                    if isinstance(entity, Connection):
                        connections.append(entity)
            member_ids = list(dict.fromkeys(conn.id for conn in connections))
            if not member_ids:
                custom_dialog.close()
                return

            if cluster is None:
                # New temporary cluster: runtime-only, never written to the
                # config file. The registry notification refreshes the
                # sidebar and the broadcast reconciliation.
                from pac_manager.core.model import Cluster, new_id

                name = name_row.get_text().strip() or self._suggest_ephemeral_cluster_name(conn_ids)
                cluster = Cluster(id=new_id(), name=name, members=list(member_ids))
                config_store.add_ephemeral_cluster(cluster)
            elif cluster.id in ephemeral_ids:
                # Join a live temporary group: membership lives on the
                # cluster only — no connection.cluster_ids write, no save.
                config_store.add_ephemeral_members(cluster.id, member_ids)
            else:
                with config_store.transaction():
                    for conn in connections:
                        # Membership is stored on both sides; keep any other
                        # clusters the connection already belongs to instead
                        # of replacing them with only this cluster.
                        new_ids = list(dict.fromkeys([*conn.cluster_ids, cluster.id]))
                        config_store.set_connection_clusters(conn.id, new_ids)
                self._save_config()

            # Running member sessions start mirroring right away (and join
            # an already-broadcasting group); the state-change callback
            # toasts and refreshes the member-tab badges.
            self._sync_broadcast_after_membership_gain([cluster.id])
            self._show_toast(
                _("Assigned {count} connection(s) to cluster '{name}'").format(
                    count=len(member_ids), name=cluster.name
                )
            )
            custom_dialog.close()

        assign_btn.connect("clicked", on_assign)
        self._keep_dialog_alive(custom_dialog)
        custom_dialog.present(self)

    def _on_open_in_cluster_action(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Open the selection in a temporary cluster (win.open-in-cluster)."""
        config_store = self._config_store
        if config_store is None:
            return
        conn_ids = config_store.tree.collect_connections(self._selected_entity_ids())
        if not conn_ids:
            self._show_toast(_("Select at least one connection"))
            return
        self._show_open_in_cluster_dialog(conn_ids)

    def _suggest_ephemeral_cluster_name(self, conn_ids: list[str]) -> str:
        """A sensible default name for an ephemeral cluster over *conn_ids*:
        the first member's name, plus "+N more" when several were selected."""
        from pac_manager.core.model import Connection

        names: list[str] = []
        if self._config_store is not None:
            for conn_id in conn_ids:
                entity = (
                    self._config_store.tree.get(conn_id)
                    if conn_id in self._config_store.tree
                    else None
                )
                if isinstance(entity, Connection) and entity.name:
                    names.append(entity.name)
        if not names:
            return _("New Cluster")
        if len(names) == 1:
            return names[0]
        return _("{first} +{count} more").format(first=names[0], count=len(names) - 1)

    def _show_open_in_cluster_dialog(self, conn_ids: list[str]) -> None:
        """Name a temporary cluster for the selection, then open it.

        The cluster is *ephemeral*: it lives in memory only (never written to
        the config file), groups exactly the selection, appears in the Clusters
        tab and in PCC while its sessions are open (broadcast included), and
        disappears once the last member session closes. Assigning connections
        to a cluster — saved, or a new/joined temporary one — is the separate
        "Assign to Cluster" dialog (which does not open anything).
        """
        config_store = self._config_store
        if config_store is None:
            return

        default_name = self._suggest_ephemeral_cluster_name(conn_ids)

        dialog = Adw.Dialog()
        configure_dialog(dialog, 420, 0)
        dialog.set_title(_("Open in Cluster"))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        summary = Gtk.Label(
            label=_(
                "{count} connection(s) will open in a temporary cluster. "
                "Temporary clusters exist only while their sessions are open "
                "and are never saved to the configuration."
            ).format(count=len(conn_ids))
        )
        summary.set_wrap(True)
        summary.set_xalign(0.0)
        content.append(summary)

        # EntryRow is a list-box row: it must live in a ListBox.
        rows = Gtk.ListBox()
        rows.set_selection_mode(Gtk.SelectionMode.NONE)
        name_row = Adw.EntryRow()
        name_row.set_title(_("Name"))
        name_row.set_text(default_name)
        rows.append(name_row)
        content.append(rows)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)
        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", lambda _: dialog.close())
        buttons.append(cancel_btn)
        open_btn = Gtk.Button(label=_("Open"))
        open_btn.add_css_class("pac-primary")
        buttons.append(open_btn)
        content.append(buttons)
        dialog.set_child(content)

        def on_open(_btn: Gtk.Button) -> None:
            from pac_manager.core.model import Cluster, new_id

            name = name_row.get_text().strip() or default_name
            cluster = Cluster(id=new_id(), name=name, members=list(conn_ids))
            # Registers the cluster and notifies every window's sidebar;
            # nothing is written to the config file.
            config_store.add_ephemeral_cluster(cluster)
            dialog.close()
            # The ephemeral cluster's members ARE the selection, so opening it
            # opens exactly what the user picked — no old members to drag in.
            self._open_cluster(cluster.id)
            # A temporary group exists to be typed into once and mirrored to
            # every member: it is born broadcasting. The coordinator's
            # state-change callback toasts and refreshes the tab badges.
            self._enable_broadcast_for(cluster)

        open_btn.connect("clicked", on_open)
        self._keep_dialog_alive(dialog)
        dialog.present(self)

    def _on_edit_clusters_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Show the cluster editor dialog."""
        if self._config_store is None:
            return

        # Get all connection entities for member selection
        connections = []
        for entity in self._config_store.tree.entities.values():
            if entity.kind == "connection":
                connections.append(entity)

        show_cluster_editor(
            self,
            self._config_store,
            self._config_store.config.clusters,
            connections,
            on_save=self._on_clusters_saved,
        )

    def _on_clusters_saved(self, clusters: list[Cluster]) -> None:
        """Handle cluster editor save."""
        if self._config_store is None:
            return
        previous_members = {
            cluster.id: set(cluster.members) for cluster in self._config_store.config.clusters
        }
        gained_ids = [
            cluster.id
            for cluster in clusters
            if set(cluster.members) - previous_members.get(cluster.id, set())
        ]
        with self._config_store.transaction():
            self._config_store.replace_clusters(clusters)
        self._save_config()
        self._refresh_menus()
        self._sync_broadcast_after_membership_gain(gained_ids)
        self._show_toast(_("Clusters saved"))

    def _on_toggle_broadcast_action(
        self, action: Gio.SimpleAction, param: GLib.Variant | None
    ) -> None:
        """Toggle broadcast for the cluster associated with the focused tab."""
        if self._session_manager is None:
            return

        # Get the focused session
        terminal = self._tab_manager.get_focused_terminal() if self._tab_manager else None
        if terminal is None:
            self._show_toast(_("No terminal focused"))
            return

        # Find the session record for this terminal
        session_record = self._find_session_for_terminal(terminal)
        if session_record is None:
            self._show_toast(_("No active session for focused terminal"))
            return

        # Get the connection and its clusters (saved + ephemeral)
        connection = session_record.connection
        if self._config_store is None:
            return

        coordinator = self._session_manager.cluster_coordinator
        # Prefer the broadcast this session is actually in (so toggling off
        # stops the right cluster), then the saved cluster its tab was opened
        # through, before falling back to the first membership.
        cluster_id: str | None = coordinator.get_cluster_for_session(
            getattr(session_record, "session_id", "")
        )
        if cluster_id is None:
            profile = getattr(session_record, "profile", None)
            profile_cluster_id = profile.cluster_id if profile is not None else None
            if profile_cluster_id is not None and any(
                c.id == profile_cluster_id for c in self._config_store.all_clusters
            ):
                cluster_id = profile_cluster_id
        if cluster_id is None:
            cluster_ids = self._config_store.cluster_ids_for(connection)
            if not cluster_ids:
                self._show_toast(_("Connection is not part of any cluster"))
                return
            cluster_id = cluster_ids[0]

        # Find the cluster (saved or ephemeral)
        cluster = None
        for c in self._config_store.all_clusters:
            if c.id == cluster_id:
                cluster = c
                break

        if cluster is None:
            self._show_error(_("Cluster not found: {}").format(cluster_id))
            return

        self._toggle_broadcast_for_cluster(cluster)

    def _find_session_for_terminal(self, terminal: Any) -> Any | None:
        """Find the session record associated with a terminal widget."""
        if self._session_manager is None:
            return None
        for record in self._session_manager.get_all_sessions():
            if record.terminal_widget == terminal:
                return record
        return None

    def _update_broadcast_badges(self) -> None:
        """Refresh the broadcast indicator and cluster name on every tab.

        A tab can host several sessions (split panes); it shows the indicator
        when ANY of them broadcasts. Tabs whose session ended are not touched
        here — ``_on_session_ended`` clears their badge.
        """
        if self._session_manager is None or self._tab_manager is None:
            return

        coordinator = self._session_manager.cluster_coordinator

        broadcasting: dict[Any, bool] = {}
        page_records: dict[Any, list[SessionRecord]] = {}
        for record in self._session_manager.get_all_sessions():
            if record.tab_page is None:
                continue
            page_records.setdefault(record.tab_page, []).append(record)
            is_broadcasting = coordinator.is_session_broadcasting(record.session_id)
            broadcasting[record.tab_page] = broadcasting.get(record.tab_page, False) or (
                is_broadcasting
            )
        for page, is_broadcasting in broadcasting.items():
            self._set_tab_broadcast_badge(page, is_broadcasting)
            self._set_tab_cluster_title(page, self._cluster_name_for_records(page_records[page]))

    def _cluster_name_for_records(self, records: list[SessionRecord]) -> str | None:
        """Return the cluster name for *records* if any is in an active or opened cluster."""
        if self._config_store is None or self._session_manager is None:
            return None
        coordinator = self._session_manager.cluster_coordinator
        cluster_id: str | None = None
        for record in records:
            cluster_id = coordinator.get_cluster_for_session(record.session_id)
            if cluster_id is not None:
                break
        if cluster_id is None:
            for record in records:
                cluster_id = self._cluster_id_for_record(record)
                if cluster_id is not None:
                    break
        if cluster_id is None:
            return None
        for cluster in self._config_store.all_clusters:
            if cluster.id == cluster_id:
                return cluster.name or None
        return None

    def _set_tab_cluster_title(self, tab_page: Any, cluster_name: str | None) -> None:
        """Include or clear *cluster_name* in *tab_page*'s title."""
        if tab_page is None:
            return
        get_title = getattr(tab_page, "get_title", None)
        set_title = getattr(tab_page, "set_title", None)
        if get_title is None or set_title is None:
            return
        base_title = getattr(tab_page, "_pac_base_title", None)
        if base_title is None:
            base_title = get_title() or ""
            setattr(tab_page, "_pac_base_title", base_title)  # noqa: B010
        target_title = f"{base_title} [{cluster_name}]" if cluster_name else base_title
        if get_title() != target_title:
            set_title(target_title)

    def _set_tab_broadcast_badge(self, tab_page: Any, is_broadcasting: bool) -> None:
        """Show or clear the broadcast indicator on a member tab.

        The icon goes into AdwTabPage's indicator slot, which libadwaita
        renders at the start of the tab; the "Show Badge on Tabs" preference
        (Clusters page) gates it. Test stub pages lack the indicator API —
        real ``AdwTabPage``s always have it.
        """
        if tab_page is None:
            return
        setter = getattr(tab_page, "set_indicator_icon", None)
        if setter is None:
            return
        if is_broadcasting and self._badge_preference_enabled():
            setter(Gio.ThemedIcon.new(_BROADCAST_BADGE_ICON))
        else:
            setter(None)

    def _badge_preference_enabled(self) -> bool:
        """Whether the "Show Badge on Tabs" preference is on."""
        if self._config_store is None:
            return True
        return bool(self._config_store.config.settings.cluster.show_badge_on_tabs)

    def _execute_macro(self, macro_id: str) -> None:
        """Execute a macro on the focused terminal."""
        if self._config_store is None:
            return

        # Find the macro
        macro = None
        for m in self._config_store.config.macros:
            if m.id == macro_id:
                macro = m
                break

        if macro is None:
            self._show_error(_("Macro not found: {}").format(macro_id))
            return

        # Get focused terminal
        terminal = self._tab_manager.get_focused_terminal() if self._tab_manager else None
        if terminal is None:
            self._show_toast(_("No terminal focused to run macro"))
            return

        # Expand variables in the macro command
        from pac_manager.core.variables import ExpansionContext, expand

        # Build expansion context similar to session connection
        variables: dict[str, str] = {}
        globals_dict: dict[str, str] = {}
        if self._config_store:
            for var in self._config_store.config.global_variables:
                globals_dict[var.name] = var.value

        environ = dict(os.environ)
        literals = {
            "UUID": "",
            "TITLE": _("Macro"),
            "HOST": "",
            "USER": "",
            "TYPE": "macro",
        }

        ctx = ExpansionContext(
            variables=variables,
            globals=globals_dict,
            environ=environ,
            literals=literals,
            interactive=True,
            cmd_runner=None,
        )

        expanded_command = expand(macro.command, ctx)

        # Show confirmation dialog if required
        if macro.confirm:
            self._confirm_macro_execution(macro, expanded_command, terminal)
        else:
            self._send_macro_to_terminal(terminal, expanded_command)

    def _confirm_macro_execution(self, macro: Macro, expanded_command: str, terminal: Any) -> None:
        """Show confirmation dialog before executing macro."""
        dialog = alert_dialog(
            _("Run Macro"),
            _(
                "Are you sure you want to run macro '{name}'?\n\nExpanded command:\n{command}"
            ).format(name=macro.name, command=expanded_command),
            [("cancel", _("Cancel")), ("run", _("Run"))],
            suggested_response="run",
            close_response="cancel",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "run":
                self._send_macro_to_terminal(terminal, expanded_command)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _send_macro_to_terminal(self, terminal: Any, command: str) -> None:
        """Send the expanded macro command to the terminal."""
        if terminal:
            # Ensure command ends with newline
            if not command.endswith("\n"):
                command += "\n"
            # VTE 0.84's feed_child takes a single argument (the old
            # (data, length) signature was removed); bytes marshal fine.
            terminal.get_terminal().feed_child(command.encode("utf-8"))
            self._show_toast(_("Macro executed: {}").format(command.strip()))

    def _on_quick_connect_result(self, result: dict[str, Any] | None) -> None:
        """Handle quick connect dialog result."""
        if result is None:
            return

        # Build connection dict from result
        from pac_manager.core.model import ConnectionType

        conn_type = ConnectionType(result["type"])
        conn_dict: dict[str, Any] = {
            "type": conn_type,
            "host": result.get("host"),
            "port": result.get("port"),
            "user": result.get("user"),
        }

        # Add auth method for SSH/Local/Telnet/MOSH
        if "auth_method" in result:
            from pac_manager.core.model import AuthMethod

            conn_dict["auth"] = {"method": AuthMethod(result["auth_method"])}

        # Add key file for key auth
        if "key_file" in result:
            conn_dict.setdefault("auth", {})["key_file"] = result["key_file"]

        # Add password for RDP/VNC
        if "password" in result:
            conn_dict.setdefault("auth", {})["password"] = result["password"]

        # Add command for custom command
        if "command" in result:
            conn_dict["command"] = result["command"]

        # If save is checked, add to config
        if result.get("save") and self._config_store:
            import uuid

            from pac_manager.core.model import AuthMethod, AuthSettings, Connection

            conn_id = uuid.uuid4().hex
            host = result.get("host")
            user = result.get("user")
            if user and host:
                name = result.get("name") or f"{user}@{host}".strip("@")
            else:
                name = host or "Unknown"

            # Build auth settings
            auth_dict = conn_dict.get("auth")
            auth_settings = AuthSettings(
                method=AuthMethod(auth_dict.get("method", "ask")) if auth_dict else AuthMethod.ASK,
                key_file=auth_dict.get("key_file") if auth_dict else None,
                key_passphrase_secret=bool(auth_dict.get("key_file")) if auth_dict else False,
                password_secret=bool(auth_dict.get("password")) if auth_dict else False,
            )

            connection = Connection(
                id=conn_id,
                name=name,
                type=conn_type,
                host=result.get("host"),
                port=result.get("port"),
                user=result.get("user"),
                auth=auth_settings,
            )
            with self._config_store.transaction():
                self._config_store.add_connection(connection)

        # Open the connection
        self._open_connection_dict(conn_dict)

    def _open_connection_dict(self, conn_dict: dict[str, Any]) -> None:
        """Open a connection from a dictionary (used by quick connect)."""
        if not self._tab_manager or not self._session_manager:
            return

        from pac_manager.core.model import AuthMethod, AuthSettings, Connection, ConnectionType

        conn_type = ConnectionType(conn_dict["type"])
        host = conn_dict.get("host")
        port = conn_dict.get("port")
        user = conn_dict.get("user")
        auth = conn_dict.get("auth", {})
        conn_dict.get("command")

        # Create a connection object
        import uuid

        conn_id = uuid.uuid4().hex

        # Build auth settings
        auth_settings = AuthSettings(
            method=AuthMethod(auth.get("method", "ask")) if auth else AuthMethod.ASK,
            key_file=auth.get("key_file") if auth else None,
            key_passphrase_secret=bool(auth.get("key_file")) if auth else False,
            password_secret=bool(auth.get("password")) if auth else False,
        )

        connection = Connection(
            id=conn_id,
            name=f"{user}@{host}" if user and host else (host or "Unknown"),
            type=conn_type,
            host=host,
            port=port,
            user=user,
            auth=auth_settings,
        )

        # Collect ASK prompts
        ask_prompts = collect_all_ask_prompts(connection)
        if ask_prompts:
            # Show ASK dialog and proceed with connection on submit
            def on_submit(values: dict[str, str]) -> None:
                self._open_connection_dict_impl(connection, ask_values=values)

            def on_cancel() -> None:
                self._show_toast(_("Connection cancelled"))

            show_ask_dialog(self, ask_prompts, on_submit=on_submit, on_cancel=on_cancel)
            return

        self._open_connection_dict_impl(connection)

    def _open_connection_dict_impl(
        self, connection: Connection, ask_values: dict[str, str] | None = None
    ) -> None:
        """Open a connection from a dictionary (internal implementation)."""
        if not self._tab_manager or not self._session_manager:
            return

        # Add to recent connections
        self._add_to_recent(connection.id)

        # Create a new tab with a terminal
        page = self._tab_manager.new_connection_tab(
            connection.name, connection.host or "", connection.user
        )
        self._set_tab_loading(page, True)

        # Get the terminal widget for this tab
        controller = self._tab_manager.get_pane_controller(page)
        if not controller or not controller.focused_leaf:
            self._set_tab_loading(page, False)
            return

        terminal_widget = controller.focused_leaf.terminal

        # Open the session with ASK values
        record = self._session_manager.open_connection(
            connection,
            terminal_widget=terminal_widget,
            tab_page=page,
            config_store=self._config_store,
            ask_values=ask_values,
        )

        if not record:
            self._set_tab_loading(page, False, terminal_widget)
            self._tab_manager._tab_view.close_page(page)
            return

        # Store the session record in the tab page
        # PyGObject forbids set_data/get_data on widgets; keep the tab→record
        # link as a plain attribute instead.
        # PyGObject forbids set_data on widgets; mypy cannot declare
        # attributes on GI widget types, hence setattr (B010 accepted).
        setattr(page, "_pac_session_record", record)  # noqa: B010

    def _close_other_tabs(self) -> None:
        """Close all tabs except the current one."""
        if self._tab_manager:
            page = self._tab_manager._tab_view.get_selected_page()
            if page:
                self._tab_manager.close_other_tabs(page)

    def _close_tabs_right(self) -> None:
        """Close all tabs to the right of the current one."""
        if self._tab_manager:
            page = self._tab_manager._tab_view.get_selected_page()
            if page:
                self._tab_manager.close_tabs_right(page)

    def _move_tab_to_new_window(self) -> None:
        """Move the current tab to a new window.

        A detached window already is its own window: the terminal/tab menus
        hide the item there, and this guard keeps palette/accelerator
        activation from creating a second detached window around the same tab.
        """
        if self._is_detached:
            return
        if self._tab_manager:
            page = self._tab_manager._tab_view.get_selected_page()
            if page:
                self._tab_manager.move_to_new_window(page)

    @property
    def is_primary_window(self) -> bool:
        """True for the main window — not a secondary or detached one.

        Detached/secondary windows use this to offer "Move to Main PAC
        Window" (and to hide it in the main window itself, where it would be
        a no-op).
        """
        return not self._is_secondary and not self._is_detached

    @property
    def can_gather_windows(self) -> bool:
        """True when an exploded-window group exists to gather.

        "Gather Windows into Tabs" is hidden when there is nothing to gather
        (e.g. a detached window created by "Move to New Window" — it is not
        part of an explode group).
        """
        return self._explode_group() is not None

    def _find_primary_window(self) -> PacManagerWindow | None:
        """The main (primary) window, if it is open and is not this one.

        The primary window is the non-secondary, non-detached one — the first
        window the application opened. Detached/secondary windows move their
        tabs back here.
        """
        application = self.get_application()
        if application is None:
            return None
        for window in application.get_windows():
            if window is self or not isinstance(window, PacManagerWindow):
                continue
            if not _is_live_window(window):
                continue
            if not window._is_secondary and not window._is_detached:
                return window
        return None

    def _move_tab_to_main_window(self) -> None:
        """Move the current tab back into the main (primary) window.

        The inverse of "Move to New Window": the tab — and its live session,
        which the shared manager keeps running — transfers to the primary
        window, and a detached window that just lost its last tab closes
        itself. Only offered outside the main window (the menu hides it
        there); the guards below cover palette/accelerator activation.
        """
        if not self._tab_manager:
            return
        if self.is_primary_window:
            self._show_toast(_("This tab is already in the main window"))
            return
        page = self._tab_manager._tab_view.get_selected_page()
        if page is None:
            return
        main = self._find_primary_window()
        main_manager = getattr(main, "_tab_manager", None) if main is not None else None
        if main_manager is None:
            self._show_toast(_("No main window is open"))
            return
        self._tab_manager.transfer_page_to(page, main_manager)
        main.present()  # type: ignore[union-attr]
        # A detached window that just lost its last tab closes itself.
        if self._is_detached and self.tab_view is not None and self.tab_view.get_n_pages() == 0:
            GLib.idle_add(self._maybe_close_detached_window)

    # -- Explode / gather windows (P2-12) -------------------------------------

    def _on_explode_tabs(
        self, _action: Gio.SimpleAction | None = None, _param: GLib.Variant | None = None
    ) -> None:
        """Handle ``win.explode-tabs`` (View menu, tab menu, palette)."""
        self._explode_tabs()

    def _on_gather_windows(
        self, _action: Gio.SimpleAction | None = None, _param: GLib.Variant | None = None
    ) -> None:
        """Handle ``win.gather-windows`` (View menu, tab menu, palette)."""
        self._gather_windows()

    def _aux_window(self) -> PacManagerWindow | None:
        """Create a secondary window of this application, or None."""
        application = self.get_application()
        create_window = getattr(application, "create_window", None)
        if callable(create_window):
            try:
                window = create_window()
                if isinstance(window, PacManagerWindow):
                    return window
                log.warning("create_window() returned %r; building our own", type(window))
            except Exception:
                log.exception("create_window() failed; falling back to direct construction")
        try:
            return PacManagerWindow(
                application=application,
                config_store=self._config_store,
                accelerator_overrides=self._accel_overrides,
                is_secondary=True,
            )
        except Exception:
            log.exception("could not create an auxiliary window")
            return None

    def _live_session_pages(self) -> list[Any]:
        """Tabs of this window that host at least one live session, in order.

        Only these are worth exploding: a disconnected or placeholder tab has
        no session to preserve, so it stays behind in the origin window.
        """
        manager = self._tab_manager
        if manager is None or self._session_manager is None:
            return []
        view = manager._tab_view
        sessions = self._session_manager.get_all_sessions()
        pages: list[Any] = []
        for index in range(view.get_n_pages()):
            page = view.get_nth_page(index)
            if page is None:
                continue
            if any(record.tab_page is page for record in sessions):
                pages.append(page)
        return pages

    def _explode_tabs(self) -> None:
        """Move every tab with a live session into an equal-sized window.

        The sessions are *not* restarted: ``Adw.TabView.transfer_page`` reuses
        the page and its whole widget tree, and the session registry is
        application-level, so the backend process, scrollback and shell state
        all survive the move (P2-12).
        """
        # A detached window already is a set of popped-out windows; exploding
        # it again would just shuffle the same tabs into another detached
        # window. The tab menu hides the item; guard palette activation too.
        if self._is_detached:
            return
        pages = self._live_session_pages()
        if not pages:
            self._show_toast(_("No active sessions to explode into windows"))
            return

        area = window_layout.monitor_area_for(self)
        grid = window_layout.compute_grid(len(pages), area[2], area[3])

        # Create every window before moving anything: a half-finished explode
        # would scatter tabs over an unpredictable set of windows.
        windows: list[PacManagerWindow] = []
        for _index in range(len(pages)):
            window = self._aux_window()
            if window is None:
                break
            windows.append(window)
        if len(windows) != len(pages):
            for window in windows:
                with contextlib.suppress(Exception):
                    window.destroy()
            self._show_toast(_("Could not open a window for every session"))
            return

        manager = self._tab_manager
        if manager is None:  # pragma: no cover — guarded by _live_session_pages
            for window in windows:
                with contextlib.suppress(Exception):
                    window.destroy()
            return

        group_id = uuid.uuid4().hex[:8]
        for index, (page, window) in enumerate(zip(pages, windows, strict=True)):
            manager.transfer_page_to(page, window._tab_manager)
            window._explode_origin_window = self
            window._explode_origin_group = group_id
            window._explode_origin_order = index
            window.set_detached_layout()
            cell = grid.cell(index)
            window.set_default_size(cell.width, cell.height)
            window.present()

            # Exact placement is X11-only; on Wayland the compositor decides
            # where a new window lands (the size still applies). Deferred to
            # an idle so the surface exists, and never allowed to repeat.
            def _place(
                target: PacManagerWindow,
                cx: int,
                cy: int,
                cw: int,
                ch: int,
            ) -> bool:
                window_layout.position_window_x11(target, cx, cy, cw, ch)
                return False

            GLib.idle_add(
                _place,
                window,
                area[0] + cell.x,
                area[1] + cell.y,
                cell.width,
                cell.height,
            )

        self._exploded_windows = windows
        self._explode_group_id = group_id
        # A page transfer emits no page-count signal, so refresh the
        # no-tabs overlay and the detached tab-bar rule by hand.
        self._refresh_content_empty_state()
        if len(pages) == 1:
            self._show_toast(_("Session exploded into its own window"))
        else:
            self._show_toast(
                _("{count} sessions exploded into their own windows").format(count=len(pages))
            )

    def _explode_group(self) -> str | None:
        """The id of the explode group this window belongs to, if any.

        Invoked from a window that is neither the origin nor a detached
        member, the group is taken from any window of the application that
        tracks one — "gather" should work from wherever the user is.
        """
        if self._explode_group_id:
            return self._explode_group_id
        if self._explode_origin_group:
            return self._explode_origin_group
        application = self.get_application()
        if application is None:
            return None
        for window in application.get_windows():
            if not isinstance(window, PacManagerWindow):
                continue
            group = getattr(window, "_explode_group_id", None) or getattr(
                window, "_explode_origin_group", None
            )
            if group:
                return str(group)
        return None

    def _explode_sources(
        self, group: str | None, owner: PacManagerWindow | None = None
    ) -> list[PacManagerWindow]:
        """Live detached windows of *group*, in explode order.

        The origin's own list is the primary source — it is authoritative and
        works even when the application does not track its windows (a window
        created before ``GApplication`` startup is not in ``get_windows()``).
        The application's window list is only the fallback, for the case where
        the origin is gone and this window is not it.
        """
        if group is None:
            return []
        candidates: list[Any] = list(getattr(owner, "_exploded_windows", None) or [])
        if not candidates:
            application = self.get_application()
            if application is not None:
                candidates = [
                    window
                    for window in application.get_windows()
                    if isinstance(window, PacManagerWindow)
                ]
        sources = [
            window
            for window in candidates
            if isinstance(window, PacManagerWindow)
            and getattr(window, "_is_detached", False)
            and getattr(window, "_explode_origin_group", None) == group
            and _is_live_window(window)
        ]
        sources.sort(key=lambda window: int(getattr(window, "_explode_origin_order", 0)))
        return sources

    def _explode_origin(self, group: str | None) -> PacManagerWindow | None:
        """The window tracking *group*, or the recorded origin if still alive."""
        if group is None:
            return None
        if self._explode_group_id == group and _is_live_window(self):
            return self
        application = self.get_application()
        if application is not None:
            for window in application.get_windows():
                if (
                    isinstance(window, PacManagerWindow)
                    and getattr(window, "_explode_group_id", None) == group
                    and _is_live_window(window)
                ):
                    return window
        origin = self._explode_origin_window
        if (
            isinstance(origin, PacManagerWindow)
            and getattr(origin, "_tab_manager", None) is not None
            and not getattr(origin, "_closing", False)
        ):
            return origin
        return None

    def _gather_destination(self, origin: PacManagerWindow | None) -> PacManagerWindow | None:
        """Where gathered tabs land: the origin, else an active normal window.

        Never a detached window (P2-12): gathering into one of the windows
        being gathered would just move the problem.
        """
        if (
            origin is not None
            and _is_live_window(origin)
            and not getattr(origin, "_is_detached", False)
        ):
            return origin

        application = self.get_application()
        if application is None:
            return None
        candidates = [
            window
            for window in application.get_windows()
            if isinstance(window, PacManagerWindow)
            and not getattr(window, "_is_detached", False)
            and _is_live_window(window)
        ]
        # This window is a valid destination even when the application does
        # not list it (windows created before GApplication startup are not).
        if (
            _is_live_window(self)
            and not self._is_detached
            and not any(window is self for window in candidates)
        ):
            candidates.append(self)
        active = application.get_active_window()
        if isinstance(active, PacManagerWindow) and any(window is active for window in candidates):
            return active
        candidates = [
            window for window in candidates if window is not self or not self._is_detached
        ]
        return candidates[0] if candidates else None

    def _gather_windows(self) -> None:
        """Move the exploded windows' tabs back and close those windows.

        The exact reverse of :meth:`_explode_tabs`: sources are processed in
        explode order and their pages transferred back in order, so the
        resulting tab sequence is the one the user started with. Anything that
        does not check out aborts the whole operation without closing a
        source window (P2-12).
        """
        group = self._explode_group()
        origin = self._explode_origin(group)
        sources = self._explode_sources(group, origin)
        if not sources:
            self._show_toast(_("No exploded windows to gather"))
            return

        destination = self._gather_destination(origin)
        if destination is None:
            self._show_toast(_("No window available to gather the tabs into"))
            return

        # Collision safety: validate every source before moving a single tab.
        for window in sources:
            manager = getattr(window, "_tab_manager", None)
            if manager is None or manager._tab_view is None:
                self._show_toast(_("Could not gather the windows"))
                return

        destination_manager = destination._tab_manager
        moved = 0
        try:
            for window in sources:
                source_manager = window._tab_manager
                view = source_manager._tab_view
                for index in range(view.get_n_pages()):
                    page = view.get_nth_page(index)
                    if page is None:
                        continue
                    source_manager.transfer_page_to(page, destination_manager)
                    moved += 1
        except Exception:
            log.exception("gather failed; leaving every window untouched")
            self._show_toast(_("Could not gather the windows"))
            return

        for window in sources:
            window._explode_origin_window = None
            window._explode_origin_group = None
            window._explode_origin_order = 0
            window._close_detached_window()
        # Forget the group: the tabs are back where they belong.
        if origin is not None:
            origin._exploded_windows = []
            origin._explode_group_id = None
        self._explode_group_id = None
        self._explode_origin_group = None
        self._explode_origin_window = None

        destination._refresh_content_empty_state()
        destination.present()
        if moved == 1:
            self._show_toast(_("Gathered 1 tab"))
        else:
            self._show_toast(_("Gathered {count} tabs").format(count=moved))

    def _close_detached_window(self) -> None:
        """Close a detached window silently — no session, config or geometry save."""
        self._closing = True
        self._release_shared_resources()
        with contextlib.suppress(Exception):
            self.destroy()

    def set_detached_layout(self, detached: bool = True) -> None:
        """Switch between a normal window and an exploded-session window.

        A detached window is transient: no sidebar, no menu bar, faded chrome
        and — critically — *no persistence*. It must never write
        ``session.json``, the saved window geometry, or the config-conflict
        state, because the layout it shows belongs to the window it was
        exploded from (P2-12).
        """
        if detached == self._is_detached:
            return
        self._is_detached = detached
        if detached:
            self._pre_detach_sidebar_visible = bool(self.split_view.get_show_sidebar())
            # Hiding the sidebar programmatically must not be mistaken for the
            # user toggling it, which would persist the wrong UI state.
            self._suppress_sidebar_persist = True
            self.split_view.set_show_sidebar(False)
            self._suppress_sidebar_persist = False
            menubar = getattr(self, "menubar", None)
            if menubar is not None:
                menubar.set_visible(False)
            self.add_css_class("pac-detached")
            # Stop polling for external config changes: a detached window is
            # transient and must never raise a conflict dialog.
            if self._conflict_check_id is not None:
                GLib.source_remove(self._conflict_check_id)
                self._conflict_check_id = None
        else:
            self.remove_css_class("pac-detached")
            menubar = getattr(self, "menubar", None)
            if menubar is not None:
                menubar.set_visible(True)
            self._suppress_sidebar_persist = True
            self.split_view.set_show_sidebar(self._pre_detach_sidebar_visible)
            self._suppress_sidebar_persist = False
        self._update_tab_bar_visibility()

    def _update_tab_bar_visibility(self) -> None:
        """Hide the tab bar of a detached window that holds a single tab."""
        tab_bar = getattr(self, "tab_bar", None)
        tab_view = getattr(self, "tab_view", None)
        if tab_bar is None or tab_view is None:
            return
        if self._is_detached:
            tab_bar.set_visible(tab_view.get_n_pages() > 1)
        else:
            tab_bar.set_visible(tab_view.get_n_pages() >= 1)

    def _rename_tab(self) -> None:
        """Rename the current tab."""
        if not self._tab_manager:
            return
        page = self._tab_manager._tab_view.get_selected_page()
        if not page:
            return

        base_title = getattr(page, "_pac_base_title", None) or page.get_title()
        dialog = EntryDialog.new(
            self,
            _("Rename Tab"),
            _("Enter a new name for the tab:"),
            base_title,
            default_response="ok",
            close_response="cancel",
        )

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                new_title = dialog.get_text().strip()
                if new_title:
                    setattr(page, "_pac_base_title", new_title)  # noqa: B010
                    self._tab_manager.rename_tab(page, new_title)
                    self._update_broadcast_badges()

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _setup_menus(self) -> None:
        """Build and attach the standard menu bar.

        The app has one menu: the traditional menubar packed into the header
        (File, Edit, View, Connection, Terminal, Tools, Help). There is no
        separate hamburger button; its commands (including Recent,
        Preferences, dynamic Macros/Clusters) live in these menus.
        """
        recent = self._get_recent_connections()
        macros = (
            [(m.id, m.name) for m in self._config_store.config.macros] if self._config_store else []
        )
        clusters = (
            [(c.id, c.name) for c in self._config_store.config.clusters]
            if self._config_store
            else []
        )

        menubar_model = menus.build_menubar_model(recent=recent, macros=macros, clusters=clusters)
        self.menubar = Gtk.PopoverMenuBar.new_from_model(menubar_model)
        self.header_bar.pack_start(self.menubar)
        self.menubar.set_hexpand(True)

        # Also set as application menubar for traditional menubar support
        application = self.get_application()
        if hasattr(application, "set_menubar"):
            application.set_menubar(menubar_model)

    def _get_recent_connections(self) -> list[tuple[str, str]]:
        """Get recent connections as list of (id, name) tuples."""
        if self._config_store is None:
            return []
        recent_ids = self._config_store.config.settings.ui.recent
        recent = []
        for conn_id in recent_ids:
            if conn_id not in self._config_store.tree:
                continue
            entity = self._config_store.tree.get(conn_id)
            if entity.kind == "connection":
                recent.append((conn_id, entity.name))
        return recent

    def _add_to_recent(self, conn_id: str) -> None:
        """Add a saved connection to the recent list (max 10, deduplicated)."""
        if self._config_store is None:
            return
        # Ad-hoc sessions (quick connect without saving, local shells) have no
        # persisted entity and must not pollute the recent list.
        if conn_id not in self._config_store.tree:
            return
        ui = self._config_store.config.settings.ui
        recent = list(ui.recent)
        # Remove if already exists
        if conn_id in recent:
            recent.remove(conn_id)
        # Add to front
        recent.insert(0, conn_id)
        # Limit to 10
        ui.recent = recent[:10]
        self._save_config()
        # Rebuild menus to reflect changes
        self._refresh_menus()

    def _refresh_menus(self) -> None:
        """Rebuild and reattach menu models to reflect recent changes."""
        if self._config_store is None:
            return
        recent = self._get_recent_connections()
        macros = [(m.id, m.name) for m in self._config_store.config.macros]
        clusters = [(c.id, c.name) for c in self._config_store.config.clusters]
        menubar_model = menus.build_menubar_model(recent=recent, macros=macros, clusters=clusters)
        # Update the visible menubar (dynamic Recent, Macros and Clusters).
        if hasattr(self, "menubar"):
            self.menubar.set_menu_model(menubar_model)
        app = self.get_application()
        if app:
            app.set_menubar(menubar_model)

    def _load_ui_state(self) -> None:
        """Load sidebar width and visibility from config store."""
        if self._config_store is None:
            return
        ui = self._config_store.config.settings.ui
        window = ui.window
        self._sidebar_width = max(MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, window.sidebar_width))
        self._sidebar_visible = window.sidebar_visible
        self._sidebar_position = SidebarPosition(window.sidebar_position)
        # The app action defaults to true; sync it with the restored state
        # (e.g. sidebar_visible: false) so the very first F9 shows it.
        self._sync_sidebar_action_state(self._sidebar_visible)

    def _sidebar_pack_type(self, position: SidebarPosition | None = None) -> Gtk.PackType:
        """Map the configured sidebar side onto ``Adw.OverlaySplitView``."""
        pos = self._sidebar_position if position is None else position
        if pos == SidebarPosition.RIGHT:
            return Gtk.PackType.END
        return Gtk.PackType.START

    def _apply_sidebar_position(self, position: SidebarPosition) -> None:
        """Place the sidebar (and its resize grip) on the requested side.

        ``Adw.OverlaySplitView`` supports ``sidebar-position`` since
        libadwaita 1.4.  The hand-built resize grip lives inside the sidebar
        host, so it has to move to the content-facing edge of the sidebar:
        right edge for a left sidebar, left edge for a right sidebar.
        """
        position = SidebarPosition(position)
        self._sidebar_position = position
        if hasattr(self, "split_view"):
            self.split_view.set_sidebar_position(self._sidebar_pack_type(position))
        right = position == SidebarPosition.RIGHT
        if right:
            self.add_css_class("pac-sidebar-right")
        else:
            self.remove_css_class("pac-sidebar-right")
        host = getattr(self, "_sidebar_host", None)
        grip = getattr(self, "_sidebar_grip", None)
        sidebar = getattr(self, "sidebar", None)
        if host is None or grip is None or sidebar is None:
            return
        desired_first = grip if right else sidebar
        if host.get_first_child() is desired_first:
            return
        # Reorder in place instead of remove + append: removing the sidebar
        # subtree from the window unroots it (calling do_unroot and dropping
        # its config subscription/timers), whereas reordering keeps the
        # widgets rooted and their state intact.
        if right:
            host.reorder_child_after(sidebar, grip)
        else:
            host.reorder_child_after(grip, sidebar)

    def _apply_sidebar_position_from_config(self) -> None:
        """React live to a sidebar-position change made in Preferences."""
        if self._config_store is None or self._closing:
            return
        position = SidebarPosition(self._config_store.config.settings.ui.window.sidebar_position)
        if (
            position != self._sidebar_position
            or self.split_view.get_sidebar_position() != self._sidebar_pack_type(position)
        ):
            self._apply_sidebar_position(position)

    def _persist_ui_state(self) -> None:
        """Save sidebar width and visibility to config store."""
        if self._config_store is None:
            return
        with self._config_store.transaction():
            ui = self._config_store.config.settings.ui
            ui.window.sidebar_width = self._sidebar_width
            ui.window.sidebar_visible = self._sidebar_visible
            ui.window.sidebar_position = self._sidebar_position
        self._save_config()

    def _on_sidebar_width_changed(self, *args: object) -> None:
        """Debounced handler for sidebar width changes."""
        self._sidebar_width = self.split_view.get_sidebar_width()
        if self._width_change_id is not None:
            GLib.source_remove(self._width_change_id)
        self._width_change_id = GLib.timeout_add(500, self._persist_ui_state)

    def _on_sidebar_visibility_changed(self, *args: object) -> None:
        """Handler for sidebar visibility changes.

        Detached (exploded) windows hide their sidebar programmatically; that
        must not be mistaken for the user toggling it, or the transient window
        would overwrite the persisted UI state of the window it came from
        (P2-12).
        """
        if self._suppress_sidebar_persist:
            return
        self._sidebar_visible = self.split_view.get_show_sidebar()
        self._sync_sidebar_action_state(self._sidebar_visible)
        self._persist_ui_state()

    def _build_sidebar_resize_grip(self) -> Gtk.Widget:
        """A thin drag handle on the sidebar's content-facing edge.

        Adw.OverlaySplitView has NO built-in sidebar resize (and libadwaita
        1.10 has no sidebar-width property), so this grip adjusts
        sidebar-width-fraction while dragging; min/max-sidebar-width clamp it.
        """
        grip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        grip.set_size_request(SIDEBAR_GRIP_WIDTH, -1)
        grip.add_css_class("sidebar-resize-grip")
        with contextlib.suppress(Exception):  # cursor name is best-effort
            grip.set_cursor(Gtk.Cursor.new_from_name("col-resize"))
        drag = Gtk.GestureDrag.new()
        drag.connect("drag-begin", self._on_sidebar_grip_drag_begin)
        drag.connect("drag-update", self._on_sidebar_grip_drag_update)
        drag.connect("drag-end", self._on_sidebar_grip_drag_end)
        grip.add_controller(drag)
        return grip

    def _on_split_view_mapped(self, *_args: object) -> None:
        """Apply the saved pixel sidebar width once the split view has an allocation."""
        if self._sidebar_width_applied:
            return
        self._sidebar_width_applied = True
        add_tick = getattr(self.split_view, "add_tick_callback", None)
        if add_tick is not None:
            add_tick(lambda *_a: self._apply_saved_sidebar_width())
        else:
            GLib.idle_add(self._apply_saved_sidebar_width)

    def _apply_saved_sidebar_width(self) -> bool:
        """Convert saved pixel sidebar width to fraction using actual allocated width."""
        if self._closing:
            return False
        total = self.split_view.get_width()
        if total <= 0:
            return True
        self.split_view.set_sidebar_width_fraction(self._sidebar_width / total)
        return False

    def _on_sidebar_grip_drag_begin(
        self, _gesture: Gtk.GestureDrag, _bx: float, _by: float
    ) -> None:
        total = self.split_view.get_width()
        frac = self.split_view.get_sidebar_width_fraction()
        current_px = frac * total if total > 0 else float(self._sidebar_width)
        self._sidebar_drag_current_px = max(
            float(MIN_SIDEBAR_WIDTH), min(float(MAX_SIDEBAR_WIDTH), current_px)
        )

    def _on_sidebar_grip_drag_update(
        self, _gesture: Gtk.GestureDrag, offset_x: float, _offset_y: float
    ) -> None:
        total = self.split_view.get_width()
        if total <= 0:
            return
        # The grip is inside the sidebar host, so its local origin moves with
        # the sidebar on each update; offset_x is therefore the incremental
        # delta from the current width rather than from drag-begin.
        current_px = getattr(self, "_sidebar_drag_current_px", None)
        if current_px is None:
            current_px = self.split_view.get_sidebar_width_fraction() * total
        # With the sidebar on the right, dragging the grip left (negative
        # offset_x) widens it, mirroring the left-side layout.
        delta = -offset_x if self._sidebar_position == SidebarPosition.RIGHT else offset_x
        new_px = max(float(MIN_SIDEBAR_WIDTH), min(float(MAX_SIDEBAR_WIDTH), current_px + delta))
        self._sidebar_drag_current_px = new_px
        self.split_view.set_sidebar_width_fraction(new_px / total)

    def _on_sidebar_grip_drag_end(
        self, _gesture: Gtk.GestureDrag, _offset_x: float, _offset_y: float
    ) -> None:
        # Persist the final width. The old notify::sidebar-width handler never
        # fired (that property does not exist in libadwaita 1.10), so the grip
        # persists directly.
        total = self.split_view.get_width()
        if total > 0:
            frac = self.split_view.get_sidebar_width_fraction()
            self._sidebar_width = max(
                MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, round(frac * total))
            )
            self._persist_ui_state()
        self._sidebar_drag_current_px = None

    def _should_collapse_sidebar(self) -> bool:
        """Determine if sidebar should be collapsed based on window width."""
        # Collapse sidebar when window width is below 700px
        width, _height = self.get_default_size()
        return int(width) < 700

    def _on_window_size_changed(self, *args: object) -> None:
        """Handle window size changes for adaptive sidebar behavior."""
        should_collapse = self._should_collapse_sidebar()
        if self.split_view.get_collapsed() != should_collapse:
            self.split_view.set_collapsed(should_collapse)

    def _load_window_geometry(self) -> None:
        """Load window geometry from config."""
        if self._config_store is None:
            return
        window = self._config_store.config.settings.ui.window
        if window.width > 0 and window.height > 0:
            self.set_default_size(window.width, window.height)

    def _save_window_geometry(self) -> None:
        """Save window geometry to config."""
        if self._config_store is None:
            return
        with self._config_store.transaction():
            ui = self._config_store.config.settings.ui
            width = self.get_width()
            height = self.get_height()
            if width > 0:
                ui.window.width = width
            if height > 0:
                ui.window.height = height
            total = self.split_view.get_width()
            if total > 0 and not self.split_view.get_collapsed():
                frac = self.split_view.get_sidebar_width_fraction()
                self._sidebar_width = max(
                    MIN_SIDEBAR_WIDTH, min(MAX_SIDEBAR_WIDTH, round(frac * total))
                )
            ui.window.sidebar_width = self._sidebar_width
        self._save_config()

    def _on_close_request(self, _window: Adw.ApplicationWindow) -> bool:
        """Handle window close request - save config and geometry (P5-12).

        A detached (exploded) window persists nothing: the layout it shows was
        taken from another window, and writing it back would clobber the
        origin's saved session and geometry (P2-12).
        """
        if self._conflict_check_id is not None:
            GLib.source_remove(self._conflict_check_id)
            self._conflict_check_id = None
        self._closing = True
        # Reap only the sessions whose tabs belong to this window; sessions
        # that were exploded/moved into another window survive (P2-12).
        self._release_shared_resources()
        if self._is_detached:
            return False  # Allow close (False = don't prevent close)
        # Flush any pending tree expansion persistence before closing.
        sidebar_tree = getattr(getattr(self, "sidebar", None), "tree_view", None)
        if sidebar_tree is not None and hasattr(sidebar_tree, "flush_expanded_state"):
            sidebar_tree.flush_expanded_state()
        # Persist the tab layout for session restore (proposal #2). No
        # dialogs: the window is going away. Tabs that are currently exploded
        # into other windows are saved collapsed under this window's entry.
        self.save_session()
        # Save on close per plan §5.6. No dialogs here: the window is going
        # away, so conflicts/lock errors are logged instead of interrupting.
        if self._config_store is not None and self._config_store.dirty:
            try:
                self._config_store.save()
            except ConfigConflictError:
                log.warning("config changed on disk; unsaved changes dropped at close")
            except ConfigLockError:
                log.warning("config locked by another instance; changes dropped at close")
            except Exception:
                log.exception("config save on close failed")
        self._save_window_geometry()
        return False  # Allow close (False = don't prevent close)

    # -- External modification guard (P5-12) ---------------------------------

    def _save_config(self, *, force: bool = False) -> None:
        """Save the config, routing conflicts/lock errors to dialogs."""
        if self._config_store is None:
            return
        try:
            self._config_store.save(force=force)
            self._conflict_dialog_shown = False
        except ConfigConflictError:
            self._show_config_conflict_dialog()
        except ConfigLockError:
            self._show_config_locked_error()

    def save_session(self) -> None:
        """Persist the tab layout for session restore (best-effort).

        Called on window close and as an application-shutdown safety net.
        All windows save their sessions keyed by window_id.

        A detached (exploded) window saves nothing, and an origin window with
        tabs exploded away saves those tabs *collapsed* under its own entry,
        in explode order, so a later restore recreates the whole layout
        (P2-12).
        """
        if self._tab_manager is None or self._is_detached:
            return
        try:
            self._tab_manager.save_session(
                self._window_id,
                additional=self._exploded_session_pages(),
            )
        except Exception:
            log.exception("failed to save session for window %s", self._window_id)

    def _exploded_session_pages(self) -> list[tuple[Any, Any]]:
        """``(page, controller)`` pairs of the tabs currently exploded away.

        Returned in explode order so the saved layout — and a gather — both
        preserve the sequence the user created (P2-12).
        """
        pairs: list[tuple[Any, Any]] = []
        for window in list(self._exploded_windows):
            manager = getattr(window, "_tab_manager", None)
            if manager is None:
                continue
            view = manager._tab_view
            for index in range(view.get_n_pages()):
                page = view.get_nth_page(index)
                if page is None:
                    continue
                controller = manager.get_pane_controller(page)
                if controller is not None:
                    pairs.append((page, controller))
        return pairs

    def _on_config_check_timeout(self) -> bool:
        """Periodic hook: keep firing until the window closes."""
        self._check_config_conflict()
        return True

    def _check_config_conflict(self) -> bool:
        """Show the conflict dialog once if the file changed on disk."""
        if self._config_store is None or not self._config_store.check_conflict():
            self._conflict_dialog_shown = False
            return False
        if not self._conflict_dialog_shown:
            self._show_config_conflict_dialog()
        return True

    def _show_config_conflict_dialog(self) -> None:
        """Reload / Overwrite / Save As… dialog for an external change."""
        if self._conflict_dialog_shown:
            return
        self._conflict_dialog_shown = True
        dialog = alert_dialog(
            _("Configuration changed on disk"),
            _(
                "The configuration file was modified outside PAC Manager.\n"
                "Reload to discard your unsaved changes, overwrite the file "
                "with your changes, or save your changes to a new file."
            ),
            [
                ("cancel", _("Cancel")),
                ("reload", _("Reload")),
                ("overwrite", _("Overwrite")),
                ("save_as", _("Save As…")),
            ],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="overwrite",
        )

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "reload":
                self._reload_config()
            elif response == "overwrite":
                self._save_config(force=True)
            elif response == "save_as":
                self._save_config_as_dialog()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _show_config_locked_error(self) -> None:
        """Tell the user another instance holds the config lock."""
        self._show_error(
            _(
                "The configuration is locked by another running instance. "
                "Your changes cannot be saved until it exits."
            )
        )

    def _reload_config(self) -> None:
        """Discard in-memory changes and reload from disk (P5-12)."""
        if self._config_store is None:
            return
        try:
            self._config_store.load()
        except Exception:
            log.exception("config reload failed")
            self._show_error(_("The configuration could not be reloaded."))
            return
        self._conflict_dialog_shown = False
        self._show_toast(_("Configuration reloaded from disk"))

    def _save_config_as_dialog(self) -> None:
        """Let the user choose a new file for the current state (P5-12)."""
        if self._config_store is None:
            return
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Save Configuration As"))
        dialog.set_initial_name(self._config_store.path.name)
        dialog.save(self, None, self._on_save_as_dialog_response)

    def _on_save_as_dialog_response(self, dialog: Gtk.FileDialog, result: Gio.Task) -> None:
        """Handle the Save As… file dialog response."""
        try:
            file = dialog.save_finish(result)
        except GLib.Error:
            return  # user cancelled
        if file is None or not file.get_path() or self._config_store is None:
            return
        try:
            self._config_store.save_as(Path(file.get_path()))
            self._conflict_dialog_shown = False
            self._show_toast(_("Configuration saved to {path}").format(path=file.get_path()))
        except Exception as exc:
            log.error("Save As failed: %s", exc)
            self._show_error(_("Save failed: {error}").format(error=str(exc)))

    def _build_header(self) -> Adw.HeaderBar:
        header = Adw.HeaderBar()
        # Use Gtk.Label for title with ellipsization support. The ``title``
        # class matches the default title widget of every other app window
        # (a larger title-1 made the main header look different).
        self.title_widget = Gtk.Label(label=constants.APP_NAME)
        self.title_widget.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        self.title_widget.set_valign(Gtk.Align.CENTER)
        self.title_widget.add_css_class("title")
        header.set_title_widget(self.title_widget)

        # Search entry (hidden by default, shown via win.search action)
        self.search_entry = Gtk.SearchEntry()
        set_placeholder(self.search_entry, _("Search connections…"))
        self.search_entry.set_hexpand(True)
        self.search_entry.set_max_width_chars(40)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("activate", self._on_search_activate)
        self.search_entry.connect("stop-search", self._on_search_stop)
        self.search_entry.set_visible(False)
        header.pack_start(self.search_entry)

        return header

    def _build_sidebar(self) -> Gtk.Widget:
        if self._config_store is None:
            # Fallback placeholder when no config store
            sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            sidebar.add_css_class("pac-sidebar")
            sidebar.set_size_request(MIN_SIDEBAR_WIDTH, -1)

            self.filter_entry = Gtk.SearchEntry()
            set_placeholder(self.filter_entry, _("Filter connections"))
            self.filter_entry.set_margin_top(6)
            self.filter_entry.set_margin_start(6)
            self.filter_entry.set_margin_end(6)
            sidebar.append(self.filter_entry)

            placeholder = Adw.StatusPage()
            placeholder.set_icon_name("folder-symbolic")
            placeholder.set_title(_("No connections"))
            placeholder.set_description(_("Connections and groups will appear here."))
            placeholder.set_vexpand(True)
            sidebar.append(placeholder)
            return sidebar

        # Use the real tabbed ConnectionSidebar (Connections/Favourites/Clusters)
        self._sidebar = ConnectionSidebar(
            self._config_store.tree,
            self._win_actions,
            self._config_store,
            broadcast_state=self._cluster_broadcasting,
        )
        self._sidebar.connect("filter-changed", self._on_sidebar_filter_changed)
        return self._sidebar

    def _activate_action(self, action_name: str) -> None:
        """Activate an application or window action by qualified name."""
        if action_name.startswith("app."):
            application = self.get_application()
            action = (
                application.lookup_action(action_name.split(".", 1)[1])
                if application is not None
                else None
            )
        else:
            action = self.lookup_action(action_name.split(".", 1)[-1])
        if action is not None:
            action.activate(None)
        else:
            log.warning("Cannot activate unknown action %s", action_name)

    def _build_content(self) -> Gtk.Widget:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        content.add_css_class("pac-content")
        content.set_hexpand(True)
        content.set_vexpand(True)

        self.tab_bar = Adw.TabBar()
        self.tab_bar.set_autohide(False)
        self.tab_view = Adw.TabView()
        self.tab_bar.set_view(self.tab_view)

        # Empty state shown when there are NO tabs. The "Welcome" tab was
        # removed at the user's request; this is NOT a tab — it floats over the
        # (empty) tab view via an overlay and hides as soon as a tab exists.
        self._content_empty_state = Adw.StatusPage()
        self._content_empty_state.set_icon_name("utilities-terminal-symbolic")
        self._content_empty_state.set_title(_("No sessions"))
        self._content_empty_state.set_description(
            _("Open a connection from the sidebar to get started.")
        )
        self._content_empty_state.set_hexpand(True)
        self._content_empty_state.set_vexpand(True)
        self._content_empty_state.set_visible(False)

        tab_overlay = Gtk.Overlay()
        tab_overlay.set_child(self.tab_view)
        tab_overlay.add_overlay(self._content_empty_state)

        content.append(self.tab_bar)
        content.append(tab_overlay)

        # Create TabViewManager for full tab lifecycle management
        self._tab_manager = TabViewManager(
            tab_view=self.tab_view,
            tab_bar=self.tab_bar,
            config_store=self._config_store,
            actions=self._win_actions,
            application=self.get_application(),
            on_page_closed=self._on_tab_page_closed,
        )

        # Session-restore hooks (proposal #2): the tab manager stays free of
        # session knowledge; the window supplies the terminal->connection
        # lookup for saves and re-attaches connections on restore.
        self._tab_manager.connection_for_terminal = self._terminal_connection_id
        self._tab_manager.on_restore_leaf = self._restore_leaf_session

        # Keep the no-tabs empty state in sync with the tab count.
        self._tab_manager.on_pages_changed = self._refresh_content_empty_state

        # (No initial Welcome tab — the app starts with zero tabs and the
        # overlay empty state shows until the first connection opens.)

        # Restore the previous session now that everything is wired.
        # All windows restore their own session keyed by window_id.
        self._tab_manager.restore_session(self._window_id)
        self._refresh_content_empty_state()

        return content

    def _refresh_content_empty_state(self) -> None:
        """Show the no-tabs empty-state overlay iff there are zero tabs.

        The Welcome *tab* was removed; this is a non-tab StatusPage floating
        over the (empty) tab view. Wired to TabViewManager.on_pages_changed so
        it tracks every add/close from one place.
        """
        empty = getattr(self, "_content_empty_state", None)
        if empty is None or self.tab_view is None:
            return
        empty.set_visible(self.tab_view.get_n_pages() == 0)
        # A detached window with a single tab has no need for a tab bar
        # (P2-12); it comes back as soon as there is more than one tab.
        self._update_tab_bar_visibility()
