"""Regression tests for the MessageDialog -> AlertDialog migration.

Adw.MessageDialog and its methods are deprecated in libadwaita 1.5+; the
app now uses Adw.AlertDialog everywhere. Two failure modes this guards:

1. ``Adw.Dialog`` has ``close()``, NOT ``destroy()``. Handler bodies that
   still call ``dialog.destroy()`` raise AttributeError on the response
   path (this was already latent on every EntryDialog handler).
2. ``AlertDialog`` takes the parent at ``present(parent)``, not at
   construction — ``MessageDialog.new(parent, ...)`` with a non-``Gtk.Window``
   parent (e.g. an ``Adw.Dialog`` editor) raised TypeError.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui.dialog_utils import EntryDialog  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.AlertDialogTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.3) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def test_dialog_classes_have_close_not_destroy() -> None:
    """Adw.Dialog (and therefore AlertDialog/EntryDialog) has close(), not
    destroy() — a handler still calling destroy() would raise on response."""
    assert hasattr(Adw.AlertDialog, "close")
    assert not hasattr(Adw.AlertDialog, "destroy")
    assert issubclass(EntryDialog, Adw.AlertDialog)
    assert not hasattr(EntryDialog, "destroy")


@needs_display
def test_delete_confirmation_response_path(application: Adw.Application, tmp_path: Path) -> None:
    """The converted delete-confirmation dialog constructs, presents, and its
    response handler runs end-to-end (responding 'delete' deletes the
    connection).

    The dialog is captured by shimming the module-global ``Adw`` name the
    method reads. The handler must not call ``destroy()`` (AttributeError on
    Adw.Dialog) nor ``close()`` inside the response emission (re-entrant:
    close() re-emits response -> recursion). AlertDialog closes itself when a
    response is activated, so handlers are pure dispatch.
    """
    import uuid

    from pac_manager.core.model import Connection, ConnectionType

    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(id=uuid.uuid4().hex, name="probe", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)

    captured: list[Adw.AlertDialog] = []
    real_adw = main_window_module.Adw

    class _AlertDialogShim:
        @staticmethod
        def new(heading: str, body: str) -> Adw.AlertDialog:
            dialog = real_adw.AlertDialog.new(heading, body)
            captured.append(dialog)
            return dialog

    class _AdwShim:
        AlertDialog = _AlertDialogShim

        def __getattr__(self, name: str) -> object:
            return getattr(real_adw, name)

    main_window_module.Adw = _AdwShim()  # type: ignore[assignment]
    try:
        window._show_delete_confirmation(conn)
    finally:
        main_window_module.Adw = real_adw  # type: ignore[assignment]

    assert len(captured) == 1, "delete dialog was not constructed as an AlertDialog"
    dialog = captured[0]

    try:
        dialog.emit("response", "delete")
    except AttributeError as exc:  # destroy() regression
        pytest.fail(f"response handler raised AttributeError: {exc}")
    _pump(0.4)

    assert conn.id not in store.config.tree.entities, (
        "responding 'delete' did not delete the connection"
    )
    window.destroy()
    _pump(0.2)
