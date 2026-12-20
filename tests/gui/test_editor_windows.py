"""GUI tests for the editor windows (Adw.Dialog -> Adw.Window migration).

The editors used to be ``Adw.Dialog`` subclasses, which libadwaita renders
fixed-size by design — users could not resize them ("sometimes I can't
resize, and that's weird"). They are regular ``Adw.Window`` subclasses now.

The tests also guard the draft-construction crashes found while converting:
the Add-* dialogs built model drafts with empty required fields
(``ValidationError``) and used APIs that do not exist on
``Adw.EntryRow``/``Adw.SpinRow`` (``set_subtitle``/``set_increments``), so
they crashed on open.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
    ExpectSettings,
)
from pac_manager.sessions import SessionManager  # noqa: E402
from pac_manager.ui.command_palette import CommandPaletteDialog  # noqa: E402
from pac_manager.ui.dialogs import DiagnosticsDialog, ShortcutsWindow  # noqa: E402
from pac_manager.ui.editor.cluster_editor import (  # noqa: E402
    ClusterDialog,
    ClusterEditor,
    ScriptDialog,
    VariableDialog,
)
from pac_manager.ui.editor.connection_editor import ConnectionEditor  # noqa: E402
from pac_manager.ui.editor.expect_editor import ExpectEditor, ExpectRuleDialog  # noqa: E402
from pac_manager.ui.editor.group_editor import GroupEditor  # noqa: E402
from pac_manager.ui.editor.keybindings_editor import KeybindingsEditor  # noqa: E402
from pac_manager.ui.editor.macro_editor import MacroDialog, MacroEditor  # noqa: E402
from pac_manager.ui.import_dialog import ImportWizard  # noqa: E402
from pac_manager.ui.pcc import PCCWindow  # noqa: E402
from pac_manager.ui.pipe_view import PipeViewWindow  # noqa: E402
from pac_manager.ui.preferences import PreferencesWindow  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)

#: Floor for a content window's default width. The field-heavy editors and
#: Preferences used to open at 600 px, which was cramped; they are resizable,
#: but the default is what the user sees first. See ``dialog_utils`` for the
#: shared sizes.
MIN_CONTENT_WINDOW_WIDTH = 800


def _pump(seconds: float = 0.15) -> None:
    """Run pending GLib iterations so present()/close() take effect."""
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _find_headerbar(widget: Gtk.Widget) -> Adw.HeaderBar | None:
    headers = _find_all(widget, Adw.HeaderBar)
    return headers[0] if headers else None


def _find_all(widget: Gtk.Widget, cls: type) -> list:
    found = []
    if isinstance(widget, cls):
        found.append(widget)
    child = widget.get_first_child()
    while child is not None:
        found.extend(_find_all(child, cls))
        child = child.get_next_sibling()
    return found


@needs_display
def test_editors_are_resizable_adw_windows(tmp_path: Path) -> None:
    """Every converted editor is an Adw.Window with a default size — an
    Adw.Dialog regression (fixed-size, not user-resizable) fails here."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    import uuid

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    store.add_connection(conn)
    parent = Gtk.Window()

    editors = [
        ConnectionEditor(parent, store, connection=conn),
        GroupEditor(parent, store),
        ClusterEditor(parent, store, [], []),
        ClusterDialog(parent, "Add Cluster", []),
        MacroEditor(parent, store, []),
        KeybindingsEditor(parent, store),
        ExpectEditor(parent, store, ExpectSettings()),
        DiagnosticsDialog(store, parent),
        PreferencesWindow(store, parent),
    ]
    try:
        for editor in editors:
            name = type(editor).__name__
            assert isinstance(editor, Adw.Window), f"{name} is not an Adw.Window"
            width, height = editor.get_default_size()
            assert width > 0 and height > 0, f"{name} has no default size"
            # Regression: the field-heavy editors and Preferences opened at
            # 600 px, which was cramped. They are resizable, but the default is
            # what the user sees first, so keep a floor.
            assert width >= MIN_CONTENT_WINDOW_WIDTH, (
                f"{name} opens {width}px wide, below the {MIN_CONTENT_WINDOW_WIDTH}px floor"
            )
            # Without an Adw.ToolbarView + Adw.HeaderBar there is no client-side
            # title bar (no border, drag area or close/minimize/maximize buttons)
            # on GTK4/Wayland.
            content = editor.get_content()
            assert isinstance(content, Adw.ToolbarView), f"{name} has no toolbar view"
            header = _find_headerbar(content)
            assert header is not None, f"{name} has no header bar"
            assert header.get_show_title(), f"{name}'s header bar hides the title"
    finally:
        for editor in editors:
            editor.close()
        parent.destroy()


@needs_display
def test_editors_and_preferences_are_independent_windows(tmp_path: Path) -> None:
    """Editors, Preferences and Diagnostics are plain independent windows:
    non-modal and NOT transient-for the parent (so they move freely, do not
    block the main window, and get their own taskbar entry)."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    import uuid

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    store.add_connection(conn)
    parent = Gtk.Window()

    from pac_manager.ui.dialogs import DiagnosticsDialog
    from pac_manager.ui.editor.connection_editor import show_connection_editor
    from pac_manager.ui.preferences import PreferencesWindow

    show_connection_editor(parent, store, conn)
    prefs = PreferencesWindow(store, parent)
    prefs.present()
    DiagnosticsDialog.show(store, parent)
    # ClusterDialog is opened from the ClusterEditor's Add handler, which used
    # to force modal/transient on it.
    cluster_editor = ClusterEditor(parent, store, [], [])
    cluster_editor._on_add_cluster(None)  # type: ignore[arg-type]

    toplevels = Gtk.Window.get_toplevels()
    windows = [toplevels.get_item(i) for i in range(toplevels.get_n_items())]
    found = {
        type(w).__name__: w
        for w in windows
        if type(w).__name__
        in {"ConnectionEditor", "PreferencesWindow", "DiagnosticsDialog", "ClusterDialog"}
    }
    try:
        assert set(found) == {
            "ConnectionEditor",
            "PreferencesWindow",
            "DiagnosticsDialog",
            "ClusterDialog",
        }
        for name, editor in found.items():
            assert not editor.get_modal(), f"{name} is still modal"
            assert editor.get_transient_for() is None, f"{name} is still transient-for a parent"
    finally:
        for editor in found.values():
            editor.close()
        parent.destroy()


@needs_display
def test_content_windows_share_titlebar_chrome(tmp_path: Path) -> None:
    """Every top-level content window has the same title bar: a ToolbarView
    with one shown-title HeaderBar, ``pac-window`` styling and the three
    standard window controls (close/minimize/maximize).

    Regression: ImportWizard/CommandPalette were modal and transient and
    the tab overview had no shared chrome; modal/transient title bars in
    libadwaita drop minimize/maximize, and raw Box+HeaderBar windows had
    different header padding/heights than the ToolbarView windows.
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    import uuid

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    store.add_connection(conn)
    parent = Gtk.Window()

    factories = [
        ("PreferencesWindow", lambda: PreferencesWindow(store, parent)),
        ("ConnectionEditor", lambda: ConnectionEditor(parent, store, connection=conn)),
        ("GroupEditor", lambda: GroupEditor(parent, store)),
        ("ClusterEditor", lambda: ClusterEditor(parent, store, [], [])),
        ("ClusterDialog", lambda: ClusterDialog(parent, "Add Cluster", [])),
        ("MacroEditor", lambda: MacroEditor(parent, store, [])),
        ("KeybindingsEditor", lambda: KeybindingsEditor(parent, store)),
        ("ExpectEditor", lambda: ExpectEditor(parent, store, ExpectSettings())),
        ("DiagnosticsDialog", lambda: DiagnosticsDialog(store, parent)),
        ("ShortcutsWindow", lambda: ShortcutsWindow(parent)),
        ("ImportWizard", lambda: ImportWizard(parent, store)),
        ("PCCWindow", lambda: PCCWindow(parent, SessionManager(), store)),
        ("PipeViewWindow", lambda: PipeViewWindow(parent, SessionManager(), store)),
        (
            "CommandPaletteDialog",
            lambda: CommandPaletteDialog(parent=parent, items=[], on_activate=lambda _item: None),
        ),
    ]
    header_heights: list[tuple[str, int]] = []
    try:
        for name, factory in factories:
            window = factory()
            try:
                assert isinstance(window, Adw.Window), f"{name} is not an Adw.Window"
                assert "pac-window" in window.get_css_classes(), f"{name} lacks pac-window"
                assert not window.get_modal(), f"{name} is modal"
                assert window.get_transient_for() is None, f"{name} is transient"
                window.present()
                _pump()
                content = window.get_content()
                assert isinstance(content, Adw.ToolbarView), f"{name} has no ToolbarView"
                headers = _find_all(content, Adw.HeaderBar)
                assert len(headers) == 1, f"{name} has {len(headers)} header bars"
                header = headers[0]
                assert header.get_show_title(), f"{name}'s header bar hides the title"
                assert header.get_height() > 0, f"{name}'s header bar was not allocated"
                header_heights.append((name, header.get_height()))
                buttons = [
                    button
                    for controls in _find_all(header, Gtk.WindowControls)
                    for button in _find_all(controls, Gtk.Button)
                ]
                assert len(buttons) == 3, f"{name} has {len(buttons)} window controls"
                classes = {cls for button in buttons for cls in button.get_css_classes()}
                assert {"minimize", "maximize", "close"} <= classes, f"{name}: {classes}"
            finally:
                window.destroy()
                _pump(0.05)
    finally:
        parent.destroy()
        store.close()
    assert len({height for _name, height in header_heights}) == 1, header_heights


@needs_display
def test_add_dialogs_construct_without_draft_crashes(tmp_path: Path) -> None:
    """The Add-* dialogs open: their model drafts use placeholder values
    (empty required fields raised ValidationError) and no removed row/spin
    APIs (EntryRow.set_subtitle, SpinRow.set_increments)."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    parent = Gtk.Window()

    dialogs = [
        VariableDialog(parent, "Add Variable"),
        ScriptDialog(parent, "Add Script"),
        MacroDialog(parent, "Add Macro"),
        ExpectRuleDialog(parent, "Add Rule"),
    ]
    try:
        for dialog in dialogs:
            # Construction is where every one of these used to crash.
            assert dialog is not None
    finally:
        for dialog in dialogs:
            dialog.close()  # Adw.Dialog has close(), not destroy()
        parent.destroy()


@needs_display
def test_content_windows_close_on_escape(tmp_path: Path) -> None:
    """Every content window carries a close_on_escape controller and closes
    when Escape is pressed.

    Gtk.Window has no built-in Escape handling (unlike Adw.Dialog, which
    libadwaita closes on Escape/dimming automatically), so without the
    controller Escape did nothing in these windows.
    """
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    import uuid

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    store.add_connection(conn)
    parent = Gtk.Window()

    windows = [
        ConnectionEditor(parent, store, connection=conn),
        GroupEditor(parent, store),
        ClusterEditor(parent, store, [], []),
        ClusterDialog(parent, "Add Cluster", []),
        MacroEditor(parent, store, []),
        KeybindingsEditor(parent, store),
        ExpectEditor(parent, store, ExpectSettings()),
        DiagnosticsDialog(store, parent),
        ShortcutsWindow(parent),
        ImportWizard(parent, store),
        PCCWindow(parent, SessionManager(), store),
        PipeViewWindow(parent, SessionManager(), store),
    ]
    try:
        for window in windows:
            name = type(window).__name__
            controller = getattr(window, "_escape_controller", None)
            assert controller is not None, f"{name} has no Escape controller"
            window.present()
            _pump()
            assert window.get_visible(), f"{name} did not show"
            controller.emit("key-pressed", Gdk.KEY_Escape, 0, 0)
            _pump()
            assert not window.get_visible(), f"{name} did not close on Escape"
    finally:
        for window in windows:
            window.destroy()
        parent.destroy()


@needs_display
def test_connection_editor_starts_clean_and_tracks_edits(tmp_path: Path) -> None:
    """Opening an existing connection must not mark the form dirty: the
    terminal-inherit switch handler is wired during page building, so
    _populate_form() used to fire _mark_dirty() and every editor opened in
    the discard-changes state (X and Escape both prompted). Real edits
    still mark it dirty."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    import uuid

    conn = Connection(id=uuid.uuid4().hex, name="c", type=ConnectionType.SSH, host="h")
    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, connection=conn)
    try:
        assert not editor._dirty
        editor._name_row.set_text("renamed")
        assert editor._dirty
    finally:
        editor.destroy()
        parent.destroy()
