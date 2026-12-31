"""Reconnect after a session ends (desktop report 2026-12-16).

Flow under test: connect -> the shell exits (Ctrl+D, exit code 0) ->
double-click / Enter on the connection again. The ended session must be
cleaned up and the second activation must open a fresh tab + session.

The backend is mocked (``start`` is a no-op) so the test exercises the
window/session-manager lifecycle without PTY timing; the real-process exit
path is covered by the integration tests.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionOptions,
    ConnectionType,
    ReconnectPolicy,
)
from pac_manager.ui import main_window as main_window_module  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.ReconnectTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


@needs_display
def test_reconnect_after_session_exit(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second activation after the shell exited opens a new session."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None

        # First connect (what a double-click/Enter on the connection does).
        window._open_connection(conn)
        assert sm.session_count == 1, "first connection did not open a session"
        record1 = sm.get_all_sessions()[0]
        first_page = record1.tab_page

        # The shell exits (Ctrl+D -> exit code 0): the backend fires on_exit,
        # which must clean the record up and notify the window.
        record1.client.on_exit(0, None, 100)
        assert sm.session_count == 0, "ended session was not cleaned up"

        # Reconnect: the same code path as a double-click.
        window._open_connection(conn)
        assert sm.session_count == 1, "reconnect failed: no new session opened"
        record2 = sm.get_all_sessions()[0]
        assert record2.session_id != record1.session_id
        assert record2.tab_page is not first_page, "reconnect reused the dead tab"
    finally:
        window.destroy()


@needs_display
def test_exit_page_shown_when_close_tab_on_exit_false(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit path must not crash when the tab is kept open (close_tab_on_exit
    is False): _show_exit_page reads record.client._process, which is None on a
    client whose process already exited."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = False
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        record1 = sm.get_all_sessions()[0]
        # Must not raise (AttributeError on _process, etc.).
        record1.client.on_exit(0, None, 100)
        assert sm.session_count == 0
    finally:
        window.destroy()


@needs_display
def test_tree_enter_key_emits_entity_activated(tmp_path: Path) -> None:
    """Regression (desktop 2026-12-16): Enter did not connect.

    ``_on_key_pressed`` raised ``TypeError: 'Bitset' object is not iterable``
    on EVERY keypress — ``list(selection.get_selection())`` on the non-iterable
    Bitset — so it died before emitting ``entity-activated``. GTK swallows the
    handler exception (logs to stderr), so it looked like "Enter does nothing".
    No test exercised this handler, which is why it survived.
    """
    Adw.init()
    from gi.repository import Gdk

    from pac_manager.ui.tree_view import ConnectionTreeView

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    store.add_connection(conn)

    tv = ConnectionTreeView(store.tree, Gio.SimpleActionGroup(), store)

    # Find the connection's row and select it (as a click would).
    model = tv._selection_model.get_model()
    sel_pos = -1
    for i in range(model.get_n_items()):
        item = model.get_item(i)
        if getattr(item, "entity", None) is not None and item.entity.id == conn.id:
            sel_pos = i
            break
    assert sel_pos >= 0, "connection row not in the tree model"
    tv._selection_model.select_item(sel_pos, True)

    activated: list[str] = []
    tv.connect("entity-activated", lambda _t, eid: activated.append(eid))

    # Must not raise (the regression) and must emit entity-activated.
    tv._on_key_pressed(None, Gdk.KEY_Return, 0, 0)
    assert activated == [conn.id], f"Enter did not connect: {activated!r}"


@needs_display
def test_initial_focus_selects_first_connection(tmp_path: Path) -> None:
    """The tree selects the first connection on first map so Enter works from
    launch (before: no focus and no selection at startup)."""
    Adw.init()
    from pac_manager.ui.tree_view import ConnectionTreeView

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    first = Connection(id=uuid.uuid4().hex, name="first", type=ConnectionType.SSH, host="h")
    store.add_connection(first)

    tv = ConnectionTreeView(store.tree, Gio.SimpleActionGroup(), store)
    # Nothing selected before the one-shot runs.
    assert tv._get_selected_position() == -1

    tv._do_initial_focus()

    assert tv._get_selected_entity_ids() == [first.id]


@needs_display
def test_group_collapsible_and_expand_collapse_all(tmp_path: Path) -> None:
    """Regression (desktop 2026-12-16): 'group not collapsible'.

    _toggle_expand / expand_all / collapse_all wrote a transient TreeItem
    field that the next _refresh discarded — _add_children recomputed
    expansion from `_expanded_groups OR entity.expanded`, and a persisted
    group (expanded defaults True) could never collapse. Expansion now lives
    in _expanded_groups (the single source of truth _add_children renders).
    """
    Adw.init()
    from pac_manager.core.model import Group
    from pac_manager.ui.tree_view import ConnectionTreeView

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    group = Group(id=uuid.uuid4().hex, name="g")
    store.add_group(group)
    conn = Connection(
        id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h", parent=group.id
    )
    store.add_connection(conn)

    tv = ConnectionTreeView(store.tree, Gio.SimpleActionGroup(), store)

    def ids_in_store() -> list[str]:
        return [tv._store.get_item(i).entity.id for i in range(tv._store.get_n_items())]

    def group_pos() -> int:
        for i in range(tv._store.get_n_items()):
            if tv._store.get_item(i).entity.id == group.id:
                return i
        return -1

    # Group starts expanded (entity.expanded defaults True) -> child visible.
    assert conn.id in ids_in_store()

    # Collapse via the toggle -> the child disappears from the flattened store.
    tv._toggle_expand(group_pos())
    assert conn.id not in ids_in_store(), "group did not collapse"

    # Expand again -> the child returns.
    tv._toggle_expand(group_pos())
    assert conn.id in ids_in_store(), "group did not re-expand"

    # collapse_all / expand_all act on the real state too.
    tv.collapse_all()
    assert conn.id not in ids_in_store(), "collapse_all did not collapse"
    tv.expand_all()
    assert conn.id in ids_in_store(), "expand_all did not expand"


@needs_display
def test_dnd_move_reorders_and_prepare_provides_data(tmp_path: Path) -> None:
    """Drag-and-drop: _perform_move reorders the tree, and _on_drag_prepare
    produces drag data for the selection (it also now selects the pressed row
    when the drag starts on an unselected one, so the drag isn't lost)."""
    Adw.init()
    from pac_manager.ui.tree_view import ConnectionTreeView

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    a = Connection(id=uuid.uuid4().hex, name="A", type=ConnectionType.SSH, host="a")
    b = Connection(id=uuid.uuid4().hex, name="B", type=ConnectionType.SSH, host="b")
    store.add_connection(a)
    store.add_connection(b)
    tv = ConnectionTreeView(store.tree, Gio.SimpleActionGroup(), store)

    # Baseline order: A, B.
    assert [c.id for c in tv._tree.children(None)] == [a.id, b.id]

    # Drag A onto B -> A lands after B (config_store.move updates the tree).
    tv._perform_move([a.id], b.id, drop_pos=1)
    assert [c.id for c in tv._tree.children(None)] == [b.id, a.id], "move did not reorder"

    # With a selection, prepare yields drag data (the drag can start).
    tv._selection_model.select_item(0, True)
    assert tv._on_drag_prepare(None, 0.0, 0.0) is not None

    # Robustness: a drag starting on an UNSELECTED row selects it (the drag is
    # not lost). With nothing selected, prepare at a row selects it and yields
    # data instead of returning None.
    tv._selection_model.unselect_all()
    assert tv._get_selected_entity_ids() == []
    assert tv._on_drag_prepare(None, 0.0, 0.0) is not None
    assert tv._get_selected_entity_ids(), "prepare did not select the dragged row"


@needs_display
def test_sidebar_resize_grip(application: Adw.Application, tmp_path: Path) -> None:
    """The sidebar has a drag grip that resizes it (OverlaySplitView has no
    built-in resize). Simulates the grip's drag handlers and checks the width
    fraction actually changes, clamped to [MIN, MAX]."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump_idle(0.4)
    try:
        sv = window.split_view
        host = window._sidebar_host
        assert host is not None and host.get_first_child() is not None
        # The grip is the host's second child, carrying the css class.
        grip = host.get_first_child().get_next_sibling()
        assert grip is not None and "sidebar-resize-grip" in grip.get_css_classes()

        total = sv.get_width()
        assert total > 0, "window not allocated"
        sv.set_sidebar_width_fraction(0.25)
        before = sv.get_sidebar_width_fraction()

        window._on_sidebar_grip_drag_begin(None, 0.0, 0.0)
        window._on_sidebar_grip_drag_update(None, 60.0, 0.0)  # drag +60px
        mid = sv.get_sidebar_width_fraction()
        assert mid > before, f"grip did not widen the sidebar: {before} -> {mid}"
        window._on_sidebar_grip_drag_update(None, 60.0, 0.0)  # incremental +60px more
        after = sv.get_sidebar_width_fraction()
        assert after > mid, f"incremental grip drag snapped back: {mid} -> {after}"

        window._on_sidebar_grip_drag_end(None, 0.0, 0.0)
        saved_width = window._sidebar_width
        assert saved_width > 0
        assert store.config.settings.ui.window.sidebar_width == saved_width
    finally:
        window.destroy()
        store.close()

    # Reopening from the persisted config restores the exact sidebar width.
    reloaded = ConfigStore(tmp_path / "pac.yml")
    reloaded.load()
    assert reloaded.config.settings.ui.window.sidebar_width == saved_width
    window2 = main_window_module.PacManagerWindow(application=application, config_store=reloaded)
    window2.present()
    _pump_idle(0.4)
    try:
        sv2 = window2.split_view
        total2 = sv2.get_width()
        assert total2 > 0
        restored_px = round(sv2.get_sidebar_width_fraction() * total2)
        assert abs(restored_px - saved_width) <= 1
    finally:
        window2.destroy()
        reloaded.close()


@needs_display
def test_expander_button_toggles_group(application: Adw.Application, tmp_path: Path) -> None:
    """The group expander is a clickable Button (a GestureClick on a bare
    Image did not fire inside a ListView row); clicking it collapses/expands."""
    Adw.init()
    from pac_manager.core.model import Group
    from pac_manager.ui import main_window as main_window_module

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    group = Group(id=uuid.uuid4().hex, name="g")
    store.add_group(group)
    conn = Connection(
        id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h", parent=group.id
    )
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump_idle(0.4)
    try:
        tv = window._sidebar.tree_view
        row = tv.get_first_child()  # row 0 = the group (expanded by default)
        assert row is not None
        box = row.get_first_child()  # GtkListItemWidget -> the row's Box
        expander = box.get_first_child()
        assert isinstance(expander, Gtk.Button), f"expander is {type(expander).__name__}"

        def ids() -> list[str]:
            return [tv._store.get_item(i).entity.id for i in range(tv._store.get_n_items())]

        assert conn.id in ids(), "group should start expanded"
        expander.emit("clicked")  # a real click fires this
        _pump_idle(0.2)
        assert conn.id not in ids(), "expander click did not collapse the group"
    finally:
        window.destroy()


@needs_display
def test_editor_password_saved_indicator(tmp_path: Path) -> None:
    """A connection with a stored password shows 'Password (saved)' so the user
    can tell one exists — the field itself stays empty (Adw.EntryRow in
    libadwaita 1.10 has no subtitle/placeholder-text, so the title carries it)."""
    Adw.init()
    from pac_manager.core.model import AuthMethod, AuthSettings
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    conn = Connection(
        id=uuid.uuid4().hex,
        name="c",
        type=ConnectionType.SSH,
        host="h",
        auth=AuthSettings(method=AuthMethod.PASSWORD, password_secret=True),
    )
    store.add_connection(conn)
    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, connection=conn)
    title = editor._ssh_password_row.get_title()
    assert "saved" in title.lower(), f"title does not indicate saved: {title!r}"
    parent.destroy()


def _pump_idle(seconds: float = 0.3) -> None:
    """Spin the main context so deferred (idle) callbacks run."""
    import time

    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


@needs_display
def test_welcome_tab_removed_and_empty_state_tracks_tabs(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The Welcome tab is gone; a NON-tab empty state shows iff there are 0 tabs.

    The user asked to "remove the welcome tab completely". The app now starts
    with zero tabs and floats a StatusPage over the empty tab view, toggled by
    TabViewManager.on_pages_changed (idle-deferred so the close path sees the
    post-removal count).
    """
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        tm = window._tab_manager
        assert tm is not None
        # No tabs at startup — the Welcome tab was removed.
        assert tm._tab_view.get_n_pages() == 0
        titles = [
            tm._tab_view.get_nth_page(i).get_title() for i in range(tm._tab_view.get_n_pages())
        ]
        assert "Welcome" not in titles
        # Empty state visible at 0 tabs.
        assert window._content_empty_state.get_visible() is True
        # Adding a tab hides it (refresh is idle-deferred; pump).
        tm.append_page("terminal")
        _pump_idle()
        assert window._content_empty_state.get_visible() is False
        # Closing the last tab shows it again.
        page = tm._tab_view.get_nth_page(0)
        tm.close_page_without_confirmation(page)
        _pump_idle()
        assert window._content_empty_state.get_visible() is True
    finally:
        window.destroy()


@needs_display
def test_should_confirm_close_tracks_session_record(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The close-confirmation heuristic keys on the page's session record.

    A stale record (session ended but attribute never cleared) made dead tabs
    demand "session running" confirmation — and with confirm_close_multiple_tabs
    (default True) even record-free tabs were vetoed. The exit path now clears
    the record and closes via close_page_without_confirmation().
    """
    from pac_manager.ui.tab_view import TabViewManager

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.confirm_close_multiple_tabs = False
    tab_view = Adw.TabView()
    tab_bar = Adw.TabBar()
    tm = TabViewManager(tab_view=tab_view, tab_bar=tab_bar, config_store=store)
    page = tab_view.append(Gtk.Box())

    setattr(page, "_pac_session_record", object())  # noqa: B010
    assert tm._should_confirm_close(page) is True

    setattr(page, "_pac_session_record", None)  # noqa: B010
    assert tm._should_confirm_close(page) is False


def _pump(cond, timeout: float = 5.0) -> bool:
    """Spin the default main context until *cond* (or timeout)."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)
    return cond()


def _page_in_view(window, page) -> bool:
    tm = window._tab_manager
    assert tm is not None
    view = tm._tab_view
    return any(view.get_nth_page(i) is page for i in range(view.get_n_pages()))


@needs_display
def test_tab_closed_on_session_exit_when_configured(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """close_tab_on_exit (default True) must actually close the tab.

    Regression: the True case used to do nothing — the tab stayed as a dead
    terminal with zero feedback, which read as "I cannot reconnect after
    disconnecting" (desktop report 2026-12-16).
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = True
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        record1 = sm.get_all_sessions()[0]
        page = record1.tab_page
        assert page is not None
        assert _page_in_view(window, page)

        # The shell exits; the tab close is deferred (idle_add) out of the
        # exit dispatch — pump the loop and wait for it.
        record1.client.on_exit(0, None, 100)
        assert _pump(lambda: not _page_in_view(window, page)), "tab was not closed on exit"
    finally:
        window.destroy()


@needs_display
def test_tab_kept_when_split_sibling_still_live(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-D in one split pane closes only THAT pane; the tab and its live
    sibling stay.

    Regression (field report 2026-12-30): the ended session's split pane was
    never removed (it stayed on screen as a dead pane), and its exit dimmed
    the whole tab. Now the pane collapses out of the tree, focus stays on the
    live sibling, and only the last session closes the tab.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = True
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        record1 = sm.get_all_sessions()[0]
        page = record1.tab_page
        tm = window._tab_manager
        assert tm is not None
        controller = tm.get_pane_controller(page)
        assert controller is not None and len(controller.leaves) == 1

        # Split into a real second pane (new live session, distinct terminal).
        window._on_split(horizontal=True)
        records = sm.get_all_sessions()
        assert len(records) == 2
        record2 = next(r for r in records if r is not record1)
        assert record2.terminal_widget is not record1.terminal_widget
        assert len(controller.leaves) == 2
        terminal1 = record1.terminal_widget
        terminal2 = record2.terminal_widget
        leaf2 = next(leaf for leaf in controller.leaves if leaf.terminal is terminal2)
        assert controller.focused_leaf is leaf2  # split focused the new pane

        # Ctrl-D in the *non-focused* old pane: its pane closes, the sibling
        # stays live and keeps focus, and the tab stays in the view.
        record1.client.on_exit(0, None, 100)
        assert _pump(lambda: len(controller.leaves) == 1), "dead split pane was not removed"
        assert all(leaf.terminal is not terminal1 for leaf in controller.leaves)
        assert controller.leaves[0].terminal is terminal2
        assert controller.focused_leaf is leaf2, "closing a non-focused pane stole focus"
        assert _page_in_view(window, page), "tab was closed while a sibling session is live"
        # The surviving terminal must still be displayed, not detached from
        # the page's container by the discarded root Paned's stale child slot.
        assert _pump(lambda: page.get_child().get_first_child() is terminal2), (
            "surviving pane vanished from the tab after the initial pane closed"
        )
        assert sm.session_count == 1
        assert getattr(page, "_pac_session_record", None) is record2

        # The last session ends: now the tab closes.
        record2.client.on_exit(0, None, 100)
        assert _pump(lambda: not _page_in_view(window, page)), "tab not closed after last session"
    finally:
        window.destroy()


@needs_display
def test_split_exit_dims_only_ended_pane_when_tab_kept(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With Close Tab on Exit off, one ended split pane dims — not the tab.

    Regression: ``pac-disconnected`` was applied to the page container, so
    one dead split pane greyed the whole tab including live, typable
    siblings.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = False
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        record1 = sm.get_all_sessions()[0]
        page = record1.tab_page
        tm = window._tab_manager
        assert tm is not None
        controller = tm.get_pane_controller(page)
        assert controller is not None
        window._on_split(horizontal=True)
        record2 = next(r for r in sm.get_all_sessions() if r is not record1)
        child = page.get_child()
        assert child is not None

        record1.client.on_exit(0, None, 100)
        assert sm.session_count == 1
        assert len(controller.leaves) == 2, "kept split pane must remain in the layout"
        assert record1.terminal_widget.has_css_class("pac-disconnected")
        assert not record2.terminal_widget.has_css_class("pac-disconnected")
        assert not child.has_css_class("pac-disconnected"), (
            "page container dimmed — that greys the live split sibling too"
        )
    finally:
        window.destroy()


@needs_display
def test_split_connecting_spinner_clears_on_its_own_pane(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A split pane's "Connecting…" overlay follows its own session, not focus.

    Regression (field report 2026-12-30): split from the third pane, click
    back onto the source pane, then close the source pane — the new split
    kept spinning forever. ``_set_tab_loading`` acted on the focused pane,
    so the new session's first output hid the focused source pane's overlay
    and left the new pane's overlay visible.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = True
    store.config.settings.behavior.connected_pattern = ""
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        rec_a = sm.get_all_sessions()[0]
        page = rec_a.tab_page
        tm = window._tab_manager
        assert tm is not None
        controller = tm.get_pane_controller(page)
        assert controller is not None
        rec_a.client.on_output(b"prompt")

        # Three live split panes, all connected.
        window._on_split(horizontal=True)
        rec_b = next(r for r in sm.get_all_sessions() if r is not rec_a)
        rec_b.client.on_output(b"prompt")
        window._on_split(horizontal=True)
        rec_c = next(r for r in sm.get_all_sessions() if r not in (rec_a, rec_b))
        rec_c.client.on_output(b"prompt")

        # Close the first (initial) pane, leaving B and C.
        rec_a.client.on_exit(0, None, 100)
        assert _pump(lambda: len(controller.leaves) == 2)

        # Split from C -> new pane D; while D is connecting, focus stays on
        # the source pane C (the user clicks it to close it).
        leaf_c = next(leaf for leaf in controller.leaves if leaf.terminal is rec_c.terminal_widget)
        controller._focused_leaf = leaf_c
        window._on_split(horizontal=True)
        rec_d = next(r for r in sm.get_all_sessions() if r not in (rec_b, rec_c))
        assert rec_d.terminal_widget._connecting_overlay.get_visible() is True
        assert page.get_loading() is True
        controller._focused_leaf = next(
            leaf for leaf in controller.leaves if leaf.terminal is rec_c.terminal_widget
        )

        # D's first output arrives while the source pane C has focus. It must
        # clear D's own overlay (the old bug left D spinning).
        rec_d.client.on_output(b"prompt")
        assert rec_d.terminal_widget._connecting_overlay.get_visible() is False, (
            "new split pane kept its Connecting overlay after its session connected"
        )
        assert page.get_loading() is False

        # Closing the source pane C still leaves D displayed and not spinning.
        rec_c.client.on_exit(0, None, 100)
        assert _pump(lambda: len(controller.leaves) == 2)
        assert all(leaf.terminal is not rec_c.terminal_widget for leaf in controller.leaves)
        assert any(leaf.terminal is rec_d.terminal_widget for leaf in controller.leaves)
        assert rec_d.terminal_widget._connecting_overlay.get_visible() is False
    finally:
        window.destroy()


@needs_display
def test_split_connecting_spinner_tracks_each_connecting_pane(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab spinner stays on until every connecting split pane has output."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.connected_pattern = ""
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        rec_a = sm.get_all_sessions()[0]
        page = rec_a.tab_page
        assert rec_a.terminal_widget._connecting_overlay.get_visible() is True
        window._on_split(horizontal=True)
        rec_b = next(r for r in sm.get_all_sessions() if r is not rec_a)
        assert rec_b.terminal_widget._connecting_overlay.get_visible() is True
        assert page.get_loading() is True

        # B connects first: only B's overlay clears; the tab stays loading
        # while A is still connecting.
        rec_b.client.on_output(b"prompt")
        assert rec_b.terminal_widget._connecting_overlay.get_visible() is False
        assert rec_a.terminal_widget._connecting_overlay.get_visible() is True
        assert page.get_loading() is True

        # A connects: now the overlay and tab spinner clear.
        rec_a.client.on_output(b"prompt")
        assert rec_a.terminal_widget._connecting_overlay.get_visible() is False
        assert page.get_loading() is False
    finally:
        window.destroy()


@needs_display
def test_close_pane_terminates_only_its_session(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close Pane must stop that pane's backend and spare the sibling.

    Regression: the action only dropped the widget; the pane's session kept
    running orphaned with no terminal attached.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)

    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = True
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        record1 = sm.get_all_sessions()[0]
        page = record1.tab_page
        tm = window._tab_manager
        assert tm is not None
        controller = tm.get_pane_controller(page)
        assert controller is not None
        window._on_split(horizontal=True)
        record2 = next(r for r in sm.get_all_sessions() if r is not record1)
        terminal2 = record2.terminal_widget

        # The new pane is focused: Close Pane targets record2's session only.
        assert window._on_close_pane() is True
        assert len(controller.leaves) == 1
        assert controller.leaves[0].terminal is record1.terminal_widget
        assert any(r is record1 for r in sm.get_all_sessions())
        assert record2.pane_closed is True

        # Its deferred backend exit must not close the tab with the sibling.
        record2.client.on_exit(-15, None, 100)
        assert _pump(lambda: sm.session_count == 1)
        assert _page_in_view(window, page), "closing a pane closed the whole tab"
        assert terminal2 is not controller.leaves[0].terminal
    finally:
        window.destroy()


@needs_display
def test_auto_reconnect_schedules_on_exit_and_resumes_same_tab(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (audit 2026-12-30): automatic reconnect was dead.

    ``_cleanup_session`` popped the record before scheduling the timer, so
    ``_execute_reconnect`` could not find it, returned immediately, never
    opened a replacement, and never emitted ``ended`` — the tab stayed stuck
    on "Reconnecting..." forever.
    """
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(
        id=uuid.uuid4().hex,
        name="local-reconnect",
        type=ConnectionType.LOCAL,
        options=ConnectionOptions(
            reconnect=ReconnectPolicy(enabled=True, max_attempts=2, backoff_ms=20)
        ),
    )
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        record = sm.get_all_sessions()[0]
        page = record.tab_page
        terminal = record.terminal_widget
        assert page is not None

        record.client.on_exit(1, None, 100)
        assert sm.session_count == 0
        pending = sm.get_pending_reconnects()
        assert [r.session_id for r in pending] == [record.session_id]
        assert record.reconnect_attempt == 1
        assert _page_in_view(window, page), "pending reconnect must keep its tab"

        assert _pump(lambda: sm.session_count == 1), "scheduled reconnect never ran"
        new_record = sm.get_all_sessions()[0]
        assert new_record.session_id != record.session_id
        assert new_record.tab_page is page, "reconnect must reuse the same tab"
        assert new_record.terminal_widget is terminal, "reconnect must reuse the same pane"
        assert new_record.reconnect_attempt == 1
        assert getattr(page, "_pac_session_record", None) is new_record
        assert sm.get_pending_reconnects() == []
    finally:
        window.destroy()


@needs_display
def test_closing_tab_cancels_pending_reconnect(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pending auto-reconnect must not fire into a closed tab."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = ConfigStore(tmp_path / "pac.yml")
    conn = Connection(
        id=uuid.uuid4().hex,
        name="local-reconnect",
        type=ConnectionType.LOCAL,
        options=ConnectionOptions(
            reconnect=ReconnectPolicy(enabled=True, max_attempts=2, backoff_ms=5000)
        ),
    )
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        tm = window._tab_manager
        assert sm is not None and tm is not None
        window._open_connection(conn)
        record = sm.get_all_sessions()[0]
        page = record.tab_page
        assert page is not None

        record.client.on_exit(1, None, 100)
        assert len(sm.get_pending_reconnects()) == 1
        assert record.reconnect_timer_id is not None

        tm.close_page_without_confirmation(page)
        assert sm.get_pending_reconnects() == []
        assert record.reconnect_cancelled is True
        assert record.reconnect_timer_id is None
    finally:
        window.destroy()


@needs_display
def test_connecting_timeout_is_per_pane_not_page(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (audit 2026-12-30): one pane's connecting timeout cleared
    every split sibling on the tab early. Each pane owns its own timeout."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.connected_pattern = ""
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        real_add_seconds = main_window_module.GLib.timeout_add_seconds
        scheduled: dict[int, tuple[object, tuple[object, ...]]] = {}

        def fake_add_seconds(_seconds: int, callback: object, *args: object) -> int:
            source_id = real_add_seconds(3600, lambda: True)
            scheduled[source_id] = (callback, args)
            return source_id

        monkeypatch.setattr(main_window_module.GLib, "timeout_add_seconds", fake_add_seconds)

        sm = window._session_manager
        assert sm is not None
        window._open_connection(conn)
        rec_a = sm.get_all_sessions()[0]
        page = rec_a.tab_page
        assert page is not None
        window._on_split(horizontal=True)
        rec_b = next(r for r in sm.get_all_sessions() if r is not rec_a)

        key_a = id(rec_a.terminal_widget)
        key_b = id(rec_b.terminal_widget)
        timers = dict(window._connecting_timers[id(page)])
        assert set(timers) == {key_a, key_b}
        assert timers[key_a] != timers[key_b]

        callback_a, args_a = scheduled[timers[key_a]]
        assert args_a == (page, key_a)
        assert callback_a(*args_a) == GLib.SOURCE_REMOVE  # type: ignore[operator]
        GLib.source_remove(timers[key_a])

        assert rec_a.terminal_widget._connecting_overlay.get_visible() is False
        assert rec_b.terminal_widget._connecting_overlay.get_visible() is True, (
            "A's timeout cleared B's still-connecting overlay"
        )
        assert page.get_loading() is True, "tab spinner stopped while B still connects"
        assert key_b in window._connecting_timers[id(page)]

        rec_b.client.on_output(b"ready\n")
        assert rec_b.terminal_widget._connecting_overlay.get_visible() is False
        assert page.get_loading() is False
        assert id(page) not in window._connecting_timers
    finally:
        window.destroy()


@needs_display
def test_background_split_pane_exit_does_not_grab_focus(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (audit 2026-12-30): a session ending in a background split
    tab grabbed focus for its sibling, pulling keyboard focus out of the tab
    the user was working in."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = True
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        tm = window._tab_manager
        assert sm is not None and tm is not None
        window._open_connection(conn)
        rec_a = sm.get_all_sessions()[0]
        page = rec_a.tab_page
        assert page is not None
        controller = tm.get_pane_controller(page)
        assert controller is not None
        window._on_split(horizontal=True)
        rec_b = next(r for r in sm.get_all_sessions() if r is not rec_a)
        leaf_a = next(leaf for leaf in controller.leaves if leaf.terminal is rec_a.terminal_widget)
        leaf_b = next(leaf for leaf in controller.leaves if leaf.terminal is rec_b.terminal_widget)
        # A was the last focused pane before the user switched tabs.
        controller._focused_leaf = leaf_a

        other = tm.new_local_shell()
        _pump_idle(0.2)
        assert tm._tab_view.get_selected_page() is other

        grabbed: list[object] = []
        orig_grab = Gtk.Widget.grab_focus

        def spy(widget: Gtk.Widget) -> bool:
            grabbed.append(widget)
            return orig_grab(widget)

        monkeypatch.setattr(Gtk.Widget, "grab_focus", spy)

        rec_a.client.on_exit(0, None, 100)
        assert _pump(lambda: len(controller.leaves) == 1)
        assert controller.leaves[0] is leaf_b
        assert controller.focused_leaf is leaf_b
        assert tm._tab_view.get_selected_page() is other
        assert rec_b.terminal_widget.get_terminal() not in grabbed, (
            "background split-pane exit grabbed focus for its sibling"
        )
    finally:
        window.destroy()


@needs_display
def test_foreground_split_pane_exit_focuses_sibling(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The selected tab still hands focus to the surviving sibling on exit."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    store = ConfigStore(tmp_path / "pac.yml")
    store.config.settings.behavior.close_tab_on_exit = True
    conn = Connection(id=uuid.uuid4().hex, name="local-test", type=ConnectionType.LOCAL)
    store.add_connection(conn)

    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        sm = window._session_manager
        tm = window._tab_manager
        assert sm is not None and tm is not None
        window._open_connection(conn)
        rec_a = sm.get_all_sessions()[0]
        page = rec_a.tab_page
        assert page is not None
        controller = tm.get_pane_controller(page)
        assert controller is not None
        window._on_split(horizontal=True)
        rec_b = next(r for r in sm.get_all_sessions() if r is not rec_a)
        leaf_a = next(leaf for leaf in controller.leaves if leaf.terminal is rec_a.terminal_widget)
        controller._focused_leaf = leaf_a

        grabbed: list[object] = []
        orig_grab = Gtk.Widget.grab_focus

        def spy(widget: Gtk.Widget) -> bool:
            grabbed.append(widget)
            return orig_grab(widget)

        monkeypatch.setattr(Gtk.Widget, "grab_focus", spy)

        rec_a.client.on_exit(0, None, 100)
        assert _pump(lambda: len(controller.leaves) == 1)
        assert rec_b.terminal_widget.get_terminal() in grabbed
    finally:
        window.destroy()
