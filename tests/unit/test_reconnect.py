"""Tests for reconnect policy (P4-08)."""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

from pac_manager.core.model import (
    Connection,
    ConnectionOptions,
    ConnectionType,
    ReconnectPolicy,
)
from pac_manager.sessions import SessionManager, SessionRecord


def _uid() -> str:
    return uuid.uuid4().hex


def test_reconnect_policy_disabled_by_default() -> None:
    """Test that reconnect is disabled by default."""
    conn = Connection(
        id=_uid(),
        name="test",
        parent=None,
        type=ConnectionType.SSH,
        host="example.com",
    )
    assert conn.options.reconnect.enabled is False


def test_reconnect_policy_enabled() -> None:
    """Test that reconnect can be enabled."""
    conn = Connection(
        id=_uid(),
        name="test",
        parent=None,
        type=ConnectionType.SSH,
        host="example.com",
        options=ConnectionOptions(
            reconnect=ReconnectPolicy(enabled=True, max_attempts=3, backoff_ms=100)
        ),
    )
    assert conn.options.reconnect.enabled is True
    assert conn.options.reconnect.max_attempts == 3
    assert conn.options.reconnect.backoff_ms == 100


def test_reconnect_policy_only_on_exit_codes() -> None:
    """Test that reconnect can be limited to specific exit codes."""
    conn = Connection(
        id=_uid(),
        name="test",
        parent=None,
        type=ConnectionType.SSH,
        host="example.com",
        options=ConnectionOptions(
            reconnect=ReconnectPolicy(enabled=True, only_on_exit_codes=[1, 2, 255])
        ),
    )
    assert conn.options.reconnect.only_on_exit_codes == [1, 2, 255]


class TestSessionManagerReconnect:
    """Tests for SessionManager reconnect logic."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.conn_id = _uid()
        self.connection = Connection(
            id=self.conn_id,
            name="test-reconnect",
            parent=None,
            type=ConnectionType.LOCAL,  # Use LOCAL for simpler test
            options=ConnectionOptions(
                allow_local_commands=True,
                reconnect=ReconnectPolicy(enabled=True, max_attempts=3, backoff_ms=50),
            ),
        )

    def test_should_reconnect_disabled(self) -> None:
        """Test that reconnect is not attempted when disabled."""
        self.connection.options.reconnect.enabled = False

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.connection = self.connection
        record.reconnect_attempt = 0
        record.reconnect_cancelled = False

        assert manager._should_reconnect(record, 1, None) is False

    def test_should_reconnect_max_attempts_reached(self) -> None:
        """Test that reconnect stops after max attempts."""
        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.connection = self.connection
        record.connection_id = self.conn_id
        record.reconnect_attempt = 3  # Already at max
        record.reconnect_cancelled = False

        assert manager._should_reconnect(record, 1, None) is False

    def test_should_reconnect_cancelled(self) -> None:
        """Test that reconnect is not attempted when cancelled."""
        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.connection = self.connection
        record.reconnect_attempt = 0
        record.reconnect_cancelled = True  # User cancelled

        assert manager._should_reconnect(record, 1, None) is False

    def test_should_reconnect_exit_code_not_allowed(self) -> None:
        """Test that reconnect only happens for allowed exit codes."""
        self.connection.options.reconnect.only_on_exit_codes = [1, 255]

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.connection = self.connection
        record.connection_id = self.conn_id
        record.reconnect_attempt = 0
        record.reconnect_cancelled = False

        # Exit code 0 (success) should not trigger reconnect
        assert manager._should_reconnect(record, 0, None) is False

        # Exit code 1 should trigger reconnect
        assert manager._should_reconnect(record, 1, None) is True

        # Exit code 255 should trigger reconnect
        assert manager._should_reconnect(record, 255, None) is True

        # Exit code 2 (not in list) should not trigger reconnect
        assert manager._should_reconnect(record, 2, None) is False

    def test_should_reconnect_user_close_signal(self) -> None:
        """Test that user close signal prevents reconnect."""
        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.connection = self.connection
        record.reconnect_attempt = 0
        record.reconnect_cancelled = False

        assert manager._should_reconnect(record, 1, "close") is False

    def test_should_reconnect_allowed(self) -> None:
        """Test that reconnect is allowed for matching conditions."""
        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.connection = self.connection
        record.reconnect_attempt = 0
        record.reconnect_cancelled = False

        assert manager._should_reconnect(record, 1, None) is True
        assert manager._should_reconnect(record, 1, "error") is True


class TestReconnectCancellation:
    """Tests for cancelling reconnect."""

    def test_cancel_reconnect(self) -> None:
        """Test that cancel_reconnect marks session as cancelled."""
        conn_id = _uid()
        connection = Connection(
            id=conn_id,
            name="test",
            parent=None,
            type=ConnectionType.LOCAL,
        )

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.session_id = _uid()
        record.connection = connection
        record.reconnect_cancelled = False
        record.reconnect_timer_id = None

        # We can't easily test the timer cancellation without GLib,
        # but we can verify the flag is set
        manager._sessions[record.session_id] = record

        result = manager.cancel_reconnect(record.session_id)
        assert result is True
        assert record.reconnect_cancelled is True

    def test_cancel_reconnect_nonexistent(self) -> None:
        """Test that cancelling a non-existent session returns False."""
        manager = SessionManager()
        result = manager.cancel_reconnect("nonexistent")
        assert result is False


class TestReconnectState:
    """Tests for reconnect state tracking."""

    def test_session_record_reconnect_fields(self) -> None:
        """Test that SessionRecord has reconnect fields."""
        record = SessionRecord(
            session_id=_uid(),
            connection_id=_uid(),
            connection=MagicMock(),
            client=MagicMock(),
        )
        assert record.reconnect_attempt == 0
        assert record.reconnect_cancelled is False
        assert record.reconnect_timer_id is None

    def test_reconnect_attempt_incremented(self) -> None:
        """Test that reconnect attempt is incremented on each try."""
        conn_id = _uid()
        connection = Connection(
            id=conn_id,
            name="test",
            parent=None,
            type=ConnectionType.LOCAL,
            options=ConnectionOptions(
                reconnect=ReconnectPolicy(enabled=True, max_attempts=3, backoff_ms=10)
            ),
        )

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.session_id = _uid()
        record.connection = connection
        record.connection_id = conn_id
        record.reconnect_attempt = 0
        record.reconnect_cancelled = False
        record.reconnect_timer_id = None
        record.tab_page = None

        manager._sessions[record.session_id] = record

        with patch("pac_manager.sessions.GLib.timeout_add", return_value=1) as mock_add:
            with patch.object(manager, "open_connection", return_value=None):
                manager._schedule_reconnect(record)
            assert record.reconnect_attempt == 1
            assert record.reconnect_timer_id == 1
            assert mock_add.call_args.args[0] == 10

            with patch.object(manager, "open_connection", return_value=None):
                manager._schedule_reconnect(record)
            assert record.reconnect_attempt == 2
            assert mock_add.call_count == 2


class TestReconnectWithFakeClock:
    """Tests using a fake clock for deterministic timing."""

    @patch("pac_manager.sessions.GLib", None)
    def test_reconnect_uses_threading_timer(self) -> None:
        """Test that reconnect uses threading.Timer when GLib not available."""
        conn_id = _uid()
        connection = Connection(
            id=conn_id,
            name="test",
            parent=None,
            type=ConnectionType.LOCAL,
            options=ConnectionOptions(
                reconnect=ReconnectPolicy(enabled=True, max_attempts=3, backoff_ms=50)
            ),
        )

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.session_id = _uid()
        record.connection = connection
        record.connection_id = conn_id
        record.reconnect_attempt = 0
        record.reconnect_cancelled = False
        record.reconnect_timer_id = None
        record.tab_page = None

        manager._sessions[record.session_id] = record

        with patch("threading.Timer") as mock_timer:
            mock_timer_instance = MagicMock()
            mock_timer.return_value = mock_timer_instance
            manager._schedule_reconnect(record)

            mock_timer.assert_called_once()
            mock_timer_instance.start.assert_called_once()

    def test_execute_reconnect_calls_open_connection(self) -> None:
        """Test that _execute_reconnect calls open_connection."""
        conn_id = _uid()
        connection = Connection(
            id=conn_id,
            name="test",
            parent=None,
            type=ConnectionType.LOCAL,
            options=ConnectionOptions(
                reconnect=ReconnectPolicy(enabled=True, max_attempts=3, backoff_ms=50)
            ),
        )

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.session_id = _uid()
        record.connection = connection
        record.connection_id = conn_id
        record.reconnect_attempt = 1
        record.reconnect_cancelled = False
        record.reconnect_timer_id = None
        record.tab_page = None

        manager._sessions[record.session_id] = record

        new_record = MagicMock(spec=SessionRecord)
        new_record.reconnect_attempt = 0
        new_record.reconnect_cancelled = False

        with patch.object(manager, "open_connection", return_value=new_record) as mock_open:
            result = manager._execute_reconnect(record.session_id)

            mock_open.assert_called_once()
            # Should transfer reconnect state
            assert new_record.reconnect_attempt == 1
            assert new_record.reconnect_cancelled is False

            assert result is False  # Timer should not repeat

    def test_execute_reconnect_cancelled(self) -> None:
        """Test that _execute_reconnect respects cancelled flag."""
        conn_id = _uid()
        connection = Connection(
            id=conn_id,
            name="test",
            parent=None,
            type=ConnectionType.LOCAL,
        )

        manager = SessionManager()
        record = MagicMock(spec=SessionRecord)
        record.session_id = _uid()
        record.connection = connection
        record.connection_id = conn_id
        record.reconnect_attempt = 1
        record.reconnect_cancelled = True  # Cancelled
        record.reconnect_timer_id = None

        manager._sessions[record.session_id] = record

        with patch.object(manager, "open_connection") as mock_open:
            result = manager._execute_reconnect(record.session_id)

            mock_open.assert_not_called()
            assert result is False


class TestPendingReconnectLifecycle:
    """The reconnect timer must find its record after cleanup removed it.

    Regression (2026-12-30): ``_cleanup_session`` popped the dead record from
    ``_sessions`` before scheduling the timer, and ``_execute_reconnect`` only
    looked in ``_sessions`` — every automatic reconnect returned immediately
    and left the tab stuck on "Reconnecting..." forever.
    """

    def _connection(self, max_attempts: int = 2, backoff_ms: int = 10) -> Connection:
        return Connection(
            id=_uid(),
            name="reconnect",
            type=ConnectionType.LOCAL,
            options=ConnectionOptions(
                reconnect=ReconnectPolicy(
                    enabled=True,
                    max_attempts=max_attempts,
                    backoff_ms=backoff_ms,
                )
            ),
        )

    def test_cleanup_keeps_scheduled_record_reachable_by_timer(self) -> None:
        ended: list[SessionRecord] = []
        manager = SessionManager(on_session_ended=ended.append)
        conn = self._connection()
        record = SessionRecord(session_id="s1", connection_id=conn.id, connection=conn)
        manager._sessions[record.session_id] = record

        new_record = MagicMock(spec=SessionRecord)
        new_record.tab_page = None
        new_record.reconnect_attempt = 0
        new_record.reconnect_cancelled = False

        with patch("pac_manager.sessions.GLib.timeout_add", return_value=99) as mock_add:
            manager._cleanup_session(record.session_id, 1, None)
            assert manager.session_count == 0
            assert record.session_id not in manager._sessions
            assert manager._pending_reconnects[record.session_id] is record
            assert record.reconnect_attempt == 1
            assert record.reconnect_timer_id == 99
            assert ended == [], "a pending reconnect must not emit ended yet"
            mock_add.assert_called_once()
            assert mock_add.call_args.args[1] == manager._execute_reconnect
            assert mock_add.call_args.args[2] == record.session_id

        with patch.object(manager, "open_connection", return_value=new_record) as mock_open:
            assert manager._execute_reconnect(record.session_id) is False
            mock_open.assert_called_once_with(
                conn,
                tab_page=record.tab_page,
                terminal_widget=record.terminal_widget,
                config_store=None,
                cluster_id=None,
            )
            assert manager._pending_reconnects == {}
            assert new_record.reconnect_attempt == 1
            assert ended == []

    def test_failed_reconnect_retries_until_max_then_emits_ended(self) -> None:
        ended: list[SessionRecord] = []
        manager = SessionManager(on_session_ended=ended.append)
        conn = self._connection(max_attempts=2)
        record = SessionRecord(session_id="s1", connection_id=conn.id, connection=conn)

        with patch("pac_manager.sessions.GLib.timeout_add", return_value=1):
            manager._schedule_reconnect(record)
        assert record.reconnect_attempt == 1
        assert manager._pending_reconnects[record.session_id] is record

        # First attempt fails: reschedule rather than silently vanishing.
        with (
            patch.object(manager, "open_connection", return_value=None),
            patch("pac_manager.sessions.GLib.timeout_add", return_value=2) as mock_add,
        ):
            assert manager._execute_reconnect(record.session_id) is False
            mock_add.assert_called_once()
        assert record.reconnect_attempt == 2
        assert manager._pending_reconnects[record.session_id] is record
        assert record.error_message is None
        assert ended == []

        # Last attempt fails: report the failure and emit ended exactly once.
        with (
            patch.object(manager, "open_connection", return_value=None),
            patch("pac_manager.sessions.GLib.timeout_add") as mock_add,
        ):
            assert manager._execute_reconnect(record.session_id) is False
            mock_add.assert_not_called()
        assert manager._pending_reconnects == {}
        assert record.error_message == "Reconnect failed after 2 attempts"
        assert ended == [record]

    def test_cancel_removes_pending_reconnect_and_its_timer(self) -> None:
        manager = SessionManager()
        page1, page2 = object(), object()
        terminal1, terminal2 = object(), object()
        first = SessionRecord(session_id="s1", connection_id=_uid(), connection=MagicMock())
        first.tab_page, first.terminal_widget = page1, terminal1
        second = SessionRecord(session_id="s2", connection_id=_uid(), connection=MagicMock())
        second.tab_page, second.terminal_widget = page2, terminal2

        with patch("pac_manager.sessions.GLib.timeout_add", side_effect=[11, 22]):
            manager._schedule_reconnect(first)
            manager._schedule_reconnect(second)
        assert set(manager._pending_reconnects) == {"s1", "s2"}

        with patch("pac_manager.sessions.GLib.source_remove") as mock_remove:
            assert manager.cancel_reconnects_for_page(page1) == 1
            assert first.reconnect_cancelled is True
            assert first.reconnect_timer_id is None
            assert list(manager._pending_reconnects) == ["s2"]

            assert manager.cancel_reconnects_for_page(object()) == 0
            assert manager.cancel_reconnects_for_terminal(terminal2) == 1
            assert second.reconnect_cancelled is True
            assert manager._pending_reconnects == {}
            assert [c.args for c in mock_remove.call_args_list] == [
                (11,),
                (22,),
            ]

    def test_close_all_sessions_cancels_pending_reconnects(self) -> None:
        manager = SessionManager()
        record = SessionRecord(session_id="s1", connection_id=_uid(), connection=MagicMock())
        with patch("pac_manager.sessions.GLib.timeout_add", return_value=5):
            manager._schedule_reconnect(record)
        with patch("pac_manager.sessions.GLib.source_remove") as mock_remove:
            manager.close_all_sessions()
        assert manager._pending_reconnects == {}
        assert record.reconnect_cancelled is True
        mock_remove.assert_called_once_with(5)
