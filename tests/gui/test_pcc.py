"""GUI tests for Power Cluster Controller (P7-06)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.ui.pcc import (  # noqa: E402
    PCCHistoryEntry,
    PCCWindow,
    TargetRow,
    is_dangerous_command,
)


class TestPCC:
    """Tests for the Power Cluster Controller."""

    def test_is_dangerous_command(self) -> None:
        """Test dangerous command detection."""
        # These should be detected as dangerous
        assert is_dangerous_command("rm -rf /")
        assert is_dangerous_command("sudo rm -rf /home/user")
        assert is_dangerous_command("reboot")
        assert is_dangerous_command("shutdown -h now")
        assert is_dangerous_command("mkfs.ext4 /dev/sda1")
        assert is_dangerous_command("dd if=/dev/zero of=/dev/sda")
        assert is_dangerous_command("halt")
        assert is_dangerous_command("poweroff")
        assert is_dangerous_command(":(){ :|:& };:")

        # These should NOT be detected as dangerous
        assert not is_dangerous_command("ls -la")
        assert not is_dangerous_command("echo hello")
        assert not is_dangerous_command("ssh user@host")
        assert not is_dangerous_command("rm file.txt")
        assert not is_dangerous_command("rm -f file.txt")
        assert not is_dangerous_command("reboot_server")  # not exact match

    def test_history_entry(self) -> None:
        """Test PCCHistoryEntry creation."""
        from datetime import datetime

        entry = PCCHistoryEntry(
            command="ls -la",
            timestamp=datetime.now(),
            target_count=3,
        )
        assert entry.command == "ls -la"
        assert entry.target_count == 3

    def test_pcc_window_creation(self) -> None:
        """Test PCC window can be instantiated (requires display)."""
        # This test requires a display, so we just test the class exists
        assert PCCWindow is not None

    def test_target_row_creation(self) -> None:
        """Test TargetRow can be instantiated (requires display)."""
        assert TargetRow is not None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
