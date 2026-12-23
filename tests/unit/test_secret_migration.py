"""Tests for secret-backend migration (secrets/migration.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pac_manager.core.errors import SecretError
from pac_manager.secrets.memory_store import MemoryStore
from pac_manager.secrets.migration import migrate_secrets


def _cryptography_available() -> bool:
    from pac_manager.secrets.encrypted_store import cryptography_available

    return cryptography_available()


def test_migrate_copies_verifies_and_leaves_source() -> None:
    source = MemoryStore()
    target = MemoryStore()
    source.set("pac-manager/a/password", "v1")
    source.set("pac-manager/b/key_passphrase", "v2")

    result = migrate_secrets(source, target)

    assert result.ok
    assert result.total == 2
    assert result.moved == 2
    assert result.errors == []
    # Copied into the target …
    assert target.get("pac-manager/a/password") == "v1"
    assert target.get("pac-manager/b/key_passphrase") == "v2"
    # … and the source is untouched (migration never deletes).
    assert source.get("pac-manager/a/password") == "v1"


def test_migrate_ignores_keys_outside_the_prefix() -> None:
    source = MemoryStore()
    target = MemoryStore()
    source.set("pac-manager/a/password", "v1")
    source.set("other-app/b/password", "ignored")

    result = migrate_secrets(source, target)

    assert result.total == 1
    assert result.moved == 1
    assert target.get("other-app/b/password") is None


def test_migrate_reports_source_errors_without_raising() -> None:
    class _LockedSource:
        name = "locked"

        def available(self) -> bool:
            return True

        def list(self, prefix: str) -> list[str]:
            return ["pac-manager/x/password"]

        def get(self, key: str) -> str | None:
            raise SecretError("the keyring is locked", code="locked")

        def set(self, key: str, value: str) -> None:  # pragma: no cover
            pass

        def delete(self, key: str) -> bool:  # pragma: no cover
            return False

    result = migrate_secrets(_LockedSource(), MemoryStore())  # type: ignore[arg-type]

    assert not result.ok
    assert result.moved == 0
    assert len(result.errors) == 1
    assert result.errors[0][0] == "pac-manager/x/password"


def test_migrate_empty_source_is_a_no_op() -> None:
    result = migrate_secrets(MemoryStore(), MemoryStore())
    assert result.ok
    assert result.total == 0
    assert result.moved == 0


@pytest.mark.skipif(not _cryptography_available(), reason="cryptography extra not installed")
def test_migrate_encrypted_to_memory(tmp_path: Path) -> None:
    """End-to-end: a real (unlocked) encrypted store migrates into memory."""
    from pac_manager.secrets.encrypted_store import (
        get_encrypted_store,
        reset_encrypted_stores,
    )

    reset_encrypted_stores()
    try:
        enc = get_encrypted_store(tmp_path / "secrets.enc")
        enc.setup("master-pw")
        enc.set("pac-manager/c1/password", "s3cr3t")
        enc.set("pac-manager/c1/key_passphrase", "keypw")

        target = MemoryStore()
        result = migrate_secrets(enc, target)

        assert result.ok
        assert result.moved == 2
        assert target.get("pac-manager/c1/password") == "s3cr3t"
        assert target.get("pac-manager/c1/key_passphrase") == "keypw"
    finally:
        reset_encrypted_stores()
