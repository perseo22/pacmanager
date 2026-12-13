"""In-memory secret store for testing and 'ask every time' mode (plan §6.1, P8-01)."""

from __future__ import annotations

from pac_manager.secrets.base import SecretStore


class MemoryStore(SecretStore):
    """In-memory secret store.

    Used for:
    - Testing
    - 'Ask every time' mode (secrets never persisted)
    - When no keyring is available

    Secrets are stored in a simple dictionary and never persisted to disk.
    """

    name = "memory"

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}

    def available(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        return self._secrets.get(key)

    def set(self, key: str, value: str) -> None:
        self._secrets[key] = value

    def delete(self, key: str) -> bool:
        if key in self._secrets:
            del self._secrets[key]
            return True
        return False

    def list(self, prefix: str) -> list[str]:
        return [k for k in self._secrets if k.startswith(prefix)]

    # Test helper
    def clear(self) -> None:
        """Clear all secrets (testing only)."""
        self._secrets.clear()

    def __len__(self) -> int:
        return len(self._secrets)

    def __contains__(self, key: str) -> bool:
        return key in self._secrets

    def __repr__(self) -> str:
        return f"MemoryStore(secrets={len(self._secrets)})"


class AskEveryTimeStore(SecretStore):
    """Secret store that always returns None (prompts user each time).

    This implements the 'secrets.store: never' behavior - no secrets are
    stored or retrieved, the user is prompted at connect time.
    """

    name = "ask_every_time"

    def available(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        # Never returns a stored secret; always prompts
        return None

    def set(self, key: str, value: str) -> None:
        # No-op: never stores
        pass

    def delete(self, key: str) -> bool:
        return False

    def list(self, prefix: str) -> list[str]:
        return []


__all__ = [
    "AskEveryTimeStore",
    "MemoryStore",
]
