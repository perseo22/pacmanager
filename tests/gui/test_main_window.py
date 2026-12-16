"""GUI smoke tests for the main window skeleton (P0-05).

Skipped when no display is available, per plan §13.4. CI runs these under
``xvfb-run``; locally they use the active session display.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
from pac_manager.ui import main_window  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PACManagerTest{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


@pytest.fixture
def window(application: Adw.Application) -> Iterator[main_window.PacManagerWindow]:
    created = main_window.PacManagerWindow(application=application)
    yield created
    created.destroy()


def test_window_title_and_two_panes(window: main_window.PacManagerWindow) -> None:
    assert window.get_title() == constants.APP_NAME == "PAC Manager"
    assert isinstance(window.split_view, Adw.OverlaySplitView)
    # The split view's sidebar is the host box wrapping the ConnectionSidebar
    # and its drag-to-resize grip (OverlaySplitView has no built-in resize).
    assert window.split_view.get_sidebar() is window._sidebar_host
    assert window._sidebar_host.get_first_child() is window.sidebar
    assert window.split_view.get_content() is window.content
    assert window.split_view.get_show_sidebar()


def test_header_has_title_and_menu_placeholder(window: main_window.PacManagerWindow) -> None:
    header = window.header_bar
    assert isinstance(header, Adw.HeaderBar)
    # Content is now ToastOverlay containing ToolbarView
    toast_overlay = window.get_content()
    assert isinstance(toast_overlay, Adw.ToastOverlay)
    assert toast_overlay.get_child() is window.toolbar_view
    assert header.get_ancestor(Adw.ToolbarView) is window.toolbar_view
    assert isinstance(window.title_widget, Gtk.Label)
    assert window.title_widget.get_label() == constants.APP_NAME
    assert window.menu_button.get_icon_name() == "open-menu-symbolic"
    assert window.menu_button.get_ancestor(Adw.HeaderBar) is header


def test_stylesheet_is_loaded_once_per_display(
    window: main_window.PacManagerWindow,
) -> None:
    path = main_window.style_file()
    assert path.is_file()
    assert isinstance(window.style_provider, Gtk.CssProvider)
    assert main_window.install_styles(window.get_display()) is window.style_provider


def test_closing_last_window_leaves_no_windows(
    application: Adw.Application, window: main_window.PacManagerWindow
) -> None:
    window.present()
    assert window in application.get_windows()

    window.close()

    assert window not in application.get_windows()
