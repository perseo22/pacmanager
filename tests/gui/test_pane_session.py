"""Tests for the tab/pane architecture and session restore (proposal #2).

Regression guards for the double-controller bug: ``append_page("terminal")``
used to create a second, detached PaneController while the factory's
controller owned the displayed widget — sessions attached to the invisible
one, splits operated on a detached tree, and the user saw empty terminals.

Widget tests require a display, per plan §13.4.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager.ui.tab_view import TabViewManager  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


def _make_manager() -> TabViewManager:
    tab_view = Adw.TabView()
    tab_bar = Adw.TabBar()
    tab_bar.set_view(tab_view)
    return TabViewManager(tab_view=tab_view, tab_bar=tab_bar, config_store=None)


def _has_ancestor(widget: Gtk.Widget, ancestor: Gtk.Widget) -> bool:
    """True if *ancestor* is in *widget*'s parent chain."""
    parent = widget.get_parent()
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.get_parent()
    return False


# --------------------------------------------------------------------------
# Single controller owns the displayed widget
# --------------------------------------------------------------------------


@needs_display
def test_terminal_page_controller_widget_is_in_tree(adw_initialized: None) -> None:
    """The registered controller's widget must live in the widget tree.

    Regression: a second, detached PaneController used to be registered
    while the factory's controller owned the displayed widget.
    """
    tm = _make_manager()
    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None

    widget = ctrl.widget
    assert widget is not None
    # In the tree: parented to the page's display container (a Gtk.Box).
    parent = widget.get_parent()
    assert parent is not None
    assert isinstance(parent, Gtk.Box)

    # Adw.TabView keeps the previous selection on append, but pane actions
    # act on the selected page — the new page must be selected.
    assert tm._tab_view.get_selected_page() is page


@needs_display
def test_append_page_selects_new_page(adw_initialized: None) -> None:
    tm = _make_manager()
    first = tm.append_page("placeholder")
    assert tm._tab_view.get_selected_page() is first
    second = tm.append_page("terminal")
    assert tm._tab_view.get_selected_page() is second


# --------------------------------------------------------------------------
# Splits keep every terminal displayed
# --------------------------------------------------------------------------


@needs_display
def test_split_right_keeps_terminals_in_tree(adw_initialized: None) -> None:
    """After a split the root is a Paned in the container, both terminals inside it.

    Regression: ``_build_split_widget`` reparented the old root widget into
    the new Paned without the page knowing, leaving the tab empty.
    """
    tm = _make_manager()
    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None

    assert tm.split_right() is True

    root = ctrl.widget
    assert isinstance(root, Gtk.Paned)
    container = root.get_parent()
    assert isinstance(container, Gtk.Box)

    terminals = ctrl.get_all_terminals()
    assert len(terminals) == 2
    for terminal in terminals:
        assert terminal.get_parent() is not None
        assert _has_ancestor(terminal, container)


@needs_display
def test_split_down_then_close_pane_restores_single_terminal(adw_initialized: None) -> None:
    """Closing the focused pane reparents the sibling back into the container."""
    tm = _make_manager()
    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None

    assert tm.split_down() is True
    assert isinstance(ctrl.widget, Gtk.Paned)

    assert tm.close_pane() is True
    # Root is a single terminal again, displayed in the container.
    root = ctrl.widget
    assert not isinstance(root, Gtk.Paned)
    container = root.get_parent()
    assert isinstance(container, Gtk.Box)
    assert len(ctrl.get_all_terminals()) == 1
    assert _has_ancestor(ctrl.get_all_terminals()[0], container)


# --------------------------------------------------------------------------
# Duplicate rebuilds the layout in the displayed tree
# --------------------------------------------------------------------------


@needs_display
def test_duplicate_tab_rebuilds_layout_in_tree(adw_initialized: None) -> None:
    """Duplicating a split tab yields a second live tree, originals untouched.

    Regression: the old code swapped private controller state after
    appending, leaving the displayed widget orphaned (empty terminal) and
    the deserialized tree detached.
    """
    tm = _make_manager()
    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None
    assert tm.split_right() is True
    original_terminals = set(id(t) for t in ctrl.get_all_terminals())

    new_page = tm.duplicate_current_tab()
    assert new_page is not None
    assert new_page is not page

    new_ctrl = tm.get_pane_controller(new_page)
    assert new_ctrl is not None
    assert len(new_ctrl.get_all_terminals()) == 2
    assert isinstance(new_ctrl.widget, Gtk.Paned)

    # Every terminal of the duplicate is displayed (no orphan empty page).
    container = new_ctrl.widget.get_parent()
    assert isinstance(container, Gtk.Box)
    for terminal in new_ctrl.get_all_terminals():
        assert _has_ancestor(terminal, container)
        # A genuinely new terminal, not a reparented original.
        assert id(terminal) not in original_terminals

    # Original tab untouched.
    assert len(ctrl.get_all_terminals()) == 2
    original_container = ctrl.widget.get_parent()
    assert isinstance(original_container, Gtk.Box)
    for terminal in ctrl.get_all_terminals():
        assert _has_ancestor(terminal, original_container)
