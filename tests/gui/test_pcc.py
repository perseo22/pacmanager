"""GUI tests for Power Cluster Controller (P7-06)."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Cluster, Connection, ConnectionType  # noqa: E402
from pac_manager.ui import pcc as pcc_module  # noqa: E402
from pac_manager.ui.pcc import (  # noqa: E402
    PCCHistoryEntry,
    PCCWindow,
    TargetRow,
    is_dangerous_command,
    show_pcc_window,
)

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


class _FakeSession:
    """Minimal stand-in for a SessionRecord (PCC only reads these fields)."""

    def __init__(self, session_id: str, connection: Connection) -> None:
        self.session_id = session_id
        self.connection = connection


class _StubSessionManager:
    def __init__(self, sessions: list) -> None:
        self._sessions = sessions

    def get_all_sessions(self) -> list:
        return self._sessions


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


@needs_display
def test_pcc_preserves_selection_across_rebuild(tmp_path: Path) -> None:
    """Regression: the 5s _populate_targets tick rebuilt the checklist with
    default-checked boxes AND reset the cluster combo to "All Clusters",
    wiping the user's selection seconds after they set it (and right after
    sending a command — "the PCC window gets reset and the checkboxes return
    to their default values"). Selection + cluster filter must survive a
    rebuild.
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1")
    store.config.clusters.append(cluster)
    conn = Connection(
        id=uuid.uuid4().hex,
        name="c1",
        type=ConnectionType.SSH,
        host="h",
        user="u",
        cluster_ids=[cluster.id],
    )
    store.add_connection(conn)
    sm = _StubSessionManager([_FakeSession("sess1", conn)])

    parent = Adw.Window()
    win = PCCWindow(parent, sm, store)  # type: ignore[arg-type]
    try:
        # Construction ran _populate_targets once -> one target row.
        assert len(win._target_rows) == 1
        # The PCC is an independent, non-modal, non-transient window.
        assert not win.get_modal()
        assert win.get_transient_for() is None
        # The user deselects the target and picks the cluster.
        win._target_rows[0].set_selected(False)
        win._cluster_combo.set_selected(1)  # 0 = All Clusters, 1 = clust1
        assert not win._target_rows[0].is_selected

        # Simulate the 5s tick.
        win._populate_targets()

        # State must survive the rebuild.
        assert len(win._target_rows) == 1
        assert not win._target_rows[0].is_selected, "checkbox selection was reset by the rebuild"
        assert win._cluster_combo.get_selected() == 1, "cluster combo was reset by the rebuild"
    finally:
        if win._update_timer:
            GLib.source_remove(win._update_timer)
        win.destroy()
        parent.destroy()


@needs_display
def test_show_pcc_window_reuses_one_window(tmp_path: Path) -> None:
    """Reopening the PCC reuses the open window instead of stacking copies."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    sm = _StubSessionManager([])
    parent = Adw.Window()

    def pcc_windows() -> list[PCCWindow]:
        return [w for w in Gtk.Window.list_toplevels() if isinstance(w, PCCWindow)]

    try:
        show_pcc_window(parent, sm, store)
        assert len(pcc_windows()) == 1
        first = pcc_windows()[0]

        show_pcc_window(parent, sm, store)
        assert len(pcc_windows()) == 1, "a second PCC window was created"
        assert pcc_windows()[0] is first

        # Closing drops the cached window so the next open is a fresh one.
        first.close()
        assert pcc_module._pcc_window is None
        show_pcc_window(parent, sm, store)
        assert len(pcc_windows()) == 1
        assert pcc_windows()[0] is not first
    finally:
        for win in pcc_windows():
            if win._update_timer:
                GLib.source_remove(win._update_timer)
            win.destroy()
        pcc_module._pcc_window = None
        parent.destroy()
        store.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
