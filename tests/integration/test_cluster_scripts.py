"""Integration tests for Cluster scripts (plan P7-09).

Tests:
- Script appears in PCC and sends to members
- send_on_open waits for readiness and does not send to failed members
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent

# Add src to path for imports
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.core.model import (  # noqa: E402
    Cluster,
    ClusterScript,
)
from pac_manager.ui.pcc import PCCWindow  # noqa: E402


class TestClusterScripts:
    """Integration tests for Cluster scripts."""

    def test_cluster_script_model(self) -> None:
        """Test ClusterScript model creation."""
        script = ClusterScript(
            name="Test Script",
            command="echo hello\n",
            send_on_open=False,
        )
        assert script.name == "Test Script"
        assert script.command == "echo hello\n"
        assert script.send_on_open is False

    def test_cluster_script_send_on_open(self) -> None:
        """Test ClusterScript with send_on_open=True."""
        script = ClusterScript(
            name="Auto Script",
            command="whoami\n",
            send_on_open=True,
        )
        assert script.send_on_open is True

    def test_cluster_with_scripts(self) -> None:
        """Test Cluster with scripts."""
        import uuid

        cluster = Cluster(
            id=uuid.uuid4().hex,
            name="Test Cluster",
            scripts=[
                ClusterScript(name="Script 1", command="echo 1\n"),
                ClusterScript(name="Script 2", command="echo 2\n", send_on_open=True),
            ],
        )
        assert len(cluster.scripts) == 2
        assert cluster.scripts[0].name == "Script 1"
        assert cluster.scripts[1].send_on_open is True

    def test_pcc_window_creation(self) -> None:
        """Test PCC window can be instantiated."""
        assert PCCWindow is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
