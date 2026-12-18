"""Master-password encrypted secret store (plan §6.1 backend + user decision).

Decision (2026-12-16): the user asked for passwords to persist "encrypted in
config" by default, unlocked with a **master password** (the model the original
Ásbrú/PAC Manager used). This store keeps every secret in a single
``secrets.enc`` file beside the config, encrypted as one AES-256-GCM blob. The
master password is stretched with PBKDF2-HMAC-SHA256 (random salt, high cost)
and verified against a known token, so a wrong password is detected without
decrypting the payload.

``cryptography`` is a declared runtime dependency (plan §2.5, expanded by D6
from "legacy Blowfish migration only" to also cover this live encrypted store).
It is still imported lazily; if a stripped environment lacks it anyway,
:meth:`available` returns False and SecretService degrades to another backend
with a warning, exactly like libsecret/KeePass.

Security properties:
- Secrets never touch disk in plaintext (the whole dict is one GCM ciphertext).
- File is written atomically (tmp + ``os.replace``) with mode ``0600``.
- The derived key lives only in memory while unlocked; :meth:`lock` drops it.
- GCM authentication detects both a wrong password and any tampering.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from pac_manager.core.errors import SecretError
from pac_manager.secrets.base import SecretStore

log = logging.getLogger(__name__)

_VERSION = 1
_KDF_NAME = "pbkdf2-hmac-sha256"
_DEFAULT_ITERATIONS = 600_000  # OWASP-recommended floor for PBKDF2-SHA256
_SALT_BYTES = 16
_NONCE_BYTES = 12  # AES-GCM standard nonce size
_KEY_BYTES = 32  # AES-256
_CHECK_TOKEN = b"pac-manager-secret-store-v1"


class SecretStoreLocked(SecretError):
    """Raised when the store is used before being unlocked with the master password."""


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def cryptography_available() -> bool:
    """True if the ``cryptography`` runtime dependency is importable."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401

        return True
    except Exception:
        return False


class EncryptedConfigStore(SecretStore):
    """A :class:`SecretStore` whose contents are one master-password-encrypted blob."""

    name = "encrypted"

    def __init__(self, path: Path | str, *, iterations: int = _DEFAULT_ITERATIONS) -> None:
        self._path = Path(path)
        self._default_iterations = iterations
        self._key: bytes | None = None
        self._data: dict[str, str] | None = None
        self._salt: bytes | None = None
        self._iterations: int | None = None

    # -- backend availability / state ----------------------------------

    def available(self) -> bool:
        return cryptography_available()

    def is_initialized(self) -> bool:
        """True once a master password has been set (the file exists)."""
        return self._path.exists()

    def is_unlocked(self) -> bool:
        return self._key is not None and self._data is not None

    def lock(self) -> None:
        """Drop the in-memory key and plaintext (re-lock the store)."""
        self._key = None
        self._data = None

    # -- crypto primitives ----------------------------------------------

    def _derive_key(self, password: str, salt: bytes, iterations: int) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(), length=_KEY_BYTES, salt=salt, iterations=iterations
        )
        return kdf.derive(password.encode("utf-8"))

    def _encrypt(self, plaintext: bytes) -> tuple[bytes, bytes]:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        assert self._key is not None
        nonce = os.urandom(_NONCE_BYTES)
        return nonce, AESGCM(self._key).encrypt(nonce, plaintext, None)

    def _decrypt(self, nonce: bytes, ciphertext: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        assert self._key is not None
        return AESGCM(self._key).decrypt(nonce, ciphertext, None)

    # -- master-password lifecycle --------------------------------------

    def setup(self, password: str) -> None:
        """First run: create the encrypted file (empty secret set) and unlock it.

        Raises :class:`SecretError` if the store already exists or the password
        is empty. Use :meth:`change_password` to rotate the master password.
        """
        if not self.available():
            raise SecretError("cryptography extra is not installed; cannot create the store")
        if self.is_initialized():
            raise SecretError("encrypted secret store already exists; use change_password()")
        self._require_master_password(password)
        self._salt = os.urandom(_SALT_BYTES)
        self._iterations = self._default_iterations
        self._key = self._derive_key(password, self._salt, self._iterations)
        self._data = {}
        self._write_file()
        log.info("Initialized encrypted secret store at %s", self._path)

    def unlock(self, password: str) -> bool:
        """Unlock with the master password. True on success, False if wrong.

        Raises :class:`SecretError` if the file is missing/corrupt (a distinct
        problem from a wrong password, which returns False).
        """
        if not self.available():
            raise SecretError("cryptography extra is not installed")
        if not self.is_initialized():
            raise SecretError("encrypted secret store does not exist; call setup() first")
        try:
            blob: dict[str, Any] = json.loads(self._path.read_text(encoding="utf-8"))
            salt = _b64d(blob["kdf"]["salt"])
            iterations = int(blob["kdf"]["iterations"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise SecretError(f"encrypted secret store is corrupt: {e}") from e

        from cryptography.exceptions import InvalidTag

        try:
            key = self._derive_key(password, salt, iterations)
            self._key = key
            token = self._decrypt(_b64d(blob["check"]["nonce"]), _b64d(blob["check"]["ct"]))
            if token != _CHECK_TOKEN:
                raise InvalidTag
            plaintext = self._decrypt(_b64d(blob["data"]["nonce"]), _b64d(blob["data"]["ct"]))
            data = json.loads(plaintext.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("secret payload is not an object")
        except InvalidTag:
            self.lock()  # wrong password (GCM auth failure) — stay locked
            return False
        except Exception as e:
            self.lock()
            raise SecretError(f"failed to decrypt secret store: {e}") from e

        self._salt = salt
        self._iterations = iterations
        self._data = data
        log.debug("Unlocked encrypted secret store (%d secrets)", len(data))
        return True

    def change_password(self, old_password: str, new_password: str) -> None:
        """Re-encrypt under a new master password (requires the old one)."""
        if not self.unlock(old_password):
            raise SecretError("current master password is incorrect")
        self._require_master_password(new_password)
        self._salt = os.urandom(_SALT_BYTES)
        self._iterations = self._default_iterations
        self._key = self._derive_key(new_password, self._salt, self._iterations)
        self._write_file()
        log.info("Changed encrypted secret store master password")

    @staticmethod
    def _require_master_password(password: str) -> None:
        if not password:
            raise SecretError("master password must not be empty")

    # -- persistence -----------------------------------------------------

    def _write_file(self) -> None:
        assert self._key is not None and self._data is not None and self._salt is not None
        check_nonce, check_ct = self._encrypt(_CHECK_TOKEN)
        data_pt = json.dumps(self._data, sort_keys=True).encode("utf-8")
        data_nonce, data_ct = self._encrypt(data_pt)
        blob = {
            "v": _VERSION,
            "kdf": {
                "name": _KDF_NAME,
                "iterations": self._iterations,
                "salt": _b64e(self._salt),
            },
            "check": {"nonce": _b64e(check_nonce), "ct": _b64e(check_ct)},
            "data": {"nonce": _b64e(data_nonce), "ct": _b64e(data_ct)},
        }
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self._path.with_name(self._path.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(blob, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self._path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    # -- SecretStore protocol --------------------------------------------

    def _require_unlocked(self) -> dict[str, str]:
        if self._data is None or self._key is None:
            raise SecretStoreLocked(
                "secret store is locked; unlock it with the master password first"
            )
        return self._data

    def get(self, key: str) -> str | None:
        return self._require_unlocked().get(key)

    def set(self, key: str, value: str) -> None:
        data = self._require_unlocked()
        data[key] = value
        self._write_file()

    def delete(self, key: str) -> bool:
        data = self._require_unlocked()
        if key in data:
            del data[key]
            self._write_file()
            return True
        return False

    def list(self, prefix: str) -> list[str]:
        return [k for k in self._require_unlocked() if k.startswith(prefix)]

    def __repr__(self) -> str:
        state = "unlocked" if self.is_unlocked() else "locked"
        count = len(self._data) if self._data is not None else 0
        return f"EncryptedConfigStore(path={self._path!r}, {state}, secrets={count})"


_STORE_REGISTRY: dict[Path, EncryptedConfigStore] = {}


def get_encrypted_store(
    path: Path | str, *, iterations: int = _DEFAULT_ITERATIONS
) -> EncryptedConfigStore:
    """Return the *shared* :class:`EncryptedConfigStore` for ``path``.

    One instance per path so the unlock state is consistent everywhere the
    store is used — the connection resolver, the :class:`SecretService` cache,
    and the editor all see the same locked/unlocked state. Without this each
    caller would hold its own locked copy and unlocking one would not unlock
    the others.
    """
    key = Path(path)
    store = _STORE_REGISTRY.get(key)
    if store is None:
        store = EncryptedConfigStore(key, iterations=iterations)
        _STORE_REGISTRY[key] = store
    return store


def reset_encrypted_stores() -> None:
    """Drop the per-path registry (testing only)."""
    _STORE_REGISTRY.clear()


__all__ = [
    "EncryptedConfigStore",
    "SecretStoreLocked",
    "cryptography_available",
    "get_encrypted_store",
    "reset_encrypted_stores",
]
