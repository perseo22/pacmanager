"""Tests for the single-pass variable expansion engine (plan P1-06)."""

from __future__ import annotations

from typing import Any

import pytest

from pac_manager.core.errors import ValidationError
from pac_manager.core.variables import (
    CMD_TIMEOUT_SECONDS,
    ExpansionContext,
    Token,
    expand,
    tokenize,
    warning_messages,
)


class Recorder:
    """A stand-in ask/cmd callback that records its arguments."""

    def __init__(self, result: Any = "result") -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.result = result

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def ctx(**values: Any) -> ExpansionContext:
    return ExpansionContext(**values)


# -- tokens ----------------------------------------------------------------


def test_plain_text_is_returned_unchanged() -> None:
    context = ctx()
    assert expand("hello world", context) == "hello world"
    assert context.warnings == []


def test_expand_without_a_context_uses_defaults() -> None:
    assert expand("plain") == "plain"


def test_global_variable_expansion() -> None:
    context = ctx(globals={"REGION": "eu-west"})
    assert expand("<GV:REGION>", context) == "eu-west"
    assert context.warnings == []


def test_effective_variable_expansion() -> None:
    context = ctx(variables={"HOST": "db.internal"})
    assert expand("ssh <V:HOST>", context) == "ssh db.internal"


def test_environment_expansion() -> None:
    context = ctx(environ={"HOME": "/home/david"})
    assert expand("<ENV:HOME>/.ssh", context) == "/home/david/.ssh"


def test_literal_tokens() -> None:
    context = ctx(literals={"UUID": "abc123", "TITLE": "Session"})
    assert expand("<TITLE>-<UUID>", context) == "Session-abc123"
    assert context.warnings == []


def test_tokens_are_adjacent_to_text_without_spacing() -> None:
    context = ctx(variables={"A": "1"}, globals={"B": "2"})
    assert expand("x<V:A>y<GV:B>z", context) == "x1y2z"


def test_all_control_letters() -> None:
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        expected = chr(ord(letter) - ord("A") + 1)
        assert expand(f"<CTRL_{letter}>") == expected


def test_ctrl_c_is_interrupt() -> None:
    assert expand("<CTRL_C>") == "\x03"


# -- unknown tokens --------------------------------------------------------


def test_unknown_variable_is_left_literal_with_a_warning() -> None:
    context = ctx()
    assert expand("<V:MISSING>", context) == "<V:MISSING>"
    assert [issue.code for issue in context.warnings] == ["unknown-variable"]
    assert context.warnings[0].message == "unknown variable MISSING"
    assert context.warnings[0].severity == "warning"
    assert context.warnings[0].path == "variables"


def test_unknown_global_variable_warns() -> None:
    context = ctx()
    assert expand("<GV:NOPE>", context) == "<GV:NOPE>"
    assert warning_messages(context) == ["unknown global variable NOPE"]


def test_unknown_environment_variable_warns() -> None:
    context = ctx()
    assert expand("<ENV:NOPE>", context) == "<ENV:NOPE>"
    assert [issue.code for issue in context.warnings] == ["unknown-env"]


def test_non_string_variable_values_are_treated_as_missing() -> None:
    context = ctx(variables={"NUM": 7})
    assert expand("<V:NUM>", context) == "<V:NUM>"
    assert [issue.code for issue in context.warnings] == ["unknown-variable"]


def test_unknown_bare_token_warns() -> None:
    context = ctx()
    assert expand("<FOO>", context) == "<FOO>"
    assert [issue.code for issue in context.warnings] == ["unknown-token"]
    assert warning_messages(context) == ["unknown token <FOO>"]


def test_unknown_token_with_argument_warns() -> None:
    context = ctx()
    assert expand("<FOO:bar:baz>", context) == "<FOO:bar:baz>"
    assert warning_messages(context) == ["unknown token <FOO:bar:baz>"]


@pytest.mark.parametrize("token", ["<GV>", "<V>", "<ENV>", "<ASK>", "<CMD>"])
def test_known_kinds_without_an_argument_are_unknown_tokens(token: str) -> None:
    context = ctx()
    assert expand(token, context) == token
    assert [issue.code for issue in context.warnings] == ["unknown-token"]


def test_invalid_control_tokens_warn() -> None:
    context = ctx()
    assert expand("<CTRL_1>", context) == "<CTRL_1>"
    assert expand("<CTRL_AB>", context) == "<CTRL_AB>"
    assert [issue.code for issue in context.warnings] == ["unknown-token", "unknown-token"]


def test_unknown_tokens_continue_expansion() -> None:
    context = ctx(variables={"A": "ok"})
    assert expand("<NOPE><V:A>!", context) == "<NOPE>ok!"


# -- escaping and tokenizer ------------------------------------------------


def test_double_angle_is_a_literal_angle() -> None:
    assert expand("<<V:A>>") == "<V:A>>"
    assert expand("a<<b") == "a<b"
    assert expand("<<") == "<"


def test_escaped_angle_inside_a_token_value() -> None:
    ask = Recorder("quiet")
    context = ctx(ask=ask)
    assert expand("<ASK:say <<hi>", context) == "quiet"
    assert ask.calls == [("say <hi",)]


def test_nested_angle_brackets_inside_a_value() -> None:
    ask = Recorder("answer")
    context = ctx(ask=ask)
    assert expand("<ASK:what <is> this>", context) == "answer"
    assert ask.calls == [("what <is> this",)]


def test_unclosed_token_is_literal_text() -> None:
    assert expand("open <V:NAME") == "open <V:NAME"
    assert tokenize("open <V:NAME") == [Token("text", "open <V:NAME")]


def test_tokenizer_splits_text_and_tokens() -> None:
    assert tokenize("a<V:X>b<ENV:Y>") == [
        Token("text", "a"),
        Token("token", "V:X"),
        Token("text", "b"),
        Token("token", "ENV:Y"),
    ]


def test_tokenizer_handles_empty_and_token_only_input() -> None:
    assert tokenize("") == []
    assert tokenize("<V:X>") == [Token("token", "V:X")]


def test_tokenizer_keeps_text_after_the_last_token() -> None:
    assert tokenize("<V:X>tail") == [Token("token", "V:X"), Token("text", "tail")]


def test_tokenizer_balances_nested_angles() -> None:
    assert tokenize("<ASK:a<b>c>") == [Token("token", "ASK:a<b>c")]


def test_tokenizer_escaped_angle_inside_a_token() -> None:
    assert tokenize("<ASK:a<<b>") == [Token("token", "ASK:a<<b")]


def test_tokenizer_escaped_angle_followed_by_token() -> None:
    assert tokenize("<<<V:X>") == [Token("text", "<"), Token("token", "V:X")]


# -- ask -------------------------------------------------------------------


def test_ask_returns_the_callback_value_and_threads_the_text() -> None:
    ask = Recorder("hunter2")
    context = ctx(ask=ask)
    assert expand("<ASK:Password for box?>", context) == "hunter2"
    assert ask.calls == [("Password for box?",)]


def test_ask_is_verbatim_and_does_not_strip_newlines() -> None:
    context = ctx(ask=Recorder("line\n"))
    assert expand("<ASK:value>", context) == "line\n"


def test_ask_is_rejected_in_a_non_interactive_context() -> None:
    context = ctx(ask=Recorder(), interactive=False)
    with pytest.raises(ValidationError) as caught:
        expand("<ASK:Name>", context)
    assert caught.value.code == "context"
    assert caught.value.path == "ask"


def test_ask_without_a_callback_is_an_error() -> None:
    with pytest.raises(ValidationError) as caught:
        expand("<ASK:Name>")
    assert caught.value.code == "unavailable"
    assert caught.value.path == "ask"


# -- cmd -------------------------------------------------------------------


def test_cmd_runs_with_the_default_timeout_and_trims_one_newline() -> None:
    runner = Recorder("output\n")
    context = ctx(cmd_runner=runner)
    assert expand("<CMD:hostname>", context) == "output"
    assert runner.calls == [("hostname", CMD_TIMEOUT_SECONDS)]


def test_cmd_trims_a_crlf_ending() -> None:
    assert expand("<CMD:x>", ctx(cmd_runner=Recorder("out\r\n"))) == "out"


def test_cmd_leaves_output_without_a_newline_alone() -> None:
    assert expand("<CMD:x>", ctx(cmd_runner=Recorder("out"))) == "out"


def test_cmd_strips_only_one_trailing_newline() -> None:
    assert expand("<CMD:x>", ctx(cmd_runner=Recorder("a\n\n"))) == "a\n"


def test_cmd_uses_a_custom_timeout() -> None:
    runner = Recorder("ok")
    context = ctx(cmd_runner=runner, cmd_timeout=2.5)
    assert expand("<CMD:true>", context) == "ok"
    assert runner.calls == [("true", 2.5)]


def test_cmd_timeout_warns_and_leaves_the_token_literal() -> None:
    context = ctx(cmd_runner=Recorder(TimeoutError("slow")), cmd_timeout=0.5)
    assert expand("<CMD:sleep 5>", context) == "<CMD:sleep 5>"
    assert [issue.code for issue in context.warnings] == ["cmd-timeout"]
    assert "timed out after 0.5s" in context.warnings[0].message


def test_cmd_without_a_runner_is_an_error() -> None:
    with pytest.raises(ValidationError) as caught:
        expand("<CMD:hostname>")
    assert caught.value.code == "unavailable"
    assert caught.value.path == "cmd"


def test_cmd_runner_must_return_a_string() -> None:
    with pytest.raises(ValidationError) as caught:
        expand("<CMD:hostname>", ctx(cmd_runner=Recorder(123)))
    assert caught.value.code == "type"
    assert caught.value.path == "cmd"


def test_cmd_argument_can_contain_nested_angles() -> None:
    runner = Recorder("ok")
    context = ctx(cmd_runner=runner)
    assert expand("<CMD:echo <tag>>", context) == "ok"
    assert runner.calls == [("echo <tag>", CMD_TIMEOUT_SECONDS)]


# -- single pass -----------------------------------------------------------


def test_expansion_is_single_pass() -> None:
    context = ctx(variables={"A": "<V:B>", "B": "expanded"})
    assert expand("<V:A>", context) == "<V:B>"
    assert context.warnings == []


def test_substituted_literals_are_not_re_expanded() -> None:
    context = ctx(variables={"A": "<UUID>"}, literals={"UUID": "id"})
    assert expand("<V:A>", context) == "<UUID>"


def test_multiple_tokens_resolve_independently() -> None:
    context = ctx(variables={"A": "a"}, environ={"E": "e"}, globals={"G": "g"})
    assert expand("<V:A>-<ENV:E>-<GV:G>", context) == "a-e-g"


def test_warning_messages_returns_the_recorded_messages() -> None:
    context = ctx()
    expand("<V:X><ENV:Y><NOPE>", context)
    assert warning_messages(context) == [
        "unknown variable X",
        "unknown environment variable Y",
        "unknown token <NOPE>",
    ]
