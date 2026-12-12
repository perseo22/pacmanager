"""Character-based token expansion (plan §9.1/§9.2, P1-06).

Tokens are parsed with a small state machine rather than a regular expression,
so a token value may contain ``<``/``>`` pairs (balanced nesting) or an escaped
``<<``. Expansion is single-pass: substituted values are appended verbatim and
never rescanned, which avoids injection loops such as ``A = <V:B>``.

Supported tokens:

``<GV:NAME>``
    Global variable from :attr:`ExpansionContext.globals`.
``<V:NAME>``
    Effective connection variable from :attr:`ExpansionContext.variables`.
``<ENV:NAME>``
    Process environment from :attr:`ExpansionContext.environ`.
``<ASK:Text>``
    Calls :attr:`ExpansionContext.ask`; rejected in non-interactive contexts.
``<CMD:command>``
    Calls :attr:`ExpansionContext.cmd_runner` with the configured timeout and
    strips one trailing line ending.
``<CTRL_X>``
    Control character for ``A``-``Z``.
``<UUID>``, ``<TITLE>``, …
    Literal values from :attr:`ExpansionContext.literals`.
``<<``
    Literal ``<`` everywhere, including inside token values.

Unknown variables and tokens are left untouched and recorded as
:class:`~pac_manager.core.errors.ValidationIssue` warnings in
:attr:`ExpansionContext.warnings`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from pac_manager.core.errors import ValidationError, ValidationIssue

CMD_TIMEOUT_SECONDS = 10.0
"""Default timeout for ``<CMD:>`` (plan §9.1)."""

TEXT = "text"
TOKEN = "token"


@dataclass(frozen=True)
class Token:
    """One tokenizer segment: literal text or the content between ``<``/``>``."""

    kind: str
    value: str


def _find_close(text: str, start: int) -> int | None:
    """Return the index of the ``>`` matching the ``<`` before *start*.

    Nested ``<``/``>`` pairs are balanced, and ``<<`` inside a token is
    treated as a literal ``<`` rather than opening a nested pair.
    """
    depth = 1
    index = start
    while index < len(text):
        if text[index] == "<":
            if index + 1 < len(text) and text[index + 1] == "<":
                index += 2
                continue
            depth += 1
        elif text[index] == ">":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def tokenize(text: str) -> list[Token]:
    """Split *text* into literal and token segments.

    ``<<`` becomes literal ``<`` in text segments. An unclosed ``<`` is kept
    as literal text.
    """
    tokens: list[Token] = []
    buffer: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "<":
            if index + 1 < len(text) and text[index + 1] == "<":
                buffer.append("<")
                index += 2
                continue
            close = _find_close(text, index + 1)
            if close is not None:
                if buffer:
                    tokens.append(Token(TEXT, "".join(buffer)))
                    buffer = []
                tokens.append(Token(TOKEN, text[index + 1 : close]))
                index = close + 1
                continue
        buffer.append(char)
        index += 1
    if buffer:
        tokens.append(Token(TEXT, "".join(buffer)))
    return tokens


def _iter_tokens(text: str) -> Iterator[Token]:
    """Yield tokenizer segments lazily (internal convenience)."""
    yield from tokenize(text)


def _warning(ctx: ExpansionContext, code: str, message: str) -> None:
    ctx.warnings.append(ValidationIssue("variables", code, message, "warning"))


def _string_value(mapping: Mapping[str, Any], name: str) -> str | None:
    value = mapping.get(name)
    return value if isinstance(value, str) else None


def _strip_one_newline(value: str) -> str:
    if value.endswith("\r\n"):
        return value[:-2]
    if value.endswith("\n"):
        return value[:-1]
    return value


def _expand_control(content: str, ctx: ExpansionContext) -> str | None:
    """Return the control character for ``CTRL_X`` or ``None`` if invalid."""
    letter = content[len("CTRL_") :]
    if len(letter) == 1 and "A" <= letter <= "Z":
        return chr(ord(letter) - ord("A") + 1)
    _warning(ctx, "unknown-token", f"unknown token <{content}>")
    return None


def _expand_ask(argument: str, ctx: ExpansionContext) -> str:
    if not ctx.interactive:
        raise ValidationError(
            "ask", "context", "<ASK:> is not allowed in a non-interactive context"
        )
    if ctx.ask is None:
        raise ValidationError("ask", "unavailable", "<ASK:> has no prompt callback")
    return ctx.ask(argument)


def _expand_command(argument: str, ctx: ExpansionContext) -> str:
    if ctx.cmd_runner is None:
        raise ValidationError("cmd", "unavailable", "<CMD:> has no command runner")
    try:
        output = ctx.cmd_runner(argument, ctx.cmd_timeout)
    except TimeoutError:
        _warning(ctx, "cmd-timeout", f"<CMD:{argument}> timed out after {ctx.cmd_timeout:g}s")
        return f"<CMD:{argument}>"
    if not isinstance(output, str):
        raise ValidationError("cmd", "type", "<CMD:> runner must return a string")
    return _strip_one_newline(output)


def _expand_token(raw: str, ctx: ExpansionContext) -> str:
    """Expand one token's inner content, or return the original token."""
    literal = f"<{raw}>"
    content = raw.replace("<<", "<")
    if content.startswith("CTRL_"):
        expanded = _expand_control(content, ctx)
        return literal if expanded is None else expanded

    if ":" in content:
        kind, argument = content.split(":", 1)
    else:
        kind, argument = content, None

    if kind == "GV" and argument is not None:
        value = _string_value(ctx.globals, argument)
        if value is None:
            _warning(ctx, "unknown-variable", f"unknown global variable {argument}")
            return literal
        return value
    if kind == "V" and argument is not None:
        value = _string_value(ctx.variables, argument)
        if value is None:
            _warning(ctx, "unknown-variable", f"unknown variable {argument}")
            return literal
        return value
    if kind == "ENV" and argument is not None:
        value = _string_value(ctx.environ, argument)
        if value is None:
            _warning(ctx, "unknown-env", f"unknown environment variable {argument}")
            return literal
        return value
    if kind == "ASK" and argument is not None:
        return _expand_ask(argument, ctx)
    if kind == "CMD" and argument is not None:
        return _expand_command(argument, ctx)
    if argument is None and kind in ctx.literals:
        return ctx.literals[kind]

    _warning(ctx, "unknown-token", f"unknown token <{content}>")
    return literal


@dataclass
class ExpansionContext:
    """Inputs and output warnings for one expansion pass."""

    variables: Mapping[str, str] = field(default_factory=dict)
    globals: Mapping[str, str] = field(default_factory=dict)
    environ: Mapping[str, str] = field(default_factory=dict)
    literals: Mapping[str, str] = field(default_factory=dict)
    ask: Callable[[str], str] | None = None
    cmd_runner: Callable[[str, float], str] | None = None
    interactive: bool = True
    cmd_timeout: float = CMD_TIMEOUT_SECONDS
    warnings: list[ValidationIssue] = field(default_factory=list)


def expand(text: str, ctx: ExpansionContext | None = None) -> str:
    """Expand tokens in *text* once, appending warnings to *ctx*."""
    context = ctx if ctx is not None else ExpansionContext()
    parts: list[str] = []
    for token in _iter_tokens(text):
        if token.kind == TEXT:
            parts.append(token.value)
        else:
            parts.append(_expand_token(token.value, context))
    return "".join(parts)


def warning_messages(ctx: ExpansionContext) -> list[str]:
    """Return the human-readable messages from the last expansion."""
    return [issue.message for issue in ctx.warnings]


__all__ = [
    "CMD_TIMEOUT_SECONDS",
    "ExpansionContext",
    "Token",
    "expand",
    "tokenize",
    "warning_messages",
]
