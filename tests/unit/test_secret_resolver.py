"""SecretResolver resolves stored RDP/VNC passwords like SSH ones."""

from __future__ import annotations

import uuid

import pytest

from pac_manager.core.errors import SecretError
from pac_manager.core.model import AuthSettings, Connection, ConnectionType
from pac_manager.secrets import ResolvedSecrets, SecretResolver
from pac_manager.secrets.memory_store import MemoryStore

CONN_ID = uuid.uuid4().hex


@pytest.mark.parametrize("conn_type", [ConnectionType.RDP, ConnectionType.VNC])
def test_resolver_returns_stored_rdp_vnc_password(conn_type: ConnectionType) -> None:
    store = MemoryStore()
    conn = Connection(
        id=CONN_ID,
        name="remote",
        type=conn_type,
        host="example.test",
        auth=AuthSettings(password_secret=True),
    )
    store.set(f"pac-manager/{conn.id}/password", "remote-secret")

    resolved = SecretResolver(store).resolve_connection_secrets(conn)

    assert resolved.password == "remote-secret"
    assert "remote-secret" in resolved.redact_list


def test_resolver_ignores_password_without_password_secret_flag() -> None:
    store = MemoryStore()
    conn = Connection(
        id=CONN_ID,
        name="remote",
        type=ConnectionType.RDP,
        host="h",
        auth=AuthSettings(password_secret=False),
    )
    store.set(f"pac-manager/{conn.id}/password", "stale")

    resolved = SecretResolver(store).resolve_connection_secrets(conn)

    assert resolved.password is None


class _LockedStore(MemoryStore):
    def get(self, key: str) -> str | None:
        raise SecretError("locked")


@pytest.mark.parametrize("conn_type", [ConnectionType.SSH, ConnectionType.RDP, ConnectionType.VNC])
def test_resolver_locked_store_falls_back_to_prompts(conn_type: ConnectionType) -> None:
    conn = Connection(
        id=CONN_ID,
        name="remote",
        type=conn_type,
        host="h",
        auth=AuthSettings(password_secret=True),
    )

    resolved = SecretResolver(_LockedStore()).resolve_connection_secrets(conn)

    assert isinstance(resolved, ResolvedSecrets)
    assert resolved.password is None
