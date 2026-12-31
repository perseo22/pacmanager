"""UI-side backend client (plan P3-05).

Provides SessionClient: async process wrapper for the session backend,
GLib line reader, event callbacks (on_output, on_exit, on_error, on_ready),
and methods write(), resize(), signal(), stop(grace).
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gi.repository import GLib

from pac_manager.backends.protocol import (
    LogConfig,
    Message,
    decode,
    encode,
    make_resize,
    make_set_expect,
    make_shutdown,
    make_signal,
    make_start,
    make_write,
)
from pac_manager.core.errors import BackendError

logger = logging.getLogger("pac_manager.backends.client")

# Poll Popen for exit instead of GLib.child_watch_add(): Popen already reaps
# the child (poll()/wait()/__del__), and GLib's child watch reaps the same pid
# via waitid(), which on modern GLib logs "waitid(...) failed: No child
# processes" whenever Popen got there first. Popen stays the sole reaper.
_PROCESS_EXIT_POLL_MS = 25


@dataclass
class SessionClient:
    """Client for communicating with a session backend process.

    Manages the lifecycle of a backend subprocess, handles JSON-lines
    protocol communication, and dispatches events via callbacks.
    """

    # Callbacks (set by the UI)
    on_ready: Callable[[str, int], None] | None = None  # (tty, pid)
    on_output: Callable[[bytes], None] | None = None
    on_expect: Callable[[int, str, str, str], None] | None = None  # (index, action, pattern, match)
    on_log: Callable[[str, bool], None] | None = None  # (path, started)
    on_title: Callable[[str], None] | None = None
    on_bell: Callable[[], None] | None = None
    on_error: Callable[[str, str, str], None] | None = None  # (code, message, details)
    on_exit: Callable[[int | None, str | None, int], None] | None = (
        None  # (code, signal, duration_ms)
    )

    # Internal state
    _process: subprocess.Popen[bytes] | None = field(default=None, repr=False)
    _session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12], repr=False)
    _stdin_fd: int | None = field(default=None, repr=False)
    _stdout_source: int | None = field(default=None, repr=False)
    _stderr_source: int | None = field(default=None, repr=False)
    _exit_timer_id: int | None = field(default=None, repr=False)
    _running: bool = field(default=False, repr=False)
    _output_seq: int = field(default=0, repr=False)
    _expect_rules: list[Any] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self._buffer = bytearray()

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def is_running(self) -> bool:
        return self._running

    def start(
        self,
        *,
        argv: list[str],
        env: dict[str, str],
        cwd: str,
        rows: int,
        cols: int,
        expect_rules: list[Any],
        log: LogConfig,
        redact: list[str],
        close_on_child_exit: bool,
        variables: dict[str, str] | None = None,
    ) -> None:
        """Start the backend process and send the start message."""
        if self._running:
            raise BackendError("SessionClient already started", code="already_started")

        # Find the backend script
        backend_script = self._find_backend_script()
        if not backend_script:
            raise BackendError("session_backend.py not found", code="backend_not_found")

        # Prepare environment
        proc_env = os.environ.copy()
        proc_env.update(env)
        proc_env["PYTHONPATH"] = os.environ.get("PYTHONPATH", "")

        # Spawn the backend process
        try:
            self._process = subprocess.Popen(
                [sys.executable, str(backend_script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=proc_env,
                cwd=cwd,
                bufsize=0,  # Unbuffered
            )
        except Exception as e:
            raise BackendError(f"Failed to spawn backend: {e}", code="spawn_failed") from e

        self._running = True
        self._stdin_fd = self._process.stdin.fileno() if self._process.stdin else None

        # Set up GLib I/O watch for stdout. The priority is the second
        # positional argument (PyGObject deprecated the priority-less form).
        if self._process.stdout:
            self._stdout_source = GLib.io_add_watch(
                self._process.stdout.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                self._on_stdout_ready,
            )

        # Set up GLib I/O watch for stderr (for logging)
        if self._process.stderr:
            self._stderr_source = GLib.io_add_watch(
                self._process.stderr.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                self._on_stderr_ready,
            )

        # Poll for process exit (Popen must stay the only reaper; see
        # _PROCESS_EXIT_POLL_MS)
        if self._process.pid:
            self._start_exit_watch()

        # Send start message
        start_msg = make_start(
            session_id=self._session_id,
            argv=argv,
            env=env,
            cwd=cwd,
            rows=rows,
            cols=cols,
            expect=expect_rules,
            log=log,
            redact=redact,
            close_on_child_exit=close_on_child_exit,
            variables=variables or {},
        )
        self._send(start_msg)

        # Store expect rules for potential set_expect later
        self._expect_rules = expect_rules

    def _find_backend_script(self) -> Path | None:
        """Find the session_backend.py script."""
        # Try relative to this file
        base = Path(__file__).parent
        script = base / "session_backend.py"
        if script.exists():
            return script

        # Try from project root (for tests)
        project_root = Path(__file__).parent.parent.parent.parent
        script = project_root / "src" / "pac_manager" / "backends" / "session_backend.py"
        if script.exists():
            return script

        # Try from installed location
        import pac_manager.backends

        script = Path(pac_manager.backends.__file__).parent / "session_backend.py"
        if script.exists():
            return script

        return None

    def _send(self, msg: Message) -> None:
        """Encode and send a message to the backend."""
        if not self._process or not self._process.stdin:
            logger.warning("Cannot send message: backend not running")
            return

        try:
            data = encode(msg) + b"\n"
            self._process.stdin.write(data)
            self._process.stdin.flush()
            logger.debug("Sent %s message (seq=%d)", msg.type, self._output_seq)
        except (OSError, BrokenPipeError) as e:
            logger.error("Failed to send message to backend: %s", e)
            self._handle_backend_error("send_failed", str(e))

    def _on_stdout_ready(self, fd: int, condition: GLib.IOCondition) -> bool:
        """GLib callback when stdout has data."""
        if not self._process or not self._process.stdout:
            return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

        try:
            # Read in a loop to drain the pipe buffer completely
            total_read = 0
            while total_read < 1024 * 1024:  # Read up to 1MB per callback
                data = os.read(fd, 65536)
                if not data:
                    # EOF - backend closed stdout
                    logger.debug("Backend stdout EOF after %d bytes", total_read)
                    return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

                logger.debug(
                    "Read %d bytes from backend stdout (total this callback: %d)",
                    len(data),
                    total_read + len(data),
                )
                self._buffer.extend(data)
                total_read += len(data)
                self._process_buffer()

                # If we read less than requested, pipe buffer is empty
                if len(data) < 65536:
                    break

        except OSError as e:
            if e.errno != 11:  # EAGAIN
                logger.error("Error reading from backend stdout: %s", e)
            return GLib.SOURCE_CONTINUE  # type: ignore[no-any-return]

        return GLib.SOURCE_CONTINUE  # type: ignore[no-any-return]

    def _on_stderr_ready(self, fd: int, condition: GLib.IOCondition) -> bool:
        """GLib callback when stderr has data (log to our logger)."""
        if not self._process or not self._process.stderr:
            return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

        try:
            data = os.read(fd, 4096)
            if not data:
                return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

            # Log backend stderr to our logger
            for line in data.decode("utf-8", errors="replace").splitlines():
                if line.strip():
                    logger.debug("Backend stderr: %s", line)

        except OSError as e:
            if e.errno != 11:  # EAGAIN
                logger.error("Error reading from backend stderr: %s", e)

        return GLib.SOURCE_CONTINUE  # type: ignore[no-any-return]

    def _process_buffer(self) -> None:
        """Process complete lines from the buffer."""
        while b"\n" in self._buffer:
            line, _, self._buffer = self._buffer.partition(b"\n")
            if not line:
                continue

            try:
                msg = decode(bytes(line))
                self._dispatch(msg)
            except Exception as e:
                logger.exception("Failed to decode message: %s; raw line: %r", e, line[:200])
                # Try to continue processing

    def _dispatch(self, msg: Message) -> None:
        """Dispatch a decoded message to the appropriate callback."""
        logger.debug("Received %s message", msg.type)

        if msg.type == "ready":
            payload = msg.payload
            if self.on_ready:
                self.on_ready(payload.tty, payload.pid)

        elif msg.type == "output":
            payload = msg.payload
            if self.on_output:
                self.on_output(payload.data)

        elif msg.type == "expect":
            payload = msg.payload
            if self.on_expect:
                self.on_expect(payload.index, payload.action, payload.pattern, payload.match)

        elif msg.type == "log":
            payload = msg.payload
            if self.on_log:
                self.on_log(payload.path, payload.started)

        elif msg.type == "title":
            payload = msg.payload
            if self.on_title:
                self.on_title(payload.title)

        elif msg.type == "bell":
            if self.on_bell:
                self.on_bell()

        elif msg.type == "error":
            payload = msg.payload
            if self.on_error:
                self.on_error(payload.code, payload.message, payload.details)

        elif msg.type == "exit":
            payload = msg.payload
            self._running = False
            if self.on_exit:
                self.on_exit(payload.code, payload.signal, payload.duration_ms)
            self._cleanup()

        else:
            logger.warning("Unknown message type from backend: %s", msg.type)

    def _on_process_exit(self, pid: int, status: int, user_data: object = None) -> None:
        """Handle detection of backend process exit."""
        logger.debug("Backend process %d exited with status %d", pid, status)
        # Extract exit code and signal from wait status
        import os

        if os.WIFEXITED(status):
            exit_code = os.WEXITSTATUS(status)
            signal = None
        elif os.WIFSIGNALED(status):
            exit_code = 128 + os.WTERMSIG(status)
            signal = str(os.WTERMSIG(status))
        else:
            exit_code = 1
            signal = "unknown"
        self._running = False
        if self.on_exit:
            self.on_exit(exit_code, signal, 0)
        self._cleanup()

    def _start_exit_watch(self) -> None:
        """Start polling ``Popen`` for process exit."""
        if self._exit_timer_id is None:
            self._exit_timer_id = GLib.timeout_add(_PROCESS_EXIT_POLL_MS, self._poll_process_exit)

    def _poll_process_exit(self) -> bool:
        """GLib timeout callback: detect backend exit via ``Popen.poll()``."""
        self._exit_timer_id = None
        process = self._process
        if process is None:
            return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]
        code = process.poll()
        if code is None:
            self._exit_timer_id = GLib.timeout_add(_PROCESS_EXIT_POLL_MS, self._poll_process_exit)
            return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]
        self._on_process_exit(process.pid, code)
        return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

    def _cleanup(self) -> None:
        """Clean up GLib sources and process references.

        Note: We do NOT remove stdout/stderr sources here. They are removed
        naturally when EOF is received in _on_stdout_ready/_on_stderr_ready.
        This ensures all data is read from pipes before sources are removed.
        """
        if self._exit_timer_id is not None:
            GLib.source_remove(self._exit_timer_id)
            self._exit_timer_id = None
        # Don't remove stdout/stderr sources here - let them be removed on EOF
        if self._process:
            # Close stdin immediately (we're done writing)
            if self._process.stdin:
                with contextlib.suppress(Exception):
                    self._process.stdin.close()
            # Note: stdout/stderr are closed when their sources are removed on EOF
            self._process = None

    def _handle_backend_error(self, code: str, message: str) -> None:
        """Handle backend communication error."""
        if self.on_error:
            self.on_error(code, message, "")
        self.stop(grace_ms=0)

    def write(self, data: bytes) -> None:
        """Send data to the backend (write to PTY)."""
        if not self._running:
            logger.warning("Write called on stopped session")
            return

        msg = make_write(self._session_id, data)
        self._send(msg)

    def resize(self, rows: int, cols: int) -> None:
        """Send resize message to backend."""
        if not self._running:
            return

        msg = make_resize(self._session_id, rows, cols)
        self._send(msg)

    def signal(self, signal_name: str) -> None:
        """Send signal to child process."""
        if not self._running:
            return

        msg = make_signal(self._session_id, signal_name)
        self._send(msg)

    def set_expect(self, rules: list[Any]) -> None:
        """Update expect rules."""
        if not self._running:
            return

        self._expect_rules = rules
        msg = make_set_expect(self._session_id, rules)
        self._send(msg)

    def stop(self, grace_ms: int = 2000) -> None:
        """Stop the session gracefully.

        Sends shutdown message to backend and returns immediately.
        The backend will send an exit event when the session ends,
        which triggers cleanup via the on_exit callback.
        """
        if not self._running and not self._process:
            return

        logger.debug("Stopping session with grace_ms=%d", grace_ms)

        # Send shutdown message if process is still alive
        if self._process and self._process.poll() is None:
            msg = make_shutdown(self._session_id, grace_ms)
            self._send(msg)

            # Set up a fallback timeout in case backend doesn't send exit event
            # This uses GLib's timeout to avoid blocking the main loop
            def _fallback_kill() -> bool:
                if self._process and self._process.poll() is None:
                    logger.warning("Backend did not exit after shutdown, killing")
                    self._process.kill()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        self._process.wait(timeout=1.0)
                self._running = False
                if self.on_exit:
                    # Signal 9 = SIGKILL
                    self.on_exit(128 + 9, "9", 0)
                self._cleanup()
                return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

            # Schedule fallback after grace period + buffer
            fallback_ms = grace_ms + 2000
            GLib.timeout_add(fallback_ms, _fallback_kill)
        else:
            # Backend already stopped, clean up
            self._cleanup()
            self._running = False

    def toggle_logging(self, enabled: bool) -> None:
        """Toggle logging on/off for the session.

        Args:
            enabled: True to start logging, False to stop logging
        """
        if not self._running:
            logger.warning("Toggle logging called on stopped session")
            return

        # Send a set_log message to the backend
        # We reuse the start message format but with log config only
        # For now, we'll send a custom message type that the backend can handle
        # This is a simple implementation - in practice we'd want a dedicated message type
        logger.info("Toggle logging to %s", enabled)
        # TODO: Implement proper protocol message for toggle logging
        # For now, just log the request
