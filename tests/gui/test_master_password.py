"""Tests for the master-password dialog and its ensure/unlock helpers.

The dialog is asynchronous, so the helpers are tested two ways: the synchronous
paths (nothing to prompt) call ``on_ready`` directly, and the prompt paths are
exercised by mocking ``present_dialog`` to simulate the user typing + clicking.
The crypto itself is covered in tests/unit/test_encrypted_store.py.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import SecretBackend  # noqa: E402
from pac_manager.secrets.encrypted_store import (  # noqa: E402
    EncryptedConfigStore,
    cryptography_available,
    reset_encrypted_stores,
)
from pac_manager.ui import master_password as mp  # noqa: E402

pytestmark = [
    pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    ),
    pytest.mark.skipif(not cryptography_available(), reason="cryptography extra not installed"),
]

PW = "master-password-test"
ITER = 1000


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


@pytest.fixture(autouse=True)
def _reset_stores():
    reset_encrypted_stores()
    yield
    reset_encrypted_stores()


def _locked_store(tmp_path: Path) -> EncryptedConfigStore:
    store = EncryptedConfigStore(tmp_path / "secrets.enc", iterations=ITER)
    store.setup(PW)
    store.lock()
    return store


# -- store selection -------------------------------------------------------


def test_get_encrypted_store_for_only_when_backend_encrypted(tmp_path: Path) -> None:
    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.AUTO
    assert mp.get_encrypted_store_for(cfg) is None  # non-encrypted backend -> None
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    store = mp.get_encrypted_store_for(cfg)
    assert isinstance(store, EncryptedConfigStore)
    assert mp.get_encrypted_store_for(None) is None


def test_get_active_password_store_resolves_the_configured_backend(tmp_path: Path) -> None:
    """The editor/startup store resolver follows the configured backend."""
    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    # encrypted -> the shared encrypted store beside the config
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    assert isinstance(mp.get_active_password_store(cfg), EncryptedConfigStore)
    # non-persistent backends have nothing to save to
    cfg.config.settings.secrets.backend = SecretBackend.NONE
    assert mp.get_active_password_store(cfg) is None
    assert mp.get_active_password_store(None) is None


# -- synchronous helper paths (no prompt) ----------------------------------


def test_ensure_unlocked_no_prompts_when_nothing_to_unlock(
    adw_initialized: None, tmp_path: Path
) -> None:
    results: list[bool] = []
    mp.ensure_unlocked(None, None, results.append)
    assert results == [True]

    uninitialized = EncryptedConfigStore(tmp_path / "s.enc", iterations=ITER)
    mp.ensure_unlocked(None, uninitialized, results.append)
    assert results == [True, True]

    unlocked = EncryptedConfigStore(tmp_path / "s2.enc", iterations=ITER)
    unlocked.setup(PW)  # left unlocked
    mp.ensure_unlocked(None, unlocked, results.append)
    assert results == [True, True, True]


def test_ensure_for_save_paths(adw_initialized: None, tmp_path: Path) -> None:
    results: list[bool] = []
    mp.ensure_for_save(None, None, results.append)
    assert results == [False]

    unlocked = EncryptedConfigStore(tmp_path / "s.enc", iterations=ITER)
    unlocked.setup(PW)
    mp.ensure_for_save(None, unlocked, results.append)
    assert results == [False, True]


# -- asynchronous prompt paths (mocked dialog) -----------------------------


def test_ensure_unlocked_prompts_and_unlocks(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _locked_store(tmp_path)
    assert not store.is_unlocked()

    def fake_present(dialog, parent=None):  # type: ignore[no-untyped-def]
        dialog._password.set_text(PW)
        dialog._on_ok()

    monkeypatch.setattr(mp, "present_dialog", fake_present)
    results: list[bool] = []
    mp.ensure_unlocked(None, store, results.append)
    assert results == [True]
    assert store.is_unlocked()


def test_ensure_unlocked_wrong_password_shows_error_and_stays_locked(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wrong master password keeps the dialog open with an inline error.

    Regression: the wrong password used to resolve the dialog silently and
    abort the caller with no feedback — the user saw the editor stay open
    with a greyed Save button and no explanation.
    """
    store = _locked_store(tmp_path)
    dialogs: list = []

    def fake_present(dialog, parent=None):  # type: ignore[no-untyped-def]
        dialogs.append(dialog)
        # First attempt: wrong password -> inline error, dialog stays open.
        dialog._password.set_text("wrong-password")
        dialog._on_ok()
        assert dialog._resolved is False
        assert dialog._error.get_visible()
        assert not store.is_unlocked()
        # Retry with the correct password.
        dialog._password.set_text(PW)
        dialog._on_ok()

    monkeypatch.setattr(mp, "present_dialog", fake_present)
    results: list[bool] = []
    mp.ensure_unlocked(None, store, results.append)
    assert results == [True]
    assert store.is_unlocked()


def test_ensure_for_save_sets_up_first_use(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = EncryptedConfigStore(tmp_path / "s.enc", iterations=ITER)
    assert not store.is_initialized()

    def fake_present(dialog, parent=None):  # type: ignore[no-untyped-def]
        dialog._password.set_text(PW)
        dialog._confirm.set_text(PW)
        dialog._on_ok()

    monkeypatch.setattr(mp, "present_dialog", fake_present)
    results: list[bool] = []
    mp.ensure_for_save(None, store, results.append)
    assert results == [True]
    assert store.is_initialized()
    assert store.is_unlocked()


def test_setup_dialog_rejects_mismatch(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = EncryptedConfigStore(tmp_path / "s.enc", iterations=ITER)

    def fake_present(dialog, parent=None):  # type: ignore[no-untyped-def]
        dialog._password.set_text(PW)
        dialog._confirm.set_text("different")
        dialog._on_ok()  # mismatch -> stays open, on_result not called

    monkeypatch.setattr(mp, "present_dialog", fake_present)
    results: list[bool] = []
    mp.ensure_for_save(None, store, results.append)
    assert results == []  # not resolved
    assert not store.is_initialized()


# -- dialog construction smoke --------------------------------------------


def test_dialog_constructs_in_both_modes(adw_initialized: None) -> None:
    d1 = mp.MasterPasswordDialog(setup=False, on_result=lambda pw: None)
    assert d1 is not None
    d2 = mp.MasterPasswordDialog(setup=True, on_result=lambda pw: None)
    assert d2._confirm is not None
