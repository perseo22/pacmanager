"""Command palette: search over actions, connections and clusters (proposal #1).

ADR-006 anticipated a Ctrl+K-style palette; the action registry
(:mod:`pac_manager.ui.actions`) exposes every operation, so the palette is a
thin search UI over ``ALL_ACTIONS`` plus the configured connections/clusters.
Ctrl+K is already taken by Quick Connect, so the palette binds Ctrl+Shift+P.

The dialog is deliberately dumb: the caller (the window) builds the
:class:`PaletteItem` list — it owns the action registry and the config store —
and receives the chosen item through ``on_activate``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pac_manager.ui.dialog_utils import (  # noqa: E402
    COMPACT_WINDOW_HEIGHT,
    COMPACT_WINDOW_WIDTH,
    close_on_escape,
    wrap_with_headerbar,
)


@dataclass(frozen=True)
class PaletteItem:
    """One selectable row of the command palette.

    Attributes:
        label: Primary row text (action label or entity name).
        kind: Section the item belongs to: ``"action"``, ``"connection"`` or
            ``"cluster"``. Unknown kinds are ignored when building.
        payload: Action name (fully qualified, e.g. ``"win.copy"``) or the
            entity id for connections/clusters.
        subtitle: Secondary row text (tooltip, host, …).
        accelerator: Human-readable shortcut hint, if any.
    """

    label: str
    kind: str
    payload: str
    subtitle: str = ""
    accelerator: str = ""


#: Section headers in display order, keyed by :attr:`PaletteItem.kind`.
_SECTIONS: tuple[tuple[str, str], ...] = (
    ("action", _("Actions")),
    ("connection", _("Connections")),
    ("cluster", _("Clusters")),
)


class CommandPaletteDialog(Adw.Window):  # type: ignore[misc]
    """Search-over-commands window.

    Typing filters by label/subtitle substring; Up/Down move the selection,
    Enter (or a click) activates it. Activation closes the window first and
    then invokes ``on_activate`` so the action's own windows/dialogs are not
    blocked. Like every content window it is independent (non-modal,
    non-transient) so it gets the same title-bar controls as the rest.
    """

    def __init__(
        self,
        *,
        parent: Gtk.Window,
        items: list[PaletteItem],
        on_activate: Callable[[PaletteItem], None],
    ) -> None:
        super().__init__()
        self._items = list(items)
        self._on_activate = on_activate
        # Parallel arrays for the currently displayed selectable rows.
        self._rows: list[Gtk.ListBoxRow] = []
        self._row_items: list[PaletteItem] = []
        self._selected = 0

        # *parent* is accepted for API compatibility only: the palette is an
        # independent window (transient/modal windows lose maximize/minimize).
        self.set_default_size(COMPACT_WINDOW_WIDTH, COMPACT_WINDOW_HEIGHT)
        self.set_title(_("Command Palette"))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        wrap_with_headerbar(self, box)

        self._search = Gtk.SearchEntry()
        self._search.set_placeholder_text(_("Type a command or connection…"))
        self._search.set_margin_top(12)
        self._search.set_margin_bottom(6)
        self._search.set_margin_start(12)
        self._search.set_margin_end(12)
        box.append(self._search)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box.append(scrolled)

        self._list = Gtk.ListBox()
        self._list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        scrolled.set_child(self._list)

        self._search.connect("search-changed", self._on_search_changed)
        self._list.connect("row-activated", self._on_row_activated)

        # The search entry keeps focus while the palette is open, so arrow
        # keys and Enter are intercepted here and drive the list selection.
        # CAPTURE phase is essential: Gtk.SearchEntry's default handler consumes
        # Enter (it emits "activate"), so a bubble-phase controller never sees
        # it and the selected item was never run. Capture fires before the
        # entry, so Enter/Up/Down/Esc reach us first (verified under Xvfb).
        key_controller = Gtk.EventControllerKey.new()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect("key-pressed", self._on_key_pressed)
        self._search.add_controller(key_controller)

        click = Gtk.GestureClick.new()
        click.connect("released", self._on_list_clicked)
        self._list.add_controller(click)

        self._rebuild("")
        close_on_escape(self)
        # Like a popover, dismiss the palette when it loses focus (clicking
        # another window or switching away).
        self._was_active = bool(self.get_property("is-active"))
        self.connect("notify::is-active", self._on_active_changed)

    def _on_active_changed(self, *_args: object) -> None:
        active = bool(self.get_property("is-active"))
        if self._was_active and not active and self.get_visible():
            self.close()
        self._was_active = active

    # -- building -----------------------------------------------------------

    def _rebuild(self, query: str) -> None:
        """Repopulate the list for *query*; empty query shows everything."""
        while self._list.get_first_child() is not None:
            self._list.remove(self._list.get_first_child())
        self._rows = []
        self._row_items = []
        q = query.strip().lower()

        by_kind: dict[str, list[PaletteItem]] = {kind: [] for kind, _ in _SECTIONS}
        for item in self._items:
            if item.kind not in by_kind:
                continue
            if q and q not in item.label.lower() and q not in item.subtitle.lower():
                continue
            by_kind[item.kind].append(item)

        for kind, header_text in _SECTIONS:
            items = by_kind[kind]
            if not items:
                continue
            header = Gtk.ListBoxRow()
            header.set_selectable(False)
            label = Gtk.Label(label=header_text)
            label.set_xalign(0.0)
            label.add_css_class("heading")
            label.set_margin_top(8)
            label.set_margin_bottom(2)
            label.set_margin_start(12)
            header.set_child(label)
            self._list.append(header)

            for item in items:
                row = Adw.ActionRow()
                row.set_title(item.label)
                if item.subtitle:
                    row.set_subtitle(item.subtitle)
                if item.accelerator:
                    accel = Gtk.Label(label=item.accelerator)
                    accel.add_css_class("dim-label")
                    row.add_suffix(accel)
                self._list.append(row)
                self._rows.append(row)
                self._row_items.append(item)

        self._selected = 0
        self._update_selection()

    # -- interaction ----------------------------------------------------------

    def _update_selection(self) -> None:
        if 0 <= self._selected < len(self._rows):
            self._list.select_row(self._rows[self._selected])

    def _move(self, delta: int) -> None:
        if not self._rows:
            return
        self._selected = (self._selected + delta) % len(self._rows)
        self._update_selection()

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        self._rebuild(self._search.get_text())

    def _on_key_pressed(
        self,
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: int,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if keyval == Gdk.KEY_Down:
            self._move(1)
            return True
        if keyval == Gdk.KEY_Up:
            self._move(-1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._activate_selected()
            return True
        return False

    def _activate_selected(self) -> None:
        if 0 <= self._selected < len(self._rows):
            self._activate_item(self._rows[self._selected])

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        # Keyboard activation when a row itself holds focus.
        self._activate_item(row)

    def _on_list_clicked(
        self,
        _gesture: Gtk.GestureClick,
        _n_press: int,
        x: float,
        y: float,
    ) -> None:
        row = self._list.get_row_at_y(int(y))
        if row is not None and row.get_selectable():
            self._activate_item(row)

    def _activate_item(self, row: Gtk.ListBoxRow) -> None:
        try:
            index = self._rows.index(row)
        except ValueError:
            return  # header row or stale reference
        item = self._row_items[index]
        # Close first: the action may open its own dialogs/windows, and
        # closing keeps the palette from floating over them.
        self.destroy()
        self._on_activate(item)
