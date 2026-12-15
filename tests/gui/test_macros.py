"""GUI tests for macro editor and execution (P7-03)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.core.errors import ValidationError  # noqa: E402
from pac_manager.core.model import Macro, MacroScope  # noqa: E402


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
        with pytest.raises(ValidationError):
            Macro(id="", name="Test", command="ls\n")

    def test_macro_validation_empty_name(self) -> None:
        """Test that empty name raises validation error."""
        with pytest.raises(ValidationError):
            Macro(id="m1", name="", command="ls\n")

    def test_macro_validation_empty_command(self) -> None:
        """Test that empty command raises validation error."""
        with pytest.raises(ValidationError):
            Macro(id="m1", name="Test", command="")


class TestMacroEditor:
    """Construction tests for the macro editor dialog."""

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_macro_dialog_creation(self, tmp_path: Path) -> None:
        """The dialog constructs without crashing (audit regression guard)."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.macro_editor import MacroEditor

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        editor = MacroEditor(parent, store, macros=[])
        assert editor.get_title() == "Macros"
        parent.destroy()
        store.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
