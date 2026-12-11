"""Application logging, secret redaction, and the crash-report hook.

The ``pac_manager`` logger is configured here; library modules use
``logging.getLogger(__name__)`` as usual. In debug mode a rotating file log is
written under the XDG state directory, and both handlers pass every record
through :class:`RedactionFilter` so secrets never reach logs or tracebacks.
"""

from __future__ import annotations

import io
import logging
import logging.handlers
import os
import re
import sys
import traceback
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import TextIO, cast

from pac_manager import constants
from pac_manager.util import paths

LOGGER_NAME = "pac_manager"

_REDACTED = "********"
_REDACT_PATTERN = re.compile(r"(?i)(password|passwd|passphrase)\s*[=:]\s*(\S+)")
_REDACT_REPLACEMENT = r"\1=" + _REDACTED
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_HANDLER_MARKER = "_pac_manager_handler"


class Redactor:
    """Replace known secret values and password-like assignments in text."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self._secrets: tuple[str, ...] = ()
        self.set_secrets(secrets)

    def set_secrets(self, secrets: Iterable[str]) -> None:
        """Replace the literal secrets; values shorter than two chars are kept."""
        # Empty/one-character secrets would destroy useful log content (plan
        # §9.3), so they are deliberately not redacted.
        unique = {secret for secret in secrets if len(secret) >= 2}
        self._secrets = tuple(sorted(unique, key=len, reverse=True))

    def redact(self, text: str) -> str:
        """Return *text* with known secrets and password assignments masked."""
        for secret in self._secrets:
            text = text.replace(secret, _REDACTED)
        return _REDACT_PATTERN.sub(_REDACT_REPLACEMENT, text)


_REDACTOR = Redactor()


def set_secrets(secrets: Iterable[str]) -> None:
    """Replace the process-wide set of literal secrets to redact."""
    _REDACTOR.set_secrets(secrets)


def redact(text: str) -> str:
    """Redact the active secrets and password-like assignments from *text*."""
    return _REDACTOR.redact(text)


class RedactionFilter(logging.Filter):
    """A logging filter that redacts messages, arguments, and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact *record* in place and keep it."""
        record.msg = _REDACTOR.redact(record.getMessage())
        record.args = ()
        if record.exc_info and not record.exc_text:
            record.exc_text = _REDACTOR.redact(logging.Formatter().formatException(record.exc_info))
        if record.stack_info:
            record.stack_info = _REDACTOR.redact(record.stack_info)
        return True


class _PrivateRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating file handler that creates log files with mode ``0600``."""

    def _open(self) -> io.TextIOWrapper:
        fd = os.open(
            self.baseFilename,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        return cast(
            io.TextIOWrapper,
            os.fdopen(fd, self.mode, encoding=self.encoding, errors=self.errors),
        )


def debug_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return whether ``PAC_MANAGER_DEBUG`` requests debug logging."""
    source = os.environ if env is None else env
    return source.get(constants.DEBUG_ENV_VAR, "").strip().lower() in _TRUTHY


def configure(
    debug: bool | None = None,
    *,
    secrets: Iterable[str] = (),
    stream: TextIO | None = None,
) -> Path | None:
    """Configure the ``pac_manager`` logger.

    Args:
        debug: Force debug logging on/off. ``None`` reads
            ``PAC_MANAGER_DEBUG`` from the environment.
        secrets: Literal values that must never appear in log output.
        stream: Destination for the console handler; defaults to ``sys.stderr``.

    Returns:
        The debug log path when file logging is enabled, otherwise ``None``.
    """
    if debug is None:
        debug = debug_enabled()
    set_secrets(secrets)

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG if debug else logging.WARNING)
    logger.propagate = False
    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            logger.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(constants.LOG_FORMAT)
    redaction_filter = RedactionFilter()

    console = logging.StreamHandler(stream if stream is not None else sys.stderr)
    console.setLevel(logging.DEBUG if debug else logging.WARNING)
    console.setFormatter(formatter)
    console.addFilter(redaction_filter)
    setattr(console, _HANDLER_MARKER, True)
    logger.addHandler(console)

    if not debug:
        return None

    log_path = constants.app_log_file()
    try:
        paths.ensure_dir(log_path.parent, mode=0o700)
        file_handler = _PrivateRotatingFileHandler(
            log_path,
            maxBytes=constants.LOG_MAX_BYTES,
            backupCount=constants.LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        log_path.chmod(0o600)
    except OSError as exc:
        logger.warning("Could not open debug log %s: %s", log_path, exc)
        return None

    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redaction_filter)
    setattr(file_handler, _HANDLER_MARKER, True)
    logger.addHandler(file_handler)
    return log_path


def set_level(level: int) -> None:
    """Set the ``pac_manager`` logger and its handlers to *level*.

    ``--log-level`` needs to override the level chosen by :func:`configure`
    without changing whether file logging is enabled.
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    for handler in logger.handlers:
        handler.setLevel(level)


def handle_unhandled_exception(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: TracebackType | None,
) -> None:
    """Write a redacted local crash report and log the unhandled exception."""
    if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return

    formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    crash_path = constants.crash_log_file()
    try:
        paths.ensure_dir(crash_path.parent, mode=0o700)
        header = (
            f"PAC Manager {constants.VERSION} — unhandled exception\n"
            f"Time: {datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
            f"Log: {constants.app_log_file()}\n\n"
        )
        fd = os.open(
            crash_path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(header + _REDACTOR.redact(formatted) + "\n")
        crash_path.chmod(0o600)
    except OSError:
        logging.getLogger(LOGGER_NAME).exception("Could not write crash log %s", crash_path)

    logging.getLogger(LOGGER_NAME).critical(
        "Unhandled exception", exc_info=(exc_type, exc_value, exc_tb)
    )


def install_exception_hook() -> None:
    """Install :func:`handle_unhandled_exception` as ``sys.excepthook``."""
    sys.excepthook = handle_unhandled_exception
