"""PRIMARY-selection (middle-click paste) wiring.

Desktop report (2026-12-16, round 2): Ctrl+Shift+C/V worked but the *middle
mouse button* did not. VTE pastes ``GDK_SELECTION_PRIMARY`` on a middle-click
(``vte_terminal_paste_primary``: "The terminal will also paste the PRIMARY
selection when the user clicks with the second mouse button"), but it does
**not** populate PRIMARY from the terminal's own selection — that is left to
the application. So middle-click found an empty PRIMARY.

``TerminalWidget`` now mirrors the selection into PRIMARY on
``selection-changed``. These tests assert that wiring. ``copy_primary`` /
``get_has_selection`` are stubbed so the test is hermetic — the real platform
clipboard aborts headlessly (VTE's ``vte::platform::Clipboard`` is null
without a clipboard manager), and no test in this suite makes a real
selection.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")

from gi.repository import Adw  # noqa: E402

from pac_manager.ui.terminal import TerminalWidget  # noqa: E402


def test_selection_changed_copies_selection_to_primary(
    monkeypatch,
) -> None:
    Adw.init()
    tw = TerminalWidget()
    vte = tw.get_terminal()

    copied: list[bool] = []
    monkeypatch.setattr(vte, "get_has_selection", lambda: True)
    monkeypatch.setattr(vte, "copy_primary", lambda: copied.append(True))

    # Simulate VTE emitting selection-changed (a selection now exists).
    vte.emit("selection-changed")

    assert copied == [True], "selection-changed must copy the selection to PRIMARY"


def test_selection_changed_without_selection_does_not_copy(
    monkeypatch,
) -> None:
    Adw.init()
    tw = TerminalWidget()
    vte = tw.get_terminal()

    copied: list[bool] = []
    monkeypatch.setattr(vte, "get_has_selection", lambda: False)
    monkeypatch.setattr(vte, "copy_primary", lambda: copied.append(True))

    vte.emit("selection-changed")

    assert copied == [], "must not copy when there is no selection"
