"""Invariant: actions with accelerators must not require a parameter.

Desktop report (2026-12-16): pressing Enter / F2 / F4 / Delete — or clicking
the menu-bar Connection items — emitted

    Gtk-WARNING: Trying to invoke action without arguments, but action
    expects parameter with type 's'

and did nothing. Root cause: ``win.connect`` (Return), ``win.edit`` (F4),
``win.delete`` (Delete) and ``win.rename`` (F2) were declared with
``parameter_type="s"``. Accelerators and target-less menu items activate an
action with *no* parameter, and ``g_simple_action_activate`` asserts when a
parameterized action is activated without one — the activation is aborted
before the handler runs, so the handlers' "param or selection" fallback was
unreachable dead code.

Fix: those actions (and every other selection/session-scoped win action) are
now parameter-less and derive the target from the sidebar selection or the
focused session. Only ``app.open-recent`` / ``open-connection`` /
``open-cluster`` / ``macro`` keep ``parameter_type="s"`` — they are always
invoked with an explicit id (menu items carry target values; the command
palette passes a ``GLib.Variant``).
"""

from __future__ import annotations

from pac_manager.ui.actions import ALL_ACTIONS


def test_accelerator_actions_have_no_parameter_type() -> None:
    """Every accelerator-bound action must be activatable without a parameter.

    Accelerators cannot carry a parameter, so a parameterized action bound to
    a key can only ever fail its GLib activation assertion.
    """
    offenders = [d.name for d in ALL_ACTIONS if d.accelerator and d.parameter_type is not None]
    assert offenders == [], f"parameterized actions with accelerators: {offenders}"


def test_selection_scoped_actions_are_parameterless() -> None:
    """The actions that operate on the tree selection / focused session take
    no parameter — they are reachable via accelerators, target-less menu
    items, and the command palette."""
    selection_scoped = {
        "connect",
        "toggle-favourite",
        "edit",
        "edit-expect",
        "duplicate",
        "delete",
        "rename",
        "export",
        "export-group",
        "assign-cluster",
        "copy-id",
        "test-connection",
        "toggle-broadcast",
        "toggle-logging",
        "open-log-folder",
    }
    by_name = {d.name: d for d in ALL_ACTIONS}
    for name in selection_scoped:
        defn = by_name[name]
        assert defn.parameter_type is None, f"{name} should be parameter-less"


def test_entity_actions_keep_their_parameter() -> None:
    """The id-carrying app actions must keep ``parameter_type="s"`` — their
    menu items and palette entries always supply the id."""
    by_name = {d.name: d for d in ALL_ACTIONS}
    for name in ("open-recent", "open-connection", "open-cluster", "macro"):
        assert by_name[name].parameter_type == "s", f"{name} lost its parameter"
