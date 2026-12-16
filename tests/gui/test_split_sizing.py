"""Regression: a split must produce two *visible* panes, not one collapsed.

Desktop report (2026-12-16, round 2): "split doesn't work at all — no second
pane appears." Root cause: ``_build_split_widget`` set the ``Gtk.Paned``
divider at ``realize``, but ``realize`` fires before the first allocation, so
``get_allocation()`` was 0x0 and the computed position was 0 — collapsing the
start child to ~20px (effectively invisible). The divider is now positioned
once the Paned has a real allocation (``_position_paned_when_allocated``).

The test presents a real window (so widgets get allocated), splits, and
asserts the divider is not at 0 and both panes are mapped.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from pac_manager.ui.tab_view import TabViewManager  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


def _pump(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        GLib.MainContext.default().iteration(False)


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


@needs_display
# Pumping the GTK main loop triggers a benign PyGObject deprecation on Python
# 3.14 ('asyncio.get_event_loop_policy' is deprecated, gi/events.py) once per
# iteration — an external test-harness artifact, not app code.
@pytest.mark.filterwarnings("ignore:'asyncio.*:DeprecationWarning")
def test_split_yields_two_visible_panes(adw_initialized: None) -> None:
    tab_view = Adw.TabView()
    tab_bar = Adw.TabBar()
    tab_bar.set_view(tab_view)
    tm = TabViewManager(tab_view=tab_view, tab_bar=tab_bar, config_store=None)

    window = Adw.ApplicationWindow()
    window.set_default_size(800, 600)
    window.set_content(tab_view)
    window.present()
    _pump(0.4)

    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None
    assert tm.split_right() is True

    # Let the window allocate and _position_paned_when_allocated place the
    # divider (it polls on a short timeout until the Paned has a size).
    _pump(0.8)

    paned = ctrl.widget
    assert isinstance(paned, Gtk.Paned)
    # The bug: position 0 collapses the start child to ~0px.
    assert paned.get_position() > 0, "divider collapsed to 0 (a pane would be invisible)"

    leaves = ctrl.leaves
    assert len(leaves) == 2
    for leaf in leaves:
        assert leaf.terminal is not None
        # A collapsed pane is unmapped; both must be visible.
        assert leaf.terminal.get_mapped(), "a split pane is not mapped (collapsed)"

    window.destroy()
