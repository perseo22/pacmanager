"""Regression: a newly added terminal tab must request focus on the initial add.

Desktop bug (2026-12-16, round 2): opening a local shell left the terminal
unfocused — the user had to click inside before keystrokes landed. Root
cause: ``Adw.TabView`` maps a page's children *synchronously* inside
``append()``/``set_selected_page()``, so the ``map`` -> ``grab_focus`` handler
in ``_append_terminal_page`` was connected *after* the page had already been
mapped and missed the initial map. The terminal only received focus on a
later tab-switch re-map (probe-verified: focus-timing-probe.py).

This test spies on ``Gtk.Widget.grab_focus`` and asserts the new terminal is
focused during the initial add. With the old after-append connection (and no
idle fallback) the spy records nothing for the new terminal during the add.

Note: headlessly ``grab_focus`` returns False and ``has_focus()`` is False (no
window manager grants top-level focus), so the observable signal is the
*request* — that ``grab_focus`` was called on the new terminal — which is what
this test checks.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")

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
# Pumping the GTK main loop triggers a benign PyGObject deprecation on
# Python 3.14 ('asyncio.get_event_loop_policy' is deprecated, gi/events.py)
# once per iteration — an external test-harness artifact, not app code.
@pytest.mark.filterwarnings("ignore:'asyncio.*:DeprecationWarning")
def test_new_terminal_page_requests_focus_on_initial_add(
    adw_initialized: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab_view = Adw.TabView()
    tab_bar = Adw.TabBar()
    tab_bar.set_view(tab_view)
    tm = TabViewManager(tab_view=tab_view, tab_bar=tab_bar, config_store=None)

    window = Adw.ApplicationWindow()
    window.set_default_size(400, 300)
    window.set_content(tab_view)
    window.present()
    _pump(0.4)

    # Spy on grab_focus; record every widget it is called on.
    grabbed: list[Gtk.Widget] = []
    orig_grab = Gtk.Widget.grab_focus

    def spy(self: Gtk.Widget) -> bool:
        grabbed.append(self)
        return orig_grab(self)

    monkeypatch.setattr(Gtk.Widget, "grab_focus", spy)

    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None and ctrl.focused_leaf is not None
    new_terminal = ctrl.focused_leaf.terminal.get_terminal()

    # Adw.TabView maps the selected page synchronously inside
    # set_selected_page (probe-verified), so the map -> grab_focus hook —
    # connected before the append — must already have fired during
    # append_page. A few iterations also let the idle_add fallback run.
    _pump(0.2)

    assert any(g is new_terminal for g in grabbed), (
        "the new terminal never had grab_focus() called on it during the "
        f"initial add (grabbed {len(grabbed)} widget(s))"
    )

    window.destroy()
