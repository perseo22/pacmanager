"""Reusable widgets shared by the PAC Manager windows and editors."""

from __future__ import annotations

from collections.abc import Iterator

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk  # noqa: E402


def set_placeholder(widget: Gtk.Widget, text: str) -> None:
    """Show *text* as a placeholder when the widget supports one.

    ``Gtk.Entry``, ``Gtk.SearchEntry`` and friends have
    ``set_placeholder_text()``; ``Adw.EntryRow`` and ``Gtk.TextView`` do not.
    For those, fall back to a tooltip so the hint is still discoverable.
    """
    setter = getattr(widget, "set_placeholder_text", None)
    if setter is not None:
        setter(text)
    else:
        widget.set_tooltip_text(text)


def iter_children(widget: Gtk.Widget) -> Iterator[Gtk.Widget]:
    """Yield the children of *widget* (GTK4 has no ``get_children()``)."""
    child = widget.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        yield child
        child = nxt


def clear_children(widget: Gtk.Widget) -> None:
    """Remove every child of a container widget."""
    child = widget.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        widget.remove(child)
        child = nxt


def clear_string_list(model: Gtk.StringList) -> None:
    """Remove every item from *model*.

    ``Gtk.StringList`` has no ``remove_all()``; remove from the end so the
    bound views update incrementally.
    """
    while model.get_n_items() > 0:
        model.remove(model.get_n_items() - 1)


__all__ = ["clear_children", "clear_string_list", "iter_children", "set_placeholder"]
