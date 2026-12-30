"""Integration tests for PaneController (plan P3-07)."""

from __future__ import annotations

import sys
from pathlib import Path

import gi
import pytest

gi.require_version("Gtk", "4.0")

PROJECT_ROOT = Path(__file__).parent.parent.parent

# Add src to path for imports
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from gi.repository import Gtk  # noqa: E402

from pac_manager.core.model import TerminalSettings  # noqa: E402
from pac_manager.ui.pane import PaneController, PaneNode, PaneOrientation  # noqa: E402
from pac_manager.ui.terminal import TerminalWidget  # noqa: E402


def _all_widgets(widget):
    """Every descendant of *widget* (including itself)."""
    out = [widget]
    child = widget.get_first_child()
    while child is not None:
        out.extend(_all_widgets(child))
        child = child.get_next_sibling()
    return out


class TestPaneController:
    """Integration tests for PaneController."""

    def setup_method(self) -> None:
        """Set up test state."""
        self.controller: PaneController | None = None
        self.focus_changes: list[PaneNode] = []

    def teardown_method(self) -> None:
        """Clean up after each test."""
        if self.controller and self.controller.widget:
            # Unparent the root widget
            widget = self.controller.widget
            if widget and widget.get_parent():
                widget.unparent()

    def _on_focus_change(self, leaf: PaneNode) -> None:
        self.focus_changes.append(leaf)

    def test_create_initial_leaf(self) -> None:
        """Test creating initial leaf pane with terminal."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)

        leaf = self.controller.create_initial_leaf(TerminalSettings())

        assert leaf is not None
        assert leaf.is_leaf()
        assert leaf.terminal is not None
        assert leaf.widget is not None
        assert self.controller.root == leaf
        assert self.controller.focused_leaf == leaf
        assert len(self.controller._leaf_nodes) == 1

    def test_split_right(self) -> None:
        """Test splitting focused pane horizontally (right)."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        original_leaf = self.controller.focused_leaf
        new_leaf = self.controller.split_right()

        assert new_leaf is not None
        assert new_leaf.is_leaf()
        assert new_leaf != original_leaf
        assert new_leaf.terminal is not None

        # Root should now be a split
        root = self.controller.root
        assert root is not None
        assert root.is_split()
        assert root.orientation == PaneOrientation.HORIZONTAL
        assert root.child1 == original_leaf or root.child2 == original_leaf

        # New leaf should be focused
        assert self.controller.focused_leaf == new_leaf
        assert len(self.focus_changes) == 1
        assert self.focus_changes[0] == new_leaf

        # Should have 2 leaves now
        assert len(self.controller._leaf_nodes) == 2

    def test_split_down(self) -> None:
        """Test splitting focused pane vertically (down)."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        _ = self.controller.focused_leaf
        new_leaf = self.controller.split_down()

        assert new_leaf is not None
        assert new_leaf.is_leaf()

        # Root should now be a vertical split
        root = self.controller.root
        assert root is not None
        assert root.is_split()
        assert root.orientation == PaneOrientation.VERTICAL

        # New leaf should be focused
        assert self.controller.focused_leaf == new_leaf

    def test_multiple_splits(self) -> None:
        """Test creating multiple nested splits."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        # Split right
        _ = self.controller.split_right()

        # Split down on the new leaf
        _ = self.controller.split_down()

        # Should have 3 leaves
        assert len(self.controller._leaf_nodes) == 3

        # Split right again
        _ = self.controller.split_right()

        # Should have 4 leaves
        assert len(self.controller._leaf_nodes) == 4

    def test_nested_split_widget_tree(self) -> None:
        """Splitting inside an existing split keeps the *widget* tree in sync.

        Regression (desktop report 2026-12-22): split right then split down left
        the parent Paned pointing at the moved terminal, so the original pane
        vanished and the new split was never shown. The node tree was always
        correct; the visible Paneds were not.
        """
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        leaf1 = self.controller.create_initial_leaf(TerminalSettings())
        leaf2 = self.controller.split_right()  # root: H[leaf1, leaf2]
        leaf3 = self.controller.split_down()  # focus leaf2 -> H[leaf1, V[leaf2, leaf3]]

        root = self.controller.root
        assert root is not None and root.is_split()
        root_paned = root.widget
        assert isinstance(root_paned, Gtk.Paned)
        # Root shows leaf1 on the left and the vertical split on the right.
        assert root_paned.get_start_child() is leaf1.widget
        inner = root_paned.get_end_child()
        assert inner is leaf2.parent.widget  # the vertical split's Paned
        assert isinstance(inner, Gtk.Paned)
        assert inner.get_start_child() is leaf2.widget
        assert inner.get_end_child() is leaf3.widget

        # Every terminal is reachable in the visible widget tree.
        widgets = _all_widgets(root_paned)
        for leaf in (leaf1, leaf2, leaf3):
            assert leaf.widget in widgets

    def test_close_pane_widget_tree(self) -> None:
        """Closing a pane reparents the sibling so no empty gap is left."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        leaf1 = self.controller.create_initial_leaf(TerminalSettings())
        leaf2 = self.controller.split_right()  # root: H[leaf1, leaf2]
        leaf3 = self.controller.split_down()  # focus leaf2 -> H[leaf1, V[leaf2, leaf3]]

        self.controller.focus_prev_pane()
        assert self.controller.focused_leaf == leaf2
        assert self.controller.close_focused_pane() is True

        # The vertical split collapses to leaf3 directly under the root.
        root = self.controller.root
        assert root is not None and root.is_split()
        root_paned = root.widget
        assert isinstance(root_paned, Gtk.Paned)
        assert root_paned.get_start_child() is leaf1.widget
        assert root_paned.get_end_child() is leaf3.widget

        widgets = _all_widgets(root_paned)
        assert leaf1.widget in widgets
        assert leaf3.widget in widgets

    def test_focus_next_prev(self) -> None:
        """Test focusing next/previous panes."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        leaf2 = self.controller.split_right()
        leaf3 = self.controller.split_down()

        assert len(self.controller._leaf_nodes) == 3

        # Initially focused on leaf3 (last created)
        assert self.controller.focused_leaf == leaf3

        # Focus prev should go to leaf2
        result = self.controller.focus_prev_pane()
        assert result is True
        assert self.controller.focused_leaf == leaf2

        # Focus prev again should go to leaf1
        result = self.controller.focus_prev_pane()
        assert result is True
        assert self.controller.focused_leaf == self.controller._leaf_nodes[0]

        # Focus prev at first should return False
        result = self.controller.focus_prev_pane()
        assert result is False

        # Focus next from first
        result = self.controller.focus_next_pane()
        assert result is True
        assert self.controller.focused_leaf == leaf2

        # Focus next from middle
        result = self.controller.focus_next_pane()
        assert result is True
        assert self.controller.focused_leaf == leaf3

        # Focus next at last should return False
        result = self.controller.focus_next_pane()
        assert result is False

    def test_close_pane(self) -> None:
        """Test closing a pane."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        leaf2 = self.controller.split_right()
        _ = self.controller.split_down()

        assert len(self.controller._leaf_nodes) == 3

        # Focus leaf2 and close it
        # Use focus_prev_pane to move focus to leaf2 (which is the middle leaf)
        self.controller.focus_prev_pane()
        assert self.controller.focused_leaf == leaf2

        result = self.controller.close_focused_pane()

        assert result is True
        assert len(self.controller._leaf_nodes) == 2

        # leaf2 should be gone
        assert leaf2 not in self.controller._leaf_nodes

        # Remaining leaves should be leaf1 and leaf3
        remaining = self.controller._leaf_nodes
        assert len(remaining) == 2

    def test_close_leaf_non_focused_keeps_focus(self) -> None:
        """Closing a specific leaf (split-session exit) leaves focus alone.

        A non-focused pane whose session ends must collapse out of the tree
        while keyboard focus stays on the pane the user is using.
        """
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        leaf1 = self.controller.create_initial_leaf(TerminalSettings())
        leaf2 = self.controller.split_right()  # focus leaf2
        _leaf3 = self.controller.split_down()  # focus leaf3, tree: H[leaf1, V[leaf2, leaf3]]
        assert self.controller.focused_leaf is _leaf3

        assert self.controller.close_leaf(leaf1) is True
        assert leaf1 not in self.controller.leaves
        assert self.controller.focused_leaf is _leaf3
        assert isinstance(self.controller.widget, Gtk.Paned)

        # Closing the focused leaf moves focus to the remaining sibling.
        assert self.controller.close_leaf(_leaf3) is True
        assert self.controller.leaves == [leaf2]
        assert self.controller.focused_leaf is leaf2

        # The only remaining pane cannot be closed via close_leaf.
        assert self.controller.close_leaf(leaf2) is False
        assert self.controller.close_leaf(leaf1) is False  # already gone
        assert self.controller.close_leaf(None) is False

    def test_close_last_pane_returns_false(self) -> None:
        """Test that closing the only pane returns False."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        result = self.controller.close_focused_pane()

        assert result is False
        assert len(self.controller._leaf_nodes) == 1

    def test_equalize_panes(self) -> None:
        """Test equalizing pane sizes."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        _ = self.controller.split_right()
        _ = self.controller.split_down()

        # Set different positions
        root = self.controller.root
        assert root is not None and root.is_split()
        root.position = 200  # Not centered

        # Find all splits and verify they're not equalized
        splits = self.controller._find_splits(self.controller.root)
        for split in splits:
            split.position = 200

        # Equalize
        self.controller.equalize_panes()

        # All splits should now be at 500 (center)
        splits = self.controller._find_splits(self.controller.root)
        for split in splits:
            assert split.position == 500

    def test_serialize_deserialize(self) -> None:
        """Test serializing and deserializing pane layout."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        _ = self.controller.split_right()
        _ = self.controller.split_down()

        # Serialize
        data = self.controller.serialize_layout()
        assert data is not None
        assert data["type"] == "split"

        # Deserialize
        new_controller = PaneController.deserialize_layout(
            data, on_focus_change=self._on_focus_change
        )

        assert new_controller.root is not None
        assert new_controller.root.is_split()
        assert len(new_controller._leaf_nodes) == 3

    def test_pane_node_leaf(self) -> None:
        """Test PaneNode leaf creation."""
        terminal = TerminalWidget(settings=TerminalSettings())
        leaf = PaneNode(terminal=terminal)

        assert leaf.is_leaf()
        assert not leaf.is_split()
        assert leaf.terminal == terminal
        assert leaf.id is not None
        assert len(leaf.id) == 12

    def test_pane_node_split(self) -> None:
        """Test PaneNode split creation."""
        from pac_manager.core.model import TerminalSettings

        terminal1 = TerminalWidget(settings=TerminalSettings())
        terminal2 = TerminalWidget(settings=TerminalSettings())

        leaf1 = PaneNode(terminal=terminal1)
        leaf2 = PaneNode(terminal=terminal2)

        split = PaneNode(
            orientation=PaneOrientation.HORIZONTAL,
            position=500,
        )
        split.set_child1(leaf1)
        split.set_child2(leaf2)

        assert split.is_split()
        assert not split.is_leaf()
        assert split.orientation == PaneOrientation.HORIZONTAL
        assert split.position == 500
        assert split.child1 == leaf1
        assert split.child2 == leaf2
        assert leaf1.parent == split
        assert leaf2.parent == split

    def test_get_all_terminals(self) -> None:
        """Test getting all terminals."""
        self.controller = PaneController(on_focus_change=self._on_focus_change)
        self.controller.create_initial_leaf(TerminalSettings())

        self.controller.split_right()
        self.controller.split_down()

        terminals = self.controller.get_all_terminals()

        assert len(terminals) == 3
        for t in terminals:
            assert isinstance(t, TerminalWidget)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
