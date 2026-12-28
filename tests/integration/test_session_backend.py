"""Integration tests for session backend executable (plan P3-04).

Uses subprocess.run with multi-line input for each test scenario.
"""

from __future__ import annotations

import base64
import contextlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
FAKE_SSH = str(PROJECT_ROOT / "scripts" / "fake-ssh.py")
VENV_PYTHON = sys.executable
BACKEND_SCRIPT = str(PROJECT_ROOT / "src" / "pac_manager" / "backends" / "session_backend.py")


def _run_backend(input_messages: list[dict], cwd: str | None = None) -> subprocess.CompletedProcess:
    """Run the backend with a series of input messages, return completed process."""
    input_data = "".join(json.dumps(msg, separators=(",", ":")) + "\n" for msg in input_messages)
    return subprocess.run(
        [
            sys.executable,
            str(PROJECT_ROOT / "src" / "pac_manager" / "backends" / "session_backend.py"),
        ],
        input=input_data.encode(),
        capture_output=True,
        cwd=cwd or str(PROJECT_ROOT),
        timeout=10,
    )


def _parse_output(stdout: bytes) -> list[dict]:
    """Parse backend stdout into list of message dicts."""
    messages = []
    for line in stdout.decode().strip().split("\n"):
        if line.strip():
            with contextlib.suppress(json.JSONDecodeError):
                messages.append(json.loads(line))
    return messages


def test_start_ready_output_exit():
    """Test basic start -> ready -> output -> exit flow with fake SSH."""
    messages = [
        {
            "v": 1,
            "id": "s-test1",
            "type": "start",
            "payload": {
                "argv": [
                    sys.executable,
                    "/home/david/Projects/pac-manager/scripts/fake-ssh.py",
                    "--mode",
                    "wait-exit",
                ],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {
            "v": 1,
            "id": "s-test1",
            "type": "write",
            "payload": {"data": base64.b64encode(b"ls\n").decode()},
        },
        {
            "v": 1,
            "id": "s-test1",
            "type": "write",
            "payload": {"data": base64.b64encode(b"exit\n").decode()},
        },
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    # Find ready message
    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1
    ready = ready_msgs[0]
    assert ready["id"] == "s-test1"
    assert "pid" in ready["payload"]
    assert "tty" in ready["payload"]

    # Find output messages
    output_msgs = [m for m in messages_out if m["type"] == "output"]
    assert len(output_msgs) >= 2  # banner + ls echo

    # First output should be banner
    first_output = base64.b64decode(output_msgs[0]["payload"]["data"])
    assert b"SSH-2.0-FakeSSH (wait-exit)" in first_output

    # Second output should be echoed ls
    second_output = base64.b64decode(output_msgs[1]["payload"]["data"])
    assert b"ls" in second_output

    # Find exit message
    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    exit_msg = exit_msgs[0]
    assert exit_msg["id"] == "s-test1"
    assert exit_msg["payload"]["code"] == 0


def test_start_with_expect_rule():
    """Test that start message accepts expect rules and creates expect engine."""
    messages = [
        {
            "v": 1,
            "id": "s-test2",
            "type": "start",
            "payload": {
                "argv": [
                    sys.executable,
                    "/home/david/Projects/pac-manager/scripts/fake-ssh.py",
                    "--prompt",
                    "login: ",
                    "--password-prompt",
                    "Password: ",
                ],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [
                    {
                        "expect": "login:",
                        "send": "testuser\n",
                        "delay_ms": 100,
                        "timeout_ms": 5000,
                        "once": True,
                        "enabled": True,
                        "case_sensitive": False,
                        "on_timeout": "notify",
                    }
                ],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {
            "v": 1,
            "id": "s-test2",
            "type": "write",
            "payload": {"data": base64.b64encode(b"exit\n").decode()},
        },
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    # Find ready message - verifies expect engine was created without error
    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1

    # Find exit message - session completes successfully
    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    assert exit_msgs[0]["payload"]["code"] == 0

    # Note: Full expect rule integration (matching prompts, sending credentials)
    # is tested in unit tests for ExpectEngine. This test verifies the backend
    # accepts expect rules in start message and creates the engine without error.


def test_resize():
    """Test resize message changes terminal size."""
    messages = [
        {
            "v": 1,
            "id": "s-test3",
            "type": "start",
            "payload": {
                "argv": [
                    sys.executable,
                    "/home/david/Projects/pac-manager/scripts/fake-ssh.py",
                    "--mode",
                    "wait-exit",
                ],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {"v": 1, "id": "s-test3", "type": "resize", "payload": {"rows": 40, "cols": 120}},
        {
            "v": 1,
            "id": "s-test3",
            "type": "write",
            "payload": {"data": base64.b64encode(b"exit\n").decode()},
        },
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    # Should have ready, output, exit
    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1

    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    assert exit_msgs[0]["payload"]["code"] == 0


def test_signal():
    """Test signal message sends signal to child."""
    messages = [
        {
            "v": 1,
            "id": "s-test4",
            "type": "start",
            "payload": {
                "argv": [sys.executable, "/home/david/Projects/pac-manager/scripts/fake-ssh.py"],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {"v": 1, "id": "s-test4", "type": "signal", "payload": {"signal": "SIGTERM"}},
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    # Should have ready, then exit (due to SIGTERM)
    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1

    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    # Exit due to signal
    assert exit_msgs[0]["payload"]["signal"] == "SIGTERM" or exit_msgs[0]["payload"]["code"] is None


def test_shutdown():
    """Test shutdown message gracefully terminates session."""
    messages = [
        {
            "v": 1,
            "id": "s-test5",
            "type": "start",
            "payload": {
                "argv": [sys.executable, "/home/david/Projects/pac-manager/scripts/fake-ssh.py"],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {"v": 1, "id": "s-test5", "type": "shutdown", "payload": {"grace_ms": 1000}},
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1

    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    assert exit_msgs[0]["id"] == "s-test5"


def test_malformed_json_returns_protocol_error():
    """Test that malformed JSON returns protocol error."""
    # Use subprocess.run directly for raw input
    result = subprocess.run(
        [
            sys.executable,
            "/home/david/Projects/pac-manager/src/pac_manager/backends/session_backend.py",
        ],
        input=b"not valid json\n",
        capture_output=True,
        cwd="/home/david/Projects/pac-manager",
        timeout=10,
    )
    messages_out = _parse_output(result.stdout)
    error_msgs = [m for m in messages_out if m["type"] == "error"]
    assert len(error_msgs) >= 1
    assert error_msgs[0]["payload"]["code"] == "protocol"


def test_unknown_type_ignored():
    """Test that unknown message types are ignored."""
    messages = [
        {
            "v": 1,
            "id": "s-test6",
            "type": "start",
            "payload": {
                "argv": [
                    sys.executable,
                    "/home/david/Projects/pac-manager/scripts/fake-ssh.py",
                    "--mode",
                    "wait-exit",
                ],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {"v": 1, "id": "s-test6", "type": "unknown_type_xyz", "payload": {}},
        {
            "v": 1,
            "id": "s-test6",
            "type": "write",
            "payload": {"data": base64.b64encode(b"exit\n").decode()},
        },
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1

    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    assert exit_msgs[0]["payload"]["code"] == 0


def test_write_payloads_are_never_logged():
    """Write payloads carry the auto-sent password — the DEBUG logs must
    never contain their content.

    Field report 2026-12-28: a ``pac --debug`` run logged the plaintext
    secret (``_handle_write called with payload.data=…``) and the raw
    stdin envelope (base64 — trivially reversible). The backend now logs
    sizes only; this pins it. The backend logs at DEBUG unconditionally,
    so stderr carries every debug line.
    """
    secret = b"SUPERSECRET-TOKEN-DO-NOT-LOG-9f3a"
    messages = [
        {
            "v": 1,
            "id": "s-redact",
            "type": "start",
            "payload": {
                "argv": [
                    sys.executable,
                    "/home/david/Projects/pac-manager/scripts/fake-ssh.py",
                    "--mode",
                    "wait-exit",
                ],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
        {
            "v": 1,
            "id": "s-redact",
            "type": "write",
            "payload": {"data": base64.b64encode(secret).decode()},
        },
        {
            "v": 1,
            "id": "s-redact",
            "type": "write",
            "payload": {"data": base64.b64encode(b"exit\n").decode()},
        },
    ]

    result = _run_backend(messages)
    stderr = result.stderr

    # The secret must appear in neither form (plaintext nor base64 envelope).
    assert secret not in stderr
    assert base64.b64encode(secret) not in stderr

    # The size-only replacements are present (the debug lines still work).
    assert b"_handle_write called with" in stderr
    assert b"Received stdin:" in stderr


def test_session_logging(tmp_path):
    """Test session logging to file."""
    log_file = tmp_path / "session.log"

    messages = [
        {
            "v": 1,
            "id": "s-test7",
            "type": "start",
            "payload": {
                "argv": [
                    sys.executable,
                    "/home/david/Projects/pac-manager/scripts/fake-ssh.py",
                    "--mode",
                    "wait-exit",
                ],
                "env": {"TERM": "xterm-256color"},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": True,
                    "path": str(log_file),
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": ["secret"],
                "close_on_child_exit": True,
            },
        },
        {
            "v": 1,
            "id": "s-test7",
            "type": "write",
            "payload": {"data": base64.b64encode(b"echo secret\n").decode()},
        },
        {
            "v": 1,
            "id": "s-test7",
            "type": "write",
            "payload": {"data": base64.b64encode(b"exit\n").decode()},
        },
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    ready_msgs = [m for m in messages_out if m["type"] == "ready"]
    assert len(ready_msgs) == 1

    # Check log event
    log_msgs = [m for m in messages_out if m["type"] == "log"]
    assert len(log_msgs) >= 1
    assert log_msgs[0]["payload"]["started"] is True

    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) == 1
    assert exit_msgs[0]["payload"]["code"] == 0

    # Check log file was created and contains redacted content
    assert log_file.exists()
    content = log_file.read_text()
    assert "********" in content  # secret should be redacted
    assert "secret" not in content


def test_spawn_failure_returns_error_then_exit():
    """Test that spawn failure emits error then exit with code 127."""
    messages = [
        {
            "v": 1,
            "id": "s-test8",
            "type": "start",
            "payload": {
                "argv": ["/nonexistent/binary/that/does/not/exist"],
                "env": {},
                "cwd": "/home/david/Projects/pac-manager",
                "term": {"rows": 24, "cols": 80},
                "expect": [],
                "log": {
                    "enabled": False,
                    "path": "",
                    "timestamp_lines": False,
                    "rotate_size_mb": 0,
                },
                "redact": [],
                "close_on_child_exit": True,
            },
        },
    ]

    result = _run_backend(messages)
    messages_out = _parse_output(result.stdout)

    # Should get error
    error_msgs = [m for m in messages_out if m["type"] == "error"]
    assert len(error_msgs) >= 1
    assert error_msgs[0]["payload"]["code"] == "spawn_failed"

    # Should get exit with code 127
    exit_msgs = [m for m in messages_out if m["type"] == "exit"]
    assert len(exit_msgs) >= 1
    assert exit_msgs[0]["payload"]["code"] == 127


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
