"""The connection editor persists an SSH password to the encrypted store.

Regression for the desktop report "the password I enter is not saved": the
editor had no SSH password field, and its ``secret_service`` was never passed
by ``show_connection_editor`` (so the RDP/VNC ``set`` was dead code). The SSH
password now goes to the encrypted store via ``_save_password``, which the
master-password step in ``_on_save`` unlocks first.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    AuthSettings,
    Connection,
    ConnectionType,
    SecretBackend,
)
from pac_manager.secrets.encrypted_store import (  # noqa: E402
    cryptography_available,
    get_encrypted_store,
    reset_encrypted_stores,
)

pytestmark = [
    pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    ),
    pytest.mark.skipif(not cryptography_available(), reason="cryptography extra not installed"),
]


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


@pytest.fixture(autouse=True)
def _reset_stores():
    reset_encrypted_stores()
    yield
    reset_encrypted_stores()


def test_editor_saves_ssh_password_to_encrypted_store(
    adw_initialized: None, tmp_path: Path
) -> None:
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="ssh-conn", type=ConnectionType.SSH, host="localhost")
    cfg.add_connection(conn)

    # Pre-create the encrypted store (low KDF cost for speed) and unlock it.
    sec = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
    sec.setup("master-pw")

    parent = Gtk.Window()
    editor = ConnectionEditor(parent, cfg, connection=conn)
    types = list(ConnectionType)
    editor._type_combo.set_selected(types.index(ConnectionType.SSH))
    editor._ssh_password_entry.set_text("s3cr3t-password")

    editor._collect_form_data()

    assert sec.get(f"pac-manager/{cid}/password") == "s3cr3t-password"
    assert editor._connection.auth.password_secret is True

    parent.destroy()
    cfg.close()


def test_editor_does_not_save_empty_password(adw_initialized: None, tmp_path: Path) -> None:
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="ssh-conn", type=ConnectionType.SSH, host="localhost")
    cfg.add_connection(conn)

    sec = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
    sec.setup("master-pw")

    parent = Gtk.Window()
    editor = ConnectionEditor(parent, cfg, connection=conn)
    types = list(ConnectionType)
    editor._type_combo.set_selected(types.index(ConnectionType.SSH))
    # password field left empty

    editor._collect_form_data()

    assert sec.get(f"pac-manager/{cid}/password") is None

    parent.destroy()
    cfg.close()


def test_editor_saves_theme_as_name_not_index(adw_initialized: None, tmp_path: Path) -> None:
    """Regression: _collect_form_data stored the theme combo's raw INDEX (an
    int) instead of its name. That int failed config validation on reload and
    quarantined the whole config — a data-loss loop on every connection save.
    """
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="c", type=ConnectionType.SSH, host="h")
    cfg.add_connection(conn)

    parent = Gtk.Window()
    editor = ConnectionEditor(parent, cfg, connection=conn)
    editor._type_combo.set_selected(list(ConnectionType).index(ConnectionType.SSH))
    editor._terminal_theme_combo.set_selected(4)  # "Dracula"
    editor._collect_form_data()

    theme = editor._connection.terminal.theme
    assert theme == "Dracula", f"theme must be a name, got {theme!r}"
    assert isinstance(theme, str)

    # It must survive a config round-trip (the validation that quarantined it).
    # The editor works on a copy, so replace the stored entity with it (as the
    # main-window save callback does) before saving.
    cfg.delete(cid)
    cfg.add_connection(editor._connection)
    cfg.save()
    # Release the flock before reopening the same path (a second load while
    # this store is open raises BlockingIOError).
    cfg.close()
    reloaded = ConfigStore(tmp_path / "pac.yml")
    reloaded.load()
    assert reloaded.tree.get(cid).terminal.theme == "Dracula"
    reloaded.close()

    parent.destroy()


def test_editor_reflects_saved_theme(adw_initialized: None, tmp_path: Path) -> None:
    """Editing a connection loads its saved theme into the combo (reverse map)."""
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="c", type=ConnectionType.SSH, host="h")
    conn.terminal.theme = "Nord"
    cfg.add_connection(conn)

    parent = Gtk.Window()
    editor = ConnectionEditor(parent, cfg, connection=conn)
    idx = editor._terminal_theme_combo.get_selected()
    assert editor._terminal_theme_names[idx] == "Nord"

    parent.destroy()
    cfg.close()


def test_ssh_password_change_marks_editor_dirty(adw_initialized: None, tmp_path: Path) -> None:
    """Typing in the SSH password field counts as an edit.

    Regression: the field was not wired to _mark_dirty, so a password-only
    change left the form clean and the Save click's pre-validation greyed the
    button out while the master-password flow was pending (desktop report
    2026-12-17: greyed Save after entering the master password).
    """
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    conn = Connection(id=uuid.uuid4().hex, name="ssh-conn", type=ConnectionType.SSH, host="h")
    cfg.add_connection(conn)

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    try:
        assert not editor._dirty
        editor._ssh_password_entry.set_text("secret")
        assert editor._dirty, "password edit did not mark the form dirty"
        assert editor._save_btn.get_sensitive()
    finally:
        editor.destroy()


def test_editor_prefills_saved_password_without_dirtying(
    adw_initialized: None, tmp_path: Path
) -> None:
    """The editor shows the SAVED secret in the password row (peek icon to
    read it) without marking the form dirty (desktop request 2026-12-18)."""
    from pac_manager.secrets.encrypted_store import get_encrypted_store
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="ssh-conn", type=ConnectionType.SSH, host="localhost")
    cfg.add_connection(conn)

    sec = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
    sec.setup("master-pw")
    sec.set(f"pac-manager/{cid}/password", "the-saved-pw")

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    try:
        assert editor._ssh_password_entry.get_text() == "the-saved-pw"
        assert not editor._dirty, "prefill must not mark the form dirty"
    finally:
        editor.destroy()


@pytest.mark.parametrize(
    ("conn_type", "entry_attr"),
    [(ConnectionType.RDP, "_rdp_password_entry"), (ConnectionType.VNC, "_vnc_password_entry")],
)
def test_editor_saves_rdp_vnc_password_to_encrypted_store(
    adw_initialized: None,
    tmp_path: Path,
    conn_type: ConnectionType,
    entry_attr: str,
) -> None:
    """RDP/VNC passwords used the always-None _secret_service and were lost."""
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="remote", type=conn_type, host="localhost")
    cfg.add_connection(conn)

    sec = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
    sec.setup("master-pw")

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    try:
        getattr(editor, entry_attr).set_text("rdp-or-vnc-pw")
        editor._collect_form_data()
        assert sec.get(f"pac-manager/{cid}/password") == "rdp-or-vnc-pw"
        assert editor._connection.auth.password_secret is True
    finally:
        editor.destroy()
        cfg.close()


@pytest.mark.parametrize(
    ("conn_type", "entry_attr"),
    [(ConnectionType.RDP, "_rdp_password_entry"), (ConnectionType.VNC, "_vnc_password_entry")],
)
def test_editor_prefills_saved_rdp_vnc_password_without_dirtying(
    adw_initialized: None,
    tmp_path: Path,
    conn_type: ConnectionType,
    entry_attr: str,
) -> None:
    """Opening an RDP/VNC editor shows the stored password (and does not wipe
    it by resetting the field in the type branch)."""
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    cid = uuid.uuid4().hex
    conn = Connection(
        id=cid,
        name="remote",
        type=conn_type,
        host="localhost",
        auth=AuthSettings(password_secret=True),
    )
    cfg.add_connection(conn)

    sec = get_encrypted_store(tmp_path / "secrets.enc", iterations=1000)
    sec.setup("master-pw")
    sec.set(f"pac-manager/{cid}/password", "the-saved-pw")

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    try:
        assert getattr(editor, entry_attr).get_text() == "the-saved-pw"
        assert not editor._dirty, "prefill must not mark the form dirty"
    finally:
        editor.destroy()
        cfg.close()


def test_editor_saves_password_to_non_encrypted_active_store(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a keyring-style backend the editor saves to the *active* store.

    The save path used to be encrypted-only (``get_encrypted_store_for``), so
    for any other backend ``_save_password`` silently no-opped and the password
    was dropped. It now resolves the configured backend's store.
    """
    from pac_manager.secrets.memory_store import MemoryStore
    from pac_manager.ui import master_password
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.LIBSECRET
    cid = uuid.uuid4().hex
    conn = Connection(id=cid, name="ssh-conn", type=ConnectionType.SSH, host="localhost")
    cfg.add_connection(conn)

    active = MemoryStore()
    monkeypatch.setattr(master_password, "get_active_password_store", lambda cs: active)

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    try:
        editor._type_combo.set_selected(list(ConnectionType).index(ConnectionType.SSH))
        editor._ssh_password_entry.set_text("keyring-pw")
        editor._collect_form_data()
        assert active.get(f"pac-manager/{cid}/password") == "keyring-pw"
        assert editor._connection.auth.password_secret is True
    finally:
        editor.destroy()
        cfg.close()


def test_editor_does_not_require_master_password_for_keyring_store(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-encrypted active store never triggers the master-password gate."""
    from pac_manager.secrets.memory_store import MemoryStore
    from pac_manager.ui import master_password
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.LIBSECRET
    conn = Connection(id=uuid.uuid4().hex, name="ssh-conn", type=ConnectionType.SSH, host="h")
    cfg.add_connection(conn)

    monkeypatch.setattr(master_password, "get_active_password_store", lambda cs: MemoryStore())

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    try:
        editor._ssh_password_entry.set_text("pw")
        assert editor._needs_master_password() is False
    finally:
        editor.destroy()
        cfg.close()


def test_reveal_password_dialog_builds_without_crashing(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The "Reveal" button must actually build its dialog.

    Regression: _show_reveal_dialog passed ``cancel_response="ok"`` to
    alert_dialog, which referenced the non-existent
    ``Adw.ResponseAppearance.CANCEL`` and raised ``AttributeError`` — so
    clicking Reveal did nothing and the traceback only surfaced in the console
    (the password field's own eye/peek icon worked, which is why this slipped
    through for so long).
    """
    from pac_manager.ui.editor import connection_editor as ce_mod
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    cfg = ConfigStore(tmp_path / "pac.yml")
    cfg.load()
    cfg.config.settings.secrets.backend = SecretBackend.ENCRYPTED
    conn = Connection(
        id=uuid.uuid4().hex, name="ssh-conn", type=ConnectionType.SSH, host="localhost"
    )
    cfg.add_connection(conn)

    editor = ConnectionEditor(None, cfg, connection=conn)  # type: ignore[arg-type]
    editor.present()
    try:
        editor._type_combo.set_selected(list(ConnectionType).index(ConnectionType.SSH))
        editor._ssh_password_entry.set_text("s3cr3t")

        presented: list = []
        real_alert = ce_mod.alert_dialog

        def capture(*args, **kwargs):  # type: ignore[no-untyped-def]
            dlg = real_alert(*args, **kwargs)
            presented.append(dlg)
            return dlg

        monkeypatch.setattr(ce_mod, "alert_dialog", capture)

        # Used to raise AttributeError (the non-existent CANCEL appearance).
        editor._reveal_password(editor._ssh_password_entry, "Password")

        assert presented, "Reveal did not build a dialog"
        for dlg in presented:
            dlg.close()
    finally:
        editor.destroy()
        cfg.close()
