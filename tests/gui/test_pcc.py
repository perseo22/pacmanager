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

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Cluster,
    ClusterScript,
    Connection,
    ConnectionType,
)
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
def test_pcc_lists_ephemeral_cluster_and_its_sessions(tmp_path: Path) -> None:
    """Ephemeral "Open in Cluster" groups appear in the cluster combo and
    their sessions list under them — even though the connection carries no
    saved cluster id (ephemeral membership lives only on the cluster)."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(
        id=uuid.uuid4().hex,
        name="c1",
        type=ConnectionType.SSH,
        host="h",
        user="u",
    )  # no cluster_ids: membership is ephemeral only
    store.add_connection(conn)
    ephemeral = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[conn.id])
    store.add_ephemeral_cluster(ephemeral)
    session = _FakeSession("sess1", conn)
    sm = _StubSessionManager([session])

    parent = Adw.Window()
    win = PCCWindow(parent, sm, store)  # type: ignore[arg-type]
    try:
        # The combo lists "All Clusters" + the ephemeral group, and the
        # session is a target whose row shows the ephemeral cluster.
        assert win._cluster_ids == [ephemeral.id]
        assert len(win._target_rows) == 1
        assert win._target_rows[0].session.session_id == "sess1"
        assert "adhoc" in win._target_rows[0].get_subtitle()

        # The session→cluster mapping merges the ephemeral membership.
        assert win._session_cluster_ids(session) == [ephemeral.id]

        # Filtering by the ephemeral cluster keeps its session.
        win._cluster_combo.set_selected(1)
        win._populate_targets()
        assert len(win._target_rows) == 1
        assert win._target_rows[0].session.session_id == "sess1"

        # When the group is pruned (last session closed), it disappears from
        # the combo and its session falls back to "no cluster".
        store.prune_ephemeral_for(conn.id, set())
        win._populate_targets()
        assert win._cluster_ids == []
        assert len(win._target_rows) == 1
        assert "No cluster" in win._target_rows[0].get_subtitle()
    finally:
        if win._update_timer:
            GLib.source_remove(win._update_timer)
        win.destroy()
        parent.destroy()
        store.close()


@needs_display
def test_pcc_ctrl_enter_shortcuts(tmp_path: Path) -> None:
    """Ctrl+Enter sends to selected targets; Ctrl+Shift+Enter sends to all."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1")
    store.config.clusters.append(cluster)

    class _Client:
        def __init__(self) -> None:
            self.writes: list[bytes] = []
            self.is_running = True

        def write(self, data: bytes) -> None:
            self.writes.append(data)

    class _Session(_FakeSession):
        def __init__(self, session_id: str, connection: Connection) -> None:
            super().__init__(session_id, connection)
            self.client = _Client()

    conns = []
    sessions = []
    for name in ("c1", "c2"):
        conn = Connection(
            id=uuid.uuid4().hex,
            name=name,
            type=ConnectionType.SSH,
            host="h",
            user="u",
            cluster_ids=[cluster.id],
        )
        store.add_connection(conn)
        conns.append(conn)
        sessions.append(_Session(uuid.uuid4().hex, conn))
    sm = _StubSessionManager(sessions)

    parent = Adw.Window()
    win = PCCWindow(parent, sm, store)  # type: ignore[arg-type]
    try:
        assert len(win._target_rows) == 2
        # Only the first target is selected.
        win._target_rows[0].set_selected(True)
        win._target_rows[1].set_selected(False)
        win._command_view.get_buffer().set_text("echo hi")

        # Plain Enter does nothing.
        assert not win._on_key_pressed(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0))
        assert sessions[0].client.writes == []
        assert sessions[1].client.writes == []

        # Ctrl+Enter sends only to the selected target.
        assert win._on_key_pressed(None, Gdk.KEY_Return, 0, Gdk.ModifierType.CONTROL_MASK)
        assert sessions[0].client.writes == [b"echo hi\n"]
        assert sessions[1].client.writes == []

        # Ctrl+Shift+Enter sends to all targets.
        assert win._on_key_pressed(
            None,
            Gdk.KEY_Return,
            0,
            Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK,
        )
        assert sessions[0].client.writes == [b"echo hi\n", b"echo hi\n"]
        assert sessions[1].client.writes == [b"echo hi\n"]
    finally:
        if win._update_timer:
            GLib.source_remove(win._update_timer)
        win.destroy()
        parent.destroy()
        store.close()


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


def _find(widget, cls):
    """Every *cls* widget in *widget*'s tree (including *widget* itself)."""
    found = []
    if isinstance(widget, cls):
        found.append(widget)
    child = widget.get_first_child()
    while child is not None:
        found.extend(_find(child, cls))
        child = child.get_next_sibling()
    return found


def _pump(seconds: float = 0.1) -> None:
    ctx = GLib.MainContext.default()
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _make_pcc(tmp_path: Path, cluster: Cluster, with_session: bool = True):
    """A PCC window over *cluster*; returns (win, parent, store, session_manager)."""
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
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
    sessions = [_FakeSession("sess1", conn)] if with_session else []
    sm = _StubSessionManager(sessions)
    parent = Adw.Window()
    win = PCCWindow(parent, sm, store)  # type: ignore[arg-type]
    return win, parent, store, sm


def _cleanup(win, parent, store) -> None:
    if win._update_timer:
        GLib.source_remove(win._update_timer)
    win.destroy()
    parent.destroy()
    store.close()


@needs_display
def test_pcc_scripts_section_has_add_and_row_buttons(tmp_path: Path) -> None:
    """The scripts section can create and edit scripts, not only run them."""
    Adw.init()
    cluster = Cluster(
        id=uuid.uuid4().hex,
        name="clust1",
        scripts=[ClusterScript(name="deploy", command="echo hi")],
    )
    win, parent, store, _sm = _make_pcc(tmp_path, cluster)
    try:
        # An "Add Script" button sits by the "Cluster Scripts" heading.
        assert len([b for b in _find(win, Gtk.Button) if b.get_label() == "Add Script"]) == 1

        # Select the cluster so its scripts are listed.
        win._cluster_combo.set_selected(1)
        _pump()
        row = win._scripts_list.get_row_at_index(0)
        assert row is not None
        buttons = _find(row, Gtk.Button)
        labels = [b.get_label() for b in buttons]
        tooltips = [b.get_tooltip_text() for b in buttons]
        assert "Run" in labels
        assert "Edit script" in tooltips
        assert "Remove script" in tooltips
    finally:
        _cleanup(win, parent, store)


@needs_display
def test_pcc_add_script_opens_editor_and_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Add Script opens the editor; saving through it mutates + saves the cluster."""
    Adw.init()
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1")
    win, parent, store, _sm = _make_pcc(tmp_path, cluster)

    created = []

    class _FakeDialog:
        def __init__(self, parent_arg, title, script=None, global_variables=None):
            self.title = title
            self._on_save_callback = None
            created.append(self)

        def present(self, parent_arg=None):
            pass

    monkeypatch.setattr(pcc_module, "ScriptDialog", _FakeDialog)
    try:
        win._cluster_combo.set_selected(1)
        win._on_add_script(None)
        assert len(created) == 1
        assert created[0].title == "Add Script"

        # Saving through the dialog adds the script to the cluster and the list.
        created[0]._on_save_callback(ClusterScript(name="deploy", command="echo hi"))
        assert any(s.name == "deploy" for s in cluster.scripts)
        assert win._scripts_list.get_row_at_index(0) is not None
    finally:
        _cleanup(win, parent, store)


@needs_display
def test_pcc_save_update_and_remove_script(tmp_path: Path) -> None:
    """_save_updated_script replaces in place; _remove_script_from_cluster deletes."""
    Adw.init()
    original = ClusterScript(name="old", command="echo old")
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1", scripts=[original])
    win, parent, store, _sm = _make_pcc(tmp_path, cluster)
    try:
        win._cluster_combo.set_selected(1)
        _pump()

        # Update replaces the old script object with the new one.
        updated = ClusterScript(name="new", command="echo new")
        win._save_updated_script(cluster, original, updated)
        assert updated in cluster.scripts
        assert original not in cluster.scripts

        # Remove deletes it.
        win._remove_script_from_cluster(cluster, updated)
        assert cluster.scripts == []
        assert win._scripts_list.get_row_at_index(0) is None
    finally:
        _cleanup(win, parent, store)


@needs_display
def test_pcc_add_script_without_cluster_toasts(tmp_path: Path) -> None:
    """With no cluster selected, Add explains instead of opening the editor."""
    Adw.init()
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1")
    win, parent, store, _sm = _make_pcc(tmp_path, cluster, with_session=False)
    toasts: list = []
    win._show_toast = lambda msg, timeout=3: toasts.append(msg)  # type: ignore[method-assign]
    try:
        # No session -> the combo has no cluster -> nothing is selected.
        assert win._get_selected_cluster_id() is None
        assert win._selected_cluster_for_edit() is None
        assert toasts  # a guiding toast was shown
    finally:
        _cleanup(win, parent, store)


@needs_display
def test_pcc_add_script_disabled_until_cluster_selected(tmp_path: Path) -> None:
    """Add Script is greyed out (with a hint) until a cluster is selected."""
    Adw.init()
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1")
    win, parent, store, _sm = _make_pcc(tmp_path, cluster)  # has an active session
    try:
        # Nothing selected yet (the combo starts on "All Clusters").
        assert win._get_selected_cluster_id() is None
        assert win._add_script_btn.get_sensitive() is False
        assert win._scripts_hint.get_visible() is True
        assert win._scripts_scrolled.get_visible() is False

        # Selecting the cluster enables Add, hides the hint, shows the list.
        win._cluster_combo.set_selected(1)
        _pump()
        assert win._get_selected_cluster_id() == cluster.id
        assert win._add_script_btn.get_sensitive() is True
        assert win._scripts_hint.get_visible() is False
        assert win._scripts_scrolled.get_visible() is True
    finally:
        _cleanup(win, parent, store)


@needs_display
def test_pcc_toasts_use_own_overlay(tmp_path: Path) -> None:
    """The PCC has no transient parent, so it must own a toast overlay.

    Regression: ``_show_toast`` read ``get_transient_for()`` (always None for
    the PCC), so every PCC toast — including the script-management guidance —
    was silently dropped and the UI looked dead.
    """
    Adw.init()
    cluster = Cluster(id=uuid.uuid4().hex, name="clust1")
    win, parent, store, _sm = _make_pcc(tmp_path, cluster)
    try:
        assert win.get_transient_for() is None  # why the old code dropped toasts
        assert win._toast_overlay is not None
        win._show_toast("hello")  # must land in the overlay, not raise / vanish
    finally:
        _cleanup(win, parent, store)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


@needs_display
def test_pcc_ephemeral_cluster_scripts_are_unavailable_with_explanation(tmp_path: Path) -> None:
    """Selecting a temporary ("Open in Cluster") group in the PCC shows the
    saved-cluster-only hint instead of "Cluster not found" or a dead editor."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(
        id=uuid.uuid4().hex,
        name="c1",
        type=ConnectionType.SSH,
        host="h",
        user="u",
    )
    store.add_connection(conn)
    ephemeral = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[conn.id])
    store.add_ephemeral_cluster(ephemeral)
    sm = _StubSessionManager([_FakeSession("sess1", conn)])
    parent = Adw.Window()
    win = PCCWindow(parent, sm, store)  # type: ignore[arg-type]
    toasts: list[str] = []
    win._show_toast = lambda msg, timeout=3: toasts.append(msg)  # type: ignore[method-assign]
    try:
        win._cluster_combo.set_selected(1)
        _pump()
        assert win._get_selected_cluster_id() == ephemeral.id

        assert win._scripts_hint.get_visible() is True
        assert win._scripts_hint.get_label() == "Temporary clusters do not support scripts"
        assert win._add_script_btn.get_sensitive() is False
        assert win._add_script_btn.get_tooltip_text() == "Temporary clusters do not support scripts"
        assert win._scripts_scrolled.get_visible() is False

        toasts.clear()
        assert win._selected_cluster_for_edit() is None
        assert toasts == ["Temporary clusters do not support scripts"]

        toasts.clear()
        win._run_script(ClusterScript(name="deploy", command="echo hi"))
        assert toasts == ["Temporary clusters do not support scripts"]
    finally:
        if win._update_timer:
            GLib.source_remove(win._update_timer)
        win.destroy()
        parent.destroy()
        store.close()
