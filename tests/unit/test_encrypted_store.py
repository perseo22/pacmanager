"""Tests for the master-password encrypted secret store.

Covers: setup/unlock lifecycle, the SecretStore round-trip, persistence across
instances, wrong-password and tamper detection, locked-store errors, password
change, file permissions, and — critically — that no secret ever touches disk
in plaintext.

``cryptography`` is a declared runtime dependency (plan §2.5, D6); the module
still skips cleanly if a stripped environment lacks it. A low PBKDF2 iteration
count keeps the tests fast.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from pac_manager.core.errors import SecretError
from pac_manager.secrets.encrypted_store import (
    EncryptedConfigStore,
    SecretStoreLocked,
    cryptography_available,
)

pytestmark = pytest.mark.skipif(not cryptography_available(), reason="cryptography not installed")

PW = "correct horse battery staple"
ITER = 1000  # fast for tests; production uses 600k


def _store(tmp_path: Path) -> EncryptedConfigStore:
    return EncryptedConfigStore(tmp_path / "secrets.enc", iterations=ITER)


def test_implements_secret_store_interface() -> None:
    # EncryptedConfigStore subclasses the SecretStore protocol (see the class
    # def); Protocol classes are not @runtime_checkable, so isinstance()/
    # issubclass() against them raise. Verify the shape instead — the
    # behavioural tests below prove it works as a SecretStore.
    store = _store(Path("/tmp/unused"))
    assert store.name == "encrypted"
    assert store.available() is True
    for method in ("get", "set", "delete", "list"):
        assert callable(getattr(store, method, None)), f"missing {method}"


def test_setup_creates_file_with_owner_only_permissions(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.is_initialized() is False
    store.setup(PW)
    assert store.is_initialized() is True
    assert store.is_unlocked() is True
    mode = stat.S_IMODE((tmp_path / "secrets.enc").stat().st_mode)
    assert mode == 0o600, f"secrets file must be 0600, got {oct(mode)}"


def test_set_get_delete_list_roundtrip(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    store.set("pac-manager/abc/password", "s3cr3t")
    store.set("pac-manager/abc/key_passphrase", "phrase")
    store.set("pac-manager/def/password", "other")

    assert store.get("pac-manager/abc/password") == "s3cr3t"
    assert store.get("pac-manager/abc/missing") is None
    assert sorted(store.list("pac-manager/abc/")) == [
        "pac-manager/abc/key_passphrase",
        "pac-manager/abc/password",
    ]
    assert store.delete("pac-manager/abc/key_passphrase") is True
    assert store.delete("pac-manager/abc/key_passphrase") is False
    assert store.get("pac-manager/abc/key_passphrase") is None


def test_persists_across_instances(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    store.set("pac-manager/x/password", "persisted-value")

    reopened = _store(tmp_path)
    assert reopened.is_initialized() is True
    assert reopened.is_unlocked() is False
    assert reopened.unlock(PW) is True
    assert reopened.get("pac-manager/x/password") == "persisted-value"


def test_wrong_password_returns_false_and_stays_locked(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    store.set("pac-manager/x/password", "v")

    other = _store(tmp_path)
    assert other.unlock("totally-wrong") is False
    assert other.is_unlocked() is False


def test_locked_store_raises_on_access(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    store.lock()
    assert store.is_unlocked() is False
    with pytest.raises(SecretStoreLocked):
        store.get("pac-manager/x/password")
    with pytest.raises(SecretStoreLocked):
        store.set("pac-manager/x/password", "v")
    with pytest.raises(SecretStoreLocked):
        store.delete("pac-manager/x/password")
    with pytest.raises(SecretStoreLocked):
        store.list("pac-manager/")


def test_tampered_ciphertext_is_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    store.set("pac-manager/x/password", "v")

    import base64

    path = tmp_path / "secrets.enc"
    blob = json.loads(path.read_text())
    # Flip a byte in the encrypted payload (base64-decode -> mutate -> re-encode).
    ct = bytearray(base64.b64decode(blob["data"]["ct"]))
    ct[0] ^= 0xFF
    blob["data"]["ct"] = base64.b64encode(bytes(ct)).decode("ascii")
    path.write_text(json.dumps(blob))

    other = _store(tmp_path)
    assert other.unlock(PW) is False
    assert other.is_unlocked() is False


def test_change_password(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    store.set("pac-manager/x/password", "v")

    new_pw = "a-new-master-password"
    store.change_password(PW, new_pw)

    reopened = _store(tmp_path)
    assert reopened.unlock(PW) is False  # old password no longer works
    assert reopened.unlock(new_pw) is True
    assert reopened.get("pac-manager/x/password") == "v"


def test_setup_twice_raises(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    with pytest.raises(SecretError):
        _store(tmp_path).setup(PW)


def test_empty_master_password_rejected(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(SecretError):
        store.setup("")


def test_no_plaintext_secret_on_disk(tmp_path: Path) -> None:
    """The whole point: secrets must never be readable in the file."""
    store = _store(tmp_path)
    store.setup(PW)
    marker = "SUP3R-S3CR3T-VALUE-9x2"
    store.set("pac-manager/x/password", marker)
    store.set("pac-manager/y/password", PW)  # even the master password must not leak
    raw = (tmp_path / "secrets.enc").read_bytes()
    assert marker.encode() not in raw
    assert PW.encode() not in raw
    # And the file is not even valid JSON plaintext of the secrets.
    assert b"s3cr3t" not in raw.lower()


def test_corrupt_file_raises_secret_error(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.setup(PW)
    (tmp_path / "secrets.enc").write_text("this is not json{{{")
    other = _store(tmp_path)
    with pytest.raises(SecretError):
        other.unlock(PW)


# -- backend registration (factory / service / enum) ----------------------


def test_secret_backend_enum_has_encrypted() -> None:
    from pac_manager.core.model import SecretBackend

    assert SecretBackend.ENCRYPTED.value == "encrypted"


def test_factory_returns_shared_encrypted_store(tmp_path: Path) -> None:
    from pac_manager.secrets import get_secret_store
    from pac_manager.secrets.encrypted_store import reset_encrypted_stores

    reset_encrypted_stores()
    path = tmp_path / "secrets.enc"
    store = get_secret_store("encrypted", path=path)
    assert isinstance(store, EncryptedConfigStore)
    # Same path -> the *same* shared instance (one unlock state everywhere).
    assert get_secret_store("encrypted", path=path) is store
    reset_encrypted_stores()


def test_service_selects_encrypted_store(tmp_path: Path) -> None:
    from pac_manager.core.config import ConfigStore
    from pac_manager.secrets.encrypted_store import (
        EncryptedConfigStore,
        get_encrypted_store,
        reset_encrypted_stores,
    )
    from pac_manager.secrets.service import SecretService

    reset_encrypted_stores()
    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    svc = SecretService(backend_name="encrypted", config_store=cfg)
    assert isinstance(svc.store, EncryptedConfigStore)
    assert svc.backend_name == "encrypted"
    # The service store is the shared per-path instance (beside the config),
    # so unlocking it anywhere unlocks it everywhere.
    assert svc.store is get_encrypted_store(tmp_path / "secrets.enc")
    reset_encrypted_stores()


def test_session_manager_uses_config_shared_encrypted_store(tmp_path: Path) -> None:
    """SessionManager must resolve Secrets against the shared store beside the
    config (not ~/.config/pac-manager/secrets.enc, which is locked/absent)."""
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import SecretBackend
    from pac_manager.secrets.encrypted_store import (
        get_encrypted_store,
        reset_encrypted_stores,
    )
    from pac_manager.sessions import SessionManager

    reset_encrypted_stores()
    try:
        cfg = ConfigStore(tmp_path / "pac.yml")
        cfg.load()
        cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
        shared = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
        shared.setup(PW)
        shared.set("pac-manager/cid/password", "stored")

        manager = SessionManager(config_store=cfg)
        assert manager._secret_store is shared
        assert manager._secret_store.get("pac-manager/cid/password") == "stored"
        cfg.close()
    finally:
        reset_encrypted_stores()


def test_blowfish_matches_published_vector() -> None:
    """The pure-Python Blowfish must match the published test vector
    (key=00*8, plaintext=00*8 -> 4EF99745 6198DD78). The broken key
    schedule made every legacy decryption garbage."""
    from pac_manager.secrets.migrate_blowfish import _Blowfish

    bf = _Blowfish(b"\x00" * 8)
    left, right = bf._encrypt_block(0, 0)
    assert (left, right) == (0x4EF99745, 0x6198DD78)


def test_decrypt_legacy_opensslv1_salted_blob() -> None:
    """Crypt::CBC pbkdf=opensslv1 blobs ("Salted__" header, 56-byte key +
    8-byte IV from the MD5 chain) decrypt to the plaintext; garbage blobs
    return None instead of junk secrets."""
    import binascii

    from pac_manager.secrets.migrate_blowfish import (
        LEGACY_OPENSSL_KEY,
        _Blowfish,
        _cbc_encrypt,
        _evp_bytes_to_key,
        decrypt_legacy,
    )

    password = "correct horse battery"
    salt = bytes.fromhex("4e61bc0000000000")
    key, iv = _evp_bytes_to_key(LEGACY_OPENSSL_KEY.encode(), salt, 56, 8)
    ciphertext = _cbc_encrypt(_Blowfish(key), password.encode(), iv)
    blob = binascii.hexlify(b"Salted__" + salt + ciphertext).decode()

    assert decrypt_legacy(blob) == password

    # Wrong scheme / random bytes: None, never garbage.
    junk = binascii.hexlify(b"Salted__" + salt + bytes(range(16))).decode()
    assert decrypt_legacy(junk) is None
