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

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Cluster, Connection, ConnectionType, Group  # noqa: E402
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
        assert row.get_activatable() is True
        assert sidebar._favourites_scrolled.get_visible() is True
        assert sidebar._favourites_empty.get_visible() is False

        activated_signals: list[str] = []
        sidebar.connect("connection-activated", lambda _s, cid: activated_signals.append(cid))
        opened: list[Connection] = []
        window._open_connection = lambda conn: opened.append(conn)  # type: ignore[method-assign]

        row.emit("activated")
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


def test_clusters_tab_lists_clusters_and_opens_members(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The cluster tab lists persistent clusters; activating one opens members."""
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

        rows = _rows(sidebar._clusters_list)
        assert len(rows) == 1
        row = rows[0]
        assert row.get_title() == "Prod"
        assert row.get_subtitle() == "2 members"
        assert row.get_activatable() is True
        assert sidebar._clusters_scrolled.get_visible() is True
        assert sidebar._clusters_empty.get_visible() is False

        activated_signals: list[str] = []
        sidebar.connect("cluster-activated", lambda _s, cid: activated_signals.append(cid))
        opened: list[Connection] = []

        def _fake_open(conn: Connection) -> bool:
            opened.append(conn)
            return True

        window._open_connection = _fake_open  # type: ignore[method-assign]

        row.emit("activated")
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

        def _fake_open(conn: Connection) -> bool:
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
