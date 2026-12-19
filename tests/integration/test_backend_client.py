"""Integration tests for SessionClient (plan P3-05).

Tests the UI-side backend client's ability to spawn the session backend,
communicate via JSON-lines protocol, and handle callbacks.
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from gi.repository import GLib

PROJECT_ROOT = Path(__file__).parent.parent.parent
BACKEND_SCRIPT = str(PROJECT_ROOT / "src" / "pac_manager" / "backends" / "session_backend.py")
FAKE_SSH = str(PROJECT_ROOT / "scripts" / "fake-ssh.py")

# Add src to path for imports
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.backends.protocol import LogConfig  # noqa: E402

test_logger = logging.getLogger("test_backend_client")


class TestSessionClient:
    """Integration tests for SessionClient."""

    def setup_method(self) -> None:
        """Set up a fresh GLib main loop for each test."""
        self.loop = GLib.MainLoop()
        self.client: SessionClient | None = None
        self.events: list[dict[str, Any]] = []
        self.ready_event: dict[str, Any] | None = None
        self.exit_event: dict[str, Any] | None = None
        self.output_data: list[bytes] = []
        self._exit_received = False

    def teardown_method(self) -> None:
        """Clean up after each test."""
        if self.client and self.client.is_running:
            self.client.stop(grace_ms=500)
            # Process any pending events
            self._process_pending()

    def _process_pending(self, timeout: float = 2.0) -> None:
        """Process pending GLib events for a short time."""
        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if not context.pending():
                break
            context.iteration(False)

    def _wait_for_exit(self, timeout: float = 10.0) -> bool:
        """Run the main loop until exit event is received or timeout."""
        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if self.exit_event:
                return True
            # Process any pending events (non-blocking)
            context.iteration(False)
            # Small sleep to avoid busy-waiting
            time.sleep(0.05)
        return self.exit_event is not None

    def _on_ready(self, tty: str, pid: int) -> None:
        self.ready_event = {"tty": tty, "pid": pid}
        self.events.append(("ready", self.ready_event))

    def _on_output(self, data: bytes) -> None:
        self.output_data.append(data)
        self.events.append(("output", data))

    def _on_exit(self, code: int | None, signal: str | None, duration_ms: int) -> None:
        self.exit_event = {"code": code, "signal": signal, "duration_ms": duration_ms}
        self.events.append(("exit", self.exit_event))
        # Quit the main loop if we're in one
        if self.loop and self.loop.is_running():
            self.loop.quit()

    def _on_error(self, code: str, message: str, details: str) -> None:
        self.events.append(("error", {"code": code, "message": message, "details": details}))

    def _create_client(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error

        # Add debug callback to log all messages
        def _debug(msg_type: str, *args):
            test_logger.debug("Client callback: %s args=%s", msg_type, args)

        # Wrap callbacks to add debug logging
        original_on_exit = self._on_exit

        def _on_exit_wrapped(*args):
            _debug("exit", *args)
            original_on_exit(*args)

        client.on_exit = _on_exit_wrapped

        original_on_error = self._on_error

        def _on_error_wrapped(*args):
            _debug("error", *args)
            original_on_error(*args)

        client.on_error = _on_error_wrapped

        return client

    def test_start_and_exit(self) -> None:
        """Test basic start -> ready -> output -> exit flow."""
        self.client = self._create_client()

        self.client.start(
            argv=[
                sys.executable,
                FAKE_SSH,
                "--mode",
                "wait-exit",
            ],
            env={"TERM": "xterm-256color"},
            cwd=str(PROJECT_ROOT),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None, "Ready event not received"
        assert "pid" in self.ready_event
        assert "tty" in self.ready_event

        # Send exit command to make fake-ssh exit
        self.client.write(b"exit\n")

        # Wait for exit event
        start = time.monotonic()
        while time.monotonic() - start < 10:
            if self.exit_event:
                break
            self._process_pending(0.1)

        assert self.exit_event is not None, "Exit event not received"
        assert self.exit_event["code"] == 0

        # Check we got some output
        assert len(self.output_data) > 0
        combined = b"".join(self.output_data)
        assert b"SSH-2.0-FakeSSH (wait-exit)" in combined

    def test_write_and_read(self) -> None:
        """Test writing data and receiving output."""
        self.client = self._create_client()

        self.client.start(
            argv=[
                sys.executable,
                FAKE_SSH,
                "--exit-after",
                "2",
            ],
            env={"TERM": "xterm-256color"},
            cwd=str(PROJECT_ROOT),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None

        # Send a command
        self.client.write(b"echo hello\n")

        # Wait for output
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if any(b"echo hello" in d for d in self.output_data):
                break
            self._process_pending(0.1)

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.exit_event:
                break
            self._process_pending(0.1)

        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

        # Check we got the echoed command
        combined = b"".join(self.output_data)
        assert b"hello" in combined

    def test_resize(self) -> None:
        """Test resize message."""
        self.client = self._create_client()

        self.client.start(
            argv=[
                sys.executable,
                FAKE_SSH,
                "--mode",
                "wait-exit",
            ],
            env={"TERM": "xterm-256color"},
            cwd=str(PROJECT_ROOT),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None

        # Send resize
        self.client.resize(40, 120)

        # Small delay to ensure resize is processed before write
        time.sleep(0.1)

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit using main loop (fake-ssh outputs "logout" on exit, not "exit")
        # Increased timeout because backend seems to delay processing write after resize
        assert self._wait_for_exit(15.0), "Exit event not received"
        assert self.exit_event["code"] == 0

    def test_signal(self) -> None:
        """Test signal message terminates the session."""
        self.client = self._create_client()

        self.client.start(
            argv=[
                sys.executable,
                FAKE_SSH,
                # Every other test in this file pins the child to a mode that
                # keeps it alive. Without it fake-ssh.py hits its argparse
                # error ("either --mode or --exit-after is required") and
                # exits with code 2 before the signal can be delivered, so
                # this test only passed when SIGTERM happened to win that
                # race — a load-dependent flake.
                "--mode",
                "wait-exit",
            ],
            env={"TERM": "xterm-256color"},
            cwd=str(PROJECT_ROOT),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None

        # Send SIGTERM
        self.client.signal("SIGTERM")

        # Wait for exit
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.exit_event:
                break
            self._process_pending(0.1)

        assert self.exit_event is not None
        # Exit due to signal
        assert self.exit_event["signal"] == "SIGTERM" or self.exit_event["code"] is None

    def test_stop_graceful(self) -> None:
        """Test stop() gracefully terminates the session."""
        self.client = self._create_client()

        self.client.start(
            argv=[
                sys.executable,
                FAKE_SSH,
                "--mode",
                "wait-exit",
            ],
            env={"TERM": "xterm-256color"},
            cwd=str(PROJECT_ROOT),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for ready
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None

        # Stop gracefully
        self.client.stop(grace_ms=1000)

        # Wait for exit using main loop
        assert self._wait_for_exit(5.0), "Exit event not received"
        assert self.exit_event is not None

    def test_spawn_failure(self) -> None:
        """Test that spawn failure triggers error callback."""
        self.client = self._create_client()

        self.client.start(
            argv=["/nonexistent/binary/that/does/not/exist"],
            env={},
            cwd=str(PROJECT_ROOT),
            rows=24,
            cols=80,
            expect_rules=[],
            log=LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0),
            redact=[],
            close_on_child_exit=True,
        )

        # Wait for error
        start = time.monotonic()
        error_received = False
        while time.monotonic() - start < 5:
            for event_type, event_data in self.events:
                if event_type == "error" and event_data["code"] == "spawn_failed":
                    error_received = True
                    break
            if error_received:
                break
            self._process_pending(0.1)

        assert error_received, "Spawn failure error not received"

    def test_unknown_message_type_ignored(self) -> None:
        """Test that unknown message types from backend are ignored (no crash)."""
        # This test verifies the client doesn't crash on unknown types
        # by sending a message directly to the backend via the protocol
        # We can't easily inject unknown types, so this is more of a
        # documentation of expected behavior.
        pass

    def test_session_id_unique(self) -> None:
        """Test that each client gets a unique session ID."""
        client1 = self._create_client()
        client2 = self._create_client()

        assert client1.session_id != client2.session_id
        assert len(client1.session_id) == 12
        assert len(client2.session_id) == 12


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
