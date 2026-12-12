"""Integration tests for local shell session end-to-end (plan P3-06).

Tests the complete flow: SessionClient -> backend -> VTE terminal.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from gi.repository import GLib

PROJECT_ROOT = Path(__file__).parent.parent.parent

# Add src to path for imports
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.backends.protocol import LogConfig  # noqa: E402
from pac_manager.core.model import TerminalSettings  # noqa: E402
from pac_manager.ui.terminal import TerminalWidget  # noqa: E402


class TestLocalShellSession:
    """Integration tests for local shell session."""

    def setup_method(self) -> None:
        """Set up test state."""
        self.client: SessionClient | None = None
        self.terminal: TerminalWidget | None = None
        self.events: list[dict[str, Any]] = []
        self.ready_event: dict[str, Any] | None = None
        self.exit_event: dict[str, Any] | None = None
        self.output_data: list[bytes] = []

    def teardown_method(self) -> None:
        """Clean up after each test."""
        if self.client and self.client.is_running:
            self.client.stop(grace_ms=500)
            self._process_pending()
        if self.terminal and self.terminal.get_parent():
            # In GTK 4, just unparent the widget
            self.terminal.unparent()

    def _process_pending(self, timeout: float = 2.0) -> None:
        """Process pending GLib events for a short time."""
        start = time.monotonic()
        context = GLib.MainContext.default()
        while time.monotonic() - start < timeout:
            if not context.pending():
                break
            context.iteration(False)

    def _wait_for_exit(self, timeout: float = 15.0) -> bool:
        """Run the main loop until exit event is received or timeout."""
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
        self.events.append(("ready", self.ready_event))

    def _on_output(self, data: bytes) -> None:
        self.output_data.append(data)
        self.events.append(("output", data))
        # Feed to terminal if available
        if self.terminal:
            self.terminal.feed(data)

    def _on_exit(self, code: int | None, signal: str | None, duration_ms: int) -> None:
        self.exit_event = {"code": code, "signal": signal, "duration_ms": duration_ms}
        self.events.append(("exit", self.exit_event))

    def _on_error(self, code: str, message: str, details: str) -> None:
        self.events.append(("error", {"code": code, "message": message, "details": details}))

    def _create_session(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error
        return client

    def test_local_shell_start_and_exit(self) -> None:
        """Test starting a local shell session and exiting."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        # Get shell from environment or default to bash
        shell = os.environ.get("SHELL", "/bin/bash")

        self.client.start(
            argv=[shell, "-l"],  # Login shell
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
        assert "tty" in self.ready_event

        # Send exit command
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

        # Check we got some output (shell prompt, etc.)
        assert len(self.output_data) > 0
        combined = b"".join(self.output_data)
        # Should see shell prompt or output
        assert len(combined) > 0

    def test_local_shell_command_execution(self) -> None:
        """Test executing a command in local shell."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        shell = os.environ.get("SHELL", "/bin/bash")

        self.client.start(
            argv=[shell, "-l"],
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

        # Send a command
        self.client.write(b"echo hello_world\n")

        # Wait for output
        start = time.monotonic()
        while time.monotonic() - start < 5:
            if any(b"hello_world" in d for d in self.output_data):
                break
            self._process_pending(0.1)

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

        # Check we got the command output
        combined = b"".join(self.output_data)
        assert b"hello_world" in combined

    def test_local_shell_resize(self) -> None:
        """Test resizing the local shell terminal."""
        self.client = self._create_session()
        self.terminal = TerminalWidget(settings=TerminalSettings())

        shell = os.environ.get("SHELL", "/bin/bash")

        self.client.start(
            argv=[shell, "-l"],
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

        # Send resize
        self.client.resize(40, 120)

        # Small delay for resize to be processed
        time.sleep(0.1)

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
