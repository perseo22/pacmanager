"""Terminal color themes (P3-01).

Defined as data structures (fg, bg, 16-color palette) applied via
``Vte.Terminal.set_colors``. Each theme is a dict with keys:
- "name": display name
- "foreground": default foreground color (#RRGGBB)
- "background": default background color (#RRGGBB)
- "cursor": cursor color (#RRGGBB)
- "palette": list of 16 colors (#RRGGBB) for ANSI 0-15
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gi.repository import Vte

# Built-in themes
THEMES: dict[str, dict[str, Any]] = {
    "System": {
        "name": "System",
        "foreground": None,  # Use system default
        "background": None,  # Use system default
        "cursor": None,
        "palette": None,
    },
    "Tango": {
        "name": "Tango",
        "foreground": "#EEEEEC",
        "background": "#2E3436",
        "cursor": "#EEEEEC",
        "palette": [
            "#000000",
            "#CC0000",
            "#4E9A06",
            "#C4A000",
            "#3465A4",
            "#75507B",
            "#06989A",
            "#D3D7CF",
            "#555753",
            "#EF2929",
            "#8AE234",
            "#FCE94F",
            "#729FCF",
            "#AD7FA8",
            "#34E2E2",
            "#EEEEEC",
        ],
    },
    "Solarized Light": {
        "name": "Solarized Light",
        "foreground": "#657B83",
        "background": "#FDF6E3",
        "cursor": "#657B83",
        "palette": [
            "#073642",
            "#DC322F",
            "#859900",
            "#B58900",
            "#268BD2",
            "#D33682",
            "#2AA198",
            "#EEE8D5",
            "#002B36",
            "#CB4B16",
            "#586E75",
            "#657B83",
            "#839496",
            "#6C71C4",
            "#93A1A1",
            "#FDF6E3",
        ],
    },
    "Solarized Dark": {
        "name": "Solarized Dark",
        "foreground": "#93A1A1",
        "background": "#002B36",
        "cursor": "#93A1A1",
        "palette": [
            "#073642",
            "#DC322F",
            "#859900",
            "#B58900",
            "#268BD2",
            "#D33682",
            "#2AA198",
            "#EEE8D5",
            "#002B36",
            "#CB4B16",
            "#586E75",
            "#657B83",
            "#839496",
            "#6C71C4",
            "#93A1A1",
            "#FDF6E3",
        ],
    },
    "Dracula": {
        "name": "Dracula",
        "foreground": "#F8F8F2",
        "background": "#282A36",
        "cursor": "#F8F8F2",
        "palette": [
            "#21222C",
            "#FF5555",
            "#50FA7B",
            "#F1FA8C",
            "#BD93F9",
            "#FF79C6",
            "#8BE9FD",
            "#F8F8F2",
            "#6272A4",
            "#FF6E6E",
            "#69FF94",
            "#FFFFA5",
            "#D6ACFF",
            "#FF92DF",
            "#A4FFFF",
            "#FFFFFF",
        ],
    },
    "Nord": {
        "name": "Nord",
        "foreground": "#D8DEE9",
        "background": "#2E3440",
        "cursor": "#D8DEE9",
        "palette": [
            "#3B4252",
            "#BF616A",
            "#A3BE8C",
            "#EBCB8B",
            "#81A1C1",
            "#B48EAD",
            "#88C0D0",
            "#E5E9F0",
            "#4C566A",
            "#BF616A",
            "#A3BE8C",
            "#EBCB8B",
            "#81A1C1",
            "#B48EAD",
            "#8FBCBB",
            "#ECEFF4",
        ],
    },
    "One Dark": {
        "name": "One Dark",
        "foreground": "#ABB2BF",
        "background": "#282C34",
        "cursor": "#ABB2BF",
        "palette": [
            "#1F2329",
            "#E06C75",
            "#98C379",
            "#E5C07B",
            "#61AFEF",
            "#C678DD",
            "#56B6C2",
            "#ABB2BF",
            "#5C6370",
            "#E06C75",
            "#98C379",
            "#E5C07B",
            "#61AFEF",
            "#C678DD",
            "#56B6C2",
            "#D19A66",
        ],
    },
}

# Ordered list of theme names for UI display
THEME_NAMES: list[str] = [
    "System",
    "Tango",
    "Solarized Light",
    "Solarized Dark",
    "Dracula",
    "Nord",
    "One Dark",
]


def get_theme(name: str) -> dict[str, Any] | None:
    """Get theme by name."""
    return THEMES.get(name)


def apply_theme(terminal: Vte.Terminal, theme_name: str) -> bool:
    """Apply a theme to a VTE terminal.

    Returns True if theme was found and applied, False otherwise.
    """
    theme = get_theme(theme_name)
    if theme is None:
        return False

    from gi.repository import Gdk

    # Apply foreground/background if specified
    if theme["foreground"] is not None:
        fg = Gdk.RGBA()
        fg.parse(theme["foreground"])
        terminal.set_color_foreground(fg)
    if theme["background"] is not None:
        bg = Gdk.RGBA()
        bg.parse(theme["background"])
        terminal.set_color_background(bg)
    if theme["cursor"] is not None:
        cursor = Gdk.RGBA()
        cursor.parse(theme["cursor"])
        terminal.set_color_cursor(cursor)

    # Apply palette if specified
    if theme["palette"] is not None:
        colors = []
        for color_hex in theme["palette"]:
            color = Gdk.RGBA()
            color.parse(color_hex)
            colors.append(color)
        terminal.set_colors(None, None, colors)

    return True


def list_themes() -> list[str]:
    """Return list of available theme names."""
    return THEME_NAMES.copy()
