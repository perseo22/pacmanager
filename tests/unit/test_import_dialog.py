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


def test_source_defs_cover_phase_one_sources() -> None:
    """The wizard offers the approved phase-1 sources (ledger D9)."""
    from pac_manager.ui.import_dialog import _SOURCE_DEFS

    ids = [d["id"] for d in _SOURCE_DEFS]
    assert ids == ["asbru", "ssh_config", "konsole", "putty"]
    for definition in _SOURCE_DEFS:
        assert callable(definition["parse"])
        assert callable(definition["sniff"])
        assert callable(definition["defaults"])


def test_source_parse_dispatch(tmp_path) -> None:
    """Each source definition parses its own format from a file."""
    from pac_manager.ui.import_dialog import _SOURCE_DEFS

    samples = {
        "ssh_config": "Host web\n  HostName 10.0.0.1\n  User u\n",
        "konsole": (
            '<?xml version="1.0"?><xbel><bookmark href="file:///h">'
            '<title>H</title><bookmark href="ssh://u@host/">'
            "<title>host</title></bookmark></bookmark></xbel>"
        ),
        "putty": "[web]\nhostName=10.0.0.1\nport=22\n",
    }
    by_id = {d["id"]: d for d in _SOURCE_DEFS}
    for source_id, text in samples.items():
        path = tmp_path / f"{source_id}.cfg"
        path.write_text(text, encoding="utf-8")
        doc, report = by_id[source_id]["parse"](path)
        assert doc["connections"], source_id
        assert report.counts["connections"] >= 1
        assert by_id[source_id]["sniff"](path) is True


def test_pac_export_action_registered() -> None:
    """The PAC-export file chooser moved to its own action so app.import can
    open the multi-source wizard instead (ledger D9 follow-up)."""
    from pac_manager.ui import actions

    names = actions.get_all_action_names()
    assert "app.import" in names
    assert "app.import-pac-export" in names
