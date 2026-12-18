"""SecretStore protocol and base exceptions (plan §6.1, P4-06/P8-01)."""

from __future__ import annotations

import logging
from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

from pac_manager.core.errors import SecretError

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pac_manager.core.model import Connection


class SecretStore(Protocol):
    """Protocol for secret storage backends.

    Keys are of the form: "pac-manager/<entity-id>/<field>"
    Examples:
        "pac-manager/abc123/password"
        "pac-manager/abc123/key_passphrase"
        "pac-manager/def456/variables/SUDO_PASS"
    """

    name: str

    @abstractmethod
    def available(self) -> bool:
        """Return True if this backend is available (e.g., libsecret daemon running)."""

    @abstractmethod
    def get(self, key: str) -> str | None:
        """Get a secret value by key. Returns None if not found."""

    @abstractmethod
    def set(self, key: str, value: str) -> None:
        """Store a secret value."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Delete a secret. Returns True if it existed."""

    @abstractmethod
    def list(self, prefix: str) -> list[str]:
        """List all keys matching the given prefix."""


class SecretResolver:
    """Resolves all secrets needed for a connection at connect time.

    This is the integration point between the domain model (which marks fields
    as secret: true) and the secret storage backends.
    """

    def __init__(self, store: SecretStore) -> None:
        self._store = store

    def resolve_connection_secrets(self, connection: Connection) -> ResolvedSecrets:
        """Resolve all secrets for a connection.

        Returns:
            ResolvedSecrets containing all secret values and a list for redaction.
        """
        from pac_manager.core.model import Connection

        if not isinstance(connection, Connection):
            raise TypeError("Expected Connection instance")

        secrets = ResolvedSecrets()

        # 1. Secret variables from connection.variables (and inherited)
        # The effective profile already has these marked with secret=True
        # We need to fetch them from the secret store
        # Note: Variable resolution happens in profiles.py, secret values
        # are fetched here based on the variable names marked as secret
        # For now, we assume the caller passes the effective variables
        # and we fetch based on the connection ID + variable name

        # 2. SSH auth secrets. A locked/unavailable store (e.g. the encrypted
        # backend before the master password is entered) must NOT break the
        # connection: fall back to interactive prompts (the ASK flow) for any
        # secret. The startup unlock is the primary path; this is the safety net.
        try:
            if connection.type.value == "ssh":
                self._resolve_ssh_secrets(connection, secrets)
            elif connection.type.value in ("rdp", "vnc"):
                self._resolve_rdp_vnc_secrets(connection, secrets)
        except SecretError as e:
            log.warning(
                "Secret store unavailable (%s); prompting instead of using saved secrets", e
            )

        return secrets

    def _resolve_ssh_secrets(self, connection: Connection, secrets: ResolvedSecrets) -> None:
        """Resolve SSH-specific secrets."""
        auth = connection.auth

        # Key passphrase
        if auth.key_passphrase_secret and auth.key_file:
            key = f"pac-manager/{connection.id}/key_passphrase"
            value = self._store.get(key)
            if value:
                secrets.key_passphrase = value
                secrets.add_for_redaction(value)

        # Password (for password/ask/keepass auth methods)
        if auth.password_secret:
            key = f"pac-manager/{connection.id}/password"
            value = self._store.get(key)
            if value:
                secrets.password = value
                secrets.add_for_redaction(value)

        # KeePass entry reference (the actual password comes from KeePass backend)
        # This is handled by the KeePass store implementation

    def _resolve_rdp_vnc_secrets(self, connection: Connection, secrets: ResolvedSecrets) -> None:
        """Resolve the stored RDP/VNC password, if any."""
        if connection.auth.password_secret:
            key = f"pac-manager/{connection.id}/password"
            value = self._store.get(key)
            if value:
                secrets.password = value
                secrets.add_for_redaction(value)


class ResolvedSecrets:
    """Container for resolved secret values and redaction list."""

    def __init__(self) -> None:
        self.password: str | None = None
        self.key_passphrase: str | None = None
        self.variables: dict[str, str] = {}
        self._redact: list[str] = []

    def add_for_redaction(self, value: str) -> None:
        """Add a secret value to the redaction list."""
        if value and value not in self._redact:
            self._redact.append(value)

    @property
    def redact_list(self) -> list[str]:
        """Get the list of secret values for redaction (longest first)."""
        return sorted(self._redact, key=len, reverse=True)


__all__ = [
    "ResolvedSecrets",
    "SecretError",
    "SecretResolver",
    "SecretStore",
]
