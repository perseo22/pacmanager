"""PTY spawn helpers (plan P3-03).

Provides reliable child process management under a pseudo-terminal.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import signal
import struct
import sys
import termios
import time
import warnings
from dataclasses import dataclass
from pathlib import Path

from pac_manager.core.errors import SpawnError


@dataclass(frozen=True, slots=True)
class PtyHandle:
    """Handle to a PTY child process.

    Attributes:
        fd: File descriptor for the PTY master side.
        pid: Process ID of the child.
    """

    fd: int
    pid: int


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


def spawn(
    argv: list[str],
    env: dict[str, str],
    cwd: str,
    size: tuple[int, int],
) -> PtyHandle:
    """Spawn a child process under a new PTY.

    Args:
        argv: Argument vector for the child process (no shell).
        env: Environment variables for the child.
        cwd: Working directory for the child.
        size: Terminal size as (rows, cols).

    Returns:
        PtyHandle with master fd and child pid.

    Raises:
        SpawnError: If spawning fails (ENOENT, EACCES, etc.).
    """
    # Validate argv first
    if not argv:
        raise SpawnError("empty argv", code="empty_argv")

    # Resolve executable in parent to fail fast
    executable = _resolve_executable(argv)

    # Prepare the child environment in the PARENT, before the fork: Python
    # allocations between fork() and exec() in a multi-threaded process can
    # deadlock (the child would inherit a possibly-held malloc lock), so the
    # fork->exec window is kept to syscalls + signal resets + exec.
    child_env = os.environ.copy()
    child_env.update(env)

    # Open PTY master/slave pair
    master_fd, slave_fd = os.openpty()

    try:
        # Python 3.14 warns that fork() from a multi-threaded process can
        # deadlock the child. This call is deliberate and the fork->exec
        # window above is limited to async-signal-safe syscalls; POSIX has no
        # API that allocates a controlling PTY without fork.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
    except OSError as e:
        os.close(master_fd)
        os.close(slave_fd)
        raise SpawnError(f"fork failed: {e}", errno=e.errno, code="fork_failed") from e

    if pid == 0:
        # Child process
        try:
            # Close master side in child
            os.close(master_fd)

            # Create new session and process group
            os.setsid()

            # Claim controlling TTY
            fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

            # Set terminal size
            rows, cols = size
            winsize = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)

            # Redirect stdin/stdout/stderr to slave PTY
            os.dup2(slave_fd, 0)
            os.dup2(slave_fd, 1)
            os.dup2(slave_fd, 2)
            if slave_fd > 2:
                os.close(slave_fd)

            # Reset signal handlers to defaults
            for sig in (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)

            # Change to working directory
            os.chdir(cwd)

            # Exec (child_env was prepared in the parent before the fork)
            os.execvpe(executable, argv, child_env)
        except Exception as e:
            # If exec fails, print error and exit with 127-like code
            sys.stderr.write(f"pac-manager: spawn failed: {e}\n")
            sys.stderr.flush()
            os._exit(127)
    else:
        # Parent process
        os.close(slave_fd)

        try:
            return PtyHandle(fd=master_fd, pid=pid)
        except Exception:
            # Clean up on failure
            with contextlib.suppress(OSError):
                os.close(master_fd)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)
            raise


def set_size(fd: int, rows: int, cols: int) -> None:
    """Set the terminal window size."""
    winsize = struct.pack("HHHH", rows, cols, 0, 0)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)


def send_signal(pid: int, sig: signal.Signals | int) -> None:
    """Send a signal to the child process group."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(pid, sig)


def wait(pid: int) -> tuple[int | None, int | None]:
    """Wait for the child process to exit.

    Returns:
        (exit_code, signal_number) where exactly one is non-None.
        If exited normally: (code, None)
        If killed by signal: (None, signal)
    """
    try:
        pid, status = os.waitpid(pid, 0)
    except ChildProcessError:
        # Already reaped
        return (None, None)

    if os.WIFEXITED(status):
        return (os.WEXITSTATUS(status), None)
    elif os.WIFSIGNALED(status):
        return (None, os.WTERMSIG(status))
    else:
        return (None, None)


def close(fd: int) -> None:
    """Close the PTY master file descriptor."""
    with contextlib.suppress(OSError):
        os.close(fd)


def kill_and_wait(pid: int, grace_ms: int = 2000) -> tuple[int | None, int | None]:
    """Kill a process with escalating signals and wait for it to exit.

    Sends SIGTERM, waits grace_ms, then SIGKILL, then waits again.

    Returns:
        (exit_code, signal_number) as from wait().
    """
    # Send SIGTERM
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return (None, None)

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

    # Force kill
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        return (None, None)

    # Final wait
    try:
        waited_pid, status = os.waitpid(pid, 0)
        if os.WIFEXITED(status):
            return (os.WEXITSTATUS(status), None)
        elif os.WIFSIGNALED(status):
            return (None, os.WTERMSIG(status))
    except ChildProcessError:
        pass

    return (None, None)
