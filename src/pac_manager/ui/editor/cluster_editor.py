"""Cluster editor (P7-04).

Provides a dialog for creating and editing clusters with
name, members multi-select, variables, and scripts.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from gettext import gettext as _
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.model import (  # noqa: E402
    Cluster,
    ClusterScript,
    Variable,
)
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
    configure_dialog,
    present_dialog,
    wrap_with_headerbar,
)
from pac_manager.ui.script_editor import ScriptEditor  # noqa: E402
from pac_manager.ui.variable_insert import (  # noqa: E402
    TokenSection,
    variable_sections,
)
from pac_manager.ui.widgets import iter_children, set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


def _scrolled_content(content: Gtk.Widget) -> Gtk.ScrolledWindow:
    """Wrap *content* so tall cluster forms scroll instead of growing.

    The cluster windows list every connection and every variable/script as
    ``Adw.ActionRow``s.  Without a scroll container their combined natural
    height makes the window taller than the screen with no scrollbar, so the
    content is always scrolled inside the available window area.
    """
    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scrolled.set_vexpand(True)
    scrolled.set_child(content)
    return scrolled


@dataclass
class ClusterEditData:
    """Data for a cluster being edited."""

    cluster: Cluster
    is_new: bool = False


class ClusterEditor(Adw.Window):  # type: ignore[misc]
    """Cluster editor window (regular, resizable; was a fixed-size dialog)."""

    def __init__(
        self,
        parent: Gtk.Window,
        config_store: ConfigStore,
        clusters: list[Cluster],
        connections: list[Any],  # list of Connection entities for member selection
        on_save: Callable[[list[Cluster]], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_title(_("Clusters"))

        self._config_store = config_store
        self._original_clusters = clusters
        self._connections = connections
        self._on_save_callback: Callable[[list[Cluster]], None] | None = on_save
        self._dirty = False

        # Working copy of clusters
        self._clusters = [
            Cluster(
                id=c.id,
                name=c.name,
                variables=[
                    Variable(name=v.name, value=v.value, secret=v.secret, description=v.description)
                    for v in c.variables
                ],
                members=list(c.members),
                scripts=[
                    ClusterScript(name=s.name, command=s.command, send_on_open=s.send_on_open)
                    for s in c.scripts
                ],
            )
            for c in clusters
        ]

        self._build_ui()
        close_on_escape(self)
        self._populate_clusters()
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
        title.set_markup("<b><big>{}</big></b>".format(_("Clusters")))
        title.set_halign(Gtk.Align.START)
        content.append(title)

        # Description
        desc = Gtk.Label()
        desc.set_label(
            _(
                "Define groups of connections that can be opened together "
                "or receive broadcast input. Each cluster can have its own "
                "variables and scripts."
            )
        )
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        content.append(desc)

        # Clusters list
        self._clusters_group = Adw.PreferencesGroup()
        self._clusters_group.set_title(_("Clusters"))
        self._clusters_group.set_description(_("Clusters group connections for batch operations"))

        # Add cluster button
        self._add_cluster_btn = Gtk.Button(label=_("Add Cluster"))
        self._add_cluster_btn.add_css_class("pac-primary")
        self._add_cluster_btn.connect("clicked", self._on_add_cluster)
        self._clusters_group.add(self._add_cluster_btn)

        # Clusters list
        self._clusters_list = Gtk.ListBox()
        self._clusters_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._clusters_group.add(self._clusters_list)

        content.append(self._clusters_group)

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

        wrap_with_headerbar(self, _scrolled_content(content))

    def _connect_signals(self) -> None:
        """Connect signals for dirty tracking."""
        pass

    def _mark_dirty(self) -> None:
        """Mark the form as dirty."""
        self._dirty = True
        self._save_btn.set_sensitive(True)

    def _populate_clusters(self) -> None:
        """Populate the clusters list."""
        # Clear existing
        for child in iter_children(self._clusters_list):
            self._clusters_list.remove(child)

        for i, cluster in enumerate(self._clusters):
            self._add_cluster_row(cluster, i)

    def _add_cluster_row(self, cluster: Cluster, index: int) -> None:
        """Add a cluster row to the list."""
        row = Adw.ActionRow()
        row.set_title(cluster.name)
        row.set_subtitle(
            _("{count} members, {vars} variables, {scripts} scripts").format(
                count=len(cluster.members),
                vars=len(cluster.variables),
                scripts=len(cluster.scripts),
            )
        )

        # Move up button
        move_up_btn = Gtk.Button(icon_name="go-up-symbolic")
        move_up_btn.set_tooltip_text(_("Move up"))
        move_up_btn.connect("clicked", lambda _, c=cluster: self._on_move_cluster_up(c))
        row.add_suffix(move_up_btn)

        # Move down button
        move_down_btn = Gtk.Button(icon_name="go-down-symbolic")
        move_down_btn.set_tooltip_text(_("Move down"))
        move_down_btn.connect("clicked", lambda _, c=cluster: self._on_move_cluster_down(c))
        row.add_suffix(move_down_btn)

        # Edit button
        edit_btn = Gtk.Button(icon_name="edit-symbolic")
        edit_btn.set_tooltip_text(_("Edit cluster"))
        edit_btn.connect("clicked", lambda _, c=cluster: self._on_edit_cluster(c))
        row.add_suffix(edit_btn)

        # Remove button
        remove_btn = Gtk.Button(icon_name="list-remove-symbolic")
        remove_btn.add_css_class("destructive-action")
        remove_btn.set_tooltip_text(_("Remove cluster"))
        remove_btn.connect("clicked", lambda _, c=cluster: self._on_remove_cluster(c))
        row.add_suffix(remove_btn)

        self._clusters_list.append(row)

    def _on_add_cluster(self, _button: Gtk.Button) -> None:
        """Add a new cluster (independent, non-modal editor window)."""
        dialog = ClusterDialog(
            self, _("Add Cluster"), self._connections, config_store=self._config_store
        )
        dialog._on_save_callback = self._on_cluster_dialog_saved
        dialog.present()

    def _on_edit_cluster(self, cluster: Cluster) -> None:
        """Edit an existing cluster (independent, non-modal editor window)."""
        dialog = ClusterDialog(
            self, _("Edit Cluster"), self._connections, cluster, config_store=self._config_store
        )
        dialog._on_save_callback = self._on_cluster_dialog_saved
        dialog.present()

    def _on_cluster_dialog_saved(self, cluster: Cluster) -> None:
        """Apply one cluster saved from ``ClusterDialog`` to the working copy."""
        for index, existing in enumerate(self._clusters):
            if existing.id == cluster.id:
                self._clusters[index] = cluster
                break
        else:
            self._clusters.append(cluster)
        self._populate_clusters()
        self._mark_dirty()

    def _on_remove_cluster(self, cluster: Cluster) -> None:
        """Remove a cluster with confirmation."""
        dialog = alert_dialog(
            _("Remove Cluster"),
            _("Are you sure you want to remove this cluster?"),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._clusters.remove(cluster)
                self._populate_clusters()
                self._mark_dirty()

        dialog.connect("response", on_response)
        present_dialog(dialog, self)

    def _on_move_cluster_up(self, cluster: Cluster) -> None:
        """Move a cluster up in the list."""
        clusters = self._clusters
        idx = clusters.index(cluster)
        if idx > 0:
            clusters[idx], clusters[idx - 1] = clusters[idx - 1], clusters[idx]
            self._populate_clusters()
            self._mark_dirty()

    def _on_move_cluster_down(self, cluster: Cluster) -> None:
        """Move a cluster down in the list."""
        clusters = self._clusters
        idx = clusters.index(cluster)
        if idx < len(clusters) - 1:
            clusters[idx], clusters[idx + 1] = clusters[idx + 1], clusters[idx]
            self._populate_clusters()
            self._mark_dirty()

    def _on_save(self, _button: Gtk.Button) -> None:
        """Handle save button click."""
        if self._on_save_callback:
            self._on_save_callback(self._clusters)
        self.close()


class ClusterDialog(Adw.Window):  # type: ignore[misc]
    """Independent, non-modal window for adding/editing a single cluster."""

    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        connections: list[Any],
        cluster: Cluster | None = None,
        *,
        config_store: ConfigStore | None = None,
    ) -> None:
        super().__init__()
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_title(title)

        self._connections = connections
        self._config_store = config_store
        self._original_cluster = cluster
        self._is_new = cluster is None
        self._on_save_callback: Callable[[Cluster], None] | None = None

        # Working copy
        if cluster:
            self._cluster = Cluster(
                id=cluster.id,
                name=cluster.name,
                variables=[
                    Variable(name=v.name, value=v.value, secret=v.secret, description=v.description)
                    for v in cluster.variables
                ],
                members=list(cluster.members),
                scripts=[
                    ClusterScript(name=s.name, command=s.command, send_on_open=s.send_on_open)
                    for s in cluster.scripts
                ],
            )
        else:
            import uuid

            # Draft starts with a translatable placeholder the user replaces;
            # Cluster requires a non-empty name, so name="" raised
            # ValidationError and "Add Cluster" crashed on open (the sibling
            # Connection/Group editors use the same placeholder pattern).
            self._cluster = Cluster(
                id=uuid.uuid4().hex,
                name=_("New Cluster"),
                variables=[],
                members=[],
                scripts=[],
            )

        self._build_ui()
        close_on_escape(self)
        self._populate_form()

    def _build_ui(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Name
        self._name_entry = Adw.EntryRow()
        self._name_entry.set_title(_("Name"))
        set_placeholder(self._name_entry, _("Display name for the cluster"))
        content.append(self._name_entry)

        # Members selection
        self._members_group = Adw.PreferencesGroup()
        self._members_group.set_title(_("Members"))
        self._members_group.set_description(_("Select connections to include in this cluster"))

        # Members list with checkboxes and a search filter (the list can hold
        # every saved connection, so finding one by hand did not scale).
        self._member_search = Gtk.SearchEntry()
        set_placeholder(self._member_search, _("Search connections…"))
        self._member_search.connect("changed", self._on_member_search_changed)
        self._members_group.add(self._member_search)

        self._members_list = Gtk.ListBox()
        self._members_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._member_rows: dict[str, Gtk.CheckButton] = {}
        self._member_row_widgets: dict[str, Adw.ActionRow] = {}
        self._member_connections: dict[str, Any] = {}

        for conn in self._connections:
            row = Adw.ActionRow()
            row.set_title(conn.name)
            row.set_subtitle(conn.host or _("(local)"))

            check = Gtk.CheckButton()
            check.connect(
                "toggled", lambda btn, c=conn: self._on_member_toggled(c, btn.get_active())
            )
            row.add_suffix(check)
            row.set_activatable_widget(check)

            self._member_rows[conn.id] = check
            self._member_row_widgets[conn.id] = row
            self._member_connections[conn.id] = conn
            self._members_list.append(row)

        self._members_group.add(self._members_list)
        content.append(self._members_group)

        # Variables
        self._variables_group = Adw.PreferencesGroup()
        self._variables_group.set_title(_("Variables"))
        self._variables_group.set_description(
            _("Cluster-specific variables (override global/connection variables)")
        )

        self._add_var_btn = Gtk.Button(label=_("Add Variable"))
        self._add_var_btn.connect("clicked", self._on_add_variable)
        self._variables_group.add(self._add_var_btn)

        self._variables_list = Gtk.ListBox()
        self._variables_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._variables_group.add(self._variables_list)

        content.append(self._variables_group)

        # Scripts
        self._scripts_group = Adw.PreferencesGroup()
        self._scripts_group.set_title(_("Scripts"))
        self._scripts_group.set_description(
            _("Named commands that can be broadcast to all cluster members")
        )

        self._add_script_btn = Gtk.Button(label=_("Add Script"))
        self._add_script_btn.connect("clicked", self._on_add_script)
        self._scripts_group.add(self._add_script_btn)

        self._scripts_list = Gtk.ListBox()
        self._scripts_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._scripts_group.add(self._scripts_list)

        content.append(self._scripts_group)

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

        wrap_with_headerbar(self, _scrolled_content(content))

    def _populate_form(self) -> None:
        """Populate form with cluster data."""
        cluster = self._cluster

        self._name_entry.set_text(cluster.name)

        # Update member checkboxes
        for conn_id, check in self._member_rows.items():
            check.set_active(conn_id in cluster.members)

        # Populate variables
        self._populate_variables()
        self._populate_scripts()

    def _populate_variables(self) -> None:
        """Populate variables list."""
        for child in iter_children(self._variables_list):
            self._variables_list.remove(child)

        for var in self._cluster.variables:
            self._add_variable_row(var)

    def _populate_scripts(self) -> None:
        """Populate scripts list."""
        for child in iter_children(self._scripts_list):
            self._scripts_list.remove(child)

        for script in self._cluster.scripts:
            self._add_script_row(script)

    def _on_member_toggled(self, conn: Any, active: bool) -> None:
        """Handle member checkbox toggle."""
        if active:
            if conn.id not in self._cluster.members:
                self._cluster.members.append(conn.id)
        else:
            if conn.id in self._cluster.members:
                self._cluster.members.remove(conn.id)
        self._mark_dirty()

    def _on_member_search_changed(self, entry: Gtk.SearchEntry) -> None:
        """Filter the member list by connection name or host."""
        text = entry.get_text().strip().casefold()
        for conn_id, row in self._member_row_widgets.items():
            conn = self._member_connections[conn_id]
            haystack = f"{conn.name} {conn.host or ''}".casefold()
            row.set_visible(not text or text in haystack)

    def _on_add_variable(self, _button: Gtk.Button) -> None:
        """Add a new variable."""
        dialog = VariableDialog(self, _("Add Variable"))
        dialog._on_save_callback = self._on_variable_dialog_saved
        dialog.present(self)

    def _on_add_script(self, _button: Gtk.Button) -> None:
        """Add a new script."""
        dialog = ScriptDialog(self, _("Add Script"), global_variables=self._global_variables)
        dialog._on_save_callback = self._on_script_dialog_saved
        dialog.present(self)

    @property
    def _global_variables(self) -> list[Variable]:
        """Global variables for script token completion (empty without a store)."""
        if self._config_store is None:
            return []
        return list(self._config_store.config.global_variables)

    def _on_variable_dialog_saved(self, var: Variable) -> None:
        """Apply a variable saved from ``VariableDialog`` (add)."""
        self._cluster.variables = [v for v in self._cluster.variables if v.name != var.name]
        self._cluster.variables.append(var)
        self._populate_variables()
        self._mark_dirty()

    def _on_script_dialog_saved(self, script: ClusterScript) -> None:
        """Apply a script saved from ``ScriptDialog`` (add)."""
        self._cluster.scripts = [s for s in self._cluster.scripts if s.name != script.name]
        self._cluster.scripts.append(script)
        self._populate_scripts()
        self._mark_dirty()

    def _add_variable_row(self, var: Variable) -> None:
        """Add a variable row to the list."""
        row = Adw.ActionRow()
        row.set_title(var.name)
        row.set_subtitle(
            _("{value} | Secret: {secret}").format(
                value=var.value if not var.secret else _("(hidden)"),
                secret=_("Yes") if var.secret else _("No"),
            )
        )

        edit_btn = Gtk.Button(icon_name="edit-symbolic")
        edit_btn.set_tooltip_text(_("Edit variable"))
        edit_btn.connect("clicked", lambda _, v=var: self._on_edit_variable(v))
        row.add_suffix(edit_btn)

        remove_btn = Gtk.Button(icon_name="list-remove-symbolic")
        remove_btn.add_css_class("destructive-action")
        remove_btn.set_tooltip_text(_("Remove variable"))
        remove_btn.connect("clicked", lambda _, v=var: self._on_remove_variable(v))
        row.add_suffix(remove_btn)

        self._variables_list.append(row)

    def _on_edit_variable(self, var: Variable) -> None:
        """Edit a variable."""
        dialog = VariableDialog(self, _("Edit Variable"), var)

        def on_saved(saved: Variable) -> None:
            self._cluster.variables = [v for v in self._cluster.variables if v is not var]
            self._cluster.variables.append(saved)
            self._populate_variables()
            self._mark_dirty()

        dialog._on_save_callback = on_saved
        dialog.present(self)

    def _on_remove_variable(self, var: Variable) -> None:
        """Remove a variable with confirmation."""
        dialog = alert_dialog(
            _("Remove Variable"),
            _("Are you sure you want to remove this variable?"),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._cluster.variables.remove(var)
                self._populate_variables()
                self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _add_script_row(self, script: ClusterScript) -> None:
        """Add a script row to the list."""
        row = Adw.ActionRow()
        row.set_title(script.name)
        row.set_subtitle(
            _("{command} | Send on open: {send}").format(
                command=script.command[:50] + ("…" if len(script.command) > 50 else ""),
                send=_("Yes") if script.send_on_open else _("No"),
            )
        )

        edit_btn = Gtk.Button(icon_name="edit-symbolic")
        edit_btn.set_tooltip_text(_("Edit script"))
        edit_btn.connect("clicked", lambda _, s=script: self._on_edit_script(s))
        row.add_suffix(edit_btn)

        remove_btn = Gtk.Button(icon_name="list-remove-symbolic")
        remove_btn.add_css_class("destructive-action")
        remove_btn.set_tooltip_text(_("Remove script"))
        remove_btn.connect("clicked", lambda _, s=script: self._on_remove_script(s))
        row.add_suffix(remove_btn)

        self._scripts_list.append(row)

    def _on_edit_script(self, script: ClusterScript) -> None:
        """Edit a script."""
        dialog = ScriptDialog(
            self,
            _("Edit Script"),
            script,
            global_variables=self._global_variables,
        )

        def on_saved(saved: ClusterScript) -> None:
            self._cluster.scripts = [s for s in self._cluster.scripts if s is not script]
            self._cluster.scripts.append(saved)
            self._populate_scripts()
            self._mark_dirty()

        dialog._on_save_callback = on_saved
        dialog.present(self)

    def _on_remove_script(self, script: ClusterScript) -> None:
        """Remove a script with confirmation."""
        dialog = alert_dialog(
            _("Remove Script"),
            _("Are you sure you want to remove this script?"),
            [("cancel", _("Cancel")), ("remove", _("Remove"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="remove",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self._cluster.scripts.remove(script)
                self._populate_scripts()
                self._mark_dirty()

        dialog.connect("response", on_response)
        dialog.present(self)

    def _mark_dirty(self) -> None:
        """Mark the form as dirty."""
        self._dirty = True
        self._save_btn.set_sensitive(True)

    def _on_save(self, _button: Gtk.Button) -> None:
        """Save the cluster."""
        name = self._name_entry.get_text().strip()
        if not name:
            self._show_error(_("Name is required"))
            return

        # Build the cluster from form data
        cluster = Cluster(
            id=self._cluster.id,
            name=name,
            variables=list(self._cluster.variables),
            members=list(self._cluster.members),
            scripts=list(self._cluster.scripts),
        )

        if self._on_save_callback:
            self._on_save_callback(cluster)

        self.close()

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


class VariableDialog(Adw.Dialog):  # type: ignore[misc]
    """Dialog for adding/editing a cluster variable."""

    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        var: Variable | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 400, 300)
        self.set_title(title)

        self._original_var = var
        self._is_new = var is None
        self._on_save_callback: Callable[[Variable], None] | None = None

        if var:
            self._var = Variable(
                name=var.name,
                value=var.value,
                secret=var.secret,
                description=var.description,
            )
        else:
            # Draft placeholder (the model requires a non-empty name, so
            # name="" crashed the dialog on open — same fix as the
            # Connection/Group/Cluster editors). _on_save reads the form and
            # validates, so the placeholder is only a seed for the entry.
            self._var = Variable(name=_("New Variable"), value="", secret=False, description="")

        self._build_ui()
        self._populate_form()

    def _build_ui(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Adw rows live in a preferences group (its list box), never the
        # plain content box.
        group = Adw.PreferencesGroup()
        content.append(group)

        # Name
        self._name_entry = Adw.EntryRow()
        self._name_entry.set_title(_("Name"))
        set_placeholder(self._name_entry, _("Variable name"))
        group.add(self._name_entry)

        # Value
        self._value_entry = Adw.EntryRow()
        self._value_entry.set_title(_("Value"))
        set_placeholder(self._value_entry, _("Variable value"))
        group.add(self._value_entry)

        # Secret
        self._secret_switch = Adw.SwitchRow()
        self._secret_switch.set_title(_("Secret"))
        self._secret_switch.set_subtitle(_("Store value in secret store"))
        group.add(self._secret_switch)

        # Description
        self._desc_entry = Adw.EntryRow()
        self._desc_entry.set_title(_("Description"))
        set_placeholder(self._desc_entry, _("Optional description"))
        group.add(self._desc_entry)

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
        var = self._var
        self._name_entry.set_text(var.name)
        self._value_entry.set_text(var.value)
        self._secret_switch.set_active(var.secret)
        self._desc_entry.set_text(var.description)

    def _on_save(self, _button: Gtk.Button) -> None:
        name = self._name_entry.get_text().strip()
        if not name:
            self._show_error(_("Name is required"))
            return

        value = self._value_entry.get_text()
        secret = self._secret_switch.get_active()
        description = self._desc_entry.get_text()

        var = Variable(
            name=name,
            value=value,
            secret=secret,
            description=description,
        )

        if self._on_save_callback:
            self._on_save_callback(var)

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


class ScriptDialog(Adw.Dialog):  # type: ignore[misc]
    """Dialog for adding/editing a cluster script."""

    def __init__(
        self,
        parent: Gtk.Window,
        title: str,
        script: ClusterScript | None = None,
        global_variables: Sequence[Variable] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 720, 560)
        self.set_title(title)

        self._original_script = script
        # P5-13: cluster scripts are expanded per member session with the
        # global variables (plan §9.1); the member connection's own variables
        # are not known at edit time, so no <V:> names are offered.
        self._tokens: list[TokenSection] = variable_sections(None, global_variables or [])
        self._is_new = script is None
        self._on_save_callback: Callable[[ClusterScript], None] | None = None

        if script:
            self._script = ClusterScript(
                name=script.name,
                command=script.command,
                send_on_open=script.send_on_open,
            )
        else:
            # Draft placeholders: ClusterScript requires non-empty name AND
            # command, so empty drafts crashed the dialog on open. "echo TODO"
            # is a harmless shell no-op if saved unedited; _on_save reads the
            # form and validates both fields.
            self._script = ClusterScript(
                name=_("New Script"), command="echo TODO", send_on_open=False
            )

        self._build_ui()
        self._populate_form()

    def _build_ui(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Adw rows live in a preferences group (its list box), never the
        # plain content box.
        name_group = Adw.PreferencesGroup()
        content.append(name_group)

        # Name
        self._name_entry = Adw.EntryRow()
        self._name_entry.set_title(_("Name"))
        set_placeholder(self._name_entry, _("Script name"))
        name_group.add(self._name_entry)

        # Command: a rich GtkSourceView-backed editor (with a plain
        # Gtk.TextView fallback when the GtkSourceView typelib is absent).
        # P5-13: cluster script commands are expanded at run time, so the
        # editor offers the global-variable tokens and token completion.
        self._editor = ScriptEditor(
            self._tokens,
            placeholder=_("Command to send to cluster members"),
        )
        self._editor.set_vexpand(True)
        content.append(self._editor)

        # Send on open
        options_group = Adw.PreferencesGroup()
        content.append(options_group)
        self._send_on_open_switch = Adw.SwitchRow()
        self._send_on_open_switch.set_title(_("Send on Open"))
        self._send_on_open_switch.set_subtitle(
            _("Automatically send this script when cluster is opened")
        )
        options_group.add(self._send_on_open_switch)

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
        script = self._script
        self._name_entry.set_text(script.name)
        self._editor.set_text(script.command)
        self._send_on_open_switch.set_active(script.send_on_open)

    def _on_save(self, _button: Gtk.Button) -> None:
        name = self._name_entry.get_text().strip()
        if not name:
            self._show_error(_("Name is required"))
            return

        command = self._editor.get_text()
        if not command.strip():
            self._show_error(_("Command is required"))
            return

        send_on_open = self._send_on_open_switch.get_active()

        script = ClusterScript(
            name=name,
            command=command,
            send_on_open=send_on_open,
        )

        if self._on_save_callback:
            self._on_save_callback(script)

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


def show_cluster_editor(
    parent: Gtk.Window,
    config_store: ConfigStore,
    clusters: list[Cluster],
    connections: list[Any],
    on_save: Callable[[list[Cluster]], None] | None = None,
) -> None:
    """Show the Cluster editor as an independent, non-modal window."""
    editor = ClusterEditor(parent, config_store, clusters, connections, on_save)
    editor.present()
