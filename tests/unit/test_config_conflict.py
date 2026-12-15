"""P5-12: external-modification guard, save-as, and lock behaviour (core).

Covers the plan §14 P5-12 acceptance at the store level: conflict detection
without raising, forced overwrite, reload discarding in-memory changes,
Save-As switching the working file, second-instance lock rejection, and
stale temp-file cleanup.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from pac_manager.core.config import ConfigStore
from pac_manager.core.errors import ConfigConflictError, ConfigLockError
from pac_manager.core.model import Connection


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


def _materialise(store: ConfigStore) -> None:
    """Save once so the file exists and its signature is recorded."""
    store.save()


def _change_externally(path: Path) -> None:
    """Append a YAML comment so size and mtime change but the file stays valid."""
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n# external change\n", encoding="utf-8")


def test_check_conflict_false_after_load_and_save(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    assert store.check_conflict() is False
    _materialise(store)
    assert store.check_conflict() is False
    store.close()


def test_check_conflict_false_before_load(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path / "pac.yml")
    assert store.check_conflict() is False
    store.close()


def test_external_change_detected_and_save_raises(tmp_path: Path) -> None:
    path = tmp_path / "pac.yml"
    store = ConfigStore(path)
    store.load()
    _materialise(store)

    _change_externally(path)

    assert store.check_conflict() is True
    with pytest.raises(ConfigConflictError):
        store.save()
    # The failed save must not have touched the file.
    assert "# external change" in path.read_text(encoding="utf-8")
    store.close()


def test_force_overwrite_wins(tmp_path: Path) -> None:
    path = tmp_path / "pac.yml"
    store = ConfigStore(path)
    store.load()
    _materialise(store)
    _change_externally(path)
    assert store.check_conflict() is True

    store.save(force=True)

    assert store.check_conflict() is False
    assert "# external change" not in path.read_text(encoding="utf-8")
    store.close()


def test_reload_discards_in_memory_changes(tmp_path: Path) -> None:
    path = tmp_path / "pac.yml"
    store = ConfigStore(path)
    store.load()
    _materialise(store)

    # In-memory change that is never saved…
    store.add_connection(Connection(id=uid(11), name="keep-me", host="h"))
    assert store.dirty is True

    # …plus an external change on disk.
    _change_externally(path)
    assert store.check_conflict() is True

    # Reload: the in-memory change is discarded, the conflict clears.
    store.load()
    assert store.dirty is False
    assert store.check_conflict() is False
    remaining_ids = [entity.id for entity in store.config.tree.flatten()]
    assert uid(11) not in remaining_ids
    store.close()


def test_save_as_switches_working_file(tmp_path: Path) -> None:
    path1 = tmp_path / "one.yml"
    path2 = tmp_path / "two.yml"
    store = ConfigStore(path1)
    store.load()
    _materialise(store)

    store.save_as(path2)

    assert store.path == path2
    assert path2.exists()
    assert store.check_conflict() is False

    # A change to the old file no longer matters…
    _change_externally(path1)
    assert store.check_conflict() is False
    # …while a change to the new working file is detected.
    _change_externally(path2)
    assert store.check_conflict() is True

    store.close()

    # The new file is independently loadable by another store.
    other = ConfigStore(path2)
    other.load()
    assert other.check_conflict() is False
    other.close()


def test_second_instance_lock_rejected(tmp_path: Path) -> None:
    path = tmp_path / "pac.yml"
    first = ConfigStore(path)
    first.load()

    second = ConfigStore(path)
    with pytest.raises(ConfigLockError):
        second.load()
    # The first instance keeps working.
    assert first.check_conflict() is False
    first.close()


def test_stale_temp_file_removed_on_save(tmp_path: Path) -> None:
    path = tmp_path / "pac.yml"
    store = ConfigStore(path)
    store.load()
    _materialise(store)

    stale = Path(str(path) + ".tmp")
    stale.write_text("leftover from a crash", encoding="utf-8")

    store.save()

    assert not stale.exists()
    store.close()

    # The primary is still valid and loadable once the lock is released.
    check = ConfigStore(path)
    check.load()
    check.close()
