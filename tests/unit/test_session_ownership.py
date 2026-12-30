"""Unit tests for application-level session ownership and routing (P2-12).

GTK-free: the ownership rules are plain object plumbing, so they are pinned
down with fakes here and with real windows in ``tests/gui``.

* a session belongs to the window that shows its tab — the tab page's root
  wins, because it follows the page across window transfers;
* UI callbacks are routed to that owner, with the constructor callback as the
  fallback for standalone managers (the existing unit/integration tests);
* running-state changes fan out to *every* window, so a sidebar badge never
  goes stale when its session moved elsewhere;
* the shared manager is cached per (application, config store).
"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pac_manager.sessions import (
    SessionManager,
    SessionRecord,
    reset_shared_session_managers,
    shared_session_manager,
    tab_page_owner,
)


class FakeChild:
    """Stands in for an ``Adw.TabPage``'s child widget."""

    def __init__(self, root: Any) -> None:
        self._root = root

    def get_root(self) -> Any:
        return self._root


class FakePage:
    """Stands in for an ``AdwTabPage``.

    ``AdwTabPage`` is *not* a widget: it has ``get_child()`` but no
    ``get_root()``, which is why the owner is reached through the child.
    """

    def __init__(self, root: Any) -> None:
        self._root = root

    def get_child(self) -> Any:
        return None if self._root is None else FakeChild(self._root)


class WidgetPage:
    """A page that *is* a widget (has ``get_root``) — the other resolution path."""

    def __init__(self, root: Any) -> None:
        self._root = root

    def get_root(self) -> Any:
        return self._root


class FakeWindow:
    """Records the session callbacks it receives."""

    def __init__(self) -> None:
        self.started: list[Any] = []
        self.ended: list[Any] = []
        self.connected: list[Any] = []
        self.errors: list[tuple[Any, str, str]] = []
        self.running: list[tuple[Any, bool]] = []

    def _on_session_started(self, record: Any) -> None:
        self.started.append(record)

    def _on_session_ended(self, record: Any) -> None:
        self.ended.append(record)

    def _on_session_connected(self, record: Any) -> None:
        self.connected.append(record)

    def _on_session_error(self, record: Any, code: str, message: str) -> None:
        self.errors.append((record, code, message))

    def _on_session_running_changed(self, record: Any, running: bool) -> None:
        self.running.append((record, running))


class FakeStore:
    """The little bit of ``ConfigStore`` a ``SessionManager`` constructor reads."""

    def __init__(self) -> None:
        self.path = Path("/tmp/fake-pac.yml")
        self.config = SimpleNamespace(
            settings=SimpleNamespace(secrets=SimpleNamespace(backend="auto"))
        )


def _record(tab_page: Any = None, owner: Any = None) -> SessionRecord:
    from pac_manager.core.model import Connection, ConnectionType

    connection_id = uuid.uuid4().hex
    return SessionRecord(
        session_id="s1",
        connection_id=connection_id,
        connection=Connection(id=connection_id, name="c", type=ConnectionType.LOCAL),
        tab_page=tab_page,
        owner_window=owner,
    )


# ---------------------------------------------------------------------------
# Owner resolution
# ---------------------------------------------------------------------------


def test_owner_comes_from_the_page_child_root() -> None:
    window = FakeWindow()
    assert tab_page_owner(FakePage(window)) is window


def test_owner_comes_from_a_widget_page_root() -> None:
    window = FakeWindow()
    assert tab_page_owner(WidgetPage(window)) is window


def test_owner_is_none_for_a_stub_page() -> None:
    assert tab_page_owner(object()) is None
    assert tab_page_owner(None) is None


def test_resolve_owner_falls_back_to_the_recorded_owner() -> None:
    manager = SessionManager()
    owner = FakeWindow()
    record = _record(tab_page=object(), owner=owner)
    assert manager.resolve_owner(record) is owner


def test_resolve_owner_prefers_the_page_root() -> None:
    manager = SessionManager()
    page_owner = FakeWindow()
    stale_owner = FakeWindow()
    record = _record(tab_page=FakePage(page_owner), owner=stale_owner)
    assert manager.resolve_owner(record) is page_owner


def test_explicit_resolver_wins() -> None:
    chosen = FakeWindow()
    manager = SessionManager(owner_resolver=lambda record: chosen)
    assert manager.resolve_owner(_record(tab_page=FakePage(FakeWindow()))) is chosen


def test_broken_resolver_falls_back() -> None:
    def boom(_record: Any) -> Any:
        raise RuntimeError("nope")

    manager = SessionManager(owner_resolver=boom)
    owner = FakeWindow()
    assert manager.resolve_owner(_record(tab_page=FakePage(owner), owner=owner)) is owner


# ---------------------------------------------------------------------------
# Callback routing
# ---------------------------------------------------------------------------


def test_callbacks_route_to_the_owning_window() -> None:
    manager = SessionManager()
    owner = FakeWindow()
    other = FakeWindow()
    record = _record(tab_page=FakePage(owner))

    manager._emit("started", record)
    manager._emit("connected", record)
    manager._emit("ended", record)
    manager._emit("error", record, "boom", "detail")

    assert owner.started == [record]
    assert owner.connected == [record]
    assert owner.ended == [record]
    assert owner.errors == [(record, "boom", "detail")]
    assert other.started == []


def test_standalone_manager_uses_its_constructor_callback() -> None:
    seen: list[Any] = []
    manager = SessionManager(on_session_started=seen.append)
    record = _record()  # no page, no owner

    manager._emit("started", record)
    assert seen == [record]


def test_owner_wins_over_the_constructor_callback() -> None:
    seen: list[Any] = []
    manager = SessionManager(on_session_started=seen.append)
    owner = FakeWindow()
    record = _record(tab_page=FakePage(owner))

    manager._emit("started", record)
    assert owner.started == [record]
    assert seen == []


def test_a_failing_owner_callback_does_not_reach_the_fallback() -> None:
    class Broken(FakeWindow):
        def _on_session_started(self, record: Any) -> None:
            raise RuntimeError("boom")

    seen: list[Any] = []
    manager = SessionManager(on_session_started=seen.append)
    record = _record(tab_page=FakePage(Broken()))

    manager._emit("started", record)
    assert seen == [], "the fallback must not double-report a failed owner"


def test_running_state_fans_out_to_every_listener() -> None:
    manager = SessionManager()
    first = FakeWindow()
    second = FakeWindow()
    manager.add_ui_listener(first)
    manager.add_ui_listener(first)  # idempotent
    manager.add_ui_listener(second)
    record = _record()

    manager._emit("started", record)
    manager._emit("ended", record)

    assert first.running == [(record, True), (record, False)]
    assert second.running == [(record, True), (record, False)]


def test_remove_ui_listener() -> None:
    manager = SessionManager()
    listener = FakeWindow()
    manager.add_ui_listener(listener)
    manager.remove_ui_listener(listener)
    manager.remove_ui_listener(listener)  # no-op
    manager._emit("started", _record())
    assert listener.running == []


def test_a_broken_listener_does_not_break_the_others() -> None:
    class Broken(FakeWindow):
        def _on_session_running_changed(self, record: Any, running: bool) -> None:
            raise RuntimeError("boom")

    manager = SessionManager()
    good = FakeWindow()
    manager.add_ui_listener(Broken())
    manager.add_ui_listener(good)
    record = _record()

    manager._emit("started", record)
    assert good.running == [(record, True)]


# ---------------------------------------------------------------------------
# The shared-manager cache
# ---------------------------------------------------------------------------


def test_shared_manager_is_keyed_by_application_and_store() -> None:
    reset_shared_session_managers()
    app = object()
    store_a = FakeStore()
    store_b = FakeStore()
    try:
        first = shared_session_manager(app, store_a)
        assert shared_session_manager(app, store_a) is first
        # A different config store on the same application is a different
        # manager: module-scoped test fixtures rely on this.
        assert shared_session_manager(app, store_b) is not first
        # ... and so is a different application.
        assert shared_session_manager(object(), store_a) is not first
    finally:
        reset_shared_session_managers()


def test_shared_manager_has_no_constructor_callbacks() -> None:
    reset_shared_session_managers()
    app = object()
    try:
        manager = shared_session_manager(app, None)
        assert manager._on_session_started is None
        assert manager._on_session_ended is None
    finally:
        reset_shared_session_managers()


# ---------------------------------------------------------------------------
# Error routing (no constructor callback on the shared manager)
# ---------------------------------------------------------------------------


def test_runtime_error_routes_to_exact_record_without_constructor_callback() -> None:
    """_notify_error must not early-return when ``_on_session_error`` is unset.

    The shared manager has no constructor callbacks and routes through
    ``_emit``; gating on ``self._on_session_error`` silently dropped every
    runtime backend error. Lookup is by session id so split panes sharing one
    connection mark only the session that actually errored.
    """
    manager = SessionManager()
    owner = FakeWindow()
    page = FakePage(owner)
    first = _record(tab_page=page)
    first.session_id = "s1"
    second = _record(tab_page=page)
    second.session_id = "s2"
    second.connection_id = first.connection_id
    second.connection = first.connection
    manager._sessions[first.session_id] = first
    manager._sessions[second.session_id] = second

    manager._notify_error(first.connection_id, "backend_error", "boom", session_id="s2")

    assert second.error_message == "boom"
    assert first.error_message is None
    assert owner.errors == [(second, "backend_error", "boom")]

    # An error for an already-gone session must not fall back to another
    # session of the same connection.
    manager._notify_error(first.connection_id, "late", "late", session_id="gone")
    assert first.error_message is None
    assert owner.errors == [(second, "backend_error", "boom")]


def test_open_failure_error_is_stashed_for_take_open_error() -> None:
    manager = SessionManager()
    manager._notify_error("conn-1", "start_failed", "no such binary")
    assert manager.take_open_error("conn-1") == "no such binary"
    assert manager.take_open_error("conn-1") is None
