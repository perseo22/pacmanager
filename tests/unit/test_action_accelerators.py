"""Invariant: terminal-critical bare keys must not be global accelerators.

Desktop bug (2026-12-16): "the terminal not responding to keystrokes" — in an
ssh (and any) shell, pressing Enter did nothing. ``win.connect`` was bound to
a global ``Return`` accelerator (and ``win.delete``=Delete, ``win.rename``=F2,
``win.edit``=F4). GTK fires these accelerators regardless of which widget has
focus — *including a terminal* — so pressing Enter activated the tree action
and the key never reached VTE; the shell looked dead to the keyboard.

This regressed in ``07f4fd2``: the actions were previously parameterized, so
activating one on Return tripped a GLib assertion and aborted — the key then
fell through to the terminal. Making them parameter-less made the accelerator
*functional*, and therefore consuming.

The tree already handles Return/F2/Delete itself when it has focus
(``tree_view._on_key_pressed``), so the global accelerators were redundant.
They are removed; these tests stop them (or equivalents) coming back.
"""

from __future__ import annotations

from pac_manager.ui.actions import ALL_ACTIONS

# Bare keys a shell/terminal needs. GTK fires a bare-key accelerator over the
# focused widget too, so binding one of these globally steals it from the
# terminal. (Modifier combos like "<Primary>k" are deliberate shortcuts and
# are not restricted here.)
_TERMINAL_CRITICAL_BARE_KEYS = {
    "Return",
    "Delete",
    "BackSpace",
    "Tab",
    "Escape",
    "Insert",
    "Up",
    "Down",
    "Left",
    "Right",
    "Home",
    "End",
    "Page_Up",
    "Page_Down",
}

# Tree-selection actions whose keys the tree handles locally when focused;
# they must not carry a global accelerator.
_TREE_ACTIONS = {"connect", "edit", "delete", "rename"}


def _is_bare(accel: str) -> bool:
    return bool(accel) and not accel.startswith("<")


def test_no_terminal_critical_bare_key_accelerators() -> None:
    """No action may bind a terminal-critical bare key as a global accelerator."""
    offenders = [
        f"{d.scope.value}.{d.name}={d.accelerator!r}"
        for d in ALL_ACTIONS
        if _is_bare(d.accelerator or "") and (d.accelerator in _TERMINAL_CRITICAL_BARE_KEYS)
    ]
    assert offenders == [], (
        "global accelerators on terminal-critical bare keys would be stolen "
        f"from the shell: {offenders}"
    )


def test_tree_actions_have_no_global_accelerators() -> None:
    """connect/edit/delete/rename must not carry global accelerators.

    The tree view handles Return/F2/Delete locally when it has focus; a global
    accelerator is both redundant and (for bare keys) harmful.
    """
    offenders = [
        f"{d.name}={d.accelerator!r}"
        for d in ALL_ACTIONS
        if d.name in _TREE_ACTIONS and d.accelerator
    ]
    assert offenders == [], (
        "tree-selection actions must not have global accelerators "
        f"(the tree handles their keys locally): {offenders}"
    )
