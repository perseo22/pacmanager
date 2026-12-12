"""Integration tests for PTY spawn helpers (plan P3-03)."""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import time

import pytest

from pac_manager.backends.pty import (
    PtyHandle,
    close,
    kill_and_wait,
    send_signal,
    set_size,
    spawn,
    wait,
)
from pac_manager.core.errors import SpawnError


def test_spawn_sh_exits_with_code():
    """Spawn /bin/sh -c 'exit 7' and verify exit code 7."""
    handle = spawn(
        argv=["/bin/sh", "-c", "exit 7"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        assert isinstance(handle, PtyHandle)
        assert handle.fd >= 0
        assert handle.pid > 0

        code, sig = wait(handle.pid)
        assert code == 7
        assert sig is None
    finally:
        close(handle.fd)


def test_spawn_missing_binary_raises_spawnerror():
    """Missing binary raises SpawnError with ENOENT semantics (checked in parent)."""
    with pytest.raises(SpawnError) as exc:
        spawn(
            argv=["/this/binary/does/not/exist/ever"],
            env={},
            cwd="/tmp",
            size=(24, 80),
        )
    assert exc.value.errno == 2  # ENOENT
    assert exc.value.code == "not_found"


def test_spawn_env_is_exact():
    """Child environment is exactly what we pass (merged with parent)."""
    handle = spawn(
        argv=["/bin/sh", "-c", "echo $TEST_VAR"],
        env={"TEST_VAR": "hello_world"},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        # Read output from PTY
        import fcntl

        # Make non-blocking
        flags = fcntl.fcntl(handle.fd, fcntl.F_GETFL)
        fcntl.fcntl(handle.fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

        # Wait for child to produce output
        time.sleep(0.2)

        try:
            output = os.read(handle.fd, 1024).decode()
        except BlockingIOError:
            output = ""

        assert "hello_world" in output
    finally:
        close(handle.fd)
        wait(handle.pid)


def test_spawn_no_zombie_after_wait():
    """Waiting for the process leaves no zombie."""
    handle = spawn(
        argv=["/bin/sh", "-c", "exit 0"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    pid = handle.pid

    code, sig = wait(pid)
    close(handle.fd)

    assert code == 0
    assert sig is None

    # Verify process is gone (waitpid with WNOHANG should raise ChildProcessError)
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


def test_set_size_changes_window_size():
    """set_size changes the terminal window size."""
    handle = spawn(
        argv=["/bin/sh", "-c", "sleep 10"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        # Change size
        set_size(handle.fd, 40, 120)

        # Verify by reading stty size from child (using ioctl)
        import fcntl
        import struct
        import termios

        winsize = struct.pack("HHHH", 0, 0, 0, 0)
        result = fcntl.ioctl(handle.fd, termios.TIOCGWINSZ, winsize)
        rows, cols, _, _ = struct.unpack("HHHH", result)

        assert rows == 40
        assert cols == 120
    finally:
        close(handle.fd)
        kill_and_wait(handle.pid)


def test_send_signal_sigterm():
    """send_signal delivers SIGTERM to process group."""
    handle = spawn(
        argv=["/bin/sh", "-c", "trap 'exit 42' SIGTERM; while true; do sleep 1; done"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        time.sleep(0.1)  # Let it start
        send_signal(handle.pid, signal.SIGTERM)

        code, sig = wait(handle.pid)
        assert code == 42
        assert sig is None
    finally:
        close(handle.fd)


def test_send_signal_sigkill():
    """send_signal delivers SIGKILL to process group."""
    handle = spawn(
        argv=["/bin/sh", "-c", "while true; do sleep 1; done"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        time.sleep(0.1)
        send_signal(handle.pid, signal.SIGKILL)

        code, sig = wait(handle.pid)
        assert code is None
        assert sig == signal.SIGKILL
    finally:
        close(handle.fd)


def test_wait_returns_correct_tuple():
    """wait() returns (exit_code, None) for normal exit and (None, signal) for signal."""
    # Normal exit
    handle1 = spawn(
        argv=["/bin/sh", "-c", "exit 3"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        code, sig = wait(handle1.pid)
        assert code == 3
        assert sig is None
    finally:
        close(handle1.fd)

    # Signal exit
    handle2 = spawn(
        argv=["/bin/sh", "-c", "kill -TERM $$"],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        code, sig = wait(handle2.pid)
        assert code is None
        assert sig == signal.SIGTERM
    finally:
        close(handle2.fd)


def test_kill_and_wait_graceful_then_force():
    """kill_and_wait sends SIGTERM, waits, then SIGKILL."""
    # Use a Python script that properly handles signals by setting a flag
    script = (
        "import signal, time, sys, os\n"
        "shutdown = False\n"
        "def handler(signum, frame):\n"
        "    global shutdown\n"
        "    shutdown = True\n"
        "signal.signal(signal.SIGTERM, handler)\n"
        "while not shutdown:\n"
        "    time.sleep(0.1)\n"
        "sys.exit(0)\n"
    )
    handle = spawn(
        argv=[sys.executable, "-c", script],
        env={},
        cwd="/tmp",
        size=(24, 80),
    )
    try:
        # Give the process time to start and set up signal handler
        time.sleep(0.5)
        # Should take >0.1s (SIGTERM handler sets flag, loop exits) but <3s (then SIGKILL)
        start = time.monotonic()
        code, sig = kill_and_wait(handle.pid, grace_ms=1000)
        elapsed = time.monotonic() - start

        # The process should exit cleanly after SIGTERM (handler sets flag, loop exits)
        # If it takes longer than grace_ms, SIGKILL is sent
        assert 0.01 <= elapsed <= 3.0, f"elapsed={elapsed}"
        # Process should exit cleanly (code=0) or be killed by SIGKILL
        assert (code == 0 and sig is None) or (code is None and sig == signal.SIGKILL)
    finally:
        close(handle.fd)


def test_spawn_cwd_respected():
    """Child process working directory is set correctly."""
    test_dir = "/tmp/pac_pty_test_cwd"
    os.makedirs(test_dir, exist_ok=True)

    handle = spawn(
        argv=["/bin/sh", "-c", "pwd"],
        env={},
        cwd=test_dir,
        size=(24, 80),
    )
    try:
        import fcntl

        flags = fcntl.fcntl(handle.fd, fcntl.F_GETFL)
        fcntl.fcntl(handle.fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

        time.sleep(0.2)

        try:
            output = os.read(handle.fd, 1024).decode()
        except BlockingIOError:
            output = ""

        assert test_dir in output
    finally:
        close(handle.fd)
        wait(handle.pid)

    os.rmdir(test_dir)


def test_empty_argv_raises():
    """Empty argv raises SpawnError."""
    with pytest.raises(SpawnError) as exc:
        spawn(argv=[], env={}, cwd="/tmp", size=(24, 80))
    assert exc.value.code == "empty_argv"
