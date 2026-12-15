"""GUI tests for cluster editor and operations (P7-04)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.core.errors import ValidationError  # noqa: E402
from pac_manager.core.model import Cluster, ClusterScript, Variable  # noqa: E402

# Valid UUID4 hex for testing (generated with uuid.uuid4().hex)
VALID_UUID = "ef8e543afce245599ab34ff5362cf4b4"
VALID_UUID_2 = "72752c5e77444cc5926fb6fdca8e7175"
VALID_UUID_3 = "ea2a7a4494bd4ae9a4e2300603ee0087"


class TestClusterModel:
    """Tests for the Cluster model."""

    def test_cluster_creation(self) -> None:
        """Test creating a cluster with all fields."""
        cluster = Cluster(
            id=VALID_UUID,
            name="Test Cluster",
            variables=[
                Variable(name="VAR1", value="value1", secret=False, description="desc1"),
            ],
            members=[VALID_UUID_2, VALID_UUID_3],
            scripts=[
                ClusterScript(name="script1", command="echo hello", send_on_open=False),
            ],
        )
        assert cluster.id == VALID_UUID
        assert cluster.name == "Test Cluster"
        assert len(cluster.variables) == 1
        assert cluster.variables[0].name == "VAR1"
        assert cluster.members == [VALID_UUID_2, VALID_UUID_3]
        assert len(cluster.scripts) == 1
        assert cluster.scripts[0].name == "script1"

    def test_cluster_defaults(self) -> None:
        """Test cluster with default values."""
        cluster = Cluster(id=VALID_UUID, name="Test")
        assert cluster.variables == []
        assert cluster.members == []
        assert cluster.scripts == []

    def test_cluster_validation_empty_id(self) -> None:
        """Test that empty ID raises validation error."""
        with pytest.raises(ValidationError):
            Cluster(id="", name="Test")

    def test_cluster_validation_empty_name(self) -> None:
        """Test that empty name raises validation error."""
        with pytest.raises(ValidationError):
            Cluster(id=VALID_UUID, name="")

    def test_cluster_validation_invalid_uuid(self) -> None:
        """Test that invalid UUID format raises validation error."""
        with pytest.raises(ValidationError):
            Cluster(id="not-a-uuid", name="Test")

    def test_cluster_script_creation(self) -> None:
        """Test creating a cluster script."""
        script = ClusterScript(name="Test Script", command="ls -la", send_on_open=True)
        assert script.name == "Test Script"
        assert script.command == "ls -la"
        assert script.send_on_open is True

    def test_cluster_script_defaults(self) -> None:
        """Test script with default send_on_open."""
        script = ClusterScript(name="Test", command="echo hi")
        assert script.send_on_open is False

    def test_cluster_script_validation_empty_name(self) -> None:
        """Test that empty script name raises validation error."""
        with pytest.raises(ValidationError):
            ClusterScript(name="", command="echo hi")

    def test_cluster_script_validation_empty_command(self) -> None:
        """Test that empty script command raises validation error."""
        with pytest.raises(ValidationError):
            ClusterScript(name="Test", command="")


class TestClusterEditor:
    """Construction tests for the cluster editor dialog."""

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_cluster_dialog_creation(self, tmp_path: Path) -> None:
        """The dialog constructs without crashing (audit regression guard)."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.cluster_editor import ClusterEditor

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        editor = ClusterEditor(parent, store, clusters=[], connections=[])
        assert editor.get_title() == "Clusters"
        parent.destroy()
        store.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
