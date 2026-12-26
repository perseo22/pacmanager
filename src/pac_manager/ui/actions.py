"""Action registry with metadata, accelerators, and menu construction (P2-02).

Every user-triggerable operation is a ``Gio.SimpleAction`` registered on the
application (``app.*``) or window (``win.*``). This module defines the
normative action names, labels, accelerators, and parameter types per
plan §7.4. Handlers are attached by the window/application after construction.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from gettext import gettext as _
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gi.repository import Gio


class ActionScope(Enum):
    """Whether the action lives on the application or a window."""

    APP = "app"
    WIN = "win"


@dataclass(frozen=True)
class ActionDef:
    """Definition of a single action."""

    name: str
    scope: ActionScope
    label: str
    tooltip: str | None = None
    accelerator: str | None = None
    parameter_type: str | None = None  # GLib.VariantType string, e.g. "s"
    state_type: str | None = None  # for toggle/stateful actions
    default_state: str | None = None
    enabled: bool = True


# Application actions (plan §7.4)
_APP_ACTIONS: tuple[ActionDef, ...] = (
    ActionDef(
        "new-connection",
        ActionScope.APP,
        _("New Connection…"),
        _("Create a new connection profile"),
        "<Primary>n",
    ),
    ActionDef(
        "new-group",
        ActionScope.APP,
        _("New Group…"),
        _("Create a new group under the current selection"),
        "<Primary><Shift>n",
    ),
    ActionDef(
        "new-local-shell",
        ActionScope.APP,
        _("New Local Shell"),
        _("Open a local shell tab"),
        "<Primary><Shift>t",
    ),
    ActionDef(
        "quick-connect",
        ActionScope.APP,
        _("Quick Connect…"),
        _("Open a connection without saving a profile"),
        "<Primary>k",
    ),
    ActionDef(
        "open-recent",
        ActionScope.APP,
        _("Open Recent"),
        _("Open a recently used connection"),
        parameter_type="s",
    ),
    ActionDef(
        "clear-recent",
        ActionScope.APP,
        _("Clear Recent"),
        _("Clear the recent connections list"),
    ),
    ActionDef("import", ActionScope.APP, _("Import…"), _("Import connections from a file")),
    ActionDef(
        "import-pac-export",
        ActionScope.APP,
        _("Import PAC Export…"),
        _("Merge a PAC Manager export file into the connection tree"),
    ),
    ActionDef("export", ActionScope.APP, _("Export…"), _("Export connections to a file")),
    ActionDef(
        "pcc",
        ActionScope.APP,
        _("Power Cluster Controller…"),
        _("Send commands to multiple terminals"),
    ),
    ActionDef(
        "pipe",
        ActionScope.APP,
        _("Pipe Output…"),
        _("Run a local command and display or inject its output"),
    ),
    ActionDef(
        "recordings",
        ActionScope.APP,
        _("Session Recordings…"),
        _("Browse the recordings every session keeps"),
    ),
    ActionDef(
        "preferences",
        ActionScope.APP,
        _("Preferences"),
        _("Edit application preferences"),
        "<Primary>comma",
    ),
    ActionDef(
        "shortcuts",
        ActionScope.APP,
        _("Keyboard Shortcuts"),
        _("Show keyboard shortcuts"),
    ),
    ActionDef(
        "diagnostics",
        ActionScope.APP,
        _("Dependencies / Diagnostics"),
        _("Show configuration and dependency diagnostics"),
    ),
    ActionDef("about", ActionScope.APP, _("About PAC Manager"), _("Show version and license")),
    ActionDef(
        "quit",
        ActionScope.APP,
        _("Quit"),
        _("Quit the application"),
        "<Primary>q",
    ),
    ActionDef(
        "open-connection",
        ActionScope.APP,
        _("Open Connection"),
        _("Open an existing connection"),
        parameter_type="s",
    ),
    ActionDef(
        "open-cluster",
        ActionScope.APP,
        _("Open Cluster"),
        _("Open all members of a cluster"),
        parameter_type="s",
    ),
    ActionDef(
        "macro",
        ActionScope.APP,
        _("Run Macro"),
        _("Execute a macro on the focused terminal"),
        parameter_type="s",
    ),
    ActionDef(
        "edit-macros",
        ActionScope.APP,
        _("Edit Macros…"),
        _("Edit the list of macros"),
    ),
    ActionDef(
        "edit-clusters",
        ActionScope.APP,
        _("Edit Clusters…"),
        _("Edit the list of clusters"),
    ),
    ActionDef(
        "toggle-sidebar",
        ActionScope.APP,
        _("Toggle Sidebar"),
        _("Show or hide the sidebar"),
        "F9",
        state_type="b",
        default_state="true",
    ),
    ActionDef(
        "toggle-fullscreen",
        ActionScope.APP,
        _("Fullscreen"),
        _("Toggle fullscreen mode"),
        "F11",
        state_type="b",
        default_state="false",
    ),
)

# Window actions (plan §7.4)
_WIN_ACTIONS: tuple[ActionDef, ...] = (
    # connect/edit/delete/rename deliberately have NO global accelerator.
    # The tree handles Return/F2/Delete itself when it has focus
    # (tree_view._on_key_pressed), and a *global* bare-key accelerator is also
    # fired by GTK over whatever widget has focus — including a terminal — so
    # "Return"/"Delete" here stole Enter/Delete from the shell (the desktop
    # "terminal not responding to keystrokes" bug). These actions stay
    # reachable via double-click, the context menu, and the command palette.
    ActionDef("connect", ActionScope.WIN, _("Connect"), _("Open the selected connection")),
    ActionDef(
        "toggle-favourite",
        ActionScope.WIN,
        _("Toggle Favourite"),
        _("Pin or unpin the selected connection in Favourites"),
    ),
    ActionDef("edit", ActionScope.WIN, _("Edit"), _("Edit the selected connection or group")),
    ActionDef(
        "edit-expect",
        ActionScope.WIN,
        _("Edit Expect Rules…"),
        _("Edit Expect automation rules for the selected connection"),
    ),
    ActionDef(
        "duplicate",
        ActionScope.WIN,
        _("Duplicate"),
        _("Duplicate the selected connection or group"),
    ),
    ActionDef(
        "delete",
        ActionScope.WIN,
        _("Delete"),
        _("Delete the selected connection or group"),
    ),
    ActionDef("rename", ActionScope.WIN, _("Rename"), _("Rename the selected connection or group")),
    ActionDef(
        "split-right",
        ActionScope.WIN,
        _("Split Right"),
        _("Split the focused pane horizontally"),
        "<Primary><Shift>d",
    ),
    ActionDef(
        "split-down",
        ActionScope.WIN,
        _("Split Down"),
        _("Split the focused pane vertically"),
        "<Primary><Shift>e",
    ),
    ActionDef(
        "close-pane",
        ActionScope.WIN,
        _("Close Pane"),
        _("Close the focused pane"),
        "<Primary><Shift>w",
    ),
    ActionDef(
        "focus-next-pane",
        ActionScope.WIN,
        _("Focus Next Pane"),
        _("Move focus to the next pane"),
        "<Primary>Tab",
    ),
    ActionDef(
        "focus-prev-pane",
        ActionScope.WIN,
        _("Focus Previous Pane"),
        _("Move focus to the previous pane"),
        "<Primary><Shift>Tab",
    ),
    ActionDef(
        "equalize-panes",
        ActionScope.WIN,
        _("Equalize Panes"),
        _("Make all panes in the current tab equal size"),
    ),
    ActionDef(
        "search",
        ActionScope.WIN,
        _("Search Connections"),
        _("Filter the connection tree"),
        "<Primary>f",
    ),
    ActionDef(
        "terminal-search",
        ActionScope.WIN,
        _("Terminal Search"),
        _("Open search in the terminal"),
        "<Primary><Shift>f",
    ),
    ActionDef(
        "command-palette",
        ActionScope.WIN,
        _("Command Palette"),
        _("Search and run any command, connection or cluster"),
        "<Primary><Shift>p",
    ),
    ActionDef(
        "copy",
        ActionScope.WIN,
        _("Copy"),
        _("Copy selected text"),
        "<Primary><Shift>c",
    ),
    ActionDef(
        "paste",
        ActionScope.WIN,
        _("Paste"),
        _("Paste from clipboard"),
        "<Primary><Shift>v",
    ),
    ActionDef("clear", ActionScope.WIN, _("Clear"), _("Clear the terminal")),
    ActionDef("reset", ActionScope.WIN, _("Reset"), _("Reset the terminal")),
    ActionDef(
        "zoom-in",
        ActionScope.WIN,
        _("Zoom In"),
        _("Increase font size"),
        "<Primary>equal",
    ),
    ActionDef(
        "zoom-out",
        ActionScope.WIN,
        _("Zoom Out"),
        _("Decrease font size"),
        "<Primary>minus",
    ),
    ActionDef(
        "zoom-reset",
        ActionScope.WIN,
        _("Zoom Reset"),
        _("Reset font size to default"),
        "<Primary>0",
    ),
    ActionDef(
        "close-tab",
        ActionScope.WIN,
        _("Close Tab"),
        _("Close the current tab"),
        "<Primary>w",
    ),
    ActionDef(
        "rename-tab",
        ActionScope.WIN,
        _("Rename Tab…"),
        _("Rename the current tab"),
    ),
    ActionDef(
        "duplicate-tab",
        ActionScope.WIN,
        _("Duplicate Tab"),
        _("Duplicate the current tab"),
    ),
    ActionDef(
        "move-to-new-window",
        ActionScope.WIN,
        _("Move to New Window"),
        _("Move the current tab to a new window"),
    ),
    ActionDef(
        "move-to-main-window",
        ActionScope.WIN,
        _("Move to Main PAC Window"),
        _("Move the current tab back to the main window"),
    ),
    ActionDef(
        "save-session-log",
        ActionScope.WIN,
        _("Save Session Log…"),
        _("Keep this session's recording instead of deleting it when the tab closes"),
    ),
    ActionDef(
        "explode-tabs",
        ActionScope.WIN,
        _("Explode Tabs into Windows"),
        _("Open every tab with a live session in its own window"),
    ),
    ActionDef(
        "gather-windows",
        ActionScope.WIN,
        _("Gather Windows into Tabs"),
        _("Move the exploded windows' tabs back into this window and close them"),
    ),
    ActionDef(
        "close-other-tabs",
        ActionScope.WIN,
        _("Close Other Tabs"),
        _("Close every tab except the current one"),
    ),
    ActionDef(
        "close-tabs-right",
        ActionScope.WIN,
        _("Close Tabs to the Right"),
        _("Close every tab to the right of the current one"),
    ),
    ActionDef(
        "next-tab",
        ActionScope.WIN,
        _("Next Tab"),
        _("Switch to the next tab"),
        "<Primary>Page_Down",
    ),
    ActionDef(
        "prev-tab",
        ActionScope.WIN,
        _("Previous Tab"),
        _("Switch to the previous tab"),
        "<Primary>Page_Up",
    ),
    ActionDef(
        "toggle-broadcast",
        ActionScope.WIN,
        _("Toggle Broadcast"),
        _("Toggle cluster broadcast for the focused tab"),
        "<Primary><Shift>m",
    ),
    ActionDef(
        "reconnect",
        ActionScope.WIN,
        _("Reconnect"),
        _("Reconnect the focused session"),
    ),
    ActionDef(
        "test-connection", ActionScope.WIN, _("Test Connection"), _("Test the selected connection")
    ),
    ActionDef(
        "toggle-logging", ActionScope.WIN, _("Toggle Logging"), _("Start or stop session logging")
    ),
    ActionDef(
        "open-log-folder",
        ActionScope.WIN,
        _("Open Log Folder"),
        _("Open the session log file in the file manager"),
    ),
    ActionDef(
        "export-group",
        ActionScope.WIN,
        _("Export Group…"),
        _("Export the selected group and its children"),
    ),
    ActionDef(
        "assign-cluster",
        ActionScope.WIN,
        _("Assign to Cluster…"),
        _("Assign the selected connection to a cluster"),
    ),
    ActionDef(
        "assign-session-cluster",
        ActionScope.WIN,
        _("Assign Open Session to Cluster…"),
        _("Assign the connection of the focused terminal's open session to a cluster"),
    ),
    ActionDef("copy-id", ActionScope.WIN, _("Copy ID"), _("Copy the connection ID to clipboard")),
    ActionDef("export", ActionScope.WIN, _("Export…"), _("Export the selected connection")),
    ActionDef(
        "delete-selected",
        ActionScope.WIN,
        _("Delete Selected"),
        _("Delete all selected connections and groups"),
    ),
    ActionDef(
        "assign-cluster-multi",
        ActionScope.WIN,
        _("Assign to Cluster…"),
        _("Assign all selected connections to a cluster"),
    ),
    ActionDef(
        "connect-all",
        ActionScope.WIN,
        _("Connect All"),
        _("Open every selected connection; groups expand to their members"),
    ),
    ActionDef(
        "open-in-cluster",
        ActionScope.WIN,
        _("Open in Cluster…"),
        _("Open the selected connections in a temporary cluster"),
    ),
)


# Build the full action list
ALL_ACTIONS: tuple[ActionDef, ...] = _APP_ACTIONS + _WIN_ACTIONS


def _fully_qualified_name(defn: ActionDef) -> str:
    """Return the fully qualified action name (e.g., 'app.new-connection')."""
    return f"{defn.scope.value}.{defn.name}"


def _variant_type(type_str: str | None) -> GLib.VariantType | None:
    """Convert a string like 's' to a GLib.VariantType, or None."""
    if type_str is None:
        return None
    from gi.repository import GLib

    return GLib.VariantType.new(type_str)


def register_application_actions(
    app: Gio.Application,
    *,
    accelerator_overrides: dict[str, str] | None = None,
) -> dict[str, Gio.SimpleAction]:
    """Register all application-scoped actions on ``app``.

    Args:
        app: The ``Adw.Application`` or ``Gio.Application`` instance.
        accelerator_overrides: Optional mapping of action name -> accelerator
            string to override the defaults (from user config).

    Returns:
        Mapping of fully qualified action name -> ``Gio.SimpleAction``.
    """
    from gi.repository import Gio

    actions: dict[str, Gio.SimpleAction] = {}
    for defn in _APP_ACTIONS:
        param_type = _variant_type(defn.parameter_type)
        if defn.state_type == "b":
            action = Gio.SimpleAction.new_stateful(
                defn.name,
                param_type,
                GLib.Variant(defn.state_type, defn.default_state == "true"),
            )
        else:
            action = Gio.SimpleAction.new(defn.name, param_type)
        action.set_enabled(defn.enabled)
        app.add_action(action)
        actions[_fully_qualified_name(defn)] = action

        # Accelerator
        accel = accelerator_overrides.get(defn.name) if accelerator_overrides else None
        if accel is None:
            accel = defn.accelerator
        if accel:
            app.set_accels_for_action(f"app.{defn.name}", [accel])

    return actions


def register_window_actions(
    window: Gio.ApplicationWindow,
    *,
    accelerator_overrides: dict[str, str] | None = None,
    application: Gio.Application | None = None,
) -> dict[str, Gio.SimpleAction]:
    """Register all window-scoped actions on ``window``.

    Args:
        window: The ``Adw.ApplicationWindow`` instance.
        accelerator_overrides: Optional mapping of action name -> accelerator
            string to override the defaults.
        application: The ``Gio.Application`` to set accelerators on (required
            because accelerators are application-wide in GTK4).

    Returns:
        Mapping of fully qualified action name -> ``Gio.SimpleAction``.
    """
    from gi.repository import Gio

    actions: dict[str, Gio.SimpleAction] = {}
    for defn in _WIN_ACTIONS:
        param_type = _variant_type(defn.parameter_type)
        action = Gio.SimpleAction.new(defn.name, param_type)
        action.set_enabled(defn.enabled)
        window.add_action(action)
        actions[_fully_qualified_name(defn)] = action

        accel = accelerator_overrides.get(defn.name) if accelerator_overrides else None
        if accel is None:
            accel = defn.accelerator
        if accel and application is not None:
            application.set_accels_for_action(f"win.{defn.name}", [accel])

    return actions


def get_all_action_names() -> list[str]:
    """Return all fully qualified action names for validation."""
    return [_fully_qualified_name(d) for d in ALL_ACTIONS]


def check_accelerator_collisions(
    accelerator_overrides: dict[str, str] | None = None,
) -> list[tuple[str, str, list[str]]]:
    """Check for duplicate accelerators across all actions.

    Returns:
        List of (accelerator, scope, [action_names]) for each collision.
    """
    from collections import defaultdict

    accel_map: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for defn in ALL_ACTIONS:
        accel = None
        if accelerator_overrides and defn.name in accelerator_overrides:
            accel = accelerator_overrides[defn.name]
        elif defn.accelerator:
            accel = defn.accelerator
        if accel:
            accel_map[accel].append((defn.scope.value, defn.name))

    collisions = [
        (accel, scope, [n for _, n in actions])
        for accel, actions in accel_map.items()
        if len(actions) > 1
        for scope in {s for s, _ in actions}
    ]
    return collisions


from gi.repository import GLib  # noqa: E402
