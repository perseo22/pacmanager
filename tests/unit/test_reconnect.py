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
