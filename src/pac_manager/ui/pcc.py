"""Power Cluster Controller (PCC) window (P7-06).

Provides a window for sending commands to multiple terminals at once.
Features:
- Cluster selector
- Checklist of running terminals grouped by cluster
- Command editor (multiline)
- Send / Send to all
- Dangerous-command confirmation
- Per-target status
- Session-only history (last 50)
- Ctrl+Enter to send
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pac_manager.core.model import Cluster, ClusterScript  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    WIDE_CONTENT_WINDOW_HEIGHT,
    WIDE_CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
    wrap_with_headerbar,
)
from pac_manager.ui.editor.cluster_editor import ScriptDialog  # noqa: E402
from pac_manager.ui.widgets import iter_children, set_placeholder  # noqa: E402  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.sessions import SessionManager, SessionRecord

log = logging.getLogger(__name__)


# Dangerous command patterns that require confirmation
DANGEROUS_PATTERNS = [
    r"\brm\s+-rf\b",
    r"\breboot\b",
    r"\bshutdown\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
    r"\bhalt\b",
    r"\bpoweroff\b",
    r":\(\)\s*\{\s*:\|:&\s*\};",
]


def is_dangerous_command(command: str) -> bool:
    """Check if a command matches dangerous patterns."""
    return any(re.search(pattern, command, re.IGNORECASE) for pattern in DANGEROUS_PATTERNS)


@dataclass
class PCCHistoryEntry:
    """A single command history entry."""

    command: str
    timestamp: datetime
    target_count: int


class TargetRow(Adw.ActionRow):  # type: ignore[misc]
    """A single target row in the PCC checklist."""

    def __init__(
        self,
        session: SessionRecord,
        cluster: Cluster | None,
        on_status_change: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__()
        self._session = session
        self._cluster = cluster
        self._on_status_change = on_status_change

        # Checkbox for selection
        self._check = Gtk.CheckButton()
        self._check.set_active(True)
        self.add_prefix(self._check)

        # Title: connection name
        self.set_title(session.connection.name)

        # Status: rendered into BOTH the suffix label and the subtitle from
        # ``self._status``, so the two can never disagree (the subtitle used
        # to bake in "Ready" once and keep claiming it after a send).
        self._status = _("Ready")
        self._status_label = Gtk.Label()
        self._status_label.add_css_class("dim-label")
        self.add_suffix(self._status_label)
        self._refresh_status()

    def _refresh_status(self) -> None:
        """Render the current status into the suffix label and the subtitle."""
        self._status_label.set_label(self._status)
        cluster = self._cluster
        self.set_subtitle(
            _("{cluster} | {host} | {user} | {status}").format(
                cluster=cluster.name if cluster else _("No cluster"),
                host=self._session.connection.host or _("(local)"),
                user=self._session.connection.user or _("(none)"),
                status=self._status,
            )
        )

    @property
    def session(self) -> SessionRecord:
        return self._session

    @property
    def status(self) -> str:
        """The current status text (restored across the periodic rebuild)."""
        return self._status

    @property
    def is_selected(self) -> bool:
        return bool(self._check.get_active())

    def set_selected(self, value: bool) -> None:
        """Set the checkbox state (restores the user's selection across the
        periodic target-list rebuild)."""
        self._check.set_active(value)

    def set_status(self, status: str, *, notify: bool = True) -> None:
        """Update the status label and subtitle together."""
        self._status = status
        self._refresh_status()
        if notify and self._on_status_change:
            self._on_status_change(self._session.session_id, status)


class PCCWindow(Adw.Window):  # type: ignore[misc]
    """Power Cluster Controller window."""

    def __init__(
        self,
        parent: Gtk.Window,
        session_manager: SessionManager,
        config_store: ConfigStore,
    ) -> None:
        super().__init__()
        self.set_title(_("Power Cluster Controller"))
        self.set_default_size(WIDE_CONTENT_WINDOW_WIDTH, WIDE_CONTENT_WINDOW_HEIGHT)

        self._session_manager = session_manager
        self._config_store = config_store
        self._history: list[PCCHistoryEntry] = []
        self._target_rows: list[TargetRow] = []
        # Cluster ids in combo order (index 0 of this list == combo index 1;
        # combo index 0 is "All Clusters"). _get_selected_cluster_id maps the
        # selected combo index through this instead of reading the model back.
        self._cluster_ids: list[str] = []

        self._build_ui()
        close_on_escape(self)
        self._populate_targets()
        self._connect_signals()

        # Update targets periodically
        self._update_timer = GLib.timeout_add_seconds(5, self._populate_targets)

    def _build_ui(self) -> None:
        """Build the PCC window UI."""
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.set_margin_top(6)
        main_box.set_margin_bottom(6)
        main_box.set_margin_start(6)
        main_box.set_margin_end(6)

        # Main content area
        content = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        content.set_wide_handle(True)
        content.set_position(350)
        main_box.append(content)

        # Left pane: Targets
        left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left_box.set_hexpand(True)
        left_box.set_vexpand(True)

        # Cluster selector. Kept in the content pane (not the header bar):
        # its two-line ComboRow row made the title bar taller than every
        # other window. Adw.ComboRow is a GtkListBoxRow, so it lives inside
        # a ListBox.
        self._cluster_combo = Adw.ComboRow()
        self._cluster_combo.set_title(_("Cluster"))
        self._cluster_combo.set_subtitle(_("Filter targets by cluster"))
        combo_list = Gtk.ListBox()
        combo_list.set_selection_mode(Gtk.SelectionMode.NONE)
        combo_list.append(self._cluster_combo)
        left_box.append(combo_list)

        # Targets label
        targets_label = Gtk.Label()
        targets_label.set_markup("<b>{}</b>".format(_("Targets")))
        targets_label.set_halign(Gtk.Align.START)
        left_box.append(targets_label)

        # Select all / none buttons
        select_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        select_box.set_halign(Gtk.Align.START)

        select_all_btn = Gtk.Button(label=_("Select All"))
        select_all_btn.connect("clicked", self._on_select_all)
        select_box.append(select_all_btn)

        select_none_btn = Gtk.Button(label=_("Select None"))
        select_none_btn.connect("clicked", self._on_select_none)
        select_box.append(select_none_btn)

        left_box.append(select_box)

        # Targets list
        self._targets_list = Gtk.ListBox()
        self._targets_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._targets_list.set_vexpand(True)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self._targets_list)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        left_box.append(scrolled)

        content.set_start_child(left_box)

        # Right pane: Command editor and history
        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right_box.set_hexpand(True)
        right_box.set_vexpand(True)
        right_box.set_size_request(400, -1)

        # Command editor
        cmd_label = Gtk.Label()
        cmd_label.set_markup("<b>{}</b>".format(_("Command")))
        cmd_label.set_halign(Gtk.Align.START)
        right_box.append(cmd_label)

        self._command_view = Gtk.TextView()
        self._command_view.set_hexpand(True)
        self._command_view.set_vexpand(True)
        self._command_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        set_placeholder(self._command_view, _("Enter command to send to selected targets..."))
        cmd_scrolled = Gtk.ScrolledWindow()
        cmd_scrolled.set_child(self._command_view)
        cmd_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        cmd_scrolled.set_min_content_height(150)
        right_box.append(cmd_scrolled)

        # Dangerous commands are confirmed with a modal dialog
        # (_show_danger_confirmation); Adw.Banner only supports a single
        # button, which cannot express Cancel + Send Anyway.

        # Send buttons
        send_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        send_box.set_halign(Gtk.Align.END)

        self._send_selected_btn = Gtk.Button(label=_("Send to Selected"))
        self._send_selected_btn.set_tooltip_text(_("Send to selected targets (Ctrl+Enter)"))
        self._send_selected_btn.add_css_class("pac-primary")
        self._send_selected_btn.connect("clicked", self._on_send_selected)
        send_box.append(self._send_selected_btn)

        send_all_btn = Gtk.Button(label=_("Send to All"))
        send_all_btn.set_tooltip_text(_("Send to all targets (Ctrl+Shift+Enter)"))
        send_all_btn.connect("clicked", self._on_send_all)
        send_box.append(send_all_btn)

        right_box.append(send_box)

        # History
        hist_label = Gtk.Label()
        hist_label.set_markup("<b>{}</b>".format(_("History (last 50)")))
        hist_label.set_halign(Gtk.Align.START)
        right_box.append(hist_label)

        self._history_list = Gtk.ListBox()
        self._history_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._history_list.set_vexpand(True)

        hist_scrolled = Gtk.ScrolledWindow()
        hist_scrolled.set_child(self._history_list)
        hist_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        hist_scrolled.set_vexpand(True)
        right_box.append(hist_scrolled)

        # Cluster Scripts
        scripts_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        scripts_label = Gtk.Label()
        scripts_label.set_markup("<b>{}</b>".format(_("Cluster Scripts")))
        scripts_label.set_halign(Gtk.Align.START)
        scripts_label.set_hexpand(True)
        scripts_header.append(scripts_label)
        # Create/edit scripts right where they are used, instead of only in the
        # Clusters editor (the scripts list used to be read-only + Run).
        self._add_script_btn = Gtk.Button(label=_("Add Script"))
        self._add_script_btn.add_css_class("pac-primary")
        self._add_script_btn.connect("clicked", self._on_add_script)
        scripts_header.append(self._add_script_btn)
        right_box.append(scripts_header)

        # Scripts belong to a cluster, so managing them needs one selected.
        # Until then the Add button is greyed out and this hint explains why
        # (a clickable button that silently did nothing read as "dead").
        self._scripts_hint = Gtk.Label()
        self._scripts_hint.set_label(_("Select a cluster to manage its scripts"))
        self._scripts_hint.set_halign(Gtk.Align.START)
        self._scripts_hint.set_wrap(True)
        self._scripts_hint.add_css_class("dim-label")
        right_box.append(self._scripts_hint)

        self._scripts_list = Gtk.ListBox()
        self._scripts_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._scripts_list.set_vexpand(True)

        self._scripts_scrolled = Gtk.ScrolledWindow()
        self._scripts_scrolled.set_child(self._scripts_list)
        self._scripts_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._scripts_scrolled.set_vexpand(True)
        right_box.append(self._scripts_scrolled)

        content.set_end_child(right_box)

        # The PCC is deliberately not transient-for any window (D7), so it
        # cannot borrow the parent's feedback manager — give it its own toast
        # overlay instead (its toasts were silently dropped before).
        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(main_box)
        wrap_with_headerbar(self, self._toast_overlay)

    def _connect_signals(self) -> None:
        """Connect signals."""
        # Ctrl+Enter sends to selected, Ctrl+Shift+Enter sends to all.
        # Capture phase so the command text view cannot consume the key.
        key_controller = Gtk.EventControllerKey()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_controller)

        # Cluster combo change
        self._cluster_combo.connect("notify::selected", self._on_cluster_changed)

        # Stop the 5s update timer when the window closes. _close_request did
        # this but was never connected, so a closed window's timer kept firing
        # _populate_targets on a destroyed widget.
        self.connect("close-request", self._close_request)

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        """Handle key presses: Ctrl+Enter selected, Ctrl+Shift+Enter all."""
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and state & Gdk.ModifierType.CONTROL_MASK:
            if state & Gdk.ModifierType.SHIFT_MASK:
                self._on_send_all(None)
            else:
                self._on_send_selected(None)
            return True
        return False

    def _populate_targets(self) -> bool:
        """Populate the targets list with current sessions.

        Runs on a 5s timer, so it MUST preserve the user's state across
        rebuilds: the selected cluster filter and each target's checkbox. It
        used to reset the combo to "All Clusters" (before reading it back, so
        the filter was always "All") and re-create every checkbox at its
        default (checked) — the selection vanished within seconds of making
        it, including right after sending commands.
        """
        # Get current sessions
        sessions = self._session_manager.get_all_sessions()

        # Build cluster map (saved + ephemeral "Open in Cluster" groups)
        clusters = {c.id: c for c in self._config_store.all_clusters}

        # Snapshot the user's state BEFORE the rebuild wipes it.
        prev_cluster_id = self._get_selected_cluster_id()
        prev_checked = {row.session.session_id: row.is_selected for row in self._target_rows}
        prev_status = {row.session.session_id: row.status for row in self._target_rows}

        # Update cluster combo (restoring the user's selection)
        self._update_cluster_combo(clusters, sessions, prev_cluster_id)

        # Clear existing rows
        for child in iter_children(self._targets_list):
            self._targets_list.remove(child)
        self._target_rows.clear()

        # Filter by selected cluster
        selected_cluster_id = self._get_selected_cluster_id()
        filtered_sessions = []
        for session in sessions:
            ids = self._session_cluster_ids(session)
            if ids:
                if selected_cluster_id is None or selected_cluster_id in ids:
                    filtered_sessions.append(session)
            elif selected_cluster_id is None:
                filtered_sessions.append(session)

        # Sort by cluster then connection name
        def sort_key(s: SessionRecord) -> tuple[str, str]:
            cluster_name = ""
            ids = self._session_cluster_ids(s)
            if ids:
                cluster = clusters.get(ids[0])
                if cluster:
                    cluster_name = cluster.name
            return (cluster_name, s.connection.name)

        filtered_sessions.sort(key=sort_key)

        # Add target rows, restoring each checkbox the user had set (a session
        # never seen before defaults to checked).
        for session in filtered_sessions:
            cluster = None
            ids = self._session_cluster_ids(session)
            if ids:
                cluster = clusters.get(ids[0])
            row = TargetRow(session, cluster, on_status_change=self._on_target_status_change)
            if session.session_id in prev_checked:
                row.set_selected(prev_checked[session.session_id])
            if session.session_id in prev_status:
                # Restore the status too (notify=False: this is a rebuild,
                # not a real status change).
                row.set_status(prev_status[session.session_id], notify=False)
            self._targets_list.append(row)
            self._target_rows.append(row)

        # Populate scripts for selected cluster
        self._populate_scripts(selected_cluster_id, clusters)

        return True  # Continue the timer

    def _session_cluster_ids(self, session: SessionRecord) -> list[str]:
        """Cluster ids *session*'s connection belongs to: its saved
        ``cluster_ids`` plus any ephemeral ("Open in Cluster") group it joined.

        Ephemeral membership lives only on the ephemeral cluster (never in
        ``connection.cluster_ids``, which the config sync prunes against saved
        clusters), so the two lists have to be merged here.
        """
        ids = list(session.connection.cluster_ids)
        store = self._config_store
        if store is not None:
            for ephemeral in store.ephemeral_clusters:
                if session.connection.id in ephemeral.members and ephemeral.id not in ids:
                    ids.append(ephemeral.id)
        return ids

    def _update_cluster_combo(
        self,
        clusters: dict[str, Cluster],
        sessions: list[SessionRecord],
        prev_cluster_id: str | None = None,
    ) -> None:
        """Update the cluster selector combo, preserving the user's selection.

        ``prev_cluster_id`` is the cluster the user had selected (snapshotted
        before this rebuild); without it the combo snapped back to "All
        Clusters" on every 5s tick.
        """
        model = Gtk.StringList()
        model.append(_("All Clusters"))
        cluster_ids: list[str] = []  # ids for model indices 1..N, in order
        for cluster in clusters.values():
            # Only show clusters that have active sessions (saved or ephemeral)
            has_sessions = any(cluster.id in self._session_cluster_ids(s) for s in sessions)
            if has_sessions:
                model.append(cluster.name)
                cluster_ids.append(cluster.id)
        self._cluster_combo.set_model(model)
        self._cluster_ids = cluster_ids  # combo index i+1 == cluster_ids[i]
        # Restore the user's cluster selection (index 0 = "All Clusters").
        if prev_cluster_id is not None and prev_cluster_id in cluster_ids:
            self._cluster_combo.set_selected(cluster_ids.index(prev_cluster_id) + 1)
        else:
            self._cluster_combo.set_selected(0)

    def _on_cluster_changed(self, _combo: Adw.ComboRow, _param: object) -> None:
        """Cluster filter changed: refresh the scripts list for it.

        The target list itself is rebuilt by the periodic ``_populate_targets``
        tick; only the scripts list needs an immediate refresh here.
        """
        cluster_id = self._get_selected_cluster_id()
        clusters = {c.id: c for c in self._config_store.all_clusters} if self._config_store else {}
        self._populate_scripts(cluster_id, clusters)

    def _get_selected_cluster_id(self) -> str | None:
        """Get the selected cluster ID from the combo.

        Maps the selected combo index through ``_cluster_ids`` (kept in sync
        with the combo model by ``_update_cluster_combo``). It used to read the
        model back via ``ComboRow.get_item()``, which does not exist on
        Adw.ComboRow — selecting any cluster but "All" raised AttributeError
        inside the 5s timer.
        """
        selected: int = self._cluster_combo.get_selected()
        if selected == 0:
            return None
        idx = selected - 1  # combo index 0 is "All Clusters"
        cluster_id: str | None = None
        if 0 <= idx < len(self._cluster_ids):
            cluster_id = self._cluster_ids[idx]
        return cluster_id

    def _populate_scripts(self, cluster_id: str | None, clusters: dict[str, Cluster]) -> None:
        """Populate the scripts list for the selected cluster."""
        # Clear existing scripts
        for child in iter_children(self._scripts_list):
            self._scripts_list.remove(child)

        # Script management needs a selected *saved* cluster. Until one is,
        # grey out "Add Script" and show the hint; for an ephemeral ("Open in
        # Cluster") group say why scripts are unavailable instead of offering
        # an editor whose save would be lost when the group vanishes.
        ephemeral_ids = (
            {c.id for c in self._config_store.ephemeral_clusters}
            if self._config_store is not None
            else set()
        )
        is_ephemeral = cluster_id is not None and cluster_id in ephemeral_ids
        has_cluster = cluster_id is not None and cluster_id in clusters and not is_ephemeral
        if is_ephemeral:
            hint = _("Temporary clusters do not support scripts")
            tooltip = hint
        else:
            hint = _("Select a cluster to manage its scripts")
            tooltip = _("Select a cluster first")
        self._add_script_btn.set_sensitive(has_cluster)
        self._add_script_btn.set_tooltip_text("" if has_cluster else tooltip)
        self._scripts_hint.set_label(hint)
        self._scripts_hint.set_visible(not has_cluster)
        self._scripts_scrolled.set_visible(has_cluster)
        if cluster_id is None or cluster_id not in clusters or is_ephemeral:
            return

        cluster = clusters[cluster_id]

        # Add script rows
        for script in cluster.scripts:
            row = Adw.ActionRow()
            row.set_title(script.name)
            row.set_subtitle(
                _("{command} | Send on open: {send}").format(
                    command=script.command[:50] + ("…" if len(script.command) > 50 else ""),
                    send=_("Yes") if script.send_on_open else _("No"),
                )
            )

            # Run button
            run_btn = Gtk.Button(label=_("Run"))
            run_btn.add_css_class("pac-primary")
            run_btn.connect("clicked", lambda _, s=script: self._run_script(s))
            row.add_suffix(run_btn)

            # Edit / remove buttons (the script belongs to *cluster*).
            edit_btn = Gtk.Button(icon_name="document-edit-symbolic")
            edit_btn.set_tooltip_text(_("Edit script"))
            edit_btn.add_css_class("flat")
            edit_btn.connect("clicked", lambda _, s=script, c=cluster: self._on_edit_script(c, s))
            row.add_suffix(edit_btn)

            remove_btn = Gtk.Button(icon_name="user-trash-symbolic")
            remove_btn.set_tooltip_text(_("Remove script"))
            remove_btn.add_css_class("flat")
            remove_btn.add_css_class("destructive-action")
            remove_btn.connect(
                "clicked", lambda _, s=script, c=cluster: self._on_remove_script(c, s)
            )
            row.add_suffix(remove_btn)

            self._scripts_list.append(row)

    def _on_select_all(self, _btn: Gtk.Button) -> None:
        """Select all targets."""
        for row in self._target_rows:
            row._check.set_active(True)

    def _on_select_none(self, _btn: Gtk.Button) -> None:
        """Deselect all targets."""
        for row in self._target_rows:
            row._check.set_active(False)

    def _run_script(self, script: ClusterScript) -> None:
        """Run a cluster script on all members of the cluster."""
        # Get the cluster for this script
        cluster_id = self._get_selected_cluster_id()
        if not cluster_id or self._config_store is None:
            self._show_toast(_("No cluster selected"))
            return
        ephemeral_ids = {c.id for c in self._config_store.ephemeral_clusters}
        if cluster_id in ephemeral_ids:
            self._show_toast(_("Temporary clusters do not support scripts"))
            return

        cluster = None
        for c in self._config_store.all_clusters:
            if c.id == cluster_id:
                cluster = c
                break

        if not cluster:
            self._show_toast(_("Cluster not found"))
            return

        # Get all sessions for this cluster's members
        sessions = self._session_manager.get_all_sessions()
        target_sessions = []
        for session in sessions:
            if session.connection_id in cluster.members:
                target_sessions.append(session)

        if not target_sessions:
            self._show_toast(_("No active sessions for cluster members"))
            return

        # Expand variables for each member and send
        self._execute_script_on_sessions(script, target_sessions)

    # -- script management (add / edit / remove) ---------------------------

    def _selected_cluster_for_edit(self) -> Cluster | None:
        """The selected cluster, or None (with a toast) when none is selected.

        Only *saved* clusters can hold scripts: an ephemeral ("Open in
        Cluster") group exists just for its open sessions and vanishes with
        them, so a script added to it would be lost — say so instead of the
        misleading "Cluster not found".
        """
        cluster_id = self._get_selected_cluster_id()
        if cluster_id is None or self._config_store is None:
            self._show_toast(_("Select a cluster first"))
            return None
        ephemeral_ids = {c.id for c in self._config_store.ephemeral_clusters}
        if cluster_id in ephemeral_ids:
            self._show_toast(_("Temporary clusters do not support scripts"))
            return None
        for cluster in self._config_store.config.clusters:
            if cluster.id == cluster_id:
                return cluster
        self._show_toast(_("Cluster not found"))
        return None

    def _on_add_script(self, _btn: Gtk.Button) -> None:
        """Open the script editor to create a script in the selected cluster."""
        cluster = self._selected_cluster_for_edit()
        if cluster is None or self._config_store is None:
            log.debug("Add Script: no cluster selected; ignored")
            return
        log.debug("Add Script: opening editor for cluster %s", cluster.name)
        dialog = ScriptDialog(
            self,
            _("Add Script"),
            global_variables=self._config_store.config.global_variables,
        )
        dialog._on_save_callback = lambda script: self._save_new_script(cluster, script)
        dialog.present(self)

    def _on_edit_script(self, cluster: Cluster, script: ClusterScript) -> None:
        """Open the script editor pre-filled with an existing script."""
        if self._config_store is None:
            return
        dialog = ScriptDialog(
            self,
            _("Edit Script"),
            script,
            global_variables=self._config_store.config.global_variables,
        )
        dialog._on_save_callback = lambda new: self._save_updated_script(cluster, script, new)
        dialog.present(self)

    def _on_remove_script(self, cluster: Cluster, script: ClusterScript) -> None:
        """Remove a script from the cluster, after confirmation."""
        dialog = alert_dialog(
            _("Remove Script"),
            _("Are you sure you want to remove this script?"),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._remove_script_from_cluster(cluster, script)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _remove_script_from_cluster(self, cluster: Cluster, script: ClusterScript) -> None:
        if self._config_store is None:
            return
        with self._config_store.transaction():
            if script in cluster.scripts:
                cluster.scripts.remove(script)
        self._config_store.save()
        self._refresh_scripts()
        self._show_toast(_("Script '{name}' removed").format(name=script.name))

    def _save_new_script(self, cluster: Cluster, script: ClusterScript) -> None:
        if self._config_store is None:
            return
        with self._config_store.transaction():
            cluster.scripts.append(script)
        self._config_store.save()
        self._refresh_scripts()
        self._show_toast(_("Script '{name}' added").format(name=script.name))

    def _save_updated_script(
        self, cluster: Cluster, old: ClusterScript, new: ClusterScript
    ) -> None:
        if self._config_store is None:
            return
        with self._config_store.transaction():
            cluster.scripts = [new if s is old else s for s in cluster.scripts]
        self._config_store.save()
        self._refresh_scripts()
        self._show_toast(_("Script '{name}' saved").format(name=new.name))

    def _refresh_scripts(self) -> None:
        """Rebuild the scripts list for the currently selected cluster."""
        if self._config_store is None:
            return
        cluster_id = self._get_selected_cluster_id()
        clusters = {c.id: c for c in self._config_store.all_clusters}
        self._populate_scripts(cluster_id, clusters)

    def _execute_script_on_sessions(
        self, script: ClusterScript, sessions: list[SessionRecord]
    ) -> None:
        """Execute a script on multiple sessions with variable expansion per member."""
        # For send_on_open scripts, we need to wait for ready events
        # For now, execute immediately on all running sessions
        from pac_manager.ui.cluster_scripts import send_scripts_to_sessions

        send_scripts_to_sessions([script], sessions, self._config_store)

        self._show_toast(
            _("Script '{name}' sent to {count} target(s)").format(
                name=script.name, count=len(sessions)
            )
        )

    def _expand_command_for_session(self, command: str, session: SessionRecord) -> str:
        """Expand variables in command for a specific session."""
        from pac_manager.ui.cluster_scripts import expand_script_command

        return expand_script_command(command, session, self._config_store)

    def _on_send_selected(self, _btn: Gtk.Button | None) -> None:
        """Send command to selected targets."""
        self._send_command(select_all=False)

    def _on_send_all(self, _btn: Gtk.Button | None) -> None:
        """Send command to all targets."""
        self._send_command(select_all=True)

    def _send_command(self, select_all: bool) -> None:
        """Send the command to selected or all targets."""
        buffer = self._command_view.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True).strip()

        if not text:
            self._show_toast(_("Command is empty"))
            return

        # Get targets
        targets = []
        for row in self._target_rows:
            if select_all or row.is_selected:
                targets.append(row)

        if not targets:
            self._show_toast(_("No targets selected"))
            return

        # Check for dangerous command
        if is_dangerous_command(text):
            self._show_danger_confirmation(text, targets)
            return

        # Send to all targets
        self._execute_send(targets, text)

    def _show_danger_confirmation(self, command: str, targets: list[TargetRow]) -> None:
        """Confirm a dangerous command before sending it (plan §7.8)."""
        dialog = alert_dialog(
            _("Dangerous Command Detected"),
            _(
                "The command matches a dangerous pattern. "
                "Are you sure you want to send this to {count} target(s)?"
            ).format(count=len(targets)),
            [("cancel", _("Cancel")), ("send_anyway", _("Send Anyway"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="send_anyway",
        )

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "send_anyway" and targets:
                self._execute_send(targets, command)

        dialog.connect("response", on_response)
        dialog.present(self)

    def _execute_send(self, targets: list[TargetRow], command: str) -> None:
        """Execute the send to targets."""
        # Add to history
        self._add_to_history(command, len(targets))

        # Send to each target
        for row in targets:
            session = row.session
            if session.client and session.client.is_running:
                # Send command + newline
                full_cmd = command
                if not full_cmd.endswith("\n"):
                    full_cmd += "\n"
                session.client.write(full_cmd.encode("utf-8"))
                row.set_status(_("Sent"))
            else:
                row.set_status(_("Not connected"))

        self._show_toast(_("Command sent to {count} target(s)").format(count=len(targets)))

    def _add_to_history(self, command: str, target_count: int) -> None:
        """Add command to history."""
        entry = PCCHistoryEntry(
            command=command,
            timestamp=datetime.now(),
            target_count=target_count,
        )
        self._history.insert(0, entry)
        if len(self._history) > 50:
            self._history = self._history[:50]
        self._update_history_list()

    def _update_history_list(self) -> None:
        """Update the history list view."""
        for child in iter_children(self._history_list):
            self._history_list.remove(child)

        for entry in self._history:
            row = Adw.ActionRow()
            row.set_title(entry.command[:80] + ("..." if len(entry.command) > 80 else ""))
            row.set_subtitle(
                _("Sent to {count} target(s) at {time}").format(
                    count=entry.target_count,
                    time=entry.timestamp.strftime("%H:%M:%S"),
                )
            )
            # Click to reuse
            row.set_activatable(True)
            row.connect("activated", self._on_history_activated, entry.command)
            self._history_list.append(row)

    def _on_history_activated(self, _row: Adw.ActionRow, command: str) -> None:
        """Load command from history into editor."""
        buffer = self._command_view.get_buffer()
        buffer.set_text(command)

    def _on_target_status_change(self, session_id: str, status: str) -> None:
        """Handle target status change."""
        # Could update UI here if needed
        pass

    def _show_toast(self, message: str) -> None:
        """Show a toast message in the PCC's own overlay.

        The PCC is not transient-for any window, so it has no parent feedback
        manager to borrow; it wraps its content in its own ``Adw.ToastOverlay``
        (see ``_build_ui``). The old code read ``get_transient_for()``, which
        is always ``None`` here, so every PCC toast was silently dropped.
        """
        overlay = getattr(self, "_toast_overlay", None)
        if overlay is None:
            return
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        overlay.add_toast(toast)

    def _close_request(self, *_args: object) -> bool:
        """Handle window close request: stop the update timer, allow close.

        Takes *args because the close-request signal passes the window.
        """
        if self._update_timer:
            GLib.source_remove(self._update_timer)
            self._update_timer = 0
        _forget_pcc_window(self)
        return False  # Allow close


# The PCC is an operational tool that the user reopens repeatedly while
# working; a new window on every open left several stale copies behind
# (HANDOFF 2026-12-18, item 4).  Keep at most one instance; _close_request
# clears it so the next open creates a fresh window.
_pcc_window: PCCWindow | None = None


def _forget_pcc_window(window: PCCWindow) -> None:
    global _pcc_window
    if _pcc_window is window:
        _pcc_window = None


def show_pcc_window(
    parent: Gtk.Window,
    session_manager: SessionManager,
    config_store: ConfigStore,
) -> None:
    """Show the Power Cluster Controller window, reusing it when already open."""
    global _pcc_window

    existing = _pcc_window
    if (
        existing is not None
        and existing.get_visible()
        and existing._config_store is config_store
        and existing._session_manager is session_manager
    ):
        existing.present()
        return

    window = PCCWindow(parent, session_manager, config_store)
    _pcc_window = window
    window.present()
