"""In-memory secret store for testing and 'ask every time' mode (plan §6.1, P8-01)."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from pac_manager.secrets.base import SecretStore

log = logging.getLogger(__name__)


class MemoryStore(SecretStore):
    """In-memory secret store.

    Used for:
    - Testing
    - 'Ask every time' mode (secrets never persisted)
    - When no keyring is available

    Secrets are stored in a simple dictionary. Optional plaintext persistence
    to disk is available ONLY under an explicit test flag (PAC_MANAGER_TEST_PERSIST_SECRETS=1).
    """

    def __init__(self, *, persist: bool = False, persist_path: str | None = None) -> None:
        self._secrets: dict[str, str] = {}
        self._persist = persist or os.environ.get("PAC_MANAGER_TEST_PERSIST_SECRETS") == "1"
        self._persist_path = persist_path or os.environ.get(
            "PAC_MANAGER_TEST_PERSIST_PATH",
            str(Path.home() / ".config" / "pac-manager" / "test_secrets.json"),
        )

        if self._persist:
            self._load()

    def _load(self) -> None:
        """Load secrets from disk (testing only)."""
        try:
            path = Path(self._persist_path)
            if path.exists():
                with path.open("r") as f:
                    self._secrets = json.load(f)
                log.debug("Loaded %d secrets from %s", len(self._secrets), self._persist_path)
        except Exception as e:
            log.warning("Failed to load secrets from %s: %s", self._persist_path, e)
            self._secrets = {}

    def _save(self) -> None:
        """Save secrets to disk (testing only)."""
        if not self._persist:
            return
        try:
            path = Path(self._persist_path)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Use os.open with custom opener to set file permissions
            fd = os.open(self._persist_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(self._secrets, f)
            except Exception:
                os.close(fd)
                raise
        except Exception as e:
            log.warning("Failed to save secrets to %s: %s", self._persist_path, e)

    name = "memory"

    def available(self) -> bool:
        return True

    def get(self, key: str) -> str | None:
        return self._secrets.get(key)

    def set(self, key: str, value: str) -> None:
        self._secrets[key] = value
        self._save()

    def delete(self, key: str) -> bool:
        if key in self._secrets:
            del self._secrets[key]
            self._save()
            return True
        return False

    def list(self, prefix: str) -> list[str]:
        return [k for k in self._secrets if k.startswith(prefix)]

    # Test helper
    def clear(self) -> None:
        """Clear all secrets (testing only)."""
        self._secrets.clear()
        self._save()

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
