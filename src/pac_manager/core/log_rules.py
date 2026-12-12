"""Session-log path expansion and secret redaction (plan §9.3/§9.5, P1-10).

The plan's §4.3 module map calls this file ``logging_rules.py``; task P1-10
names it ``log_rules.py``. The task name wins (a small, recorded deviation).

Two concerns live here:

* :func:`expand_filename` and :func:`resolve_log_path` turn a 4.x-compatible
  filename pattern into a safe, collision-free path. Every substituted value is
  sanitized, path separators and control characters become ``_``, spaces are
  collapsed, substituted components are capped at 80 characters, and the full
  path is capped at 240 characters. The expanded name is always a single path
  component, so ``../`` and absolute patterns cannot escape the log directory.
* :class:`Redactor` masks known secret values (longest first) and
  password-like assignments. It works on text and on raw bytes so logged
  terminal transcripts never need to be valid UTF-8.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from pac_manager.core.errors import ValidationError

DEFAULT_PATTERN = "%n_%Y%m%d_%H%M%S.log"
MAX_COMPONENT = 80
MAX_PATH = 240
ID_SHORT_LENGTH = 8

REDACTED = "********"
"""Replacement used for every redacted secret (plan §9.3)."""

_FORBIDDEN = frozenset('/\\:*?"<>|')
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
_STRFTIME_TOKENS = frozenset("YmdHMS")
_SPACE_RUN = re.compile(r" +")
_PASSWORD_TEXT = re.compile(r"(?i)(password|passwd|passphrase)\s*[=:]\s*(\S+)")
_PASSWORD_BYTES = re.compile(rb"(?i)(password|passwd|passphrase)\s*[=:]\s*(\S+)")
_TEXT_REPLACEMENT = r"\1=" + REDACTED
_BYTES_REPLACEMENT = rb"\1=" + REDACTED.encode("ascii")
_RedactValue = TypeVar("_RedactValue", str, bytes)


@dataclass(frozen=True)
class LogContext:
    """Values available to log path tokens (plan §9.5)."""

    name: str = ""
    group: str = ""
    host: str = ""
    user: str = ""
    type: str = ""
    connection_id: str = ""


def sanitize_component(value: str, *, limit: int = MAX_COMPONENT) -> str:
    """Return *value* safe for use as one path component.

    ``/ \\ : * ? " < > |`` and Unicode control characters become ``_``, runs
    of spaces collapse to one space, surrounding spaces are removed, and the
    result is truncated to *limit* characters. An empty value, ``.``, or
    ``..`` becomes ``_`` so it cannot change the directory being written to.
    """
    if limit <= 0:
        raise ValidationError("log.limit", "range", "limit must be greater than zero")

    characters: list[str] = []
    for character in value:
        if character in _FORBIDDEN or unicodedata.category(character) in _CONTROL_CATEGORIES:
            characters.append("_")
        elif character.isspace():
            characters.append(" ")
        else:
            characters.append(character)

    cleaned = _SPACE_RUN.sub(" ", "".join(characters)).strip()
    if not cleaned or cleaned in {".", ".."}:
        cleaned = "_"
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip(" .")
        if not cleaned:
            cleaned = "_"
    return cleaned


def _token_value(token: str, context: LogContext, now: datetime) -> str:
    """Expand one character following a ``%``."""
    if token == "%":
        return "%"
    values = {
        "n": context.name,
        "g": context.group,
        "h": context.host,
        "u": context.user,
        "t": context.type,
    }
    if token in values:
        return sanitize_component(values[token])
    if token == "i":
        return sanitize_component(context.connection_id[:ID_SHORT_LENGTH])
    if token in _STRFTIME_TOKENS:
        return now.strftime(f"%{token}")
    return "%" + token


def expand_filename(
    pattern: str | None,
    context: LogContext | None = None,
    *,
    now: datetime | None = None,
) -> str:
    """Expand *pattern* into one sanitized filename component.

    ``None`` or an empty pattern selects :data:`DEFAULT_PATTERN`. Unknown
    tokens are kept literally; a trailing ``%`` is a literal ``%``.
    """
    selected = pattern or DEFAULT_PATTERN
    moment = now or datetime.now()
    log_context = context or LogContext()

    expanded: list[str] = []
    index = 0
    while index < len(selected):
        character = selected[index]
        if character == "%" and index + 1 < len(selected):
            expanded.append(_token_value(selected[index + 1], log_context, moment))
            index += 2
        elif character == "%":
            expanded.append("%")
            index += 1
        else:
            expanded.append(character)
            index += 1

    return sanitize_component("".join(expanded), limit=MAX_PATH)


def _fit_path(directory: Path, filename: str, limit: int = MAX_PATH) -> Path:
    """Return ``directory/filename`` capped at *limit* characters."""
    candidate = directory / filename
    if len(str(candidate)) <= limit:
        return candidate

    available = limit - len(str(directory)) - 1
    if available <= 0:
        raise ValidationError(
            "log.directory",
            "length",
            f"log directory leaves no room in a {limit}-character path",
        )

    stem, suffix = os.path.splitext(filename)
    room = available - len(suffix)
    filename = stem[:room] + suffix if room > 0 else filename[:available]
    if not filename or filename in {".", ".."}:
        filename = "_"
    return directory / filename


def resolve_log_path(
    directory: str | os.PathLike[str],
    pattern: str | None = None,
    *,
    context: LogContext | None = None,
    now: datetime | None = None,
    exists: Callable[[Path], bool] | None = None,
    max_collisions: int = 1000,
) -> Path:
    """Return a sanitized, non-colliding log path inside *directory*.

    When the expanded name is already taken, ``_1``, ``_2``, ... is inserted
    before the suffix. *exists* is injectable so tests never touch the file
    system; it defaults to :meth:`Path.exists`.
    """
    target = Path(directory)
    filename = expand_filename(pattern, context, now=now)
    is_taken = Path.exists if exists is None else exists
    stem, suffix = os.path.splitext(filename)

    index = 0
    while True:
        current = filename if index == 0 else f"{stem}_{index}{suffix}"
        candidate = _fit_path(target, current)
        if not is_taken(candidate):
            return candidate
        index += 1
        if index > max_collisions:
            raise ValidationError(
                "log.pattern",
                "collision",
                f"could not find a free log filename after {max_collisions} collisions",
            )


class Redactor:
    """Replace known secrets and password-like assignments in text or bytes."""

    def __init__(self, secrets: Iterable[str | bytes] = ()) -> None:
        self._text_secrets: tuple[str, ...] = ()
        self._bytes_secrets: tuple[bytes, ...] = ()
        self.set_secrets(secrets)

    def set_secrets(self, secrets: Iterable[str | bytes]) -> None:
        """Replace the active secrets; values shorter than two units are ignored."""
        text: set[str] = set()
        raw: set[bytes] = set()
        for secret in secrets:
            if isinstance(secret, bytes):
                if len(secret) < 2:
                    continue
                raw.add(secret)
                decoded = secret.decode("utf-8", errors="replace")
                if len(decoded) >= 2:
                    text.add(decoded)
            elif isinstance(secret, str):
                if len(secret) < 2:
                    continue
                text.add(secret)
                raw.add(secret.encode("utf-8"))
            else:
                raise TypeError("secrets must be str or bytes")

        self._text_secrets = tuple(sorted(text, key=len, reverse=True))
        self._bytes_secrets = tuple(sorted(raw, key=len, reverse=True))

    def redact(self, data: _RedactValue) -> _RedactValue:
        """Redact *data*, preserving whether it is text or bytes."""
        if isinstance(data, bytes):
            return self.redact_bytes(data)
        return self.redact_text(data)

    def redact_text(self, text: str) -> str:
        """Redact secrets and password assignments from *text*."""
        for secret in self._text_secrets:
            text = text.replace(secret, REDACTED)
        return _PASSWORD_TEXT.sub(_TEXT_REPLACEMENT, text)

    def redact_bytes(self, data: bytes) -> bytes:
        """Redact secrets and password assignments from raw *data*."""
        for secret in self._bytes_secrets:
            data = data.replace(secret, REDACTED.encode("ascii"))
        return _PASSWORD_BYTES.sub(_BYTES_REPLACEMENT, data)


__all__ = [
    "DEFAULT_PATTERN",
    "ID_SHORT_LENGTH",
    "MAX_COMPONENT",
    "MAX_PATH",
    "REDACTED",
    "LogContext",
    "Redactor",
    "expand_filename",
    "resolve_log_path",
    "sanitize_component",
]
