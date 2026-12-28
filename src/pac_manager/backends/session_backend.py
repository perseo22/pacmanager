#!/usr/bin/env python3
"""Session backend executable (plan P3-04).

Implements the main loop for a PTY session: reads JSON from stdin,
spawns PTY, runs select loop on stdin+master, handles expect engine,
logging, resize, signals, shutdown, exit.
"""

from __future__ import annotations

import contextlib
import logging
import os
import select
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pac_manager.backends.protocol import (
    decode,
    encode,
    make_error,
    make_exit,
    make_expect_event,
    make_log_event,
    make_output,
    make_ready,
)
from pac_manager.backends.pty import (
    PtyHandle,
    close,
    kill_and_wait,
    send_signal,
    set_size,
    spawn,
    wait,
)
from pac_manager.core.errors import ProtocolError
from pac_manager.core.expect import ExpectEngine, ExpectEvent
from pac_manager.core.log_rules import resolve_log_path

# Configure logging to stderr
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("pac_manager.backend")

# Early debug output to stderr
sys.stderr.write("BACKEND: Script starting\n")
sys.stderr.flush()


@dataclass
class SessionState:
    """Runtime state for a session."""

    session_id: str
    pty: PtyHandle | None = None
    expect_engine: ExpectEngine | None = None
    log_file: Any = None  # file handle
    log_path: str | None = None
    log_timestamp: bool = False
    log_rotate_mb: int = 0
    redact_strings: list[bytes] | None = None
    close_on_child_exit: bool = True
    output_seq: int = 0
    start_time: float = 0.0
    stdin_closed: bool = False
    stdin_closed_time: float | None = None
    variables: dict[str, str] = field(default_factory=dict)


def _send_message(msg: Any) -> None:
    """Encode and write a message to stdout (fd 1)."""
    data = encode(msg) + b"\n"
    os.write(1, data)


def _handle_start(state: SessionState, payload: Any) -> None:
    """Handle start message: spawn PTY and initialize session."""
    # Extract payload fields
    argv = payload.argv
    env = payload.env
    cwd = payload.cwd
    term = payload.term
    expect_rules = payload.expect
    log_config = payload.log
    redact = payload.redact
    state.close_on_child_exit = payload.close_on_child_exit

    # Store variables for expect expansion
    state.variables = getattr(payload, "variables", {}) or {}

    # Build redact byte sequences (longest first)
    state.redact_strings = sorted([s.encode() for s in redact], key=len, reverse=True)

    # Setup logging if enabled
    if log_config.enabled:
        try:
            # log_config.path is a pattern like "/path/to/logs/%n_%Y%m%d.log"
            # Extract directory and pattern
            log_path_pattern = log_config.path
            log_dir = os.path.dirname(log_path_pattern) or "."
            log_filename_pattern = os.path.basename(log_path_pattern)
            from pac_manager.core.log_rules import LogContext

            context = LogContext(
                connection_id="",
            )
            log_path = resolve_log_path(log_dir, log_filename_pattern, context=context)
            Path(log_path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            state.log_file = open(log_path, "wb", buffering=0)  # noqa: SIM115
            state.log_path = str(log_path)
            state.log_timestamp = log_config.timestamp_lines
            state.log_rotate_mb = log_config.rotate_size_mb
            _send_message(make_log_event(state.session_id, str(log_path), started=True))
        except Exception as e:
            logger.error("Failed to open log file: %s", e)
            _send_message(make_error(state.session_id, "log_failed", str(e)))

    # Spawn PTY
    try:
        state.pty = spawn(
            argv=argv,
            env=env,
            cwd=cwd,
            size=(term.rows, term.cols),
        )
    except Exception as e:
        logger.error("Spawn failed: %s", e)
        _send_message(make_error(state.session_id, "spawn_failed", str(e)))
        _send_message(
            make_exit(
                state.session_id, 127, None, int((time.monotonic() - state.start_time) * 1000)
            )
        )
        sys.exit(127)

    # Initialize expect engine if rules provided
    if expect_rules:

        def writer(data: bytes) -> None:
            # Expand variables in the send data before writing to PTY
            if state.variables:
                try:
                    text = data.decode("utf-8", errors="replace")
                    expanded = _expand_variables(text, state.variables)
                    data = expanded.encode("utf-8")
                except Exception as e:
                    logger.warning("Variable expansion failed: %s", e)
            if state.pty:
                with contextlib.suppress(OSError):
                    os.write(state.pty.fd, data)

        def on_event(event: ExpectEvent) -> None:
            action: Literal["sent", "timeout"] = "sent" if event.action == "sent" else "timeout"
            _send_message(
                make_expect_event(
                    state.session_id,
                    event.index,
                    action,
                    event.rule.expect,
                    event.match or "",
                )
            )

        state.expect_engine = ExpectEngine(
            rules=expect_rules,
            writer=writer,
            on_event=on_event,
        )

    # Send ready message
    _send_message(make_ready(state.session_id, state.pty.pid, os.ttyname(state.pty.fd)))


def _handle_write(state: SessionState, payload: Any) -> None:
    """Handle write message: write decoded data to PTY."""
    # Never log the payload content: writes carry typed input and the
    # auto-sent password (field report 2026-12-28: a DEBUG run logged the
    # plaintext secret). Size only.
    logger.debug(
        "_handle_write called with %d bytes",
        len(payload.data) if hasattr(payload, "data") else -1,
    )
    try:
        # Data is already decoded by the protocol module
        data = payload.data
        if state.pty:
            try:
                os.write(state.pty.fd, data)
            except OSError as e:
                logger.error("Write to PTY failed: %s", e)
    except Exception as e:
        logger.error("Write failed: %s", e)
        _send_message(make_error(state.session_id, "write_failed", str(e)))


def _handle_resize(state: SessionState, payload: Any) -> None:
    """Handle resize message: set PTY window size and send SIGWINCH."""
    if state.pty:
        try:
            set_size(state.pty.fd, payload.rows, payload.cols)
            send_signal(state.pty.pid, signal.SIGWINCH)
        except Exception as e:
            logger.error("Resize failed: %s", e)


def _handle_signal(state: SessionState, payload: Any) -> None:
    """Handle signal message: send signal to child process group."""
    if state.pty:
        try:
            sig = getattr(signal, payload.signal)
            send_signal(state.pty.pid, sig)
        except AttributeError:
            logger.error("Unknown signal: %s", payload.signal)
        except Exception as e:
            logger.error("Signal failed: %s", e)


def _handle_set_expect(state: SessionState, payload: Any) -> None:
    """Handle set_expect message: update expect engine rules."""
    if payload.rules:

        def writer(data: bytes) -> None:
            # Expand variables in the send data before writing to PTY
            if state.variables:
                try:
                    text = data.decode("utf-8", errors="replace")
                    expanded = _expand_variables(text, state.variables)
                    data = expanded.encode("utf-8")
                except Exception as e:
                    logger.warning("Variable expansion failed: %s", e)
            if state.pty:
                with contextlib.suppress(OSError):
                    os.write(state.pty.fd, data)

        def on_event(event: ExpectEvent) -> None:
            action: Literal["sent", "timeout"] = "sent" if event.action == "sent" else "timeout"
            _send_message(
                make_expect_event(
                    state.session_id,
                    event.index,
                    action,
                    event.rule.expect,
                    event.match or "",
                )
            )

        state.expect_engine = ExpectEngine(
            rules=payload.rules,
            writer=writer,
            on_event=on_event,
        )
    else:
        state.expect_engine = None


def _handle_shutdown(state: SessionState, payload: Any) -> None:
    """Handle shutdown message: initiate graceful shutdown."""
    if state.pty:
        # kill_and_wait handles the escalation
        code, sig = kill_and_wait(state.pty.pid, payload.grace_ms)
        _finalize_session(state, code, sig)


def _redact_data(data: bytes, redact_strings: list[bytes]) -> bytes:
    """Redact secret strings from data."""
    if not redact_strings:
        return data
    result = data
    for secret in redact_strings:
        if secret in result:
            result = result.replace(secret, b"********")
    return result


def _expand_variables(text: str, variables: dict[str, str]) -> str:
    """Expand <V:name> and <GV:name> tokens in text using variables dict.

    This is a simplified expander for the backend. Complex tokens like
    <ASK:>, <CMD:>, <ENV:> should be pre-resolved by the UI.
    """
    import re

    def replace_var(match: re.Match[str]) -> str:
        var_name = match.group(1)
        return variables.get(var_name, match.group(0))

    # Match <V:name> and <GV:name> patterns
    pattern = re.compile(r"<(?:V|GV):([^>]+)>")
    return pattern.sub(replace_var, text)


def _write_log(state: SessionState, data: bytes) -> None:
    """Write data to log file with optional timestamp and rotation."""
    if not state.log_file:
        return

    try:
        # Apply redaction
        redacted = _redact_data(data, state.redact_strings or [])

        # Handle timestamp mode
        if state.log_timestamp:
            # Split by lines, prefix each complete line
            lines = redacted.splitlines(keepends=True)
            for line in lines:
                if line.endswith(b"\n"):
                    timestamp = time.strftime("[%Y-%m-%d %H:%M:%S] ").encode()
                    state.log_file.write(timestamp + line)
                else:
                    # Partial line - buffer it for next write
                    pass
        else:
            state.log_file.write(redacted)

        # Check rotation
        if state.log_rotate_mb > 0:
            state.log_file.flush()
            if state.log_file.tell() >= state.log_rotate_mb * 1024 * 1024:
                _rotate_log(state)

    except Exception as e:
        logger.error("Log write failed: %s", e)


def _rotate_log(state: SessionState) -> None:
    """Rotate log file by renaming to .1."""
    if not state.log_path or not state.log_file:
        return
    try:
        state.log_file.close()
        rotated = f"{state.log_path}.1"
        if os.path.exists(rotated):
            os.remove(rotated)
        os.rename(state.log_path, rotated)
        with open(state.log_path, "wb", buffering=0) as new_log_file:
            state.log_file = new_log_file
    except Exception as e:
        logger.error("Log rotation failed: %s", e)


def _process_pty_output(state: SessionState) -> None:
    """Read from PTY, process through expect engine, emit output, write log."""
    if not state.pty:
        return

    try:
        data = os.read(state.pty.fd, 65536)
        if not data:
            # EOF - child exited
            _handle_child_exit(state)
            return

        # Write to log (raw bytes before expect processing)
        _write_log(state, data)

        # Process through expect engine
        if state.expect_engine:
            state.expect_engine.feed(data)
            # Call tick to handle delayed sends and timeouts
            state.expect_engine.tick()

        # Emit output to UI (base64 encoded, coalesced into ≤64 KiB chunks).
        # Redact secrets first: a password echoed by the program must not leak
        # into the terminal scrollback. The expect engine already consumed the
        # RAW data above (it must match the real prompt), and the log is
        # redacted separately in _write_log — so only the UI copy is masked
        # here. No-op when there are no resolved secrets for the connection.
        state.output_seq += 1
        _send_message(
            make_output(
                state.session_id,
                _redact_data(data, state.redact_strings or []),
                state.output_seq,
            )
        )

    except OSError as e:
        if e.errno != 5:  # EIO - PTY closed
            logger.error("PTY read error: %s", e)
        _handle_child_exit(state)


def _handle_child_exit(state: SessionState) -> None:
    """Handle child process exit."""
    if not state.pty:
        return

    try:
        code, sig = wait(state.pty.pid)
    except Exception as e:
        logger.error("Wait failed: %s", e)
        code, sig = None, None

    # Flush any remaining expect events
    if state.expect_engine:
        state.expect_engine.tick()

    # Close log
    if state.log_file:
        state.log_file.close()
        state.log_file = None

    # Emit exit - convert signal number to name if needed
    signal_name: str | None = None
    if sig is not None:
        try:
            signal_name = signal.Signals(sig).name
        except ValueError:
            signal_name = str(sig)

    duration_ms = int((time.monotonic() - state.start_time) * 1000)
    _send_message(make_exit(state.session_id, code, signal_name, duration_ms))

    # Cleanup
    close(state.pty.fd)
    state.pty = None


def _finalize_session(state: SessionState, code: int | None, sig: int | None) -> None:
    """Finalize session after shutdown."""
    duration_ms = int((time.monotonic() - state.start_time) * 1000)

    # Close log
    if state.log_file:
        state.log_file.close()
        state.log_file = None

    # Emit exit - convert signal number to name if needed
    signal_name: str | None = None
    if sig is not None:
        try:
            signal_name = signal.Signals(sig).name
        except ValueError:
            signal_name = str(sig)

    _send_message(make_exit(state.session_id, code, signal_name, duration_ms))

    # Cleanup PTY
    if state.pty:
        close(state.pty.fd)
        state.pty = None


def main() -> int:
    """Main entry point for session backend."""
    state = SessionState(session_id="", start_time=time.monotonic())

    # Set stdin/stdout to unbuffered binary mode
    # sys.stdin is TextIOWrapper, detach() returns BufferedReader
    stdin_buffered = sys.stdin.detach()  # type: ignore[union-attr]
    sys.stdin = stdin_buffered
    # Use unbuffered stdout (fd 1) for immediate flushing
    sys.stdout = os.fdopen(1, "wb", buffering=0)

    # Early debug output to stderr
    sys.stderr.write("BACKEND: Starting\n")
    sys.stderr.flush()

    logger.info("Session backend started")

    try:
        while True:
            # Check for stdin data
            if not state.stdin_closed:
                rlist, _, _ = select.select([sys.stdin], [], [], 0.05)
                if rlist:
                    try:
                        line = sys.stdin.readline()
                        if not line:
                            # EOF on stdin - mark as closed but don't kill child immediately.
                            # The child may still be processing commands and will exit
                            # naturally. SIGHUP will be sent as fallback if child doesn't
                            # exit within grace period.
                            state.stdin_closed = True
                            state.stdin_closed_time = time.monotonic()
                            continue

                        line = line.strip()
                        if not line:
                            continue

                        # Never dump the raw line: write payloads carry the
                        # auto-sent password (base64 in the envelope —
                        # trivially reversible). Log the size only; the
                        # decoded type is logged below.
                        logger.debug("Received stdin: %d bytes", len(line))

                        # Decode message
                        try:
                            msg = decode(line)
                        except ProtocolError as e:
                            _send_message(make_error(state.session_id, "protocol", str(e)))
                            continue

                        logger.debug("Decoded message type: %s", msg.type)
                        state.session_id = msg.id

                        # Dispatch by type
                        logger.debug("Dispatching message type: %s", msg.type)
                        if msg.type == "start":
                            if not state.pty:
                                _handle_start(state, msg.payload)
                            else:
                                logger.warning("Received start on already-started session")
                        elif msg.type == "write":
                            logger.debug("Calling _handle_write")
                            _handle_write(state, msg.payload)
                        elif msg.type == "resize":
                            _handle_resize(state, msg.payload)
                        elif msg.type == "signal":
                            _handle_signal(state, msg.payload)
                        elif msg.type == "set_expect":
                            _handle_set_expect(state, msg.payload)
                        elif msg.type == "shutdown":
                            _handle_shutdown(state, msg.payload)
                        else:
                            # Unknown type - log to stderr, ignore
                            logger.warning("Unknown message type: %s", msg.type)

                    except Exception as e:
                        logger.exception("Error processing stdin: %s", e)

            # Check for PTY output
            if state.pty:
                rlist, _, _ = select.select([state.pty.fd], [], [], 0.05)
                if rlist:
                    _process_pty_output(state)

            # Call expect engine tick if it exists
            if state.expect_engine:
                state.expect_engine.tick()

            # Fallback: if stdin closed and child still running after grace period, send SIGHUP
            if state.stdin_closed and state.pty:
                if state.stdin_closed_time is None:
                    state.stdin_closed_time = time.monotonic()
                elif time.monotonic() - state.stdin_closed_time > 5.0:  # 5 second grace period
                    logger.debug("Stdin closed grace period exceeded, sending SIGHUP")
                    send_signal(state.pty.pid, signal.SIGHUP)
                    # Clear the time so we don't send repeatedly
                    state.stdin_closed_time = None

            # Exit if no PTY and stdin closed
            if state.stdin_closed and not state.pty:
                break

    except KeyboardInterrupt:
        logger.info("Backend interrupted")
    except Exception as e:
        logger.exception("Backend fatal error: %s", e)
        _send_message(make_error(state.session_id, "fatal", str(e)))
        return 1
    finally:
        # Cleanup
        if state.pty:
            with contextlib.suppress(Exception):
                send_signal(state.pty.pid, signal.SIGKILL)
                wait(state.pty.pid)
                close(state.pty.fd)
        if state.log_file:
            with contextlib.suppress(Exception):
                state.log_file.close()

    logger.info("Session backend exited")
    return 0


if __name__ == "__main__":
    sys.exit(main())
