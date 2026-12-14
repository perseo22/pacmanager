"""Tests for Import Wizard dialog (P8-07)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))


# Test that the module can be imported without GUI
def test_import_dialog_imports() -> None:
    """Test that the import dialog module can be imported."""
    # This test verifies the module can be imported without a display
    # The actual GUI tests are in tests/gui/
    from pac_manager.ui import import_dialog

    assert hasattr(import_dialog, "ImportWizard")
    assert hasattr(import_dialog, "show_import_dialog")
    assert hasattr(import_dialog, "ImportWizardResult")


def test_import_dialog_constants() -> None:
    """Test that required classes exist."""
    from pac_manager.ui.import_dialog import (
        ImportWizard,
        ImportWizardResult,
        show_import_dialog,
    )

    assert ImportWizard is not None
    assert show_import_dialog is not None
    assert ImportWizardResult is not None


def test_import_dialog_result_dataclass() -> None:
    """Test ImportWizardResult dataclass."""
    from pac_manager.ui.import_dialog import ImportWizardResult

    result = ImportWizardResult(success=True)
    assert result.success is True
    assert result.report is None
    assert result.config_path is None

    result2 = ImportWizardResult(success=False)
    assert result2.success is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
