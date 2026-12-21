"""GUI tests for cluster editor and operations (P7-04)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.core.errors import ValidationError  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Cluster,
    ClusterScript,
    Connection,
    ConnectionType,
    Variable,
)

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


class TestClusterEditorFlow:
    """Scrolling and save callbacks for the cluster editor windows."""

    @staticmethod
    def _find(widget, cls):
        if isinstance(widget, cls):
            return widget
        child = widget.get_first_child()
        while child is not None:
            found = TestClusterEditorFlow._find(child, cls)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_cluster_windows_scroll_their_content(self, tmp_path: Path) -> None:
        """Tall cluster forms scroll instead of growing beyond the screen."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.cluster_editor import ClusterDialog, ClusterEditor

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        editor = ClusterEditor(parent, store, [], [])
        dialog = ClusterDialog(parent, "Add Cluster", [])
        try:
            assert self._find(editor, Gtk.ScrolledWindow) is not None
            assert self._find(dialog, Gtk.ScrolledWindow) is not None
        finally:
            parent.destroy()
            store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_cluster_dialog_save_updates_editor_working_copy(self, tmp_path: Path) -> None:
        """A cluster saved from ClusterDialog reaches the editor's list and Save."""
        import uuid

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.cluster_editor import ClusterDialog, ClusterEditor

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        connection = Connection(id=uuid.uuid4().hex, name="web", type=ConnectionType.SSH, host="h")
        saved: list[list[Cluster]] = []
        editor = ClusterEditor(parent, store, [], [connection], on_save=saved.append)
        dialog = ClusterDialog(editor, "Add Cluster", [connection])
        dialog._on_save_callback = editor._on_cluster_dialog_saved
        try:
            dialog._name_entry.set_text("web cluster")
            dialog._on_save(None)

            assert len(editor._clusters) == 1
            assert editor._clusters[0].name == "web cluster"
            # The dialog only updates the working copy; nothing is persisted yet.
            assert saved == []

            editor._on_save(None)
            assert len(saved) == 1
            assert saved[0][0].name == "web cluster"
        finally:
            parent.destroy()
            store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_cluster_dialog_edit_replaces_existing_cluster(self, tmp_path: Path) -> None:
        """Editing a cluster updates it in place instead of adding a duplicate."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.cluster_editor import ClusterDialog, ClusterEditor

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        existing = Cluster(id=VALID_UUID, name="old")
        saved: list[list[Cluster]] = []
        editor = ClusterEditor(parent, store, [existing], [], on_save=saved.append)
        dialog = ClusterDialog(editor, "Edit Cluster", [], existing)
        dialog._on_save_callback = editor._on_cluster_dialog_saved
        try:
            dialog._name_entry.set_text("new")
            dialog._on_save(None)

            assert len(editor._clusters) == 1
            assert editor._clusters[0].id == existing.id
            assert editor._clusters[0].name == "new"
        finally:
            parent.destroy()
            store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_cluster_dialog_member_search_filters_rows(self, tmp_path: Path) -> None:
        """The member list has a search box that filters by name/host."""
        import uuid

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.cluster_editor import ClusterDialog

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        web = Connection(
            id=uuid.uuid4().hex, name="web-01", type=ConnectionType.SSH, host="web.example"
        )
        db = Connection(
            id=uuid.uuid4().hex, name="db-01", type=ConnectionType.SSH, host="db.example"
        )
        dialog = ClusterDialog(parent, "Add Cluster", [web, db])
        try:
            assert dialog._member_row_widgets[web.id].get_visible() is True
            assert dialog._member_row_widgets[db.id].get_visible() is True

            dialog._member_search.set_text("db")
            assert dialog._member_row_widgets[web.id].get_visible() is False
            assert dialog._member_row_widgets[db.id].get_visible() is True

            dialog._member_search.set_text("")
            assert dialog._member_row_widgets[web.id].get_visible() is True
            assert dialog._member_row_widgets[db.id].get_visible() is True
        finally:
            parent.destroy()
            store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_variable_and_script_dialogs_save_into_cluster(self, tmp_path: Path) -> None:
        """Variable/Script dialogs apply their result to the edited cluster."""
        import uuid

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.ui.editor.cluster_editor import (
            ClusterDialog,
            ScriptDialog,
            VariableDialog,
        )

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        connection = Connection(id=uuid.uuid4().hex, name="web", type=ConnectionType.SSH, host="h")
        dialog = ClusterDialog(parent, "Add Cluster", [connection], config_store=store)
        try:
            variable_dialog = VariableDialog(dialog, "Add Variable")
            variable_dialog._on_save_callback = dialog._on_variable_dialog_saved
            variable_dialog._name_entry.set_text("APP")
            variable_dialog._value_entry.set_text("pac")
            variable_dialog._on_save(None)
            assert [v.name for v in dialog._cluster.variables] == ["APP"]

            script_dialog = ScriptDialog(dialog, "Add Script")
            script_dialog._on_save_callback = dialog._on_script_dialog_saved
            script_dialog._name_entry.set_text("deploy")
            script_dialog._editor.set_text("echo hi")
            script_dialog._on_save(None)
            assert [s.name for s in dialog._cluster.scripts] == ["deploy"]
        finally:
            parent.destroy()
            store.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
