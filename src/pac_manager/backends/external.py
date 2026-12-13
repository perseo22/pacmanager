"""External process launcher (plan P6-01).

Spawns and tracks non-PTY clients (RDP, VNC) safely.
Provides argv-only spawning, stderr capture, child watch, graceful termination,
and status callbacks. No zombies left behind.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pac_manager.core.errors import SpawnError

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ExternalHandle:
    """Handle to an external (non-PTY) child process.

    Attributes:
        pid: Process ID of the child.
        argv: The argument vector used to spawn the child.
        start_time: Monotonic time when the process was spawned.
    """

    pid: int
    argv: list[str]
    start_time: float = field(default_factory=time.monotonic)


@dataclass
class ExternalState:
    """Runtime state for an external process."""

    handle: ExternalHandle
    process: subprocess.Popen[bytes] | None = None
    stderr_lines: list[str] = field(default_factory=list)
    stderr_lock: threading.Lock = field(default_factory=threading.Lock)
    stderr_thread: threading.Thread | None = None
    stopped: bool = False
    exit_code: int | None = None
    exit_signal: int | None = None
    on_exit: Callable[[int | None, int | None], None] | None = None


def _resolve_executable(argv: list[str]) -> str:
    """Resolve the executable path from argv[0] using PATH."""
    if not argv:
        raise SpawnError("empty argv", code="empty_argv")

    executable = argv[0]
    # If it contains a path separator, check it exists
    if "/" in executable:
        path = Path(executable)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise SpawnError(
            f"executable not found: {executable}",
            errno=2,  # ENOENT
            code="not_found",
        )

    # Search PATH
    path_dirs = os.environ.get("PATH", os.defpath).split(os.pathsep)
    for dir_path in path_dirs:
        full_path = Path(dir_path) / executable
        if full_path.is_file() and os.access(full_path, os.X_OK):
            return str(full_path)

    raise SpawnError(
        f"executable not found in PATH: {executable}",
        errno=2,  # ENOENT
        code="not_found",
    )


def launch(
    argv: list[str],
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    on_exit: Callable[[int | None, int | None], None] | None = None,
) -> ExternalHandle:
    """Launch an external process and return a handle for tracking.

    Args:
        argv: Argument vector for the child process (no shell).
        env: Environment variables for the child (merged with current env).
        cwd: Working directory for the child.
        on_exit: Callback invoked when the process exits (code, signal).

    Returns:
        ExternalHandle with the child's PID and argv.

    Raises:
        SpawnError: If spawning fails (ENOENT, EACCES, etc.).
    """
    if not argv:
        raise SpawnError("empty argv", code="empty_argv")

    # Resolve executable in parent to fail fast
    _resolve_executable(argv)

    # Prepare environment
    child_env = os.environ.copy()
    if env:
        child_env.update(env)

    # Prepare working directory
    working_dir = cwd or os.environ.get("HOME", "/tmp")

    # Spawn the process
    try:
        process = subprocess.Popen(
            argv,
            env=child_env,
            cwd=working_dir,
            stdout=subprocess.DEVNULL,  # We don't capture stdout
            stderr=subprocess.PIPE,  # Capture stderr for diagnostics
            start_new_session=True,  # Create new process group
            close_fds=True,
        )
    except FileNotFoundError as e:
        raise SpawnError(
            f"executable not found: {argv[0]}",
            errno=2,  # ENOENT
            code="not_found",
        ) from e
    except PermissionError as e:
        raise SpawnError(
            f"permission denied: {argv[0]}",
            errno=13,  # EACCES
            code="permission_denied",
        ) from e
    except OSError as e:
        raise SpawnError(f"spawn failed: {e}", errno=e.errno, code="spawn_failed") from e

    handle = ExternalHandle(pid=process.pid, argv=argv)
    state = ExternalState(
        handle=handle,
        process=process,
        on_exit=on_exit,
    )

    # Start stderr reader thread
    def read_stderr() -> None:
        if process.stderr is None:
            return
        for line_bytes in iter(process.stderr.readline, b""):
            if not line_bytes:
                break
            try:
                line = line_bytes.decode("utf-8", errors="replace").rstrip("\n\r")
            except Exception:
                line = line_bytes.decode("latin-1", errors="replace").rstrip("\n\r")
            with state.stderr_lock:
                state.stderr_lines.append(line)
                # Keep only last 200 lines
                if len(state.stderr_lines) > 200:
                    state.stderr_lines = state.stderr_lines[-200:]

    stderr_thread = threading.Thread(target=read_stderr, daemon=True)
    stderr_thread.start()
    state.stderr_thread = stderr_thread

    # Start watcher thread
    def watch_process() -> None:
        try:
            exit_code = process.wait()
        except Exception as e:
            logger.error("External process wait failed: %s", e)
            return

        state.stopped = True
        if os.WIFEXITED(exit_code):
            state.exit_code = os.WEXITSTATUS(exit_code)
            state.exit_signal = None
        elif os.WIFSIGNALED(exit_code):
            state.exit_code = None
            state.exit_signal = os.WTERMSIG(exit_code)
        else:
            state.exit_code = exit_code
            state.exit_signal = None

        logger.debug(
            "External process %d exited: code=%s, signal=%s",
            state.handle.pid,
            state.exit_code,
            state.exit_signal,
        )

        # Call exit callback
        if state.on_exit:
            try:
                state.on_exit(state.exit_code, state.exit_signal)
            except Exception as e:
                logger.error("External process on_exit callback failed: %s", e)

    watcher = threading.Thread(target=watch_process, daemon=True)
    watcher.start()

    logger.info("Launched external process pid=%d argv=%s", handle.pid, argv)
    return handle


def terminate(handle: ExternalHandle, grace_ms: int = 2000) -> tuple[int | None, int | None]:
    """Terminate an external process with escalating signals.

    Sends SIGTERM, waits grace_ms, then SIGKILL, then waits again.

    Args:
        handle: The ExternalHandle returned by launch().
        grace_ms: Milliseconds to wait after SIGTERM before SIGKILL.

    Returns:
        (exit_code, signal_number) where exactly one is non-None.
        If exited normally: (code, None)
        If killed by signal: (None, signal)
    """
    pid = handle.pid

    # Send SIGTERM to the process group
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return (None, None)
    except PermissionError:
        # Process might be owned by another user
        pass

    # Wait for graceful exit
    deadline = time.monotonic() + grace_ms / 1000.0
    while time.monotonic() < deadline:
        try:
            waited_pid, status = os.waitpid(pid, os.WNOHANG)
            if waited_pid > 0:
                if os.WIFEXITED(status):
                    return (os.WEXITSTATUS(status), None)
                elif os.WIFSIGNALED(status):
                    return (None, os.WTERMSIG(status))
        except ChildProcessError:
            return (None, None)
        time.sleep(0.01)

    # Force kill with SIGKILL
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return (None, None)
    except PermissionError:
        pass

    # Final wait
    try:
        waited_pid, status = os.waitpid(pid, 0)
        if os.WIFEXITED(status):
            return (os.WEXITSTATUS(status), None)
        elif os.WIFSIGNALED(status):
            return (None, os.WTERMSIG(status))
    except ChildProcessError:
        pass
    except OSError:
        pass

    return (None, None)


def get_stderr_lines(handle: ExternalHandle) -> list[str]:
    """Get captured stderr lines from the process.

    Note: This is a simplified version - in a real implementation,
    you'd maintain a registry of ExternalState objects.
    For now, returns empty list as we don't have a global registry.
    """
    # TODO: Implement a registry to track ExternalState by PID
    return []


# Convenience function for simple fire-and-forget launches
def run_detached(
    argv: list[str],
    env: dict[str, str] | None = None,
    cwd: str | None = None,
) -> ExternalHandle:
    """Launch a process and don't wait for it (fire-and-forget).

    The process is still tracked for termination purposes.
    """
    return launch(argv, env=env, cwd=cwd, on_exit=None)


__all__ = [
    "ExternalHandle",
    "get_stderr_lines",
    "launch",
    "run_detached",
    "terminate",
]
