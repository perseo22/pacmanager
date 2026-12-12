"""Deterministic Expect engine over an injected clock and writer (P1-09).

The engine is pure and synchronous: it never sleeps and never touches a PTY.
Callers feed decoded-from-bytes chunks with :meth:`feed`, advance a fake or
real clock themselves, and periodically call :meth:`tick` so delayed sends and
timeouts can fire. This makes the plan §9.4 semantics testable without
threads, timers, or subprocesses.

Behaviour:

- Rules are evaluated in order for each :meth:`feed`; the first match fires and
  consumes the buffer through the match so later data can trigger later rules.
- ``once: true`` rules are disabled after firing; ``enabled: false`` is skipped.
- ``delay_ms`` schedules the send until the injected clock reaches the due
  time rather than blocking the caller.
- A rule's ``timeout_ms`` (or the engine default when zero) starts when the
  engine is armed and restarts after a rule fires or times out.
- ``on_timeout`` is reported through the event and, for ``disconnect``, sets
  :attr:`should_disconnect`; the engine never kills anything itself.
- Input is decoded with an incremental UTF-8 decoder using ``errors="replace"``
  and kept in a rolling buffer capped at 64 KiB.
"""

from __future__ import annotations

import codecs
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pac_manager.core.errors import ValidationError
from pac_manager.core.model import ExpectRule, TimeoutAction

MAX_BUFFER_CHARS = 64 * 1024
DEFAULT_TIMEOUT_MS = 15_000


Writer = Callable[[bytes], None]
"""Callable that writes bytes to the session's PTY."""

Clock = Callable[[], float]
"""Callable returning monotonic seconds."""


@dataclass(frozen=True)
class ExpectEvent:
    """One observable Expect result."""

    index: int
    action: str
    """``sent`` or ``timeout``."""
    rule: ExpectRule
    match: str | None = None
    payload: str | None = None
    policy: TimeoutAction | None = None
    at: float = 0.0


@dataclass
class _RuleState:
    rule: ExpectRule
    pattern: re.Pattern[str]
    fired: bool = False
    timed_out: bool = False


@dataclass(frozen=True)
class _PendingSend:
    due: float
    index: int
    payload: bytes
    text: str
    match: str


class ExpectEngine:
    """Ordered, single-pass Expect rule evaluation with injected time."""

    def __init__(
        self,
        rules: Sequence[ExpectRule],
        writer: Writer,
        clock: Clock | None = None,
        on_event: Callable[[ExpectEvent], None] | None = None,
        *,
        default_timeout_ms: int = DEFAULT_TIMEOUT_MS,
        buffer_cap: int = MAX_BUFFER_CHARS,
    ) -> None:
        if default_timeout_ms < 0:
            raise ValidationError("expect.timeout_ms", "range", "must be >= 0")
        if buffer_cap <= 0:
            raise ValidationError("expect.buffer_cap", "range", "must be > 0")

        self._writer = writer
        self._clock = clock or time.monotonic
        self._on_event = on_event
        self._default_timeout_ms = default_timeout_ms
        self._buffer_cap = buffer_cap
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""
        self._pending: list[_PendingSend] = []
        self._states: list[_RuleState] = []
        self._timeout_anchor = self._clock()
        self.should_disconnect = False

        for index, rule in enumerate(rules):
            flags = 0 if rule.case_sensitive else re.IGNORECASE
            try:
                pattern = re.compile(rule.expect, flags)
            except re.error as exc:
                raise ValidationError(f"expect.rules[{index}].expect", "regex", str(exc)) from exc
            self._states.append(_RuleState(rule=rule, pattern=pattern))

    # -- introspection -----------------------------------------------------

    @property
    def rules(self) -> tuple[ExpectRule, ...]:
        """The configured rules in order."""
        return tuple(state.rule for state in self._states)

    @property
    def buffer(self) -> str:
        """The current rolling text buffer (for diagnostics/tests)."""
        return self._buffer

    @property
    def pending_sends(self) -> int:
        """Number of sends waiting for their ``delay_ms`` to elapse."""
        return len(self._pending)

    @property
    def is_done(self) -> bool:
        """Whether every enabled, once-only rule has fired or timed out."""
        return self._waiting() is None and not self._pending

    # -- feeding -----------------------------------------------------------

    def feed(self, data: bytes) -> None:
        """Decode *data*, append it to the buffer, and evaluate the rules once."""
        self._append(self._decoder.decode(data))
        self._flush_due()
        self._scan()
        self._check_timeout()

    def feed_text(self, text: str) -> None:
        """Convenience for callers that already have decoded text."""
        self._append(text)
        self._flush_due()
        self._scan()
        self._check_timeout()

    def close(self) -> None:
        """Flush the incremental decoder (a trailing partial codepoint becomes U+FFFD)."""
        remainder = self._decoder.decode(b"", final=True)
        if remainder:
            self._append(remainder)
            self._scan()

    def _append(self, text: str) -> None:
        if not text:
            return
        self._buffer += text
        if len(self._buffer) > self._buffer_cap:
            self._buffer = self._buffer[-self._buffer_cap :]

    # -- evaluation --------------------------------------------------------

    def _scan(self) -> None:
        for index, state in enumerate(self._states):
            if not state.rule.enabled or state.timed_out:
                continue
            if state.fired and state.rule.once:
                continue
            match = state.pattern.search(self._buffer)
            if match is None:
                continue

            state.fired = True
            matched = match.group(0)
            self._buffer = self._buffer[match.end() :]
            self._timeout_anchor = self._clock()
            self._fire(index, state.rule, matched)
            return

    def _fire(self, index: int, rule: ExpectRule, matched: str) -> None:
        payload = rule.send
        if rule.delay_ms <= 0:
            self._writer(payload.encode("utf-8"))
            self._emit(
                ExpectEvent(
                    index=index,
                    action="sent",
                    rule=rule,
                    match=matched,
                    payload=payload,
                    at=self._clock(),
                )
            )
            return

        due = self._clock() + rule.delay_ms / 1000.0
        self._pending.append(
            _PendingSend(
                due=due,
                index=index,
                payload=payload.encode("utf-8"),
                text=payload,
                match=matched,
            )
        )

    def _emit(self, event: ExpectEvent) -> None:
        if self._on_event is not None:
            self._on_event(event)

    # -- time --------------------------------------------------------------

    def tick(self) -> None:
        """Send due delayed payloads and fire the current rule's timeout."""
        self._flush_due()
        self._check_timeout()

    def _flush_due(self) -> None:
        now = self._clock()
        due = [item for item in self._pending if item.due <= now]
        if due:
            due.sort(key=lambda item: item.due)
            self._pending = [item for item in self._pending if item.due > now]
            for item in due:
                self._writer(item.payload)
                rule = self._states[item.index].rule
                self._emit(
                    ExpectEvent(
                        index=item.index,
                        action="sent",
                        rule=rule,
                        match=item.match,
                        payload=item.text,
                        at=now,
                    )
                )

    def _check_timeout(self) -> None:
        now = self._clock()
        waiting = self._waiting()
        if waiting is None:
            return
        timeout = self._timeout_seconds(waiting.rule)
        if timeout <= 0:
            return
        if now - self._timeout_anchor < timeout:
            return

        waiting.timed_out = True
        self._timeout_anchor = now
        policy = waiting.rule.on_timeout
        if policy is TimeoutAction.DISCONNECT:
            self.should_disconnect = True
        index = self._states.index(waiting)
        self._emit(
            ExpectEvent(
                index=index,
                action="timeout",
                rule=waiting.rule,
                policy=policy,
                at=now,
            )
        )

    def _timeout_seconds(self, rule: ExpectRule) -> float:
        milliseconds = rule.timeout_ms or self._default_timeout_ms
        return milliseconds / 1000.0

    def _waiting(self) -> _RuleState | None:
        for state in self._states:
            if not state.rule.enabled or state.timed_out:
                continue
            if state.fired and state.rule.once:
                continue
            return state
        return None


__all__ = [
    "DEFAULT_TIMEOUT_MS",
    "MAX_BUFFER_CHARS",
    "ExpectEngine",
    "ExpectEvent",
]
