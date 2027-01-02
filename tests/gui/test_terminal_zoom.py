"""GUI tests for Ctrl+Wheel terminal font zoom."""

from __future__ import annotations

import os

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Vte", "3.91")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")

from gi.repository import Gdk  # noqa: E402

from pac_manager.core.model import TerminalSettings  # noqa: E402
from pac_manager.ui.terminal import TerminalWidget  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


class _FakeScrollController:
    """Minimal EventControllerScroll stub returning a fixed modifier state."""

    def __init__(self, state: Gdk.ModifierType) -> None:
        self._state = state

    def get_current_event_state(self) -> Gdk.ModifierType:
        return self._state


def _font_name(widget: TerminalWidget) -> str:
    font = widget.terminal.get_font()
    assert font is not None
    return font.to_string()


@needs_display
def test_ctrl_wheel_zooms_font_linearly_and_resets() -> None:
    widget = TerminalWidget(settings=TerminalSettings(font="Monospace 11"))
    ctrl = _FakeScrollController(Gdk.ModifierType.CONTROL_MASK)
    plain = _FakeScrollController(Gdk.ModifierType(0))

    assert _font_name(widget) == "Monospace 11"

    # Without Ctrl the wheel scrolls normally and leaves the font alone.
    assert widget._on_scroll_zoom(plain, 0.0, -1.0) is False
    assert _font_name(widget) == "Monospace 11"

    # Ctrl+wheel up zooms in one point per step (no compounding).
    assert widget._on_scroll_zoom(ctrl, 0.0, -1.0) is True
    assert _font_name(widget) == "Monospace 12"
    assert widget._on_scroll_zoom(ctrl, 0.0, -1.0) is True
    assert _font_name(widget) == "Monospace 13"

    # Ctrl+wheel down reverses the zoom linearly.
    assert widget._on_scroll_zoom(ctrl, 0.0, 1.0) is True
    assert _font_name(widget) == "Monospace 12"
    assert widget._on_scroll_zoom(ctrl, 0.0, 1.0) is True
    assert _font_name(widget) == "Monospace 11"

    # Zoom reset returns to the configured base font, even from a zoomed state.
    widget.zoom_in()
    widget.zoom_in()
    assert _font_name(widget) == "Monospace 13"
    widget.zoom_reset()
    assert _font_name(widget) == "Monospace 11"
    assert widget._settings.font == "Monospace 11"
