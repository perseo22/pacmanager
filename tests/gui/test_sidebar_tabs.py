"""GUI tests for the tabbed sidebar (Connections / Favourites / Clusters).

The sidebar became a Stack with three tabs over the existing persistent
models: the connection tree, the pinned connections (``Connection.favourite``)
and the persistent clusters. These tests pin the tab wiring, the per-tab empty
states, click-to-open, the favourite toggle action and the state-aware tree
context menu entry.

Runs headlessly under ``xvfb-run``.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Cluster,
    ClusterScript,
    Connection,
    ConnectionType,
    Group,
)
from pac_manager.sessions import SessionRecord  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui import menus as menus_module  # noqa: E402
from pac_manager.ui.tree_view import ConnectionTreeView  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.SidebarTabs{os.getpid()}",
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


def _connection(name: str, *, host: str = "example.com", favourite: bool = False) -> Connection:
    return Connection(
        id=uuid.uuid4().hex,
        name=name,
        type=ConnectionType.SSH,
        host=host,
        favourite=favourite,
    )


def _store(tmp_path: Path, connections: list[Connection] | None = None) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    for connection in connections or []:
        store.add_connection(connection)
    return store


def _open(application: Adw.Application, store: ConfigStore) -> main_window_module.PacManagerWindow:
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.3)
    return window


def _rows(listbox: Gtk.ListBox) -> list[Gtk.Widget]:
    rows: list[Gtk.Widget] = []
    child = listbox.get_first_child()
    while child is not None:
        rows.append(child)
        child = child.get_next_sibling()
    return rows


def _menu_entries(model: Gio.MenuModel) -> list[tuple[str | None, str | None]]:
    entries: list[tuple[str | None, str | None]] = []
    for index in range(model.get_n_items()):
        label_value = model.get_item_attribute_value(index, "label", None)
        action_value = model.get_item_attribute_value(index, "action", None)
        entries.append(
            (
                label_value.get_string() if label_value is not None else None,
                action_value.get_string() if action_value is not None else None,
            )
        )
    return entries


def test_sidebar_has_connections_favourites_clusters_tabs(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The sidebar is a Stack of three titled pages; tree_view stays intact."""
    store = _store(tmp_path, [_connection("one"), _connection("two")])
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        assert isinstance(sidebar.tree_view, ConnectionTreeView)

        titles = {
            "connections": "Connections",
            "favourites": "Favourites",
            "clusters": "Clusters",
        }
        for name, title in titles.items():
            page = sidebar.stack.get_child_by_name(name)
            assert page is not None, f"missing sidebar tab {name}"
            stack_page = sidebar.stack.get_page(page)
            assert stack_page is not None
            assert stack_page.get_title() == title

        # The Connections tab holds the filter entry and the tree.
        connections_page = sidebar.stack.get_child_by_name("connections")
        assert connections_page is not None
        assert sidebar._connections_scrolled.get_visible() is True
        assert sidebar._connections_empty.get_visible() is False
    finally:
        window.destroy()
        _pump(0.2)


def test_connections_empty_state_tracks_the_tree(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The Connections tab swaps its tree for its own empty state."""
    store = _store(tmp_path)
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        assert sidebar._connections_empty.get_visible() is True
        assert sidebar._connections_scrolled.get_visible() is False

        connection = _connection("fresh")
        store.add_connection(connection)
        _pump(0.3)
        assert sidebar._connections_empty.get_visible() is False
        assert sidebar._connections_scrolled.get_visible() is True

        with store.transaction():
            store.delete(connection.id)
        _pump(0.3)
        assert sidebar._connections_empty.get_visible() is True
        assert sidebar._connections_scrolled.get_visible() is False
    finally:
        window.destroy()
        _pump(0.2)


def test_favourites_tab_lists_pinned_connections_and_opens_them(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Only favourite connections are listed; activating a row opens it."""
    pinned = _connection("pinned", host="pinned.example", favourite=True)
    plain = _connection("plain")
    store = _store(tmp_path, [pinned, plain])
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        rows = _rows(sidebar._favourites_list)
        assert len(rows) == 1
        row = rows[0]
        assert row.get_title() == "pinned"
        assert row.get_subtitle() == "pinned.example"
        # Opens on double click, so the row is not single-click activatable.
        assert row.get_activatable() is False
        assert sidebar._favourites_scrolled.get_visible() is True
        assert sidebar._favourites_empty.get_visible() is False

        activated_signals: list[str] = []
        sidebar.connect("connection-activated", lambda _s, cid: activated_signals.append(cid))
        opened: list[Connection] = []
        window._open_connection = lambda conn: opened.append(conn)  # type: ignore[method-assign]

        # A single click only selects; it must NOT open.
        sidebar._on_favourite_left_pressed(None, 1, 0.0, 0.0, pinned.id)
        _pump(0.2)
        assert activated_signals == []
        assert opened == []

        # A double click opens it.
        sidebar._on_favourite_left_pressed(None, 2, 0.0, 0.0, pinned.id)
        _pump(0.2)
        assert activated_signals == [pinned.id]
        assert [conn.id for conn in opened] == [pinned.id]

        # Pinning another connection updates the list; unpinning empties it.
        with store.transaction():
            plain.favourite = True
        _pump(0.3)
        assert [r.get_title() for r in _rows(sidebar._favourites_list)] == ["pinned", "plain"]

        with store.transaction():
            pinned.favourite = False
            plain.favourite = False
        _pump(0.3)
        assert _rows(sidebar._favourites_list) == []
        assert sidebar._favourites_scrolled.get_visible() is False
        assert sidebar._favourites_empty.get_visible() is True
    finally:
        window.destroy()
        _pump(0.2)


def test_favourites_right_click_shows_tree_menu(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Right-clicking a favourite opens the Connections-tab menu and selects the
    connection in the tree, so the menu's window actions target it."""
    pinned = _connection("pinned", host="pinned.example", favourite=True)
    store = _store(tmp_path, [pinned])
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        row = _rows(sidebar._favourites_list)[0]

        sidebar._on_favourite_right_click(None, 1, 5.0, 5.0, row, pinned.id)
        _pump(0.2)

        # The connection is selected in the tree (win.* actions use the
        # tree's selection).
        assert sidebar.tree_view.get_selected_entity_ids() == [pinned.id]
        # A popover menu parented to the row popped up.
        popovers = _widgets(row, Gtk.Popover)
        assert len(popovers) == 1
        assert popovers[0].get_visible() is True
    finally:
        window.destroy()
        _pump(0.2)


def test_favourites_enter_opens_selected(application: Adw.Application, tmp_path: Path) -> None:
    """Enter on a selected favourite opens it (keyboard equivalent of a double click)."""
    pinned = _connection("pinned", host="pinned.example", favourite=True)
    store = _store(tmp_path, [pinned])
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        row = _rows(sidebar._favourites_list)[0]
        sidebar._favourites_list.select_row(row)

        signals: list[str] = []
        sidebar.connect("connection-activated", lambda _s, cid: signals.append(cid))

        # A non-Enter key does nothing.
        assert (
            sidebar._on_favourites_key_pressed(None, Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
            is False
        )
        assert signals == []
        # Enter opens the selected favourite.
        assert (
            sidebar._on_favourites_key_pressed(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0)) is True
        )
        assert signals == [pinned.id]
    finally:
        window.destroy()
        _pump(0.2)


def test_clusters_enter_opens_and_space_expands(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Enter on a selected cluster opens it; Space expands/collapses it."""
    first = _connection("first")
    second = _connection("second")
    store = _store(tmp_path, [first, second])
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[first.id, second.id])
        window._on_clusters_saved([cluster])
        _pump(0.3)

        header = _rows(sidebar._clusters_list)[0]
        sidebar._clusters_list.select_row(header)
        members_container = sidebar._cluster_members_box[cluster.id]
        assert members_container.get_visible() is False

        open_signals: list[str] = []
        sidebar.connect("cluster-activated", lambda _s, cid: open_signals.append(cid))

        # Space expands, then collapses.
        assert sidebar._on_clusters_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)) is True
        _pump(0.1)
        assert members_container.get_visible() is True
        sidebar._on_clusters_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0))
        _pump(0.1)
        assert members_container.get_visible() is False

        # Enter opens the cluster.
        assert (
            sidebar._on_clusters_key_pressed(None, Gdk.KEY_Return, 0, Gdk.ModifierType(0)) is True
        )
        assert open_signals == [cluster.id]
    finally:
        window.destroy()
        _pump(0.2)


def test_clusters_tab_lists_clusters_and_opens_members(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The cluster tab lists clusters; a single click expands the members and
    a double click opens them (mirroring the Connections tree)."""
    first = _connection("first")
    second = _connection("second")
    store = _store(tmp_path, [first, second])
    window = _open(application, store)
    try:
        sidebar = window._sidebar
        assert sidebar._clusters_empty.get_visible() is True
        assert sidebar._clusters_scrolled.get_visible() is False

        cluster = Cluster(
            id=uuid.uuid4().hex,
            name="Prod",
            members=[first.id, second.id],
        )
        # Editing clusters persists through _on_clusters_saved, which notifies
        # the store so the sidebar tab refreshes.
        window._on_clusters_saved([cluster])
        _pump(0.3)

        # One header row + one (hidden) member container per cluster.
        rows = _rows(sidebar._clusters_list)
        assert len(rows) == 2
        header = rows[0]
        assert header.get_title() == "Prod"
        assert header.get_subtitle() == "2 members"
        assert header.get_activatable() is False
        assert sidebar._clusters_scrolled.get_visible() is True
        assert sidebar._clusters_empty.get_visible() is False

        members_container = sidebar._cluster_members_box[cluster.id]
        assert members_container.get_visible() is False

        # A single click expands after the double-click discrimination delay.
        sidebar._on_cluster_left_pressed(None, 1, 0.0, 0.0, cluster.id)
        _pump(0.4)
        assert members_container.get_visible() is True

        # Expanding reveals the member connections; a double click on one opens
        # just it, and a single click does nothing.
        member_rows = [
            widget
            for widget in _widgets(members_container, Gtk.Box)
            if "cluster-member-row" in widget.get_css_classes()
        ]
        assert len(member_rows) == 2
        connection_signals: list[str] = []
        sidebar.connect("connection-activated", lambda _s, cid: connection_signals.append(cid))
        sidebar._on_cluster_member_pressed(None, 1, 0.0, 0.0, first.id)
        assert connection_signals == []
        sidebar._on_cluster_member_pressed(None, 2, 0.0, 0.0, first.id)
        assert connection_signals == [first.id]

        # Another lone single click collapses again.
        sidebar._on_cluster_left_pressed(None, 1, 0.0, 0.0, cluster.id)
        _pump(0.4)
        assert members_container.get_visible() is False

        # A double click opens the cluster (emits cluster-activated).
        activated_signals: list[str] = []
        sidebar.connect("cluster-activated", lambda _s, cid: activated_signals.append(cid))
        opened: list[Connection] = []

        def _fake_open(
            conn: Connection, *, announce_errors: bool = True, cluster_id: str | None = None
        ) -> bool:
            opened.append(conn)
            return True

        window._open_connection = _fake_open  # type: ignore[method-assign]

        sidebar._on_cluster_left_pressed(None, 2, 0.0, 0.0, cluster.id)
        _pump(0.2)
        assert activated_signals == [cluster.id]
        assert [conn.id for conn in opened] == [first.id, second.id]

        # Removing the cluster brings the empty state back.
        window._on_clusters_saved([])
        _pump(0.3)
        assert _rows(sidebar._clusters_list) == []
        assert sidebar._clusters_scrolled.get_visible() is False
        assert sidebar._clusters_empty.get_visible() is True
    finally:
        window.destroy()
        _pump(0.2)


def test_open_cluster_reports_members_that_fail_to_start(
    application: Adw.Application, tmp_path: Path
) -> None:
    """A cluster open counts real sessions and surfaces failed/missing members."""
    first = _connection("first")
    second = _connection("second")
    store = _store(tmp_path, [first, second])
    window = _open(application, store)
    try:
        cluster = Cluster(
            id=uuid.uuid4().hex,
            name="prod",
            members=[first.id, second.id, uuid.uuid4().hex],
        )
        window._on_clusters_saved([cluster])
        _pump(0.3)

        opened: list[Connection] = []
        errors: list[str] = []

        def _fake_open(
            conn: Connection, *, announce_errors: bool = True, cluster_id: str | None = None
        ) -> bool:
            opened.append(conn)
            # The first member fails to start, the second succeeds.
            return conn.id == second.id

        window._open_connection = _fake_open  # type: ignore[method-assign]
        window._show_error = errors.append  # type: ignore[method-assign]

        window._open_cluster(cluster.id)
        _pump(0.2)

        assert [conn.id for conn in opened] == [first.id, second.id]
        assert len(errors) == 1
        message = errors[0]
        assert "1 connection(s)" in message
        assert "1 member(s) not found" in message
        assert "1 failed to start" in message
    finally:
        window.destroy()
        _pump(0.2)


def _widgets(widget: Gtk.Widget, cls: type) -> list:
    found = []
    if isinstance(widget, cls):
        found.append(widget)
    child = widget.get_first_child()
    while child is not None:
        found.extend(_widgets(child, cls))
        child = child.get_next_sibling()
    return found


def test_cluster_row_right_click_menu_emits_actions(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Right-clicking a cluster row offers open / windows / broadcast / edit."""
    first = _connection("first")
    second = _connection("second")
    store = _store(tmp_path, [first, second])
    window = _open(application, store)
    try:
        cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[first.id, second.id])
        window._on_clusters_saved([cluster])
        _pump(0.3)
        sidebar = window._sidebar
        rows = _rows(sidebar._clusters_list)
        # Header row + (hidden) member container per cluster.
        assert len(rows) == 2
        row = rows[0]

        signals: list[tuple[str, str]] = []
        sidebar.connect(
            "cluster-action-requested", lambda _s, cid, action: signals.append((cid, action))
        )

        sidebar._on_cluster_row_released(None, 1, 0.0, 0.0, row, cluster.id)
        _pump(0.2)

        buttons = _widgets(row, Gtk.Button)
        labels = [button.get_label() for button in buttons]
        assert "Open" in labels
        assert "Open Each in Separate Windows" in labels
        assert "Enable Broadcast" in labels
        assert "Edit…" in labels

        buttons[labels.index("Open")].emit("clicked")
        assert signals == [(cluster.id, "open")]

        # The broadcast label follows the coordinator state.
        sidebar._broadcast_state = lambda _cid: True
        sidebar._on_cluster_row_released(None, 1, 0.0, 0.0, row, cluster.id)
        _pump(0.2)
        labels = [button.get_label() for button in _widgets(row, Gtk.Button)]
        assert "Disable Broadcast" in labels
    finally:
        window.destroy()
        _pump(0.2)


def test_clusters_tab_shows_ephemeral_clusters_marked_temporary(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Ephemeral "Open in Cluster" groups appear in the Clusters tab marked
    as temporary, follow the registry without any config change (added via
    the subscription, removed by pruning), and their right-click menu omits
    "Edit…" — the cluster editor only manages saved clusters."""
    first = _connection("first")
    second = _connection("second")
    store = _store(tmp_path, [first, second])
    window = _open(application, store)
    try:
        sidebar = window._sidebar

        # Registering an ephemeral cluster notifies the sidebar — no save,
        # no config change involved.
        ephemeral = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[first.id, second.id])
        store.add_ephemeral_cluster(ephemeral)
        _pump(0.3)

        rows = _rows(sidebar._clusters_list)
        assert len(rows) == 2  # header + member container
        header = rows[0]
        assert header.get_title() == "adhoc"
        assert header.get_subtitle() == "2 members · temporary"
        assert sidebar._clusters_scrolled.get_visible() is True

        # Right-click: open/broadcast available, but no "Edit…".
        sidebar._on_cluster_row_released(None, 1, 0.0, 0.0, header, ephemeral.id)
        _pump(0.2)
        labels = [button.get_label() for button in _widgets(header, Gtk.Button)]
        assert "Open" in labels
        assert "Enable Broadcast" in labels
        assert "Edit…" not in labels

        # A saved cluster is listed alongside (saved first) and keeps the
        # full menu; its subtitle carries no temporary marker.
        saved = Cluster(id=uuid.uuid4().hex, name="prod", members=[first.id])
        window._on_clusters_saved([saved])
        _pump(0.3)
        rows = _rows(sidebar._clusters_list)
        titles = [row.get_title() for row in rows if isinstance(row, Adw.ActionRow)]
        assert titles == ["prod", "adhoc"]
        saved_header = rows[0]
        assert "temporary" not in saved_header.get_subtitle()
        sidebar._on_cluster_row_released(None, 1, 0.0, 0.0, saved_header, saved.id)
        _pump(0.2)
        labels = [button.get_label() for button in _widgets(saved_header, Gtk.Button)]
        assert "Edit…" in labels

        # Pruning (the member's last session ended) drops the ephemeral
        # group — and the tab follows through the subscription.
        store.prune_ephemeral_for(first.id, set())
        _pump(0.3)
        rows = _rows(sidebar._clusters_list)
        titles = [row.get_title() for row in rows if isinstance(row, Adw.ActionRow)]
        assert titles == ["prod"]
    finally:
        window.destroy()
        _pump(0.2)


def test_open_cluster_separate_windows_skips_tabs(
    application: Adw.Application, tmp_path: Path
) -> None:
    """separate_windows=True sends every member to its own window."""
    first = _connection("first")
    second = _connection("second")
    store = _store(tmp_path, [first, second])
    window = _open(application, store)
    try:
        cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[first.id, second.id])
        window._on_clusters_saved([cluster])
        _pump(0.3)

        tab_opened: list[str] = []
        window_opened: list[str] = []
        window._open_connection = (  # type: ignore[method-assign]
            lambda conn, **kwargs: tab_opened.append(conn.id) or True
        )
        window._open_connection_in_new_window = (  # type: ignore[method-assign]
            lambda conn, **kwargs: window_opened.append(conn.id) or True
        )

        window._open_cluster(cluster.id, separate_windows=True)
        _pump(0.2)
        assert window_opened == [first.id, second.id]
        assert tab_opened == []
    finally:
        window.destroy()
        _pump(0.2)


class _FakeClient:
    def __init__(self) -> None:
        self.is_running = True
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)


def test_cluster_send_on_open_writes_to_member_session(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The connected hook sends send-on-open scripts to member sessions."""
    first = _connection("first")
    store = _store(tmp_path, [first])
    window = _open(application, store)
    try:
        script = ClusterScript(name="ping", command="echo <HOST>", send_on_open=True)
        cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[first.id], scripts=[script])
        window._on_clusters_saved([cluster])
        _pump(0.3)

        # Simulate the member session going live (first output).
        client = _FakeClient()
        record = SessionRecord(session_id="s1", connection_id=first.id, connection=first)
        record.client = client  # type: ignore[attr-defined]
        window._cluster_script_pending[cluster.id] = main_window_module._PendingClusterScripts(
            scripts=[script], conn_ids={first.id}
        )

        window._on_cluster_connected(record)
        assert client.written == [b"echo example.com\n"]
        # Every member connected: the pending entry is consumed.
        assert cluster.id not in window._cluster_script_pending
    finally:
        window.destroy()
        _pump(0.2)


def test_toggle_favourite_action_pins_and_persists(
    application: Adw.Application, tmp_path: Path
) -> None:
    """win.toggle-favourite flips the selected connection and saves it."""
    connection = _connection("target", favourite=False)
    store = _store(tmp_path, [connection])
    window = _open(application, store)
    try:
        toasts: list[str] = []
        window._show_toast = toasts.append  # type: ignore[method-assign]

        tree = window._sidebar.tree_view
        tree._selection_model.unselect_all()
        tree._selection_model.select_item(0)
        _pump(0.2)

        action = window.lookup_action("toggle-favourite")
        assert action is not None
        action.activate(None)
        _pump(0.3)

        assert connection.favourite is True
        assert toasts[-1] == "Added target to Favourites"
        assert [r.get_title() for r in _rows(window._sidebar._favourites_list)] == ["target"]
        # Saved to disk (the store no longer has unsaved changes).
        assert store.dirty is False
        saved = yaml.safe_load((tmp_path / "pac.yml").read_text(encoding="utf-8"))
        saved_connection = next(
            item for item in saved["connections"] if item["id"] == connection.id
        )
        assert saved_connection["favourite"] is True

        # The context menu now offers removal (state-aware label).
        entries = _menu_entries(tree._selection_menu())  # type: ignore[arg-type]
        assert ("Remove from Favourites", "win.toggle-favourite") in entries
        assert ("Add to Favourites", "win.toggle-favourite") not in entries

        action.activate(None)
        _pump(0.3)
        assert connection.favourite is False
        assert toasts[-1] == "Removed target from Favourites"
        assert _rows(window._sidebar._favourites_list) == []
        assert store.dirty is False

        entries = _menu_entries(tree._selection_menu())  # type: ignore[arg-type]
        assert ("Add to Favourites", "win.toggle-favourite") in entries
    finally:
        window.destroy()
        _pump(0.2)


def test_toggle_favourite_on_a_group_explains_instead_of_silently_doing_nothing(
    application: Adw.Application, tmp_path: Path
) -> None:
    store = _store(tmp_path)
    group = Group(id=uuid.uuid4().hex, name="Servers")
    store.add_group(group)
    window = _open(application, store)
    try:
        toasts: list[str] = []
        window._show_toast = toasts.append  # type: ignore[method-assign]
        tree = window._sidebar.tree_view
        tree._selection_model.unselect_all()
        pos = next(
            index
            for index in range(tree._selection_model.get_n_items())
            if tree._get_item_at(index) is not None
            and tree._get_item_at(index).entity.id == group.id  # type: ignore[union-attr]
        )
        tree._selection_model.select_item(pos)
        _pump(0.2)

        action = window.lookup_action("toggle-favourite")
        assert action is not None
        action.activate(None)
        _pump(0.2)
        assert toasts == ["Favourites apply to connections only"]
        assert group.kind == "group"
    finally:
        window.destroy()
        _pump(0.2)


def test_tree_context_menu_offers_favourite_only_for_connections() -> None:
    """Connections get a state-aware favourite item; groups and multi-select don't."""
    group_entries = _menu_entries(
        menus_module.build_tree_context_menu(is_group=True, is_connection=False, multi_select=False)
    )
    assert all(action != "win.toggle-favourite" for _label, action in group_entries)

    multi_entries = _menu_entries(
        menus_module.build_tree_context_menu(is_group=False, is_connection=True, multi_select=True)
    )
    assert all(action != "win.toggle-favourite" for _label, action in multi_entries)

    add_entries = _menu_entries(
        menus_module.build_tree_context_menu(
            is_group=False, is_connection=True, multi_select=False, is_favourite=False
        )
    )
    assert ("Add to Favourites", "win.toggle-favourite") in add_entries

    remove_entries = _menu_entries(
        menus_module.build_tree_context_menu(
            is_group=False, is_connection=True, multi_select=False, is_favourite=True
        )
    )
    assert ("Remove from Favourites", "win.toggle-favourite") in remove_entries
    assert ("Add to Favourites", "win.toggle-favourite") not in remove_entries


def test_empty_state_buttons_request_actions(application: Adw.Application, tmp_path: Path) -> None:
    """Empty-state buttons emit action-requested; the window routes them."""
    store = _store(tmp_path)
    window = _open(application, store)
    try:
        sidebar = window._sidebar

        def buttons(widget: Gtk.Widget) -> list[Gtk.Button]:
            found: list[Gtk.Button] = []

            def walk(node: Gtk.Widget) -> None:
                if isinstance(node, Gtk.Button):
                    found.append(node)
                child = node.get_first_child()
                while child is not None:
                    walk(child)
                    child = child.get_next_sibling()

            walk(widget)
            return found

        connection_buttons = buttons(sidebar._connections_empty)
        labels = [button.get_label() for button in connection_buttons]
        assert labels == ["New Connection…", "Quick Connect…", "Import…"]

        requested: list[str] = []
        sidebar.connect("action-requested", lambda _s, name: requested.append(name))
        connection_buttons[0].emit("clicked")
        connection_buttons[1].emit("clicked")
        connection_buttons[2].emit("clicked")
        _pump(0.1)
        assert requested == ["app.new-connection", "app.quick-connect", "app.import"]

        activated: list[str] = []
        window._activate_action = activated.append  # type: ignore[method-assign]
        cluster_buttons = buttons(sidebar._clusters_empty)
        assert [button.get_label() for button in cluster_buttons] == ["Edit Clusters…"]
        cluster_buttons[0].emit("clicked")
        _pump(0.1)
        assert activated == ["app.edit-clusters"]
    finally:
        window.destroy()
        _pump(0.2)
