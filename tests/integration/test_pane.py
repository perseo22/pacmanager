"""Integration tests for PaneController (plan P3-07)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent

# Add src to path for imports
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.core.model import TerminalSettings  # noqa: E402
from pac_manager.ui.pane import PaneController, PaneNode, PaneOrientation  # noqa: E402
from pac_manager.ui.terminal import TerminalWidget  # noqa: E402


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
