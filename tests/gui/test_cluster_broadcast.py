"""GUI tests for ephemeral-cluster broadcast and the member-tab badge.

The user opened two connections "in a cluster" and found their typing was
not mirrored, with no visual cue that a tab belonged to a broadcasting
cluster. These pin the two fixes:

* an ephemeral "Open in Cluster" group is **born broadcasting** — typing in
  one member terminal reaches the other members' sessions;
* member tabs carry the **broadcast indicator** (AdwTabPage's indicator
  slot), gated by the "Show Badge on Tabs" preference and refreshed live
  when that preference changes.

Runs headlessly under ``xvfb-run``; the backend process is stubbed, so no
real shell is spawned.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Cluster, Connection, ConnectionType, Variable  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.ClusterBroadcast{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.3) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _connection(name: str) -> Connection:
    return Connection(id=uuid.uuid4().hex, name=name, type=ConnectionType.LOCAL)


def _open(application: Adw.Application, store: ConfigStore):  # type: ignore[no-untyped-def]
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)
    return window


def _walk(root: Gtk.Widget):  # type: ignore[no-untyped-def]
    node = root.get_first_child()
    while node is not None:
        yield node
        yield from _walk(node)
        node = node.get_next_sibling()


def _presented_dialog(window) -> Gtk.Window | None:  # type: ignore[no-untyped-def]
    """The dialog the window is currently keeping alive (see test_context_menus)."""
    dialogs = getattr(window, "_transient_dialogs", set())
    return next(iter(dialogs), None)


#: (client, data) pairs recorded by the stubbed SessionClient.write.
_WRITE_CALLS: list[tuple[SessionClient, bytes]] = []


def _open_cluster_dialog(
    application: Adw.Application,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    conns: list[Connection],
):  # type: ignore[no-untyped-def]
    """Open *conns* through the real "Open in Cluster" dialog; return the window.

    The backend process is stubbed and every SessionClient reports itself
    running, so the coordinator accepts the sessions without a real shell.
    ``write`` is recorded in :data:`_WRITE_CALLS` instead of hitting a PTY.
    """
    _WRITE_CALLS.clear()
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    monkeypatch.setattr(SessionClient, "is_running", property(lambda self: True))
    monkeypatch.setattr(
        SessionClient, "write", lambda self, data: _WRITE_CALLS.append((self, data))
    )

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    for conn in conns:
        store.add_connection(conn)

    window = _open(application, store)
    monkeypatch.setattr(
        window,
        "_selected_entity_ids",
        lambda: [c.id for c in conns],  # type: ignore[method-assign]
    )
    window.lookup_action("open-in-cluster").activate(None)  # type: ignore[union-attr]
    _pump(0.3)

    dialog = _presented_dialog(window)
    assert dialog is not None
    open_btn = next(
        w for w in _walk(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Open"
    )
    open_btn.emit("clicked")
    _pump(0.4)
    return window


@needs_display
def test_open_in_cluster_is_born_broadcasting_and_mirrors_typing(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole complaint in one test: two connections opened "in a cluster"
    must mirror typing between them — without the user enabling anything."""
    c1, c2 = _connection("one"), _connection("two")
    window = _open_cluster_dialog(application, tmp_path, monkeypatch, [c1, c2])
    try:
        assert len(window._config_store.ephemeral_clusters) == 1
        cluster = window._config_store.ephemeral_clusters[0]
        coordinator = window._session_manager.cluster_coordinator
        assert coordinator.is_broadcasting(cluster.id), "ephemeral group must broadcast on open"

        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        assert set(records) == {c1.id, c2.id}

        # Type into the first member's terminal (VTE's "commit" is what real
        # keystrokes fire): its own session gets the bytes AND the other
        # member's session is mirrored them.
        _WRITE_CALLS.clear()
        source = records[c1.id]
        source.terminal_widget.get_terminal().emit("commit", "hello", 5)
        _pump(0.2)

        mirrored = [data for client, data in _WRITE_CALLS if client is records[c2.id].client]
        assert mirrored == [b"hello"], "the other member's session must receive the typing"
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_broadcast_badge_marks_member_tabs(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Member tabs show the indicator icon while broadcasting and lose it
    when broadcast stops — and the preference gates it live."""
    c1, c2 = _connection("one"), _connection("two")
    window = _open_cluster_dialog(application, tmp_path, monkeypatch, [c1, c2])
    try:
        store = window._config_store
        cluster = store.ephemeral_clusters[0]
        coordinator = window._session_manager.cluster_coordinator
        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        page = records[c1.id].tab_page

        icon = page.get_indicator_icon()
        assert icon is not None, "broadcasting member tab must carry the indicator"
        assert icon.to_string() == main_window_module._BROADCAST_BADGE_ICON

        # Stopping broadcast clears the badge (the state-change callback
        # refreshes every tab).
        coordinator.disable_broadcast(cluster.id)
        _pump(0.2)
        assert page.get_indicator_icon() is None

        # With the preference off, broadcasting again shows no badge.
        with store.transaction():
            store.config.settings.cluster.show_badge_on_tabs = False
        coordinator.enable_broadcast(
            cluster,
            [
                r
                for r in window._session_manager.get_all_sessions()
                if r.connection_id in cluster.members
            ],
        )
        _pump(0.2)
        assert coordinator.is_broadcasting(cluster.id)
        assert page.get_indicator_icon() is None, "preference off must suppress the badge"

        # ...and flipping the preference back on shows it again, live.
        with store.transaction():
            store.config.settings.cluster.show_badge_on_tabs = True
        _pump(0.3)
        icon = page.get_indicator_icon()
        assert icon is not None and icon.to_string() == main_window_module._BROADCAST_BADGE_ICON
    finally:
        window.destroy()
        _pump(0.2)


def _stub_running_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the backend so sessions open without spawning a real shell."""
    _WRITE_CALLS.clear()
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    monkeypatch.setattr(SessionClient, "is_running", property(lambda self: True))
    monkeypatch.setattr(
        SessionClient, "write", lambda self, data: _WRITE_CALLS.append((self, data))
    )


def _badge(page) -> str | None:  # type: ignore[no-untyped-def]
    icon = page.get_indicator_icon()
    return icon.to_string() if icon is not None else None


@needs_display
def test_assigning_running_connections_to_saved_cluster_broadcasts_and_badges(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After two connections are opened independently, assigning both to the
    same saved cluster starts mirroring keypresses and marks both tabs; the
    cluster editor removing members / clusters reconciles the broadcast."""
    _stub_running_backend(monkeypatch)
    c1, c2 = _connection("one"), _connection("two")
    cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[])
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.replace_clusters([cluster])
    store.add_connection(c1)
    store.add_connection(c2)
    window = _open(application, store)
    try:
        # Two independent sessions, not broadcasting yet.
        window._open_connection(c1)
        window._open_connection(c2)
        _pump(0.4)
        coordinator = window._session_manager.cluster_coordinator
        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        assert set(records) == {c1.id, c2.id}
        assert not coordinator.is_broadcasting(cluster.id)
        assert _badge(records[c1.id].tab_page) is None
        assert _badge(records[c2.id].tab_page) is None

        # Assign both through the real dialog.
        window._show_assign_cluster_dialog([c1.id, c2.id])
        _pump(0.2)
        dialog = _presented_dialog(window)
        assert dialog is not None
        assign_btn = next(
            w for w in _walk(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Assign"
        )
        assign_btn.emit("clicked")
        _pump(0.4)

        # Both sides of membership were written.
        assert set(store.config.clusters[0].members) == {c1.id, c2.id}
        assert set(store.tree.get(c1.id).cluster_ids) == {cluster.id}
        assert set(store.tree.get(c2.id).cluster_ids) == {cluster.id}

        # Broadcast started automatically and both tabs show the badge.
        assert coordinator.is_broadcasting(cluster.id)
        assert coordinator.is_session_broadcasting(records[c1.id].session_id)
        assert coordinator.is_session_broadcasting(records[c2.id].session_id)
        assert _badge(records[c1.id].tab_page) == main_window_module._BROADCAST_BADGE_ICON
        assert _badge(records[c2.id].tab_page) == main_window_module._BROADCAST_BADGE_ICON

        _WRITE_CALLS.clear()
        records[c1.id].terminal_widget.get_terminal().emit("commit", "hi", 2)
        _pump(0.2)
        assert [data for client, data in _WRITE_CALLS if client is records[c2.id].client] == [b"hi"]

        # Cluster editor save drops c2: its badge clears, c1 keeps broadcasting.
        saved = Cluster(id=cluster.id, name="prod", members=[c1.id])
        window._on_clusters_saved([saved])
        _pump(0.3)
        assert coordinator.is_broadcasting(cluster.id)
        assert coordinator.is_session_broadcasting(records[c1.id].session_id)
        assert not coordinator.is_session_broadcasting(records[c2.id].session_id)
        assert _badge(records[c2.id].tab_page) is None
        assert _badge(records[c1.id].tab_page) == main_window_module._BROADCAST_BADGE_ICON

        # Removing the cluster altogether disables its broadcast and badges.
        window._on_clusters_saved([])
        _pump(0.3)
        assert not coordinator.is_broadcasting(cluster.id)
        assert _badge(records[c1.id].tab_page) is None
        assert store.tree.get(c1.id).cluster_ids == []
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_assign_dialog_creates_and_extends_temporary_cluster(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quick "group these terminals for now" flow, end to end: the
    assign dialog creates a temporary cluster on the spot, a second
    connection joins the same one, typing mirrors between them and both
    tabs are badged — and nothing is ever written to the config file."""
    _stub_running_backend(monkeypatch)
    c1, c2 = _connection("one"), _connection("two")
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.add_connection(c1)
    store.add_connection(c2)
    window = _open(application, store)
    try:
        window._open_connection(c1)
        _pump(0.4)
        coordinator = window._session_manager.cluster_coordinator
        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        assert set(records) == {c1.id}

        # --- First assignment: create the temporary cluster. ---
        window._show_assign_cluster_dialog([c1.id])
        _pump(0.2)
        first_dialog = _presented_dialog(window)
        assert first_dialog is not None
        combo = next(w for w in _walk(first_dialog) if isinstance(w, Adw.ComboRow))
        model = combo.get_model()
        assert model is not None
        labels = [model.get_string(i) for i in range(model.get_n_items())]
        # No saved clusters: the only entry is the create-new one, selected.
        assert labels == ["New Temporary Cluster…"]
        assert combo.get_selected() == 0
        name_row = next(
            w
            for w in _walk(first_dialog)
            if isinstance(w, Adw.EntryRow) and w.get_title() == "Name"
        )
        assert name_row.get_visible()
        assert name_row.get_text() == "one"  # suggested from the selection
        name_row.set_text("adhoc")
        assign_btn = next(
            w
            for w in _walk(first_dialog)
            if isinstance(w, Gtk.Button) and w.get_label() == "Assign"
        )
        assign_btn.emit("clicked")
        _pump(0.4)

        # The group exists only in the runtime registry...
        assert store.config.clusters == []
        assert len(store.ephemeral_clusters) == 1
        cluster = store.ephemeral_clusters[0]
        assert cluster.name == "adhoc"
        assert cluster.members == [c1.id]
        assert store.tree.get(c1.id).cluster_ids == []
        # ...and broadcasting started with the member tab badged.
        assert coordinator.is_broadcasting(cluster.id)
        assert _badge(records[c1.id].tab_page) == main_window_module._BROADCAST_BADGE_ICON

        # --- Second assignment: join the same temporary group. ---
        window._open_connection(c2)
        _pump(0.4)
        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        window._show_assign_cluster_dialog([c2.id])
        _pump(0.2)
        dialogs = [d for d in window._transient_dialogs if d is not first_dialog]
        assert len(dialogs) == 1
        dialog = dialogs[0]
        combo = next(w for w in _walk(dialog) if isinstance(w, Adw.ComboRow))
        model = combo.get_model()
        assert model is not None
        labels = [model.get_string(i) for i in range(model.get_n_items())]
        # The saved list is still empty; the live group shows up marked.
        assert labels == ["adhoc · temporary", "New Temporary Cluster…"]
        combo.set_selected(0)
        name_row = next(
            w for w in _walk(dialog) if isinstance(w, Adw.EntryRow) and w.get_title() == "Name"
        )
        assert not name_row.get_visible(), "existing clusters need no name row"
        assign_btn = next(
            w for w in _walk(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Assign"
        )
        assign_btn.emit("clicked")
        _pump(0.4)

        assert cluster.members == [c1.id, c2.id]
        assert store.config.clusters == []
        assert store.tree.get(c2.id).cluster_ids == []
        assert coordinator.is_broadcasting(cluster.id)
        assert coordinator.is_session_broadcasting(records[c2.id].session_id)
        assert _badge(records[c2.id].tab_page) == main_window_module._BROADCAST_BADGE_ICON

        # Typing in one member mirrors to the other.
        _WRITE_CALLS.clear()
        records[c1.id].terminal_widget.get_terminal().emit("commit", "hi", 2)
        _pump(0.2)
        assert [data for client, data in _WRITE_CALLS if client is records[c2.id].client] == [b"hi"]

        # Nothing was persisted: even an explicit save cannot keep the group.
        store.save()
        store.close()  # release the advisory lock so the reload can take it
        reloaded = ConfigStore(tmp_path / "pac.yml")
        reloaded.load()
        assert reloaded.config.clusters == []
        assert reloaded.ephemeral_clusters == []
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_assign_dialog_opens_with_zero_clusters(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no saved clusters the dialog still opens (the old "No clusters
    available. Create one first." refusal is gone): the only entry is the
    preselected "New Temporary Cluster…" with its name row visible, and
    Cancel creates nothing."""
    _stub_running_backend(monkeypatch)
    c1 = _connection("one")
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.add_connection(c1)
    window = _open(application, store)
    try:
        toasts: list[str] = []
        monkeypatch.setattr(
            window,
            "_show_toast",
            lambda msg, **_kw: toasts.append(msg),  # type: ignore[method-assign]
        )
        window._show_assign_cluster_dialog([c1.id])
        _pump(0.2)
        dialog = _presented_dialog(window)
        assert dialog is not None
        assert toasts == []
        combo = next(w for w in _walk(dialog) if isinstance(w, Adw.ComboRow))
        model = combo.get_model()
        assert model is not None
        assert model.get_n_items() == 1
        assert combo.get_selected() == 0
        name_row = next(
            w for w in _walk(dialog) if isinstance(w, Adw.EntryRow) and w.get_title() == "Name"
        )
        assert name_row.get_visible()
        assert name_row.get_text() == "one"

        cancel_btn = next(
            w for w in _walk(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Cancel"
        )
        cancel_btn.emit("clicked")
        _pump(0.2)
        assert store.ephemeral_clusters == []
        assert store.config.clusters == []
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_connection_editor_save_gains_membership_and_broadcasts(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saving a connection with a cluster ticked in the connection editor
    updates Cluster.members too and starts broadcasting its running session."""
    _stub_running_backend(monkeypatch)
    captured: dict[str, object] = {}

    def fake_show(
        parent,
        config_store,
        connection=None,
        group_id=None,
        on_save=None,  # type: ignore[no-untyped-def]
    ) -> None:
        captured["on_save"] = on_save

    monkeypatch.setattr(main_window_module, "show_connection_editor", fake_show)
    c1 = _connection("one")
    cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[])
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.replace_clusters([cluster])
    store.add_connection(c1)
    window = _open(application, store)
    try:
        window._open_connection(c1)
        _pump(0.4)
        coordinator = window._session_manager.cluster_coordinator
        record = window._session_manager.get_all_sessions()[0]
        assert not coordinator.is_broadcasting(cluster.id)

        window._show_connection_editor(c1)
        on_save = captured["on_save"]
        assert callable(on_save)
        edited = Connection(
            id=c1.id,
            name=c1.name,
            type=c1.type,
            host="example.com",
            cluster_ids=[cluster.id],
        )
        on_save(edited)  # type: ignore[operator]
        _pump(0.3)

        assert store.config.clusters[0].members == [c1.id]
        assert store.tree.get(c1.id).cluster_ids == [cluster.id]
        assert coordinator.is_broadcasting(cluster.id)
        assert coordinator.is_session_broadcasting(record.session_id)
        assert _badge(record.tab_page) == main_window_module._BROADCAST_BADGE_ICON
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_saved_cluster_open_applies_cluster_variables_and_default_broadcast(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening a saved cluster with Default Broadcast on applies the
    cluster's variables to each member profile and starts broadcasting."""
    _stub_running_backend(monkeypatch)
    c1, c2 = _connection("one"), _connection("two")
    cluster = Cluster(
        id=uuid.uuid4().hex,
        name="prod",
        members=[c1.id, c2.id],
        variables=[Variable(name="REGION", value="eu-west")],
    )
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.replace_clusters([cluster])
    store.add_connection(c1)
    store.add_connection(c2)
    store.config.settings.cluster.default_broadcast = True
    window = _open(application, store)
    try:
        window._open_cluster(cluster.id)
        _pump(0.5)

        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        assert set(records) == {c1.id, c2.id}
        for record in records.values():
            assert record.profile is not None
            assert record.profile.cluster_id == cluster.id
            assert record.profile.variables["REGION"] == "eu-west"
            assert record.profile.broadcast is True

        coordinator = window._session_manager.cluster_coordinator
        assert coordinator.is_broadcasting(cluster.id)
        for record in records.values():
            assert coordinator.is_session_broadcasting(record.session_id)
            assert _badge(record.tab_page) == main_window_module._BROADCAST_BADGE_ICON
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_toggle_broadcast_action_prefers_active_cluster_then_opened_cluster(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl+Shift+M's action turns off the cluster the focused session is
    actually broadcasting in; with none active it falls back to the saved
    cluster the tab was opened through (its profile), not just cluster_ids[0]."""
    _stub_running_backend(monkeypatch)
    c1 = _connection("one")
    a = Cluster(id=uuid.uuid4().hex, name="A", members=[c1.id])
    b = Cluster(id=uuid.uuid4().hex, name="B", members=[c1.id])
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.replace_clusters([a, b])
    store.add_connection(c1)
    window = _open(application, store)
    try:
        # Open through B so the profile says B, while B is not broadcasting.
        window._open_connection(c1, cluster_id=b.id)
        _pump(0.4)
        coordinator = window._session_manager.cluster_coordinator
        record = window._session_manager.get_all_sessions()[0]
        assert record.profile is not None and record.profile.cluster_id == b.id
        # A starts broadcasting first (e.g. from another path): it owns s1.
        coordinator.enable_broadcast(a, [record])
        assert coordinator.is_broadcasting(a.id)

        monkeypatch.setattr(
            window._tab_manager,
            "get_focused_terminal",
            lambda: record.terminal_widget,  # type: ignore[method-assign]
        )
        action = window.lookup_action("toggle-broadcast")
        assert action is not None

        action.activate(None)
        _pump(0.2)
        assert not coordinator.is_broadcasting(a.id), "must stop the active broadcast"
        assert not coordinator.is_broadcasting(b.id)

        action.activate(None)
        _pump(0.2)
        assert not coordinator.is_broadcasting(a.id)
        assert coordinator.is_broadcasting(b.id), "fallback must use the opened cluster"
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_split_tab_badge_survives_one_broadcasting_pane_ending(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (audit 2026-12-30): ending one session cleared the tab's
    broadcast badge even while a live split sibling on that same tab was still
    broadcasting."""
    _stub_running_backend(monkeypatch)
    conn = _connection("one")
    cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[conn.id])
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.replace_clusters([cluster])
    store.add_connection(conn)
    window = _open(application, store)
    try:
        window._open_connection(conn)
        _pump(0.2)
        window._on_split(horizontal=True)
        _pump(0.2)

        sm = window._session_manager
        assert sm is not None
        records = sm.get_all_sessions()
        assert len(records) == 2
        rec_a, rec_b = records
        page = rec_a.tab_page
        assert page is not None and rec_b.tab_page is page
        coordinator = sm.cluster_coordinator
        coordinator.enable_broadcast(cluster, records)
        window._update_broadcast_badges()
        assert coordinator.is_broadcasting(cluster.id)
        assert _badge(page) == main_window_module._BROADCAST_BADGE_ICON

        # One split pane exits; its sibling keeps broadcasting on the tab.
        controller = window._tab_manager.get_pane_controller(page)
        assert controller is not None
        rec_a.client.on_exit(0, None, 100)
        _pump(0.2)
        assert sm.session_count == 1
        assert len(controller.leaves) == 1
        assert controller.leaves[0].terminal is rec_b.terminal_widget
        assert coordinator.is_session_broadcasting(rec_b.session_id)
        assert _badge(page) == main_window_module._BROADCAST_BADGE_ICON, (
            "badge cleared while the sibling pane was still broadcasting"
        )

        # The last broadcasting session ends: broadcast stops and the badge
        # clears before the tab auto-closes.
        rec_b.client.on_exit(0, None, 100)
        assert not coordinator.is_broadcasting(cluster.id)
        assert _badge(page) is None
    finally:
        window.destroy()
        _pump(0.2)


@needs_display
def test_clustered_tabs_show_cluster_name_and_grid_badge(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clustered connection tabs use the view-grid-symbolic badge and show the
    cluster name in their tab title, updating on rename and reverting when
    the cluster is removed."""
    _stub_running_backend(monkeypatch)
    assert main_window_module._BROADCAST_BADGE_ICON == "view-grid-symbolic"

    c1, c2 = _connection("one"), _connection("two")
    cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[c1.id, c2.id])
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.replace_clusters([cluster])
    store.add_connection(c1)
    store.add_connection(c2)
    store.config.settings.cluster.default_broadcast = True
    window = _open(application, store)
    try:
        window._open_cluster(cluster.id)
        _pump(0.5)

        records = {r.connection_id: r for r in window._session_manager.get_all_sessions()}
        assert records[c1.id].tab_page.get_title() == "one [prod]"
        assert records[c2.id].tab_page.get_title() == "two [prod]"
        assert _badge(records[c1.id].tab_page) == "view-grid-symbolic"

        # Renaming the cluster updates the tab titles live.
        renamed = Cluster(id=cluster.id, name="staging", members=[c1.id, c2.id])
        window._on_clusters_saved([renamed])
        _pump(0.3)
        assert records[c1.id].tab_page.get_title() == "one [staging]"
        assert records[c2.id].tab_page.get_title() == "two [staging]"

        # Removing the cluster clears the cluster name from the tab titles.
        window._on_clusters_saved([])
        _pump(0.3)
        assert records[c1.id].tab_page.get_title() == "one"
        assert records[c2.id].tab_page.get_title() == "two"
        assert _badge(records[c1.id].tab_page) is None
    finally:
        window.destroy()
        _pump(0.2)
