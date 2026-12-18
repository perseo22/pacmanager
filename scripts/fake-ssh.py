#!/usr/bin/env python3
"""Fake SSH server for backend integration tests (P3-12).

This script simulates an SSH server that can be used to test the
session backend protocol under various conditions:
- Banner output
- Password prompt
- Flood (large data)
- Binary bytes
- Resize handling
- Signal handling
- Early exit
- Missing binary simulation
"""

from __future__ import annotations

import argparse
import os
import select
import signal
import sys
import time


def main() -> int:
    parser = argparse.ArgumentParser(description="Fake SSH server for testing")
    parser.add_argument(
        "--mode",
        choices=[
            "banner",
            "password",
            "flood",
            "binary",
            "resize",
            "signal",
            "early-exit",
            "exit-after",
            "wait-exit",
            "prompt-password",
            "host-key-first-connect",
            "host-key-changed",
            "missing-binary",
            "log-capture",
        ],
        help="Test mode to simulate",
    )
    parser.add_argument(
        "--exit-after",
        type=float,
        metavar="SECONDS",
        help="Exit after specified seconds (shortcut for --mode exit-after --duration)",
    )
    parser.add_argument(
        "--prompt",
        type=str,
        default=argparse.SUPPRESS,
        help="Prompt string for prompt-password mode",
    )
    parser.add_argument(
        "--password-prompt",
        type=str,
        default=argparse.SUPPRESS,
        help="Password prompt string for prompt-password mode",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=1.0,
        help="Duration to run (seconds)",
    )
    parser.add_argument(
        "--size",
        type=int,
        default=10 * 1024 * 1024,  # 10 MB default
        help="Size for flood mode (bytes)",
    )
    parser.add_argument(
        "--exit-code",
        type=int,
        default=0,
        help="Exit code for early-exit mode",
    )
    args = parser.parse_args()

    # Handle --exit-after shortcut
    if args.exit_after is not None:
        return mode_exit_after(args.exit_after)

    # Infer mode from --prompt and --password-prompt if not specified
    if args.mode is None:
        if hasattr(args, "prompt") or hasattr(args, "password_prompt"):
            # Custom prompt or password prompt specified, use prompt-password mode
            args.mode = "prompt-password"
        else:
            parser.error("either --mode or --exit-after is required")

    # Use default prompts if not specified
    prompt = getattr(args, "prompt", "login: ")
    password_prompt = getattr(args, "password_prompt", "Password: ")

    if args.mode == "banner":
        return mode_banner()
    elif args.mode == "password":
        return mode_password()
    elif args.mode == "flood":
        return mode_flood(args.size)
    elif args.mode == "binary":
        return mode_binary()
    elif args.mode == "resize":
        return mode_resize()
    elif args.mode == "signal":
        return mode_signal()
    elif args.mode == "early-exit":
        return mode_early_exit(args.exit_code)
    elif args.mode == "exit-after":
        return mode_exit_after(args.duration)
    elif args.mode == "wait-exit":
        return mode_wait_exit()
    elif args.mode == "prompt-password":
        return mode_prompt_password(prompt, password_prompt)
    elif args.mode == "host-key-first-connect":
        return mode_host_key_first_connect()
    elif args.mode == "host-key-changed":
        return mode_host_key_changed()
    elif args.mode == "missing-binary":
        return mode_missing_binary()
    elif args.mode == "log-capture":
        return mode_log_capture()
    else:
        print(f"Unknown mode: {args.mode}", file=sys.stderr)
        return 1


def mode_banner() -> int:
    """Output a fake SSH banner and wait for input."""
    # Simulate SSH banner
    sys.stdout.write("SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.10\r\n")
    sys.stdout.flush()

    # Wait for client to send something (simulate key exchange)
    time.sleep(0.5)

    # Output fake prompt
    sys.stdout.write("login as: ")
    sys.stdout.flush()

    # Wait for username
    time.sleep(0.5)

    # Output password prompt
    sys.stdout.write("user@host's password: ")
    sys.stdout.flush()

    # Wait for password
    time.sleep(0.5)

    # Simulate successful login
    sys.stdout.write("\r\nWelcome to Ubuntu 24.04.1 LTS (GNU/Linux 6.8.0-1008-azure x86_64)\r\n")
    sys.stdout.write("\r\n")
    sys.stdout.write("user@host:~$ ")
    sys.stdout.flush()

    # Keep running, echo input
    try:
        while True:
            data = os.read(0, 1024)
            if not data:
                break
            # Check for exit command
            if data.strip() == b"exit":
                sys.stdout.write("\r\nlogout\r\n")
                sys.stdout.flush()
                break
            os.write(1, data)
    except (OSError, KeyboardInterrupt):
        pass

    return 0


def mode_password() -> int:
    """Output password prompt and verify input."""
    sys.stdout.write("SSH-2.0-OpenSSH_9.6p1\r\n")
    sys.stdout.flush()

    time.sleep(0.3)

    sys.stdout.write("user@host's password: ")
    sys.stdout.flush()

    # Read password
    try:
        password = sys.stdin.readline()
        if password and password.strip() == "testpass123":
            sys.stdout.write("\r\nAccess granted\r\n")
            sys.stdout.write("$ ")
            sys.stdout.flush()
        else:
            sys.stdout.write("\r\nPermission denied, please try again.\r\n")
            sys.stdout.write("user@host's password: ")
            sys.stdout.flush()
            return 1
    except (OSError, KeyboardInterrupt):
        return 1

    # Keep running
    try:
        while True:
            data = os.read(0, 1024)
            if not data:
                break
            # Check for exit command
            if data.strip() == b"exit":
                sys.stdout.write("\r\nlogout\r\n")
                sys.stdout.flush()
                break
            os.write(1, data)
    except (OSError, KeyboardInterrupt):
        pass

    return 0


def mode_flood(size: int) -> int:
    """Generate a flood of data (default 10 MB)."""
    chunk = b"x" * 4096
    written = 0

    # Give the reader time to set up
    time.sleep(0.1)

    try:
        while written < size:
            # Write in chunks
            remaining = size - written
            to_write = chunk if remaining >= len(chunk) else chunk[:remaining]
            try:
                os.write(1, to_write)
            except BrokenPipeError:
                # Pipe closed by reader
                sys.stderr.write(f"FLOOD_BROKEN_PIPE at {written}\n")
                sys.stderr.flush()
                break
            written += len(to_write)

            # Small delay to not overwhelm the reader
            if written % (1024 * 1024) == 0:
                time.sleep(0.01)  # Increased from 0.001 to 0.01
            else:
                time.sleep(0.001)  # Increased from 0.0001 to 0.001

    except (OSError, KeyboardInterrupt) as e:
        sys.stderr.write(f"FLOOD_EXCEPTION: {e} at {written}\n")
        sys.stderr.flush()

    # Write summary to stderr for verification
    sys.stderr.write(f"FLOOD_WRITTEN={written}\n")
    sys.stderr.flush()

    return 0


def mode_binary() -> int:
    """Output binary data including null bytes and special characters."""
    # Generate various binary patterns (using raw bytes to avoid escape sequence warnings)
    patterns = [
        bytes(range(256)),  # All byte values 0-255
        bytes(
            [
                0x00,
                0x01,
                0x02,
                0x03,
                0x04,
                0x05,
                0x06,
                0x07,
                0x08,
                0x09,
                0x0A,
                0x0B,
                0x0C,
                0x0D,
                0x0E,
                0x0F,
            ]
        ),
        bytes(
            [
                0xFF,
                0xFE,
                0xFD,
                0xFC,
                0xFB,
                0xFA,
                0xF9,
                0xF8,
                0xF7,
                0xF6,
                0xF5,
                0xF4,
                0xF3,
                0xF2,
                0xF1,
                0xF0,
            ]
        ),
        b"\x00" * 1000,  # Many null bytes
        bytes(
            [0x0A, 0x0D, 0x09, 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09]
        ),  # Control characters
    ]

    # Give the reader time to set up
    time.sleep(0.1)

    try:
        for pattern in patterns:
            try:
                os.write(1, pattern)
            except BrokenPipeError:
                break
            time.sleep(0.001)  # Small delay between patterns
    except (OSError, BrokenPipeError):
        pass

    return 0


def mode_resize() -> int:
    """Handle terminal resize signals."""
    # Output initial banner
    sys.stdout.write("SSH-2.0-FakeSSH\r\n")
    sys.stdout.write("$ ")
    sys.stdout.flush()

    # Set up signal handler for SIGWINCH. Only set a flag here: writing via
    # buffered sys.stdout from a signal handler can re-enter a write that is
    # already in progress and raise "reentrant call inside BufferedWriter".
    pending_winch = False

    def handle_sigwinch(signum, frame):
        nonlocal pending_winch
        pending_winch = True

    signal.signal(signal.SIGWINCH, handle_sigwinch)

    # Keep running, but check stdin for exit command
    try:
        while True:
            if pending_winch:
                pending_winch = False
                sys.stdout.write("\r\n[RESIZE RECEIVED]\r\n$ ")
                sys.stdout.flush()

            # Poll stdin with a timeout so a pending SIGWINCH is handled
            # promptly even while no input is arriving.
            try:
                ready, _, _ = select.select([0], [], [], 0.05)
            except (OSError, ValueError):
                ready = []
            if not ready:
                continue
            try:
                data = os.read(0, 1024)
            except OSError:
                continue
            if data and data.strip() == b"exit":
                sys.stdout.write("\r\nlogout\r\n")
                sys.stdout.flush()
                break
            if not data:
                break
    except (OSError, KeyboardInterrupt):
        pass

    return 0


def mode_exit_after(duration: float) -> int:
    """Exit after specified duration (for testing)."""
    sys.stdout.write("SSH-2.0-FakeSSH (exit-after)\r\n")
    sys.stdout.write("$ ")
    sys.stdout.flush()

    time.sleep(duration)
    sys.stderr.write(f"EXIT_AFTER_MODE_EXIT: after {duration}s\n")
    sys.stderr.flush()
    return 0


def mode_wait_exit() -> int:
    """Wait for 'exit' command on stdin, then exit with code 0."""
    sys.stdout.write("SSH-2.0-FakeSSH (wait-exit)\r\n")
    sys.stdout.write("$ ")
    sys.stdout.flush()

    # Keep running, but check stdin for exit command
    try:
        while True:
            # Check for exit command on stdin (non-blocking check)
            try:
                data = os.read(0, 1024)
                if data and data.strip() == b"exit":
                    sys.stdout.write("\r\nlogout\r\n")
                    sys.stdout.flush()
                    break
            except OSError:
                pass
            time.sleep(0.1)
    except (OSError, KeyboardInterrupt):
        pass

    return 0


def mode_prompt_password(prompt: str, password_prompt: str) -> int:
    """Simulate SSH login with prompt and password prompt."""
    sys.stdout.write("SSH-2.0-FakeSSH (prompt-password)\r\n")
    sys.stdout.flush()

    time.sleep(0.5)

    # Output login prompt
    sys.stdout.write(prompt)
    sys.stdout.flush()

    # Wait for username
    try:
        username = sys.stdin.readline()
        if username and username.strip() == "exit":
            sys.stdout.write("\r\nlogout\r\n")
            sys.stdout.flush()
            return 0
    except OSError:
        username = "testuser"

    # Output password prompt
    sys.stdout.write(password_prompt)
    sys.stdout.flush()

    # Wait for password
    try:
        password = sys.stdin.readline()
        if password and password.strip() == "exit":
            sys.stdout.write("\r\nlogout\r\n")
            sys.stdout.flush()
            return 0
    except OSError:
        password = "testpass"

    # Simulate successful login
    sys.stdout.write("\r\nWelcome to Ubuntu 24.04.1 LTS (GNU/Linux 6.8.0-1008-azure x86_64)\r\n")
    sys.stdout.write("\r\n")
    sys.stdout.write("user@host:~$ ")
    sys.stdout.flush()

    # Keep running, echo input
    try:
        while True:
            data = os.read(0, 1024)
            if not data:
                break
            # Check for exit command
            if data.strip() == b"exit":
                sys.stdout.write("\r\nlogout\r\n")
                sys.stdout.flush()
                break
            os.write(1, data)
    except (OSError, KeyboardInterrupt):
        pass

    return 0


def mode_host_key_first_connect() -> int:
    """Simulate SSH first-connect host key verification prompt."""
    sys.stdout.write("SSH-2.0-FakeSSH (host-key-first-connect)\r\n")
    sys.stdout.flush()

    time.sleep(0.5)

    # Output the authenticity warning
    sys.stdout.write(
        "The authenticity of host 'fake-host (192.168.1.100)' can't be established.\r\n"
        "ED25519 key fingerprint is SHA256:abcdef1234567890abcdef1234567890abcdef12.\r\n"
        "This key is not known by any other names.\r\n"
        "Are you sure you want to continue connecting (yes/no/[fingerprint])? "
    )
    sys.stdout.flush()

    # Wait for user response
    try:
        response = sys.stdin.readline().strip().lower()
        if response in ("yes", "y"):
            sys.stdout.write(
                "\r\nWarning: Permanently added 'fake-host' "
                "(ED25519) to the list of known hosts.\r\n"
            )
            sys.stdout.flush()
            # Simulate successful login
            sys.stdout.write(
                "\r\nWelcome to Ubuntu 24.04.1 LTS (GNU/Linux 6.8.0-1008-azure x86_64)\r\n"
            )
            sys.stdout.write("\r\n")
            sys.stdout.write("user@host:~$ ")
            sys.stdout.flush()
        elif response in ("no", "n"):
            sys.stdout.write("\r\nHost key verification failed.\r\n")
            sys.stdout.flush()
            return 1
        else:
            sys.stdout.write("\r\nPlease type 'yes' or 'no'.\r\n")
            sys.stdout.flush()
            return 1
    except (OSError, KeyboardInterrupt):
        return 1

    # Keep running, echo input
    try:
        while True:
            data = os.read(0, 1024)
            if not data:
                break
            if data.strip() == b"exit":
                sys.stdout.write("\r\nlogout\r\n")
                sys.stdout.flush()
                break
            os.write(1, data)
    except (OSError, KeyboardInterrupt):
        pass

    return 0


def mode_host_key_changed() -> int:
    """Simulate SSH changed host key warning (man-in-the-middle detection)."""
    sys.stdout.write("SSH-2.0-FakeSSH (host-key-changed)\r\n")
    sys.stdout.flush()

    time.sleep(0.5)

    # Output the changed key warning (the famous "REMOTE HOST IDENTIFICATION HAS CHANGED" message)
    sys.stdout.write(
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\r\n"
        "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\r\n"
        "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\r\n"
        "IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!\r\n"
        "Someone could be eavesdropping on you right now (man-in-the-middle attack)!\r\n"
        "It is also possible that a host key has just been changed.\r\n"
        "The fingerprint for the ED25519 key sent by the remote host is\r\n"
        "SHA256:newhash1234567890newhash1234567890newhash12345678.\r\n"
        "Please contact your system administrator.\r\n"
        "Add correct host key in ~/.ssh/known_hosts to get rid of this message.\r\n"
        "Offending ECDSA key in ~/.ssh/known_hosts:1\r\n"
        "  remove with:\r\n"
        '  ssh-keygen -f "~/.ssh/known_hosts" -R "fake-host"\r\n'
        "Host key for fake-host has changed and you have requested strict checking.\r\n"
        "Host key verification failed.\r\n"
    )
    sys.stdout.flush()

    # For changed key, we DO NOT auto-accept. The test should verify
    # that the UI shows a prominent warning and requires explicit action.
    # The backend should detect this and show a warning banner.
    # For now, we just exit with failure to simulate the connection being dropped.
    return 1


def mode_signal() -> int:
    """Handle various signals - exits quickly for testing."""
    sys.stdout.write("SSH-2.0-FakeSSH (signal test)\r\n")
    sys.stdout.write("$ ")
    sys.stdout.flush()

    # Exit quickly for testing
    time.sleep(0.1)
    sys.stderr.write("SIGNAL_MODE_EXIT: quick exit\n")
    sys.stderr.flush()
    return 0


def mode_early_exit(exit_code: int) -> int:
    """Exit early with a specific code."""
    sys.stdout.write("SSH-2.0-FakeSSH (early exit)\r\n")
    sys.stdout.flush()
    time.sleep(0.1)
    return exit_code


def mode_missing_binary() -> int:
    """Simulate a missing binary error."""
    sys.stderr.write("bash: ssh: command not found\r\n")
    sys.stderr.flush()
    return 127  # Standard "command not found" exit code


def mode_log_capture() -> int:
    """Test log capture - output to both stdout and stderr."""
    # Simulate session log output
    for i in range(100):
        sys.stdout.write(f"stdout line {i}\n")
        sys.stderr.write(f"stderr line {i}\n")

    # Flush
    sys.stdout.flush()
    sys.stderr.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
