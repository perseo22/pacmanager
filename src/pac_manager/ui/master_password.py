"""Master-password prompt for the encrypted secret store.

The encrypted backend (``secrets/encrypted_store.py``) keeps secrets in one
master-password-encrypted file. This module provides the dialog and the small
helpers that decide *when* to prompt:

* **unlock at startup** — when the store file exists and is locked
  (:func:`startup_unlock`);
* **create/unlock on first save** — when saving a password, set up the store on
  first use or unlock it if locked (:func:`ensure_for_save`);
* **unlock before a connection needs a stored secret**
  (:func:`ensure_unlocked`).

The dialog is asynchronous (the user types, then clicks), so the helpers take an
``on_ready(success: bool)`` callback rather than returning a bool. They call it
synchronously when no prompt is needed (store absent / already unlocked), which
keeps the common path simple for callers.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.core.model import SecretBackend  # noqa: E402
from pac_manager.secrets.encrypted_store import (  # noqa: E402
    EncryptedConfigStore,
    cryptography_available,
    get_encrypted_store,
)
from pac_manager.ui.dialog_utils import configure_dialog, present_dialog  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.secrets.base import SecretStore

log = logging.getLogger(__name__)

OnReady = Callable[[bool], None]


class MasterPasswordDialog(Adw.Dialog):  # type: ignore[misc]
    """Prompt for the master password.

    ``setup=True`` asks for a new password plus confirmation (first run);
    ``setup=False`` asks only for the existing password (unlock). The entered
    password is handed to ``on_result`` (or ``None`` if cancelled); the dialog
    validates and never stores anything itself.
    """

    def __init__(
        self,
        *,
        setup: bool,
        on_result: Callable[[str | None], None],
        verify: Callable[[str], bool] | None = None,
    ) -> None:
        super().__init__()
        self._setup = setup
        self._on_result = on_result
        # Optional password check (e.g. store.unlock): a wrong password keeps
        # the dialog open with an inline error instead of closing silently
        # and leaving the caller's flow aborted with no explanation.
        self._verify = verify
        self._resolved = False
        configure_dialog(self, 380, 0)
        self.set_title(_("Set Master Password") if setup else _("Master Password"))
        self._build_content()

    def _build_content(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)

        desc = Gtk.Label(
            label=_(
                "Set a master password to encrypt your saved passwords. "
                "You will need it to unlock them."
                if self._setup
                else "Enter your master password to unlock your saved passwords."
            )
        )
        desc.set_wrap(True)
        desc.set_xalign(0.0)
        box.append(desc)

        self._password = Gtk.PasswordEntry()
        self._password.set_hexpand(True)
        if hasattr(self._password, "set_show_peek_icon"):
            self._password.set_show_peek_icon(True)
        self._password.connect("activate", lambda *_: self._on_ok())
        box.append(self._password)

        self._confirm: Gtk.PasswordEntry | None = None
        if self._setup:
            self._confirm = Gtk.PasswordEntry()
            self._confirm.set_hexpand(True)
            if hasattr(self._confirm, "set_show_peek_icon"):
                self._confirm.set_show_peek_icon(True)
            self._confirm.connect("activate", lambda *_: self._on_ok())
            box.append(self._confirm)

        self._error = Gtk.Label(label="")
        self._error.add_css_class("error")
        self._error.set_wrap(True)
        self._error.set_xalign(0.0)
        self._error.set_visible(False)
        box.append(self._error)

        # Typing a correction clears the previous error immediately; otherwise
        # the stale message ("Incorrect master password.") keeps sitting under
        # the entry while the user retries.
        self._password.connect("changed", lambda *_: self._error.set_visible(False))
        if self._confirm is not None:
            self._confirm.connect("changed", lambda *_: self._error.set_visible(False))

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_spacing(6)
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda *_: self._cancel())
        ok = Gtk.Button(label=_("Set Password") if self._setup else _("Unlock"))
        ok.add_css_class("pac-primary")
        ok.connect("clicked", lambda *_: self._on_ok())
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)

        self.set_child(box)
        self.connect("closed", self._on_closed)

    def _show_error(self, message: str) -> None:
        self._error.set_text(message)
        self._error.set_visible(True)

    def _resolve(self, password: str | None) -> None:
        if not self._resolved:
            self._resolved = True
            self._on_result(password)
        self.close()

    def _on_ok(self) -> None:
        password = self._password.get_text()
        if not password:
            self._show_error(_("The master password must not be empty."))
            return
        if self._setup and self._confirm is not None and password != self._confirm.get_text():
            self._show_error(_("The passwords do not match."))
            return
        if self._verify is not None and not self._verify(password):
            self._show_error(_("Incorrect master password."))
            return
        self._resolve(password)

    def _cancel(self) -> None:
        self._resolve(None)

    def _on_closed(self, _dialog: Adw.Dialog) -> None:
        # Escape / window-close without a button click counts as cancel.
        self._resolve(None)


def get_encrypted_store_for(config_store: ConfigStore | None) -> EncryptedConfigStore | None:
    """The shared encrypted store for *config_store*, or None if not the backend.

    Only returns a store when the configured backend is ``encrypted`` *and* the
    ``cryptography`` extra is available; otherwise the encrypted backend would
    raise, so callers fall back to their existing behaviour.
    """
    if config_store is None or not cryptography_available():
        return None
    backend = config_store.config.settings.secrets.backend
    # SecretBackend is a StrEnum, so this matches the enum member or its value.
    if backend != SecretBackend.ENCRYPTED:
        return None
    return get_encrypted_store(config_store.path.parent / "secrets.enc")


def get_active_password_store(config_store: ConfigStore | None) -> SecretStore | None:
    """The store the app actually uses for the configured secret backend.

    Resolves the backend the same way :func:`~pac_manager.secrets.get_secret_store`
    does — Auto prefers the Secret Service, then KeePass, then the encrypted
    store — but returns ``None`` for the non-persistent backends (memory/none/
    ask) and uses the config store's *own* directory for the encrypted file.
    The connection editor and the startup unlock use this so they agree with
    what connect-time resolution will read, whichever backend is configured.
    """
    if config_store is None:
        return None
    backend = config_store.config.settings.secrets.backend
    name = str(getattr(backend, "value", backend) or "auto")

    def _encrypted() -> SecretStore | None:
        if not cryptography_available():
            return None
        return get_encrypted_store(config_store.path.parent / "secrets.enc")

    def _libsecret() -> SecretStore | None:
        try:
            from pac_manager.secrets.libsecret_store import LibSecretStore

            store = LibSecretStore()
            return store if store.available() else None
        except Exception:
            return None

    def _keepass() -> SecretStore | None:
        try:
            from pac_manager.secrets.keepass_store import KeepassStore

            store = KeepassStore()
            return store if store.available() else None
        except Exception:
            return None

    if name == "encrypted":
        return _encrypted()
    if name in ("memory", "none", "ask"):
        return None
    if name == "libsecret":
        return _libsecret()
    if name == "keepass":
        return _keepass()
    # auto: Secret Service, then KeePass, then the encrypted store.
    return _libsecret() or _keepass() or _encrypted()


def startup_unlock(parent: Gtk.Widget | None, store: SecretStore | None) -> None:
    """Prompt to unlock at startup when the store exists and is locked.

    Does nothing when there is no store, the active backend is not the
    encrypted one, it is not yet initialised (created on first save, per the
    user's choice), or it is already unlocked.
    """
    if not isinstance(store, EncryptedConfigStore):
        return
    if not store.is_initialized() or store.is_unlocked():
        return

    def _result(password: str | None) -> None:
        if password is None:
            log.info("Master password not entered at startup; secrets stay locked")
            return
        # verify=store.unlock already checked (and performed) the unlock; a
        # wrong password keeps the dialog open with an inline error.
        log.info("Secret store unlocked at startup")

    present_dialog(
        MasterPasswordDialog(setup=False, on_result=_result, verify=store.unlock), parent
    )


def ensure_unlocked(
    parent: Gtk.Widget | None, store: EncryptedConfigStore | None, on_ready: OnReady
) -> None:
    """Unlock *store* if needed, then call ``on_ready(success)``.

    Calls ``on_ready(True)`` immediately when there is nothing to unlock (no
    store, not initialised, or already unlocked); otherwise prompts and calls
    ``on_ready`` with the unlock result.
    """
    if store is None or not store.is_initialized() or store.is_unlocked():
        on_ready(True)
        return

    def _result(password: str | None) -> None:
        # verify=store.unlock already checked (and performed) the unlock.
        on_ready(False if password is None else store.is_unlocked())

    present_dialog(
        MasterPasswordDialog(setup=False, on_result=_result, verify=store.unlock), parent
    )


def ensure_for_save(
    parent: Gtk.Widget | None, store: EncryptedConfigStore | None, on_ready: OnReady
) -> None:
    """Make *store* ready to write a secret, then call ``on_ready(success)``.

    First use creates the master password (setup dialog); a locked store prompts
    to unlock. ``on_ready(True)`` means the store is unlocked and writable.
    """
    if store is None:
        on_ready(False)
        return
    if store.is_unlocked():
        on_ready(True)
        return
    if not store.is_initialized():

        def _setup(password: str | None) -> None:
            if password is None:
                on_ready(False)
                return
            try:
                store.setup(password)
            except Exception as e:
                log.error("Failed to create the encrypted secret store: %s", e)
                on_ready(False)
                return
            on_ready(True)

        present_dialog(MasterPasswordDialog(setup=True, on_result=_setup), parent)
        return

    def _unlock(password: str | None) -> None:
        # verify=store.unlock already checked (and performed) the unlock; a
        # wrong password keeps the dialog open with an inline error.
        on_ready(False if password is None else store.is_unlocked())

    present_dialog(
        MasterPasswordDialog(setup=False, on_result=_unlock, verify=store.unlock), parent
    )


__all__ = [
    "MasterPasswordDialog",
    "ensure_for_save",
    "ensure_unlocked",
    "get_active_password_store",
    "get_encrypted_store_for",
    "startup_unlock",
]
