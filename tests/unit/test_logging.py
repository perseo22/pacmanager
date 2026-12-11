"""Tests for logging, redaction, and crash reporting (P0-03)."""

from __future__ import annotations

import io
import logging
import stat
import sys
from collections.abc import Iterator

import pytest

from pac_manager import constants, logging_setup


@pytest.fixture(autouse=True)
def clean_logger() -> Iterator[None]:
    """Reset the pac_manager logger and redactor around every test."""
    logger = logging.getLogger(logging_setup.LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)
    logger.propagate = True
    logging_setup.set_secrets(())
    yield
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)
    logger.propagate = True
    logging_setup.set_secrets(())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", True),
        ("true", True),
        (" YES ", True),
        ("0", False),
        ("", False),
        ("off", False),
    ],
)
def test_debug_enabled_values(value: str, expected: bool) -> None:
    assert logging_setup.debug_enabled({constants.DEBUG_ENV_VAR: value}) is expected


def test_debug_enabled_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(constants.DEBUG_ENV_VAR, "1")
    assert logging_setup.debug_enabled() is True


def test_configure_defaults_to_warning_on_console() -> None:
    stream = io.StringIO()
    assert logging_setup.configure(debug=False, stream=stream) is None

    logger = logging.getLogger("pac_manager.test")
    logger.info("info line")
    logger.warning("warning line")

    output = stream.getvalue()
    assert "info line" not in output
    assert "warning line" in output
    assert "WARNING pac_manager.test: warning line" in output


def test_configure_replaces_its_own_handlers() -> None:
    first = io.StringIO()
    second = io.StringIO()
    logging_setup.configure(debug=False, stream=first)
    logging_setup.configure(debug=False, stream=second)

    logging.getLogger("pac_manager.test").warning("fresh")
    assert "fresh" not in first.getvalue()
    assert "fresh" in second.getvalue()


def test_configure_reads_debug_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(constants.DEBUG_ENV_VAR, "1")
    assert logging_setup.configure(stream=io.StringIO()) is not None


def test_debug_creates_private_rotating_file() -> None:
    stream = io.StringIO()
    path = logging_setup.configure(debug=True, stream=stream)
    assert path == constants.app_log_file()
    assert path is not None

    logging.getLogger("pac_manager.test").debug("debug line")
    for handler in logging.getLogger(logging_setup.LOGGER_NAME).handlers:
        handler.flush()

    text = path.read_text(encoding="utf-8")
    assert "DEBUG pac_manager.test: debug line" in text
    assert "debug line" in stream.getvalue()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_redacts_password_assignment() -> None:
    stream = io.StringIO()
    logging_setup.configure(debug=False, stream=stream)
    logging.getLogger("pac_manager.test").warning("connect with password=secret")

    output = stream.getvalue()
    assert "password=secret" not in output
    assert "password=********" in output


def test_redacts_configured_secrets_longest_first() -> None:
    stream = io.StringIO()
    logging_setup.configure(debug=False, stream=stream, secrets=["hunter2", "x"])
    logging.getLogger("pac_manager.test").warning("auth %s and x", "hunter2")

    output = stream.getvalue()
    assert "hunter2" not in output
    assert "auth ******** and x" in output


def test_redacts_traceback_text() -> None:
    stream = io.StringIO()
    logging_setup.configure(debug=False, stream=stream, secrets=["hunter2"])
    logger = logging.getLogger("pac_manager.test")

    try:
        raise RuntimeError("boom hunter2")
    except RuntimeError:
        logger.exception("failed")

    output = stream.getvalue()
    assert "hunter2" not in output
    assert "RuntimeError: boom ********" in output


def test_public_redact_helper() -> None:
    logging_setup.set_secrets(["hunter2"])
    assert logging_setup.redact("hunter2 password=secret") == "******** password=********"


def test_crash_report_is_private_and_redacted() -> None:
    stream = io.StringIO()
    logging_setup.configure(debug=False, stream=stream, secrets=["hunter2"])
    try:
        raise RuntimeError("failed for hunter2 password=secret")
    except RuntimeError as exc:
        logging_setup.handle_unhandled_exception(type(exc), exc, exc.__traceback__)

    crash = constants.crash_log_file()
    text = crash.read_text(encoding="utf-8")
    assert "hunter2" not in text
    assert "password=secret" not in text
    assert "password=********" in text
    assert "Traceback (most recent call last):" in text
    assert str(constants.app_log_file()) in text
    assert str(constants.VERSION) in text
    assert stat.S_IMODE(crash.stat().st_mode) == 0o600
    assert stat.S_IMODE(crash.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("exc_type", [KeyboardInterrupt, SystemExit])
def test_crash_hook_skips_control_flow_exceptions(
    exc_type: type[BaseException], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(sys, "__excepthook__", lambda *args: calls.append(args))

    logging_setup.handle_unhandled_exception(exc_type, exc_type(), None)

    assert len(calls) == 1
    assert not constants.crash_log_file().exists()


def test_install_exception_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    logging_setup.install_exception_hook()
    assert sys.excepthook is logging_setup.handle_unhandled_exception
