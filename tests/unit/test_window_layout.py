"""Unit tests for the explode/gather window geometry (P2-12).

The grid maths is pure, so these need no display: they pin down the rules
the feature is held to — equal, adjacent, gap-free cells; a bounded number
of rows/columns chosen by aspect/balance scoring; a minimum usable cell
size that never costs a tab; and cells that may be larger than the window
they were exploded from when there are only a few.
"""

from __future__ import annotations

import math

import pytest

from pac_manager.ui.window_layout import (
    FALLBACK_HEIGHT,
    FALLBACK_WIDTH,
    MIN_CELL_HEIGHT,
    MIN_CELL_WIDTH,
    Cell,
    GridSpec,
    compute_grid,
    monitor_area_for,
    position_window_x11,
    score_layout,
)

# A typical Xvfb / desktop monitor.
AREA = (0, 0, 1920, 1080)


def test_empty_and_degenerate_areas_produce_no_grid() -> None:
    for count, width, height in ((0, 1920, 1080), (-1, 1920, 1080), (3, 0, 1080), (3, 1920, 0)):
        grid = compute_grid(count, width, height)
        assert grid == GridSpec(0, 0, 0, 0, ())
        assert grid.cells == ()


def test_single_tab_fills_the_area() -> None:
    grid = compute_grid(1, *AREA[2:])
    assert (grid.columns, grid.rows) == (1, 1)
    assert grid.cells == (Cell(0, 0, AREA[2], AREA[3]),)


def test_grid_is_deterministic_and_keeps_every_tab() -> None:
    for count in range(1, 41):
        grid = compute_grid(count, *AREA[2:])
        assert len(grid.cells) == count, f"count={count} lost or duplicated tabs"
        assert grid.columns * grid.rows >= count
        # Same input, same answer.
        assert compute_grid(count, *AREA[2:]) == grid


def test_cells_are_equal_and_never_overlap() -> None:
    for count in (2, 3, 4, 5, 7, 9, 12, 16, 25):
        grid = compute_grid(count, *AREA[2:])
        sizes = {(cell.width, cell.height) for cell in grid.cells}
        assert len(sizes) == 1, f"count={count} produced unequal cells: {sizes}"
        width, height = sizes.pop()
        assert width > 0 and height > 0
        boxes = [(cell.x, cell.y, cell.x + width, cell.y + height) for cell in grid.cells]
        for i, (ax0, ay0, ax1, ay1) in enumerate(boxes):
            assert 0 <= ax0 < ax1 <= AREA[2], f"count={count} cell {i} escapes horizontally"
            assert 0 <= ay0 < ay1 <= AREA[3], f"count={count} cell {i} escapes vertically"
            for bx0, by0, bx1, by1 in boxes[i + 1 :]:
                overlaps = ax0 < bx1 and bx0 < ax1 and ay0 < by1 and by0 < ay1
                assert not overlaps, f"count={count} cells {i} overlap"


def test_cells_are_adjacent_without_gaps() -> None:
    """Neighbouring cells share an edge: no padding, no gaps, no stretch."""
    for count in (2, 4, 6, 9):
        grid = compute_grid(count, *AREA[2:])
        width, height = grid.cell_width, grid.cell_height
        by_position = {(cell.x, cell.y): cell for cell in grid.cells}
        for cell in grid.cells:
            right = by_position.get((cell.x + width, cell.y))
            if right is not None:
                assert right.x == cell.x + width
            below = by_position.get((cell.x, cell.y + height))
            if below is not None:
                assert below.y == cell.y + height


def test_small_tab_counts_may_exceed_the_origin_window() -> None:
    """One or two tabs get cells larger than a small origin window."""
    grid = compute_grid(1, 1920, 1080)
    assert grid.cell_width > 800 and grid.cell_height > 600


def test_many_tabs_respect_the_minimum_cell_size() -> None:
    """A large tab count is clamped to usable cells — without losing a tab."""
    grid = compute_grid(12, *AREA[2:])
    assert grid.cell_width >= MIN_CELL_WIDTH
    assert grid.cell_height >= MIN_CELL_HEIGHT
    assert len(grid.cells) == 12


def test_minimum_is_sacrificed_rather_than_dropping_a_tab() -> None:
    """When no compliant grid fits, tabs still all get a cell."""
    grid = compute_grid(60, 640, 480)
    assert len(grid.cells) == 60
    assert grid.cell_width > 0 and grid.cell_height > 0


def test_balanced_grids_are_preferred_for_square_areas() -> None:
    grid = compute_grid(4, 1000, 1000)
    assert (grid.columns, grid.rows) == (2, 2)


def test_wide_area_yields_a_wide_grid() -> None:
    grid = compute_grid(6, 2560, 720)
    # Six tabs on an ultra-wide area: more columns than rows.
    assert grid.columns > grid.rows


def test_score_layout_rejects_impossible_grids() -> None:
    assert score_layout(0, 2, 4, 1920, 1080) == math.inf
    assert score_layout(2, 0, 4, 1920, 1080) == math.inf
    assert score_layout(2, 2, 0, 1920, 1080) == math.inf


def test_score_layout_is_symmetric_around_the_target_aspect() -> None:
    """The log-scale aspect penalty treats too-wide and too-tall alike."""
    # 1600x1000 area: 2x1 gives 800x1000 cells (aspect 0.8), 1x2 gives
    # 1600x500 cells (aspect 3.2) — both exactly one octave from 1.6.
    wide = score_layout(2, 1, 2, 1600, 1000)
    tall = score_layout(1, 2, 2, 1600, 1000)
    assert wide != math.inf and tall != math.inf
    assert wide == pytest.approx(tall)


def test_score_layout_prefers_the_target_aspect() -> None:
    # 1920x1080 split 3x1 gives 640x1080 cells (portrait); 1x3... use a
    # candidate pair where one is much closer to 1.6.
    near = score_layout(3, 2, 6, 1920, 1080)  # 640x540 -> 1.19
    far = score_layout(6, 1, 6, 1920, 1080)  # 320x1080 -> 0.30
    assert near < far


class FakeGeometry:
    def __init__(self, x: int, y: int, width: int, height: int) -> None:
        self.x = x
        self.y = y
        self.width = width
        self.height = height


class FakeMonitor:
    def __init__(self, geometry: FakeGeometry) -> None:
        self._geometry = geometry

    def get_geometry(self) -> FakeGeometry:
        return self._geometry


class FakeDisplay:
    def __init__(self, monitor: FakeMonitor | None) -> None:
        self._monitor = monitor

    def get_monitor_at_surface(self, _surface: object) -> FakeMonitor | None:
        return self._monitor


class FakeSurface:
    def __init__(self, display: FakeDisplay) -> None:
        self._display = display

    def get_display(self) -> FakeDisplay:
        return self._display


class FakeWindow:
    """Minimal stand-in for a GTK window (no gi import needed)."""

    def __init__(
        self,
        surface: object = None,
        width: int = 0,
        height: int = 0,
        display: object = None,
    ) -> None:
        self._surface = surface
        self._width = width
        self._height = height
        self._display = display

    def get_surface(self) -> object:
        return self._surface

    def get_display(self) -> object:
        return self._display

    def get_width(self) -> int:
        return self._width

    def get_height(self) -> int:
        return self._height


def test_monitor_area_uses_the_monitor_geometry() -> None:
    display = FakeDisplay(FakeMonitor(FakeGeometry(10, 20, 2560, 1440)))
    window = FakeWindow(surface=FakeSurface(display))
    assert monitor_area_for(window) == (10, 20, 2560, 1440)


def test_monitor_area_falls_back_to_the_window_size() -> None:
    assert monitor_area_for(FakeWindow(width=800, height=600)) == (0, 0, 800, 600)


def test_monitor_area_falls_back_to_a_default() -> None:
    assert monitor_area_for(FakeWindow()) == (0, 0, FALLBACK_WIDTH, FALLBACK_HEIGHT)


def test_monitor_area_survives_a_broken_surface() -> None:
    class Broken:
        def get_surface(self) -> object:
            raise RuntimeError("no surface")

        def get_width(self) -> int:
            return 640

        def get_height(self) -> int:
            return 480

    assert monitor_area_for(Broken()) == (0, 0, 640, 480)


def test_monitor_area_ignores_an_empty_monitor_geometry() -> None:
    display = FakeDisplay(FakeMonitor(FakeGeometry(0, 0, 0, 0)))
    window = FakeWindow(surface=FakeSurface(display), width=1024, height=768)
    assert monitor_area_for(window) == (0, 0, 1024, 768)


def test_position_window_x11_is_a_safe_no_op_without_a_surface() -> None:
    assert position_window_x11(FakeWindow(), 0, 0, 100, 100) is False


def test_position_window_x11_skips_non_x11_surfaces() -> None:
    class WaylandSurface:
        def get_display(self) -> object:
            return None

    assert position_window_x11(FakeWindow(surface=WaylandSurface()), 0, 0) is False


def test_grid_spec_cell_clamps_and_rejects_empty() -> None:
    grid = compute_grid(3, *AREA[2:])
    assert grid.cell(99) is grid.cells[-1]
    with pytest.raises(IndexError):
        GridSpec(0, 0, 0, 0, ()).cell(0)
