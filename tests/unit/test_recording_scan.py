"""Unit tests for the session recording browser's scanning logic (P3-15).

The GTK half is covered by ``tests/gui/test_recording_browser.py``; these
cover the parts that decide *what* the browser shows: which files count as
recordings, how they are sorted and labelled, and how the filter behaves.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from pac_manager.core.config import ConfigStore
from pac_manager.ui.recording_browser import (
    RecordingInfo,
    active_recording_paths,
    filter_recordings,
    human_size,
    recording_dirs,
    scan_recordings,
)


def _touch(path: Path, content: str = "x" * 10, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_human_size() -> None:
    assert human_size(0) == "0 B"
    assert human_size(512) == "512 B"
    assert human_size(1024) == "1.0 KiB"
    assert human_size(1536) == "1.5 KiB"
    assert human_size(1024 * 1024) == "1.0 MiB"
    assert human_size(1024 * 1024 * 1024 * 3) == "3.0 GiB"


def test_scan_lists_both_folders_and_skips_the_rest(tmp_path: Path) -> None:
    kept = tmp_path / "logs"
    scratch = tmp_path / "session-logs"
    _touch(kept / "web-01_20260101_101010.log")
    _touch(scratch / "abc123.log")
    _touch(kept / "notes.txt")
    _touch(scratch / "README")
    (scratch / "adir.log").mkdir()

    found = scan_recordings(kept, scratch)
    names = {item.name for item in found}

    assert names == {"web-01_20260101_101010.log", "abc123.log"}
    by_name = {item.name: item for item in found}
    assert by_name["web-01_20260101_101010.log"].scratch is False
    assert by_name["abc123.log"].scratch is True
    assert by_name["abc123.log"].size == 10


def test_scan_tolerates_missing_and_unreadable_folders(tmp_path: Path) -> None:
    kept = tmp_path / "logs"
    _touch(kept / "a.log")
    # Neither folder exists yet on a fresh install.
    assert scan_recordings(tmp_path / "nope", tmp_path / "also-nope") == []

    # A file where a directory is expected: iterdir() raises, must not escape,
    # and the readable folder is still scanned.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    found = scan_recordings(kept, blocker)
    assert [item.name for item in found] == ["a.log"]
    assert found[0].scratch is False


def test_scan_sorts_newest_first(tmp_path: Path) -> None:
    kept = tmp_path / "logs"
    old = time.time() - 7200
    new = time.time()
    _touch(kept / "old.log", mtime=old)
    _touch(kept / "new.log", mtime=new)

    found = scan_recordings(kept, tmp_path / "scratch")
    assert [item.name for item in found] == ["new.log", "old.log"]


def test_scan_marks_active_recordings(tmp_path: Path) -> None:
    scratch = tmp_path / "session-logs"
    live = _touch(scratch / "live.log")
    _touch(scratch / "finished.log")

    found = scan_recordings(scratch, scratch, active_paths={str(live)})
    by_name = {item.name: item for item in found}
    assert by_name["live.log"].active is True
    assert by_name["finished.log"].active is False


def test_filter_recordings() -> None:
    items = [
        RecordingInfo(path=Path("Web-01_20260101.log"), size=1, modified=0.0, scratch=False),
        RecordingInfo(path=Path("db-02.log"), size=1, modified=0.0, scratch=True),
    ]
    assert filter_recordings(items, "") == items
    assert filter_recordings(items, "  ") == items
    assert [i.name for i in filter_recordings(items, "web")] == ["Web-01_20260101.log"]
    assert [i.name for i in filter_recordings(items, "DB-02")] == ["db-02.log"]
    assert filter_recordings(items, "nothing matches") == []


def test_recording_dirs_defaults(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    kept, scratch = recording_dirs(None)
    assert kept.name == "logs"
    assert scratch.name == "session-logs"
    assert kept.parent == scratch.parent == tmp_path / "state" / "pac-manager"


def test_recording_dirs_prefers_the_configured_folder(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    configured = tmp_path / "my logs"
    store.config.settings.logging.directory = str(configured)

    kept, scratch = recording_dirs(store)
    assert kept == configured
    assert scratch != kept


def test_recording_dirs_ignores_an_empty_setting(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    store.config.settings.logging.directory = None
    kept, _scratch = recording_dirs(store)
    assert kept.name == "logs"


class _StubManager:
    def __init__(self, log_paths: list[str | None]) -> None:
        self._paths = log_paths

    def get_all_sessions(self) -> list[Any]:
        return [type("R", (), {"log_path": path})() for path in self._paths]


def test_active_recording_paths() -> None:
    manager = _StubManager(["/a.log", None, "/b.log"])
    assert active_recording_paths(manager) == {"/a.log", "/b.log"}  # type: ignore[arg-type]
    assert active_recording_paths(None) == set()


def test_recording_info_helpers(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "web-01.log"
    info = RecordingInfo(path=path, size=7, modified=1.0, scratch=True)
    assert info.name == "web-01.log"
    assert info.folder == tmp_path / "logs"
    assert info.active is False
