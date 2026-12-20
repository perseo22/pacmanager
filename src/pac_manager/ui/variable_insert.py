"""Variable-insertion helpers for text fields (plan §9.1/§9.2, P5-13).

The token syntax (``<V:NAME>``, ``<GV:NAME>``, ``<ASK:…>``, ``<CMD:…>``,
``<CTRL_X>``, …) is easy to mistype and the available names are not obvious,
so every field that accepts tokens offers the tokens that are **actually in
scope** for the connection being edited — not a static cheat-sheet.

Why a trailing button and not a right-click menu (probed under Xvfb,
2026-12-20):

* ``Gtk.Entry.set_extra_menu()`` *does* work — our items join GTK's own
  cut/copy/paste menu.  But menu items are ``GAction``-backed and **focus
  moves to the menu button when a menu opens**, so "insert into the focused
  entry" is impossible; every field would need its own registered action and
  careful teardown.
* ``Adw.EntryRow`` cannot be intercepted at all: libadwaita adds its own
  ``GestureClick`` and claims the sequence (neither capture nor bubble phase
  of ours fired — the same class of problem as the tab bar, **F6**), and it
  has no ``set_extra_menu``.

A button sidesteps all three: ``Gtk.Entry`` gets an activatable secondary
icon (it has no suffix-widget API), ``Adw.EntryRow`` gets ``add_suffix``,
and the popover closes over the target field, so no actions and no lifecycle
are needed.

Only fields whose content is actually expanded get the button.  Per plan
§9.2 expansion happens in argv/env/pre-commands (UI layer), Expect ``send``
strings (backend, ``<V:>``/``<GV:>`` only) and macro/cluster-script commands.
It never happens inside the Expect *pattern* (a regex), variable *values*
(expansion is single-pass), the logging filename pattern (a different token
set) or anything else that is passed through verbatim.
"""

from __future__ import annotations

import string
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from gettext import gettext as _
from typing import Any

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402

#: Icon for the insertion button.  Verified present in the default icon
#: themes (``format-text-symbolic`` and friends are not).
ICON_NAME = "input-keyboard-symbolic"

#: Tooltip for the button/icon.
TOOLTIP = _("Insert variable…")


@dataclass(frozen=True)
class TokenChoice:
    """One entry in the insertion menu.

    Attributes:
        token: The exact text inserted into the field.
        detail: Short explanation shown beside the token.
        selection: Optional ``(start, end)`` offsets *relative to the token*
            selecting a placeholder inside it after insertion, so the user
            can type over it.  ``None`` leaves the cursor after the token.
    """

    token: str
    detail: str = ""
    selection: tuple[int, int] | None = field(default=None, compare=False)


@dataclass(frozen=True)
class TokenSection:
    """A titled group of :class:`TokenChoice` items."""

    title: str
    choices: list[TokenChoice]


def _as_mapping(
    variables: Mapping[str, str] | Sequence[Any] | None,
) -> dict[str, str]:
    """Accept either a mapping or a sequence of objects with ``name``/``value``."""
    if not variables:
        return {}
    if isinstance(variables, Mapping):
        return dict(variables)
    return {str(getattr(v, "name", "")): str(getattr(v, "value", "")) for v in variables}


#: The literal values §9.2 expands, with a short explanation for each.
DEFAULT_LITERALS: tuple[tuple[str, str], ...] = (
    ("HOST", _("Host of the connection")),
    ("USER", _("User of the connection")),
    ("UUID", _("UUID of the connection")),
    ("TITLE", _("Name of the connection")),
    ("TYPE", _("Connection type")),
)


def variable_sections(
    variables: Mapping[str, str] | Sequence[Any] | None = None,
    global_variables: Mapping[str, str] | Sequence[Any] | None = None,
    *,
    literals: Mapping[str, str] | Sequence[tuple[str, str]] | None = None,
    backend_only: bool = False,
) -> list[TokenSection]:
    """Build the token catalogue for a field.

    Args:
        variables: Variables in scope for the field (``<V:NAME>``).  A mapping
            of name→value or a sequence of :class:`~pac_manager.core.model.Variable`.
        global_variables: Globals (``<GV:NAME>``), same two shapes.
        literals: Literal tokens (``<HOST>`` …).  ``None`` uses
            :data:`DEFAULT_LITERALS`; an empty mapping suppresses the section.
        backend_only: Restrict to ``<V:>``/``<GV:>`` — the Expect ``send``
            strings are expanded by the backend's simplified expander, which
            resolves nothing else.

    Returns:
        A list of sections; empty sections are omitted.
    """
    sections: list[TokenSection] = []

    var_map = _as_mapping(variables)
    if var_map:
        sections.append(
            TokenSection(
                _("Variables"),
                [
                    TokenChoice(
                        f"<V:{name}>",
                        _("Value: {value}").format(value=value) if value else _("(empty)"),
                    )
                    for name, value in var_map.items()
                ],
            )
        )

    global_map = _as_mapping(global_variables)
    if global_map:
        sections.append(
            TokenSection(
                _("Global variables"),
                [
                    TokenChoice(
                        f"<GV:{name}>",
                        _("Value: {value}").format(value=value) if value else _("(empty)"),
                    )
                    for name, value in global_map.items()
                ],
            )
        )

    if backend_only:
        # The backend resolves <V:NAME> against a dict that also contains the
        # literal names, so offer those as <V:HOST> etc. — but nothing else.
        return sections

    if literals is None:
        literals = DEFAULT_LITERALS
    literal_pairs = list(literals.items()) if isinstance(literals, Mapping) else list(literals)
    if literal_pairs:
        sections.append(
            TokenSection(
                _("Literals"),
                [TokenChoice(f"<{name}>", detail) for name, detail in literal_pairs],
            )
        )

    sections.append(
        TokenSection(
            _("Prompts & commands"),
            [
                TokenChoice("<ASK:Text>", _("Ask the user for text"), (5, 9)),
                TokenChoice("<CMD:command>", _("Run a local command"), (5, 12)),
                TokenChoice("<ENV:NAME>", _("Environment variable"), (5, 9)),
            ],
        )
    )
    sections.append(
        TokenSection(
            _("Control characters"),
            [
                TokenChoice(f"<CTRL_{letter}>", _("Ctrl+{letter}").format(letter=letter))
                for letter in string.ascii_uppercase
            ],
        )
    )
    sections.append(TokenSection(_("Other"), [TokenChoice("<<", _("A literal <"))]))
    return sections


def sections_for_connection(
    connection: Any, config_store: Any, *, backend_only: bool = False
) -> list[TokenSection]:
    """Build the token catalogue for editing *connection*.

    Gathers the variables that are in scope for this connection at connect
    time: its own ``variables``, the ``variables`` of any clusters it belongs
    to, and the global variables.  This mirrors what the expansion context
    resolves (plan §9.1), so the menu offers exactly the names that will work.

    With *backend_only* the catalogue is restricted to ``<V:>``/``<GV:>`` —
    what the backend's simplified expander resolves for Expect ``send``
    strings (plan §9.2).
    """
    variables: dict[str, str] = {v.name: v.value for v in getattr(connection, "variables", [])}

    config = getattr(config_store, "config", None)
    connection_id = getattr(connection, "id", None)
    for cluster in getattr(config, "clusters", []) or []:
        if connection_id is not None and connection_id in (cluster.members or []):
            for var in cluster.variables or []:
                variables.setdefault(var.name, var.value)

    globals_ = {v.name: v.value for v in getattr(config, "global_variables", []) or []}
    return variable_sections(variables, globals_, backend_only=backend_only)


def insert_token(editable: Gtk.Editable, choice: TokenChoice) -> None:
    """Insert *choice* into *editable*, cursor-accurately.

    Replaces the current selection, inserts at the cursor otherwise, and then
    either leaves the cursor after the token or selects the token's
    placeholder (see :attr:`TokenChoice.selection`).  Works for any
    ``Gtk.Editable`` — both ``Gtk.Entry`` and ``Adw.EntryRow`` are.
    """
    # ``get_selection_bounds()`` returns an empty tuple when there is no
    # selection (GTK maps the FALSE return to no out-parameters).
    bounds = editable.get_selection_bounds()
    if len(bounds) == 2 and bounds[1] > bounds[0]:
        editable.delete_selection()
    position = editable.get_position()
    token = choice.token
    editable.insert_text(token, position)
    if choice.selection is not None:
        sel_start, sel_end = choice.selection
        editable.select_region(position + sel_start, position + sel_end)
    else:
        editable.set_position(position + len(token))


def variable_popover(editable: Gtk.Editable, sections: Sequence[TokenSection]) -> Gtk.Popover:
    """Build a scrollable popover listing *sections*; clicking inserts.

    Deliberately **no ``Gio.Action``s** — the popover closes over *editable*,
    so nothing is registered on a window and nothing can leak when a field
    goes away.
    """
    popover = Gtk.Popover(has_arrow=False)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_max_content_height(420)
    scroll.set_propagate_natural_height(True)

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.set_margin_top(8)
    box.set_margin_bottom(8)
    box.set_margin_start(8)
    box.set_margin_end(8)

    for section in sections:
        if not section.choices:
            continue
        title = Gtk.Label(label=section.title, xalign=0)
        title.add_css_class("dim-label")
        title.set_margin_top(6)
        title.set_margin_bottom(2)
        box.append(title)
        for choice in section.choices:
            box.append(_token_button(editable, choice, popover))

    scroll.set_child(box)
    popover.set_child(scroll)
    return popover


def _token_button(editable: Gtk.Editable, choice: TokenChoice, popover: Gtk.Popover) -> Gtk.Button:
    button = Gtk.Button(has_frame=False)
    button.add_css_class("flat")
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    label = Gtk.Label(label=choice.token, xalign=0)
    label.set_wrap(False)
    row.append(label)
    if choice.detail:
        detail = Gtk.Label(label=choice.detail, xalign=1)
        detail.add_css_class("dim-label")
        detail.add_css_class("caption")
        detail.set_hexpand(True)
        row.append(detail)
    button.set_child(row)

    def on_clicked(_button: Gtk.Button) -> None:
        insert_token(editable, choice)
        popover.popdown()
        editable.grab_focus()

    button.connect("clicked", on_clicked)
    return button


def attach_variable_icon(entry: Gtk.Entry, sections: Sequence[TokenSection]) -> None:
    """Add the insertion icon to a ``Gtk.Entry`` (activatable secondary icon).

    ``Gtk.Entry`` has no suffix-widget API, so the icon is the only option
    here; ``Adw.EntryRow`` fields use :func:`variable_menu_button` instead.
    """
    entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, ICON_NAME)
    entry.set_icon_activatable(Gtk.EntryIconPosition.SECONDARY, True)
    entry.set_icon_tooltip_text(Gtk.EntryIconPosition.SECONDARY, TOOLTIP)

    popover = variable_popover(entry, sections)
    popover.set_parent(entry)

    def on_icon_press(_entry: Gtk.Entry, position: Gtk.EntryIconPosition, _event: Any) -> None:
        if position == Gtk.EntryIconPosition.SECONDARY:
            popover.popup()

    entry.connect("icon-press", on_icon_press)


def variable_menu_button(
    editable: Gtk.Editable, sections: Sequence[TokenSection]
) -> Gtk.MenuButton:
    """Return a ``Gtk.MenuButton`` for ``Adw.EntryRow.add_suffix``.

    The button opens the same popover as :func:`attach_variable_icon`; the
    caller adds it to the row with ``row.add_suffix(button)``.
    """
    button = Gtk.MenuButton(icon_name=ICON_NAME, tooltip_text=TOOLTIP, has_frame=False)
    button.set_valign(Gtk.Align.CENTER)
    button.set_popover(variable_popover(editable, sections))
    return button


__all__ = [
    "DEFAULT_LITERALS",
    "ICON_NAME",
    "TOOLTIP",
    "TokenChoice",
    "TokenSection",
    "attach_variable_icon",
    "insert_token",
    "sections_for_connection",
    "variable_menu_button",
    "variable_popover",
    "variable_sections",
]
