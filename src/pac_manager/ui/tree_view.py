"""Connection tree view using Gtk.ListView + Gtk.TreeListModel (P2-03).

Displays the connection tree with groups, expand/collapse, icons, color dots,
and running badges. Uses a flattened filtered store for performance.
"""

from __future__ import annotations

import logging
from gettext import gettext as _
from typing import TYPE_CHECKING, Any, ClassVar

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk  # noqa: E402

from pac_manager.core.model import Connection, Entity, Group  # noqa: E402
from pac_manager.ui import menus  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.tree import Tree

log = logging.getLogger(__name__)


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
        self._is_running = running
        self._running_count = count
        self.notify("is-running")
        self.notify("running-count")

    def set_expanded(self, value: bool) -> None:
        if self._expanded != value:
            self._expanded = value
            self.notify("expanded")


class ConnectionTreeView(Gtk.ListView):  # type: ignore[misc]
    """A Gtk.ListView displaying the connection tree with expand/collapse."""

    __gsignals__: ClassVar[dict[str, tuple[Any, ...]]] = {
        "entity-activated": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "entity-selected": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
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

        # Store expanded state per group id
        self._expanded_groups: set[str] = set()
        self._expand_persist_id: int | None = None

        self._setup_factory()
        self._setup_model()
        self._populate()

        self.set_model(self._selection_model)
        self.set_factory(self._factory)
        self.set_show_separators(False)

        # Keyboard navigation
        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(controller)

        # Right-click context menu
        gesture = Gtk.GestureClick.new()
        gesture.set_button(3)
        gesture.connect("released", self._on_right_click)
        self.add_controller(gesture)

        # Double-click / Enter to connect (detected via n_press in pressed signal)
        gesture_dbl = Gtk.GestureClick.new()
        gesture_dbl.connect("pressed", self._on_double_click)
        self.add_controller(gesture_dbl)

        # Focus handling
        self.connect("notify::focus-within", self._on_focus_changed)

        # Subscribe to config store changes
        if self._config_store is not None:
            self._unsubscribe = self._config_store.subscribe(self._on_config_changed)
        else:
            self._unsubscribe = lambda: None

    def _on_config_changed(self, store: ConfigStore) -> None:
        """Handle configuration changes - refresh tree incrementally."""
        # Use idle_add to run on main loop after the change is processed
        GLib.idle_add(self._incremental_refresh)

    def _incremental_refresh(self) -> bool:
        """Refresh the tree incrementally, preserving expansion and selection."""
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
        """Persist expanded groups to config store."""
        if self._config_store is None:
            return False
        with self._config_store.transaction():
            # Update expanded state on groups in the tree
            for item in self._store:
                if isinstance(item, TreeItem) and item.is_group:
                    group = self._tree.get(item.entity.id)
                    if isinstance(group, Group):
                        group.expanded = item.expanded
            self._config_store.save()
        self._expand_persist_id = None
        return False

    def do_destroy(self) -> None:
        """Clean up subscription on destroy."""
        if hasattr(self, "_unsubscribe"):
            self._unsubscribe()
        super().do_destroy()

    def _setup_factory(self) -> None:
        """Set up the list item factory."""
        self._factory.connect("setup", self._on_factory_setup)
        self._factory.connect("bind", self._on_factory_bind)

    def _setup_model(self) -> None:
        """Set up the filter model."""
        # Filter is set later via set_filter_text
        pass

    def _populate(self) -> None:
        """Populate the store with a flattened view of the tree."""
        self._store.splice(0, self._store.get_n_items(), [])
        self._add_children(None, depth=0)

    def _add_children(self, parent_id: str | None, depth: int) -> None:
        """Recursively add children to the store."""
        children = self._tree.children(parent_id)
        for child in children:
            if isinstance(child, Group):
                expanded = child.id in self._expanded_groups or child.expanded
                if expanded:
                    self._expanded_groups.add(child.id)
                else:
                    self._expanded_groups.discard(child.id)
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

        # Expander arrow (for groups)
        expander = Gtk.Image()
        expander.set_icon_name("pan-down-symbolic")
        expander.set_pixel_size(16)
        expander.add_css_class("tree-expander")
        box.append(expander)

        # Indentation for depth
        indent = Gtk.Box()
        indent.set_hexpand(False)
        box.append(indent)

        # Color dot (optional)
        color_dot = Gtk.Box()
        color_dot.set_size_request(10, 10)
        color_dot.add_css_class("tree-color-dot")
        box.append(color_dot)

        # Icon
        icon = Gtk.Image()
        icon.set_pixel_size(16)
        icon.set_icon_name("utilities-terminal-symbolic")
        box.append(icon)

        # Name label
        label = Gtk.Label()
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

        # Update expander
        if item.is_group:
            expander.set_visible(True)
            icon_name = "pan-down-symbolic" if item.expanded else "pan-end-symbolic"
            expander.set_from_icon_name(icon_name)
        else:
            expander.set_visible(False)

        # Update color dot
        if item.color:
            color_dot.set_visible(True)
            # We'll set the color via CSS class or inline style
            color_dot.remove_css_class("tree-color-dot")
            color_dot.add_css_class("tree-color-dot")
            # Note: actual color is set via CSS variable or inline style in real app
        else:
            color_dot.set_visible(False)

        # Update icon
        if item.icon:
            icon.set_from_icon_name(item.icon)
        elif item.is_connection:
            icon.set_from_icon_name("utilities-terminal-symbolic")
        else:
            icon.set_from_icon_name("folder-symbolic")

        # Update label
        label.set_label(item.name)
        if item.is_running:
            label.add_css_class("running")
        else:
            label.remove_css_class("running")

        # Update running badge
        if item.is_running and item.running_count > 1:
            badge.set_label(str(item.running_count))
            badge.set_visible(True)
        else:
            badge.set_visible(False)

        # Accessibility
        list_item.set_selectable(True)
        list_item.set_activatable(item.is_connection)

    def _on_key_pressed(
        self, _controller: Gtk.EventControllerKey, keyval: int, keycode: int, state: int
    ) -> bool:
        """Handle keyboard navigation."""
        from gi.repository import Gdk

        selection = self._selection_model
        n_items = selection.get_model().get_n_items()

        if n_items == 0:
            return False

        # Get current selection
        selected = list(selection.get_selection())
        current = selected[-1] if selected else -1

        if keyval == Gdk.KEY_Up:
            if current > 0:
                selection.unselect_all()
                selection.select_item(current - 1, True)
            return True
        elif keyval == Gdk.KEY_Down:
            if current < n_items - 1:
                selection.unselect_all()
                selection.select_item(current + 1, True)
            return True
        elif keyval == Gdk.KEY_Left:
            if current >= 0:
                item = self._get_item_at(current)
                if item and item.is_group and item.expanded:
                    self._toggle_expand(current)
            return True
        elif keyval == Gdk.KEY_Right:
            if current >= 0:
                item = self._get_item_at(current)
                if item and item.is_group and not item.expanded:
                    self._toggle_expand(current)
            return True
        elif keyval == Gdk.KEY_Return:
            if current >= 0:
                item = self._get_item_at(current)
                if item and item.is_connection:
                    self.emit("entity-activated", item.entity.id)
            return True
        elif keyval == Gdk.KEY_Space:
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

    def _get_item_at(self, position: int) -> TreeItem | None:
        """Get the TreeItem at the given position in the filtered model."""
        model = self._selection_model.get_model()
        if position < 0 or position >= model.get_n_items():
            return None
        item = model.get_item(position)
        return item if isinstance(item, TreeItem) else None

    def _get_list_item_at(self, position: int) -> Gtk.ListItem | None:
        """Get the Gtk.ListItem widget at the given position."""
        if position < 0:
            return None
        # Get the list item from the list view's factory
        # This is a bit tricky - we need to access the list view's children
        # For now, use a simpler approach: iterate through list view children
        # In practice, the factory creates list items on demand
        return None  # Placeholder - would need more complex implementation

    def _toggle_expand(self, position: int) -> None:
        """Toggle expansion of a group at the given position."""
        item = self._get_item_at(position)
        if not item or not item.is_group:
            return

        item.set_expanded(not item.expanded)
        self._refresh()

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
                selection.select_item(i, True)

    def _start_rename(self, position: int) -> None:
        """Start rename of the item at position using a dialog."""
        item = self._get_item_at(position)
        if not item:
            return

        window = self.get_root()
        if not isinstance(window, Gtk.Window):
            return

        dialog = Adw.EntryDialog.new(
            window,
            _("Rename"),
            _("Enter a new name for %s:") % item.entity.name,
            item.entity.name,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("ok", _("OK"))
        dialog.set_default_response("ok")
        dialog.set_close_response("cancel")
        dialog.set_extra_child(None)

        def on_response(dialog: Adw.EntryDialog, response: str) -> None:
            if response == "ok":
                new_name = dialog.get_text().strip()
                if new_name and new_name != item.entity.name:
                    item.entity.name = new_name
                    if self._config_store is not None:
                        self._config_store.save()
                    self._incremental_refresh()
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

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
        dialog = Adw.MessageDialog.new(
            window, _("Delete %d item(s)?") % count, _("This action cannot be undone.")
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete"))
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def on_response(dialog: Adw.MessageDialog, response: str) -> None:
            if response == "delete":
                self._perform_delete(selected_ids)
            dialog.destroy()

        dialog.connect("response", on_response)
        dialog.present()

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
            self._selection_model.unselect_all()
            self._selection_model.select_item(pos, True)
        self._show_context_menu_at(x, y)

    def _on_double_click(self, gesture: Gtk.GestureClick, n_press: int, x: float, y: float) -> None:
        """Handle double-click to connect/edit."""
        if n_press == 2:
            pos = self._get_position_at(x, y)
            if pos >= 0:
                item = self._get_item_at(pos)
                if item:
                    if item.is_connection:
                        self.emit("entity-activated", item.entity.id)
                    elif item.is_group:
                        self._toggle_expand(pos)

    def _get_position_at(self, x: float, y: float) -> int:
        """Get the position in the list at the given coordinates."""
        # Use Gtk.ListView's built-in method
        pos, _ = self.get_position_at_coords(x, y)
        return int(pos) if pos is not None else -1

    def _show_context_menu_at(self, x: float, y: float) -> None:
        """Show context menu at the given coordinates."""
        selected_ids = self._get_selected_entity_ids()
        if not selected_ids:
            return

        # Determine selection type
        multi_select = len(selected_ids) > 1
        is_group = False
        is_connection = False
        if not multi_select:
            item = self._get_item_at(self._get_selected_position())
            if item:
                is_group = item.is_group
                is_connection = item.is_connection

        menu = menus.build_tree_context_menu(
            selected_ids,
            is_group=is_group,
            is_connection=is_connection,
            multi_select=multi_select,
        )

        popover = Gtk.PopoverMenu.new_from_model(menu)
        popover.set_parent(self)
        popover.set_pointing_to(Gdk.Rectangle.new(int(x), int(y), 1, 1))
        popover.popup()

    def _show_context_menu_at_cursor(self) -> None:
        """Show context menu at the current cursor position (Shift+F10)."""
        pos = self._get_selected_position()
        if pos < 0:
            return
        # Get approximate position of the selected row
        item = self._get_item_at(pos)
        if not item:
            return
        # Use a reasonable default position
        x = 50
        y = pos * 30  # approximate
        self._show_context_menu_at(x, y)

    def _on_focus_changed(self, _view: Gtk.ListView, _pspec: GObject.ParamSpec) -> None:
        """Handle focus changes."""
        pass

    def set_filter_text(self, text: str) -> None:
        """Set the filter text for the tree."""
        if not text:
            self._filter_model.set_filter(None)
        else:
            filter_text = text.casefold()

            def filter_func(item: TreeItem) -> bool:
                name_match = filter_text in item.name.casefold()
                host_match = bool(
                    isinstance(item.entity, Connection)
                    and item.entity.host
                    and filter_text in item.entity.host.casefold()
                )
                return name_match or host_match

            self._filter_model.set_filter(Gtk.CustomFilter.new(filter_func))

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

    def set_running(self, entity_id: str, running: bool, count: int = 0) -> None:
        """Mark an entity as running or not."""
        for i in range(self._store.get_n_items()):
            item = self._store.get_item(i)
            if isinstance(item, TreeItem) and item.entity.id == entity_id:
                item.set_running(running, count)
                break

    def expand_all(self) -> None:
        """Expand all groups."""
        for item in self._store:
            if isinstance(item, TreeItem) and item.is_group:
                item.set_expanded(True)
        self._refresh()

    def collapse_all(self) -> None:
        """Collapse all groups."""
        for item in self._store:
            if isinstance(item, TreeItem) and item.is_group:
                item.set_expanded(False)
        self._refresh()


class ConnectionSidebar(Gtk.Box):  # type: ignore[misc]
    """The sidebar widget containing the connection tree with filter."""

    def __init__(
        self, tree: Tree, actions: Gio.ActionMap, config_store: ConfigStore | None = None
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("pac-sidebar")

        self._tree_view = ConnectionTreeView(tree, actions, config_store)

        # Filter entry
        self._filter_entry = Gtk.SearchEntry()
        self._filter_entry.set_placeholder_text(_("Filter connections"))
        self._filter_entry.connect("changed", self._on_filter_changed)

        # Tree view in a scrolled window
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(self._tree_view)
        scrolled.set_vexpand(True)

        self.append(self._filter_entry)
        self.append(scrolled)

    def _on_filter_changed(self, entry: Gtk.SearchEntry) -> None:
        self._tree_view.set_filter_text(entry.get_text())

    @property
    def tree_view(self) -> ConnectionTreeView:
        return self._tree_view
