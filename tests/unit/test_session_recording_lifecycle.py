"""Unit tests for always-on session recording and its cleanup (P3-14).

The model: every terminal session is recorded to a *disposable* file from the
moment it starts, with no size limit. The recording is deleted when the
session's tab closes, when the application stops, and at the next startup —
unless the user keeps it with the "Save Session Log…" action, which moves it
into their log folder.

These tests drive the bookkeeping directly (no backend, no display): the
backend side is covered by ``tests/integration/test_session_logging.py``.
"""

from __future__ import annotations

import os
import stat
import uuid
from pathlib import Path

import pytest

from pac_manager.core.errors import CommandError
from pac_manager.core.model import Connection, ConnectionType
from pac_manager.sessions import (
    SessionManager,
    SessionRecord,
    delete_session_log,
    harden_log_permissions,
    prune_session_logs,
    save_session_log,
)


def _connection(name: str = "web-01") -> Connection:
    return Connection(
        id=uuid.uuid4().hex,
        name=name,
        type=ConnectionType.SSH,
        host="example.com",
        user="admin",
    )


def _record(
    manager: SessionManager,
    *,
    scratch: bool = True,
    kept: bool = False,
    path: str | None = None,
    tab_page: object = None,
) -> SessionRecord:
    connection = _connection()
    record = SessionRecord(
        session_id=uuid.uuid4().hex[:12],
        connection_id=connection.id,
        connection=connection,
        tab_page=tab_page,
        log_enabled=True,
        log_scratch=scratch,
        log_kept=kept,
        log_path=path,
    )
    manager._sessions[record.session_id] = record
    return record


@pytest.fixture
def manager() -> SessionManager:
    return SessionManager()


# ---------------------------------------------------------------------------
# Pruning leftover recordings
# ---------------------------------------------------------------------------


def test_prune_removes_only_log_files(tmp_path: Path) -> None:
    scratch = tmp_path / "session-logs"
    scratch.mkdir()
    (scratch / "a.log").write_text("x")
    (scratch / "b.log").write_text("y")
    (scratch / "keep-me.txt").write_text("z")
    (scratch / "nested").mkdir()

    assert prune_session_logs(scratch) == 2
    assert sorted(p.name for p in scratch.iterdir()) == ["keep-me.txt", "nested"]


def test_prune_tolerates_a_missing_directory(tmp_path: Path) -> None:
    assert prune_session_logs(tmp_path / "nope") == 0


def test_prune_survives_an_unreadable_directory(tmp_path: Path) -> None:
    scratch = tmp_path / "session-logs"
    scratch.mkdir()
    (scratch / "a.log").write_text("x")
    # A file where a directory is expected: iterdir() raises, must not propagate.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir")
    assert prune_session_logs(blocker) == 0


# ---------------------------------------------------------------------------
# Deleting
# ---------------------------------------------------------------------------


def test_delete_removes_a_scratch_recording(tmp_path: Path, manager: SessionManager) -> None:
    path = tmp_path / "s.log"
    path.write_text("transcript")
    record = _record(manager, path=str(path))

    delete_session_log(record)
    assert not path.exists()


def test_delete_keeps_a_saved_recording(tmp_path: Path, manager: SessionManager) -> None:
    path = tmp_path / "s.log"
    path.write_text("transcript")
    record = _record(manager, path=str(path), kept=True)

    delete_session_log(record)
    assert path.exists(), "a kept recording must survive"


def test_delete_ignores_kept_folder_recordings(tmp_path: Path, manager: SessionManager) -> None:
    path = tmp_path / "web-01_20260101.log"
    path.write_text("transcript")
    record = _record(manager, scratch=False, path=str(path))

    delete_session_log(record)
    assert path.exists(), "a recording in the user's log folder must never be deleted"


def test_delete_tolerates_a_missing_file(manager: SessionManager) -> None:
    record = _record(manager, path="/nonexistent/session.log")
    delete_session_log(record)  # must not raise


def test_delete_ignores_a_session_without_a_log(manager: SessionManager) -> None:
    delete_session_log(_record(manager, path=None))  # must not raise


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------


def test_save_moves_the_recording_into_the_log_folder(
    tmp_path: Path, manager: SessionManager
) -> None:
    scratch = tmp_path / "session-logs"
    scratch.mkdir()
    source = scratch / "abc123.log"
    source.write_text("everything the terminal showed")
    record = _record(manager, path=str(source))
    logs = tmp_path / "logs"

    destination = save_session_log(record, directory=str(logs), pattern="%n.log")

    assert destination.parent == logs
    assert destination.name == "web-01.log"
    assert destination.read_text() == "everything the terminal showed"
    assert not source.exists(), "the scratch copy must be moved, not copied"
    assert record.log_kept is True
    assert record.log_scratch is False
    assert record.log_path == str(destination)
    # Logs can contain anything: keep them private (plan §9.5).
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_save_avoids_name_collisions(tmp_path: Path, manager: SessionManager) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "web-01.log").write_text("an earlier session")
    source = tmp_path / "abc123.log"
    source.write_text("new")
    record = _record(manager, path=str(source))

    destination = save_session_log(record, directory=str(logs), pattern="%n.log")
    assert destination.name == "web-01_1.log"
    assert (logs / "web-01.log").read_text() == "an earlier session"


def test_save_is_idempotent(tmp_path: Path, manager: SessionManager) -> None:
    source = tmp_path / "abc123.log"
    source.write_text("transcript")
    record = _record(manager, path=str(source))
    logs = tmp_path / "logs"

    first = save_session_log(record, directory=str(logs), pattern="%n.log")
    second = save_session_log(record, directory=str(logs), pattern="%n.log")
    assert first == second
    assert len(list(logs.iterdir())) == 1


def test_save_creates_the_log_folder(tmp_path: Path, manager: SessionManager) -> None:
    source = tmp_path / "abc123.log"
    source.write_text("transcript")
    record = _record(manager, path=str(source))
    logs = tmp_path / "deep" / "logs"

    destination = save_session_log(record, directory=str(logs), pattern="%n.log")
    assert destination.exists()
    assert stat.S_IMODE(logs.stat().st_mode) == 0o700


def test_save_without_a_recording_raises(manager: SessionManager) -> None:
    record = _record(manager, path=None)
    with pytest.raises(CommandError):
        save_session_log(record, directory="/tmp/x", pattern="%n.log")


def test_save_with_a_vanished_file_raises(tmp_path: Path, manager: SessionManager) -> None:
    record = _record(manager, path=str(tmp_path / "gone.log"))
    with pytest.raises(CommandError):
        save_session_log(record, directory=str(tmp_path / "logs"), pattern="%n.log")


def test_saved_recording_survives_deletion(tmp_path: Path, manager: SessionManager) -> None:
    source = tmp_path / "abc123.log"
    source.write_text("transcript")
    record = _record(manager, path=str(source))
    destination = save_session_log(record, directory=str(tmp_path / "logs"), pattern="%n.log")

    delete_session_log(record)
    assert destination.exists(), "a saved recording must survive tab close"


# ---------------------------------------------------------------------------
# Bookkeeping for tabs that outlive their session
# ---------------------------------------------------------------------------


def _end(manager: SessionManager, record: SessionRecord) -> None:
    """End a session the way the backend's exit event does (pops the record)."""
    manager._cleanup_session(record.session_id, 0, None)


def test_finished_session_is_remembered_for_its_tab(manager: SessionManager) -> None:
    page = object()
    record = _record(manager, path="/tmp/abc.log", tab_page=page)
    _end(manager, record)

    assert manager._scratch_logs[record.session_id] == (page, "/tmp/abc.log")


def test_discard_for_page_removes_only_that_pages_recordings(
    manager: SessionManager, tmp_path: Path
) -> None:
    page_one = object()
    page_two = object()
    first = tmp_path / "a.log"
    second = tmp_path / "b.log"
    first.write_text("x")
    second.write_text("x")
    _end(manager, _record(manager, path=str(first), tab_page=page_one))
    _end(manager, _record(manager, path=str(second), tab_page=page_two))

    assert manager.discard_scratch_logs_for_page(page_one) == 1
    assert not first.exists()
    assert second.exists()
    assert manager.discard_scratch_logs_for_page(page_two) == 1
    assert not second.exists()


def test_discard_all_clears_everything(manager: SessionManager, tmp_path: Path) -> None:
    paths = []
    for index in range(3):
        path = tmp_path / f"{index}.log"
        path.write_text("x")
        paths.append(path)
        _end(manager, _record(manager, path=str(path), tab_page=object()))

    assert manager.discard_all_scratch_logs() == 3
    assert manager._scratch_logs == {}
    assert not any(path.exists() for path in paths)


def test_kept_recordings_are_not_tracked(manager: SessionManager, tmp_path: Path) -> None:
    path = tmp_path / "kept.log"
    path.write_text("x")
    _end(manager, _record(manager, path=str(path), kept=True))

    assert manager._scratch_logs == {}
    assert path.exists()


def test_discard_unknown_session_is_a_no_op(manager: SessionManager) -> None:
    assert manager.discard_scratch_log("nope") is False
    assert manager.discard_scratch_logs_for_page("nope") == 0
    assert manager.discard_all_scratch_logs() == 0


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


def test_harden_log_permissions_sets_0600(tmp_path: Path) -> None:
    path = tmp_path / "s.log"
    path.write_text("x")
    os.chmod(path, 0o644)

    harden_log_permissions(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_harden_log_permissions_tolerates_a_missing_file(tmp_path: Path) -> None:
    harden_log_permissions(tmp_path / "gone.log")  # must not raise
