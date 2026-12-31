"""Icon and color pickers for connections and groups (P5-11).

Provides a curated, searchable grid of symbolic icons, a semantic color
palette with custom-color support, and helpers that attach picker buttons
to the editors' icon/color entry rows. The tree view reuses
:func:`make_color_dot`, :func:`set_dot_color`, and :func:`icon_available`
so unknown icon names and colors degrade gracefully instead of breaking
rendering.
"""

from __future__ import annotations

import functools
import logging
import math
from collections.abc import Callable
from gettext import gettext as _
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pac_manager.ui.dialog_utils import configure_dialog, present_dialog  # noqa: E402

logger = logging.getLogger(__name__)

#: Icon shown when a stored icon name is empty or missing from the theme.
GENERIC_ICON = "application-x-executable-symbolic"

#: Curated symbolic icons relevant to connection profiles. The picker grid
#: filters this list against the active icon theme at runtime, so names that
#: do not exist on a given system simply do not appear.
CURATED_ICONS: tuple[str, ...] = (
    "utilities-terminal-symbolic",
    "computer-symbolic",
    "laptop-symbolic",
    "network-server-symbolic",
    "network-wired-symbolic",
    "network-workgroup-symbolic",
    "drive-harddisk-symbolic",
    "folder-symbolic",
    "folder-open-symbolic",
    "dialog-password-symbolic",
    "security-high-symbolic",
    "application-x-executable-symbolic",
    "system-run-symbolic",
    "system-shutdown-symbolic",
    "system-software-update-symbolic",
    "preferences-system-symbolic",
    "web-browser-symbolic",
    "mail-unread-symbolic",
    "avatar-default-symbolic",
    "starred-symbolic",
    "media-optical-symbolic",
    "printer-symbolic",
    "audio-symbolic",
    "video-symbolic",
    "edit-copy-symbolic",
    "view-list-symbolic",
    "help-browser-symbolic",
    "battery-symbolic",
    "keyboard-symbolic",
    "mouse-symbolic",
    "image-x-generic-symbolic",
)

#: Semantic color palette: (translatable label, ``#rrggbb`` value).
PALETTE_COLORS: tuple[tuple[str, str], ...] = (
    ("red", "#e01b24"),
    ("orange", "#ff7800"),
    ("yellow", "#f5c211"),
    ("green", "#2ec27e"),
    ("teal", "#2190a4"),
    ("blue", "#3584e4"),
    ("purple", "#9141ac"),
    ("pink", "#e06194"),
    ("slate", "#77767b"),
)


class _ColorDot(Gtk.DrawingArea):  # type: ignore[misc]
    """A ``Gtk.DrawingArea`` carrying an optional color.

    PyGObject forbids ``set_data``/``get_data`` on widgets, so the color is
    kept as a normal Python attribute instead.
    """

    _pac_dot_rgba: Gdk.RGBA | None

    def __init__(self) -> None:
        super().__init__()
        self._pac_dot_rgba = None


class _IconPickButton(Gtk.Button):  # type: ignore[misc]
    """A button carrying the icon name it represents."""

    _pac_icon_name: str | None

    def __init__(self, icon_name: str | None = None) -> None:
        super().__init__()
        self._pac_icon_name = icon_name


class _PaletteButton(Gtk.Button):  # type: ignore[misc]
    """A button carrying the palette hex value it represents."""

    _pac_color_hex: str | None

    def __init__(self, hex_value: str | None = None) -> None:
        super().__init__()
        self._pac_color_hex = hex_value


# --------------------------------------------------------------------------
# Color helpers
# --------------------------------------------------------------------------


def parse_color(text: str | None) -> Gdk.RGBA | None:
    """Parse ``#rgb``/``#rrggbb``/CSS color names into a ``Gdk.RGBA``.

    Returns ``None`` for empty, whitespace-only, or invalid input.
    """
    if not text:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    rgba = Gdk.RGBA()
    try:
        if not rgba.parse(stripped):
            return None
    except Exception:
        return None
    return rgba


def color_to_hex(rgba: Gdk.RGBA) -> str:
    """Format *rgba* as a lowercase ``#rrggbb`` string."""
    return (
        f"#{max(0, min(255, round(rgba.red * 255))):02x}"
        f"{max(0, min(255, round(rgba.green * 255))):02x}"
        f"{max(0, min(255, round(rgba.blue * 255))):02x}"
    )


def _draw_color_dot(area: Gtk.DrawingArea, cr: Any, width: int, height: int) -> None:
    """Draw a filled circle (or an outline when no color is set)."""
    raw = getattr(area, "_pac_dot_rgba", None)
    rgba = raw if isinstance(raw, Gdk.RGBA) else None
    cx, cy = width / 2.0, height / 2.0
    radius = max(1.0, min(width, height) / 2.0 - 1.0)
    cr.arc(cx, cy, radius, 0.0, 2.0 * math.pi)
    if rgba is None:
        cr.set_source_rgba(0.55, 0.55, 0.55, 0.9)
        cr.set_line_width(1.5)
        cr.stroke()
    else:
        alpha = rgba.alpha if rgba.alpha > 0 else 1.0
        cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, alpha)
        cr.fill()


def make_color_dot(rgba: Gdk.RGBA | None, size: int = 12) -> Gtk.DrawingArea:
    """Return a small circular color indicator widget.

    An *rgba* of ``None`` draws a neutral outline meaning "no color".
    """
    area = _ColorDot()
    area.set_size_request(size, size)
    area.set_halign(Gtk.Align.CENTER)
    area.set_valign(Gtk.Align.CENTER)
    area._pac_dot_rgba = rgba
    area.set_draw_func(_draw_color_dot)
    return area


def set_dot_color(area: Gtk.DrawingArea, rgba: Gdk.RGBA | None) -> None:
    """Update the color drawn by *area* and request a redraw."""
    if isinstance(area, _ColorDot):
        area._pac_dot_rgba = rgba
    area.queue_draw()


# --------------------------------------------------------------------------
# Icon helpers
# --------------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def _theme_has_icon(name: str) -> bool:
    display = Gdk.Display.get_default()
    if display is None:
        # Headless (tests, CI): trust the name rather than fail.
        return True
    theme = Gtk.IconTheme.get_for_display(display)
    return bool(theme.has_icon(name))


def icon_available(name: str | None) -> bool:
    """Return whether *name* is a non-empty icon present in the theme.

    Theme lookup failures degrade to ``True`` so rendering never breaks on
    unusual icon themes; empty/``None`` names are always ``False``.
    """
    if not name:
        return False
    try:
        return _theme_has_icon(name)
    except Exception:
        logger.debug("icon theme lookup failed for %r; assuming available", name)
        return True


def available_curated_icons() -> list[str]:
    """Curated icons that exist in the active theme.

    Falls back to the full curated list when the theme reports nothing
    (e.g. headless or an unusual theme).
    """
    available = [name for name in CURATED_ICONS if icon_available(name)]
    return available if available else list(CURATED_ICONS)


# --------------------------------------------------------------------------
# Dialogs
# --------------------------------------------------------------------------


class IconPickerDialog(Adw.Dialog):  # type: ignore[misc]
    """Searchable grid of curated symbolic icons.

    Calls ``on_pick(name)`` when the user picks an icon and ``on_pick(None)``
    when they clear the selection, then closes.
    """

    def __init__(
        self,
        current: str | None = None,
        on_pick: Callable[[str | None], None] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 540, 620)
        self.set_title(_("Choose Icon"))
        self._current = current
        self._on_pick = on_pick

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.set_vexpand(True)
        self.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        header.set_margin_top(12)
        header.set_margin_start(12)
        header.set_margin_end(12)
        title = Gtk.Label(label=_("Choose Icon"))
        title.add_css_class("title-4")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        self.clear_button = Gtk.Button(label=_("No icon"))
        self.clear_button.connect("clicked", self._on_clear_clicked)
        header.append(title)
        header.append(self.clear_button)
        root.append(header)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Search icons…"))
        self.search_entry.set_margin_start(12)
        self.search_entry.set_margin_end(12)
        self.search_entry.set_margin_top(6)
        self.search_entry.set_margin_bottom(6)
        # ``notify::text`` (not ``search-changed``) so programmatic updates
        # from tests and code refresh the grid too.
        self.search_entry.connect("notify::text", lambda *_: self._refresh())
        root.append(self.search_entry)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.icons_flow = Gtk.FlowBox()
        self.icons_flow.set_max_children_per_line(8)
        self.icons_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.icons_flow.set_margin_start(12)
        self.icons_flow.set_margin_end(12)
        self.icons_flow.set_margin_bottom(12)
        scroll.set_child(self.icons_flow)
        root.append(scroll)

        self._refresh()

    def icon_names(self) -> list[str]:
        """Icon names currently shown in the grid (for tests and tooltips)."""
        names: list[str] = []
        child = self.icons_flow.get_first_child()
        while child is not None:
            button = child.get_child()
            name = getattr(button, "_pac_icon_name", None)
            if isinstance(name, str):
                names.append(name)
            child = child.get_next_sibling()
        return names

    def _refresh(self) -> None:
        child = self.icons_flow.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.icons_flow.remove(child)
            child = nxt

        query = self.search_entry.get_text().strip().lower()
        base = available_curated_icons()
        matches = [name for name in base if query in name.lower()] if query else list(base)

        for name in matches:
            button = _IconPickButton(name)
            image = Gtk.Image()
            image.set_from_icon_name(name)
            image.set_pixel_size(24)
            button.set_child(image)
            button.set_tooltip_text(name)
            if name == self._current:
                button.add_css_class("pac-primary")
            button.connect("clicked", self._on_icon_clicked, name)
            self.icons_flow.append(button)

        if query and not matches:
            # Allow advanced users to keep a name the theme does not know;
            # renderers fall back to a default icon for such names.
            button = _IconPickButton(query)
            button.set_label(_("Use “{name}”").format(name=query))
            button.connect("clicked", self._on_icon_clicked, query)
            self.icons_flow.append(button)

    def _on_icon_clicked(self, _button: Gtk.Button, name: str) -> None:
        if self._on_pick is not None:
            self._on_pick(name)
        self.close()

    def _on_clear_clicked(self, _button: Gtk.Button) -> None:
        if self._on_pick is not None:
            self._on_pick(None)
        self.close()


class ColorPickerDialog(Adw.Dialog):  # type: ignore[misc]
    """Semantic color palette, "no color", and a custom color picker.

    Calls ``on_pick("#rrggbb")`` when a color is chosen and ``on_pick(None)``
    when cleared, then closes.
    """

    def __init__(
        self,
        current: str | None = None,
        on_pick: Callable[[str | None], None] | None = None,
    ) -> None:
        super().__init__()
        configure_dialog(self, 400, 480)
        self.set_title(_("Choose Color"))
        self._current = current
        self._on_pick = on_pick

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_margin_top(12)
        root.set_margin_start(12)
        root.set_margin_end(12)
        root.set_margin_bottom(12)
        self.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title = Gtk.Label(label=_("Choose Color"))
        title.add_css_class("title-4")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        self.clear_button = Gtk.Button(label=_("No color"))
        self.clear_button.connect("clicked", self._on_clear_clicked)
        header.append(title)
        header.append(self.clear_button)
        root.append(header)

        preview = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        preview.set_halign(Gtk.Align.CENTER)
        self.preview_dot = make_color_dot(parse_color(current), 28)
        self.preview_label = Gtk.Label(label=current.strip() if current else _("No color"))
        preview.append(self.preview_dot)
        preview.append(self.preview_label)
        root.append(preview)

        self.palette_flow = Gtk.FlowBox()
        self.palette_flow.set_max_children_per_line(5)
        self.palette_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.palette_flow.set_halign(Gtk.Align.CENTER)
        for label, hex_value in PALETTE_COLORS:
            button = _PaletteButton(hex_value)
            dot = make_color_dot(parse_color(hex_value), 20)
            button.set_child(dot)
            button.set_tooltip_text(_(label))
            button.connect("clicked", self._on_palette_clicked, hex_value)
            self.palette_flow.append(button)
        root.append(self.palette_flow)

        custom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        custom.set_halign(Gtk.Align.CENTER)
        custom_label = Gtk.Label(label=_("Custom:"))
        self.custom_button = Gtk.ColorDialogButton()
        rgba = parse_color(current)
        if rgba is not None:
            self.custom_button.set_rgba(rgba)
        self.custom_button.connect("notify::rgba", self._on_custom_rgba)
        custom.append(custom_label)
        custom.append(self.custom_button)
        root.append(custom)

    def palette_hexes(self) -> list[str]:
        """Palette hex values currently shown (for tests)."""
        hexes: list[str] = []
        child = self.palette_flow.get_first_child()
        while child is not None:
            button = child.get_child()
            hex_value = getattr(button, "_pac_color_hex", None)
            if isinstance(hex_value, str):
                hexes.append(hex_value)
            child = child.get_next_sibling()
        return hexes

    def _on_palette_clicked(self, _button: Gtk.Button, hex_value: str) -> None:
        self._pick(hex_value)

    def _on_clear_clicked(self, _button: Gtk.Button) -> None:
        self._pick(None)

    def _on_custom_rgba(self, _button: Gtk.ColorDialogButton, _param: object) -> None:
        rgba = self.custom_button.get_rgba()
        if rgba is not None:
            self._pick(color_to_hex(rgba))

    def _pick(self, value: str | None) -> None:
        if self._on_pick is not None:
            self._on_pick(value)
        self.close()


# --------------------------------------------------------------------------
# Editor integration helpers
# --------------------------------------------------------------------------


def attach_icon_picker(entry: Adw.EntryRow, tooltip: str) -> Gtk.Button:
    """Add an icon-preview button to *entry*'s suffix that opens the picker.

    The entry remains the source of truth: picking writes the icon name into
    the entry (empty string clears it), and the button preview follows the
    entry text. Unknown names show a generic icon instead of breaking.
    """
    button = Gtk.Button(valign=Gtk.Align.CENTER)
    button.set_tooltip_text(tooltip)
    image = Gtk.Image()
    image.set_pixel_size(16)
    button.set_child(image)

    def sync(*_args: object) -> None:
        text = entry.get_text().strip()
        if not text:
            image.set_from_icon_name(GENERIC_ICON)
            image.set_opacity(0.4)
        else:
            image.set_from_icon_name(text if icon_available(text) else GENERIC_ICON)
            image.set_opacity(1.0)

    entry.add_suffix(button)
    entry.connect("notify::text", sync)
    sync()

    def on_clicked(_btn: Gtk.Button) -> None:
        dialog = IconPickerDialog(
            current=entry.get_text().strip() or None,
            on_pick=lambda name: entry.set_text(name or ""),
        )
        present_dialog(dialog, entry)

    button.connect("clicked", on_clicked)
    return button


def attach_color_picker(entry: Adw.EntryRow, tooltip: str) -> Gtk.Button:
    """Add a color-dot button to *entry*'s suffix that opens the picker.

    The entry remains the source of truth: picking writes the hex color into
    the entry (empty string clears it); the dot follows the entry text.
    Invalid or empty values render as a neutral outline.
    """
    button = Gtk.Button(valign=Gtk.Align.CENTER)
    button.set_tooltip_text(tooltip)
    button.set_child(make_color_dot(parse_color(entry.get_text()), 14))

    def sync(*_args: object) -> None:
        rgba = parse_color(entry.get_text())
        button.set_child(make_color_dot(rgba, 14))

    entry.add_suffix(button)
    entry.connect("notify::text", sync)

    def on_clicked(_btn: Gtk.Button) -> None:
        dialog = ColorPickerDialog(
            current=entry.get_text().strip() or None,
            on_pick=lambda color: entry.set_text(color or ""),
        )
        present_dialog(dialog, entry)

    button.connect("clicked", on_clicked)
    return button
