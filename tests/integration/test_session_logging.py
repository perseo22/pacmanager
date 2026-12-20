"""Integration tests for session logging (P4-10)."""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

import pytest

from pac_manager import constants
from pac_manager.core.config import ConfigStore
from pac_manager.core.log_rules import LogContext, resolve_log_path
from pac_manager.core.model import (
    Connection,
    ConnectionOptions,
    ConnectionType,
    LoggingOverrides,
)
from pac_manager.sessions import SessionManager


def _uid() -> str:
    return uuid.uuid4().hex


def test_resolve_log_path_basic() -> None:
    """Test basic log path resolution."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_dir = Path(tmpdir)
        pattern = "%n_%Y%m%d_%H%M%S.log"
        context = LogContext(
            name="test-conn",
            group="test-group",
            host="example.com",
            user="testuser",
            type="ssh",
            connection_id="abc123",
        )

        log_path = resolve_log_path(log_dir, pattern, context=context)
        assert log_path.parent == log_dir
        assert log_path.name.startswith("test-conn_")
        assert log_path.name.endswith(".log")


def test_resolve_log_path_collision() -> None:
    """Test log path collision handling."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_dir = Path(tmpdir)
        pattern = "test.log"
        context = LogContext(
            name="test",
            group="test",
            host="example.com",
            user="user",
            type="ssh",
            connection_id="abc123",
        )

        # First path
        path1 = resolve_log_path(log_dir, pattern, context=context)
        path1.write_text("first")

        # Second path should get _1 suffix
        path2 = resolve_log_path(log_dir, pattern, context=context)
        assert path2 != path1
        assert path2.name == "test_1.log"


def test_session_manager_build_log_config_disabled_is_scratch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recording is always on (P3-14): "logging off" now means a scratch file.

    There is no longer a way to have *no* recording; the only choice is whether
    it is disposable (scratch, deleted with the tab) or kept (written straight
    into the configured log folder).
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setattr(constants, "scratch_logs_dir", lambda: Path(tmpdir) / "scratch")
        config_path = Path(tmpdir) / "config.yml"
        config_store = ConfigStore(config_path)
        config_store.load()

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="test-conn",
            parent=None,
            type=ConnectionType.SSH,
            host="example.com",
            logging=LoggingOverrides(enabled=False),
            options=ConnectionOptions(allow_local_commands=True),
        )

        manager = SessionManager(config_store=config_store)
        log_config, scratch = manager._build_log_config(connection, None, config_store, "sess1")

        assert log_config.enabled is True
        assert scratch is True
        assert log_config.path == str(Path(tmpdir) / "scratch" / "sess1.log")
        # "No matter the size": a scratch recording is never rotated.
        assert log_config.rotate_size_mb == 0


def test_session_manager_build_log_config_connection_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection logging override writes straight into the log folder."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setattr(constants, "scratch_logs_dir", lambda: Path(tmpdir) / "scratch")
        config_path = Path(tmpdir) / "config.yml"
        config_store = ConfigStore(config_path)
        config_store.load()
        config_store.config.settings.logging.enabled = False
        config_store.config.settings.logging.directory = str(tmpdir) + "/logs"
        config_store.config.settings.logging.filename_pattern = "%n_%Y%m%d_%H%M%S.log"

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="test-conn",
            parent=None,
            type=ConnectionType.SSH,
            host="example.com",
            logging=LoggingOverrides(enabled=True),
            options=ConnectionOptions(allow_local_commands=True),
        )

        manager = SessionManager(config_store=config_store)

        # Need a profile for log context
        from pac_manager.core.profiles import resolve as resolve_profile

        config_store.add_connection(connection)
        profile = resolve_profile(config_store.config, connection.id)

        log_config, scratch = manager._build_log_config(connection, profile, config_store, "sess1")

        assert log_config.enabled is True
        assert scratch is False
        assert log_config.path != ""
        assert "test-conn_" in log_config.path


def test_session_manager_build_log_config_global_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Global logging keeps the recording when the connection doesn't override."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setattr(constants, "scratch_logs_dir", lambda: Path(tmpdir) / "scratch")
        config_path = Path(tmpdir) / "config.yml"
        config_store = ConfigStore(config_path)
        config_store.load()
        config_store.config.settings.logging.enabled = True
        config_store.config.settings.logging.directory = str(tmpdir) + "/logs"
        config_store.config.settings.logging.filename_pattern = "%n_%Y%m%d_%H%M%S.log"

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="test-conn",
            parent=None,
            type=ConnectionType.SSH,
            host="example.com",
            logging=LoggingOverrides(enabled=False),  # Not explicitly disabled
            options=ConnectionOptions(allow_local_commands=True),
        )

        manager = SessionManager(config_store=config_store)

        from pac_manager.core.profiles import resolve as resolve_profile

        config_store.add_connection(connection)
        profile = resolve_profile(config_store.config, connection.id)

        log_config, scratch = manager._build_log_config(connection, profile, config_store, "sess1")

        assert log_config.enabled is True
        assert scratch is False
        assert log_config.path != ""
        assert "test-conn_" in log_config.path


def test_session_manager_log_path_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that log path is properly resolved with context variables."""
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setattr(constants, "scratch_logs_dir", lambda: Path(tmpdir) / "scratch")
        config_path = Path(tmpdir) / "config.yml"
        config_store = ConfigStore(config_path)
        config_store.load()
        config_store.config.settings.logging.enabled = True
        config_store.config.settings.logging.directory = str(tmpdir) + "/logs"
        config_store.config.settings.logging.filename_pattern = "%n_%h_%u_%Y%m%d.log"

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="my-server",
            parent=None,
            type=ConnectionType.SSH,
            host="server.example.com",
            user="admin",
            logging=LoggingOverrides(enabled=True),
            options=ConnectionOptions(allow_local_commands=True),
        )

        manager = SessionManager(config_store=config_store)

        from pac_manager.core.profiles import resolve as resolve_profile

        config_store.add_connection(connection)
        profile = resolve_profile(config_store.config, connection.id)

        log_config, scratch = manager._build_log_config(connection, profile, config_store, "sess1")

        assert log_config.enabled is True
        assert scratch is False
        assert "my-server" in log_config.path
        assert "server.example.com" in log_config.path
        assert "admin" in log_config.path


def test_session_manager_log_path_unwritable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unwritable log directory falls back to a scratch recording.

    Recording is always on (P3-14), so a failure to reach the configured folder
    must not silently drop the session's transcript — it degrades to the
    disposable file instead.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        monkeypatch.setattr(constants, "scratch_logs_dir", lambda: Path(tmpdir) / "scratch")
        config_path = Path(tmpdir) / "config.yml"
        config_store = ConfigStore(config_path)
        config_store.load()
        config_store.config.settings.logging.enabled = True
        config_store.config.settings.logging.directory = "/root/unwritable"  # No permission
        config_store.config.settings.logging.filename_pattern = "%n.log"

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="test-conn",
            parent=None,
            type=ConnectionType.SSH,
            host="example.com",
            logging=LoggingOverrides(enabled=True),
            options=ConnectionOptions(allow_local_commands=True),
        )

        manager = SessionManager(config_store=config_store)

        from pac_manager.core.profiles import resolve as resolve_profile

        config_store.add_connection(connection)
        profile = resolve_profile(config_store.config, connection.id)

        log_config, scratch = manager._build_log_config(connection, profile, config_store, "sess1")

        # Path resolution failed, but recording still happens — in scratch.
        assert log_config.enabled is True
        assert scratch is True
        assert log_config.path.endswith(".log")


def test_session_manager_toggle_logging_off() -> None:
    """Test toggle_logging disables logging."""
    with tempfile.TemporaryDirectory() as tmpdir:
        config_path = Path(tmpdir) / "config.yml"
        config_store = ConfigStore(config_path)
        config_store.load()

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="test-conn",
            parent=None,
            type=ConnectionType.SSH,
            host="example.com",
            logging=LoggingOverrides(enabled=True),
            options=ConnectionOptions(allow_local_commands=True),
        )

        manager = SessionManager(config_store=config_store)

        # Create a mock session record
        from pac_manager.backends.client import SessionClient
        from pac_manager.sessions import SessionRecord

        record = SessionRecord(
            session_id="test-session",
            connection_id=connection.id,
            connection=connection,
            client=SessionClient(),
            log_path="/tmp/test.log",
            log_enabled=True,
        )
        manager._sessions["test-session"] = record

        # Toggle off
        result = manager.toggle_logging("test-session")
        assert result is True
        assert record.log_enabled is False
        assert record.log_path is None


def test_session_manager_toggle_logging_not_found() -> None:
    """Test toggle_logging with non-existent session."""
    manager = SessionManager()
    result = manager.toggle_logging("nonexistent")
    assert result is False


def test_session_manager_open_log_folder() -> None:
    """Test open_log_folder with valid log path."""
    with tempfile.TemporaryDirectory() as tmpdir:
        log_file = Path(tmpdir) / "test.log"
        log_file.write_text("test")

        manager = SessionManager()

        from pac_manager.core.model import Connection, ConnectionOptions, ConnectionType
        from pac_manager.sessions import SessionRecord

        conn_id = uuid.uuid4().hex
        connection = Connection(
            id=conn_id,
            name="test-conn",
            parent=None,
            type=ConnectionType.SSH,
            host="example.com",
            options=ConnectionOptions(allow_local_commands=True),
        )

        record = SessionRecord(
            session_id="test-session",
            connection_id=connection.id,
            connection=connection,
            client=__import__(
                "pac_manager.backends.client", fromlist=["SessionClient"]
            ).SessionClient(),
            log_path=str(log_file),
            log_enabled=True,
        )
        manager._sessions["test-session"] = record

        # Note: xdg-open won't work in test environment, but we can test the logic
        # by checking that it returns True for existing path
        # In real usage, it would call xdg-open
        import subprocess

        with pytest.MonkeyPatch().context() as mp:
            mp.setattr(subprocess, "Popen", lambda *args, **kwargs: None)
            result = manager.open_log_folder("test-session")
            assert result is True


def test_session_manager_open_log_folder_not_found() -> None:
    """Test open_log_folder with non-existent log file."""
    manager = SessionManager()

    from pac_manager.core.model import Connection, ConnectionOptions, ConnectionType
    from pac_manager.sessions import SessionRecord

    conn_id = uuid.uuid4().hex
    connection = Connection(
        id=conn_id,
        name="test-conn",
        parent=None,
        type=ConnectionType.SSH,
        host="example.com",
        options=ConnectionOptions(allow_local_commands=True),
    )

    record = SessionRecord(
        session_id="test-session",
        connection_id=connection.id,
        connection=connection,
        client=__import__(
            "pac_manager.backends.client", fromlist=["SessionClient"]
        ).SessionClient(),
        log_path="/nonexistent/path/test.log",
        log_enabled=True,
    )
    manager._sessions["test-session"] = record

    result = manager.open_log_folder("test-session")
    assert result is False


def test_session_manager_open_log_folder_no_path() -> None:
    """Test open_log_folder with no log path."""
    manager = SessionManager()

    from pac_manager.core.model import Connection, ConnectionOptions, ConnectionType
    from pac_manager.sessions import SessionRecord

    conn_id = uuid.uuid4().hex
    connection = Connection(
        id=conn_id,
        name="test-conn",
        parent=None,
        type=ConnectionType.SSH,
        host="example.com",
        options=ConnectionOptions(allow_local_commands=True),
    )

    record = SessionRecord(
        session_id="test-session",
        connection_id=connection.id,
        connection=connection,
        client=__import__(
            "pac_manager.backends.client", fromlist=["SessionClient"]
        ).SessionClient(),
        log_path=None,
        log_enabled=False,
    )
    manager._sessions["test-session"] = record

    result = manager.open_log_folder("test-session")
    assert result is False
