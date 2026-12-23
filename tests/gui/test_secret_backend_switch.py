"""Switching the secret backend in Preferences asks before secrets move.

Regression for the user requirement: changing the backend must trigger a
migration confirmation dialog the user has to agree to before secrets move, so
switching can never silently orphan the passwords saved under the old backend.

The dialog's three outcomes (cancel / switch-without-migrating / switch-and-
migrate) are exercised through :meth:`PreferencesWindow._handle_backend_switch_response`;
the copy itself is covered by ``tests/unit/test_secret_migration.py``.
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
from pac_manager.ui.preferences import (  # noqa: E402
    _SECRET_BACKEND_ORDER,
    PreferencesWindow,
)

pytestmark = [
    pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    ),
]


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


@pytest.fixture
def prefs(adw_initialized: None, tmp_path: Path) -> Iterator[PreferencesWindow]:
    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    cfg.save()
    window = PreferencesWindow(cfg)
    try:
        yield window
    finally:
        window.close()
        cfg.close()


def _index(backend: SecretBackend) -> int:
    return _SECRET_BACKEND_ORDER.index(backend)


def test_backend_labels_name_the_system_keyring(prefs: PreferencesWindow) -> None:
    model = prefs._secret_backend_row.get_model()
    assert model is not None
    strings = [model.get_string(i) for i in range(model.get_n_items())]
    # The Secret Service backend is presented as the desktop keyring, not the
    # internal "libsecret" name.
    assert "System keyring" in strings
    assert "libsecret" not in strings


def test_changing_backend_opens_the_confirmation_dialog(prefs: PreferencesWindow) -> None:
    seen: list[tuple[SecretBackend, SecretBackend]] = []
    prefs._confirm_backend_switch = (  # type: ignore[assignment]
        lambda row, old, new: seen.append((old, new))
    )

    # Move the combo from the configured ENCRYPTED to the keyring backend.
    prefs._secret_backend_row.set_selected(_index(SecretBackend.LIBSECRET))

    assert seen == [(SecretBackend.ENCRYPTED, SecretBackend.LIBSECRET)]
    # Nothing is applied until the user answers the dialog.
    assert prefs._config_store.config.settings.secrets.backend is SecretBackend.ENCRYPTED


def test_same_backend_selection_does_not_prompt(prefs: PreferencesWindow) -> None:
    called: list[object] = []
    prefs._confirm_backend_switch = lambda *a: called.append(a)  # type: ignore[assignment]

    # The combo already shows the configured backend; re-running the change
    # handler for that same backend must not open a dialog.
    prefs._on_secret_backend_changed(prefs._secret_backend_row, None)  # type: ignore[arg-type]

    assert called == []


def test_switch_without_migrating_applies_the_backend(prefs: PreferencesWindow) -> None:
    row = prefs._secret_backend_row
    row.set_selected(_index(SecretBackend.KEEPASS))

    prefs._handle_backend_switch_response(
        row, SecretBackend.ENCRYPTED, SecretBackend.KEEPASS, "skip"
    )

    assert prefs._config_store.config.settings.secrets.backend is SecretBackend.KEEPASS
    assert prefs._keepass_group.get_visible() is True


def test_cancel_reverts_the_combo_and_keeps_the_backend(prefs: PreferencesWindow) -> None:
    row = prefs._secret_backend_row
    row.set_selected(_index(SecretBackend.LIBSECRET))

    prefs._handle_backend_switch_response(
        row, SecretBackend.ENCRYPTED, SecretBackend.LIBSECRET, "cancel"
    )

    # The combo snaps back and the configured backend is untouched.
    assert row.get_selected() == _index(SecretBackend.ENCRYPTED)
    assert prefs._config_store.config.settings.secrets.backend is SecretBackend.ENCRYPTED


def test_migrate_choice_starts_the_migration(prefs: PreferencesWindow) -> None:
    started: list[tuple[SecretBackend, SecretBackend]] = []
    prefs._begin_backend_migration = (  # type: ignore[assignment]
        lambda row, old, new: started.append((old, new))
    )
    row = prefs._secret_backend_row
    row.set_selected(_index(SecretBackend.LIBSECRET))

    prefs._handle_backend_switch_response(
        row, SecretBackend.ENCRYPTED, SecretBackend.LIBSECRET, "migrate"
    )

    assert started == [(SecretBackend.ENCRYPTED, SecretBackend.LIBSECRET)]


def test_keepass_group_hidden_for_non_keepass_backend(prefs: PreferencesWindow) -> None:
    row = prefs._secret_backend_row
    row.set_selected(_index(SecretBackend.LIBSECRET))

    prefs._handle_backend_switch_response(
        row, SecretBackend.ENCRYPTED, SecretBackend.LIBSECRET, "skip"
    )

    assert prefs._keepass_group.get_visible() is False
