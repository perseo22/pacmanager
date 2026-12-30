"""Tests for the tab/pane architecture and session restore (proposal #2).

Regression guards for the double-controller bug: ``append_page("terminal")``
used to create a second, detached PaneController while the factory's
controller owned the displayed widget — sessions attached to the invisible
one, splits operated on a detached tree, and the user saw empty terminals.

Widget tests require a display, per plan §13.4.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui import tab_view as tab_view_module  # noqa: E402
from pac_manager.ui.tab_view import TabViewManager  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


def _make_manager(config_store: ConfigStore | None = None) -> TabViewManager:
    tab_view = Adw.TabView()
    tab_bar = Adw.TabBar()
    tab_bar.set_view(tab_view)
    return TabViewManager(tab_view=tab_view, tab_bar=tab_bar, config_store=config_store)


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
def test_closing_root_child_keeps_remaining_panes_displayed(adw_initialized: None) -> None:
    """Closing the initial (root-child) pane keeps siblings in the container.

    Regression (desktop report 2026-12-30): in a split tab, closing the first
    pane made every other pane vanish with the tab looking empty (their
    sessions kept running until the window closed). ``close_leaf`` replaced
    the root with the sibling node and only called ``unparent()`` on the
    sibling widget; the discarded Gtk.Paned kept a stale child pointer and
    yanked the whole surviving split out of the page when it was finalized.
    """
    import gc

    from gi.repository import GLib

    def pump() -> None:
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)

    tm = _make_manager()
    page = tm.append_page("terminal")
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None
    assert tm.split_right() is True  # H[leaf1, leaf2]
    assert tm.split_right() is True  # H[leaf1, H[leaf2, leaf3]]
    leaf1, leaf2, leaf3 = ctrl.leaves
    container = ctrl.widget.get_parent()
    assert isinstance(container, Gtk.Box)

    # Close the first / initial pane (a child of the root Paned whose sibling
    # is the nested split).
    assert ctrl.close_leaf(leaf1) is True
    pump()
    gc.collect()
    pump()

    assert container.get_first_child() is ctrl.widget
    assert ctrl.leaves == [leaf2, leaf3]
    for leaf in (leaf2, leaf3):
        assert leaf.terminal is not None
        assert leaf.terminal.get_parent() is not None
        assert _has_ancestor(leaf.terminal, container), "surviving pane left the page"

    # And the common two-pane case: closing the root-child leaf promotes the
    # sibling terminal itself; it must stay in the container too.
    assert ctrl.close_leaf(leaf3) is True
    pump()
    gc.collect()
    pump()
    assert container.get_first_child() is ctrl.widget
    assert ctrl.leaves == [leaf2]
    assert leaf2.terminal is not None
    assert _has_ancestor(leaf2.terminal, container)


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


# --------------------------------------------------------------------------
# Session save / restore round-trip
# --------------------------------------------------------------------------


def _make_store(tmp_path: Path, *, restore: bool = True) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.restore_last_session = restore
    return store


@needs_display
def test_session_roundtrip_preserves_titles_and_layout(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saved tabs (including a split) come back with titles and live trees."""
    session_file = tmp_path / "session.json"
    monkeypatch.setattr(tab_view_module, "SESSION_FILE", session_file)
    store = _make_store(tmp_path)

    # -- save side --
    tm1 = _make_manager(store)
    tm1.append_page("placeholder").set_title("Welcome")  # skipped on save
    p1 = tm1.append_page("terminal")
    p1.set_title("Tab One")
    p1.set_tooltip("one@example.com")
    ctrl1 = tm1.get_pane_controller(p1)
    assert ctrl1 is not None
    tm1.split_right()  # two leaves in tab one
    p2 = tm1.append_page("terminal")
    p2.set_title("Tab Two")

    tm1.save_session("test")
    assert session_file.exists()
    data = json.loads(session_file.read_text())
    assert data["version"] == 2
    assert len(data["windows"]) == 1
    assert data["windows"][0]["window_id"] == "test"
    assert len(data["windows"][0]["tabs"]) == 2  # Welcome placeholder skipped
    assert data["windows"][0]["tabs"][0]["title"] == "Tab One"
    assert data["windows"][0]["tabs"][0]["layout"]["type"] == "split"

    # -- restore side --
    tm2 = _make_manager(store)
    tm2.append_page("placeholder").set_title("Welcome")
    tm2.restore_session("test")

    view = tm2._tab_view
    assert view.get_n_pages() == 2  # Welcome closed, two tabs restored
    titles = [view.get_nth_page(i).get_title() for i in range(view.get_n_pages())]
    assert titles == ["Tab One", "Tab Two"]

    restored_ctrl = tm2.get_pane_controller(view.get_nth_page(0))
    assert restored_ctrl is not None
    assert len(restored_ctrl.get_all_terminals()) == 2  # split preserved
    assert isinstance(restored_ctrl.widget, Gtk.Paned)
    container = restored_ctrl.widget.get_parent()
    assert isinstance(container, Gtk.Box)
    for terminal in restored_ctrl.get_all_terminals():
        assert _has_ancestor(terminal, container)

    second_ctrl = tm2.get_pane_controller(view.get_nth_page(1))
    assert second_ctrl is not None
    assert len(second_ctrl.get_all_terminals()) == 1


@needs_display
def test_save_session_writes_empty_when_no_terminal_tabs(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fully-placeholder session saves an empty tab list (no stale restore)."""
    session_file = tmp_path / "session.json"
    monkeypatch.setattr(tab_view_module, "SESSION_FILE", session_file)
    store = _make_store(tmp_path)

    tm = _make_manager(store)
    tm.append_page("placeholder").set_title("Welcome")
    tm.save_session("test")

    data = json.loads(session_file.read_text())
    assert data["version"] == 2
    assert len(data["windows"]) == 1
    assert data["windows"][0]["window_id"] == "test"
    assert data["windows"][0]["tabs"] == []


@needs_display
def test_save_session_noop_when_restore_disabled(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_file = tmp_path / "session.json"
    monkeypatch.setattr(tab_view_module, "SESSION_FILE", session_file)
    store = _make_store(tmp_path, restore=False)

    tm = _make_manager(store)
    tm.append_page("terminal")
    tm.save_session("test")

    assert not session_file.exists()


@needs_display
def test_restore_invokes_hook_per_leaf_with_connection(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leaf connection ids survive the round-trip and reach the restore hook."""
    session_file = tmp_path / "session.json"
    monkeypatch.setattr(tab_view_module, "SESSION_FILE", session_file)
    store = _make_store(tmp_path)

    tm1 = _make_manager(store)
    tm1.connection_for_terminal = lambda terminal: "cid-42"
    p1 = tm1.append_page("terminal")
    p1.set_title("Split Tab")
    ctrl1 = tm1.get_pane_controller(p1)
    assert ctrl1 is not None
    tm1.split_right()
    tm1.save_session("test")

    data = json.loads(session_file.read_text())
    connections = data["windows"][0]["tabs"][0].get("connections", {})
    assert len(connections) == 2  # one entry per leaf
    assert set(connections.values()) == {"cid-42"}

    calls: list[tuple[str, str]] = []
    tm2 = _make_manager(store)
    tm2.on_restore_leaf = lambda page, leaf, cid: calls.append((leaf.id, cid))
    tm2.restore_session("test")

    assert len(calls) == 2
    assert {cid for _lid, cid in calls} == {"cid-42"}
    # Leaf ids are preserved across the round-trip.
    restored_ctrl = tm2.get_pane_controller(tm2._tab_view.get_nth_page(0))
    assert restored_ctrl is not None
    assert {leaf.id for leaf in restored_ctrl.leaves} == {lid for lid, _ in calls}


@needs_display
def test_restore_tab_without_layout_falls_back_to_terminal(
    adw_initialized: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy/corrupt entries (no layout) restore as bare terminal tabs."""
    session_file = tmp_path / "session.json"
    data = {"version": 2, "windows": [{"window_id": "test", "tabs": [{"title": "Legacy"}]}]}
    session_file.write_text(json.dumps(data))
    monkeypatch.setattr(tab_view_module, "SESSION_FILE", session_file)
    store = _make_store(tmp_path)

    tm = _make_manager(store)
    tm.restore_session("test")

    view = tm._tab_view
    assert view.get_n_pages() == 1
    page = view.get_nth_page(0)
    assert page is not None
    assert page.get_title() == "Legacy"
    ctrl = tm.get_pane_controller(page)
    assert ctrl is not None
    assert len(ctrl.get_all_terminals()) == 1


# --------------------------------------------------------------------------
# Split panes get a live session (proposal #9)
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PACManagerSplitTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


@needs_display
def test_split_attaches_session_to_new_leaf(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_on_split`` must hand the NEW leaf to the session-attach hook.

    Regression guard for proposal #9: a manual split used to leave the new
    pane a bare terminal with no backend (dead). The hook is spied here so
    the test stays process-free; the live-session behaviour is covered by
    /tmp/opencode/split-e2e.py.
    """
    store = ConfigStore(tmp_path / "pac.yml")
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        tm = window._tab_manager
        assert tm is not None
        page = tm.append_page("terminal")  # selected by append_page
        ctrl = tm.get_pane_controller(page)
        assert ctrl is not None
        assert len(ctrl.get_all_terminals()) == 1

        attached: list[tuple[Any, Any, str | None]] = []
        monkeypatch.setattr(
            window,
            "_attach_session_to_leaf",
            lambda tab_page, leaf, connection_id: attached.append((tab_page, leaf, connection_id)),
        )

        window._on_split(horizontal=True)

        # The split happened and the new leaf is focused.
        assert len(ctrl.get_all_terminals()) == 2
        assert ctrl.focused_leaf is not None
        assert ctrl.focused_leaf.terminal is not None
        # The attach hook ran exactly once, on the new (focused) leaf, with no
        # prior connection (the bare pane had no session) -> local-shell path.
        assert len(attached) == 1
        attached_page, attached_leaf, attached_conn = attached[0]
        assert attached_page is page
        assert attached_leaf is ctrl.focused_leaf
        assert attached_conn is None
    finally:
        window.destroy()


# ---------------------------------------------------------------------------
# "Connecting…" feedback (the tab spinner alone was too easy to miss)
# ---------------------------------------------------------------------------


@needs_display
def test_connecting_overlay_show_hide(adw_initialized: None) -> None:
    """TerminalWidget.show_connecting()/hide_connecting() toggle the overlay."""
    from pac_manager.ui.terminal import TerminalWidget

    tw = TerminalWidget()
    assert tw._connecting_overlay.get_visible() is False
    tw.show_connecting()
    assert tw._connecting_overlay.get_visible() is True
    tw.hide_connecting()
    assert tw._connecting_overlay.get_visible() is False


@needs_display
def test_set_tab_loading_drives_terminal_connecting_overlay(
    application: Adw.Application, tmp_path: Path
) -> None:
    """``_set_tab_loading`` shows/hides the terminal's "Connecting…" overlay.

    The overlay is the visible connect feedback in the content area; the tab
    spinner alone was reported as invisible by the user. This pins the wiring
    from the central connect-state hook to the terminal widget.
    """
    store = ConfigStore(tmp_path / "pac.yml")
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        tm = window._tab_manager
        assert tm is not None
        page = tm.append_page("terminal")  # selected by append_page
        terminal = tm.get_focused_terminal()
        assert terminal is not None

        # Hidden before connecting…
        assert terminal._connecting_overlay.get_visible() is False
        # …shown while connecting…
        window._set_tab_loading(page, True)
        assert terminal._connecting_overlay.get_visible() is True
        # …and hidden again on first output / end / error.
        window._set_tab_loading(page, False)
        assert terminal._connecting_overlay.get_visible() is False
    finally:
        window.destroy()
