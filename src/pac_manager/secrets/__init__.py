"""Secret storage backends and the backend selector (plan §6)."""

from __future__ import annotations

from pac_manager.secrets.base import (
    ResolvedSecrets,
    SecretError,
    SecretResolver,
    SecretStore,
)
from pac_manager.secrets.memory_store import (
    AskEveryTimeStore,
    MemoryStore,
)
from pac_manager.secrets.service import (
    SecretService,
    get_secret_service,
)

# Backend selector - chooses the appropriate store based on config
# These will be implemented in P8-02, P8-03
# from pac_manager.secrets.libsecret_store import LibSecretStore
# from pac_manager.secrets.keepass_store import KeepassStore

__all__ = [
    "AskEveryTimeStore",
    "MemoryStore",
    "ResolvedSecrets",
    "SecretError",
    "SecretResolver",
    "SecretService",
    "SecretStore",
    # "LibSecretStore",
    # "KeepassStore",
    "get_secret_service",
    "get_secret_store",
]


def _try_import_libsecret() -> type[SecretStore] | None:
    """Try to import LibSecretStore, return None if unavailable."""
    try:
        from pac_manager.secrets.libsecret_store import LibSecretStore
    except Exception:
        return None
    return LibSecretStore  # type: ignore[no-any-return]


def _try_import_keepass() -> type[SecretStore] | None:
    """Try to import KeepassStore, return None if unavailable."""
    try:
        from pac_manager.secrets.keepass_store import KeepassStore
    except Exception:
        return None
    return KeepassStore  # type: ignore[no-any-return]


def get_secret_store(backend_name: str = "auto") -> SecretStore:
    """Get a SecretStore instance by name.

    Args:
        backend_name: One of "auto", "libsecret", "keepass", "memory", "none", "ask"

    Returns:
        A SecretStore instance.

    Raises:
        ValueError: If the backend is unknown or unavailable (for non-auto).
    """
    backend_name = backend_name.lower()

    if backend_name in ("memory", "none"):
        return MemoryStore()

    if backend_name == "ask":
        return AskEveryTimeStore()

    if backend_name == "auto":
        # Try libsecret first
        libsecret_cls = _try_import_libsecret()
        if libsecret_cls is not None:
            store: SecretStore = libsecret_cls()
            if store.available():
                return store

        # Try KeePass
        keepass_cls = _try_import_keepass()
        if keepass_cls is not None:
            store = keepass_cls()
            if store.available():
                return store

        # Fallback to memory
        return MemoryStore()

    if backend_name == "libsecret":
        libsecret_cls = _try_import_libsecret()
        if libsecret_cls is None:
            raise ValueError("libsecret backend requested but unavailable: import failed")
        store = libsecret_cls()
        if not store.available():
            raise ValueError("libsecret backend requested but unavailable")
        return store

    if backend_name == "keepass":
        keepass_cls = _try_import_keepass()
        if keepass_cls is None:
            raise ValueError("keepass backend requested but unavailable: import failed")
        store = keepass_cls()
        if not store.available():
            raise ValueError("keepass backend requested but unavailable")
        return store

    if backend_name == "ask":
        return AskEveryTimeStore()

    raise ValueError(f"unknown secret backend: {backend_name}")
