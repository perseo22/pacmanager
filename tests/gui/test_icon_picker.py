"""Tests for the icon and color picker (P5-11).

Pure-logic tests (color parsing, curated lists, persistence) run headless.
Widget/dialog tests require a display, per plan §13.4.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection  # noqa: E402
from pac_manager.ui.widgets.icon_color_picker import (  # noqa: E402
    CURATED_ICONS,
    GENERIC_ICON,
    PALETTE_COLORS,
    ColorPickerDialog,
    IconPickerDialog,
    attach_color_picker,
    attach_icon_picker,
    available_curated_icons,
    color_to_hex,
    icon_available,
    make_color_dot,
    parse_color,
)

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)

HEX_RE = re.compile(r"^#[0-9a-f]{6}$")


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


# --------------------------------------------------------------------------
# Pure logic (headless)
# --------------------------------------------------------------------------


def test_curated_icons_are_symbolic_and_unique() -> None:
    assert len(CURATED_ICONS) >= 20
    assert len(set(CURATED_ICONS)) == len(CURATED_ICONS)
    for name in CURATED_ICONS:
        assert name.endswith("-symbolic"), name


def test_palette_colors_are_valid_hex() -> None:
    assert len(PALETTE_COLORS) >= 6
    labels = [label for label, _ in PALETTE_COLORS]
    assert len(set(labels)) == len(labels)
    for _label, hex_value in PALETTE_COLORS:
        assert HEX_RE.match(hex_value), hex_value
        assert parse_color(hex_value) is not None


def test_parse_color_hex_six() -> None:
    rgba = parse_color("#ff8000")
    assert rgba is not None
    assert round(rgba.red, 2) == pytest.approx(1.0, abs=0.01)
    assert round(rgba.green, 2) == pytest.approx(128 / 255, abs=0.01)
    assert rgba.blue == pytest.approx(0.0, abs=0.01)


def test_parse_color_named() -> None:
    assert parse_color("red") is not None
    assert parse_color("notacolor") is None


def test_parse_color_empty_and_none() -> None:
    assert parse_color(None) is None
    assert parse_color("") is None
    assert parse_color("   ") is None


def test_color_to_hex_roundtrip() -> None:
    for _label, hex_value in PALETTE_COLORS:
        rgba = parse_color(hex_value)
        assert rgba is not None
        assert color_to_hex(rgba) == hex_value


def test_icon_available_empty_is_false() -> None:
    assert icon_available("") is False
    assert icon_available(None) is False


def test_icon_available_never_raises_on_garbage() -> None:
    # Headless returns True (trust); with a display it consults the theme.
    # Either way it must return a bool without raising.
    assert isinstance(icon_available("\x00 not an icon %%"), bool)


def test_available_curated_icons_is_subset() -> None:
    available = available_curated_icons()
    assert set(available) <= set(CURATED_ICONS)
    assert available  # never empty: falls back to the full list


def test_make_color_dot_default_is_outline() -> None:
    dot = make_color_dot(None, 12)
    assert isinstance(dot, Gtk.DrawingArea)
    assert getattr(dot, "_pac_dot_rgba", None) is None


def test_icon_color_persistence(tmp_path: Path) -> None:
    """Selections persist: icon/color survive a save/reload round-trip."""
    path = tmp_path / "pac.yml"
    store = ConfigStore(path)
    store.load()
    conn = Connection(id=uid(11), name="web-01", host="web-01.example.com")
    conn.icon = "folder-symbolic"
    conn.color = "#e01b24"
    store.add_connection(conn)
    store.save()
    store.close()

    reloaded = ConfigStore(path)
    reloaded.load()
    found = reloaded.config.tree.get(uid(11))
    assert found.icon == "folder-symbolic"
    assert found.color == "#e01b24"
    reloaded.close()


# --------------------------------------------------------------------------
# Widget/dialog tests (require a display)
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def adw_initialized() -> Iterator[None]:
    Adw.init()
    yield


def _first_flow_child_button(flow: Gtk.FlowBox) -> Gtk.Button:
    child = flow.get_first_child()
    assert child is not None, "flow box is empty"
    button = child.get_child()
    assert isinstance(button, Gtk.Button)
    return button


@needs_display
def test_icon_picker_dialog_creation(adw_initialized: None) -> None:
    dialog = IconPickerDialog(current="folder-symbolic")
    assert dialog.get_title() == "Choose Icon"
    names = dialog.icon_names()
    assert names, "grid should not be empty"
    assert set(names) <= set(available_curated_icons())
    assert "folder-symbolic" in names or not icon_available("folder-symbolic")


@needs_display
def test_icon_picker_search_filters(adw_initialized: None) -> None:
    dialog = IconPickerDialog()
    total = len(dialog.icon_names())
    dialog.search_entry.set_text("folder")
    names = dialog.icon_names()
    assert 0 < len(names) <= total
    for name in names:
        assert "folder" in name


@needs_display
def test_icon_picker_unknown_query_offers_custom_name(adw_initialized: None) -> None:
    dialog = IconPickerDialog()
    dialog.search_entry.set_text("zzz-no-such-icon")
    assert dialog.icon_names() == ["zzz-no-such-icon"]


@needs_display
def test_icon_picker_pick_and_clear(adw_initialized: None) -> None:
    picked: list[str | None] = []
    dialog = IconPickerDialog(on_pick=picked.append)
    first = dialog.icon_names()[0]
    _first_flow_child_button(dialog.icons_flow).emit("clicked")
    assert picked == [first]

    picked.clear()
    dialog2 = IconPickerDialog(on_pick=picked.append)
    dialog2.clear_button.emit("clicked")
    assert picked == [None]


@needs_display
def test_color_picker_palette_and_clear(adw_initialized: None) -> None:
    picked: list[str | None] = []
    dialog = ColorPickerDialog(on_pick=picked.append)
    assert dialog.palette_hexes() == [hex_value for _, hex_value in PALETTE_COLORS]

    _first_flow_child_button(dialog.palette_flow).emit("clicked")
    assert picked == [PALETTE_COLORS[0][1]]

    picked.clear()
    dialog2 = ColorPickerDialog(current="#3584e4", on_pick=picked.append)
    dialog2.clear_button.emit("clicked")
    assert picked == [None]


@needs_display
def test_attach_icon_picker_preview_sync(adw_initialized: None) -> None:
    entry = Adw.EntryRow()
    button = attach_icon_picker(entry, "Pick icon…")
    assert isinstance(button, Gtk.Button)

    entry.set_text("folder-symbolic")
    image = button.get_child()
    assert isinstance(image, Gtk.Image)
    assert image.get_icon_name() == "folder-symbolic"

    entry.set_text("no-such-icon-xyz")
    assert image.get_icon_name() == GENERIC_ICON

    entry.set_text("")
    assert image.get_icon_name() == GENERIC_ICON
    assert image.get_opacity() == pytest.approx(0.4)


@needs_display
def test_attach_color_picker_preview_sync(adw_initialized: None) -> None:
    entry = Adw.EntryRow()
    button = attach_color_picker(entry, "Pick color…")

    entry.set_text("#e01b24")
    dot = button.get_child()
    assert isinstance(dot, Gtk.DrawingArea)
    rgba = getattr(dot, "_pac_dot_rgba", None)
    assert isinstance(rgba, Gdk.RGBA)
    assert rgba.red == pytest.approx(224 / 255, abs=0.01)

    entry.set_text("junk")
    assert getattr(button.get_child(), "_pac_dot_rgba", None) is None


def _pump(seconds: float = 0.3) -> None:
    """Run the default main context for *seconds* (maps/presents widgets)."""
    import time
    import warnings

    from gi.repository import GLib

    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    # PyGObject's asyncio integration emits a deprecation warning per main
    # context iteration on Python 3.14; not interesting for these tests.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        while time.monotonic() < deadline:
            ctx.iteration(False)


def _stack_child_count(stack: Gtk.Stack) -> int:
    """Count the pages in *stack* by walking the child chain."""
    count = 0
    child = stack.get_first_child()
    while child is not None:
        count += 1
        child = child.get_next_sibling()
    return count


@needs_display
def test_connection_editor_has_icon_color_pick_buttons(
    adw_initialized: None, tmp_path: Path
) -> None:
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    parent = Gtk.Window()
    conn = Connection(id=uid(21), name="web-01", host="web-01.example.com")
    conn.icon = "folder-symbolic"
    conn.color = "#e01b24"

    editor = ConnectionEditor(parent, store, connection=conn)
    assert isinstance(editor._icon_pick_button, Gtk.Button)
    assert isinstance(editor._color_pick_button, Gtk.Button)
    assert editor._icon_entry.get_text() == "folder-symbolic"
    assert editor._color_entry.get_text() == "#e01b24"

    # Presenting used to crash (embedded Adw.PreferencesWindow tripped a
    # gtk_widget_root assertion); guard against regressions. The editor is
    # an Adw.Window now (resizable), so present() takes no parent.
    editor.present()
    _pump()
    assert editor.get_mapped()
    assert _stack_child_count(editor._pages_stack) == 8
    assert editor._pages_stack.get_child_by_name("general") is not None

    editor.close()
    parent.destroy()
    store.close()


def _pump_gui(seconds: float) -> None:
    """Pump the main context, silencing the asyncio-policy deprecation spam."""
    import time
    import warnings

    from gi.repository import GLib

    ctx = GLib.MainContext.default()
    end = time.monotonic() + seconds
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        while time.monotonic() < end:
            ctx.iteration(False)


@needs_display
def test_terminal_hyperlink_setup_and_detection(adw_initialized: None) -> None:
    """Hyperlinks are enabled at construction and OSC 8 links are detected.

    Regression guard: the setup once ended up orphaned inside
    hide_search_bar(), so allow_hyperlink was never set at construction.
    """
    from pac_manager.ui.terminal import TerminalWidget

    tw = TerminalWidget()
    # Construction-time setup (the regression this guards).
    assert tw.terminal.get_allow_hyperlink() is True

    win = Adw.ApplicationWindow()
    win.set_content(tw)
    win.present()
    _pump_gui(0.5)

    # Feed an OSC 8 hyperlink around the word "link" (row 0).
    tw.feed(b"\x1b]8;;https://example.com\x07link\x1b]8;;\x07\nplain line\n")
    _pump_gui(0.5)

    assert tw._link_at(10, 10) == "https://example.com"
    assert tw._link_at(2, 40) is None  # second row has no link

    win.destroy()


@needs_display
def test_terminal_hyperlink_scheme_filtering(adw_initialized: None) -> None:
    """Only safe URI schemes are offered (VTE does not validate returned strings)."""
    from pac_manager.ui.terminal import TerminalWidget

    tw = TerminalWidget()
    tw.terminal.check_hyperlink_at = lambda x, y: "https://ok.example"  # type: ignore[method-assign]
    assert tw._link_at(0, 0) == "https://ok.example"

    tw.terminal.check_hyperlink_at = lambda x, y: "javascript:alert(1)"  # type: ignore[method-assign]
    assert tw._link_at(0, 0) is None

    tw.terminal.check_hyperlink_at = lambda x, y: "not a uri at all"  # type: ignore[method-assign]
    assert tw._link_at(0, 0) is None

    tw.terminal.check_hyperlink_at = lambda x, y: ""  # type: ignore[method-assign]
    assert tw._link_at(0, 0) is None


@needs_display
def test_terminal_search_bar(adw_initialized: None) -> None:
    """The floating search bar reveals, searches incrementally, and closes."""
    from pac_manager.ui.terminal import TerminalWidget

    tw = TerminalWidget()
    assert tw._search_revealer.get_reveal_child() is False

    tw.show_search_bar()
    assert tw._search_revealer.get_reveal_child() is True

    # Typing triggers the incremental search without crashing (empty
    # terminal -> no match, which is fine).
    tw._search_entry.set_text("hello")
    assert tw._search_entry.get_text() == "hello"

    tw.hide_search_bar()
    assert tw._search_revealer.get_reveal_child() is False
    assert tw._search_entry.get_text() == ""


@needs_display
def test_editor_parent_group_roundtrip(adw_initialized: None, tmp_path: Path) -> None:
    """The parent-group combo maps selection -> id and back (P5 audit fix)."""
    from pac_manager.core.model import Group
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    group = Group(id=uid(41), name="Parent Group")
    store.add_group(group)
    conn = Connection(id=uid(42), name="child", host="h", parent=group.id)
    store.add_connection(conn)
    store.save()

    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, connection=conn)

    # The combo shows the current parent…
    selected = editor._parent_combo.get_selected()
    assert editor._parent_group_ids[selected] == group.id

    # …collecting form data preserves it…
    editor._collect_form_data()
    assert editor._connection.parent == group.id

    # …and moving to Root clears it.
    editor._parent_combo.set_selected(0)
    editor._collect_form_data()
    assert editor._connection.parent is None

    parent.destroy()
    store.close()


@needs_display
def test_connection_editor_collect_roundtrip(adw_initialized: None, tmp_path: Path) -> None:
    """_collect_form_data reads list rows correctly (regression: it used to
    call the nonexistent ListBox.get_n_items()/row.get_title() and crashed
    every connection save)."""
    from pac_manager.ui.editor.connection_editor import ConnectionEditor

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, connection=None)

    editor._name_row.set_text("rt-conn")
    editor._host_entry.set_text("rt.example.com")
    editor._append_text_row(editor._pre_commands_list, "echo pre")
    editor._append_text_row(editor._env_list, "FOO=bar")
    editor._append_text_row(editor._extra_args_list, "-v")

    editor._collect_form_data()

    assert editor._connection.name == "rt-conn"
    assert editor._connection.host == "rt.example.com"
    assert editor._connection.commands.pre == ["echo pre"]
    assert editor._connection.options.env == {"FOO": "bar"}
    assert editor._connection.options.extra_args == ["-v"]

    parent.destroy()
    store.close()


@needs_display
def test_group_editor_parent_excludes_descendants(adw_initialized: None, tmp_path: Path) -> None:
    """A group cannot be moved into itself or its descendant (tree invariant)."""
    from pac_manager.core.model import Group
    from pac_manager.ui.editor.group_editor import GroupEditor

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    g1 = Group(id=uid(51), name="G1")
    g2 = Group(id=uid(52), name="G2", parent=g1.id)
    store.add_group(g1)
    store.add_group(g2)
    store.save()

    parent = Gtk.Window()
    editor = GroupEditor(parent, store, group=g2)

    ids = editor._parent_group_ids
    assert g2.id not in ids  # self excluded
    assert g1.id in ids  # ancestor still selectable
    selected = editor._parent_combo.get_selected()
    assert ids[selected] == g1.id  # current parent preselected

    parent.destroy()
    store.close()


@needs_display
def test_group_editor_constructs_and_presents(adw_initialized: None, tmp_path: Path) -> None:
    from pac_manager.core.model import Group
    from pac_manager.ui.editor.group_editor import GroupEditor

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    parent = Gtk.Window()
    group = Group(id=uid(31), name="Production", icon="folder-symbolic", color="#3584e4")

    editor = GroupEditor(parent, store, group=group)
    assert editor._icon_entry.get_text() == "folder-symbolic"
    assert editor._color_entry.get_text() == "#3584e4"

    editor.present()  # Adw.Window: present() takes no parent
    _pump()
    assert editor.get_mapped()
    assert _stack_child_count(editor._pages_stack) == 3
    assert editor._pages_stack.get_child_by_name("general") is not None

    editor.close()
    parent.destroy()
    store.close()
