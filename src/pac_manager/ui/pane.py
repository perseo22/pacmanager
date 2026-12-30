"""Pane tree model and view (P3-07).

Implements recursive pane tree with Gtk.Paned construction from PaneNode,
terminal widget embedding, and split/focus/close/equalize actions.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from pac_manager.ui.terminal import TerminalWidget  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import TerminalSettings

log = logging.getLogger(__name__)


class PaneOrientation(Enum):
    """Pane split orientation."""

    HORIZONTAL = "horizontal"  # Side by side (split right)
    VERTICAL = "vertical"  # Top/bottom (split down)


@dataclass
class PaneNode:
    """Node in the pane tree.

    A pane is either a leaf containing a terminal, or a split
    containing two child panes with an orientation and divider position.
    """

    # Unique identifier for this pane node
    id: str = field(default_factory=lambda: uuid4().hex[:12])

    # For leaf nodes: the terminal widget
    terminal: TerminalWidget | None = None

    # For split nodes: orientation and children
    orientation: PaneOrientation | None = None
    position: int = 0  # Divider position (0-1000, 500 = center)
    child1: PaneNode | None = None
    child2: PaneNode | None = None

    # Parent reference (set when added to tree)
    parent: PaneNode | None = None

    # GTK widget for this node (Gtk.Paned for splits, terminal container for leaves)
    widget: Gtk.Widget | None = None

    def is_leaf(self) -> bool:
        """Return True if this is a leaf node (contains a terminal)."""
        return self.terminal is not None

    def is_split(self) -> bool:
        """Return True if this is a split node."""
        return self.orientation is not None

    def set_child1(self, child: PaneNode) -> None:
        """Set first child and update parent reference."""
        self.child1 = child
        if child:
            child.parent = self

    def set_child2(self, child: PaneNode) -> None:
        """Set second child and update parent reference."""
        self.child2 = child
        if child:
            child.parent = self


class PaneController:
    """Controls a pane tree and its GTK widget representation.

    Manages the recursive tree of PaneNode objects and their corresponding
    Gtk.Paned widgets. Handles split, focus, close, and equalize operations.
    """

    def __init__(
        self,
        config_store: ConfigStore | None = None,
        on_focus_change: Callable[[PaneNode], None] | None = None,
    ) -> None:
        """Initialize the pane controller.

        Args:
            config_store: Optional config store for settings
            on_focus_change: Callback when focus changes to a different terminal
        """
        self._config_store = config_store
        self._on_focus_change = on_focus_change
        self._root: PaneNode | None = None
        self._focused_leaf: PaneNode | None = None
        self._leaf_nodes: list[PaneNode] = []  # All leaf nodes in order
        #: Optional callback invoked whenever the tree root widget changes
        #: (split at root, closing the root pane). Owners use it to reparent
        #: the new root into whatever container displays the tree — an
        #: ``Adw.TabPage`` cannot swap its child, so a stable container is
        #: required and this is the hook that keeps it in sync.
        self.on_root_changed: Callable[[], None] | None = None

    @property
    def root(self) -> PaneNode | None:
        return self._root

    @property
    def focused_leaf(self) -> PaneNode | None:
        return self._focused_leaf

    @property
    def leaves(self) -> list[PaneNode]:
        """All leaf nodes, in tree order."""
        return list(self._leaf_nodes)

    @property
    def widget(self) -> Gtk.Widget | None:
        """Return the root GTK widget for this pane tree."""
        return self._root.widget if self._root else None

    def _notify_root_changed(self) -> None:
        """Tell the owner that ``widget`` may now be a different widget."""
        if self.on_root_changed is not None:
            self.on_root_changed()

    def create_initial_leaf(
        self,
        settings: TerminalSettings | None = None,
    ) -> PaneNode:
        """Create the initial leaf pane with a terminal.

        Args:
            settings: Terminal settings to apply

        Returns:
            The created leaf PaneNode
        """
        from pac_manager.core.model import TerminalSettings

        terminal = TerminalWidget(
            settings=settings or TerminalSettings(), config_store=self._config_store
        )
        leaf = PaneNode(terminal=terminal)
        leaf.widget = terminal  # The terminal is already a Gtk.ScrolledWindow
        self._root = leaf
        self._leaf_nodes = [leaf]
        self._focused_leaf = leaf
        self._connect_terminal_signals(terminal)
        return leaf

    def _connect_terminal_signals(self, terminal: TerminalWidget) -> None:
        """Connect signals for a terminal widget."""
        # Focus tracking using Gtk.EventControllerFocus (GTK 4)
        focus_controller = Gtk.EventControllerFocus.new()
        focus_controller.connect("enter", self._on_terminal_focus_enter, terminal)
        terminal.get_terminal().add_controller(focus_controller)

    def _on_terminal_focus_enter(
        self, _controller: Gtk.EventControllerFocus, terminal: TerminalWidget
    ) -> None:
        """Handle terminal focus enter event."""
        # Find the leaf node for this terminal
        for leaf in self._leaf_nodes:
            if leaf.terminal == terminal:
                self._focused_leaf = leaf
                if self._on_focus_change:
                    self._on_focus_change(leaf)
                break

    def split_right(self) -> PaneNode | None:
        """Split the focused pane horizontally (side by side).

        Returns:
            The new leaf pane created, or None if no focused pane.
        """
        return self._split_focused(PaneOrientation.HORIZONTAL)

    def split_down(self) -> PaneNode | None:
        """Split the focused pane vertically (top/bottom).

        Returns:
            The new leaf pane created, or None if no focused pane.
        """
        return self._split_focused(PaneOrientation.VERTICAL)

    def _split_focused(self, orientation: PaneOrientation) -> PaneNode | None:
        """Split the currently focused leaf pane.

        Args:
            orientation: Split orientation

        Returns:
            The new leaf pane created, or None if no focused pane.
        """
        if not self._focused_leaf or not self._focused_leaf.is_leaf():
            return None

        # Create new terminal for the new pane
        from pac_manager.core.model import TerminalSettings

        new_terminal = TerminalWidget(settings=TerminalSettings(), config_store=self._config_store)
        new_leaf = PaneNode(terminal=new_terminal)
        new_leaf.widget = new_terminal
        self._connect_terminal_signals(new_terminal)

        # Create split node
        split = PaneNode(
            orientation=orientation,
            position=500,  # Center
        )

        # Replace focused leaf with split in the tree
        old_leaf = self._focused_leaf
        parent = old_leaf.parent
        root_before = self._root
        # Which slot of the parent split the old leaf occupied, so the parent's
        # visible Paned can be updated after the split is built.
        old_leaf_was_child1 = parent is not None and parent.child1 is old_leaf

        if parent is None:
            # Focused leaf was root
            split.set_child1(old_leaf)
            split.set_child2(new_leaf)
            self._root = split
        else:
            # Replace old_leaf with split in parent
            if parent.child1 == old_leaf:
                parent.set_child1(split)
            else:
                parent.set_child2(split)
            split.set_child1(old_leaf)
            split.set_child2(new_leaf)

        # Build GTK widget for the split
        self._build_split_widget(split)

        if parent is not None:
            # Splitting inside an existing split: swap the old leaf's widget for
            # the new split's Paned in the parent Paned. _build_split_widget
            # detached the old widget (clearing the parent's slot, so this set
            # cannot hit a stale child pointer), leaving the parent showing an
            # empty gap and the new split invisible if this is skipped.
            self._set_paned_child(parent.widget, split.widget, old_leaf_was_child1)

        if self._root is not root_before:
            # Splitting the root reparents the old root widget into the new
            # Paned, so the displaying container must adopt the new root.
            self._notify_root_changed()

        # Update leaf nodes list
        self._rebuild_leaf_list()

        # Focus the new pane
        self._focused_leaf = new_leaf
        new_terminal.get_terminal().grab_focus()

        if self._on_focus_change:
            self._on_focus_change(new_leaf)

        return new_leaf

    def _build_split_widget(self, split: PaneNode) -> None:
        """Build the GTK widget for a split node."""
        if split.orientation == PaneOrientation.HORIZONTAL:
            paned = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        else:
            paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)

        # Set position (0-1000 scale, GTK uses pixels but we store as ratio)
        # We'll set the actual pixel position when the widget is realized
        split.widget = paned

        # Add children. The widgets may already be parented (the old root lives
        # in the page's display container, or an ancestor Paned); Gtk.Paned
        # requires parentless children, so detach first. _detach also clears the
        # old Paned's child slot — a plain unparent() leaves a stale pointer
        # that makes a later set_*_child() unparent the wrong widget.
        if split.child1 and split.child1.widget:
            child1 = split.child1.widget
            self._detach(child1)
            paned.set_start_child(child1)
        if split.child2 and split.child2.widget:
            child2 = split.child2.widget
            self._detach(child2)
            paned.set_end_child(child2)

        # NOTE: do NOT set the divider position at `realize`. At realize the
        # Paned's allocation is still 0x0, so a proportional position computed
        # there is 0 and collapses the start child to ~0px — the desktop
        # "split shows no second pane" bug. Gtk.Paned's own default is an even
        # split, which matches split.position's default (500 = center); a
        # proportional position is applied once allocated via
        # _position_paned_when_allocated, and equalize_panes() sets one
        # explicitly while the panes are visible.
        self._position_paned_when_allocated(paned, split)

    @staticmethod
    def _position_paned_when_allocated(
        paned: Gtk.Paned, split: PaneNode, _attempt: int = 0
    ) -> None:
        """Set the divider proportionally once the Paned has a real allocation.

        ``realize`` fires before the first allocation (allocation is 0x0), so
        positioning there collapses a pane. Poll briefly via a timeout until
        the Paned is allocated, then place the divider at ``split.position``
        (a 0-1000 ratio). Giving up just leaves Gtk.Paned's even default.
        """
        horizontal = split.orientation == PaneOrientation.HORIZONTAL
        # get_width()/get_height() return the allocated size (-1 before the
        # first allocation); get_allocated_* is deprecated in GTK4.
        size = paned.get_width() if horizontal else paned.get_height()
        if size > 0:
            paned.set_position(int(size * split.position / 1000))
            return
        if _attempt < 60:
            GLib.timeout_add(
                10, PaneController._position_paned_when_allocated, paned, split, _attempt + 1
            )

    @staticmethod
    def _detach(widget: Gtk.Widget) -> None:
        """Remove *widget* from its parent, clearing a Paned slot if needed.

        ``Gtk.Paned`` keeps a child pointer after ``unparent()``, so a plain
        unparent leaves a *stale* child that a later ``set_*_child()`` on that
        Paned would unparent again — yanking the widget out of whatever new
        parent it moved to (the desktop "split loses the terminal" bug). Clearing
        the slot with ``set_*_child(None)`` first removes that trap.
        """
        parent = widget.get_parent()
        if parent is None:
            return
        if isinstance(parent, Gtk.Paned):
            if parent.get_start_child() is widget:
                parent.set_start_child(None)
            elif parent.get_end_child() is widget:
                parent.set_end_child(None)
        if widget.get_parent() is not None:
            widget.unparent()

    @staticmethod
    def _set_paned_child(
        paned_widget: Gtk.Widget | None, child: Gtk.Widget | None, is_start: bool
    ) -> None:
        """Place *child* in *paned_widget*'s start or end slot."""
        if not isinstance(paned_widget, Gtk.Paned) or child is None:
            return
        if is_start:
            paned_widget.set_start_child(child)
        else:
            paned_widget.set_end_child(child)

    def close_focused_pane(self) -> bool:
        """Close the currently focused pane.

        Returns:
            True if a pane was closed, False if not (e.g., only one pane).
        """
        return self.close_leaf(self._focused_leaf)

    def close_leaf(self, leaf: PaneNode | None, *, focus: bool = True) -> bool:
        """Close *leaf*, collapsing its parent split into the sibling.

        Works for any leaf of the tree, not only the focused one (used when a
        split session ends and only its own pane must disappear — the sibling
        panes stay live). Focus moves to the sibling only when the closed pane
        owned it, or when the focused leaf disappeared with it. *focus* False
        updates the controller's focused leaf without grabbing keyboard focus,
        for a pane closing on a background tab.

        Returns:
            True if the pane was closed, False if *leaf* is not a closable
            leaf of this tree (None, the only pane, or already gone).
        """
        if leaf is None or not leaf.is_leaf():
            return False
        if leaf not in self._leaf_nodes:
            return False

        leaf_to_close = leaf
        parent = leaf_to_close.parent
        root_before = self._root

        if parent is None:
            # The only pane (root leaf) cannot be closed this way.
            return False

        # Determine sibling
        sibling = parent.child2 if parent.child1 == leaf_to_close else parent.child1

        if sibling is None:
            # Should not happen for a split node, but handle gracefully
            return False

        was_focused = self._focused_leaf is leaf_to_close

        # Replace parent with sibling in grandparent
        grandparent = parent.parent
        # Which slot of the grandparent the discarded parent occupied, so the
        # sibling's widget goes into the same slot.
        parent_was_child1 = grandparent is not None and grandparent.child1 == parent

        if grandparent is None:
            # Parent was root: the sibling becomes the new root. Detach it
            # from the discarded root Paned FIRST, clearing the Paned's child
            # slot (see _detach). sync_root only calls unparent() on a widget
            # it is reparenting, which leaves the old Paned pointing at the
            # sibling; when that discarded Paned is finalized it yanks the
            # sibling (or the whole remaining split) back out of the tab
            # container — the page goes blank and every remaining pane
            # appears closed while their sessions keep running.
            if sibling.widget is not None:
                self._detach(sibling.widget)
            self._root = sibling
            sibling.parent = None
        else:
            if grandparent.child1 == parent:
                grandparent.set_child1(sibling)
            else:
                grandparent.set_child2(sibling)

        if self._root is not root_before:
            # The sibling's widget is still parented inside the discarded
            # Paned; reparent it before focusing so focus can land.
            self._notify_root_changed()
        elif grandparent is not None and sibling.widget is not None:
            # Non-root close: move the sibling out of the discarded Paned into
            # the grandparent's slot. Detach first so no stale Paned child
            # pointer is left behind (see _detach), then place it.
            self._detach(sibling.widget)
            self._set_paned_child(grandparent.widget, sibling.widget, parent_was_child1)

        # Clean up
        self._rebuild_leaf_list()

        # Focus the sibling when the closed pane had focus (or when the
        # focused leaf is somehow no longer part of the tree). Closing a
        # non-focused pane leaves keyboard focus where the user put it.
        if was_focused or self._focused_leaf not in self._leaf_nodes:
            self._focus_sibling_or_ancestor(sibling, grab_focus=focus)

        # Destroy the old terminal widget
        if leaf_to_close.terminal:
            self._detach(leaf_to_close.terminal)

        leaf_to_close.parent = None
        return True

    def _focus_sibling_or_ancestor(
        self, sibling: PaneNode | None, *, grab_focus: bool = True
    ) -> None:
        """Focus a sibling leaf or find another leaf to focus.

        With *grab_focus* False only the controller's focused leaf changes;
        GTK focus is left where the user put it (background tab close).
        """
        if sibling is None:
            # Fallback: focus any leaf
            if self._leaf_nodes:
                self._focused_leaf = self._leaf_nodes[0]
                if grab_focus and self._leaf_nodes[0].terminal:
                    self._leaf_nodes[0].terminal.get_terminal().grab_focus()
                if self._on_focus_change:
                    self._on_focus_change(self._leaf_nodes[0])
            return

        # Find a leaf in the sibling subtree
        leaf = self._find_leaf(sibling)
        if leaf:
            self._focused_leaf = leaf
            if grab_focus and leaf.terminal:
                leaf.terminal.get_terminal().grab_focus()
            if self._on_focus_change:
                self._on_focus_change(leaf)
        else:
            # Fallback: focus any leaf
            if self._leaf_nodes:
                self._focused_leaf = self._leaf_nodes[0]
                if grab_focus and self._leaf_nodes[0].terminal:
                    self._leaf_nodes[0].terminal.get_terminal().grab_focus()
                if self._on_focus_change:
                    self._on_focus_change(self._leaf_nodes[0])

    def _find_leaf(self, node: PaneNode) -> PaneNode | None:
        """Find a leaf node in the subtree."""
        if node.is_leaf():
            return node
        if node.child1:
            leaf = self._find_leaf(node.child1)
            if leaf:
                return leaf
        if node.child2:
            return self._find_leaf(node.child2)
        return None

    def focus_next_pane(self) -> bool:
        """Move focus to the next pane (in order).

        Returns:
            True if focus moved, False if already at last pane.
        """
        if not self._focused_leaf or not self._leaf_nodes:
            return False

        try:
            idx = self._leaf_nodes.index(self._focused_leaf)
        except ValueError:
            return False

        if idx + 1 < len(self._leaf_nodes):
            next_leaf = self._leaf_nodes[idx + 1]
            self._focused_leaf = next_leaf
            if next_leaf.terminal:
                next_leaf.terminal.get_terminal().grab_focus()
            if self._on_focus_change:
                self._on_focus_change(next_leaf)
            return True
        return False

    def focus_prev_pane(self) -> bool:
        """Move focus to the previous pane (in order).

        Returns:
            True if focus moved, False if already at first pane.
        """
        if not self._focused_leaf or not self._leaf_nodes:
            return False

        try:
            idx = self._leaf_nodes.index(self._focused_leaf)
        except ValueError:
            return False

        if idx > 0:
            prev_leaf = self._leaf_nodes[idx - 1]
            self._focused_leaf = prev_leaf
            if prev_leaf.terminal:
                prev_leaf.terminal.get_terminal().grab_focus()
            if self._on_focus_change:
                self._on_focus_change(prev_leaf)
            return True
        return False

    def equalize_panes(self) -> None:
        """Make all panes in the current tab equal size."""
        # Find all split nodes and set their positions to 500 (center)
        for split in self._find_splits(self._root):
            split.position = 500
            if split.widget:
                paned = split.widget
                if isinstance(paned, Gtk.Paned):
                    # get_width()/get_height() are the GTK4 replacements for
                    # the deprecated get_allocation(); -1 before allocation.
                    if split.orientation == PaneOrientation.HORIZONTAL:
                        pos = max(0, paned.get_width()) // 2
                    else:
                        pos = max(0, paned.get_height()) // 2
                    paned.set_position(pos)

    def _find_splits(self, node: PaneNode | None) -> list[PaneNode]:
        """Find all split nodes in the tree."""
        splits: list[PaneNode] = []
        if node is None:
            return splits
        if node.is_split():
            splits.append(node)
        if node.child1:
            splits.extend(self._find_splits(node.child1))
        if node.child2:
            splits.extend(self._find_splits(node.child2))
        return splits

    def _rebuild_leaf_list(self) -> None:
        """Rebuild the list of leaf nodes in left-to-right, top-to-bottom order."""
        self._leaf_nodes = []
        self._collect_leaves(self._root)

    def _collect_leaves(self, node: PaneNode | None) -> None:
        """Collect leaf nodes in order."""
        if node is None:
            return
        if node.is_leaf():
            self._leaf_nodes.append(node)
        else:
            if node.child1:
                self._collect_leaves(node.child1)
            if node.child2:
                self._collect_leaves(node.child2)

    def get_all_terminals(self) -> list[TerminalWidget]:
        """Get all terminal widgets in the pane tree."""
        return [leaf.terminal for leaf in self._leaf_nodes if leaf.terminal]

    def serialize_layout(self) -> dict[str, Any]:
        """Serialize the pane layout for session restore."""
        result = self._serialize_node(self._root)
        assert result is not None  # _root should never be None after initialization
        return result

    def _serialize_node(self, node: PaneNode | None) -> dict[str, Any] | None:
        """Serialize a pane node to a dictionary."""
        if node is None:
            return None

        if node.is_leaf():
            return {
                "type": "leaf",
                "id": node.id,
                # Terminal state could be added here (title, etc.)
            }
        else:
            # node.is_split() is True here, so orientation is not None
            assert node.orientation is not None
            return {
                "type": "split",
                "id": node.id,
                "orientation": node.orientation.value,
                "position": node.position,
                "child1": self._serialize_node(node.child1),
                "child2": self._serialize_node(node.child2),
            }

    @classmethod
    def deserialize_layout(
        cls,
        data: dict[str, Any],
        config_store: ConfigStore | None = None,
        on_focus_change: Callable[[PaneNode], None] | None = None,
    ) -> PaneController:
        """Create a PaneController from serialized layout data."""
        controller = cls(config_store=config_store, on_focus_change=on_focus_change)
        controller._root = cls._deserialize_node(data, controller)
        controller._rebuild_leaf_list()
        if controller._leaf_nodes:
            controller._focused_leaf = controller._leaf_nodes[0]
        return controller

    @classmethod
    def _deserialize_node(
        cls, data: dict[str, Any] | None, controller: PaneController
    ) -> PaneNode | None:
        """Deserialize a pane node from a dictionary."""
        if data is None:
            return None

        if data["type"] == "leaf":
            from pac_manager.core.model import TerminalSettings

            terminal = TerminalWidget(
                settings=TerminalSettings(), config_store=controller._config_store
            )
            leaf = PaneNode(id=data["id"], terminal=terminal)
            leaf.widget = terminal
            controller._connect_terminal_signals(terminal)
            return leaf
        else:
            child1 = cls._deserialize_node(data.get("child1"), controller)
            child2 = cls._deserialize_node(data.get("child2"), controller)
            split = PaneNode(
                id=data["id"],
                orientation=PaneOrientation(data["orientation"]),
                position=data.get("position", 500),
            )
            if child1 is not None:
                split.set_child1(child1)
            if child2 is not None:
                split.set_child2(child2)
            # Build widget
            cls._build_split_widget_static(split)
            return split

    @staticmethod
    def _build_split_widget_static(split: PaneNode) -> None:
        """Build the GTK widget for a split node (static method for deserialization)."""
        if split.orientation == PaneOrientation.HORIZONTAL:
            paned = Gtk.Paned.new(Gtk.Orientation.HORIZONTAL)
        else:
            paned = Gtk.Paned.new(Gtk.Orientation.VERTICAL)

        split.widget = paned

        if split.child1 and split.child1.widget:
            child1 = split.child1.widget
            if child1.get_parent():
                child1.unparent()
            paned.set_start_child(child1)
        if split.child2 and split.child2.widget:
            child2 = split.child2.widget
            if child2.get_parent():
                child2.unparent()
            paned.set_end_child(child2)

        # See _build_split_widget: position once allocated, not at realize
        # (realize-time allocation is 0x0 and would collapse a pane).
        PaneController._position_paned_when_allocated(paned, split)
