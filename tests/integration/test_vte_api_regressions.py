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
* ``TerminalWidget.search_init()`` used ``Vte.RegexFlags.PCRE2`` /
  ``Vte.RegexFlags.CASELESS``; that enum is **gone** in 0.84, so *every*
  keystroke in the terminal search box raised
  ``AttributeError: 'gi.repository.Vte' object has no attribute 'RegexFlags'``.
  The regex is now compiled with raw PCRE2 bits: ``Vte.REGEX_FLAGS_DEFAULT``
  plus ``PCRE2_MULTILINE`` (required by ``search_set_regex``'s runtime check)
  and ``PCRE2_CASELESS`` when the search is case-insensitive.

These tests pin the correct usage. They run headlessly under Xvfb (the suite's
standard runner): the selection check uses an empty terminal (no selection, no
clipboard access), the macro test spies on ``feed_child`` so no child process
is required, and the search tests capture the compile flags / drive a presented
window rather than needing a real shell.
"""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")

import pytest  # noqa: E402
from gi.repository import Adw, GLib, Gtk, Vte  # noqa: E402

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


# -- terminal search (Vte.RegexFlags removal) --------------------------------

_PCRE2_MULTILINE = 0x400
_PCRE2_CASELESS = 0x8


def test_search_init_passes_required_vte_regex_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """search_init must compile with REGEX_FLAGS_DEFAULT | MULTILINE [| CASELESS].

    The old code referenced ``Vte.RegexFlags.PCRE2``/``.CASELESS``, an enum that
    no longer exists, so this raised AttributeError before even reaching the
    compile. We capture the flags ``new_for_search`` is called with: MULTILINE
    must always be present (search_set_regex's runtime check requires it) and
    CASELESS only for a case-insensitive search. The real constructor still
    runs, so an invalid flag combination would raise here too.
    """
    Adw.init()
    captured: dict[str, object] = {}
    real_new = Vte.Regex.new_for_search

    def fake_new(pattern, length, flags):  # type: ignore[no-untyped-def]
        captured["pattern"] = pattern
        captured["length"] = length
        captured["flags"] = flags
        return real_new(pattern, length, flags)

    monkeypatch.setattr(Vte.Regex, "new_for_search", staticmethod(fake_new))
    tw = TerminalWidget()

    tw.search_init("foo")  # default: case-insensitive literal
    flags = int(captured["flags"])  # type: ignore[arg-type]
    assert flags & _PCRE2_MULTILINE, "PCRE2_MULTILINE missing — search_set_regex will warn"
    assert flags & _PCRE2_CASELESS, "case-insensitive search must set PCRE2_CASELESS"
    assert captured["pattern"] == "foo"

    tw.search_init("foo", case_sensitive=True)
    flags = int(captured["flags"])  # type: ignore[arg-type]
    assert flags & _PCRE2_MULTILINE
    assert not flags & _PCRE2_CASELESS, "case-sensitive search must NOT set PCRE2_CASELESS"


def test_search_init_escapes_literals_and_survives_bad_input() -> None:
    """A literal search escapes metacharacters; nothing raises.

    ``"hello (world"`` as a raw regex is an unbalanced group and would fail to
    compile; escaped, it is a valid literal. An invalid *regex* pattern is
    swallowed (logged) rather than crashing the search-as-you-type handler.
    The pre-fix code raised AttributeError on every call here.
    """
    Adw.init()
    tw = TerminalWidget()

    # None of these may raise; the pre-fix code raised AttributeError on every
    # call. The literal with metacharacters is escaped (it would not compile as
    # a raw regex); an invalid *regex* pattern is swallowed and reported as no
    # match rather than crashing the search-as-you-type handler.
    tw.search_init("hello (world")  # literal, escaped — must not raise
    assert tw.search_init("hello (world", regex=True) is False  # invalid regex, swallowed
    assert tw.search_init("") is False  # empty pattern: no-op
    assert tw.search_init("(", regex=True) is False  # invalid regex, swallowed


def test_terminal_search_finds_matches_end_to_end() -> None:
    """A presented terminal actually finds text, case-insensitively by default.

    Feeds a known buffer, pumps the main loop until the parser has processed
    it, then asserts a case-insensitive search matches and a case-sensitive one
    does not (the buffer is all lowercase). This is the behavioural proof the
    flag fix works, not just that it compiles.
    """
    Adw.init()
    win = Gtk.Window()
    win.set_default_size(600, 400)
    tw = TerminalWidget()
    win.set_child(tw)
    win.present()
    try:
        tw.feed(list(b"alpha\nbeta gamma\ndelta\n"))

        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + 5.0
        found_ci = False
        while time.monotonic() < deadline:
            while ctx.pending():
                ctx.iteration(False)
            if tw.search_init("GAMMA"):  # case-insensitive: matches "gamma"
                found_ci = True
                break
            time.sleep(0.02)

        assert found_ci, "case-insensitive search never found 'gamma' within 5s"
        # Case-sensitive 'GAMMA' must not match the lowercase buffer.
        assert tw.search_init("GAMMA", case_sensitive=True) is False
    finally:
        win.destroy()
