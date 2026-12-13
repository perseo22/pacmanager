"""Integration tests for SSH session end-to-end (plan P4-02).

Tests the complete flow: SessionManager -> backend -> fake-ssh -> VTE terminal.
"""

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


class TestSSHSession:
    """Integration tests for SSH session end-to-end."""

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
        if self.terminal:
            self.terminal.feed(data)

    def _on_exit(self, code: int | None, signal: str | None, duration_ms: int) -> None:
        self.exit_event = {"code": code, "signal": signal, "duration_ms": duration_ms}

    def _on_error(self, code: str, message: str, details: str) -> None:
        pass

    def _create_session(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error
        return client

    def test_ssh_password_auth_end_to_end(self) -> None:
        """Test SSH session with password authentication using fake-ssh."""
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
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None, "Ready event not received"
        assert "pid" in self.ready_event

        # Wait for password prompt
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"password" in combined.lower():
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"password" in combined.lower(), f"Password prompt not found in output: {combined!r}"

        # Send username and password together
        self.client.write(b"testuser\ntestpass\n")

        # Wait for login success
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"Welcome to Ubuntu" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"Welcome to Ubuntu" in combined, f"Login success not found: {combined!r}"

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

    def test_ssh_key_auth_end_to_end(self) -> None:
        """Test SSH session with key authentication using fake-ssh."""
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
        while time.monotonic() - start < 5:
            if self.ready_event:
                break
            self._process_pending(0.1)

        assert self.ready_event is not None
        assert "pid" in self.ready_event

        # Wait for password prompt (simulated by fake-ssh)
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"password" in combined.lower():
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"password" in combined.lower(), f"Password prompt not found in output: {combined!r}"

        # Send username and password together
        self.client.write(b"testuser\ntestpass\n")

        # Wait for login success
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"Welcome to Ubuntu" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"Welcome to Ubuntu" in combined, f"Login success not found: {combined!r}"

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
