"""Regression test for the VTE 'commit' -> backend input path.

VTE's ``commit`` signal hands its handler ``(terminal, text, size)``. The
handler in ``SessionManager.open_connection`` used to take only two
parameters, so *every* keystroke raised
``TypeError: _on_commit() takes 2 positional arguments but 3 were given``
and no typed input ever reached the shell (caught on the desktop, 2026-12-16;
the headless probes missed it because they wrote to the client directly,
bypassing the commit signal).

This fires the signal exactly as VTE does and asserts the encoded bytes reach
the backend. The process backend is mocked (``start`` no-op, ``write``
recorder) so the test is hermetic — no real shell is spawned.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw  # noqa: E402

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.sessions import SessionManager  # noqa: E402


def test_commit_signal_forwards_encoded_input_to_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Adw.init()  # widget runtime; idempotent

    # Hermetic backend: no process is spawned, writes are recorded.
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    written: list[bytes] = []
    monkeypatch.setattr(SessionClient, "write", lambda self, data: written.append(data))

    store = ConfigStore(tmp_path / "pac.yml")
    manager = SessionManager(config_store=store)
    connection = Connection(id=uuid.uuid4().hex, name="commit-test", type=ConnectionType.LOCAL)

    from pac_manager.ui.terminal import TerminalWidget

    tw = TerminalWidget()
    record = manager.open_connection(connection, terminal_widget=tw, config_store=store)
    assert record is not None, "open_connection failed for a local connection"

    # Isolate the commit's write (open_connection itself writes nothing).
    written.clear()

    # Fire 'commit' the way VTE does on user input: (terminal, text, size).
    text = "echo COMMIT_TEST\n"
    tw.get_terminal().emit("commit", text, len(text))

    # The handler must accept 3 args, encode the str, and forward the bytes.
    assert written == [text.encode("utf-8")]
