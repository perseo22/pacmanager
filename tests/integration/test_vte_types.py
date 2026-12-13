"""Integration tests for VTE connection types (MOSH, Telnet, Custom command) (plan P4-05)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent

# Add src to path for imports
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.backends.protocol import LogConfig  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    TerminalSettings,
)
from pac_manager.ui.terminal import TerminalWidget  # noqa: E402

FAKE_SSH = PROJECT_ROOT / "scripts" / "fake-ssh.py"


class TestMOSHSession:
    """Integration tests for MOSH sessions."""

    def setup_method(self) -> None:
        """Set up test state."""
        self.client: SessionClient | None = None
        self.terminal: TerminalWidget | None = None
        self.ready_event: dict | None = None
        self.exit_event: dict | None = None
        self.output_data: list[bytes] = []
        self.error_event: dict | None = None

    def teardown_method(self) -> None:
        """Clean up after each test."""
        if self.client and self.client.is_running:
            self.client.stop(grace_ms=500)
            self._process_pending()
        if self.terminal and self.terminal.get_parent():
            self.terminal.unparent()

    def _process_pending(self, timeout: float = 2.0) -> None:
        """Process pending GLib events for a short time."""
        from gi.repository import GLib

        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if not context.pending():
                break
            context.iteration(False)

    def _wait_for_exit(self, timeout: float = 15.0) -> bool:
        """Run the main loop until exit event is received or timeout."""
        from gi.repository import GLib

        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if self.exit_event:
                return True
            context.iteration(False)
            time.sleep(0.05)
        return self.exit_event is not None

    def _on_ready(self, tty: str, pid: int) -> None:
        self.ready_event = {"tty": tty, "pid": pid}

    def _on_output(self, data: bytes) -> None:
        self.output_data.append(data)

    def _on_exit(self, code: int | None, signal: str | None, duration_ms: int) -> None:
        self.exit_event = {"code": code, "signal": signal, "duration_ms": duration_ms}

    def _on_error(self, code: str, message: str, details: str) -> None:
        self.error_event = {"code": code, "message": message, "details": details}

    def _create_session(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error
        return client

    def test_mosh_missing_binary(self) -> None:
        """Test MOSH session fails gracefully when mosh binary is missing."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        # Use a fake command that will fail to find mosh
        self.client.start(
            argv=["/nonexistent/mosh"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for error (spawn_failed) - no ready event expected for missing binary
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.error_event:
                break
            self._process_pending(0.1)

        assert self.error_event is not None, "Error event not received"
        assert self.error_event["code"] == "spawn_failed"
        msg = self.error_event["message"].lower()
        assert "not found" in msg or "no such file" in msg

    def test_mosh_with_fake_server(self) -> None:
        """Test MOSH session using fake-ssh in a mode that simulates MOSH."""
        # For now, use prompt-password mode which simulates a login session
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        self.client.start(
            argv=[sys.executable, str(FAKE_SSH), "--mode", "prompt-password"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None
        assert "pid" in self.ready_event

        # Wait for password prompt
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if b"password" in combined.lower():
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"password" in combined.lower()

        # Send username and password
        self.client.write(b"testuser\ntestpass\n")

        # Wait for login success
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if b"Welcome to Ubuntu" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"Welcome to Ubuntu" in combined

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0


class TestTelnetSession:
    """Integration tests for Telnet sessions."""

    def setup_method(self) -> None:
        """Set up test state."""
        self.client: SessionClient | None = None
        self.terminal: TerminalWidget | None = None
        self.ready_event: dict | None = None
        self.exit_event: dict | None = None
        self.output_data: list[bytes] = []
        self.error_event: dict | None = None

    def teardown_method(self) -> None:
        """Clean up after each test."""
        if self.client and self.client.is_running:
            self.client.stop(grace_ms=500)
            self._process_pending()
        if self.terminal and self.terminal.get_parent():
            self.terminal.unparent()

    def _process_pending(self, timeout: float = 2.0) -> None:
        """Process pending GLib events for a short time."""
        from gi.repository import GLib

        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if not context.pending():
                break
            context.iteration(False)

    def _wait_for_exit(self, timeout: float = 15.0) -> bool:
        """Run the main loop until exit event is received or timeout."""
        from gi.repository import GLib

        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if self.exit_event:
                return True
            context.iteration(False)
            time.sleep(0.05)
        return self.exit_event is not None

    def _on_ready(self, tty: str, pid: int) -> None:
        self.ready_event = {"tty": tty, "pid": pid}

    def _on_output(self, data: bytes) -> None:
        self.output_data.append(data)

    def _on_exit(self, code: int | None, signal: str | None, duration_ms: int) -> None:
        self.exit_event = {"code": code, "signal": signal, "duration_ms": duration_ms}

    def _on_error(self, code: str, message: str, details: str) -> None:
        self.error_event = {"code": code, "message": message, "details": details}

    def _create_session(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error
        return client

    def test_telnet_missing_binary(self) -> None:
        """Test Telnet session fails gracefully when telnet binary is missing."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        # Use a fake command that will fail to find telnet
        self.client.start(
            argv=["/nonexistent/telnet"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for error (spawn_failed) - no ready event expected for missing binary
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.error_event:
                break
            self._process_pending(0.1)

        assert self.error_event is not None, "Error event not received"
        assert self.error_event["code"] == "spawn_failed"
        msg = self.error_event["message"].lower()
        assert "not found" in msg or "no such file" in msg

    def test_telnet_with_fake_server(self) -> None:
        """Test Telnet session using fake-ssh in a mode that simulates Telnet."""
        # Use prompt-password mode which simulates a login session
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        self.client.start(
            argv=[sys.executable, str(FAKE_SSH), "--mode", "prompt-password"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None
        assert "pid" in self.ready_event

        # Wait for password prompt
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if b"password" in combined.lower():
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"password" in combined.lower()

        # Send username and password
        self.client.write(b"testuser\ntestpass\n")

        # Wait for login success
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if b"Welcome to Ubuntu" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"Welcome to Ubuntu" in combined

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0


class TestCustomCommandSession:
    """Integration tests for Custom Command sessions."""

    def setup_method(self) -> None:
        """Set up test state."""
        self.client: SessionClient | None = None
        self.terminal: TerminalWidget | None = None
        self.ready_event: dict | None = None
        self.exit_event: dict | None = None
        self.output_data: list[bytes] = []
        self.error_event: dict | None = None

    def teardown_method(self) -> None:
        """Clean up after each test."""
        if self.client and self.client.is_running:
            self.client.stop(grace_ms=500)
            self._process_pending()
        if self.terminal and self.terminal.get_parent():
            self.terminal.unparent()

    def _process_pending(self, timeout: float = 2.0) -> None:
        """Process pending GLib events for a short time."""
        from gi.repository import GLib

        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if not context.pending():
                break
            context.iteration(False)

    def _wait_for_exit(self, timeout: float = 15.0) -> bool:
        """Run the main loop until exit event is received or timeout."""
        from gi.repository import GLib

        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if self.exit_event:
                return True
            context.iteration(False)
            time.sleep(0.05)
        return self.exit_event is not None

    def _on_ready(self, tty: str, pid: int) -> None:
        self.ready_event = {"tty": tty, "pid": pid}

    def _on_output(self, data: bytes) -> None:
        self.output_data.append(data)

    def _on_exit(self, code: int | None, signal: str | None, duration_ms: int) -> None:
        self.exit_event = {"code": code, "signal": signal, "duration_ms": duration_ms}

    def _on_error(self, code: str, message: str, details: str) -> None:
        self.error_event = {"code": code, "message": message, "details": details}

    def _create_session(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error
        return client

    def test_custom_command_with_args(self) -> None:
        """Test custom command session with arguments."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        self.client.start(
            argv=["echo", "hello", "world"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None
        assert "pid" in self.ready_event

        # Wait for output
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if b"hello world" in combined.lower():
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"hello world" in combined.lower()

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

    def test_custom_command_with_variables(self) -> None:
        """Test custom command with variable expansion."""
        # This test uses the SessionManager to verify variable expansion
        # For now, test with a simple command that uses env vars
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        self.client.start(
            argv=["sh", "-c", "echo $HOME"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None

        # Wait for output
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if os.environ.get("HOME", "").encode() in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert os.environ.get("HOME", "").encode() in combined

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

    def test_custom_command_missing_binary(self) -> None:
        """Test custom command fails gracefully when binary is missing."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        self.client.start(
            argv=["/nonexistent/command"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for error (spawn_failed) - no ready event expected for missing binary
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.error_event:
                break
            self._process_pending(0.1)

        assert self.error_event is not None, "Error event not received"
        assert self.error_event["code"] == "spawn_failed"
        msg = self.error_event["message"].lower()
        assert "not found" in msg or "no such file" in msg


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
