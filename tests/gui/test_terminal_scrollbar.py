"""GUI test for the terminal scrollback scrollbar.

VTE manages its scrollback buffer internally, so the ``Gtk.ScrolledWindow``
wrapper in ``TerminalWidget`` never overflows and its own scrollbar never
appeared ("why can't I see the vertical scrollbar for the terminal?").
``TerminalWidget`` now shares VTE's live ``get_vadjustment()`` with a real
``Gtk.Scrollbar``: the thumb follows VTE's scrolling and dragging the thumb
sets the adjustment (VTE's documented scroll-state pairing).
"""

from __future__ import annotations

import os
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Vte", "3.91")
gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk  # noqa: E402

from pac_manager.ui.terminal import TerminalWidget  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


def _pump(seconds: float = 0.3) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


@needs_display
def test_terminal_scrollbar_shares_vte_adjustment() -> None:
    """After enough content, a visible scrollbar is wired to VTE's live
    vadjustment (upper > page => scrollable), and an external value change
    (a drag) is accepted."""
    tw = TerminalWidget()
    window = Gtk.Window()
    window.set_child(tw)
    window.present()
    _pump(0.3)
    try:
        # Feed more lines than fit on screen.
        tw.feed(list(b"".join(b"line %d\r\n" % i for i in range(400))))
        _pump(0.4)

        scrollbar = tw._scrollbar
        assert scrollbar is not None, "TerminalWidget has no scrollbar"
        assert scrollbar.get_orientation() == Gtk.Orientation.VERTICAL
        assert scrollbar.get_visible()

        adjustment = scrollbar.get_adjustment()
        assert adjustment is not None
        # The scrollbar must share VTE's LIVE adjustment (not a copy): VTE
        # updates it as the buffer scrolls, which is what keeps the thumb in
        # sync with wheel/keyboard scrolling.
        assert adjustment is tw.terminal.get_vadjustment()
        assert adjustment.get_upper() > adjustment.get_page_size(), (
            "terminal is not scrollable after 400 lines"
        )

        # Simulate dragging the thumb: an external set_value must stick.
        adjustment.set_value(0)
        _pump(0.2)
        assert adjustment.get_value() == 0.0
    finally:
        window.destroy()
        _pump(0.1)
