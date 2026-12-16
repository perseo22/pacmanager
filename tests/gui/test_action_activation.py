"""GUI test: accelerator actions activate without a parameter and reach handlers.

Regression test for the desktop-reported (2026-12-16) warning + dead keys:

    Gtk-WARNING: Trying to invoke action without arguments, but action
    expects parameter with type 's'

``win.connect`` (Return), ``win.edit`` (F4), ``win.delete`` (Delete) and
``win.rename`` (F2) used to be declared with ``parameter_type="s"``.
Accelerators and target-less menu items activate with *no* parameter, and
``g_simple_action_activate`` asserts in that case — the activation was
aborted before the handler ran, so the keys/menu items did nothing.

This test spies on the four handlers, activates each action with ``None``
(exactly what the accelerator infrastructure does), and asserts the handlers
ran and GLib logged no assertion.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager.ui import main_window  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PACManagerTestActivation{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


def test_accelerator_actions_activate_without_parameter(
    application: Adw.Application, monkeypatch: pytest.MonkeyPatch
) -> None:
    pairs = (
        ("connect", "_on_connect_action"),
        ("edit", "_on_edit_action"),
        ("delete", "_on_delete_action"),
        ("rename", "_on_rename_action"),
    )

    called: list[str] = []

    def make_spy(attr: str):
        def spy(self: main_window.PacManagerWindow, action: object, param: object) -> None:
            called.append(attr)

        spy.__name__ = attr  # type: ignore[attr-defined]
        return spy

    # Patch the class *before* the window binds the handlers.
    for _action_name, attr in pairs:
        monkeypatch.setattr(main_window.PacManagerWindow, attr, make_spy(attr))

    window = main_window.PacManagerWindow(application=application)
    try:
        captured: list[tuple] = []

        def log_handler(*args: object) -> None:
            captured.append(args)

        mask = GLib.LogLevelFlags.LEVEL_CRITICAL | GLib.LogLevelFlags.LEVEL_WARNING
        handler_id = GLib.log_set_handler("GLib-GIO", mask, log_handler, None)
        try:
            for action_name, _attr in pairs:
                action = window.lookup_action(action_name)
                assert action is not None, f"win.{action_name} is not registered"
                # None parameter = what accelerators / target-less menu items do.
                action.activate(None)
        finally:
            GLib.log_remove_handler("GLib-GIO", handler_id)

        # Every handler must have run (with the buggy parameter_type the GLib
        # assertion aborted the activation and none of them would have).
        assert sorted(called) == sorted(attr for _n, attr in pairs), (
            f"handlers not reached: {called}"
        )

        # And GLib must not have complained about the missing parameter.
        complaints = [a for a in captured if "assertion" in str(a[2]) or "parameter" in str(a[2])]
        assert complaints == [], f"GLib complained: {complaints}"
    finally:
        window.destroy()
