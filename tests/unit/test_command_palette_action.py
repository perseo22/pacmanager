"""Headless tests for the command palette action registration (proposal #1)."""

from __future__ import annotations

from pac_manager.ui.actions import (
    ALL_ACTIONS,
    ActionScope,
    check_accelerator_collisions,
)
from pac_manager.ui.command_palette import PaletteItem


def test_command_palette_action_is_registered() -> None:
    defs = [d for d in ALL_ACTIONS if d.name == "command-palette"]
    assert len(defs) == 1
    defn = defs[0]
    assert defn.scope is ActionScope.WIN
    assert defn.accelerator == "<Primary><Shift>p"
    # Ctrl+K belongs to Quick Connect; the palette must not collide with it.
    quick = next(d for d in ALL_ACTIONS if d.name == "quick-connect")
    assert quick.accelerator == "<Primary>k"
    assert defn.accelerator != quick.accelerator


def test_no_accelerator_collisions_after_palette() -> None:
    assert check_accelerator_collisions() == []


def test_palette_item_defaults() -> None:
    item = PaletteItem(label="x", kind="action", payload="win.x")
    assert item.subtitle == ""
    assert item.accelerator == ""
