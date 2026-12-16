"""Regression tests for VTE 0.84 API usage in the UI layer.

VTE's Python API changed between the version this codebase was first written
against and 0.84 (the "3.91" GI namespace). Two call sites still used the old
signatures and raised at runtime:

* ``TerminalWidget.get_selection()`` / ``has_selection()`` called
  ``Vte.Terminal.get_selection()``, which does not exist in 0.84 (it was split
  into ``get_has_selection()`` + ``get_text_selected(format)``). Every call
  raised ``AttributeError``.
* ``PacManagerWindow._send_macro_to_terminal()`` called
  ``Vte.Terminal.feed_child(data, -1)``; 0.84's ``feed_child`` takes a single
  argument (the ``(data, length)`` pair was collapsed), so running any macro
  raised ``TypeError: feed_child() takes exactly 2 arguments (3 given)``.

These tests pin the correct usage. They run headlessly (no display needed):
the selection check uses an empty terminal (no selection, no clipboard access)
and the macro test spies on ``feed_child`` so no child process is required.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")

import pytest  # noqa: E402
from gi.repository import Adw, Vte  # noqa: E402

from pac_manager.ui.terminal import TerminalWidget  # noqa: E402


def test_selection_api_uses_vte_084_methods() -> None:
    """get_selection()/has_selection() must not call the removed get_selection().

    On an empty terminal there is no selection, so the fixed methods return
    False / "" without touching the clipboard. The old code called the
    nonexistent ``Vte.Terminal.get_selection()`` and raised AttributeError even
    here.
    """
    Adw.init()  # widget runtime; idempotent
    tw = TerminalWidget()
    assert tw.has_selection() is False
    assert tw.get_selection() == ""


def test_get_selection_returns_text_when_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_selection() reads via get_text_selected(Vte.Format.TEXT).

    The selection/clipboard path cannot run headlessly (VTE's platform clipboard
    is null without a clipboard manager and aborts), so the VTE calls the fixed
    method makes are stubbed and the plumbing asserted instead.
    """
    Adw.init()
    tw = TerminalWidget()
    vte = tw.get_terminal()
    monkeypatch.setattr(vte, "get_has_selection", lambda: True)
    monkeypatch.setattr(vte, "get_text_selected", lambda fmt: "selected text", raising=False)
    assert tw.get_selection() == "selected text"


def test_send_macro_to_terminal_passes_single_bytes_arg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The macro path must call feed_child(bytes) — not the old (bytes, -1).

    ``_send_macro_to_terminal`` only uses ``self._show_toast`` plus the
    terminal, so it is exercised here with a minimal stand-in (no window, no
    display). ``feed_child`` is spied on so no child process is needed; the
    assertion pins a single bytes argument. The old two-argument call recorded
    ``(b"echo hi\\n", -1)`` and failed this test.
    """
    from pac_manager.ui.main_window import PacManagerWindow

    Adw.init()

    calls: list[tuple] = []
    monkeypatch.setattr(Vte.Terminal, "feed_child", lambda self, *a: calls.append(a))

    class _FakeSelf:
        def _show_toast(self, message: str) -> None:
            return None

    tw = TerminalWidget()
    PacManagerWindow._send_macro_to_terminal(_FakeSelf(), tw, "echo hi")

    assert calls == [(b"echo hi\n",)], f"expected one bytes arg, got {calls}"
