"""Secret storage backends and the backend selector (plan §6)."""

from __future__ import annotations

from pathlib import Path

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
    from typing import cast

    return cast(type[SecretStore], LibSecretStore)


def _try_import_keepass() -> type[SecretStore] | None:
    """Try to import KeepassStore, return None if unavailable."""
    try:
        from pac_manager.secrets.keepass_store import KeepassStore
    except Exception:
        return None
    from typing import cast

    return cast(type[SecretStore], KeepassStore)


def get_secret_store(backend_name: str = "auto", *, path: str | Path | None = None) -> SecretStore:
    """Get a SecretStore instance by name.

    Args:
        backend_name: One of "auto", "libsecret", "keepass", "encrypted",
            "memory", "none", "ask"
        path: For "encrypted", the secrets file location. Defaults to
            ``secrets.enc`` beside the effective config.

    Returns:
        A SecretStore instance.

    Raises:
        ValueError: If the backend is unknown or unavailable (for non-auto).
    """
    backend_name = backend_name.lower()

    if backend_name == "encrypted":
        from pac_manager.secrets.encrypted_store import get_encrypted_store

        if path is None:
            from pac_manager import constants

            path = constants.config_dir() / "secrets.enc"
        return get_encrypted_store(path)

    if backend_name in ("memory", "none"):
        return MemoryStore()

    if backend_name == "ask":
        return AskEveryTimeStore()

    if backend_name == "auto":
        # Try libsecret first
        libsecret_cls = _try_import_libsecret()
        if libsecret_cls is not None:
            try:
                store: SecretStore = libsecret_cls()
                if store.available():
                    return store
            except Exception:
                pass  # Fall through to next backend

        # Try KeePass
        keepass_cls = _try_import_keepass()
        if keepass_cls is not None:
            try:
                store = keepass_cls()
                if store.available():
                    return store
            except Exception:
                pass  # Fall through to encrypted

        # Fall back to the master-password encrypted store before memory, so a
        # keyring-less machine keeps persistent secrets instead of silently
        # losing them. Only when the `cryptography` extra is present. Honour an
        # explicitly supplied path so the store sits beside a non-standard
        # config file, exactly like the encrypted branch above.
        try:
            from pac_manager.secrets.encrypted_store import (
                cryptography_available,
                get_encrypted_store,
            )

            if cryptography_available():
                enc_path = path
                if enc_path is None:
                    from pac_manager import constants

                    enc_path = constants.config_dir() / "secrets.enc"
                return get_encrypted_store(enc_path)
        except Exception:
            pass  # Fall through to memory

        # Fallback to memory
        return MemoryStore()

    if backend_name == "libsecret":
        libsecret_cls = _try_import_libsecret()
        if libsecret_cls is None:
            raise ValueError("libsecret backend requested but unavailable: import failed")
        try:
            store = libsecret_cls()
        except Exception as e:
            raise ValueError(f"libsecret backend requested but unavailable: {e}") from e
        if not store.available():
            raise ValueError("libsecret backend requested but unavailable")
        return store

    if backend_name == "keepass":
        keepass_cls = _try_import_keepass()
        if keepass_cls is None:
            raise ValueError("keepass backend requested but unavailable: import failed")
        try:
            store = keepass_cls()
        except Exception as e:
            raise ValueError(f"keepass backend requested but unavailable: {e}") from e
        if not store.available():
            raise ValueError("keepass backend requested but unavailable")
        return store

    if backend_name == "ask":
        return AskEveryTimeStore()

    raise ValueError(f"unknown secret backend: {backend_name}")
