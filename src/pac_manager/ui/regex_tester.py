"""Regular-expression tester for prompt patterns (2026-12-27).

A small utility dialog opened from the Connected-pattern and Password-prompt
fields (Preferences and the connection editor): type or pick a preset
pattern, enter sample terminal output, and see live whether the pattern
matches — with the matching span highlighted — before applying it to the
field that opened it.

Matching mirrors the session engine exactly: the pattern is compiled from
its UTF-8 **bytes** and searched against the UTF-8-encoded sample with a
plain :func:`re.search` (the engine compiles ``pattern.encode("utf-8")``
and searches the rolling bytes output buffer). Byte-mode consequences are
therefore visible here too: ``\\s``/``\\w`` are ASCII-only and ``.``
matches one byte — e.g. ``[cC]ontrase.a`` will *not* match
``Contraseña: ``.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.ui.dialog_utils import configure_dialog, present_dialog  # noqa: E402
from pac_manager.util.pattern_presets import PatternPreset, prompt_presets  # noqa: E402


class RegexTesterDialog(Adw.Dialog):  # type: ignore[misc]
    """Live regex tester with Old PAC Manager-style prompt presets.

    Args:
        title: Dialog title (normally the name of the field being tested).
        pattern: Initial pattern text (the field's current value).
        on_apply: Called with the final pattern when the user applies;
            when ``None`` the Apply button is omitted.
    """

    def __init__(
        self,
        title: str,
        pattern: str = "",
        on_apply: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__()
        self.set_title(title)
        self._on_apply = on_apply
        self._presets: list[PatternPreset] = prompt_presets()
        self._apply_btn: Gtk.Button | None = None
        configure_dialog(self, 600, 640)
        self._build_content()
        if pattern:
            self._pattern_entry.set_text(pattern)
        self._refresh()

    # -- construction -------------------------------------------------------

    def _build_content(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        # Preset picker. Adw rows live in a PreferencesGroup like everywhere
        # else in the app (bare rows misrender); index 0 is a no-op
        # placeholder so opening the dialog never clobbers the given pattern.
        preset_group = Adw.PreferencesGroup()
        self._preset_combo = Adw.ComboRow()
        self._preset_combo.set_title(_("Preset"))
        self._preset_combo.set_subtitle(_("Start from a ready-made prompt pattern"))
        model = Gtk.StringList()
        model.append(_("Choose a preset…"))
        for preset in self._presets:
            model.append(preset.name)
        self._preset_combo.set_model(model)
        self._preset_combo.set_selected(0)
        self._preset_combo.connect("notify::selected", self._on_preset_selected)
        preset_group.add(self._preset_combo)
        content.append(preset_group)

        # Pattern entry.
        pattern_group = Adw.PreferencesGroup()
        self._pattern_entry = Adw.EntryRow()
        self._pattern_entry.set_title(_("Regular expression"))
        self._pattern_entry.connect("notify::text", lambda *_: self._refresh())
        pattern_group.add(self._pattern_entry)
        content.append(pattern_group)

        # Sample output — terminal output usually spans lines, so a
        # (bounded-height) text view rather than a single-line entry.
        sample_label = Gtk.Label(label=_("Sample output"))
        sample_label.set_halign(Gtk.Align.START)
        sample_label.add_css_class("dim-label")
        content.append(sample_label)

        self._sample_buffer = Gtk.TextBuffer()
        self._sample_view = Gtk.TextView(
            buffer=self._sample_buffer,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            monospace=True,
        )
        self._sample_buffer.connect("changed", lambda *_: self._refresh())
        scroll = Gtk.ScrolledWindow()
        scroll.set_child(self._sample_view)
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(220)
        content.append(scroll)

        # Live status + highlighted preview.
        self._status_label = Gtk.Label()
        self._status_label.set_halign(Gtk.Align.START)
        self._status_label.set_wrap(True)
        self._status_label.set_use_markup(True)
        content.append(self._status_label)

        self._preview_label = Gtk.Label()
        self._preview_label.set_halign(Gtk.Align.START)
        self._preview_label.set_wrap(True)
        self._preview_label.set_use_markup(True)
        self._preview_label.set_selectable(True)
        self._preview_label.add_css_class("monospace")
        content.append(self._preview_label)

        # Buttons.
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        buttons.set_margin_top(12)

        cancel_btn = Gtk.Button(label=_("Close"))
        cancel_btn.connect("clicked", lambda _: self.close())
        buttons.append(cancel_btn)

        if self._on_apply is not None:
            self._apply_btn = Gtk.Button(label=_("Apply pattern"))
            self._apply_btn.add_css_class("pac-primary")
            self._apply_btn.connect("clicked", self._on_apply_clicked)
            buttons.append(self._apply_btn)

        content.append(buttons)
        self.set_child(content)

    # -- behaviour ----------------------------------------------------------

    def _on_preset_selected(self, _combo: Adw.ComboRow, _pspec: object) -> None:
        """Load the selected preset into the pattern and sample fields."""
        index = self._preset_combo.get_selected()
        if index <= 0 or index - 1 >= len(self._presets):
            return
        preset = self._presets[index - 1]
        self._preset_combo.set_subtitle(preset.description)
        self._pattern_entry.set_text(preset.pattern)
        self._sample_buffer.set_text(preset.sample)

    def _on_apply_clicked(self, _button: Gtk.Button) -> None:
        pattern = self._pattern_entry.get_text()
        if self._on_apply is not None:
            self._on_apply(pattern)
        self.close()

    def _refresh(self) -> None:
        """Re-run the match and update status/preview/Apply sensitivity."""
        pattern = self._pattern_entry.get_text()
        sample = self._sample_buffer.get_text(
            self._sample_buffer.get_start_iter(),
            self._sample_buffer.get_end_iter(),
            False,
        )
        self._reset_status_style()

        if not pattern:
            self._status_label.set_markup("")
            self._preview_label.set_markup("")
            self._set_apply_sensitive(False)
            return

        try:
            # Engine fidelity: sessions.py compiles the pattern as UTF-8
            # bytes and searches the bytes output buffer — do the same.
            regex = re.compile(pattern.encode("utf-8"))
            sample_bytes = sample.encode("utf-8")
        except (re.error, UnicodeEncodeError) as exc:
            self._status_label.add_css_class("error")
            self._status_label.set_text(_("Invalid pattern: {}").format(exc))
            self._preview_label.set_markup("")
            self._set_apply_sensitive(False)
            return

        self._set_apply_sensitive(True)

        if not sample:
            self._status_label.set_markup(
                "<i>" + _("Enter sample output to test the pattern against") + "</i>"
            )
            self._preview_label.set_markup("")
            return

        match = regex.search(sample_bytes)
        if match is None:
            self._status_label.set_markup("<b>" + _("No match") + "</b>")
            self._preview_label.set_markup(_escape_markup(sample))
        else:
            self._status_label.set_markup("<b>" + _("Match found") + "</b>")
            self._preview_label.set_markup(_highlight_match(sample, match))

    def _reset_status_style(self) -> None:
        self._status_label.remove_css_class("error")

    def _set_apply_sensitive(self, sensitive: bool) -> None:
        if self._apply_btn is not None:
            self._apply_btn.set_sensitive(sensitive)


def _escape_markup(text: str) -> str:
    """Escape *text* for use inside Pango markup."""
    return html.escape(text)


def _highlight_match(text: str, match: re.Match[bytes]) -> str:
    """Markup for *text* with the matched span bold and underlined.

    The match offsets are BYTE offsets (the engine searches the UTF-8
    encoded output); the slices are decoded back to characters, dropping
    any partial character at a span boundary (practically unreachable
    for real patterns — a match cannot start inside a UTF-8 sequence
    unless the pattern itself uses byte-level constructs).
    """
    data = text.encode("utf-8")
    start, end = match.span()
    return (
        html.escape(data[:start].decode("utf-8", "ignore"))
        + "<b><u>"
        + html.escape(data[start:end].decode("utf-8", "ignore"))
        + "</u></b>"
        + html.escape(data[end:].decode("utf-8", "ignore"))
    )


def show_regex_tester(
    title: str,
    pattern: str = "",
    on_apply: Callable[[str], None] | None = None,
    parent: Gtk.Widget | None = None,
) -> RegexTesterDialog:
    """Create, present and return a :class:`RegexTesterDialog`."""
    dialog = RegexTesterDialog(title, pattern=pattern, on_apply=on_apply)
    present_dialog(dialog, parent)
    return dialog


__all__ = ["RegexTesterDialog", "show_regex_tester"]
