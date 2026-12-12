"""Tests for the pure, deterministic Expect engine (plan P1-09)."""

from __future__ import annotations

from typing import Any

import pytest

from pac_manager.core.errors import ValidationError
from pac_manager.core.expect import (
    DEFAULT_TIMEOUT_MS,
    MAX_BUFFER_CHARS,
    ExpectEngine,
    ExpectEvent,
)
from pac_manager.core.model import ExpectRule, TimeoutAction


class FakeClock:
    """A monotonic clock that only moves when a test advances it."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Recorder:
    def __init__(self, clock: FakeClock | None = None) -> None:
        self.writes: list[tuple[float, bytes]] = []
        self.events: list[ExpectEvent] = []
        self.clock = clock

    def write(self, data: bytes) -> None:
        self.writes.append((self.clock.now if self.clock else 0.0, data))

    def event(self, event: ExpectEvent) -> None:
        self.events.append(event)


def rule(
    expect: str,
    send: str = "reply\n",
    *,
    delay_ms: int = 0,
    timeout_ms: int = 0,
    once: bool = True,
    enabled: bool = True,
    case_sensitive: bool = False,
    on_timeout: TimeoutAction = TimeoutAction.NOTIFY,
) -> ExpectRule:
    return ExpectRule(
        expect=expect,
        send=send,
        delay_ms=delay_ms,
        timeout_ms=timeout_ms,
        once=once,
        enabled=enabled,
        case_sensitive=case_sensitive,
        on_timeout=on_timeout,
    )


def engine(
    rules: list[ExpectRule],
    recorder: Recorder,
    clock: FakeClock,
    **kwargs: Any,
) -> ExpectEngine:
    return ExpectEngine(rules, recorder.write, clock, recorder.event, **kwargs)


# -- matching and ordering -------------------------------------------------


def test_feed_matches_and_sends() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("(?i)password:")], recorder, clock)

    expect.feed(b"Login\r\nPassword: ")

    assert recorder.writes == [(0.0, b"reply\n")]
    assert len(recorder.events) == 1
    event = recorder.events[0]
    assert (event.index, event.action, event.match) == (0, "sent", "Password:")
    assert event.payload == "reply\n"
    assert event.policy is None
    assert event.rule.expect == "(?i)password:"


def test_case_sensitive_rules_do_not_match_other_case() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    insensitive = engine([rule("prompt")], recorder, clock)
    sensitive = engine([rule("prompt", case_sensitive=True)], recorder, clock)

    insensitive.feed(b"PROMPT")
    sensitive.feed(b"PROMPT")

    assert len(recorder.writes) == 1


def test_case_sensitive_rules_still_match_exact_text() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("PROMPT", case_sensitive=True)], recorder, clock)
    expect.feed(b"PROMPT")
    assert recorder.writes == [(0.0, b"reply\n")]


def test_first_matching_rule_wins_and_the_buffer_is_consumed() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    first = rule("one", "first\n")
    second = rule("two", "second\n")
    expect = engine([first, second], recorder, clock)

    expect.feed(b"one two")
    assert recorder.writes == [(0.0, b"first\n")]
    assert expect.buffer == " two"

    expect.feed(b" two two")
    assert recorder.writes == [(0.0, b"first\n"), (0.0, b"second\n")]


def test_once_false_rules_can_fire_again() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("ping", once=False)], recorder, clock)

    expect.feed(b"ping")
    expect.feed(b"ping")
    assert len(recorder.writes) == 2


def test_once_rules_are_disabled_after_firing() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("ping")], recorder, clock)

    expect.feed(b"ping")
    expect.feed(b"ping")
    assert len(recorder.writes) == 1
    assert expect.is_done is True


def test_disabled_rules_are_skipped_in_order() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine(
        [rule("one", "first\n", enabled=False), rule("two", "second\n")],
        recorder,
        clock,
    )
    expect.feed(b"one two")
    assert recorder.writes == [(0.0, b"second\n")]


def test_no_match_does_nothing() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("never")], recorder, clock)
    expect.feed(b"something else")
    assert recorder.writes == []
    assert recorder.events == []
    assert expect.buffer == "something else"


def test_empty_feed_is_a_noop() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("x")], recorder, clock)
    expect.feed(b"")
    assert expect.buffer == ""
    assert recorder.writes == []


# -- delay -----------------------------------------------------------------


def test_delay_holds_the_send_until_the_clock_reaches_the_due_time() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("ready", "go\n", delay_ms=250)], recorder, clock)

    expect.feed(b"ready")
    assert recorder.writes == []
    assert expect.pending_sends == 1
    assert expect.is_done is False

    clock.advance(0.249)
    expect.tick()
    assert recorder.writes == []

    clock.advance(0.001)
    expect.tick()
    assert recorder.writes == [(0.25, b"go\n")]
    assert recorder.events[0].action == "sent"
    assert recorder.events[0].at == 0.25
    assert expect.pending_sends == 0
    assert expect.is_done is True


def test_delayed_sends_fire_in_due_time_order() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine(
        [rule("slow", "slow\n", delay_ms=300), rule("fast", "fast\n", delay_ms=100)],
        recorder,
        clock,
    )

    expect.feed(b"slow")
    expect.feed(b"fast")
    clock.advance(0.4)
    expect.tick()

    assert [payload for _, payload in recorder.writes] == [b"fast\n", b"slow\n"]


def test_zero_delay_sends_immediately() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("now", "go\n", delay_ms=0)], recorder, clock)
    expect.feed(b"now")
    assert recorder.writes == [(0.0, b"go\n")]
    assert expect.pending_sends == 0


# -- timeouts --------------------------------------------------------------


def test_default_timeout_fires_without_data() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=0)], recorder, clock)

    clock.advance(14.999)
    expect.tick()
    assert recorder.events == []

    clock.advance(0.001)
    expect.tick()
    assert recorder.events[0].action == "timeout"
    assert recorder.events[0].policy is TimeoutAction.NOTIFY
    assert recorder.events[0].at == DEFAULT_TIMEOUT_MS / 1000
    assert expect.is_done is True
    assert expect.should_disconnect is False


def test_custom_timeout_fires() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=100)], recorder, clock)
    clock.advance(0.1)
    expect.tick()
    assert [event.action for event in recorder.events] == ["timeout"]


def test_timeout_only_fires_once_per_rule() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=100)], recorder, clock)
    clock.advance(0.1)
    expect.tick()
    clock.advance(10)
    expect.tick()
    expect.feed(b"prompt")
    assert [event.action for event in recorder.events] == ["timeout"]
    assert recorder.writes == []


def test_timeout_is_checked_when_data_arrives() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=100)], recorder, clock)
    clock.advance(0.5)
    expect.feed(b"no match")
    assert [event.action for event in recorder.events] == ["timeout"]


def test_data_at_the_deadline_matches_before_the_timeout() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=100)], recorder, clock)
    clock.advance(0.1)
    expect.feed(b"prompt")
    assert recorder.writes == [(0.1, b"reply\n")]
    assert [event.action for event in recorder.events] == ["sent"]


def test_timeout_restarts_after_a_rule_fires() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    first = rule("one", "1\n", timeout_ms=100)
    second = rule("two", "2\n", timeout_ms=100)
    expect = engine([first, second], recorder, clock)

    expect.feed(b"one")
    clock.advance(0.05)
    expect.tick()
    assert [event.action for event in recorder.events] == ["sent"]

    clock.advance(0.04)
    expect.tick()
    assert [event.action for event in recorder.events] == ["sent"]

    clock.advance(0.02)
    expect.tick()
    assert [event.action for event in recorder.events] == ["sent", "timeout"]


def test_disconnect_policy_sets_the_flag() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine(
        [rule("prompt", timeout_ms=100, on_timeout=TimeoutAction.DISCONNECT)],
        recorder,
        clock,
    )
    clock.advance(0.1)
    expect.tick()
    assert expect.should_disconnect is True
    assert recorder.events[0].policy is TimeoutAction.DISCONNECT


@pytest.mark.parametrize("policy", [TimeoutAction.IGNORE, TimeoutAction.NOTIFY])
def test_other_timeout_policies_do_not_disconnect(policy: TimeoutAction) -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=100, on_timeout=policy)], recorder, clock)
    clock.advance(0.1)
    expect.tick()
    assert expect.should_disconnect is False


def test_a_disabled_rule_does_not_block_the_next_rules_timeout() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine(
        [rule("off", timeout_ms=50, enabled=False), rule("on", timeout_ms=100)],
        recorder,
        clock,
    )
    clock.advance(0.1)
    expect.tick()
    assert recorder.events[0].rule.expect == "on"


def test_timeouts_are_disabled_when_default_and_rule_timeouts_are_zero() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("prompt", timeout_ms=0)], recorder, clock, default_timeout_ms=0)
    clock.advance(1000)
    expect.tick()
    assert recorder.events == []
    assert expect.is_done is False


def test_no_timeout_after_every_once_rule_has_fired() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("one"), rule("two")], recorder, clock)
    expect.feed(b"one")
    expect.feed(b"two")
    clock.advance(1000)
    expect.tick()
    assert [event.action for event in recorder.events] == ["sent", "sent"]


def test_is_done_is_true_for_an_empty_rule_list() -> None:
    expect = ExpectEngine([], Recorder().write)
    assert expect.is_done is True


# -- rolling buffer and decoding -------------------------------------------


def test_buffer_is_capped_and_matching_consumes_through_the_match() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("cde")], recorder, clock, buffer_cap=5)
    expect.feed(b"abcdef")
    assert recorder.writes == [(0.0, b"reply\n")]
    assert expect.buffer == "f"


def test_buffer_cap_default_is_64_kib() -> None:
    assert MAX_BUFFER_CHARS == 64 * 1024


def test_split_utf8_bytes_are_decoded_incrementally() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("café")], recorder, clock)

    expect.feed(b"caf\xc3")
    assert recorder.writes == []
    expect.feed(b"\xa9")
    assert recorder.writes == [(0.0, b"reply\n")]


def test_invalid_utf8_is_replaced() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("\ufffd")], recorder, clock)
    expect.feed(b"\xff")
    assert recorder.writes == [(0.0, b"reply\n")]


def test_close_flushes_a_trailing_partial_codepoint() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("\ufffd")], recorder, clock)

    expect.feed(b"\xc3")
    assert recorder.writes == []
    expect.close()
    assert recorder.writes == [(0.0, b"reply\n")]


def test_close_without_a_partial_codepoint_is_a_noop() -> None:
    expect = ExpectEngine([rule("x")], Recorder().write)
    expect.close()
    assert expect.buffer == ""


def test_feed_text_bypasses_the_decoder() -> None:
    clock = FakeClock()
    recorder = Recorder(clock)
    expect = engine([rule("héllo")], recorder, clock)
    expect.feed_text("héllo")
    assert recorder.writes == [(0.0, b"reply\n")]


# -- introspection and validation ------------------------------------------


def test_rules_property_preserves_order() -> None:
    rules = [rule("one"), rule("two")]
    expect = ExpectEngine(rules, Recorder().write)
    assert [item.expect for item in expect.rules] == ["one", "two"]


def test_event_defaults() -> None:
    event = ExpectEvent(index=0, action="sent", rule=rule("x"))
    assert event.match is None
    assert event.payload is None
    assert event.policy is None
    assert event.at == 0.0


def test_regex_errors_surface_at_construction() -> None:
    bad = rule("ok")
    bad.expect = "["
    with pytest.raises(ValidationError) as caught:
        ExpectEngine([bad], Recorder().write)
    assert caught.value.path == "expect.rules[0].expect"
    assert caught.value.code == "regex"


def test_negative_default_timeout_is_rejected() -> None:
    with pytest.raises(ValidationError) as caught:
        ExpectEngine([], Recorder().write, default_timeout_ms=-1)
    assert caught.value.code == "range"


def test_non_positive_buffer_cap_is_rejected() -> None:
    with pytest.raises(ValidationError) as caught:
        ExpectEngine([], Recorder().write, buffer_cap=0)
    assert caught.value.code == "range"


def test_engine_defaults_to_monotonic_clock_and_no_callback() -> None:
    text_rule = rule("prompt")
    expect = ExpectEngine([text_rule], Recorder().write)
    expect.feed(b"prompt")
    assert expect.is_done is True
