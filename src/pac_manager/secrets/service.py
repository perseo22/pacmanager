"""Secret service with caching and backend selection (plan §6.1, P8-01)."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pac_manager.constants import is_flatpak
from pac_manager.secrets.base import SecretStore
from pac_manager.secrets.memory_store import AskEveryTimeStore, MemoryStore

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


@dataclass
class _CacheEntry:
    """Cache entry with timestamp."""

    value: str | None
    timestamp: float


class SecretService:
    """Secret service with backend selection, caching, and TTL.

    Implements the 'auto' backend selection policy with degrade-to-memory-with-warning.
    Provides a caching layer with TTL to avoid repeated backend calls.
    """

    _instance: SecretService | None = None
    _lock = threading.Lock()

    def __init__(
        self,
        backend_name: str = "auto",
        config_store: ConfigStore | None = None,
        *,
        ttl_seconds: float = 300.0,
    ) -> None:
        self._backend_name = backend_name
        self._config_store = config_store
        self._ttl_seconds = ttl_seconds
        self._cache: dict[str, _CacheEntry] = {}
        self._cache_lock = threading.RLock()
        self._store: SecretStore | None = None
        self._backend_name_resolved: str | None = None
        self._warning_emitted = False

    @classmethod
    def get_instance(
        cls,
        backend_name: str = "auto",
        config_store: ConfigStore | None = None,
        ttl_seconds: float = 300.0,
    ) -> SecretService:
        """Get or create the singleton instance."""
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(backend_name, config_store, ttl_seconds=ttl_seconds)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton (testing only)."""
        with cls._lock:
            if cls._instance is not None:
                cls._instance.clear()
                cls._instance = None

    @property
    def store(self) -> SecretStore:
        """Get the underlying store, initializing if needed."""
        if self._store is None:
            self._store = self._select_store()
        return self._store

    @property
    def backend_name(self) -> str:
        """Return the resolved backend name."""
        if self._backend_name_resolved is None:
            _ = self.store  # triggers initialization
        return self._backend_name_resolved or "unknown"

    def _select_store(self) -> SecretStore:
        """Select and initialize the appropriate secret store."""
        backend = self._backend_name.lower()

        # Handle explicit backends
        if backend in ("memory", "none"):
            log.info("Using memory secret store")
            self._backend_name_resolved = "memory"
            return MemoryStore()

        if backend == "ask":
            log.info("Using ask-every-time secret store")
            self._backend_name_resolved = "ask"
            return AskEveryTimeStore()

        if backend == "libsecret":
            store = self._try_libsecret()
            if store is not None and store.available():
                self._backend_name_resolved = "libsecret"
                return store
            raise ValueError("libsecret backend requested but unavailable")

        if backend == "keepass":
            store = self._try_keepass()
            if store is not None and store.available():
                self._backend_name_resolved = "keepass"
                return store
            raise ValueError("keepass backend requested but unavailable")

        if backend == "encrypted":
            from pac_manager.secrets.encrypted_store import get_encrypted_store

            if self._config_store is not None:
                store_path = self._config_store.path.parent / "secrets.enc"
            else:
                from pac_manager import constants

                store_path = constants.config_dir() / "secrets.enc"
            self._backend_name_resolved = "encrypted"
            return get_encrypted_store(store_path)

        # Auto-detect
        if backend == "auto":
            # Flatpak-specific: prefer portal for secrets
            if is_flatpak():
                # In Flatpak, prefer the portal for secrets
                # The portal is available via --talk-name=org.freedesktop.secrets
                libsecret = self._try_libsecret()
                if libsecret is not None and libsecret.available():
                    self._backend_name_resolved = "libsecret"
                    log.info("Auto-selected libsecret secret store (Flatpak portal)")
                    return libsecret

                # Fallback to KeePass if configured
                keepass = self._try_keepass()
                if keepass is not None and keepass.available():
                    self._backend_name_resolved = "keepass"
                    log.info("Auto-selected KeePass secret store (Flatpak)")
                    return keepass

                # Fall back to the encrypted store before memory so secrets
                # persist even without a keyring/portal.
                encrypted = self._try_encrypted()
                if encrypted is not None:
                    self._backend_name_resolved = "encrypted"
                    log.info("Auto-selected encrypted secret store (Flatpak)")
                    return encrypted

                # Final fallback to memory store
                self._backend_name_resolved = "memory"
                if not self._warning_emitted:
                    log.warning(
                        "No secret backend available (libsecret/KeePass/encrypted), "
                        "falling back to in-memory store. "
                        "Secrets will not persist across sessions."
                    )
                    self._warning_emitted = True
                return MemoryStore()

            # Non-Flatpak: standard auto-detection
            # Try libsecret first
            libsecret = self._try_libsecret()
            if libsecret is not None and libsecret.available():
                self._backend_name_resolved = "libsecret"
                log.info("Auto-selected libsecret secret store")
                return libsecret

            # Try KeePass
            keepass = self._try_keepass()
            if keepass is not None and keepass.available():
                self._backend_name_resolved = "keepass"
                log.info("Auto-selected KeePass secret store")
                return keepass

            # Fall back to the encrypted store before memory so a keyring-less
            # machine keeps persistent secrets instead of silently losing them.
            encrypted = self._try_encrypted()
            if encrypted is not None:
                self._backend_name_resolved = "encrypted"
                log.info("Auto-selected encrypted secret store")
                return encrypted

            # Fallback to memory
            self._backend_name_resolved = "memory"
            if not self._warning_emitted:
                log.warning(
                    "No secret backend available (libsecret/KeePass/encrypted), "
                    "falling back to in-memory store. "
                    "Secrets will not persist across sessions."
                )
                self._warning_emitted = True
            return MemoryStore()

        raise ValueError(f"unknown secret backend: {backend}")

    def _try_libsecret(self) -> SecretStore | None:
        try:
            from pac_manager.secrets.libsecret_store import LibSecretStore
        except Exception as e:
            log.debug("libsecret not available: %s", e)
            return None
        try:
            from typing import cast

            return cast(SecretStore, LibSecretStore())
        except Exception as e:
            log.debug("libsecret store creation failed: %s", e)
            return None

    def _try_keepass(self) -> SecretStore | None:
        try:
            from pac_manager.secrets.keepass_store import KeepassStore
        except Exception as e:
            log.debug("KeePass not available: %s", e)
            return None
        try:
            from typing import cast

            return cast(SecretStore, KeepassStore())
        except Exception as e:
            log.debug("KeePass store creation failed: %s", e)
            return None

    def _try_encrypted(self) -> SecretStore | None:
        """The master-password encrypted store, when the extra is present.

        Used only as an AUTO fallback (after the keyring and KeePass) so a
        keyring-less machine keeps persistent secrets instead of silently
        losing them to an in-memory store.
        """
        try:
            from pac_manager.secrets.encrypted_store import (
                cryptography_available,
                get_encrypted_store,
            )

            if not cryptography_available():
                return None
            if self._config_store is not None:
                store_path = self._config_store.path.parent / "secrets.enc"
            else:
                from pac_manager import constants

                store_path = constants.config_dir() / "secrets.enc"
            return get_encrypted_store(store_path)
        except Exception as e:
            log.debug("encrypted store not available: %s", e)
            return None

    # Cache operations

    def _cache_key(self, key: str) -> str:
        return key

    def get(self, key: str) -> str | None:
        """Get a secret, using cache if valid."""
        cache_key = self._cache_key(key)
        with self._cache_lock:
            entry = self._cache.get(cache_key)
            if entry is not None and time.time() - entry.timestamp < self._ttl_seconds:
                return entry.value

        # Cache miss or expired
        value = self.store.get(key)
        with self._cache_lock:
            self._cache[cache_key] = _CacheEntry(value=value, timestamp=time.time())
        return value

    def set(self, key: str, value: str) -> None:
        """Set a secret and update cache."""
        self.store.set(key, value)
        with self._cache_lock:
            self._cache[self._cache_key(key)] = _CacheEntry(value=value, timestamp=time.time())

    def delete(self, key: str) -> bool:
        """Delete a secret and invalidate cache."""
        result = self.store.delete(key)
        with self._cache_lock:
            self._cache.pop(self._cache_key(key), None)
        return result

    def list(self, prefix: str) -> list[str]:
        """List keys with prefix (bypasses cache)."""
        return self.store.list(prefix)

    # Cache management

    def clear_cache(self) -> None:
        """Clear the entire cache."""
        with self._cache_lock:
            self._cache.clear()
        log.debug("Secret cache cleared")

    def clear_expired(self) -> int:
        """Remove expired entries from cache. Returns count removed."""
        now = time.time()
        removed = 0
        with self._cache_lock:
            expired = [k for k, v in self._cache.items() if now - v.timestamp >= self._ttl_seconds]
            for k in expired:
                del self._cache[k]
                removed += 1
        if removed:
            log.debug("Cleared %d expired cache entries", removed)
        return removed

    def clear(self) -> None:
        """Clear both cache and underlying store (testing only)."""
        self.clear_cache()
        if isinstance(self._store, MemoryStore):
            self._store.clear()

    @property
    def cache_stats(self) -> dict[str, int | float]:
        """Return cache statistics."""
        with self._cache_lock:
            now = time.time()
            total = len(self._cache)
            expired = sum(1 for v in self._cache.values() if now - v.timestamp >= self._ttl_seconds)
            return {
                "total_entries": total,
                "expired_entries": expired,
                "valid_entries": total - expired,
                "ttl_seconds": self._ttl_seconds,
            }


def get_secret_service(
    backend_name: str = "auto",
    config_store: ConfigStore | None = None,
    ttl_seconds: float = 300.0,
) -> SecretService:
    """Get the global SecretService instance."""
    return SecretService.get_instance(backend_name, config_store, ttl_seconds=ttl_seconds)


__all__ = [
    "SecretService",
    "get_secret_service",
]
