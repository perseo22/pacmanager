"""Equal-cell window geometry for "explode tabs into windows" (P2-12).

The grid maths in this module is deliberately *pure*: :func:`compute_grid`
takes plain integers and returns plain integers, so it is unit-testable
without a display. Only the two helpers that touch GTK/X11
(:func:`monitor_area_for` and :func:`position_window_x11`) import ``gi``,
and they do so lazily and behind ``try``/``except`` — losing exact
positioning must never break the feature.

Layout rules (plan §14 P2-12):

* every cell is the same size and cells are adjacent — no padding, no
  gaps, no rounding and no stretching;
* the grid is chosen by scoring candidate column/row counts against the
  monitor's aspect ratio, a square-cell (balanced grid) fit and the
  deviation of the cell aspect ratio from a comfortable terminal shape;
* cells shrink to fit when there are many tabs, but a minimum usable
  cell size is clamped where possible — never at the cost of losing a
  tab, so a very large tab count still produces a complete grid;
* for small tab counts a cell may be larger than the window it was
  exploded from (one tab can fill the monitor).
"""

from __future__ import annotations

import contextlib
import logging
import math
import warnings
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

#: Smallest cell we are willing to produce when the tab count is high.
MIN_CELL_WIDTH = 320
MIN_CELL_HEIGHT = 200

#: A terminal window is wider than it is tall; 1.6 is the shape that fits
#: most sessions well (close to 16:10).
TARGET_ASPECT = 1.6

#: Fallback area when neither a monitor nor a window geometry is available.
FALLBACK_WIDTH = 1920
FALLBACK_HEIGHT = 1080


@dataclass(frozen=True)
class Cell:
    """One equal cell of the grid, in monitor coordinates."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class GridSpec:
    """The chosen grid: how many columns/rows and where every cell goes."""

    columns: int
    rows: int
    cell_width: int
    cell_height: int
    cells: tuple[Cell, ...]

    def cell(self, index: int) -> Cell:
        """Return the cell for *index* (clamped to the last one)."""
        if not self.cells:
            raise IndexError("grid has no cells")
        return self.cells[min(index, len(self.cells) - 1)]


def _ceil_div(value: int, divisor: int) -> int:
    return -(-value // divisor)


def score_layout(
    columns: int,
    rows: int,
    count: int,
    area_width: int,
    area_height: int,
    target_aspect: float = TARGET_ASPECT,
) -> float:
    """Score one candidate (columns, rows) grid — lower is better.

    Three penalties, in order of weight:

    ``aspect``
        how far the cell's aspect ratio is from *target_aspect* (log
        scale, so too-wide and too-tall cost the same);
    ``empty``
        the fraction of cells in the bounding grid that no tab uses (an
        incomplete last row wastes space). Weighted heavily: a grid that
        reserves a whole extra row for a handful of tabs reads as a bug;
    ``balance``
        how un-square the grid itself is (``columns`` vs ``rows``) — a
        balanced grid keeps cells closest to the intended shape when the
        tab count does not divide evenly.

    A single-column or single-row grid is penalised slightly for more
    than two tabs: it is only the right answer for very few tabs.
    """
    if columns <= 0 or rows <= 0 or count <= 0:
        return math.inf
    cell_w = area_width / columns
    cell_h = area_height / rows
    if cell_w <= 0 or cell_h <= 0:
        return math.inf

    aspect = cell_w / cell_h
    aspect_penalty = abs(math.log(aspect / target_aspect))

    total = columns * rows
    empty_penalty = 2.0 * (total - count) / total

    balance_penalty = 0.1 * abs(columns - rows) / max(columns, rows)

    extreme_penalty = 0.05 if count > 2 and (columns == 1 or rows == 1) else 0.0

    return aspect_penalty + empty_penalty + balance_penalty + extreme_penalty


def compute_grid(
    count: int,
    area_width: int,
    area_height: int,
    *,
    min_cell_width: int = MIN_CELL_WIDTH,
    min_cell_height: int = MIN_CELL_HEIGHT,
    target_aspect: float = TARGET_ASPECT,
) -> GridSpec:
    """Compute an equal-cell grid for *count* tabs inside an area.

    Returns a :class:`GridSpec` whose cells tile the area without gaps or
    overlap. Any remainder smaller than one cell (``area_width`` not
    divisible by the column count, and likewise for rows) is left unused
    at the right/bottom edge rather than rounding cells up or stretching
    them, so every cell stays exactly the same size.
    """
    if count <= 0 or area_width <= 0 or area_height <= 0:
        return GridSpec(0, 0, 0, 0, ())

    max_columns = max(1, area_width // max(1, min_cell_width))
    max_rows = max(1, area_height // max(1, min_cell_height))

    candidates: list[tuple[float, int, int]] = []
    fallback: list[tuple[float, int, int]] = []
    for rows in range(1, count + 1):
        columns = _ceil_div(count, rows)
        score = score_layout(columns, rows, count, area_width, area_height, target_aspect)
        # Tie-break: fewer rows first (a wider grid reads better for
        # terminals), then fewer columns.
        entry = (score, rows, columns)
        fallback.append(entry)
        if columns <= max_columns and rows <= max_rows:
            candidates.append(entry)

    # Prefer a grid that respects the minimum cell size; only fall back to
    # an oversized grid when no compliant one can hold every tab.
    pool = candidates or fallback
    _, rows, columns = min(pool)

    cell_width = area_width // columns
    cell_height = area_height // rows

    cells: list[Cell] = []
    for index in range(count):
        row, column = divmod(index, columns)
        cells.append(
            Cell(
                x=column * cell_width,
                y=row * cell_height,
                width=cell_width,
                height=cell_height,
            )
        )

    return GridSpec(
        columns=columns,
        rows=rows,
        cell_width=cell_width,
        cell_height=cell_height,
        cells=tuple(cells),
    )


def monitor_area_for(window: Any) -> tuple[int, int, int, int]:
    """Return ``(x, y, width, height)`` of the monitor *window* sits on.

    Falls back to the window's own size when no display or surface is
    available (an unrealized window, a headless test), and finally to a
    1920x1080 default. Never raises.
    """
    surface = None
    with contextlib.suppress(Exception):
        surface = window.get_surface()

    display = None
    if surface is not None:
        with contextlib.suppress(Exception):
            display = surface.get_display()
    if display is None:
        with contextlib.suppress(Exception):
            display = window.get_display()

    if display is not None and surface is not None:
        with contextlib.suppress(Exception):
            monitor = display.get_monitor_at_surface(surface)
            if monitor is not None:
                geometry = monitor.get_geometry()
                if geometry.width > 0 and geometry.height > 0:
                    return (
                        int(geometry.x),
                        int(geometry.y),
                        int(geometry.width),
                        int(geometry.height),
                    )

    with contextlib.suppress(Exception):
        width = int(window.get_width())
        height = int(window.get_height())
        if width > 0 and height > 0:
            return (0, 0, width, height)

    return (0, 0, FALLBACK_WIDTH, FALLBACK_HEIGHT)


# Cached libX11 handle + connection; both are process-wide and cheap to keep.
_X11: Any = None
_X11_DISPLAY: int | None = None


def _load_x11() -> tuple[Any, int] | None:
    """Load libX11 and open the default display connection (once)."""
    global _X11, _X11_DISPLAY
    if _X11 is not None and _X11_DISPLAY:
        return _X11, _X11_DISPLAY
    try:
        import ctypes
        import ctypes.util

        name = ctypes.util.find_library("X11")
        if not name:
            return None
        lib = ctypes.CDLL(name)
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XMoveResizeWindow.argtypes = [
            ctypes.c_void_p,
            ctypes.c_long,
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_uint,
        ]
        lib.XMoveResizeWindow.restype = None
        lib.XMoveWindow.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_long, ctypes.c_long]
        lib.XMoveWindow.restype = None
        lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XSync.restype = ctypes.c_int
        display = lib.XOpenDisplay(None)
        if not display:
            return None
        _X11 = lib
        _X11_DISPLAY = int(display)
        return _X11, _X11_DISPLAY
    except Exception:
        log.debug("libX11 unavailable; exact positioning disabled", exc_info=True)
        return None


def position_window_x11(window: Any, x: int, y: int, width: int = 0, height: int = 0) -> bool:
    """Move/resize *window* to an exact position on X11. Best effort.

    GTK4 removed window positioning, and on Wayland the compositor owns it,
    so this only applies when the window has a real X11 surface. Uses the
    window's XID through a cached libX11 connection (the ``Display*`` handed
    out by ``GdkX11.X11Display.get_xdisplay()`` is not directly usable from
    ``ctypes``). Never raises; returns whether the request was sent.
    """
    try:
        surface = window.get_surface()
        if surface is None:
            return False
        get_xid = getattr(surface, "get_xid", None)
        if not callable(get_xid):
            # Not an X11 surface (Wayland): the compositor decides.
            return False
        with warnings.catch_warnings():
            # get_xid() is deprecated by PyGObject but still the only way to
            # reach the XID; the warning would otherwise leak into stderr.
            warnings.simplefilter("ignore", DeprecationWarning)
            xid = int(get_xid())
        loaded = _load_x11()
        if loaded is None:
            return False
        lib, display = loaded
        if width > 0 and height > 0:
            lib.XMoveResizeWindow(display, xid, int(x), int(y), int(width), int(height))
        else:
            lib.XMoveWindow(display, xid, int(x), int(y))
        lib.XSync(display, False)
        return True
    except Exception:
        log.debug("could not position window on X11", exc_info=True)
        return False
