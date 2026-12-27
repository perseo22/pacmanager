"""GUI tests for the regex tester dialog and its wiring (2026-12-27).

Covers:

* the tester dialog itself — live match/no-match/invalid status, the
  highlighted preview, preset selection, and the Apply round-trip;
* the "Test…" suffix buttons on the Connected-pattern and Password-prompt
  rows in Preferences and in the connection editor (the tester opens with
  the row's current pattern and applying writes it back).

Runs headlessly under ``xvfb-run``.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.ui import preferences as preferences_module  # noqa: E402
from pac_manager.ui.editor import connection_editor as connection_editor_module  # noqa: E402
from pac_manager.ui.editor.connection_editor import ConnectionEditor  # noqa: E402
from pac_manager.ui.preferences import PreferencesWindow  # noqa: E402
from pac_manager.ui.regex_tester import RegexTesterDialog, _highlight_match  # noqa: E402
from pac_manager.util.pattern_presets import prompt_presets  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.RegexTester{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _store(tmp_path: Path, conns: list[Connection]) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    for c in conns:
        store.add_connection(c)
    return store


def _conn(**overrides: Any) -> Connection:  # type: ignore[no-untyped-def]
    values: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "name": "c",
        "type": ConnectionType.SSH,
        "host": "example.com",
    }
    values.update(overrides)
    return Connection(**values)


def _buffer_text(dialog: RegexTesterDialog) -> str:
    buf = dialog._sample_buffer
    return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


@pytest.fixture
def parent_window(application: Adw.Application) -> Iterator[Gtk.Window]:
    win = Gtk.Window()
    yield win
    win.destroy()


# ---------------------------------------------------------------------------
# The tester dialog
# ---------------------------------------------------------------------------


@needs_display
def test_dialog_reports_match_with_highlighted_preview(
    parent_window: Gtk.Window,
) -> None:
    dialog = RegexTesterDialog("Connected Pattern", pattern=r"READY", on_apply=lambda _p: None)
    dialog.present(parent_window)
    try:
        dialog._sample_buffer.set_text("server says READY now")
        assert dialog._status_label.get_text() == "Match found"
        # The preview shows the sample (markup-stripped text).
        assert dialog._preview_label.get_text() == "server says READY now"
        assert dialog._apply_btn is not None
        assert dialog._apply_btn.get_sensitive()
    finally:
        dialog.close()


def test_highlight_match_markup_and_escaping() -> None:
    """The preview builder bolds/underlines the match and escapes markup.

    Matches are BYTE matches (the tester mirrors the engine, which
    searches the UTF-8-encoded output).
    """
    match = re.search(b"READY", b"server says READY now")
    assert match is not None
    out = _highlight_match("server says READY now", match)
    assert out == "server says <b><u>READY</u></b> now"

    # Markup in the sample is escaped, never injected.
    match2 = re.search(b"<b>", b"text <b> here")
    assert match2 is not None
    out2 = _highlight_match("text <b> here", match2)
    assert out2 == "text <b><u>&lt;b&gt;</u></b> here"


def test_highlight_match_maps_byte_offsets_to_characters() -> None:
    """Byte span offsets are decoded back to character spans for display."""
    sample = "Xñase end"  # ñ is 2 bytes; the match starts after it
    match = re.search(rb"ase", sample.encode())
    assert match is not None
    assert match.span() == (3, 6)  # byte offsets
    assert _highlight_match(sample, match) == "Xñ<b><u>ase</u></b> end"


@needs_display
def test_dialog_reports_no_match(parent_window: Gtk.Window) -> None:
    dialog = RegexTesterDialog("Connected Pattern", pattern="XYZ", on_apply=lambda _p: None)
    dialog.present(parent_window)
    try:
        dialog._sample_buffer.set_text("nothing here")
        assert dialog._status_label.get_text() == "No match"
        # A valid pattern may still be applied even without a match.
        assert dialog._apply_btn is not None
        assert dialog._apply_btn.get_sensitive()
    finally:
        dialog.close()


@needs_display
def test_dialog_reports_invalid_pattern(parent_window: Gtk.Window) -> None:
    dialog = RegexTesterDialog("Connected Pattern", pattern="[unclosed", on_apply=lambda _p: None)
    dialog.present(parent_window)
    try:
        dialog._sample_buffer.set_text("whatever")
        assert dialog._status_label.get_text().startswith("Invalid pattern:")
        assert "error" in dialog._status_label.get_css_classes()
        assert dialog._apply_btn is not None
        assert not dialog._apply_btn.get_sensitive()
    finally:
        dialog.close()


@needs_display
def test_dialog_empty_pattern_disables_apply(parent_window: Gtk.Window) -> None:
    dialog = RegexTesterDialog("Connected Pattern", on_apply=lambda _p: None)
    dialog.present(parent_window)
    try:
        assert dialog._status_label.get_text() == ""
        assert dialog._apply_btn is not None
        assert not dialog._apply_btn.get_sensitive()
    finally:
        dialog.close()


@needs_display
def test_dialog_preset_fills_pattern_and_sample(parent_window: Gtk.Window) -> None:
    presets = prompt_presets()
    dialog = RegexTesterDialog("Connected Pattern", pattern="KEEPME", on_apply=lambda _p: None)
    dialog.present(parent_window)
    try:
        # The placeholder (index 0) never clobbers the given pattern.
        dialog._preset_combo.set_selected(1)
        assert dialog._pattern_entry.get_text() == presets[0].pattern
        assert _buffer_text(dialog) == presets[0].sample
        assert dialog._status_label.get_text() == "Match found"
        # Back to the placeholder: the fields stay as they are.
        dialog._preset_combo.set_selected(0)
        assert dialog._pattern_entry.get_text() == presets[0].pattern
        assert _buffer_text(dialog) == presets[0].sample
    finally:
        dialog.close()


@needs_display
def test_dialog_bytes_mode_spanish_caveat(parent_window: Gtk.Window) -> None:
    """The tester mirrors the engine's byte mode.

    ``[cC]ontrase.a`` misses ``Contraseña: `` (``.`` matches one BYTE, and
    ñ is two) — exactly as the session engine behaves — while the ASCII
    spelling matches.
    """
    dialog = RegexTesterDialog(
        "Password Prompt Pattern", pattern=r"[cC]ontrase.a", on_apply=lambda _p: None
    )
    dialog.present(parent_window)
    try:
        dialog._sample_buffer.set_text("Contraseña: ")
        assert dialog._status_label.get_text() == "No match"
        dialog._sample_buffer.set_text("contrasena: ")
        assert dialog._status_label.get_text() == "Match found"
    finally:
        dialog.close()


@needs_display
def test_dialog_apply_writes_back_and_closes(parent_window: Gtk.Window) -> None:
    applied: list[str] = []
    dialog = RegexTesterDialog("Connected Pattern", pattern=r"OK", on_apply=applied.append)
    dialog.present(parent_window)
    dialog._sample_buffer.set_text("all OK here")
    assert dialog._apply_btn is not None
    dialog._apply_btn.emit("clicked")
    assert applied == [r"OK"]
    # The handler closed the dialog; no further cleanup needed.


# ---------------------------------------------------------------------------
# Wiring: the "Test…" buttons in Preferences and the connection editor
# ---------------------------------------------------------------------------


def _capture_tester(monkeypatch: pytest.MonkeyPatch, module: Any) -> dict[str, Any]:
    """Replace ``show_regex_tester`` on *module* with a capturing fake."""
    captured: dict[str, Any] = {}

    def fake_show(
        title: str,
        pattern: str = "",
        on_apply: Any = None,
        parent: Any = None,
    ) -> Any:
        captured.update(title=title, pattern=pattern, on_apply=on_apply, parent=parent)
        return None

    monkeypatch.setattr(module, "show_regex_tester", fake_show)
    return captured


@needs_display
def test_preferences_test_button_opens_tester_and_applies(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path, [])
    captured = _capture_tester(monkeypatch, preferences_module)
    parent = Gtk.Window()
    prefs = PreferencesWindow(store, parent)
    try:
        prefs._connected_pattern_row.set_text(r"OLD")
        prefs._connected_pattern_test_btn.emit("clicked")

        assert captured["title"] == "Connected Pattern"
        assert captured["pattern"] == r"OLD"
        captured["on_apply"](r"NEW")
        # Applying writes into the row, whose handler persists the value.
        assert prefs._connected_pattern_row.get_text() == r"NEW"
        assert store.config.settings.behavior.connected_pattern == r"NEW"

        # The password-prompt row has its own tester button.
        prefs._password_prompt_row.set_text(r"(?i)pass:")
        prefs._password_prompt_test_btn.emit("clicked")
        assert captured["title"] == "Password Prompt Pattern"
        assert captured["pattern"] == r"(?i)pass:"
        captured["on_apply"](r"(?i)passwort:")
        assert store.config.settings.behavior.password_prompt == r"(?i)passwort:"
    finally:
        prefs.destroy()
        parent.destroy()


@needs_display
def test_editor_test_button_opens_tester_and_applies(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _conn()
    store = _store(tmp_path, [conn])
    captured = _capture_tester(monkeypatch, connection_editor_module)
    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, conn)
    try:
        editor._network_override_switch.set_active(True)
        editor._net_connected_pattern_test_btn.emit("clicked")

        assert captured["title"] == "Connected Pattern"
        captured["on_apply"](r"READY")
        assert editor._net_connected_pattern_row.get_text() == r"READY"
        assert editor._dirty
        built = editor._build_network_settings()
        assert built.connected_pattern == "READY"

        editor._net_password_prompt_test_btn.emit("clicked")
        assert captured["title"] == "Password Prompt Pattern"
        captured["on_apply"](r"(?i)pass:")
        assert editor._net_password_prompt_row.get_text() == r"(?i)pass:"
    finally:
        editor.destroy()
        parent.destroy()
