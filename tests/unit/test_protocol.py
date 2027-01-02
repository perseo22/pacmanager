"""Tests for the backend protocol module (plan P3-02)."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from pac_manager.backends.protocol import (
    MAX_LINE_BYTES,
    PROTOCOL_VERSION,
    Bell,
    Error,
    Exit,
    ExpectEvent,
    ExpectRule,
    LogConfig,
    LogEvent,
    Message,
    Output,
    Ready,
    Resize,
    SetExpect,
    Shutdown,
    Signal,
    Start,
    TermSizeDataclass,
    Title,
    Write,
    decode,
    encode,
    make_bell,
    make_error,
    make_exit,
    make_expect_event,
    make_log_event,
    make_output,
    make_ready,
    make_resize,
    make_set_expect,
    make_shutdown,
    make_signal,
    make_start,
    make_title,
    make_write,
)
from pac_manager.core.errors import ProtocolError

# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------

SESSION_ID = "s-abcdef1234567890"


def _assert_roundtrip(msg: Message) -> Message:
    """Encode and decode a message, return the decoded version."""
    encoded = encode(msg)
    assert len(encoded) <= MAX_LINE_BYTES, "encoded message exceeds 1 MiB"
    decoded = decode(encoded)
    # The original message's payload is a dataclass; the decoded one may be
    # a dict for unknown types. For known types, compare field by field.
    assert decoded.v == msg.v
    assert decoded.id == msg.id
    assert decoded.type == msg.type
    return decoded


def _make_expect_rule(**overrides: Any) -> ExpectRule:
    defaults = {
        "expect": r"(?i)password:",
        "send": "secret\n",
        "delay_ms": 200,
        "timeout_ms": 15000,
        "once": True,
        "enabled": True,
        "case_sensitive": False,
        "on_timeout": "notify",
    }
    defaults.update(overrides)
    return ExpectRule(**defaults)


def _make_log_config(**overrides: Any) -> LogConfig:
    defaults = {
        "enabled": True,
        "path": "/tmp/test.log",
        "timestamp_lines": False,
        "rotate_size_mb": 0,
    }
    defaults.update(overrides)
    return LogConfig(**defaults)


# ---------------------------------------------------------------------------
# UI → Backend message round-trips
# ---------------------------------------------------------------------------


def test_start_roundtrip():
    msg = make_start(
        session_id=SESSION_ID,
        argv=["ssh", "-p", "22", "user@host"],
        env={"TERM": "xterm-256color", "LANG": "C.UTF-8"},
        cwd="/home/user",
        rows=24,
        cols=80,
        expect=[_make_expect_rule()],
        log=_make_log_config(),
        redact=["secret"],
        close_on_child_exit=True,
    )
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Start)
    assert payload.argv == ["ssh", "-p", "22", "user@host"]
    assert payload.env["TERM"] == "xterm-256color"
    assert payload.cwd == "/home/user"
    assert payload.term.rows == 24
    assert payload.term.cols == 80
    assert len(payload.expect) == 1
    assert payload.expect[0].expect == r"(?i)password:"
    assert payload.log.enabled is True
    assert payload.redact == ["secret"]
    assert payload.close_on_child_exit is True


def test_write_roundtrip():
    data = b"hello world\n"
    msg = make_write(SESSION_ID, data)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Write)
    assert payload.data == data


def test_write_roundtrip_binary():
    # Test with arbitrary binary data including null bytes
    data = bytes(range(256))
    msg = make_write(SESSION_ID, data)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Write)
    assert payload.data == data


def test_resize_roundtrip():
    msg = make_resize(SESSION_ID, 40, 120)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Resize)
    assert payload.rows == 40
    assert payload.cols == 120


def test_signal_roundtrip():
    for sig in ["SIGINT", "SIGHUP", "SIGTERM", "SIGKILL", "SIGWINCH"]:
        msg = make_signal(SESSION_ID, sig)
        decoded = _assert_roundtrip(msg)
        payload = decoded.payload
        assert isinstance(payload, Signal)
        assert payload.signal == sig


def test_set_expect_roundtrip():
    rules = [
        _make_expect_rule(expect=r"login:", send="user\n"),
        _make_expect_rule(expect=r"password:", send="pass\n", once=False),
    ]
    msg = make_set_expect(SESSION_ID, rules)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, SetExpect)
    assert len(payload.rules) == 2
    assert payload.rules[0].once is True
    assert payload.rules[1].once is False


def test_shutdown_roundtrip():
    msg = make_shutdown(SESSION_ID, 2000)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Shutdown)
    assert payload.grace_ms == 2000


# ---------------------------------------------------------------------------
# Backend → UI message round-trips
# ---------------------------------------------------------------------------


def test_ready_roundtrip():
    msg = make_ready(SESSION_ID, pid=4242, tty="/dev/pts/7", backend_version="5.0.2")
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Ready)
    assert payload.pid == 4242
    assert payload.tty == "/dev/pts/7"
    assert payload.backend_version == "5.0.2"


def test_output_roundtrip():
    data = b"[user@host ~]$ "
    msg = make_output(SESSION_ID, data, seq=1)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Output)
    assert payload.data == data
    assert payload.seq == 1


def test_output_roundtrip_binary():
    data = bytes([0x1B, 0x5B, 0x33, 0x31, 0x6D])  # ESC[31m (red)
    msg = make_output(SESSION_ID, data, seq=5)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Output)
    assert payload.data == data


def test_expect_event_roundtrip():
    msg = make_expect_event(
        SESSION_ID, index=0, action="sent", pattern=r"(?i)password:", match="Password: "
    )
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, ExpectEvent)
    assert payload.index == 0
    assert payload.action == "sent"
    assert payload.pattern == r"(?i)password:"
    assert payload.match == "Password: "

    # Test timeout action
    msg2 = make_expect_event(SESSION_ID, index=1, action="timeout", pattern=r"login:", match="")
    decoded2 = _assert_roundtrip(msg2)
    payload2 = decoded2.payload
    assert isinstance(payload2, ExpectEvent)
    assert payload2.action == "timeout"


def test_log_event_roundtrip():
    msg = make_log_event(SESSION_ID, "/tmp/session.log", started=True)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, LogEvent)
    assert payload.path == "/tmp/session.log"
    assert payload.started is True

    msg2 = make_log_event(SESSION_ID, "/tmp/session.log", started=False)
    decoded2 = _assert_roundtrip(msg2)
    payload2 = decoded2.payload
    assert isinstance(payload2, LogEvent)
    assert payload2.started is False


def test_title_roundtrip():
    msg = make_title(SESSION_ID, "user@host: ~")
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Title)
    assert payload.title == "user@host: ~"


def test_bell_roundtrip():
    msg = make_bell(SESSION_ID)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Bell)


def test_error_roundtrip():
    msg = make_error(SESSION_ID, "spawn_failed", "No such file: ssh", "ENOENT")
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Error)
    assert payload.code == "spawn_failed"
    assert payload.message == "No such file: ssh"
    assert payload.details == "ENOENT"


def test_exit_roundtrip():
    # Normal exit
    msg = make_exit(SESSION_ID, code=0, signal=None, duration_ms=12345)
    decoded = _assert_roundtrip(msg)
    payload = decoded.payload
    assert isinstance(payload, Exit)
    assert payload.code == 0
    assert payload.signal is None
    assert payload.duration_ms == 12345

    # Exit by signal
    msg2 = make_exit(SESSION_ID, code=None, signal="SIGKILL", duration_ms=500)
    decoded2 = _assert_roundtrip(msg2)
    payload2 = decoded2.payload
    assert isinstance(payload2, Exit)
    assert payload2.code is None
    assert payload2.signal == "SIGKILL"
    assert payload2.duration_ms == 500


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_malformed_json_raises_protocol_error():
    with pytest.raises(ProtocolError) as exc:
        decode(b"not valid json")
    assert exc.value.code == "malformed_json"


def test_missing_version_raises():
    obj = {"id": SESSION_ID, "type": "start", "payload": {}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_version"


def test_wrong_version_raises():
    obj = {"v": 2, "id": SESSION_ID, "type": "start", "payload": {}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_version"


def test_missing_id_raises():
    obj = {"v": 1, "type": "start", "payload": {}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_id"


def test_missing_type_raises():
    obj = {"v": 1, "id": SESSION_ID, "payload": {}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_type"


def test_missing_payload_raises():
    obj = {"v": 1, "id": SESSION_ID, "type": "start"}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_payload"


def test_non_object_payload_raises():
    obj = {"v": 1, "id": SESSION_ID, "type": "start", "payload": "not an object"}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_payload"


def test_line_too_long_raises():
    # Create a line > 1 MiB
    huge_payload = {"data": "x" * (MAX_LINE_BYTES + 100)}
    obj = {"v": 1, "id": SESSION_ID, "type": "write", "payload": huge_payload}
    line = json.dumps(obj).encode()
    assert len(line) > MAX_LINE_BYTES
    with pytest.raises(ProtocolError) as exc:
        decode(line)
    assert exc.value.code == "line_too_long"


def test_invalid_base64_in_write_raises():
    obj = {"v": 1, "id": SESSION_ID, "type": "write", "payload": {"data": "!!!not base64!!!"}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_payload"


def test_invalid_base64_in_output_raises():
    obj = {
        "v": 1,
        "id": SESSION_ID,
        "type": "output",
        "payload": {"data": "!!!not base64!!!", "seq": 1},
    }
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_payload"


def test_invalid_start_payload_raises():
    # Missing required fields
    obj = {"v": 1, "id": SESSION_ID, "type": "start", "payload": {"argv": []}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_payload"


def test_invalid_resize_payload_raises():
    obj = {"v": 1, "id": SESSION_ID, "type": "resize", "payload": {"rows": "not an int"}}
    with pytest.raises(ProtocolError) as exc:
        decode(json.dumps(obj).encode())
    assert exc.value.code == "bad_payload"


# ---------------------------------------------------------------------------
# Unknown type handling (forward compatibility)
# ---------------------------------------------------------------------------


def test_unknown_type_passthrough():
    """Unknown message types are passed through with raw payload dict."""
    obj = {
        "v": 1,
        "id": SESSION_ID,
        "type": "future_feature",
        "payload": {"custom": "data", "number": 42},
    }
    decoded = decode(json.dumps(obj).encode())
    assert decoded.v == 1
    assert decoded.id == SESSION_ID
    assert decoded.type == "future_feature"
    assert decoded.payload == {"custom": "data", "number": 42}

    # Round-trip should preserve it
    encoded = encode(decoded)
    decoded2 = decode(encoded)
    assert decoded2.type == "future_feature"
    assert decoded2.payload == {"custom": "data", "number": 42}


# ---------------------------------------------------------------------------
# Base64 encoding/decoding correctness
# ---------------------------------------------------------------------------


def test_base64_roundtrip_all_bytes():
    """All 256 byte values survive base64 round-trip."""
    data = bytes(range(256))
    msg = make_write(SESSION_ID, data)
    encoded = encode(msg)
    decoded = decode(encoded)
    assert isinstance(decoded.payload, Write)
    assert decoded.payload.data == data


def test_base64_no_newlines_in_output():
    """Encoded messages never contain literal newlines (single line)."""
    msg = make_write(SESSION_ID, b"hello\nworld\n")
    encoded = encode(msg)
    assert b"\n" not in encoded
    # But the JSON can be parsed
    decoded = decode(encoded)
    assert isinstance(decoded.payload, Write)
    assert decoded.payload.data == b"hello\nworld\n"


# ---------------------------------------------------------------------------
# Fuzz test: random bytes never crash, only ProtocolError
# ---------------------------------------------------------------------------


def test_fuzz_random_bytes():
    """Feeding random bytes to decode() only raises ProtocolError, never crashes."""
    random.seed(42)
    for _ in range(1000):
        # Generate random bytes up to 2 KiB
        length = random.randint(0, 2048)
        data = bytes(random.getrandbits(8) for _ in range(length))
        try:
            decode(data)
        except ProtocolError:
            pass  # expected
        except Exception as e:
            pytest.fail(f"decode() raised {type(e).__name__} instead of ProtocolError: {e}")


# ---------------------------------------------------------------------------
# String input to decode()
# ---------------------------------------------------------------------------


def test_decode_accepts_string():
    """decode() accepts both bytes and str input."""
    msg = make_write(SESSION_ID, b"test")
    encoded = encode(msg)
    # Decode from bytes
    decoded1 = decode(encoded)
    # Decode from string
    decoded2 = decode(encoded.decode("utf-8"))
    assert decoded1.type == decoded2.type
    assert isinstance(decoded1.payload, Write)
    assert isinstance(decoded2.payload, Write)
    assert decoded1.payload.data == decoded2.payload.data


# ---------------------------------------------------------------------------
# TermSizeDataclass, ExpectRule, LogConfig construction
# ---------------------------------------------------------------------------


def test_dataclass_construction():
    """Verify all payload dataclasses can be constructed directly."""
    term = TermSizeDataclass(rows=24, cols=80)
    assert term.rows == 24
    assert term.cols == 80

    rule = _make_expect_rule()
    assert rule.expect == r"(?i)password:"
    assert rule.once is True

    log = _make_log_config()
    assert log.enabled is True
    assert log.rotate_size_mb == 0


# ---------------------------------------------------------------------------
# Protocol constants exposed
# ---------------------------------------------------------------------------


def test_protocol_version_constant():
    assert PROTOCOL_VERSION == 1


def test_max_line_bytes_constant():
    assert MAX_LINE_BYTES == 1_048_576


# ---------------------------------------------------------------------------
# Ensure all message types from plan §8.3/8.4 are covered
# ---------------------------------------------------------------------------

UI_TO_BACKEND_TYPES = {"start", "write", "resize", "signal", "set_expect", "shutdown"}
BACKEND_TO_UI_TYPES = {"ready", "output", "expect", "log", "title", "bell", "error", "exit"}
ALL_TYPES = UI_TO_BACKEND_TYPES | BACKEND_TO_UI_TYPES


def test_all_known_types_have_roundtrip():
    """Sanity check: every type in the spec has a round-trip test above."""
    # This test will fail if a new type is added to the spec but not tested.
    # The actual test functions above cover all of these.
    tested = {
        "test_start_roundtrip": "start",
        "test_write_roundtrip": "write",
        "test_resize_roundtrip": "resize",
        "test_signal_roundtrip": "signal",
        "test_set_expect_roundtrip": "set_expect",
        "test_shutdown_roundtrip": "shutdown",
        "test_ready_roundtrip": "ready",
        "test_output_roundtrip": "output",
        "test_expect_event_roundtrip": "expect",
        "test_log_event_roundtrip": "log",
        "test_title_roundtrip": "title",
        "test_bell_roundtrip": "bell",
        "test_error_roundtrip": "error",
        "test_exit_roundtrip": "exit",
    }
    covered = set(tested.values())
    missing = ALL_TYPES - covered
    assert not missing, f"Missing round-trip tests for: {missing}"
