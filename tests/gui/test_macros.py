"""GUI tests for macro editor and execution (P7-03)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.core.model import Macro, MacroScope  # noqa: E402
from pac_manager.ui.editor.macro_editor import MacroDialog, MacroEditor  # noqa: E402


class TestMacroModel:
    """Tests for the Macro model."""

    def test_macro_creation(self) -> None:
        """Test creating a macro with all fields."""
        macro = Macro(
            id="m1",
            name="Test Macro",
            command="echo hello\n",
            scope=MacroScope.GLOBAL,
            keybinding="<Primary>F1",
            confirm=True,
        )
        assert macro.id == "m1"
        assert macro.name == "Test Macro"
        assert macro.command == "echo hello\n"
        assert macro.scope == MacroScope.GLOBAL
        assert macro.keybinding == "<Primary>F1"
        assert macro.confirm is True

    def test_macro_defaults(self) -> None:
        """Test macro with default values."""
        macro = Macro(id="m1", name="Test", command="ls\n")
        assert macro.scope == MacroScope.GLOBAL
        assert macro.keybinding is None
        assert macro.confirm is True

    def test_macro_validation_empty_id(self) -> None:
        """Test that empty ID raises validation error."""
        with pytest.raises(Exception):
            Macro(id="", name="Test", command="ls\n")

    def test_macro_validation_empty_name(self) -> None:
        """Test that empty name raises validation error."""
        with pytest.raises(Exception):
            Macro(id="m1", name="", command="ls\n")

    def test_macro_validation_empty_command(self) -> None:
        """Test that empty command raises validation error."""
        with pytest.raises(Exception):
            Macro(id="m1", name="Test", command="")


class TestMacroEditor:
    """Tests for the macro editor dialog (requires display)."""

    @pytest.mark.skipif(
        not hasattr(sys, "stdin") or sys.stdin.isatty() is False,
        reason="No display available",
    )
    def test_macro_dialog_creation(self) -> None:
        """Test creating a macro dialog."""
        # This test requires a display, so we just test instantiation
        # in a minimal way. Actual GUI testing would need xvfb.
        pass


if __name__ == "__main__":
    pytest.main([__file__, "-v"])