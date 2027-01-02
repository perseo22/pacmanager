"""Connection tree view built on Gtk.ListView (P2-03).

Displays the connection tree with groups, expand/collapse, icons, color dots,
and running badges. The hierarchy is flattened by hand into a ``Gio.ListStore``
(via ``Gtk.FilterListModel`` + ``Gtk.MultiSelection``) rather than using
``Gtk.TreeListModel``: the flat model is what keeps the search filter and
drag-and-drop simple. Expand/collapse state is tracked per group in
``_expanded_groups``. (An earlier revision of this docstring claimed
``Gtk.TreeListModel`` was used; it never was.)
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING, Any, ClassVar

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from pac_manager.core.model import Connection, Entity, Group  # noqa: E402
from pac_manager.ui import menus  # noqa: E402
from pac_manager.ui.dialog_utils import EntryDialog, alert_dialog  # noqa: E402
from pac_manager.ui.widgets import set_placeholder  # noqa: E402
from pac_manager.ui.widgets.icon_color_picker import (  # noqa: E402
    icon_available,
    make_color_dot,
    parse_color,
    set_dot_color,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.tree import Tree

log = logging.getLogger(__name__)

#: Delay before a single click on a cluster row expands/collapses it, so a
#: double click (which opens the cluster) can cancel it. A double click fires
#: ``n_press == 1`` first, hence the deferral. ~a typical double-click window.
CLUSTER_CLICK_DELAY_MS = 250


class TreeItem(GObject.Object):  # type: ignore[misc]
    """A single item in the flattened tree list store."""

    def __init__(
        self,
        entity: Entity,
        *,
        depth: int = 0,
        expanded: bool = True,
        is_running: bool = False,
        running_count: int = 0,
    ) -> None:
        super().__init__()
        self._entity = entity
        self._depth = depth
        self._expanded = expanded
        self._is_running = is_running
        self._running_count = running_count

    @property
    def entity(self) -> Entity:
        return self._entity

    @property
    def depth(self) -> int:
        return self._depth

    @property
    def expanded(self) -> bool:
        return self._expanded

    @expanded.setter
    def expanded(self, value: bool) -> None:
        self._expanded = value

    @property
    def is_group(self) -> bool:
        return isinstance(self._entity, Group)

    @property
    def is_connection(self) -> bool:
        return isinstance(self._entity, Connection)

    @property
    def name(self) -> str:
        return self._entity.name

    @property
    def icon(self) -> str | None:
        return self._entity.icon

    @property
    def color(self) -> str | None:
        return self._entity.color

    @property
    def is_running(self) -> bool:
        return self._is_running

    @property
    def running_count(self) -> int:
        return self._running_count

    def set_running(self, running: bool, count: int = 0) -> None:
        # Note: no GObject notify here — these are plain Python properties,
        # not declared GObject properties. The containing ConnectionTreeView
        # emits ``items_changed`` so the ListView rebinds the row.
        self._is_running = running
        self._running_count = count

    def set_expanded(self, value: bool) -> None:
        # Callers refresh the view immediately after toggling expansion.
        self._expanded = value


class ConnectionTreeView(Gtk.ListView):  # type: ignore[misc]
    """A Gtk.ListView displaying the connection tree with expand/collapse."""

    __gsignals__: ClassVar[dict[str, tuple[Any, ...]]] = {
        "entity-activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "filter-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(
        self,
        tree: Tree,
        actions: Gio.ActionMap,
        config_store: ConfigStore | None = None,
    ) -> None:
        super().__init__()
        self._tree = tree
        self._actions = actions
        self._config_store = config_store
        self._store = Gio.ListStore.new(TreeItem)
        self._filter_model = Gtk.FilterListModel.new(self._store, None)
        self._selection_model = Gtk.MultiSelection.new(self._filter_model)
        self._factory = Gtk.SignalListItemFactory()

        # Store expanded state per group id. _expanded_groups is the SINGLE
        # source of truth for what _add_children renders; it is lazily seeded
        # from each group's persisted `entity.expanded` the first time that
        # group is visited (tracked in _seeded_groups), so user collapses are
        # not undone by a refresh. (Before, _add_children OR'd entity.expanded
        # in and the toggles wrote a transient TreeItem field that the next
        # refresh discarded — groups could not be collapsed at all.)
        self._expanded_groups: set[str] = set()
        self._seeded_groups: set[str] = set()
        self._expand_persist_id: int | None = None

        # Filter state
        self._filter_text: str = ""
        self._filter_scope_all: bool = True  # True = all, False = current group only

        # Drag and drop state
        self._drag_source: Gtk.DragSource | None = None
        self._drop_target: Gtk.DropTarget | None = None
        self._drag_pos: int = -1
        self._drag_data: bytes | None = None
        self._drop_highlight_pos: int = -1
        self._drop_indicator_widget: Gtk.Widget | None = None
        self._auto_expand_id: int | None = None
        self._auto_expand_group_id: str | None = None

        self._setup_factory()
        self._setup_model()
        self._setup_dnd()
        self._populate()

        self.set_model(self._selection_model)
        self.set_factory(self._factory)
        self.set_show_separators(False)

        # Keyboard navigation. Capture phase: clicking a row makes GTK focus
        # the row's internal GtkListItemWidget, and key events targeting it
        # are not delivered to bubble-phase controllers on the ListView — so
        # Enter/arrows did nothing after a click. Capture runs before the
        # focused row handles the key.
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(controller)

        # Right-click context menu
        gesture = Gtk.GestureClick.new()
        gesture.set_button(3)
        gesture.connect("released", self._on_right_click)
        self.add_controller(gesture)

        # Click handling: single click selects the pressed row (deterministic —
        # GtkListView's own click selection races with this gesture and used to
        # leave clicks unselected while the one-shot initial focus pinned the
        # selection to the first connection); double click connects/toggles.
        gesture_dbl = Gtk.GestureClick.new()
        gesture_dbl.connect("pressed", self._on_click)
        self.add_controller(gesture_dbl)

        # Focus handling
        self.connect("notify::focus-within", self._on_focus_changed)

        # One-shot initial focus: on first map, select the first connection and
        # focus the tree so Enter (and a visible selection) work from launch.
        # Before this the tree had neither focus nor a selection at startup, so
        # Enter did nothing until the user happened to click a row first.
        self._initial_focus_done = False
        self.connect("map", self._on_first_map_initial_focus)

        # Subscribe to config store changes
        if self._config_store is not None:
            self._unsubscribe = self._config_store.subscribe(self._on_config_changed)
        else:
            self._unsubscribe = lambda: None

    def _on_first_map_initial_focus(self, _widget: Gtk.Widget) -> None:
        """First map: defer the initial select+focus to an idle (see __init__)."""
        if self._initial_focus_done:
            return
        self._initial_focus_done = True
        GLib.idle_add(self._do_initial_focus)

    def _do_initial_focus(self) -> bool:
        """Select the first connection row and focus the tree (one-shot).

        Gives Enter a target and a visible selection from launch. Skipped
        silently when there are no connections; never re-runs, so a later
        focus change (e.g. a terminal grabbing focus) is not overridden.
        """
        try:
            n = self._selection_model.get_n_items()
            for pos in range(n):
                item = self._get_item_at(pos)
                if item is not None and item.is_connection:
                    self._selection_model.unselect_all()
                    self._selection_model.select_item(pos)
                    break
            self.grab_focus()
        except Exception:
            log.debug("initial tree focus/selection failed", exc_info=True)
        return False

    def _on_config_changed(self, store: ConfigStore) -> None:
        """Handle configuration changes - refresh tree incrementally."""
        # Use idle_add to run on main loop after the change is processed
        GLib.idle_add(self._incremental_refresh)

    def _incremental_refresh(self) -> bool:
        """Refresh the tree incrementally, preserving expansion and selection."""
        # _expanded_groups is the persistent source of truth for expansion
        # (maintained by the toggle paths + lazy seeding in _add_children).
        # Do NOT rebuild it from the visible store: groups nested under a
        # collapsed parent are not in the store, so a rebuild would drop them
        # and lose their expansion state when the parent is reopened.

        # Save selection
        selected_ids = self._get_selected_entity_ids()

        # Repopulate
        self._populate()

        # Restore selection
        self._restore_selection(selected_ids)

        # Schedule expanded state persistence
        self._schedule_expand_persist()
        return False  # Remove idle callback

    def _schedule_expand_persist(self) -> None:
        """Debounced persistence of expanded groups to config."""
        if self._config_store is None:
            return
        if self._expand_persist_id is not None:
            GLib.source_remove(self._expand_persist_id)
        self._expand_persist_id = GLib.timeout_add(500, self._persist_expanded)

    def _persist_expanded(self) -> bool:
        """Persist expanded groups to config store.

        Only writes (and notifies) when a group's persisted state actually
        changed. Unconditionally opening a transaction here re-notified the
        store on every debounce, which re-ran the incremental refresh, which
        re-scheduled this debounce: a permanent 2 Hz write/refresh loop that
        also left the store dirty after saving inside the transaction.
        """
        self._expand_persist_id = None
        if self._config_store is None:
            return False
        changed: list[tuple[Group, bool]] = []
        for group_id in self._seeded_groups:
            if group_id not in self._tree:
                continue
            group = self._tree.get(group_id)
            target_expanded = group_id in self._expanded_groups
            if isinstance(group, Group) and group.expanded != target_expanded:
                changed.append((group, target_expanded))
        if not changed:
            return False
        with self._config_store.transaction():
            for group, expanded in changed:
                group.expanded = expanded
        # Save after the transaction exits: the transaction marks the store
        # dirty when it commits, so saving inside it left ``dirty`` True.
        self._config_store.save()
        return False

    def flush_expanded_state(self) -> None:
        """Persist any pending group expansion changes immediately."""
        if self._expand_persist_id is not None:
            GLib.source_remove(self._expand_persist_id)
            self._expand_persist_id = None
            self._persist_expanded()

    def do_unroot(self) -> None:
        """Clean up subscription and pending timers when removed from a window."""
        self.flush_expanded_state()
        if self._auto_expand_id is not None:
            GLib.source_remove(self._auto_expand_id)
            self._auto_expand_id = None
        if hasattr(self, "_unsubscribe"):
            self._unsubscribe()
        # PyGObject exposes the base ``GtkWidget.unroot`` vfunc as
        # ``Gtk.Widget.do_unroot(self)``; calling ``super().do_unroot()``
        # resolves to an unbound wrapper expecting the widget and raises
        # ``TypeError: Gtk.Widget.unroot() takes exactly 1 argument (0 given)``,
        # leaving GTK's root pointer inconsistent (critical abort on unroot).
        Gtk.Widget.do_unroot(self)

    def _setup_factory(self) -> None:
        """Set up the list item factory."""
        self._factory.connect("setup", self._on_factory_setup)
        self._factory.connect("bind", self._on_factory_bind)

    def _setup_model(self) -> None:
        """Set up the filter model."""
        # Filter is set later via set_filter_text
        pass

    def _setup_dnd(self) -> None:
        """Set up drag and drop for the tree view.

        ``Gtk.DropTarget.new()`` takes a **GType**, not a
        ``Gdk.ContentFormats``: passing a formats object there (as this did
        originally) silently built a target that accepts the gtype of the
        ContentFormats *object* — i.e. nothing — so every drag showed the
        forbidden cursor and dropped nowhere (verified end-to-end on X11 and
        under nested Weston/Wayland).  Both sides must therefore share the
        ``GLib.Bytes`` gtype: the source provides a ``GLib.Bytes`` value and
        the target accepts ``GLib.Bytes``.
        """
        # Create drag source
        self._drag_source = Gtk.DragSource.new()
        self._drag_source.set_actions(Gdk.DragAction.MOVE)
        self._drag_source.connect("prepare", self._on_drag_prepare)
        self._drag_source.connect("drag-begin", self._on_drag_begin)
        self._drag_source.connect("drag-end", self._on_drag_end)

        # Create drop target
        self._drop_target = Gtk.DropTarget.new(GLib.Bytes, Gdk.DragAction.MOVE)
        self._drop_target.connect("drop", self._on_drop)
        self._drop_target.connect("motion", self._on_drop_motion)
        self._drop_target.connect("leave", self._on_drop_leave)
        self.add_controller(self._drop_target)

        # Connect drag source to the list view
        self.add_controller(self._drag_source)

    def _populate(self) -> None:
        """Populate the store with a flattened view of the tree."""
        self._store.splice(0, self._store.get_n_items(), [])
        self._add_children(None, depth=0)

    def _add_children(self, parent_id: str | None, depth: int) -> None:
        """Recursively add children to the store."""
        children = self._tree.children(parent_id)
        for child in children:
            if isinstance(child, Group):
                # Seed from the persisted entity.expanded the first time this
                # group is seen; thereafter _expanded_groups (which the toggle
                # paths mutate) is the SOLE source of truth, so a user collapse
                # survives the refresh instead of being OR'd back open.
                if child.id not in self._seeded_groups:
                    self._seeded_groups.add(child.id)
                    if child.expanded:
                        self._expanded_groups.add(child.id)
                expanded = child.id in self._expanded_groups
            else:
                expanded = False

            item = TreeItem(child, depth=depth, expanded=expanded)
            self._store.append(item)

            if isinstance(child, Group) and expanded:
                self._add_children(child.id, depth + 1)

    def _on_factory_setup(
        self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem
    ) -> None:
        """Create the widget for a list item."""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.set_margin_top(2)
        box.set_margin_bottom(2)
        box.set_margin_start(6)
        box.set_margin_end(6)

        # Expander arrow (for groups). A flat, non-focusable Gtk.Button so a
        # SINGLE click collapses/expands the group. A GestureClick on a bare
        # Gtk.Image did not fire reliably inside a ListView row (the row's
        # selection gesture competes for the press); a Button is the reliable
        # pattern for a clickable element within a row. focusable=False keeps
        # the row itself selectable.
        expander = Gtk.Button()
        expander.add_css_class("flat")
        expander.add_css_class("tree-expander")
        expander.set_focusable(False)
        expander.set_valign(Gtk.Align.CENTER)
        _expander_img = Gtk.Image()
        _expander_img.set_from_icon_name("pan-down-symbolic")
        _expander_img.set_pixel_size(16)
        expander.set_child(_expander_img)
        expander.connect("clicked", self._on_expander_clicked)
        box.append(expander)

        # Indentation for depth
        indent = Gtk.Box()
        indent.set_hexpand(False)
        box.append(indent)

        # Color dot (optional) — a DrawingArea so any CSS color can render
        color_dot = make_color_dot(None, 12)
        color_dot.add_css_class("tree-color-dot")
        box.append(color_dot)

        # Icon
        icon = Gtk.Image()
        icon.set_pixel_size(16)
        icon.set_from_icon_name("utilities-terminal-symbolic")
        box.append(icon)

        # Name label
        label = Gtk.Label()
        label.add_css_class("connection-name")
        label.set_halign(Gtk.Align.START)
        label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        label.set_hexpand(True)
        box.append(label)

        # Running badge
        badge = Gtk.Label()
        badge.add_css_class("running-badge")
        badge.set_visible(False)
        box.append(badge)

        list_item.set_child(box)

    def _on_factory_bind(
        self, _factory: Gtk.SignalListItemFactory, list_item: Gtk.ListItem
    ) -> None:
        """Bind data to the list item widget."""
        item = list_item.get_item()
        if not isinstance(item, TreeItem):
            return

        box = list_item.get_child()
        if not isinstance(box, Gtk.Box):
            return

        # Get child widgets by position
        expander = box.get_first_child()
        indent = expander.get_next_sibling()
        color_dot = indent.get_next_sibling()
        icon = color_dot.get_next_sibling()
        label = icon.get_next_sibling()
        badge = label.get_next_sibling()

        # Update indentation
        indent.set_size_request(item.depth * 16, -1)

        # Update expander (a flat Button whose child is the arrow Image).
        # Stash the bound TreeItem on the button: navigating UP from the button
        # hits an opaque GtkListItemWidget (not a Gtk.ListItem, no get_item()),
        # so this stash is the reliable button->item link for the click handler.
        setattr(expander, "_pac_tree_item", item)  # noqa: B010
        if item.is_group:
            expander.set_visible(True)
            icon_name = "pan-down-symbolic" if item.expanded else "pan-end-symbolic"
            expander_img = expander.get_child()
            if isinstance(expander_img, Gtk.Image):
                expander_img.set_from_icon_name(icon_name)
        else:
            expander.set_visible(False)

        # Update color dot (P5-11): render the entity's actual color; an
        # invalid or missing color hides the dot.
        rgba = parse_color(item.color)
        if isinstance(color_dot, Gtk.DrawingArea):
            if rgba is not None:
                set_dot_color(color_dot, rgba)
                color_dot.set_visible(True)
            else:
                set_dot_color(color_dot, None)
                color_dot.set_visible(False)

        # Update icon; unknown names fall back to the type default (P5-11)
        if item.icon and icon_available(item.icon):
            icon.set_from_icon_name(item.icon)
        elif item.is_connection:
            icon.set_from_icon_name("utilities-terminal-symbolic")
        else:
            icon.set_from_icon_name("folder-symbolic")

        # Update label with match highlighting
        if self._filter_text:
            label.set_markup(self._highlight_matches(item.name, self._filter_text))
        else:
            label.set_label(item.name)
        self._apply_running_state(label, badge, item)

        # Accessibility / selection.
        list_item.set_selectable(True)
        # Do NOT mark rows activatable. Activation is handled by the custom
        # double-click gesture (_on_double_click) and Enter (_on_key_pressed),
        # which emit "entity-activated". When connection rows were marked
        # activatable, GtkListView took over their press/key for its own
        # (unwired) activation, so the click/Enter never reached the custom
        # handlers — a connection double-click or Enter did nothing, while
        # group rows (never activatable) double-clicked fine. This is the
        # asymmetry behind "Enter/double-click on a conn doesn't start it".
        list_item.set_activatable(False)

    # -- Drag and drop handlers ------------------------------------------

    def _on_drag_prepare(
        self, _source: Gtk.DragSource, x: float, y: float
    ) -> Gdk.ContentProvider | None:
        """Prepare drag data for the selected items."""
        selected_ids = self._get_selected_entity_ids()
        pos = self._get_position_at(x, y)

        # The pressed row wins: if the drag started on a row that is not
        # part of the current selection, drag that row. Without this, the
        # one-shot initial focus (which pre-selects the first connection)
        # or a stale selection made the drag move the *wrong* connection —
        # grab B and A flies. Also covers an unselected pressed row whose
        # selection has not committed yet (the drag can take over the
        # press): selecting it here keeps the drag from being lost.
        if pos >= 0:
            pressed = self._get_item_at(pos)
            if pressed is not None and pressed.entity.id not in selected_ids:
                self._selection_model.unselect_all()
                self._selection_model.select_item(pos)
                selected_ids = self._get_selected_entity_ids()

        if not selected_ids:
            return None

        # Store the position where drag started
        self._drag_pos = pos
        log.debug("tree drag prepare: dragging %s", selected_ids)

        # Create content with entity IDs as JSON
        import json

        data = json.dumps(selected_ids).encode("utf-8")
        self._drag_data = data
        bytes_obj = GLib.Bytes.new(data)
        return Gdk.ContentProvider.new_for_value(bytes_obj)

    def _on_drag_begin(self, _source: Gtk.DragSource, _drag: Gdk.Drag) -> None:
        """Handle drag begin - highlight selected items."""
        # Items are already selected, no additional visual needed here

    def _on_drag_end(self, _source: Gtk.DragSource, _drag: Gdk.Drag, delete_data: bool) -> None:
        """Handle drag end - clean up."""
        self._drag_pos = -1
        self._drag_data = None
        # Clear any drop highlight
        self._clear_drop_highlight()

    def _clear_drop_highlight(self) -> None:
        """Reset the drop-indicator state after a drag ends."""
        self._drop_highlight_pos = -1
        self._clear_drop_indicator()

    def _on_drop_motion(
        self,
        _target: Gtk.DropTarget,
        x: float,
        y: float,
        _actions: Gdk.DragAction | None = None,
    ) -> Gdk.DragAction:
        """Handle drag motion over the tree - show drop indicator.

        ``_actions`` is unused and optional: GTK 4.24's ``motion`` signal
        emits only (x, y) — the parameter was removed — while older GTK4
        passes it.  A handler demanding it raised TypeError on *every*
        motion event, which broke acceptance (forbidden cursor, no drops).
        """
        pos = self._get_position_at(x, y)

        # Handle auto-expand for groups
        if pos >= 0:
            item = self._get_item_at(pos)
            if item and item.is_group and not item.expanded:
                if self._auto_expand_group_id != item.entity.id:
                    self._schedule_auto_expand(item.entity.id)
            else:
                self._cancel_auto_expand()

        # Determine drop position and action
        if pos >= 0:
            item = self._get_item_at(pos)
            if item:
                self._drop_highlight_pos = pos
                self._show_drop_indicator(pos, item)
                return Gdk.DragAction.MOVE

        self._drop_highlight_pos = -1
        self._clear_drop_indicator()
        return Gdk.DragAction.MOVE

    def _on_drop_leave(self, _target: Gtk.DropTarget) -> None:
        """Handle drag leaving the tree."""
        self._cancel_auto_expand()
        self._clear_drop_indicator()
        self._drop_highlight_pos = -1

    def _on_drop(self, _target: Gtk.DropTarget, value: GLib.Value, x: float, y: float) -> bool:
        """Handle drop - move entities to new position."""
        self._cancel_auto_expand()
        self._clear_drop_indicator()

        if self._drag_data is None:
            return False

        try:
            import json

            entity_ids = json.loads(self._drag_data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return False

        if not entity_ids:
            return False

        pos = self._get_position_at(x, y)
        log.debug("tree drop at pos %d of rows: %s", pos, entity_ids)
        if pos < 0:
            # Empty space inside the tree below the last row: dropping
            # there moves the entities to the top level ("drag a
            # connection out of its group").
            self._perform_move(entity_ids, None, None)
            return True

        target_item = self._get_item_at(pos)
        if not target_item:
            return False

        # Check for cycles - can't move a group into its own descendant
        if not self._can_move(entity_ids, target_item.entity.id):
            self._show_toast(_("Cannot move item into its own descendant"))
            return False

        # Perform the move
        self._perform_move(entity_ids, target_item.entity.id, pos)
        return True

    def _schedule_auto_expand(self, group_id: str) -> None:
        """Schedule auto-expand of a group after hover delay."""
        self._cancel_auto_expand()
        self._auto_expand_group_id = group_id
        self._auto_expand_id = GLib.timeout_add(500, self._do_auto_expand, group_id)

    def _cancel_auto_expand(self) -> None:
        """Cancel pending auto-expand."""
        if self._auto_expand_id is not None:
            GLib.source_remove(self._auto_expand_id)
            self._auto_expand_id = None
        self._auto_expand_group_id = None

    def _do_auto_expand(self, group_id: str) -> bool:
        """Execute auto-expand of a group (DnD hover)."""
        self._auto_expand_id = None
        self._auto_expand_group_id = None

        # Expand via the source of truth _add_children renders.
        if group_id not in self._expanded_groups:
            self._expanded_groups.add(group_id)
            self._refresh()
        return False  # Remove timeout

    def _can_move(self, entity_ids: list[str], target_id: str) -> bool:
        """Check if move is valid (no cycles)."""
        for eid in entity_ids:
            if eid == target_id:
                return False
            if self._tree.is_descendant(target_id, eid):
                return False
        return True

    def _perform_move(
        self, entity_ids: list[str], target_id: str | None, drop_pos: int | None
    ) -> None:
        """Move entities to new position relative to target.

        ``target_id`` is ``None`` for a drop on empty space: the entities
        move to the top level (root), appended after the existing roots.
        """
        if self._config_store is None:
            return

        target_entity = self._tree.get(target_id) if target_id is not None else None
        is_group = isinstance(target_entity, Group)

        with self._config_store.transaction():
            for entity_id in entity_ids:
                entity = self._tree.get(entity_id)
                if entity is None:
                    continue

                new_parent: str | None
                if target_entity is None:
                    # Drop on empty space: top level, appended at the end.
                    new_parent = None
                    new_pos = len(self._tree.children(None))
                elif is_group:
                    # Moving into a group - make it a child
                    new_parent = target_id
                    # Position at end of group's children
                    children = self._tree.children(new_parent)
                    new_pos = len(children)
                else:
                    # Moving relative to another item - join its parent.
                    # NB: root parent is None, NOT "" — Tree.move(entity, "", …)
                    # does get("") and raises TreeError, which the except below
                    # swallowed, so dropping onto a root-level item silently
                    # did nothing ("no drag and drop").
                    new_parent = target_entity.parent
                    # Determine position based on drop position
                    siblings = self._tree.children(new_parent)
                    target_idx = next((i for i, s in enumerate(siblings) if s.id == target_id), 0)

                    # Check if we're dropping before or after
                    # For simplicity, drop after the target
                    new_pos = target_idx + 1

                # Move the entity
                try:
                    self._config_store.move(entity_id, new_parent, new_pos)
                except Exception as e:
                    log.warning("Failed to move %s: %s", entity_id, e)

        self._config_store.save()
        log.info("Moved %d item(s)", len(entity_ids))

    def _show_drop_indicator(self, pos: int, item: TreeItem) -> None:
        """Highlight the row the drag would drop onto/into."""
        widget = self._get_row_widget(pos)
        if widget is None or widget is self._drop_indicator_widget:
            return
        self._clear_drop_indicator()
        widget.add_css_class("pac-drop-target")
        self._drop_indicator_widget = widget

    def _clear_drop_indicator(self) -> None:
        """Remove the drop highlight (drag ended or left the tree)."""
        if self._drop_indicator_widget is not None:
            self._drop_indicator_widget.remove_css_class("pac-drop-target")
            self._drop_indicator_widget = None

    def _highlight_matches(self, text: str, filter_text: str) -> str:
        """Highlight all occurrences of filter_text in text with Pango markup."""
        import re

        if not filter_text:
            return str(GLib.markup_escape_text(text))

        escaped_text = str(GLib.markup_escape_text(text))
        escaped_filter = re.escape(filter_text)

        # Replace all occurrences with highlighted version
        # Use case-insensitive matching
        pattern = re.compile(escaped_filter, re.IGNORECASE)

        def replace_func(m: re.Match[str]) -> str:
            return (
                f'<span background="yellow" foreground="black">'
                f"{GLib.markup_escape_text(m.group())}</span>"
            )

        highlighted = pattern.sub(replace_func, escaped_text)
        return highlighted

    def _show_toast(self, message: str) -> None:
        """Show a toast message."""
        window = self.get_root()
        if not isinstance(window, Gtk.Window):
            return
        # Use the main window's toast overlay if available
        if hasattr(window, "toast_overlay") and window.toast_overlay:
            toast = Adw.Toast.new(message)
            toast.set_timeout(3)
            window.toast_overlay.add_toast(toast)

    def _on_key_pressed(
        self, _controller: Gtk.EventControllerKey, keyval: int, keycode: int, state: int
    ) -> bool:
        """Handle keyboard navigation."""
        from gi.repository import Gdk

        # The controller runs in CAPTURE phase so it also sees keys when GTK
        # focused a row's internal GtkListItemWidget (clicking a row does
        # that); it only receives events targeted at this tree or its
        # descendants, so it must just not steal keys from editable widgets
        # or from popovers parented to the tree (context menu navigation).
        root = self.get_root()
        focus = root.get_focus() if root is not None and hasattr(root, "get_focus") else None
        if focus is not None and focus != self:
            if isinstance(focus, (Gtk.Editable, Gtk.Text)):
                return False
            if focus.get_ancestor(Gtk.Popover) is not None:
                return False

        selection = self._selection_model
        n_items = selection.get_model().get_n_items()

        if n_items == 0:
            return False

        # Get current selection. NB: selection.get_selection() returns a
        # non-iterable Bitset — list() raised TypeError on EVERY keypress, so
        # Enter/arrow navigation silently did nothing (the handler exception was
        # swallowed by GTK; desktop report 2026-12-16). Read the selected
        # position per-row with is_selected() instead (single selection is the
        # norm here; this matches _get_selected_position's semantics).
        current = self._get_selected_position()

        # Check for Ctrl modifier
        ctrl_pressed = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift_pressed = bool(state & Gdk.ModifierType.SHIFT_MASK)

        if keyval == Gdk.KEY_Up:
            if ctrl_pressed:
                # Ctrl+Up: Move selected items up (reorder)
                if current > 0:
                    self._move_selection_up(current, shift_pressed)
                return True
            elif current > 0:
                selection.unselect_all()
                selection.select_item(current - 1)
            return True
        elif keyval == Gdk.KEY_Down:
            if ctrl_pressed:
                # Ctrl+Down: Move selected items down (reorder)
                if current < n_items - 1:
                    self._move_selection_down(current, shift_pressed)
                return True
            elif current < n_items - 1:
                selection.unselect_all()
                selection.select_item(current + 1)
            return True
        elif keyval == Gdk.KEY_Left:
            if ctrl_pressed and shift_pressed:
                # Ctrl+Shift+Left: Move to parent (outdent)
                if current >= 0:
                    self._move_to_parent(current)
                return True
            elif current >= 0:
                item = self._get_item_at(current)
                if item and item.is_group and item.expanded:
                    self._toggle_expand(current)
            return True
        elif keyval == Gdk.KEY_Right:
            if ctrl_pressed and shift_pressed:
                # Ctrl+Shift+Right: Move into previous sibling's group (indent)
                if current >= 0:
                    self._move_into_previous_group(current)
                return True
            elif current >= 0:
                item = self._get_item_at(current)
                if item and item.is_group and not item.expanded:
                    self._toggle_expand(current)
            return True
        elif keyval == Gdk.KEY_Return:
            if current >= 0:
                item = self._get_item_at(current)
                if item and item.is_connection:
                    log.debug("Enter on connection %s", item.entity.id)
                    self.emit("entity-activated", item.entity.id)
                else:
                    log.debug("Enter on row %d: not a connection; ignoring", current)
            else:
                log.debug("Enter pressed: no row selected; ignoring")
            return True
        elif keyval == Gdk.KEY_space:
            if current >= 0:
                item = self._get_item_at(current)
                if item and item.is_group:
                    self._toggle_expand(current)
            return True
        elif keyval == Gdk.KEY_F2:
            if current >= 0:
                item = self._get_item_at(current)
                if item:
                    self._start_rename(current)
            return True
        elif keyval == Gdk.KEY_Delete:
            if current >= 0:
                self._delete_selected()
            return True
        elif keyval == Gdk.KEY_F10 and (state & Gdk.ModifierType.SHIFT_MASK):
            self._show_context_menu_at_cursor()
            return True

        return False

    # -- Keyboard move helpers -------------------------------------------

    def _move_selection_up(self, current: int, shift_pressed: bool) -> None:
        """Move selected items up one position."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return

        # For multi-selection, we need to handle carefully
        # For simplicity, move the first selected item up
        entity_id = selected_ids[0]
        entity = self._tree.get(entity_id)
        if not entity:
            return

        parent_id = entity.parent
        siblings = self._tree.children(parent_id)
        idx = next((i for i, s in enumerate(siblings) if s.id == entity_id), -1)

        if idx > 0:
            # Move up by swapping with previous sibling
            new_pos = idx - 1
            if self._config_store:
                with self._config_store.transaction():
                    self._config_store.move(entity_id, parent_id, new_pos)
                self._config_store.save()
                self._incremental_refresh()

    def _move_selection_down(self, current: int, shift_pressed: bool) -> None:
        """Move selected items down one position."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return

        entity_id = selected_ids[0]
        entity = self._tree.get(entity_id)
        if not entity:
            return

        parent_id = entity.parent
        siblings = self._tree.children(parent_id)
        idx = next((i for i, s in enumerate(siblings) if s.id == entity_id), -1)

        if idx >= 0 and idx < len(siblings) - 1:
            # Move down by swapping with next sibling
            new_pos = idx + 1
            if self._config_store:
                with self._config_store.transaction():
                    self._config_store.move(entity_id, parent_id, new_pos)
                self._config_store.save()
                self._incremental_refresh()

    def _move_to_parent(self, current: int) -> None:
        """Move selected item to its grandparent (outdent)."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return

        entity_id = selected_ids[0]
        entity = self._tree.get(entity_id)
        if not entity or entity.parent is None:
            return  # Already at root

        parent = self._tree.get(entity.parent)
        if parent is None or parent.parent is None:
            return  # Parent is root, can't outdent further

        grandparent_id = parent.parent
        # Find position among parent's siblings
        siblings = self._tree.children(grandparent_id)
        parent_idx = next((i for i, s in enumerate(siblings) if s.id == entity.parent), -1)

        if parent_idx >= 0:
            # Insert after the parent
            new_pos = parent_idx + 1
            if self._config_store:
                with self._config_store.transaction():
                    self._config_store.move(entity_id, grandparent_id, new_pos)
                self._config_store.save()
                self._incremental_refresh()

    def _move_into_previous_group(self, current: int) -> None:
        """Move selected item into the previous sibling group (indent)."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return

        entity_id = selected_ids[0]
        entity = self._tree.get(entity_id)
        if not entity or entity.parent is None:
            return  # At root, can't indent

        parent_id = entity.parent
        siblings = self._tree.children(parent_id)
        idx = next((i for i, s in enumerate(siblings) if s.id == entity_id), -1)

        if idx > 0 and isinstance(siblings[idx - 1], Group) and self._config_store:
            prev_sibling = siblings[idx - 1]
            with self._config_store.transaction():
                self._config_store.move(entity_id, prev_sibling.id, 0)
            self._config_store.save()
            self._incremental_refresh()

    def _get_item_at(self, position: int) -> TreeItem | None:
        """Get the TreeItem at the given position in the filtered model."""
        model = self._selection_model.get_model()
        if position < 0 or position >= model.get_n_items():
            return None
        item = model.get_item(position)
        return item if isinstance(item, TreeItem) else None

    def _toggle_expand(self, position: int) -> None:
        """Toggle expansion of a group at the given position."""
        item = self._get_item_at(position)
        if not item or not item.is_group:
            return
        self._toggle_group(item.entity.id)

    def _toggle_group(self, group_id: str) -> None:
        """Flip a group's membership in _expanded_groups and refresh.

        _expanded_groups is what _add_children renders, so this is the state
        that actually collapses/expands (the old TreeItem.set_expanded was a
        transient field the next refresh discarded).
        """
        if group_id in self._expanded_groups:
            self._expanded_groups.discard(group_id)
        else:
            self._expanded_groups.add(group_id)
        self._refresh()
        self._schedule_expand_persist()

    def _on_expander_clicked(self, button: Gtk.Button) -> None:
        """A single click on a group's expander button toggles that group.

        The factory's bind stashes the bound TreeItem on the button
        (``_pac_tree_item``); navigating up from the button instead hits an
        opaque GtkListItemWidget that exposes no get_item().
        """
        item = getattr(button, "_pac_tree_item", None)
        if isinstance(item, TreeItem) and item.is_group:
            self._toggle_group(item.entity.id)

    def _refresh(self) -> None:
        """Refresh the tree view preserving selection."""
        selected_ids = self._get_selected_entity_ids()
        self._populate()
        self._restore_selection(selected_ids)

    def _get_selected_entity_ids(self) -> list[str]:
        """Get the entity IDs of currently selected items."""
        selection = self._selection_model
        ids = []
        for i in range(selection.get_model().get_n_items()):
            if selection.is_selected(i):
                item = selection.get_model().get_item(i)
                if isinstance(item, TreeItem):
                    ids.append(item.entity.id)
        return ids

    def _get_selected_position(self) -> int:
        """Get the first selected position."""
        selection = self._selection_model
        for i in range(selection.get_model().get_n_items()):
            if selection.is_selected(i):
                return i
        return -1

    def _restore_selection(self, entity_ids: list[str]) -> None:
        """Restore selection by entity IDs."""
        selection = self._selection_model
        model = selection.get_model()
        selection.unselect_all()
        for i in range(model.get_n_items()):
            item = model.get_item(i)
            if isinstance(item, TreeItem) and item.entity.id in entity_ids:
                selection.select_item(i)

    def _start_rename(self, position: int) -> None:
        """Start rename of the item at position using a dialog."""
        item = self._get_item_at(position)
        if not item:
            return

        window = self.get_root()
        if not isinstance(window, Gtk.Window):
            return

        dialog = EntryDialog.new(
            window,
            _("Rename"),
            _("Enter a new name for %s:") % item.entity.name,
            item.entity.name,
            default_response="ok",
            close_response="cancel",
        )
        dialog.set_extra_child(None)

        def on_response(dialog: EntryDialog, response: str) -> None:
            if response == "ok":
                new_name = dialog.get_text().strip()
                if new_name and new_name != item.entity.name:
                    item.entity.name = new_name
                    if self._config_store is not None:
                        self._config_store.save()
                    self._incremental_refresh()

        dialog.connect("response", on_response)
        dialog.present(window)

    def _delete_selected(self) -> None:
        """Delete selected entities with confirmation."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return

        # Show confirmation dialog
        from pac_manager.ui.main_window import PacManagerWindow

        window = self.get_root()
        if not isinstance(window, PacManagerWindow):
            return

        count = len(selected_ids)
        dialog = alert_dialog(
            _("Delete %d item(s)?") % count,
            _("This action cannot be undone."),
            [("cancel", _("Cancel")), ("delete", _("Delete"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="delete",
        )

        def on_response(dialog: Adw.AlertDialog, response: str) -> None:
            if response == "delete":
                self._perform_delete(selected_ids)

        dialog.connect("response", on_response)
        dialog.present(window)

    def _perform_delete(self, entity_ids: list[str]) -> None:
        """Actually perform the deletion."""
        if self._config_store is None:
            return
        with self._config_store.transaction():
            for entity_id in entity_ids:
                try:
                    self._config_store.delete(entity_id, recursive=True)
                except Exception as e:
                    log.warning("Failed to delete %s: %s", entity_id, e)
            self._config_store.save()
        self._incremental_refresh()

    def _on_right_click(self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float) -> None:
        """Handle right-click for context menu."""
        # Select the item under the cursor first
        pos = self._get_position_at(x, y)
        if pos >= 0:
            # Right-clicking a row that is *already* selected (e.g. as part of
            # a ctrl-click multi-selection) keeps the whole selection, so the
            # context menu's multi-select actions (Connect All, Open in
            # Cluster) act on everything the user selected instead of just the
            # right-clicked row. Right-clicking an unselected row selects only
            # that row, as before.
            if not self._selection_model.is_selected(pos):
                self._selection_model.unselect_all()
                self._selection_model.select_item(pos)
            self._show_context_menu_at(x, y)
        else:
            # Empty space (below the rows, or a collapsed tree): offer the
            # tree's own actions. Falling through to _show_context_menu_at
            # here would either do nothing at all or — worse — pop the menu of
            # whatever happened to be selected earlier, which reads as "the
            # right-click menu is broken / shows the wrong thing".
            self._show_background_menu_at(x, y)

    def _on_click(self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float) -> None:
        """Single click selects; double click connects/toggles a group."""
        if n_press == 1:
            pos = self._get_position_at(x, y)
            if pos < 0:
                return
            additive = False
            event = gesture.get_current_event()
            if event is not None:
                # Gdk.ButtonEvent exposes the modifier state via
                # get_modifier_state() (get_state() does not exist here).
                additive = bool(event.get_modifier_state() & Gdk.ModifierType.CONTROL_MASK)
            if not additive:
                # Plain click: select deterministically.
                self._select_at(pos, additive=False)
            # Ctrl+click: deliberately do NOT touch the selection here.
            # Gtk.ListView already handles additive (ctrl) click-selection
            # natively and correctly. Doing it in this gesture as well made the
            # two cancel out — this handler added the row while Gtk.ListView's
            # own handling toggled it straight back off — so ctrl-click
            # multi-select appeared broken (the extra row never stayed selected).
            # Verified with synthetic X11 clicks (XTEST): with the custom
            # selection left to Gtk.ListView for the modifier case, ctrl-click
            # adds rows as expected.
            # Keyboard focus: Enter/arrow keys are handled by this widget's
            # key controller, so a click should give the tree focus. Deferred
            # to an idle: grab_focus() inside a press handler can be overridden
            # by the event sequence that follows it. The idle callback must
            # return False (grab_focus() returns True when it succeeds, and
            # GLib.idle_add treats True as "run again" — passing the method
            # directly kept an idle spinning forever and blocked shutdown).
            GLib.idle_add(self._grab_tree_focus)
            return
        if n_press == 2:
            pos = self._get_position_at(x, y)
            if pos < 0:
                # The hit-test found no row (e.g. click below the last row, or
                # rows not realised). Log it: a silent no-op here is exactly
                # what "double-click does nothing" reports look like.
                log.debug("Double-click at (%.0f, %.0f): no row hit", x, y)
                return
            item = self._get_item_at(pos)
            if item:
                if item.is_connection:
                    log.debug("Double-click on connection %s", item.entity.id)
                    self.emit("entity-activated", item.entity.id)
                elif item.is_group:
                    self._toggle_expand(pos)

    def _grab_tree_focus(self) -> bool:
        """Give the tree keyboard focus; idle callback (must return False)."""
        self.grab_focus()
        return False

    def _select_at(self, pos: int, additive: bool = False) -> None:
        """Select the row at *pos*; ctrl-click toggles/adds (MultiSelection)."""
        item = self._get_item_at(pos)
        if item is None:
            return
        selection = self._selection_model
        if not additive:
            selection.unselect_all()
        if additive and selection.is_selected(pos):
            selection.unselect_item(pos)
        else:
            selection.select_item(pos)

    def _get_position_at(self, x: float, y: float) -> int:
        """Best-effort row index at widget coordinates (x, y).

        ``Gtk.ListView`` has no coordinate hit-test API, so walk the
        realized list-item widgets (the ListView's children) and test
        their allocations.  Accumulating ``get_height()`` instead was
        wrong: the item widgets are allocated a few pixels taller than
        ``get_height()`` reports (4px per row here), so the hit areas
        drifted up one row per step — a drop aimed at row N landed on
        row N-1 and drops near the bottom hit nothing at all ("cannot
        drag connections in/out of groups").  Returns -1 when nothing
        is hittable (e.g. collapsed sidebar or empty space below the
        rows), which callers already guard.
        """
        child = self.get_first_child()
        index = 0
        while child is not None:
            # compute_bounds() is the non-deprecated GTK4 replacement for
            # get_allocation(); it returns the row geometry in *self*'s
            # coordinate space (identical to the old allocation here, since
            # the rows are direct children of the ListView).
            ok, bounds = child.compute_bounds(self)
            if ok and bounds.get_y() <= y < bounds.get_y() + bounds.get_height():
                return index
            child = child.get_next_sibling()
            index += 1
        return -1

    def _get_row_widget(self, position: int) -> Gtk.Widget | None:
        """The realized row widget (GtkListItemWidget) at *position*."""
        if position < 0:
            return None
        child = self.get_first_child()
        index = 0
        while child is not None:
            if index == position:
                return child
            child = child.get_next_sibling()
            index += 1
        return None

    def _popup_menu(self, menu: Gio.Menu, x: float, y: float) -> None:
        """Pop *menu* up at widget coordinates (x, y)."""
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self)
        # Gdk.Rectangle is a Boxed struct: Gdk.Rectangle.new() does not exist
        # (AttributeError) and passing args to the constructor is deprecated and
        # ignored. Build it empty and set the fields.
        pointing = Gdk.Rectangle()
        pointing.x = int(x)
        pointing.y = int(y)
        pointing.width = 1
        pointing.height = 1
        popover.set_pointing_to(pointing)
        popover.popup()

    def _selection_menu(self) -> Gio.Menu | None:
        """The context menu for the current selection, or None if there is none."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return None

        multi_select = len(selected_ids) > 1
        is_group = False
        is_connection = False
        is_favourite = False
        if not multi_select:
            item = self._get_item_at(self._get_selected_position())
            if item:
                is_group = item.is_group
                is_connection = item.is_connection
                if is_connection and isinstance(item.entity, Connection):
                    is_favourite = bool(item.entity.favourite)

        return menus.build_tree_context_menu(
            is_group=is_group,
            is_connection=is_connection,
            multi_select=multi_select,
            is_favourite=is_favourite,
        )

    def _show_context_menu_at(self, x: float, y: float) -> None:
        """Show context menu at the given coordinates."""
        menu = self._selection_menu()
        if menu is None:
            self._show_background_menu_at(x, y)
            return
        self._popup_menu(menu, x, y)

    def _show_background_menu_at(self, x: float, y: float) -> None:
        """Show the tree's own menu (right-click on empty space)."""
        self._popup_menu(menus.build_tree_background_menu(), x, y)

    def _show_context_menu_at_cursor(self) -> None:
        """Show context menu at the current cursor position (Shift+F10)."""
        pos = self._get_selected_position()
        if pos < 0:
            return
        menu = self._selection_menu() or menus.build_tree_background_menu()
        row = self._get_row_widget(pos)
        ok, bounds = row.compute_bounds(self) if row is not None else (False, None)
        if ok and bounds is not None:
            # The row's real geometry: the old `pos * 30` estimate drifted
            # further down with every row, so the menu appeared away from the
            # cursor.
            self._popup_menu(menu, bounds.get_x() + 20, bounds.get_y() + bounds.get_height() / 2)
            return
        self._popup_menu(menu, 20, max(0, pos) * 30)

    def _on_focus_changed(self, _view: Gtk.ListView, _pspec: GObject.ParamSpec) -> None:
        """Handle focus changes."""
        pass

    def set_filter_text(self, text: str) -> None:
        """Set the filter text for the tree."""
        self._filter_text = text
        if not text:
            self._filter_model.set_filter(None)
        else:
            filter_text = text.casefold()

            def filter_func(item: TreeItem) -> bool:
                # If filter scope is current group only, check if item is in current group
                if not self._filter_scope_all:
                    # Get current group from selection or use root
                    current_group = self._get_current_filter_group()
                    if current_group and not self._is_in_group(item, current_group):
                        return False

                name_match = filter_text in item.name.casefold()
                host_match = bool(
                    isinstance(item.entity, Connection)
                    and item.entity.host
                    and filter_text in item.entity.host.casefold()
                )
                # Also match group names
                group_match = isinstance(item.entity, Group) and filter_text in item.name.casefold()
                return name_match or host_match or group_match

            self._filter_model.set_filter(Gtk.CustomFilter.new(filter_func))
        # Emit signal for UI sync (e.g., header search entry)
        self.emit("filter-changed", text)

    def _get_current_filter_group(self) -> str | None:
        """Get the current group for filter scope.

        The sidebar does not expose a "current group" yet, so the effective
        scope is always "all groups".
        """
        return None

    def _is_in_group(self, item: TreeItem, group_id: str) -> bool:
        """Check if item is in the given group (including the group itself)."""
        return item.entity.id == group_id or self._tree.is_descendant(item.entity.id, group_id)

    def set_filter_scope_all(self, all_groups: bool) -> None:
        """Set filter scope to all groups or current group only."""
        self._filter_scope_all = all_groups
        if self._filter_text:
            self.set_filter_text(self._filter_text)

    def refresh(self) -> None:
        """Refresh the tree from the model, preserving expansion state."""
        # Save current expanded state
        expanded = {
            item.entity.id
            for item in self._store
            if isinstance(item, TreeItem) and item.is_group and item.expanded
        }
        self._expanded_groups = expanded

        # Save selection
        selected_ids = self._get_selected_entity_ids()

        # Repopulate
        self._populate()

        # Restore selection
        self._restore_selection(selected_ids)

    def get_selected_entity_ids(self) -> list[str]:
        """Return the entity IDs of currently selected items."""
        return self._get_selected_entity_ids()

    def get_selected_entities(self) -> list[Entity]:
        """Return the selected entities."""
        ids = self._get_selected_entity_ids()
        return [self._tree.get(id_) for id_ in ids]

    def select_entity(self, entity_id: str) -> None:
        """Select the row for *entity_id* in the tree.

        Used by the Favourites tab so its right-click menu's window actions
        (which operate on the tree's selection) target the right connection.
        """
        self._restore_selection([entity_id])

    @staticmethod
    def _apply_running_state(label: Gtk.Label, badge: Gtk.Label, item: TreeItem) -> None:
        """Apply *item*'s running state to its row label and count badge."""
        if item.is_running:
            label.add_css_class("running")
        else:
            label.remove_css_class("running")

        if item.is_running and item.running_count > 1:
            badge.set_label(str(item.running_count))
            badge.set_visible(True)
        else:
            badge.set_visible(False)

    def set_running(self, entity_id: str, running: bool, count: int = 0) -> None:
        """Mark an entity as running or not."""
        for i in range(self._store.get_n_items()):
            item = self._store.get_item(i)
            if isinstance(item, TreeItem) and item.entity.id == entity_id:
                item.set_running(running, count)
                # Update the realized row directly. Emitting items_changed
                # with the same count did not make Gtk.ListView re-run bind
                # on GTK 4.24/libadwaita 1.10 (the label stayed stale), while
                # a count-mismatched splice segfaulted the view. Row widgets
                # not realized yet pick the state up from the item on bind.
                pos = -1
                for row_pos in range(self._selection_model.get_n_items()):
                    if self._get_item_at(row_pos) is item:
                        pos = row_pos
                        break
                row = self._get_row_widget(pos) if pos >= 0 else None
                box = row.get_first_child() if row is not None else None
                if isinstance(box, Gtk.Box):
                    label: Gtk.Label | None = None
                    badge: Gtk.Label | None = None
                    child = box.get_first_child()
                    while child is not None:
                        if isinstance(child, Gtk.Label):
                            if child.has_css_class("connection-name"):
                                label = child
                            elif child.has_css_class("running-badge"):
                                badge = child
                        child = child.get_next_sibling()
                    if label is not None and badge is not None:
                        self._apply_running_state(label, badge, item)
                break

    def expand_all(self) -> None:
        """Expand all groups (walks the tree, so nested groups count too)."""
        self._expand_all_group_ids(None)
        self._refresh()
        self._schedule_expand_persist()

    def collapse_all(self) -> None:
        """Collapse all groups."""
        # Clear the source of truth; the groups stay in _seeded_groups so the
        # next refresh does not re-seed them open from entity.expanded.
        self._expanded_groups.clear()
        self._refresh()
        self._schedule_expand_persist()

    def _expand_all_group_ids(self, parent_id: str | None) -> None:
        for child in self._tree.children(parent_id):
            if isinstance(child, Group):
                self._seeded_groups.add(child.id)
                self._expanded_groups.add(child.id)
                self._expand_all_group_ids(child.id)


class ConnectionSidebar(Gtk.Box):  # type: ignore[misc]
    """The sidebar with tabs for Connections, Favourites and Clusters.

    Connections is the existing filterable tree. Favourites lists the pinned
    connections (``Connection.favourite``) and Clusters lists the persistent
    clusters; activating a row emits a signal the window turns into an open
    connection / cluster. Each tab owns its own empty state.
    """

    __gsignals__: ClassVar[dict[str, tuple[Any, ...]]] = {
        "connection-activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "cluster-activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "action-requested": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # (cluster_id, action) from the right-click menu on a cluster row.
        "cluster-action-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, str)),
        # Emitted when the filter text changes in the Connections tab.
        "filter-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(
        self,
        tree: Tree,
        actions: Gio.ActionMap,
        config_store: ConfigStore | None = None,
        *,
        broadcast_state: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("pac-sidebar")
        self._tree = tree
        self._config_store = config_store
        self._broadcast_state = broadcast_state
        self._refresh_id: int | None = None
        # Clusters tab: which clusters are expanded, pending single-click
        # timers, and the per-cluster member container / chevron widgets.
        self._cluster_expanded: set[str] = set()
        self._cluster_click_timer: dict[str, int] = {}
        self._cluster_members_box: dict[str, Gtk.Widget] = {}
        self._cluster_chevron: dict[str, Gtk.Image] = {}
        # Row → entity id maps so the keyboard handlers (Enter/Space) can act
        # on the selected row; rebuilt on every refresh.
        self._favourite_row_ids: dict[Gtk.Widget, str] = {}
        self._cluster_header_rows: dict[Gtk.Widget, str] = {}

        self._tree_view = ConnectionTreeView(tree, actions, config_store)
        self._tree_view.connect("filter-changed", self._on_tree_filter_changed)

        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        self._switcher = Gtk.StackSwitcher()
        self._switcher.set_stack(self._stack)
        self._switcher.set_halign(Gtk.Align.CENTER)
        self._switcher.set_margin_top(6)
        self._switcher.set_margin_bottom(6)
        self.append(self._switcher)
        self.append(self._stack)

        self._stack.add_titled(self._build_connections_page(), "connections", _("Connections"))
        self._stack.add_titled(self._build_favourites_page(), "favourites", _("Favourites"))
        self._stack.add_titled(self._build_clusters_page(), "clusters", _("Clusters"))
        self._tune_switcher_labels()

        if config_store is not None:
            self._unsubscribe = config_store.subscribe(self._on_config_changed)
            # Ephemeral clusters ("Open in Cluster") come and go without any
            # config change; the Clusters tab must still follow them. The same
            # debounced full refresh covers both notification sources.
            self._unsubscribe_ephemeral = config_store.subscribe_ephemeral(self._on_config_changed)
        else:
            self._unsubscribe = lambda: None
            self._unsubscribe_ephemeral = lambda: None
        self._refresh_lists()

    def _tune_switcher_labels(self) -> None:
        """Let the tab labels ellipsize when the sidebar is narrow.

        A stock Gtk.StackSwitcher's buttons demand their full label width
        (and libadwaita's default button min-width), which overflowed the
        sidebar and prevented shrinking it. Ellipsizing the labels and
        relaxing the min-width in the stylesheet keeps the three tabs inside
        the sidebar in every language while full titles stay in tooltips.
        """
        button = self._switcher.get_first_child()
        while button is not None:
            label = button.get_first_child()
            if isinstance(label, Gtk.Label):
                label.set_ellipsize(3)  # Pango.EllipsizeMode.END
                button.set_tooltip_text(label.get_label())
            button = button.get_next_sibling()

    # -- page construction -------------------------------------------------

    def _build_connections_page(self) -> Gtk.Widget:
        """The connection tree with its filter entry and empty state."""
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        # Filter entry
        self._filter_entry = Gtk.SearchEntry()
        set_placeholder(self._filter_entry, _("Filter connections"))
        self._filter_entry.connect("changed", self._on_filter_changed)
        page.append(self._filter_entry)

        # Tree view in a scrolled window
        self._connections_scrolled = Gtk.ScrolledWindow()
        self._connections_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._connections_scrolled.set_child(self._tree_view)
        self._connections_scrolled.set_vexpand(True)
        page.append(self._connections_scrolled)

        self._connections_empty = self._build_empty_state(
            "folder-symbolic",
            _("No connections"),
            _("Create your first connection or import existing ones."),
            (
                (_("New Connection…"), "app.new-connection"),
                (_("Quick Connect…"), "app.quick-connect"),
                (_("Import…"), "app.import"),
            ),
        )
        page.append(self._connections_empty)
        return page

    def _build_favourites_page(self) -> Gtk.Widget:
        """Pinned connections (``Connection.favourite``) and their empty state."""
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._favourites_list = Gtk.ListBox()
        self._favourites_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._favourites_list.add_css_class("navigation-sidebar")
        # Enter opens the selected favourite (rows are not single-click
        # activatable, so the keyboard needs its own handler).
        fav_keys = Gtk.EventControllerKey.new()
        fav_keys.connect("key-pressed", self._on_favourites_key_pressed)
        self._favourites_list.add_controller(fav_keys)
        self._favourites_scrolled = Gtk.ScrolledWindow()
        self._favourites_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._favourites_scrolled.set_child(self._favourites_list)
        self._favourites_scrolled.set_vexpand(True)
        page.append(self._favourites_scrolled)

        self._favourites_empty = self._build_empty_state(
            "starred-symbolic",
            _("No favourites"),
            _("Mark a connection as a favourite to pin it here."),
        )
        page.append(self._favourites_empty)
        return page

    def _build_clusters_page(self) -> Gtk.Widget:
        """Persistent clusters and their empty state."""
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._clusters_list = Gtk.ListBox()
        self._clusters_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._clusters_list.add_css_class("navigation-sidebar")
        # Enter opens the selected cluster; Space expands/collapses it (the
        # keyboard equivalent of a single click), since header rows are not
        # single-click activatable.
        cluster_keys = Gtk.EventControllerKey.new()
        cluster_keys.connect("key-pressed", self._on_clusters_key_pressed)
        self._clusters_list.add_controller(cluster_keys)
        self._clusters_scrolled = Gtk.ScrolledWindow()
        self._clusters_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._clusters_scrolled.set_child(self._clusters_list)
        self._clusters_scrolled.set_vexpand(True)
        page.append(self._clusters_scrolled)

        self._clusters_empty = self._build_empty_state(
            "view-grid-symbolic",
            _("No clusters"),
            _("Group connections into clusters to open them together or broadcast to them."),
            ((_("Edit Clusters…"), "app.edit-clusters"),),
        )
        page.append(self._clusters_empty)
        return page

    def _build_empty_state(
        self,
        icon_name: str,
        title: str,
        description: str,
        buttons: tuple[tuple[str, str], ...] = (),
    ) -> Gtk.Widget:
        """Build a centred empty-state panel for a tab.

        *buttons* is a sequence of ``(label, action_name)`` pairs; clicking one
        emits :signal:`action-requested` with the fully qualified action name.
        """
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.add_css_class("sidebar-empty-state")
        box.set_margin_top(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.set_margin_bottom(12)
        box.set_vexpand(True)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)

        icon = Gtk.Image()
        icon.set_from_icon_name(icon_name)
        icon.set_pixel_size(48)
        box.append(icon)

        title_label = Gtk.Label()
        title_label.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
        title_label.add_css_class("title-2")
        title_label.set_wrap(True)
        title_label.set_justify(Gtk.Justification.CENTER)
        title_label.set_max_width_chars(24)
        box.append(title_label)

        desc = Gtk.Label()
        desc.set_label(description)
        desc.add_css_class("dim-label")
        desc.set_wrap(True)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.set_max_width_chars(28)
        box.append(desc)

        if buttons:
            buttons_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            buttons_box.set_halign(Gtk.Align.CENTER)
            for label, action_name in buttons:
                btn = Gtk.Button(label=label)
                if action_name == "app.new-connection":
                    btn.add_css_class("pac-primary")
                btn.set_hexpand(True)
                btn.connect("clicked", self._on_empty_action_clicked, action_name)
                buttons_box.append(btn)
            box.append(buttons_box)

        return box

    # -- data refresh ------------------------------------------------------

    def _on_config_changed(self, _store: ConfigStore) -> None:
        """Schedule a refresh of the sidebar lists after a config change."""
        if self._refresh_id is None:
            self._refresh_id = GLib.idle_add(self._refresh_idle)

    def _on_tree_filter_changed(self, _tree_view: ConnectionTreeView, text: str) -> None:
        """Forward filter change from the connections tree to the sidebar."""
        self.emit("filter-changed", text)

    def _refresh_idle(self) -> bool:
        self._refresh_id = None
        self._refresh_lists()
        return False

    def refresh(self) -> None:
        """Refresh the tab contents from the current config immediately."""
        self._refresh_lists()

    def _refresh_lists(self) -> None:
        self._refresh_connections_state()
        self._refresh_favourites()
        self._refresh_clusters()

    def _refresh_connections_state(self) -> None:
        has_connections = len(self._tree) > 0
        self._connections_scrolled.set_visible(has_connections)
        self._connections_empty.set_visible(not has_connections)

    def _refresh_favourites(self) -> None:
        self._favourites_list.remove_all()
        self._favourite_row_ids.clear()
        favourites = [
            entity
            for entity in self._tree.flatten(include_groups=False)
            if isinstance(entity, Connection) and entity.favourite
        ]
        for connection in favourites:
            row = Adw.ActionRow()
            row.set_title(connection.name)
            row.set_subtitle(connection.host or connection.type.value)
            icon_name = (
                connection.icon
                if connection.icon and icon_available(connection.icon)
                else "utilities-terminal-symbolic"
            )
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(16)
            row.add_prefix(icon)
            # Open on double click (like the Connections tree), not single
            # click; single click just selects. Right click opens the same
            # context menu as the Connections tab.
            row.set_activatable(False)
            left = Gtk.GestureClick.new()
            left.set_button(1)
            left.connect("pressed", self._on_favourite_left_pressed, connection.id)
            row.add_controller(left)
            right = Gtk.GestureClick.new()
            right.set_button(3)
            right.connect("released", self._on_favourite_right_click, row, connection.id)
            row.add_controller(right)
            self._favourite_row_ids[row] = connection.id
            self._favourites_list.append(row)
        self._favourites_scrolled.set_visible(bool(favourites))
        self._favourites_empty.set_visible(not favourites)

    def _on_favourites_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        """Enter opens the selected favourite (keyboard equivalent of a double click)."""
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            row = self._favourites_list.get_selected_row()
            connection_id = self._favourite_row_ids.get(row) if row is not None else None
            if connection_id is not None:
                self.emit("connection-activated", connection_id)
                return True
        return False

    def _on_favourite_left_pressed(
        self,
        _gesture: Gtk.GestureClick,
        n_press: int,
        _x: float,
        _y: float,
        connection_id: str,
    ) -> None:
        """A favourite opens on double click; a single click only selects it."""
        if n_press >= 2:
            self.emit("connection-activated", connection_id)

    def _on_favourite_right_click(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        x: float,
        y: float,
        row: Gtk.Widget,
        connection_id: str,
    ) -> None:
        """Right-click a favourite: the Connections-tab menu for this connection.

        The menu's actions are window actions that operate on the tree's
        current selection, so the connection is selected in the tree first.
        """
        self._tree_view.select_entity(connection_id)
        menu = menus.build_tree_context_menu(
            is_group=False,
            is_connection=True,
            multi_select=False,
            is_favourite=True,
        )
        self._popup_row_menu(row, menu, x, y)

    def _popup_row_menu(self, row: Gtk.Widget, menu: Gio.Menu, x: float, y: float) -> None:
        """Pop *menu* up at (x, y) relative to *row*."""
        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(row)
        pointing = Gdk.Rectangle()
        pointing.x = int(x)
        pointing.y = int(y)
        pointing.width = 1
        pointing.height = 1
        popover.set_pointing_to(pointing)
        popover.popup()

    def _refresh_clusters(self) -> None:
        self._clusters_list.remove_all()
        self._cluster_members_box.clear()
        self._cluster_chevron.clear()
        self._cluster_header_rows.clear()
        # all_clusters includes ephemeral ("Open in Cluster") groups; they are
        # marked as temporary in the subtitle so the two kinds stay distinct.
        if self._config_store is not None:
            clusters = self._config_store.all_clusters
            ephemeral_ids = {c.id for c in self._config_store.ephemeral_clusters}
        else:
            clusters = []
            ephemeral_ids = set()
        for cluster in clusters:
            row = Adw.ActionRow()
            row.set_title(cluster.name)
            if cluster.id in ephemeral_ids:
                row.set_subtitle(
                    _("{count} members · temporary").format(count=len(cluster.members))
                )
            else:
                row.set_subtitle(_("{count} members").format(count=len(cluster.members)))
            icon = Gtk.Image.new_from_icon_name("view-grid-symbolic")
            icon.set_pixel_size(16)
            row.add_prefix(icon)
            # Single click expands/collapses and double click opens (gestures
            # below), so the header row is deliberately not activatable.
            row.set_activatable(False)
            chevron = Gtk.Image.new_from_icon_name("pan-end-symbolic")
            chevron.add_css_class("dim-label")
            row.add_suffix(chevron)
            self._cluster_chevron[cluster.id] = chevron

            left = Gtk.GestureClick.new()
            left.set_button(1)
            left.connect("pressed", self._on_cluster_left_pressed, cluster.id)
            row.add_controller(left)

            # Right-click opens a small action menu (open / open in windows /
            # broadcast / edit) instead of requiring the Clusters editor.
            right = Gtk.GestureClick.new()
            right.set_button(3)
            right.connect("released", self._on_cluster_row_released, row, cluster.id)
            row.add_controller(right)
            self._cluster_header_rows[row] = cluster.id
            self._clusters_list.append(row)

            # Member connections, revealed when the cluster is expanded. Each
            # opens on DOUBLE click (once), like every other connection row —
            # a single click does nothing, so it can no longer fire by accident
            # and a double click can no longer open it twice. Plain widgets,
            # not Adw.ActionRow: an ActionRow may only be a direct child of a
            # Gtk.ListBox, and these live in a box inside one row.
            members_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            members_box.set_margin_start(28)
            for conn_id in cluster.members:
                entity = self._tree.get(conn_id) if conn_id in self._tree else None
                if not isinstance(entity, Connection):
                    continue
                member_icon_name = (
                    entity.icon
                    if entity.icon and icon_available(entity.icon)
                    else "utilities-terminal-symbolic"
                )
                member_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                member_row.add_css_class("cluster-member-row")
                member_row.set_halign(Gtk.Align.FILL)
                member_row.set_hexpand(True)
                member_icon = Gtk.Image.new_from_icon_name(member_icon_name)
                member_icon.set_pixel_size(16)
                member_row.append(member_icon)
                name_label = Gtk.Label(label=entity.name, xalign=0)
                name_label.set_ellipsize(3)
                name_label.set_hexpand(True)
                member_row.append(name_label)
                if entity.host:
                    host_label = Gtk.Label(label=entity.host, xalign=1)
                    host_label.add_css_class("dim-label")
                    host_label.add_css_class("caption")
                    host_label.set_ellipsize(3)
                    member_row.append(host_label)
                member_gesture = Gtk.GestureClick.new()
                member_gesture.set_button(1)
                member_gesture.connect("pressed", self._on_cluster_member_pressed, entity.id)
                member_row.add_controller(member_gesture)
                members_box.append(member_row)
            container = Gtk.ListBoxRow()
            container.set_selectable(False)
            container.set_child(members_box)
            self._cluster_members_box[cluster.id] = container
            self._clusters_list.append(container)

            self._apply_cluster_expand(cluster.id)

        self._clusters_scrolled.set_visible(bool(clusters))
        self._clusters_empty.set_visible(not clusters)

    def _apply_cluster_expand(self, cluster_id: str) -> None:
        """Show/hide a cluster's member list and flip its chevron."""
        expanded = cluster_id in self._cluster_expanded
        container = self._cluster_members_box.get(cluster_id)
        if container is not None:
            container.set_visible(expanded)
        chevron = self._cluster_chevron.get(cluster_id)
        if chevron is not None:
            chevron.set_from_icon_name("pan-down-symbolic" if expanded else "pan-end-symbolic")
        # Toggling a row's visibility does not always repaint the area it freed
        # (a sliver of the collapsed list was left on screen); force a redraw.
        self._clusters_list.queue_draw()

    def _toggle_cluster_expand(self, cluster_id: str) -> None:
        if cluster_id in self._cluster_expanded:
            self._cluster_expanded.discard(cluster_id)
        else:
            self._cluster_expanded.add(cluster_id)
        self._apply_cluster_expand(cluster_id)

    def _cancel_cluster_click_timer(self, cluster_id: str) -> None:
        timer_id = self._cluster_click_timer.pop(cluster_id, None)
        if timer_id is not None:
            GLib.source_remove(timer_id)

    def _fire_cluster_single_click(self, cluster_id: str) -> bool:
        """One-shot timer callback: a lone click expands/collapses."""
        self._cluster_click_timer.pop(cluster_id, None)
        self._toggle_cluster_expand(cluster_id)
        return False

    def _on_cluster_left_pressed(
        self,
        _gesture: Gtk.GestureClick,
        n_press: int,
        _x: float,
        _y: float,
        cluster_id: str,
    ) -> None:
        """Single click expands/collapses; double click opens the cluster.

        A double click fires ``n_press == 1`` first, so the expand toggle is
        deferred briefly and cancelled when a second press arrives (which opens
        instead). This mirrors the Connections tree's single-select /
        double-activate split so the two tabs behave consistently.
        """
        if n_press == 1:
            self._cancel_cluster_click_timer(cluster_id)
            self._cluster_click_timer[cluster_id] = GLib.timeout_add(
                CLUSTER_CLICK_DELAY_MS, self._fire_cluster_single_click, cluster_id
            )
        elif n_press >= 2:
            self._cancel_cluster_click_timer(cluster_id)
            self.emit("cluster-activated", cluster_id)

    def _on_clusters_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        """Enter opens the selected cluster; Space expands/collapses it.

        Keyboard equivalents of the mouse interactions (double click opens,
        single click expands), since header rows are not single-click
        activatable.
        """
        row = self._clusters_list.get_selected_row()
        cluster_id = self._cluster_header_rows.get(row) if row is not None else None
        if cluster_id is None:
            return False
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.emit("cluster-activated", cluster_id)
            return True
        if keyval == Gdk.KEY_space:
            self._toggle_cluster_expand(cluster_id)
            return True
        return False

    def _find_cluster(self, cluster_id: str) -> Any | None:
        """The :class:`~pac_manager.core.model.Cluster` with *cluster_id*
        (saved or ephemeral)."""
        if self._config_store is None:
            return None
        for cluster in self._config_store.all_clusters:
            if cluster.id == cluster_id:
                return cluster
        return None

    def _on_cluster_row_released(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        _x: float,
        _y: float,
        row: Gtk.Widget,
        cluster_id: str,
    ) -> None:
        """Show the cluster action menu for the row that was right-clicked."""
        cluster = self._find_cluster(cluster_id)
        if cluster is None:
            return
        broadcasting = (
            self._broadcast_state(cluster_id) if self._broadcast_state is not None else False
        )
        items: list[tuple[str, str]] = [
            (_("Open"), "open"),
            (_("Open Each in Separate Windows"), "open-windows"),
            (
                _("Disable Broadcast") if broadcasting else _("Enable Broadcast"),
                "broadcast",
            ),
        ]
        # The cluster editor only manages saved clusters; an ephemeral group
        # exists just for its open sessions, so it gets no "Edit…" entry.
        ephemeral_ids = (
            {c.id for c in self._config_store.ephemeral_clusters}
            if self._config_store is not None
            else set()
        )
        if cluster_id not in ephemeral_ids:
            items.append((_("Edit…"), "edit"))

        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        for label, action in items:
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)

            def _clicked(_b: Gtk.Button, action: str = action) -> None:
                popover.popdown()
                self.emit("cluster-action-requested", cluster_id, action)

            button.connect("clicked", _clicked)
            box.append(button)
        popover.set_child(box)
        popover.set_parent(row)
        popover.popup()

    # -- activation --------------------------------------------------------

    def _on_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        self._tree_view.set_filter_text(entry.get_text())

    def _on_cluster_member_pressed(
        self,
        _gesture: Gtk.GestureClick,
        n_press: int,
        _x: float,
        _y: float,
        connection_id: str,
    ) -> None:
        """A member row inside an expanded cluster opens on double click only."""
        if n_press >= 2:
            self.emit("connection-activated", connection_id)

    def _on_empty_action_clicked(self, _button: Gtk.Button, action_name: str) -> None:
        self.emit("action-requested", action_name)

    def do_destroy(self) -> None:
        """Clean up the config subscription and any pending refresh/timers."""
        if self._refresh_id is not None:
            GLib.source_remove(self._refresh_id)
            self._refresh_id = None
        for timer_id in self._cluster_click_timer.values():
            GLib.source_remove(timer_id)
        self._cluster_click_timer.clear()
        if hasattr(self, "_unsubscribe"):
            self._unsubscribe()
        if hasattr(self, "_unsubscribe_ephemeral"):
            self._unsubscribe_ephemeral()
        super().do_destroy()

    @property
    def tree_view(self) -> ConnectionTreeView:
        return self._tree_view

    @property
    def stack(self) -> Gtk.Stack:
        return self._stack
