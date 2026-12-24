"""Helpers for the libadwaita 1.6+ dialog API.

In libadwaita 1.6 :class:`Adw.Dialog` stopped being a ``Gtk.Window`` and became
an ``Adw.Widget``.  As a result the window-style methods
``set_transient_for()``, ``set_modal()`` and ``set_default_size()`` are gone:
a dialog is parented when it is presented and its size is expressed as a
content size.  These helpers keep the rest of the UI code free of that detail.
"""

from __future__ import annotations

from collections.abc import Sequence
from gettext import gettext as _

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pac_manager.ui.variable_insert import TokenSection, attach_variable_icon  # noqa: E402

# ---------------------------------------------------------------------------
# Content-window sizes
# ---------------------------------------------------------------------------
#
# Every content window (editors, Preferences, Diagnostics, PCC, Pipe Output,
# Import Wizard, the recording browser) is an independent, resizable
# ``Adw.Window`` wearing the shared chrome from ``wrap_with_headerbar``, so
# they should all open at a size that shows their content without the user
# having to resize first.
#
# The field-heavy ones used to open at 600 px wide — the connection and group
# editors and Preferences were cramped — so the whole set was widened together
# and kept consistent rather than tuned window by window.
#: Standard content window: roomy enough for a preferences page or a list.
CONTENT_WINDOW_WIDTH = 900
CONTENT_WINDOW_HEIGHT = 640

#: Long forms (the connection and group editors) need more height than width.
TALL_CONTENT_WINDOW_HEIGHT = 780

#: Wide grids (Power Cluster Controller, tab overview) need more width.
WIDE_CONTENT_WINDOW_WIDTH = 1060
WIDE_CONTENT_WINDOW_HEIGHT = 680

#: A command palette should stay compact and unobtrusive.
COMPACT_WINDOW_WIDTH = 640
COMPACT_WINDOW_HEIGHT = 480


def configure_dialog(dialog: Adw.Dialog, width: int = 0, height: int = 0) -> None:
    """Apply the default content size to an ``Adw.Dialog``.

    Zero or negative values are ignored, mirroring ``set_default_size(-1, -1)``.
    """
    if width > 0:
        dialog.set_content_width(width)
    if height > 0:
        dialog.set_content_height(height)


#: Keep-alive for every dialog presented through :func:`present_dialog`.
#:
#: An ``Adw.Dialog`` that only exists as a local variable can be garbage-
#: collected while still open: Python's cyclic GC collects the
#: dialog↔its-own-callbacks cycle and destroys the window underneath the
#: user (the occasional "my dialog vanished" glitch). This set holds a strong
#: reference until the dialog emits ``closed``. Dialogs presented directly
#: (``dialog.present(...)``) bypass this and need their own keep-alive.
_PRESENTED_DIALOGS: set[Adw.Dialog] = set()


def present_dialog(dialog: Adw.Dialog, parent: Gtk.Widget | None = None) -> None:
    """Present *dialog*, attaching it to *parent* when one is available.

    The dialog is kept alive against GC until it closes (see
    ``_PRESENTED_DIALOGS``).
    """
    _PRESENTED_DIALOGS.add(dialog)

    def _forget(_closed: Adw.Dialog) -> None:
        _PRESENTED_DIALOGS.discard(dialog)

    dialog.connect("closed", _forget)
    if parent is not None:
        dialog.present(parent)
    else:
        dialog.present()


def alert_dialog(
    heading: str,
    body: str,
    responses: Sequence[tuple[str, str]],
    *,
    suggested_response: str | None = None,
    close_response: str | None = None,
    destructive_response: str | None = None,
) -> Adw.AlertDialog:
    """Create an ``Adw.AlertDialog`` with modern API (libadwaita 1.10+).

    Replaces the deprecated ``set_default_response`` plus the manual
    ``add_response`` + ``set_response_appearance`` boilerplate.  Responses are
    added *before* their appearances are set: libadwaita asserts that
    ``set_response_appearance`` targets an existing response.

    Args:
        heading: Dialog heading (shown in bold).
        body: Dialog body text (markup not parsed; escape if needed).
        responses: ``(response_id, label)`` pairs to add, in display order.
        suggested_response: Response ID to mark as suggested (Enter activates it).
        close_response: Response ID to emit when dialog is closed (Escape, X).
        destructive_response: Response ID to style as destructive.

    Returns:
        Configured ``Adw.AlertDialog`` (not presented; caller must present it).

    Note:
        There is no ``cancel_response`` here on purpose. libadwaita's
        ``Adw.ResponseAppearance`` only has DEFAULT / SUGGESTED / DESTRUCTIVE —
        there is no "cancel" appearance — so a previous ``cancel_response``
        parameter referenced a non-existent ``Adw.ResponseAppearance.CANCEL``
        and raised ``AttributeError`` for every caller that passed it (the
        connection editor's Reveal-password dialog). A response that should
        simply dismiss the dialog is a normal (DEFAULT) response wired to
        ``close_response``.
    """
    dialog = Adw.AlertDialog.new(heading, body)

    for response_id, label in responses:
        dialog.add_response(response_id, label)

    if suggested_response is not None:
        dialog.set_response_appearance(suggested_response, Adw.ResponseAppearance.SUGGESTED)
    if destructive_response is not None:
        dialog.set_response_appearance(destructive_response, Adw.ResponseAppearance.DESTRUCTIVE)
    if close_response is not None:
        dialog.set_close_response(close_response)

    return dialog


def wrap_with_headerbar(window: Adw.Window, content: Gtk.Widget) -> Adw.HeaderBar:
    """Give *window* the app's standard title bar and install *content*.

    ``Adw.Window.set_content()`` on its own puts the widget directly into
    the window with no client-side decorations: GTK4/Wayland has no
    server-side title bar, so there would be no border, drag area, title,
    or close/minimize/maximize buttons.  Wrapping *content* in an
    ``Adw.ToolbarView`` with a top ``Adw.HeaderBar`` supplies the standard
    libadwaita chrome.

    Every content window goes through here so the title bar has the same
    height, padding, title style and window-control buttons everywhere.
    The ``pac-window`` CSS class opts the window into the shared chrome
    rules in ``pac-manager.css``.  Returns the header bar for windows that
    need to pack extra header widgets.

    Windows passed here must be non-modal and not transient-for another
    window: libadwaita shows only a close button (no minimize/maximize) on
    modal or transient title bars.
    """
    window.add_css_class("pac-window")
    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.set_show_title(True)
    toolbar.add_top_bar(header)
    toolbar.set_content(content)
    window.set_content(toolbar)
    return header


def close_on_escape(window: Gtk.Window) -> Gtk.EventControllerKey:
    """Close *window* when Escape is pressed.

    Plain ``Gtk.Window``/``Adw.Window`` content windows have no built-in
    Escape handling (unlike ``Adw.Dialog``/``Adw.AlertDialog``, which close on
    Escape and on clicking the dimming).  The controller runs in the capture
    phase so Escape still closes the window when a focused child would
    otherwise consume it (for example a ``Gtk.SearchEntry`` clearing text).
    """
    controller = Gtk.EventControllerKey.new()
    controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def _on_key_pressed(
        _controller: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: int,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            window.close()
            return True
        return False

    controller.connect("key-pressed", _on_key_pressed)
    window.add_controller(controller)
    # Keep the Python wrapper alive; signal closures live on it.
    window._escape_controller = controller
    return controller


def show_row_error(row: Adw.PreferencesRow, message: str) -> None:
    """Mark *row* as carrying a validation error.

    libadwaita's ``EntryRow`` has no error API, so this is best-effort: the
    row gets the ``error`` style class (styled red in ``pac-manager.css``)
    and the message is exposed as a tooltip. Validation state itself is
    tracked by the caller (e.g. save-button sensitivity).
    """
    row.add_css_class("error")
    row.set_tooltip_text(message)


def clear_row_error(row: Adw.PreferencesRow) -> None:
    """Remove the error marking applied by :func:`show_row_error`."""
    row.remove_css_class("error")
    row.set_tooltip_text("")


class EntryDialog(Adw.AlertDialog):  # type: ignore[misc]
    """Single-line text prompt.

    Replaces the ``Adw.EntryDialog`` that was removed from libadwaita.  The
    constructor keeps the old ``new(parent, title, body, initial)`` shape and
    the returned object exposes :meth:`get_text` like the old class did.

    The standard ``cancel``/``ok`` responses are added by the constructor
    (every caller added exactly those two), so callers must NOT add them
    again — and responses exist before any appearance is set, which
    libadwaita asserts.
    """

    __gtype_name__ = "PacManagerEntryDialog"

    def __init__(
        self,
        title: str,
        body: str,
        initial: str = "",
        parent: Gtk.Widget | None = None,
        *,
        default_response: str | None = None,
        close_response: str | None = None,
        tokens: Sequence[TokenSection] | None = None,
    ) -> None:
        super().__init__()
        self._parent = parent
        self._entry = Gtk.Entry()
        self._entry.set_text(initial)
        self._entry.set_activates_default(True)
        self._entry.set_hexpand(True)
        if tokens:
            # P5-13: this prompt's text accepts <V:>… tokens, so offer the
            # ones actually in scope (plan §9.1/§9.2).
            attach_variable_icon(self._entry, tokens)
        self.set_title(title)
        self.set_body(body)
        self.set_extra_child(self._entry)

        self.add_response("cancel", _("Cancel"))
        self.add_response("ok", _("OK"))
        if default_response is not None:
            self.set_response_appearance(default_response, Adw.ResponseAppearance.SUGGESTED)
        if close_response is not None:
            self.set_close_response(close_response)

    @classmethod
    def new(
        cls,
        parent: Gtk.Widget | None,
        title: str,
        body: str,
        initial: str = "",
        *,
        default_response: str | None = None,
        close_response: str | None = None,
        tokens: Sequence[TokenSection] | None = None,
    ) -> EntryDialog:
        """Create a prompt with the historical ``Adw.EntryDialog.new`` signature."""
        return cls(
            title,
            body,
            initial,
            parent,
            default_response=default_response,
            close_response=close_response,
            tokens=tokens,
        )

    def get_text(self) -> str:
        """Return the currently entered text."""
        return str(self._entry.get_text())

    def present(self, parent: Gtk.Widget | None = None) -> None:
        """Present the prompt, reusing the parent given at construction time."""
        super().present(parent if parent is not None else self._parent)


__all__ = [
    "EntryDialog",
    "clear_row_error",
    "close_on_escape",
    "configure_dialog",
    "present_dialog",
    "show_row_error",
    "wrap_with_headerbar",
]
