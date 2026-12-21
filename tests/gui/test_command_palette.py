"""GUI tests for the command palette dialog (proposal #1).

Widget tests require a display, per plan §13.4.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pac_manager.ui.command_palette import CommandPaletteDialog, PaletteItem  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


def _items() -> list[PaletteItem]:
    return [
        PaletteItem(
            label="New Local Shell",
            kind="action",
            payload="app.new-local-shell",
            accelerator="<Primary><Shift>t",
        ),
        PaletteItem(
            label="Copy",
            kind="action",
            payload="win.copy",
            subtitle="Copy selected text",
            accelerator="<Primary><Shift>c",
        ),
        PaletteItem(label="web-server", kind="connection", payload="cid-1", subtitle="10.0.0.5"),
        PaletteItem(label="ops-cluster", kind="cluster", payload="clid-1", subtitle="Cluster · 3"),
    ]


@needs_display
def test_dialog_builds_sections_and_rows(adw_initialized: None) -> None:
    parent = Adw.ApplicationWindow()
    activated: list[PaletteItem] = []
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=activated.append)

    # One selectable row per item, grouped under three section headers.
    assert len(dialog._rows) == 4
    headers = 0
    child = dialog._list.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.ListBoxRow) and not child.get_selectable():
            headers += 1
        child = child.get_next_sibling()
    assert headers == 3

    # First row selected by default.
    assert dialog._selected == 0
    parent.destroy()
    dialog.destroy()


@needs_display
def test_dialog_filters_by_query(adw_initialized: None) -> None:
    parent = Adw.ApplicationWindow()
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=lambda _i: None)

    dialog._search.set_text("copy")
    dialog._rebuild(dialog._search.get_text())
    assert len(dialog._rows) == 1
    assert dialog._row_items[0].payload == "win.copy"

    # Subtitle matches too.
    dialog._search.set_text("10.0.0.5")
    dialog._rebuild(dialog._search.get_text())
    assert len(dialog._rows) == 1
    assert dialog._row_items[0].payload == "cid-1"

    # No match -> empty list, no crash.
    dialog._search.set_text("zzz-nothing")
    dialog._rebuild(dialog._search.get_text())
    assert dialog._rows == []
    parent.destroy()
    dialog.destroy()


@needs_display
def test_dialog_keyboard_navigation_and_activation(adw_initialized: None) -> None:
    parent = Adw.ApplicationWindow()
    activated: list[PaletteItem] = []
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=activated.append)

    # Down moves the selection.
    assert dialog._on_key_pressed(None, Gdk.KEY_Down, 0, 0) is True
    assert dialog._selected == 1
    assert dialog._on_key_pressed(None, Gdk.KEY_Up, 0, 0) is True
    assert dialog._selected == 0

    # Unhandled keys pass through to the entry.
    assert dialog._on_key_pressed(None, Gdk.KEY_a, 0, 0) is False

    # Enter activates the selected item, after closing the dialog.
    assert dialog._on_key_pressed(None, Gdk.KEY_Return, 0, 0) is True
    assert len(activated) == 1
    assert activated[0].payload == "app.new-local-shell"
    assert dialog.get_visible() is False  # destroyed/closed before the callback


@needs_display
def test_dialog_escape_closes(adw_initialized: None) -> None:
    """Escape closes the palette (the key used to fall through and do
    nothing); the window-level capture controller handles it even while the
    search entry has focus."""
    parent = Adw.ApplicationWindow()
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=lambda _i: None)
    dialog.present()
    controller = getattr(dialog, "_escape_controller", None)
    assert controller is not None
    controller.emit("key-pressed", Gdk.KEY_Escape, 0, 0)
    assert dialog.get_visible() is False
    parent.destroy()


@needs_display
def test_dialog_escape_key_handler_closes(adw_initialized: None) -> None:
    """The search entry's key handler also closes on Escape (defense in
    depth for direct handler calls / future re-wiring)."""
    parent = Adw.ApplicationWindow()
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=lambda _i: None)
    assert dialog._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is True
    assert dialog.get_visible() is False
    parent.destroy()


@needs_display
def test_dialog_closes_on_focus_out(adw_initialized: None) -> None:
    """Like a popover: losing focus dismisses the palette."""
    parent = Adw.ApplicationWindow()
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=lambda _i: None)
    dialog.present()
    dialog._was_active = True
    dialog._on_active_changed()
    assert dialog.get_visible() is False
    parent.destroy()


@needs_display
def test_dialog_row_activation_via_click_path(adw_initialized: None) -> None:
    parent = Adw.ApplicationWindow()
    activated: list[PaletteItem] = []
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=activated.append)

    # row-activated (keyboard activation on a focused row).
    dialog._on_row_activated(dialog._list, dialog._rows[2])
    assert len(activated) == 1
    assert activated[0].payload == "cid-1"


@needs_display
def test_search_key_controller_uses_capture_phase(adw_initialized: None) -> None:
    """Regression: the palette key controller MUST be CAPTURE phase.

    ``Gtk.SearchEntry``'s default handler consumes Enter (it emits
    "activate"), so a bubble-phase controller never sees the key and pressing
    Enter did not run the selected item — the user-visible bug. Capture phase
    fires before the entry's own handling, so Enter/Up/Down/Esc reach
    ``_on_key_pressed`` first. Confirmed with a real XTEST Enter press under
    Xvfb (bubble entry: only "activate" fired, controller saw nothing; capture
    entry: controller saw ENTER). The direct-call tests above exercise the
    handler; this pins the propagation phase that makes a *real* Enter arrive.
    """
    parent = Adw.ApplicationWindow()
    dialog = CommandPaletteDialog(parent=parent, items=_items(), on_activate=lambda _i: None)
    try:
        controllers = dialog._search.observe_controllers()
        key_controllers = [c for c in controllers if isinstance(c, Gtk.EventControllerKey)]
        assert key_controllers, "no key-event controller on the search entry"
        phases = {c.get_propagation_phase() for c in key_controllers}
        assert Gtk.PropagationPhase.CAPTURE in phases, (
            "the search key controller must use CAPTURE phase so a real Enter "
            f"is not swallowed by the entry; got phases {phases}"
        )
    finally:
        parent.destroy()
        dialog.destroy()
