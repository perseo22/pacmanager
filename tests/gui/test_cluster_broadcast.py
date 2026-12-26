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
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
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
