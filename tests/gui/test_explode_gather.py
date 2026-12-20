"""GUI tests for explode/gather windows and shared session ownership (P2-12).

Covers the Ásbrú/PAC workflow the user asked for:

* **explode** — every tab with a live session moves into its own equal-sized
  window on the monitor, *without* reconnecting or respawning anything;
* **gather** — the exact reverse, restoring the tabs in explode order and
  closing the emptied detached windows;
* **ownership** — the session registry is application-level, so a session
  belongs to the window showing its tab. Closing the origin window must not
  kill sessions that were exploded/moved away from it, and closing an
  exploded window must kill only its own;
* **detached windows persist nothing** — no ``session.json`` write, no
  geometry write, no conflict polling, no sidebar-visibility clobbering.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui import tab_view as tab_view_module  # noqa: E402
from pac_manager.ui import window_layout  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.ExplodeGather{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    # Without registering, GApplication refuses to track the windows (and
    # logs a CRITICAL for each one), which the explode/gather bookkeeping
    # and the real application both rely on.
    app.register(None)
    yield app


@pytest.fixture
def session_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep session restore out of the user's real state directory."""
    path = tmp_path / "session.json"
    monkeypatch.setattr(tab_view_module, "SESSION_FILE", path)
    return path


def _pump(seconds: float = 0.35) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _pump_until(cond: Any, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        _pump(0.02)
    return bool(cond())


def _destroy(window: Any) -> None:
    """Destroy a window that has not already been closed/destroyed."""
    if getattr(window, "_closing", False):
        return
    window.destroy()


def _store(tmp_path: Path, count: int = 1, **behavior: object) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    for key, value in behavior.items():
        setattr(store.config.settings.behavior, key, value)
    for index in range(count):
        store.add_connection(
            Connection(
                id=uuid.uuid4().hex,
                name=f"explode-{index}",
                type=ConnectionType.LOCAL,
            )
        )
    return store


def _connections(store: ConfigStore) -> list[Connection]:
    return [entity for entity in store.config.tree if entity.kind == "connection"]  # type: ignore[union-attr]


def _open_window(
    application: Adw.Application, store: ConfigStore, **kwargs: Any
) -> main_window_module.PacManagerWindow:
    return main_window_module.PacManagerWindow(
        application=application, config_store=store, **kwargs
    )


def _open_all(window: main_window_module.PacManagerWindow) -> list[Any]:
    """Open every connection of the store as a tab; return the records."""
    manager = window._session_manager
    assert manager is not None
    for connection in _connections(window._config_store):
        window._open_connection(connection)
    _pump(0.4)
    return manager.get_all_sessions()


def _pages_in(window: main_window_module.PacManagerWindow) -> list[Any]:
    manager = window._tab_manager
    assert manager is not None
    view = manager._tab_view
    return [view.get_nth_page(i) for i in range(view.get_n_pages())]


def _reap(record: Any) -> None:
    """Emulate the backend reporting exit for *record*.

    ``SessionClient.start`` is mocked in these tests, so ``close_session``
    has no process to stop and never fires ``on_exit`` by itself. Driving the
    callback is what the real backend does, and it is what removes the record
    from the shared registry.
    """
    if record is None:
        return
    client = record.client
    if client is not None:
        client.on_exit(0, None, 10)
    _pump(0.3)


def _cleanup(*windows: Any) -> None:
    """Close (then destroy) the windows so no backend process is left behind.

    ``destroy()`` does not emit ``close-request``, which is the path that
    reaps sessions — and the real-shell test would otherwise leak a shell.
    """
    for window in windows:
        if window is None or getattr(window, "_closing", False):
            continue
        try:
            window.close()
        except Exception:
            window.destroy()
    _pump(0.3)
    for window in windows:
        if window is not None and not getattr(window, "_closing", False):
            _destroy(window)
    _pump(0.15)


def _row_label_for(view: Any, entity_id: str) -> Gtk.Label | None:
    """Find the bound connection-name label for *entity_id* in a tree view."""
    for pos in range(view._selection_model.get_n_items()):
        item = view._get_item_at(pos)
        if item is None or item.entity.id != entity_id:
            continue
        row = view._get_row_widget(pos)
        if row is None:
            continue
        box = row.get_first_child()
        if not isinstance(box, Gtk.Box):
            continue
        child = box.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.Label) and child.has_css_class("connection-name"):
                return child
            child = child.get_next_sibling()
    return None


# ---------------------------------------------------------------------------
# Explode
# ---------------------------------------------------------------------------


@needs_display
def test_explode_moves_every_live_tab_into_its_own_window(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One window per live session, equal-sized, origin left tab-less."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 3)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        assert len(records) == 3
        assert len(_pages_in(window)) == 3

        window._explode_tabs()
        _pump(0.6)

        exploded = list(window._exploded_windows)
        assert len(exploded) == 3, "explode did not create one window per live tab"
        assert _pages_in(window) == [], "the origin kept tabs it should have exploded"

        area = window_layout.monitor_area_for(window)
        grid = window_layout.compute_grid(3, area[2], area[3])
        for index, detached in enumerate(exploded):
            assert detached._is_detached is True
            assert detached._explode_origin_window is window
            assert detached._explode_origin_order == index
            assert len(_pages_in(detached)) == 1
            # The no-tabs overlay must not be painted over the tab it received
            # (a transfer emits no page-count signal — regression, P2-12).
            assert detached._content_empty_state.get_visible() is False
            # Every window gets the same cell of the grid.
            assert tuple(detached.get_default_size()) == (grid.cell_width, grid.cell_height)
            # The session followed its tab.
            assert records[index].tab_page in _pages_in(detached)

        # Sessions were not restarted: same records, same count.
        manager = window._session_manager
        assert manager.session_count == 3
        assert {r.session_id for r in manager.get_all_sessions()} == {r.session_id for r in records}
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_explode_preserves_the_live_session_object(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The transfer reuses the page: record, client and page are untouched."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        record = _open_all(window)[0]
        client = record.client
        page = record.tab_page
        terminal = record.terminal_widget

        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)

        manager = window._session_manager
        assert manager.get_session(record.session_id) is record
        assert record.client is client
        assert record.tab_page is page
        assert record.terminal_widget is terminal
        assert manager.session_count == 1
        # The page now belongs to the detached window.
        detached = exploded[0]
        assert main_window_module._tab_page_root(page) is detached
        assert detached._owns_session(record) is True
        assert window._owns_session(record) is False
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_explode_keeps_a_real_shell_running(application: Adw.Application, tmp_path: Path) -> None:
    """End-to-end: a real local shell survives the explode untouched.

    The strongest form of "no reconnect, no respawn": the same backend
    process, still alive, still owned by the shared manager.
    """
    store = _store(tmp_path, 1)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        record = _open_all(window)[0]
        assert _pump_until(lambda: record.was_ready), "local shell never became ready"
        client = record.client
        assert client is not None
        process = client._process
        assert process is not None
        pid = process.pid

        window._explode_tabs()
        _pump(0.6)
        exploded = list(window._exploded_windows)

        manager = window._session_manager
        assert manager.get_session(record.session_id) is record
        assert record.client is client
        assert client.is_running, "the shell was stopped by the explode"
        assert process.poll() is None, "the shell process exited during the explode"
        os.kill(pid, 0)  # raises ProcessLookupError if the shell is gone
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_explode_leaves_disconnected_tabs_behind(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only tabs hosting a live session are worth exploding."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2, close_tab_on_exit=False)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        assert len(records) == 2
        # End one session: its tab stays open (close_tab_on_exit is off) but
        # it no longer hosts a live session.
        records[0].client.on_exit(0, None, 100)
        _pump(0.4)
        assert window._session_manager.session_count == 1
        assert len(_pages_in(window)) == 2

        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)

        assert len(exploded) == 1
        assert len(_pages_in(window)) == 1, "the disconnected tab should have stayed"
        assert _pages_in(exploded[0])[0] is records[1].tab_page
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_explode_without_live_sessions_does_nothing(
    application: Adw.Application, tmp_path: Path
) -> None:
    """A session-less window explodes nothing and creates nothing."""
    store = _store(tmp_path, 0)
    window = _open_window(application, store)
    window.present()
    _pump()
    try:
        window._tab_manager.append_page("placeholder")
        _pump(0.2)
        window._explode_tabs()
        _pump(0.4)
        assert window._exploded_windows == []
        assert len(_pages_in(window)) == 1
    finally:
        _cleanup(window)


# ---------------------------------------------------------------------------
# Ownership across windows
# ---------------------------------------------------------------------------


@needs_display
def test_closing_origin_keeps_exploded_sessions(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proposal #8 regression: exploding must outlive the origin window."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    # P2-13: survival across a window close is opt-in.
    store.config.settings.behavior.sessions_outlive_window = True
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        assert len(exploded) == 2

        window.close()
        _pump(0.6)

        manager = window._session_manager
        assert manager.session_count == 2, "closing the origin killed exploded sessions"
        for record in manager.get_all_sessions():
            assert record.client is not None
            assert any(detached._owns_session(record) for detached in exploded)
        for detached in exploded:
            assert len(_pages_in(detached)) == 1
        assert records[0].session_id in {r.session_id for r in manager.get_all_sessions()}
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_closing_exploded_window_kills_only_its_own_session(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reaping is per window: one closed detached window, one dead session."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        survivor = records[1]

        exploded[0].close()
        _pump(0.5)

        # The closed window reaped its own session and only its own.
        assert records[0].user_closed is True, "closing the window left its session running"
        assert records[1].user_closed is False, "closing one window reaped a neighbour"
        _reap(records[0])

        manager = window._session_manager
        assert manager.session_count == 1, "closing one window reaped too much"
        assert manager.get_session(survivor.session_id) is survivor
        assert exploded[1]._owns_session(survivor) is True
        assert exploded[0]._closing is True
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_moved_tab_survives_origin_close(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Move to New Window`` keeps the session alive (proposal #8 resolved)."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    # P2-13: survival across a window close is opt-in.
    store.config.settings.behavior.sessions_outlive_window = True
    window = _open_window(application, store)
    window.present()
    _pump()
    moved: Any = None
    try:
        record = _open_all(window)[0]
        page = record.tab_page
        client = record.client

        moved = _open_window(application, store, is_secondary=True)
        moved.present()
        # The user-facing path goes through the application's create_window().
        application.create_window = lambda: moved  # type: ignore[attr-defined]
        try:
            window._tab_manager.move_to_new_window(page)
        finally:
            delattr(application, "create_window")
        _pump(0.4)

        assert len(_pages_in(moved)) == 1
        assert _pages_in(window) == []

        window.close()
        _pump(0.6)

        manager = window._session_manager
        assert manager.session_count == 1, "closing the origin killed the moved session"
        assert manager.get_session(record.session_id) is record
        assert record.client is client
        assert record.user_closed is False
        assert moved._owns_session(record) is True
        assert record.tab_page is page
    finally:
        if hasattr(application, "create_window"):
            delattr(application, "create_window")
        _cleanup(moved, window)


@needs_display
def test_shared_manager_is_per_application_and_config_store(
    application: Adw.Application, tmp_path: Path
) -> None:
    """One manager per (application, config store) — never stale test state."""
    store_a = ConfigStore(tmp_path / "a.yml")
    store_b = ConfigStore(tmp_path / "b.yml")
    first = _open_window(application, store_a)
    second = _open_window(application, store_a)
    other = _open_window(application, store_b)
    try:
        assert first._session_manager is second._session_manager
        assert first._session_manager is not other._session_manager
    finally:
        _cleanup(first, second, other)


@needs_display
def test_closing_a_window_reaps_the_sessions_of_its_own_tabs(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window close terminates the sessions its tabs own — no orphans.

    This is the default and the expected behaviour: the only sessions that
    outlive a window are ones whose tabs were explicitly moved or exploded
    into a window that is still open (see the tests above).
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    window = _open_window(application, store)
    window.present()
    _pump()
    try:
        records = _open_all(window)
        assert window._session_manager.session_count == 2

        window.close()
        _pump(0.6)

        manager = window._session_manager
        for record in records:
            assert record.user_closed is True, "closing the window left a session running"
            _reap(record)
        assert manager.session_count == 0, "closing the window orphaned sessions"
    finally:
        _cleanup(window)


@needs_display
def test_sidebar_badge_follows_a_session_that_moved_away(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The origin's sidebar badge clears when an exploded session ends.

    Only the owning window gets the session callbacks, so the running state
    is fanned out separately — otherwise the origin would keep showing a
    connection as running forever (P2-12).
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1, close_tab_on_exit=False)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        record = _open_all(window)[0]
        tree_view = window._sidebar.tree_view
        _pump()
        label = _row_label_for(tree_view, record.connection_id)
        assert label is not None
        assert label.has_css_class("running"), "running session not marked in the sidebar"

        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)

        # The session ends while it lives in the detached window.
        record.client.on_exit(0, None, 100)
        _pump(0.4)

        label = _row_label_for(tree_view, record.connection_id)
        assert label is not None
        assert not label.has_css_class("running"), "stale running badge in the origin"
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_a_detached_window_closes_when_its_last_tab_goes(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exploded window exists for its session.

    When the session ends and "close tab on exit" takes the tab with it, the
    window has nothing left to show — it must close instead of sitting there
    with a "No sessions" background.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)  # close_tab_on_exit defaults to True
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        assert len(exploded) == 1
        detached = exploded[0]
        assert detached._tab_manager._tab_view.get_n_pages() == 1

        records[0].client.on_exit(0, None, 100)
        _pump(0.8)

        assert detached._tab_manager._tab_view.get_n_pages() == 0
        assert detached._closing is True, "the detached window stayed open with no tabs"
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_a_detached_window_survives_while_it_still_has_a_tab(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """...but not before: a kept tab keeps its window (and its recording)."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1, close_tab_on_exit=False)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        detached = exploded[0]

        records[0].client.on_exit(0, None, 100)
        _pump(0.6)

        assert detached._closing is False, "the window closed while its tab was kept"
        assert detached._tab_manager._tab_view.get_n_pages() == 1
    finally:
        _cleanup(*exploded, window)


# ---------------------------------------------------------------------------
# Gather
# ---------------------------------------------------------------------------


@needs_display
def test_gather_restores_tabs_in_explode_order(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gather is the exact reverse: same tabs, same order, sources closed."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 3)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        titles = [record.tab_page.get_title() for record in records]
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        assert len(exploded) == 3

        window._gather_windows()
        _pump(0.6)

        view_pages = _pages_in(window)
        assert len(view_pages) == 3, "gather did not restore every tab"
        assert [page.get_title() for page in view_pages] == titles
        assert window._content_empty_state.get_visible() is False
        assert window._exploded_windows == []
        assert window._explode_group_id is None
        for detached in exploded:
            assert detached._closing is True
            assert not any(w is detached for w in application.get_windows())
        # Sessions are untouched by a gather.
        assert window._session_manager.session_count == 3
        for record in window._session_manager.get_all_sessions():
            assert window._owns_session(record) is True
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_gather_falls_back_to_another_window_when_origin_is_gone(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the origin closed, gather lands in another non-detached window."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    # P2-13: the origin must stay alive long enough to be gathered from.
    store.config.settings.behavior.sessions_outlive_window = True
    window = _open_window(application, store)
    window.present()
    _pump()
    fallback = _open_window(application, store)
    fallback.present()
    _pump()
    exploded: list[Any] = []
    try:
        _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)

        window.close()
        _pump(0.6)

        fallback._gather_windows()
        _pump(0.6)

        assert len(_pages_in(fallback)) == 2, "gather did not restore the tabs"
        assert window._session_manager.session_count == 2
        for record in window._session_manager.get_all_sessions():
            assert fallback._owns_session(record) is True
        for detached in exploded:
            assert detached._closing is True
    finally:
        _cleanup(*exploded, fallback, window)


@needs_display
def test_gather_without_exploded_windows_does_nothing(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window that never exploded has nothing to gather."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    window = _open_window(application, store)
    window.present()
    _pump()
    try:
        _open_all(window)
        before = len(_pages_in(window))
        window._gather_windows()
        _pump(0.3)
        assert len(_pages_in(window)) == before
        assert window._session_manager.session_count == 1
    finally:
        _cleanup(window)


# ---------------------------------------------------------------------------
# Detached windows
# ---------------------------------------------------------------------------


@needs_display
def test_detached_window_hides_its_chrome(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No sidebar, no menu bar, no single-tab bar, faded chrome."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        detached = exploded[0]

        assert detached.split_view.get_show_sidebar() is False
        assert detached.menubar.get_visible() is False
        assert detached.tab_bar.get_visible() is False
        assert detached.has_css_class("pac-detached")
        # The origin keeps its full chrome.
        assert window.split_view.get_show_sidebar() is True
        assert window.menubar.get_visible() is True
        assert not window.has_css_class("pac-detached")
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_detached_window_persists_nothing(
    application: Adw.Application,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    session_file: Path,
) -> None:
    """No session save, no geometry save, no conflict polling, no UI-state write."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    # Restore is on, so a *normal* window would really write session.json.
    store.config.settings.behavior.restore_last_session = True
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    saved: list[str] = []
    geometries: list[str] = []
    monkeypatch.setattr(
        main_window_module.PacManagerWindow,
        "save_session",
        lambda self: saved.append(self._window_id),
    )
    monkeypatch.setattr(
        main_window_module.PacManagerWindow,
        "_save_window_geometry",
        lambda self: geometries.append(self._window_id),
    )
    try:
        record = _open_all(window)[0]
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        detached = exploded[0]
        detached_id = detached._window_id

        # A detached window must not poll for external config changes.
        assert detached._conflict_check_id is None
        # Hiding the sidebar programmatically must not persist UI state.
        assert detached._sidebar_visible is True
        assert store.config.settings.ui.window.sidebar_visible is True

        detached.close()
        _pump(0.5)

        assert detached_id not in saved, "a detached window saved its session"
        assert detached_id not in geometries, "a detached window saved its geometry"
        assert not session_file.exists(), "a detached window wrote session.json"
        # The session belonged to the detached window, so it is reaped with it.
        assert record.user_closed is True
        _reap(record)
        assert window._session_manager.session_count == 0
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_exploded_layout_is_saved_collapsed_under_the_origin(
    application: Adw.Application,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    session_file: Path,
) -> None:
    """The origin's saved layout includes the exploded tabs, in explode order."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    store.config.settings.behavior.restore_last_session = True
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    captured: list[tuple[str, list[Any]]] = []

    real_save = tab_view_module.TabViewManager.save_session

    def _capture(self: Any, window_id: str, additional: Any = None) -> None:
        captured.append((window_id, list(additional or [])))
        real_save(self, window_id, additional=additional)

    monkeypatch.setattr(tab_view_module.TabViewManager, "save_session", _capture)
    try:
        records = _open_all(window)
        titles = [record.tab_page.get_title() for record in records]
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)

        window.save_session()
        _pump(0.2)

        assert captured, "the origin did not save its session"
        window_id, additional = captured[-1]
        assert window_id == window._window_id
        assert len(additional) == 2, "exploded tabs were not saved collapsed"
        assert [page.get_title() for page, _ in additional] == titles

        # And the file really holds them under the origin's entry.
        data = json.loads(session_file.read_text())
        entry = next(w for w in data["windows"] if w["window_id"] == window._window_id)
        assert [tab["title"] for tab in entry["tabs"]] == titles
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_detached_window_can_be_reattached(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leaving detached mode restores the sidebar, menu and tab bar."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        detached = exploded[0]

        detached.set_detached_layout(False)
        _pump(0.2)

        assert detached._is_detached is False
        assert detached.split_view.get_show_sidebar() is True
        assert detached.menubar.get_visible() is True
        assert detached.tab_bar.get_visible() is True
        assert not detached.has_css_class("pac-detached")
    finally:
        _cleanup(*exploded, window)


# ---------------------------------------------------------------------------
# P2-13: "Keep Sessions in Other Windows" (off by default)
# ---------------------------------------------------------------------------


@needs_display
def test_default_is_off_and_the_main_window_close_reaps_everything(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off by default: closing the main window ends *every* session.

    Nothing may linger in a window the user did not ask for — including tabs
    that were exploded into windows of their own.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    assert store.config.settings.behavior.sessions_outlive_window is False
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)
        assert window._session_manager.session_count == 2

        window.close()
        _pump(0.6)

        manager = window._session_manager
        for record in records:
            assert record.user_closed is True, "a session survived the main window close"
            _reap(record)
        assert manager.session_count == 0, "sessions outlived the main window"
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_enabling_the_preference_lets_exploded_tabs_survive(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same flow with the preference on: the sessions live on."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 2)
    store.config.settings.behavior.sessions_outlive_window = True
    window = _open_window(application, store)
    window.present()
    _pump()
    exploded: list[Any] = []
    try:
        records = _open_all(window)
        window._explode_tabs()
        _pump(0.5)
        exploded = list(window._exploded_windows)

        window.close()
        _pump(0.6)

        manager = window._session_manager
        assert manager.session_count == 2
        for record in records:
            assert record.user_closed is False
            assert any(w._owns_session(record) for w in exploded)
    finally:
        _cleanup(*exploded, window)


@needs_display
def test_a_plain_secondary_window_reap_is_scoped(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with the preference off, an unrelated window close is scoped.

    Only the main window — or a window that spawned exploded windows — ends
    everything; a dedicated ``open_in: window`` window must not take the rest
    of the application's sessions down with it.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = _store(tmp_path, 1)
    assert store.config.settings.behavior.sessions_outlive_window is False
    primary = _open_window(application, store)
    primary.present()
    secondary = _open_window(application, store, is_secondary=True)
    secondary.present()
    _pump()
    try:
        conn = _connections(store)[0]
        primary._open_connection(conn)
        _pump(0.3)
        secondary._open_connection(conn)
        _pump(0.3)

        manager = primary._session_manager
        assert manager.session_count == 2
        records = manager.get_all_sessions()
        kept = next(r for r in records if primary._owns_session(r))
        dropped = next(r for r in records if secondary._owns_session(r))

        secondary.close()
        _pump(0.6)

        assert dropped.user_closed is True, "closing the window left its session running"
        assert kept.user_closed is False, "an unrelated window close reaped too much"
        _reap(dropped)
        assert manager.session_count == 1
        assert manager.get_session(kept.session_id) is kept
    finally:
        _cleanup(secondary, primary)


@needs_display
def test_preference_row_writes_the_setting(tmp_path: Path) -> None:
    """The Behavior → Tabs switch is bound to ``sessions_outlive_window``."""
    from pac_manager.ui.preferences import PreferencesWindow

    store = ConfigStore(tmp_path / "pac.yml")
    assert store.config.settings.behavior.sessions_outlive_window is False

    parent = Gtk.Window()
    prefs = PreferencesWindow(store, parent)
    try:
        row = prefs._sessions_outlive_window_row
        assert row.get_title() == "Keep Sessions in Other Windows"
        assert row.get_active() is False

        row.set_active(True)
        _pump(0.2)
        assert store.config.settings.behavior.sessions_outlive_window is True

        row.set_active(False)
        _pump(0.2)
        assert store.config.settings.behavior.sessions_outlive_window is False
    finally:
        prefs.close()
        parent.destroy()
        _pump(0.2)
