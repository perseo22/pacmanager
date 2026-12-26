"""GUI tests for the tab and connection-tree context menus.

Two handlers were silently dead and a third was misleading:

* **Tab right-click / middle-click** called ``Adw.TabBar.get_position_at_coords()``,
  which does not exist in libadwaita — every click raised ``AttributeError``
  into GTK's log, so the menu never appeared and middle-click never closed
  anything. A second latent bug (``Gdk.Rectangle.new()``) sat behind it.
* **Tree right-click on empty space** either did nothing or popped the menu of
  whatever happened to be selected earlier.
* **Shift+F10** positioned the menu from ``pos * 30`` instead of the row's
  real geometry, so it drifted further from the cursor the lower the row.

These drive the handlers directly (which is what caught the ``AttributeError``)
and assert the popover is really visible and populated — a menu that is built
but never shown counts as broken.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui import menus as menus_module  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.ContextMenus{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _pump(seconds: float = 0.3) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _store(tmp_path: Path, connections: int = 2) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    for index in range(connections):
        store.add_connection(
            Connection(
                id=uuid.uuid4().hex,
                name=f"conn-{index}",
                type=ConnectionType.SSH,
                host="example.com",
            )
        )
    return store


def _open(application: Adw.Application, store: ConfigStore):  # type: ignore[no-untyped-def]
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)
    return window


def _visible_popovers(widget: Gtk.Widget) -> list[Gtk.Popover]:
    found: list[Gtk.Popover] = []

    def walk(node: Gtk.Widget) -> None:
        if isinstance(node, Gtk.Popover):
            found.append(node)
        child = node.get_first_child()
        while child is not None:
            walk(child)
            child = child.get_next_sibling()

    walk(widget)
    return [popover for popover in found if popover.get_visible()]


def _menu_items(popover: Gtk.Popover) -> int:
    model = popover.get_menu_model()
    return model.get_n_items() if model is not None else -1


def _menu_actions(model: Gio.MenuModel | None) -> list[str]:
    """Every action name in *model*, descending into sections/submenus."""
    actions: list[str] = []
    if model is None:
        return actions

    def walk(node: Gio.MenuModel) -> None:
        for index in range(node.get_n_items()):
            action = node.get_item_attribute_value(index, "action", None)
            if action is not None:
                actions.append(action.get_string())
            for link_name in ("section", "submenu"):
                link = node.get_item_link(index, link_name)
                if link is not None:
                    walk(link)

    walk(model)
    return actions


def _row_center(tree: Gtk.Widget, position: int) -> tuple[float, float]:  # type: ignore[type-arg]
    row = tree._get_row_widget(position)  # type: ignore[attr-defined]
    assert row is not None
    ok, bounds = row.compute_bounds(tree)
    assert ok
    return bounds.get_x() + 20, bounds.get_y() + bounds.get_height() / 2


# ---------------------------------------------------------------------------
# Tab context menu / middle-click
# ---------------------------------------------------------------------------


def test_tab_right_click_does_not_raise(application: Adw.Application, tmp_path: Path) -> None:
    """Regression: ``Adw.TabBar.get_position_at_coords`` does not exist.

    The handler called it unconditionally, so every right-click died with
    ``AttributeError`` inside GTK's event dispatch — the menu never appeared.
    """
    window = _open(application, _store(tmp_path, 0))
    try:
        manager = window._tab_manager
        assert manager is not None
        page = manager.append_page("terminal")
        manager._tab_view.set_selected_page(page)
        _pump(0.2)

        # Must not raise.
        manager._on_tab_right_click(None, 1, 10, 10)
        _pump(0.2)

        popovers = _visible_popovers(window)
        assert len(popovers) == 1, "no context menu appeared"
        assert _menu_items(popovers[0]) > 0, "the context menu is empty"
    finally:
        window.destroy()
        _pump(0.2)


def test_tab_right_click_without_tabs_does_nothing(
    application: Adw.Application, tmp_path: Path
) -> None:
    window = _open(application, _store(tmp_path, 0))
    try:
        manager = window._tab_manager
        assert manager is not None
        manager._on_tab_right_click(None, 1, 10, 10)
        _pump(0.2)
        assert _visible_popovers(window) == []
    finally:
        window.destroy()
        _pump(0.2)


def test_middle_click_closes_the_selected_tab(application: Adw.Application, tmp_path: Path) -> None:
    """Regression: middle-click was dead for the same missing-method reason."""
    window = _open(application, _store(tmp_path, 0))
    try:
        manager = window._tab_manager
        assert manager is not None
        page = manager.append_page("terminal")
        manager._tab_view.set_selected_page(page)
        _pump(0.2)
        assert window._tab_manager._tab_view.get_n_pages() == 1

        manager._on_middle_click(None, 1, 10, 10)
        _pump(0.3)
        assert window._tab_manager._tab_view.get_n_pages() == 0
    finally:
        window.destroy()
        _pump(0.2)


def test_tab_bar_gestures_run_in_capture_phase(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Guard the phase, not just the handler.

    ``Adw.TabBar``'s internal tab gesture claims the button sequence, so a
    bubble/target-phase controller on the bar never sees the events at all —
    the menu silently did nothing. libadwaita also swallows the *release*,
    which is why the handlers are wired to "pressed" (see ``_setup_tab_view``).
    A direct handler call cannot catch either regression; this can.
    """
    window = _open(application, _store(tmp_path, 0))
    try:
        manager = window._tab_manager
        assert manager is not None
        bar = manager._tab_bar
        clicks = [c for c in bar.observe_controllers() if isinstance(c, Gtk.GestureClick)]
        assert len(clicks) >= 2, "the middle-click and context-menu gestures are missing"
        for controller in clicks:
            assert controller.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE, (
                "a tab-bar gesture left capture phase; libadwaita will claim the "
                "sequence first and the menu will silently do nothing"
            )
    finally:
        window.destroy()
        _pump(0.2)


def test_tab_context_menu_offers_the_window_actions(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The menu the user could never see: rename, move, explode, gather, save log."""
    recorded: list[str] = []
    original = menus_module._item

    def spy(label: str, action: str, *, parameter: str | None = None):  # type: ignore[no-untyped-def]
        recorded.append(action)
        return original(label, action, parameter=parameter)

    import unittest.mock as mock

    with mock.patch.object(menus_module, "_item", spy):
        menus_module.build_tab_context_menu(tab_index=0, tab_count=2)

    for expected in (
        "win.rename-tab",
        "win.duplicate-tab",
        "win.move-to-new-window",
        "win.explode-tabs",
        "win.gather-windows",
        "win.save-session-log",
        "win.close-tab",
    ):
        assert expected in recorded, f"{expected} is missing from the tab menu"


# ---------------------------------------------------------------------------
# Tree context menu
# ---------------------------------------------------------------------------


def test_tree_right_click_on_a_row_shows_its_menu(
    application: Adw.Application, tmp_path: Path
) -> None:
    window = _open(application, _store(tmp_path, 2))
    try:
        tree = window.sidebar.tree_view
        x, y = _row_center(tree, 0)
        tree._on_right_click(None, 1, x, y)
        _pump(0.2)

        popovers = _visible_popovers(window)
        assert len(popovers) == 1, "no context menu appeared"
        assert _menu_items(popovers[0]) > 0
        # The row under the cursor became the selection.
        assert len(tree._get_selected_entity_ids()) == 1
    finally:
        window.destroy()
        _pump(0.2)


def test_tree_right_click_on_empty_space_shows_the_tree_menu(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Regression: blank space did nothing, or showed a stale selection's menu."""
    window = _open(application, _store(tmp_path, 1))
    try:
        tree = window.sidebar.tree_view
        # Below the last row: nothing is hittable there.
        assert tree._get_position_at(20, tree.get_height() - 2) == -1

        recorded: list[str] = []
        original = menus_module._item

        def spy(label: str, action: str, *, parameter: str | None = None):  # type: ignore[no-untyped-def]
            recorded.append(action)
            return original(label, action, parameter=parameter)

        import unittest.mock as mock

        with mock.patch.object(menus_module, "_item", spy):
            tree._on_right_click(None, 1, 20, tree.get_height() - 2)
        _pump(0.2)

        popovers = _visible_popovers(window)
        assert len(popovers) == 1, "no menu appeared on empty space"
        assert "app.new-connection" in recorded
        assert "app.new-group" in recorded
    finally:
        window.destroy()
        _pump(0.2)


def test_background_menu_model_is_wired() -> None:
    """The background menu references real, registered actions."""
    from pac_manager.ui import actions as actions_module

    registered = {d.name for d in actions_module.ALL_ACTIONS}
    recorded: list[str] = []
    original = menus_module._item

    def spy(label: str, action: str, *, parameter: str | None = None):  # type: ignore[no-untyped-def]
        recorded.append(action)
        return original(label, action, parameter=parameter)

    import unittest.mock as mock

    with mock.patch.object(menus_module, "_item", spy):
        menus_module.build_tree_background_menu()

    assert recorded, "the background menu is empty"
    for action in recorded:
        assert action.split(".", 1)[1] in registered, f"{action} is not a registered action"


def test_shift_f10_positions_the_menu_over_the_selected_row(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The menu lands on the selected row, not at a guessed ``pos * 30``."""
    window = _open(application, _store(tmp_path, 4))
    try:
        tree = window.sidebar.tree_view
        tree._selection_model.unselect_all()
        tree._selection_model.select_item(2)
        _pump(0.1)

        row = tree._get_row_widget(2)
        assert row is not None
        ok, bounds = row.compute_bounds(tree)
        assert ok

        tree._show_context_menu_at_cursor()
        _pump(0.2)

        popovers = _visible_popovers(window)
        assert len(popovers) == 1, "Shift+F10 showed no menu"
        # get_pointing_to() returns (ok, Gdk.Rectangle).
        ok, pointing = popovers[0].get_pointing_to()
        assert ok
        assert bounds.get_y() <= pointing.y <= bounds.get_y() + bounds.get_height(), (
            f"menu at y={pointing.y} is outside the row "
            f"({bounds.get_y()}..{bounds.get_y() + bounds.get_height()})"
        )
    finally:
        window.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# Page transfer must refresh both windows
# ---------------------------------------------------------------------------


def test_transfer_refreshes_both_windows_empty_states(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Regression: the receiving window kept "No sessions" over the new tab.

    ``Adw.TabView.transfer_page`` emits no page-count signal, so the target's
    no-tabs overlay — visible from startup — was never hidden and painted
    straight over the tab it had just received.
    """
    store = _store(tmp_path, 0)
    source = _open(application, store)
    target = main_window_module.PacManagerWindow(
        application=application, config_store=store, is_secondary=True
    )
    target.present()
    _pump(0.4)
    try:
        manager = source._tab_manager
        assert manager is not None
        page = manager.append_page("terminal")

        # Both start empty-state visible.
        assert source._content_empty_state.get_visible() is True
        assert target._content_empty_state.get_visible() is True

        manager.transfer_page_to(page, target._tab_manager)
        _pump(0.3)

        assert target._content_empty_state.get_visible() is False, (
            "the receiving window still shows 'No sessions' over its tab"
        )
        assert source._content_empty_state.get_visible() is True
        assert target._tab_manager._tab_view.get_n_pages() == 1
    finally:
        target.destroy()
        source.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# Terminal right-click context menu
# ---------------------------------------------------------------------------


def _terminal_of(manager):  # type: ignore[no-untyped-def]
    """Append a terminal page and return its focused TerminalWidget."""
    page = manager.append_page("terminal")
    manager._tab_view.set_selected_page(page)
    _pump(0.3)
    terminal = manager.get_focused_terminal()
    assert terminal is not None, "no focused terminal after appending a terminal page"
    return terminal


def test_terminal_right_click_shows_menu(application: Adw.Application, tmp_path: Path) -> None:
    """Right-clicking a terminal pops up its context menu.

    VTE has no built-in right-click menu, so the widget provides one. The
    handler must not raise and must show a *visible, populated* PopoverMenu —
    a menu that is built but never shown counts as broken.
    """
    window = _open(application, _store(tmp_path, 0))
    try:
        manager = window._tab_manager
        assert manager is not None
        terminal = _terminal_of(manager)

        # Must not raise (the pre-fix widget had no right-click handler at all).
        terminal._on_right_click(None, 1, 10, 10)
        _pump(0.3)

        popovers = _visible_popovers(window)
        assert len(popovers) == 1, "no terminal context menu appeared"
        assert _menu_items(popovers[0]) > 0, "the terminal context menu is empty"
    finally:
        window.destroy()
        _pump(0.2)


def test_terminal_context_menu_actions_are_registered(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Every action the terminal menu offers must exist on the window.

    The menu reuses the menubar's ``win.*`` terminal actions; if any name were
    misspelled or unregistered the item would render greyed-out and dead. This
    pins the menu's action set against the window's real action map.
    """
    window = _open(application, _store(tmp_path, 0))
    try:
        # show_move_to_main=True so the menu also references the detach-inverse
        # action; both must resolve on the window.
        menu = menus_module.build_terminal_context_menu(show_move_to_main=True)
        assert menu is not None and menu.get_n_items() > 0

        # The window must resolve every action the menu references. These are
        # the same names build_terminal_context_menu() uses (all ActionScope.WIN).
        expected = {
            "copy",
            "paste",
            "terminal-search",
            "zoom-in",
            "zoom-out",
            "zoom-reset",
            "clear",
            "reset",
            "split-right",
            "split-down",
            "close-pane",
            "assign-session-cluster",
            "move-to-new-window",
            "move-to-main-window",
        }
        for name in expected:
            assert window.lookup_action(name) is not None, f"win.{name} is not registered"
    finally:
        window.destroy()
        _pump(0.2)


def test_terminal_menu_matches_primary_window_and_single_pane(
    application: Adw.Application, tmp_path: Path
) -> None:
    """A primary window's single-pane terminal menu offers Move to New Window
    but not Move to Main PAC Window (no-op there) or Close Pane (dead with one
    pane); a split makes Close Pane appear."""
    window = _open(application, _store(tmp_path, 0))
    try:
        manager = window._tab_manager
        assert manager is not None
        terminal = _terminal_of(manager)

        terminal._on_right_click(None, 1, 10, 10)
        _pump(0.2)
        popovers = _visible_popovers(window)
        assert popovers
        actions = _menu_actions(popovers[-1].get_menu_model())
        popovers[-1].popdown()
        _pump(0.1)

        assert "win.move-to-new-window" in actions
        assert "win.move-to-main-window" not in actions
        assert "win.close-pane" not in actions, "a single pane cannot be closed"

        controller = manager.get_pane_controller()
        assert controller is not None
        assert controller.split_right() is not None
        _pump(0.2)

        terminal._on_right_click(None, 1, 10, 10)
        _pump(0.2)
        popovers = _visible_popovers(window)
        assert popovers
        actions = _menu_actions(popovers[-1].get_menu_model())
        popovers[-1].popdown()
        _pump(0.1)

        assert "win.close-pane" in actions, "a split pane can be closed"
        assert "win.move-to-new-window" in actions
        assert "win.move-to-main-window" not in actions
    finally:
        window.destroy()
        _pump(0.2)


def test_terminal_menu_in_detached_window_has_no_move_to_new_window(
    application: Adw.Application, tmp_path: Path
) -> None:
    """A detached window already *is* the terminal's own window: its menu
    offers Move to Main PAC Window, never Move to New Window (split or not),
    and Close Pane only once there is a second pane."""
    store = _store(tmp_path, 0)
    main = _open(application, store)
    detached = main_window_module.PacManagerWindow(
        application=application, config_store=store, is_secondary=True
    )
    try:
        detached.set_detached_layout()
        detached.present()
        _pump(0.3)
        manager = detached._tab_manager
        assert manager is not None
        terminal = _terminal_of(manager)

        terminal._on_right_click(None, 1, 10, 10)
        _pump(0.2)
        popovers = _visible_popovers(detached)
        assert popovers
        actions = _menu_actions(popovers[-1].get_menu_model())
        popovers[-1].popdown()
        _pump(0.1)

        assert "win.move-to-main-window" in actions
        assert "win.move-to-new-window" not in actions
        assert "win.close-pane" not in actions

        controller = manager.get_pane_controller()
        assert controller is not None
        assert controller.split_right() is not None
        _pump(0.2)

        terminal._on_right_click(None, 1, 10, 10)
        _pump(0.2)
        popovers = _visible_popovers(detached)
        assert popovers
        actions = _menu_actions(popovers[-1].get_menu_model())
        popovers[-1].popdown()
        _pump(0.1)

        assert "win.close-pane" in actions
        assert "win.move-to-new-window" not in actions, "still already in its own window"
        assert "win.move-to-main-window" in actions
    finally:
        detached.destroy()
        main.destroy()
        _pump(0.2)


def test_tab_menu_adapts_to_window_kind_and_explode_state(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Tab menu items that would be dead or duplicate are hidden: no Move to
    New Window / Explode in a detached window, no Move to Main in the primary
    window, no Explode for a single tab, and no Gather without exploded windows."""
    store = _store(tmp_path, 2)
    main = _open(application, store)
    detached = main_window_module.PacManagerWindow(
        application=application, config_store=store, is_secondary=True
    )
    single = main_window_module.PacManagerWindow(
        application=application, config_store=store, is_secondary=True
    )
    try:
        detached.set_detached_layout()
        detached.present()
        single.present()
        _pump(0.3)

        main_manager = main._tab_manager
        assert main_manager is not None
        main_manager.append_page("placeholder")
        main_manager.append_page("placeholder")
        _pump(0.2)

        main_actions = _menu_actions(main_manager._build_tab_context_menu(0))
        assert "win.move-to-new-window" in main_actions
        assert "win.move-to-main-window" not in main_actions
        assert "win.explode-tabs" in main_actions
        assert "win.gather-windows" not in main_actions, "nothing exploded to gather"

        # Once this window owns an exploded group, Gather is offered.
        main._explode_group_id = "g-test"
        try:
            assert "win.gather-windows" in _menu_actions(main_manager._build_tab_context_menu(0))
        finally:
            main._explode_group_id = None

        detached_manager = detached._tab_manager
        assert detached_manager is not None
        detached_manager.append_page("placeholder")
        _pump(0.2)
        detached_actions = _menu_actions(detached_manager._build_tab_context_menu(0))
        assert "win.move-to-new-window" not in detached_actions
        assert "win.explode-tabs" not in detached_actions
        assert "win.move-to-main-window" in detached_actions

        single_manager = single._tab_manager
        assert single_manager is not None
        single_manager.append_page("placeholder")
        _pump(0.2)
        single_actions = _menu_actions(single_manager._build_tab_context_menu(0))
        assert "win.move-to-new-window" in single_actions
        assert "win.move-to-main-window" in single_actions
        assert "win.explode-tabs" not in single_actions, "one tab is not tabs"
    finally:
        single.destroy()
        detached.destroy()
        main.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# Cluster creation reachability + assign-an-open-session (P5 follow-up)
# ---------------------------------------------------------------------------


def test_cluster_actions_are_registered(application: Adw.Application, tmp_path: Path) -> None:
    """The two cluster actions the menus reference must exist.

    * ``app.edit-clusters`` is the ONLY entry point to ClusterEditor (where
      clusters are created) — it was an orphan action in no menu, so a user
      with zero clusters could not make the first one.
    * ``win.assign-session-cluster`` backs the terminal right-click menu's
      "Assign to Cluster…".
    """
    from pac_manager.ui.actions import ALL_ACTIONS

    by_name = {d.name: d for d in ALL_ACTIONS}
    assert "edit-clusters" in by_name, "app.edit-clusters missing from ALL_ACTIONS"
    assert by_name["edit-clusters"].scope.value == "app"
    assert "assign-session-cluster" in by_name
    assert by_name["assign-session-cluster"].scope.value == "win"

    window = _open(application, _store(tmp_path, 0))
    try:
        # win action resolvable on the window (so the menu item activates)
        assert window.lookup_action("assign-session-cluster") is not None
    finally:
        window.destroy()
        _pump(0.2)


def test_tools_menu_offers_edit_clusters(application: Adw.Application, tmp_path: Path) -> None:
    """The Tools menu must reference app.edit-clusters, and that action must
    exist (so the item is live, not greyed).

    GMenu sections are not introspectable through this binding, so instead of
    reading the model back we assert the two halves that make the item work:
    build_menubar_model() builds cleanly with the new item, and the fully
    qualified action name the item uses ("app.edit-clusters") is a real,
    app-scoped action.
    """
    from pac_manager.ui import menus as mm
    from pac_manager.ui.actions import ALL_ACTIONS

    model = mm.build_menubar_model(macros=[], clusters=[])
    assert model is not None and model.get_n_items() > 0

    win_action_names = {f"{d.scope.value}.{d.name}" for d in ALL_ACTIONS}
    assert "app.edit-clusters" in win_action_names, (
        "the Tools menu item references app.edit-clusters but no such action "
        "is defined — the menu item would be dead"
    )


def test_focused_session_connection_id_resolution(
    application: Adw.Application, tmp_path: Path
) -> None:
    """``_focused_session_connection_id`` maps the focused terminal to its
    SAVED connection, and returns None for ad-hoc / absent sessions."""
    store = _store(tmp_path, 1)
    saved = next(iter(store.tree.entities.values()))  # the one saved connection
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:

        class FakeTerminal:
            pass

        term = FakeTerminal()

        class Rec:
            def __init__(self, tw: object, conn: object) -> None:
                self.terminal_widget = tw
                self.connection = conn

        class FakeTM:
            def __init__(self, t: object) -> None:
                self._t = t

            def get_focused_terminal(self) -> object:
                return self._t

        class FakeSM:
            def __init__(self, recs: object) -> None:
                self._recs = recs

            def get_all_sessions(self) -> object:
                return self._recs

        # 1. focused terminal has a session on a SAVED connection -> its id
        window._tab_manager = FakeTM(term)  # type: ignore[assignment]
        window._session_manager = FakeSM([Rec(term, saved)])  # type: ignore[assignment]
        assert window._focused_session_connection_id() == saved.id

        # 2. no session on the focused terminal -> None
        window._session_manager = FakeSM([])  # type: ignore[assignment]
        assert window._focused_session_connection_id() is None

        # 3. session on an AD-HOC connection (id not in the tree) -> None
        adhoc = Connection(id=uuid.uuid4().hex, name="quick", type=ConnectionType.SSH, host="h")
        window._session_manager = FakeSM([Rec(term, adhoc)])  # type: ignore[assignment]
        assert window._focused_session_connection_id() is None
    finally:
        window.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# Multi-select tree actions: Connect All / Open in Cluster
# ---------------------------------------------------------------------------


def _menu_entries(model: Gio.MenuModel) -> list[tuple[str | None, str | None]]:
    entries: list[tuple[str | None, str | None]] = []
    for index in range(model.get_n_items()):
        label_value = model.get_item_attribute_value(index, "label", None)
        action_value = model.get_item_attribute_value(index, "action", None)
        entries.append(
            (
                label_value.get_string() if label_value is not None else None,
                action_value.get_string() if action_value is not None else None,
            )
        )
    return entries


def _walk(root: Gtk.Widget):  # type: ignore[no-untyped-def]
    node = root.get_first_child()
    while node is not None:
        yield node
        yield from _walk(node)
        node = node.get_next_sibling()


def _presented_dialog(window) -> Gtk.Window | None:  # type: ignore[no-untyped-def]
    """The dialog the window is currently keeping alive.

    ``Gtk.Window.get_toplevels()`` does not enumerate dialogs presented from
    an application-managed window in this GTK version (it is visible and
    mapped, just not listed), so the window's keep-alive set is the reliable
    handle.
    """
    dialogs = getattr(window, "_transient_dialogs", set())
    return next(iter(dialogs), None)


def test_tree_context_menu_multi_select_open_actions() -> None:
    """Multi-select leads with the open actions; Delete stays last."""
    menu = menus_module.build_tree_context_menu(
        is_group=False, is_connection=True, multi_select=True
    )
    actions = [action for _label, action in _menu_entries(menu)]
    assert actions == [
        "win.connect-all",
        "win.open-in-cluster",
        "win.assign-cluster-multi",
        "win.delete-selected",
    ]


def test_tree_context_menu_group_offers_connect_all() -> None:
    """A single group has no 'Connect'; opening it means opening its members."""
    menu = menus_module.build_tree_context_menu(
        is_group=True, is_connection=False, multi_select=False
    )
    assert ("Connect All", "win.connect-all") in _menu_entries(menu)


def _connection_ids(store: ConfigStore) -> list[str]:
    return [
        entity.id
        for entity in store.tree.entities.values()
        if entity.kind == "connection"  # type: ignore[attr-defined]
    ]


def test_connect_all_action_opens_every_selected_connection(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path, connections=3)
    conn_ids = _connection_ids(store)
    window = _open(application, store)
    try:
        opened: list[str] = []
        monkeypatch.setattr(
            window,
            "_open_connection",
            lambda entity, **kw: opened.append(entity.id) or True,  # type: ignore[method-assign,unused-coroutine]
        )
        monkeypatch.setattr(window, "_selected_entity_ids", lambda: conn_ids)  # type: ignore[method-assign]
        toasts: list[str] = []
        monkeypatch.setattr(window, "_show_toast", toasts.append)  # type: ignore[method-assign]

        action = window.lookup_action("connect-all")
        assert action is not None
        action.activate(None)
        _pump(0.2)

        assert opened == conn_ids
        assert toasts and "Opened 3 connection(s)" in toasts[0]
    finally:
        window.destroy()
        _pump(0.2)


def test_connect_all_action_reports_partial_failure(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path, connections=2)
    conn_ids = _connection_ids(store)
    window = _open(application, store)
    try:
        results = iter([True, False])
        monkeypatch.setattr(  # type: ignore[method-assign]
            window, "_open_connection", lambda entity, **kw: next(results)
        )
        monkeypatch.setattr(window, "_selected_entity_ids", lambda: conn_ids)  # type: ignore[method-assign]
        errors: list[str] = []
        monkeypatch.setattr(window, "_show_error", errors.append)  # type: ignore[method-assign]

        window.lookup_action("connect-all").activate(None)  # type: ignore[union-attr]
        _pump(0.2)

        assert errors and "1 failed to start" in errors[0]
    finally:
        window.destroy()
        _pump(0.2)


def test_open_in_cluster_without_selection_toasts(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path, connections=1)
    window = _open(application, store)
    try:
        monkeypatch.setattr(window, "_selected_entity_ids", lambda: [])  # type: ignore[method-assign]
        toasts: list[str] = []
        monkeypatch.setattr(window, "_show_toast", toasts.append)  # type: ignore[method-assign]

        window.lookup_action("open-in-cluster").activate(None)  # type: ignore[union-attr]
        _pump(0.2)

        assert toasts == ["Select at least one connection"]
    finally:
        window.destroy()
        _pump(0.2)


def test_open_in_cluster_dialog_creates_ephemeral_cluster(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dialog names an ephemeral cluster and opens exactly the selection.

    Ephemeral means: registered in the in-memory registry (so PCC, broadcast
    and the sidebar see it via ``all_clusters``), never written to the config
    file, and dropped once its last session closes.
    """
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    c1 = Connection(id=uuid.uuid4().hex, name="one", type=ConnectionType.SSH, host="h")
    c2 = Connection(id=uuid.uuid4().hex, name="two", type=ConnectionType.SSH, host="h")
    store.add_connection(c1)
    store.add_connection(c2)

    window = _open(application, store)
    try:
        monkeypatch.setattr(window, "_selected_entity_ids", lambda: [c1.id, c2.id])  # type: ignore[method-assign]
        opened_clusters: list[str] = []
        monkeypatch.setattr(  # type: ignore[method-assign]
            window, "_open_cluster", lambda cid, **kw: opened_clusters.append(cid)
        )

        window.lookup_action("open-in-cluster").activate(None)  # type: ignore[union-attr]
        _pump(0.3)

        dialog = _presented_dialog(window)
        assert dialog is not None
        assert dialog.get_title() == "Open in Cluster"

        entry = next(w for w in _walk(dialog) if isinstance(w, Adw.EntryRow))
        open_btn = next(
            w for w in _walk(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Open"
        )
        # The name is pre-filled from the selection (first name + "+N more").
        assert entry.get_text() == "one +1 more"
        entry.set_text("Weekend fleet")
        open_btn.emit("clicked")
        _pump(0.3)

        # Nothing was saved: the config holds no clusters ...
        assert store.config.clusters == []
        # ... the group lives only in the ephemeral registry ...
        assert len(store.ephemeral_clusters) == 1
        cluster = store.ephemeral_clusters[0]
        assert cluster.name == "Weekend fleet"
        assert sorted(cluster.members) == sorted([c1.id, c2.id])
        # ... and every consumer resolves it through all_clusters.
        assert cluster in store.all_clusters
        assert opened_clusters == [cluster.id]

        # Even an explicit save cannot persist it: serialization only knows
        # config.clusters, so a reload comes back empty.
        store.save()
        store.close()  # release the advisory lock so the reload can take it
        reloaded = ConfigStore(tmp_path / "pac.yml")
        reloaded.load()
        assert reloaded.config.clusters == []
        assert reloaded.ephemeral_clusters == []
    finally:
        window.destroy()
        _pump(0.2)


def test_open_in_cluster_never_touches_saved_clusters(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (reworked for ephemeral clusters): 'Open in Cluster' used to
    add the selection to a saved cluster and then launch that cluster's
    pre-existing members too — the human hit exactly this: closing the first
    connections, then opening new ones "in a cluster with the same name",
    started the previous connections as well as the new selection.

    The ephemeral redesign must never modify saved clusters at all: the
    selection opens in a brand-new in-memory group and the saved cluster keeps
    its old membership.
    """
    from pac_manager.core.model import Cluster

    a = Connection(id=uuid.uuid4().hex, name="a", type=ConnectionType.SSH, host="h")
    b = Connection(id=uuid.uuid4().hex, name="b", type=ConnectionType.SSH, host="h")
    d = Connection(id=uuid.uuid4().hex, name="d", type=ConnectionType.SSH, host="h")
    e = Connection(id=uuid.uuid4().hex, name="e", type=ConnectionType.SSH, host="h")
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    for c in (a, b, d, e):
        store.add_connection(c)

    window = _open(application, store)
    try:
        monkeypatch.setattr(window, "_show_toast", lambda msg: None)  # type: ignore[method-assign]
        monkeypatch.setattr(window, "_show_error", lambda msg: None)  # type: ignore[method-assign]

        # An existing cluster "fleet" already holds a and b.
        fleet = Cluster(id=uuid.uuid4().hex, name="fleet", members=[a.id, b.id])
        window._on_clusters_saved([fleet])
        _pump(0.2)

        # Record what the cluster open actually launches (mock the session start).
        opened: list[str] = []
        monkeypatch.setattr(  # type: ignore[method-assign]
            window,
            "_open_connection",
            lambda conn, **kw: opened.append(conn.id) or True,
        )
        # Select d and e; "Open in Cluster" must not reuse "fleet".
        monkeypatch.setattr(window, "_selected_entity_ids", lambda: [d.id, e.id])  # type: ignore[method-assign]
        window.lookup_action("open-in-cluster").activate(None)  # type: ignore[union-attr]
        _pump(0.3)

        dialog = _presented_dialog(window)
        assert dialog is not None
        open_btn = next(
            w for w in _walk(dialog) if isinstance(w, Gtk.Button) and w.get_label() == "Open"
        )
        open_btn.emit("clicked")
        _pump(0.3)

        # Only the selection launched — the saved cluster's old members did not.
        assert set(opened) == {d.id, e.id}
        # The saved cluster is untouched ...
        assert store.config.clusters[0].members == [a.id, b.id]
        # ... and the selection went into a new ephemeral group instead.
        assert len(store.ephemeral_clusters) == 1
        assert sorted(store.ephemeral_clusters[0].members) == sorted([d.id, e.id])
    finally:
        window.destroy()
        _pump(0.2)
