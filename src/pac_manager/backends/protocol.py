"""JSON-lines backend protocol (plan §8).

This module defines the wire format between the UI and the session backend.
All messages are one JSON object per line, UTF-8, with fields:
  v: int              — protocol version (1)
  id: str             — opaque session identifier, echoed on responses
  type: str           — message type
  payload: object     — type-specific payload

Binary data (PTY bytes) is transported as base64 in payload.data.
Unknown message types are ignored with a warning (never crash).
Maximum line size is 1 MiB.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from pac_manager import __version__
from pac_manager.core.errors import ProtocolError

# ---------------------------------------------------------------------------
# Protocol constants
# ---------------------------------------------------------------------------

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 1_048_576  # 1 MiB


# ---------------------------------------------------------------------------
# UI → Backend message payloads
# ---------------------------------------------------------------------------


class StartPayload(TypedDict):
    argv: list[str]
    env: dict[str, str]
    cwd: str
    term: TermSize
    expect: list[ExpectRulePayload]
    log: LogConfigPayload
    redact: list[str]
    close_on_child_exit: bool
    variables: dict[str, str]


class WritePayload(TypedDict):
    data: str  # base64


class ResizePayload(TypedDict):
    rows: int
    cols: int


class SignalPayload(TypedDict):
    signal: str  # e.g. "SIGINT", "SIGHUP"


class SetExpectPayload(TypedDict):
    rules: list[ExpectRulePayload]


class ShutdownPayload(TypedDict):
    grace_ms: int


class TermSize(TypedDict):
    rows: int
    cols: int


class ExpectRulePayload(TypedDict):
    expect: str
    send: str
    delay_ms: int
    timeout_ms: int
    once: bool
    enabled: bool
    case_sensitive: bool
    on_timeout: Literal["ignore", "disconnect", "notify"]
    expand: bool


class LogConfigPayload(TypedDict):
    enabled: bool
    path: str
    timestamp_lines: bool
    rotate_size_mb: int


# ---------------------------------------------------------------------------
# Backend → UI message payloads
# ---------------------------------------------------------------------------


class ReadyPayload(TypedDict):
    pid: int
    tty: str
    backend_version: str


class OutputPayload(TypedDict):
    data: str  # base64
    seq: int


class ExpectEventPayload(TypedDict):
    index: int
    action: Literal["sent", "timeout"]
    pattern: str
    match: str


class LogEventPayload(TypedDict):
    path: str
    started: bool


class TitlePayload(TypedDict):
    title: str


class BellPayload(TypedDict):
    pass


class ErrorPayload(TypedDict):
    code: str
    message: str
    details: str


class ExitPayload(TypedDict):
    code: int | None
    signal: str | None
    duration_ms: int


# ---------------------------------------------------------------------------
# Message envelope (shared)
# ---------------------------------------------------------------------------

UI_TO_BACKEND_TYPES = Literal["start", "write", "resize", "signal", "set_expect", "shutdown"]
BACKEND_TO_UI_TYPES = Literal["ready", "output", "expect", "log", "title", "bell", "error", "exit"]
ALL_TYPES = UI_TO_BACKEND_TYPES | BACKEND_TO_UI_TYPES


class MessageBase(TypedDict):
    v: int
    id: str
    type: ALL_TYPES
    payload: Any  # type-specific, validated on decode


# ---------------------------------------------------------------------------
# Dataclasses for internal use (decoded messages)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Message:
    """Decoded protocol message with validated payload."""

    v: int
    id: str
    type: str
    payload: Any  # one of the payload dataclasses below


@dataclass(frozen=True, slots=True)
class Start:
    argv: list[str]
    env: dict[str, str]
    cwd: str
    term: TermSizeDataclass
    expect: list[ExpectRule]
    log: LogConfig
    redact: list[str]
    close_on_child_exit: bool
    variables: dict[str, str]


@dataclass(frozen=True, slots=True)
class TermSizeDataclass:
    rows: int
    cols: int


@dataclass(frozen=True, slots=True)
class ExpectRule:
    expect: str
    send: str
    delay_ms: int
    timeout_ms: int
    once: bool
    enabled: bool
    case_sensitive: bool
    on_timeout: Literal["ignore", "disconnect", "notify"]
    expand: bool = True


@dataclass(frozen=True, slots=True)
class LogConfig:
    enabled: bool
    path: str
    timestamp_lines: bool
    rotate_size_mb: int


@dataclass(frozen=True, slots=True)
class Write:
    data: bytes


@dataclass(frozen=True, slots=True)
class Resize:
    rows: int
    cols: int


@dataclass(frozen=True, slots=True)
class Signal:
    signal: str


@dataclass(frozen=True, slots=True)
class SetExpect:
    rules: list[ExpectRule]


@dataclass(frozen=True, slots=True)
class Shutdown:
    grace_ms: int


@dataclass(frozen=True, slots=True)
class Ready:
    pid: int
    tty: str
    backend_version: str


@dataclass(frozen=True, slots=True)
class Output:
    data: bytes
    seq: int


@dataclass(frozen=True, slots=True)
class ExpectEvent:
    index: int
    action: Literal["sent", "timeout"]
    pattern: str
    match: str


@dataclass(frozen=True, slots=True)
class LogEvent:
    path: str
    started: bool


@dataclass(frozen=True, slots=True)
class Title:
    title: str


@dataclass(frozen=True, slots=True)
class Bell:
    pass


@dataclass(frozen=True, slots=True)
class Error:
    code: str
    message: str
    details: str


@dataclass(frozen=True, slots=True)
class Exit:
    code: int | None
    signal: str | None
    duration_ms: int


# Type alias for all possible payload dataclasses
Payload = (
    Start
    | Write
    | Resize
    | Signal
    | SetExpect
    | Shutdown
    | Ready
    | Output
    | ExpectEvent
    | LogEvent
    | Title
    | Bell
    | Error
    | Exit
)


# ---------------------------------------------------------------------------
# Encoding / decoding
# ---------------------------------------------------------------------------


def encode(msg: Message) -> bytes:
    """Encode a Message to a JSON-lines byte string (UTF-8, no newline)."""
    payload_dict = _payload_to_dict(msg.payload)
    obj = {
        "v": msg.v,
        "id": msg.id,
        "type": msg.type,
        "payload": payload_dict,
    }
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def decode(line: bytes | str) -> Message:
    """Decode a JSON-lines byte string to a Message.

    Raises:
        ProtocolError: if the line is malformed JSON, exceeds size limit,
            has wrong version, missing required fields, or invalid payload.
    """
    line_bytes = line.encode("utf-8") if isinstance(line, str) else line

    if len(line_bytes) > MAX_LINE_BYTES:
        raise ProtocolError(f"line exceeds {MAX_LINE_BYTES} bytes", code="line_too_long")

    try:
        # json.loads on bytes first decodes as UTF-8; invalid UTF-8 raises
        # UnicodeDecodeError before JSON parsing. Treat as malformed JSON.
        obj = json.loads(line_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ProtocolError(f"malformed JSON: {e}", code="malformed_json") from e

    # Validate envelope
    v = obj.get("v")
    if not isinstance(v, int):
        raise ProtocolError("missing or non-integer 'v'", code="bad_version")
    if v != PROTOCOL_VERSION:
        # Per spec: unknown version is not an error, but we only handle v1
        raise ProtocolError(f"unsupported protocol version {v}", code="bad_version")

    msg_id = obj.get("id")
    if not isinstance(msg_id, str):
        raise ProtocolError("missing or non-string 'id'", code="bad_id")

    msg_type = obj.get("type")
    if not isinstance(msg_type, str):
        raise ProtocolError("missing or non-string 'type'", code="bad_type")

    payload = obj.get("payload")
    if not isinstance(payload, dict):
        raise ProtocolError("missing or non-object 'payload'", code="bad_payload")

    # Decode payload based on type
    payload_obj: Payload
    try:
        if msg_type == "start":
            payload_obj = _decode_start(payload)
        elif msg_type == "write":
            payload_obj = _decode_write(payload)
        elif msg_type == "resize":
            payload_obj = _decode_resize(payload)
        elif msg_type == "signal":
            payload_obj = _decode_signal(payload)
        elif msg_type == "set_expect":
            payload_obj = _decode_set_expect(payload)
        elif msg_type == "shutdown":
            payload_obj = _decode_shutdown(payload)
        elif msg_type == "ready":
            payload_obj = _decode_ready(payload)
        elif msg_type == "output":
            payload_obj = _decode_output(payload)
        elif msg_type == "expect":
            payload_obj = _decode_expect_event(payload)
        elif msg_type == "log":
            payload_obj = _decode_log_event(payload)
        elif msg_type == "title":
            payload_obj = _decode_title(payload)
        elif msg_type == "bell":
            payload_obj = _decode_bell(payload)
        elif msg_type == "error":
            payload_obj = _decode_error(payload)
        elif msg_type == "exit":
            payload_obj = _decode_exit(payload)
        else:
            # Unknown type: return a generic message with raw payload dict
            # This allows forward compatibility; the caller can ignore it.
            payload_obj = payload  # type: ignore[assignment]
    except (KeyError, TypeError, ValueError) as e:
        raise ProtocolError(
            f"invalid payload for type '{msg_type}': {e}", code="bad_payload"
        ) from e

    return Message(v=v, id=msg_id, type=msg_type, payload=payload_obj)


def _payload_to_dict(payload: Payload) -> dict[str, Any]:
    """Convert a payload dataclass to a JSON-serializable dict."""
    if isinstance(payload, Start):
        return {
            "argv": payload.argv,
            "env": payload.env,
            "cwd": payload.cwd,
            "term": {"rows": payload.term.rows, "cols": payload.term.cols},
            "expect": [_expect_rule_to_dict(r) for r in payload.expect],
            "log": {
                "enabled": payload.log.enabled,
                "path": payload.log.path,
                "timestamp_lines": payload.log.timestamp_lines,
                "rotate_size_mb": payload.log.rotate_size_mb,
            },
            "redact": payload.redact,
            "close_on_child_exit": payload.close_on_child_exit,
            # variables MUST be serialized: the backend expands <V:...> tokens
            # in expect sends from state.variables. This was omitted, so the
            # backend always saw {} and sent the literal token (e.g. the saved
            # SSH password went out as the text "<V:PASSWORD>" and was rejected).
            "variables": payload.variables,
        }
    if isinstance(payload, Write):
        return {"data": base64.b64encode(payload.data).decode("ascii")}
    if isinstance(payload, Resize):
        return {"rows": payload.rows, "cols": payload.cols}
    if isinstance(payload, Signal):
        return {"signal": payload.signal}
    if isinstance(payload, SetExpect):
        return {"rules": [_expect_rule_to_dict(r) for r in payload.rules]}
    if isinstance(payload, Shutdown):
        return {"grace_ms": payload.grace_ms}
    if isinstance(payload, Ready):
        return {"pid": payload.pid, "tty": payload.tty, "backend_version": payload.backend_version}
    if isinstance(payload, Output):
        return {"data": base64.b64encode(payload.data).decode("ascii"), "seq": payload.seq}
    if isinstance(payload, ExpectEvent):
        return {
            "index": payload.index,
            "action": payload.action,
            "pattern": payload.pattern,
            "match": payload.match,
        }
    if isinstance(payload, LogEvent):
        return {"path": payload.path, "started": payload.started}
    if isinstance(payload, Title):
        return {"title": payload.title}
    if isinstance(payload, Bell):
        return {}
    if isinstance(payload, Error):
        return {"code": payload.code, "message": payload.message, "details": payload.details}
    if isinstance(payload, Exit):
        return {"code": payload.code, "signal": payload.signal, "duration_ms": payload.duration_ms}
    # Unknown payload (forward-compat): assume it's already a dict
    return payload


def _expect_rule_to_dict(rule: ExpectRule) -> dict[str, Any]:
    return {
        "expect": rule.expect,
        "send": rule.send,
        "delay_ms": rule.delay_ms,
        "timeout_ms": rule.timeout_ms,
        "once": rule.once,
        "enabled": rule.enabled,
        "case_sensitive": rule.case_sensitive,
        "on_timeout": rule.on_timeout,
        "expand": rule.expand,
    }


# ---------------------------------------------------------------------------
# Payload decoders (with validation)
# ---------------------------------------------------------------------------


def _require_str(d: dict[str, Any], key: str) -> str:
    val = d.get(key)
    if not isinstance(val, str):
        raise KeyError(key)
    return val


def _require_int(d: dict[str, Any], key: str) -> int:
    val = d.get(key)
    if not isinstance(val, int):
        raise KeyError(key)
    return val


def _require_bool(d: dict[str, Any], key: str) -> bool:
    val = d.get(key)
    if not isinstance(val, bool):
        raise KeyError(key)
    return val


def _require_list(d: dict[str, Any], key: str) -> list[Any]:
    val = d.get(key)
    if not isinstance(val, list):
        raise KeyError(key)
    return val


def _decode_start(d: dict[str, Any]) -> Start:
    return Start(
        argv=[str(x) for x in _require_list(d, "argv")],
        env={str(k): str(v) for k, v in d.get("env", {}).items()},
        cwd=_require_str(d, "cwd"),
        term=TermSizeDataclass(
            rows=_require_int(d["term"], "rows"),
            cols=_require_int(d["term"], "cols"),
        ),
        expect=[_decode_expect_rule(r) for r in _require_list(d, "expect")],
        log=_decode_log_config(d["log"]),
        redact=[str(x) for x in _require_list(d, "redact")],
        close_on_child_exit=_require_bool(d, "close_on_child_exit"),
        variables={str(k): str(v) for k, v in d.get("variables", {}).items()},
    )


def _decode_write(d: dict[str, Any]) -> Write:
    b64 = _require_str(d, "data")
    try:
        data = base64.b64decode(b64, validate=True)
    except Exception as e:
        raise ValueError(f"invalid base64: {e}") from e
    return Write(data=data)


def _decode_resize(d: dict[str, Any]) -> Resize:
    return Resize(rows=_require_int(d, "rows"), cols=_require_int(d, "cols"))


def _decode_signal(d: dict[str, Any]) -> Signal:
    return Signal(signal=_require_str(d, "signal"))


def _decode_set_expect(d: dict[str, Any]) -> SetExpect:
    return SetExpect(rules=[_decode_expect_rule(r) for r in _require_list(d, "rules")])


def _decode_shutdown(d: dict[str, Any]) -> Shutdown:
    return Shutdown(grace_ms=_require_int(d, "grace_ms"))


def _decode_ready(d: dict[str, Any]) -> Ready:
    return Ready(
        pid=_require_int(d, "pid"),
        tty=_require_str(d, "tty"),
        backend_version=_require_str(d, "backend_version"),
    )


def _decode_output(d: dict[str, Any]) -> Output:
    b64 = _require_str(d, "data")
    try:
        data = base64.b64decode(b64, validate=True)
    except Exception as e:
        raise ValueError(f"invalid base64: {e}") from e
    return Output(data=data, seq=_require_int(d, "seq"))


def _decode_expect_event(d: dict[str, Any]) -> ExpectEvent:
    action_str = _require_str(d, "action")
    return ExpectEvent(
        index=_require_int(d, "index"),
        action=action_str,  # type: ignore[arg-type]
        pattern=_require_str(d, "pattern"),
        match=_require_str(d, "match"),
    )


def _decode_log_event(d: dict[str, Any]) -> LogEvent:
    return LogEvent(path=_require_str(d, "path"), started=_require_bool(d, "started"))


def _decode_title(d: dict[str, Any]) -> Title:
    return Title(title=_require_str(d, "title"))


def _decode_bell(d: dict[str, Any]) -> Bell:
    return Bell()


def _decode_error(d: dict[str, Any]) -> Error:
    return Error(
        code=_require_str(d, "code"),
        message=_require_str(d, "message"),
        details=_require_str(d, "details"),
    )


def _decode_exit(d: dict[str, Any]) -> Exit:
    code = d.get("code")
    signal = d.get("signal")
    if code is not None and not isinstance(code, int):
        raise KeyError("code")
    if signal is not None and not isinstance(signal, str):
        raise KeyError("signal")
    return Exit(code=code, signal=signal, duration_ms=_require_int(d, "duration_ms"))


def _decode_expect_rule(d: dict[str, Any]) -> ExpectRule:
    on_timeout_str = _require_str(d, "on_timeout")
    return ExpectRule(
        expect=_require_str(d, "expect"),
        send=_require_str(d, "send"),
        delay_ms=_require_int(d, "delay_ms"),
        timeout_ms=_require_int(d, "timeout_ms"),
        once=_require_bool(d, "once"),
        enabled=_require_bool(d, "enabled"),
        case_sensitive=_require_bool(d, "case_sensitive"),
        on_timeout=on_timeout_str,  # type: ignore[arg-type]
        expand=d.get("expand", True),
    )


def _decode_log_config(d: dict[str, Any]) -> LogConfig:
    return LogConfig(
        enabled=_require_bool(d, "enabled"),
        path=_require_str(d, "path"),
        timestamp_lines=_require_bool(d, "timestamp_lines"),
        rotate_size_mb=_require_int(d, "rotate_size_mb"),
    )


# ---------------------------------------------------------------------------
# Convenience constructors for creating messages
# ---------------------------------------------------------------------------


def make_start(
    *,
    session_id: str,
    argv: list[str],
    env: dict[str, str],
    cwd: str,
    rows: int,
    cols: int,
    expect: list[ExpectRule],
    log: LogConfig,
    redact: list[str],
    close_on_child_exit: bool,
    variables: dict[str, str] | None = None,
) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="start",
        payload=Start(
            argv=argv,
            env=env,
            cwd=cwd,
            term=TermSizeDataclass(rows=rows, cols=cols),
            expect=expect,
            log=log,
            redact=redact,
            close_on_child_exit=close_on_child_exit,
            variables=variables or {},
        ),
    )


def make_write(session_id: str, data: bytes) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="write",
        payload=Write(data=data),
    )


def make_resize(session_id: str, rows: int, cols: int) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="resize",
        payload=Resize(rows=rows, cols=cols),
    )


def make_signal(session_id: str, signal: str) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="signal",
        payload=Signal(signal=signal),
    )


def make_set_expect(session_id: str, rules: list[ExpectRule]) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="set_expect",
        payload=SetExpect(rules=rules),
    )


def make_shutdown(session_id: str, grace_ms: int) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="shutdown",
        payload=Shutdown(grace_ms=grace_ms),
    )


# Backend → UI constructors (used by the backend)
def make_ready(session_id: str, pid: int, tty: str, backend_version: str = __version__) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="ready",
        payload=Ready(pid=pid, tty=tty, backend_version=backend_version),
    )


def make_output(session_id: str, data: bytes, seq: int) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="output",
        payload=Output(data=data, seq=seq),
    )


def make_expect_event(
    session_id: str,
    index: int,
    action: Literal["sent", "timeout"],
    pattern: str,
    match: str,
) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="expect",
        payload=ExpectEvent(index=index, action=action, pattern=pattern, match=match),
    )


def make_log_event(session_id: str, path: str, started: bool) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="log",
        payload=LogEvent(path=path, started=started),
    )


def make_title(session_id: str, title: str) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="title",
        payload=Title(title=title),
    )


def make_bell(session_id: str) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="bell",
        payload=Bell(),
    )


def make_error(session_id: str, code: str, message: str, details: str = "") -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="error",
        payload=Error(code=code, message=message, details=details),
    )


def make_exit(session_id: str, code: int | None, signal: str | None, duration_ms: int) -> Message:
    return Message(
        v=PROTOCOL_VERSION,
        id=session_id,
        type="exit",
        payload=Exit(code=code, signal=signal, duration_ms=duration_ms),
    )
