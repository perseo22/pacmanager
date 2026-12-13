"""Integration tests for SSH host key prompts (plan P4-03).

Tests the host key verification prompts:
- First connect: "The authenticity of host ... can't be established"
- Changed key: "REMOTE HOST IDENTIFICATION HAS CHANGED"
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


class TestSSHPrompts:
    """Integration tests for SSH host key prompts."""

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
        pass

    def _create_session(self) -> SessionClient:
        """Create a SessionClient with callbacks."""
        client = SessionClient()
        client.on_ready = self._on_ready
        client.on_output = self._on_output
        client.on_exit = self._on_exit
        client.on_error = self._on_error
        return client

    def _create_terminal(self) -> TerminalWidget:
        """Create a terminal widget for testing."""
        return TerminalWidget(settings=TerminalSettings())

    def test_host_key_first_connect_yes(self) -> None:
        """Test first-connect host key prompt with 'yes' response."""
        self.client = self._create_session()
        self.terminal = self._create_terminal()

        self.client.start(
            argv=[sys.executable, str(FAKE_SSH), "--mode", "host-key-first-connect"],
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

        # Wait for host key prompt
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"The authenticity of host" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"The authenticity of host" in combined, f"Host key prompt not found: {combined!r}"

        # Send 'yes' to accept
        self.client.write(b"yes\n")

        # Wait for login success
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"Welcome to Ubuntu" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"Welcome to Ubuntu" in combined, f"Login success not found: {combined!r}"
        assert b"Permanently added" in combined, f"Host key acceptance not confirmed: {combined!r}"

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0

    def test_host_key_first_connect_no(self) -> None:
        """Test first-connect host key prompt with 'no' response."""
        self.client = self._create_session()
        self.terminal = self._create_terminal()

        self.client.start(
            argv=[sys.executable, str(FAKE_SSH), "--mode", "host-key-first-connect"],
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

        # Wait for host key prompt
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"The authenticity of host" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"The authenticity of host" in combined, f"Host key prompt not found: {combined!r}"

        # Send 'no' to reject
        self.client.write(b"no\n")

        # Wait for exit (should fail)
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        # Connection should fail when 'no' is sent
        assert self.exit_event["code"] != 0, "Connection should fail when 'no' is sent"

    def test_host_key_changed_warning(self) -> None:
        """Test changed host key warning (should fail with warning)."""
        self.client = self._create_session()
        self.terminal = self._create_terminal()

        self.client.start(
            argv=[sys.executable, str(FAKE_SSH), "--mode", "host-key-changed"],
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

        # Wait for changed key warning
        start = time.monotonic()
        while time.monotonic() - start < 5:
            combined = b"".join(self.output_data)
            if b"REMOTE HOST IDENTIFICATION HAS CHANGED" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"REMOTE HOST IDENTIFICATION HAS CHANGED" in combined, (
            f"Changed key warning not found: {combined!r}"
        )
        assert b"WARNING" in combined, f"Warning banner not found: {combined!r}"

        # Connection should fail (exit code != 0)
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] != 0, "Connection should fail for changed host key"

    def test_host_key_first_connect_expect_rule(self) -> None:
        """Test that expect rules can handle first-connect prompt."""
        from pac_manager.core.model import ExpectRule

        self.client = self._create_session()
        self.terminal = self._create_terminal()

        # Connection with expect rule for first-connect
        expect_rules = [
            ExpectRule(
                expect="The authenticity of host",
                send="yes\n",
                delay_ms=100,
                timeout_ms=5000,
                once=True,
                enabled=True,
            )
        ]

        self.client.start(
            argv=[sys.executable, str(FAKE_SSH), "--mode", "host-key-first-connect"],
            env={"TERM": "xterm-256color", **os.environ},
            cwd=os.environ.get("HOME", "/tmp"),
            rows=24,
            cols=80,
            expect_rules=expect_rules,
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

        # The expect engine should automatically send 'yes' when it sees the prompt
        # Wait for login success
        start = time.monotonic()
        while time.monotonic() - start < 10:
            combined = b"".join(self.output_data)
            if b"Welcome to Ubuntu" in combined:
                break
            self._process_pending(0.1)

        combined = b"".join(self.output_data)
        assert b"Welcome to Ubuntu" in combined, f"Login success not found: {combined!r}"
        assert b"Permanently added" in combined, f"Host key acceptance not confirmed: {combined!r}"

        # Send exit
        self.client.write(b"exit\n")

        # Wait for exit
        assert self._wait_for_exit(10.0), "Exit event not received"
        assert self.exit_event is not None
        assert self.exit_event["code"] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
