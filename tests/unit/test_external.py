"""Tests for the external process launcher's state registry (backends.external)."""

from __future__ import annotations

import sys
import threading

from pac_manager.backends import external


def test_get_stderr_lines_returns_captured_output() -> None:
    exited = threading.Event()
    result: list[tuple[int | None, int | None]] = []

    def on_exit(code: int | None, sig: int | None) -> None:
        result.append((code, sig))
        exited.set()

    handle = external.launch(
        [
            sys.executable,
            "-c",
            "import sys; print('first error', file=sys.stderr); "
            "print('second error', file=sys.stderr)",
        ],
        on_exit=on_exit,
    )
    assert exited.wait(10), "external process did not exit"
    assert result == [(0, None)]

    lines = external.get_stderr_lines(handle)
    assert lines == ["first error", "second error"]


def test_get_stderr_lines_reports_distinct_exit_code() -> None:
    """Popen.returncode must be interpreted as an exit code (not waitpid status)."""
    exited = threading.Event()
    result: list[tuple[int | None, int | None]] = []

    def on_exit(code: int | None, sig: int | None) -> None:
        result.append((code, sig))
        exited.set()

    external.launch([sys.executable, "-c", "import sys; sys.exit(3)"], on_exit=on_exit)
    assert exited.wait(10)
    assert result == [(3, None)]


def test_get_stderr_lines_unknown_handle() -> None:
    stale = external.ExternalHandle(pid=0, argv=["true"])
    assert external.get_stderr_lines(stale) == []


def test_state_registry_is_bounded() -> None:
    handles = []
    for _ in range(external._MAX_RETAINED_STATES + 4):
        handles.append(external.launch([sys.executable, "-c", "pass"]))
    assert len(external._EXTERNAL_STATES) <= external._MAX_RETAINED_STATES
    # Newest state is retained, oldest entries were pruned.
    assert handles[-1].pid in external._EXTERNAL_STATES
    assert handles[0].pid not in external._EXTERNAL_STATES
