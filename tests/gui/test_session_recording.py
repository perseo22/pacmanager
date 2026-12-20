"""GUI tests for always-on session recording and its cleanup (P3-14).

The backend side (what gets written, redaction, timestamps) is covered by
``tests/integration/test_session_logging.py``; the recording-lifecycle
bookkeeping by ``tests/unit/test_session_recording.py``. These tests cover the
window/app wiring:

* every session gets a disposable recording, and the "Save Session Log…"
  action exists, is parameter-less (so the command palette offers it), is
  offered by the tab menu, and promotes the file into the log folder;
* closing a tab deletes the recording;
* a session that ends but keeps its tab does not lose the recording until the
  tab goes;
* a saved recording survives everything;
* the application prunes leftovers at startup.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.ui import actions as actions_module  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.SessionRecording{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the disposable-recording directory into the test's tmp dir."""
    directory = tmp_path / "session-logs"
    monkeypatch.setattr(constants, "scratch_logs_dir", lambda: directory)
    return directory


def _pump(seconds: float = 0.35) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _open_window(
    application: Adw.Application, store: ConfigStore, **kwargs: Any
) -> main_window_module.PacManagerWindow:
    return main_window_module.PacManagerWindow(
        application=application, config_store=store, **kwargs
    )


def _store(tmp_path: Path, **behavior: object) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    for key, value in behavior.items():
        setattr(store.config.settings.behavior, key, value)
    return store


def _add_connection(store: ConfigStore, name: str = "rec-conn") -> Connection:
    connection = Connection(id=uuid.uuid4().hex, name=name, type=ConnectionType.LOCAL)
    store.add_connection(connection)
    return connection


def _open_session(
    application: Adw.Application,
    store: ConfigStore,
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[main_window_module.PacManagerWindow, Any, Path]:
    """Open one connection with a mocked backend and plant its recording."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    connection = _add_connection(store)
    window = _open_window(application, store)
    window.present()
    _pump(0.4)
    window._open_connection(connection)
    _pump(0.5)
    manager = window._session_manager
    assert manager is not None
    record = manager.get_all_sessions()[0]

    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / f"{record.session_id}.log"
    path.write_text("everything the terminal showed\n")
    record.log_path = str(path)
    record.log_enabled = True
    record.log_scratch = True
    return window, record, path


# ---------------------------------------------------------------------------
# The action
# ---------------------------------------------------------------------------


def test_save_session_log_action_is_parameterless() -> None:
    """Parameter-less and accelerator-free, so the palette and menus can use it."""
    defn = next(d for d in actions_module.ALL_ACTIONS if d.name == "save-session-log")
    assert defn.parameter_type is None
    assert defn.accelerator is None


def test_tab_menu_offers_save_session_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tab right-click menu references the action."""
    from pac_manager.ui import menus

    recorded: list[str] = []
    original = menus._item

    def spy(label: str, action: str, *, parameter: str | None = None):  # type: ignore[no-untyped-def]
        recorded.append(action)
        return original(label, action, parameter=parameter)

    monkeypatch.setattr(menus, "_item", spy)
    menus.build_tab_context_menu(tab_index=0, tab_count=1)
    assert "win.save-session-log" in recorded


def test_save_session_log_action_is_registered(
    application: Adw.Application, tmp_path: Path, scratch: Path
) -> None:
    """The window exposes a parameter-less ``save-session-log`` action."""
    store = _store(tmp_path)
    window = _open_window(application, store)
    try:
        action = window.lookup_action("save-session-log")
        assert action is not None
        assert action.get_parameter_type() is None
    finally:
        window.destroy()
        _pump(0.2)


def test_save_session_log_moves_the_recording(
    application: Adw.Application,
    tmp_path: Path,
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Activating the action promotes the file and marks the record kept."""
    store = _store(tmp_path)
    store.config.settings.logging.directory = str(tmp_path / "logs")
    store.config.settings.logging.filename_pattern = "%n.log"
    window, record, path = _open_session(application, store, scratch, monkeypatch)
    try:
        action = window.lookup_action("save-session-log")
        assert action is not None
        action.activate(None)
        _pump(0.4)

        assert record.log_kept is True
        assert record.log_scratch is False
        destination = tmp_path / "logs" / "rec-conn.log"
        assert destination.exists(), "the recording was not promoted"
        assert destination.read_text() == "everything the terminal showed\n"
        assert not path.exists(), "the scratch copy must be moved, not copied"
    finally:
        window.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------


def test_closing_a_tab_deletes_its_recording(
    application: Adw.Application,
    tmp_path: Path,
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recording is disposable: it goes with the tab."""
    store = _store(tmp_path)
    window, record, path = _open_session(application, store, scratch, monkeypatch)
    try:
        window._tab_manager.close_page_without_confirmation(record.tab_page)
        _pump(0.4)
        assert not path.exists(), "closing the tab left the recording behind"
    finally:
        window.destroy()
        _pump(0.2)


def test_a_kept_tab_keeps_its_recording_until_it_closes(
    application: Adw.Application,
    tmp_path: Path,
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session that ends but keeps its tab must not lose the transcript."""
    store = _store(tmp_path, close_tab_on_exit=False)
    window, record, path = _open_session(application, store, scratch, monkeypatch)
    try:
        page = record.tab_page
        record.client.on_exit(0, None, 100)
        _pump(0.4)

        assert window._session_manager.session_count == 0
        assert path.exists(), "the session ending deleted a recording its tab still needs"

        window._tab_manager.close_page_without_confirmation(page)
        _pump(0.4)
        assert not path.exists(), "closing the tab left the recording behind"
    finally:
        window.destroy()
        _pump(0.2)


def test_a_saved_recording_survives_the_tab_closing(
    application: Adw.Application,
    tmp_path: Path,
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the user saved is theirs: tab close must not touch it."""
    store = _store(tmp_path)
    store.config.settings.logging.directory = str(tmp_path / "logs")
    store.config.settings.logging.filename_pattern = "%n.log"
    window, record, _path = _open_session(application, store, scratch, monkeypatch)
    try:
        window._on_save_session_log_action()
        _pump(0.3)
        destination = tmp_path / "logs" / "rec-conn.log"
        assert destination.exists()

        window._tab_manager.close_page_without_confirmation(record.tab_page)
        _pump(0.4)
        assert destination.exists(), "closing the tab deleted a saved recording"
    finally:
        window.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# Application-level pruning
# ---------------------------------------------------------------------------


def test_startup_prunes_leftover_recordings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A previous run's recordings are cleared when the app starts, once."""
    from pac_manager.app import PacManagerApplication

    scratch = tmp_path / "session-logs"
    scratch.mkdir()
    (scratch / "stale-1.log").write_text("from a crashed run")
    (scratch / "stale-2.log").write_text("from a killed run")
    (scratch / "unrelated.txt").write_text("not a recording")
    monkeypatch.setattr(constants, "scratch_logs_dir", lambda: scratch)

    try:
        app = PacManagerApplication(config_path=tmp_path / "pac.yml")
        app._prune_stale_session_logs()

        assert not (scratch / "stale-1.log").exists()
        assert not (scratch / "stale-2.log").exists()
        assert (scratch / "unrelated.txt").exists()

        # Idempotent: activate() may run more than once, and must not re-scan.
        assert app._stale_logs_pruned is True
        (scratch / "stale-3.log").write_text("should survive a second call")
        app._prune_stale_session_logs()
        assert (scratch / "stale-3.log").exists()
    finally:
        # tests/unit/test_cli.py asserts the CLI never imports the app
        # (lazy-import startup check) by inspecting sys.modules — don't leave
        # pac_manager.app imported for it.
        sys.modules.pop("pac_manager.app", None)


def test_shutdown_prunes_recordings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recordings do not survive the application."""
    from pac_manager import app as app_module
    from pac_manager import secrets as secrets_module

    scratch = tmp_path / "session-logs"
    scratch.mkdir()
    (scratch / "live.log").write_text("in progress")
    monkeypatch.setattr(constants, "scratch_logs_dir", lambda: scratch)

    pruned: list[int] = []

    def _prune(*_args: object, **_kwargs: object) -> int:
        pruned.append(1)
        return 0

    class _StubSecretService:
        def clear_cache(self) -> None:
            return None

    monkeypatch.setattr(app_module, "prune_session_logs", _prune)
    monkeypatch.setattr(
        secrets_module, "get_secret_service", lambda: _StubSecretService(), raising=False
    )

    try:
        app = app_module.PacManagerApplication(config_path=tmp_path / "pac.yml")
        app.do_shutdown()
        assert pruned, "shutdown did not prune the session recordings"
    finally:
        # See the note in test_startup_prunes_leftover_recordings.
        sys.modules.pop("pac_manager.app", None)
