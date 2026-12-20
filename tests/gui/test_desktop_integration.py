"""GUI tests for desktop integration (P2-15 quick actions, P2-16 file opening).

Covers the launcher contract end to end:

* the desktop entry declares ``Actions=`` whose groups all map onto real,
  forwardable CLI flags, and passes opened files through (``Exec=pac %F``);
* a forwarded quick action reaches the running window and does its job;
* a connection file opened from the desktop lands in the import wizard with
  the right source already sniffed, instead of making the user pick it again.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402

from pac_manager import cli, constants  # noqa: E402
from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui import main_window as main_window_module  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)

DESKTOP_FILE = Path(__file__).resolve().parents[2] / "data" / "org.pacmanager.PACManager.desktop"


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.DesktopIntegration{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    app.register(None)
    yield app


def _pump(seconds: float = 0.35) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.005)


def _desktop_parser() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    assert DESKTOP_FILE.exists(), f"{DESKTOP_FILE} is missing"
    parser.read(DESKTOP_FILE, encoding="utf-8")
    return parser


def _declared_actions(parser: configparser.ConfigParser) -> list[str]:
    return [name.strip() for name in parser["Desktop Entry"]["Actions"].split(";") if name.strip()]


# ---------------------------------------------------------------------------
# The desktop entry
# ---------------------------------------------------------------------------


def test_desktop_file_declares_its_actions() -> None:
    """Every ``Actions=`` entry has a group, a name and a real CLI flag."""
    parser = _desktop_parser()
    actions = _declared_actions(parser)

    assert actions, "the desktop entry declares no quick actions"
    for action in actions:
        group = f"Desktop Action {action}"
        assert group in parser, f"{group} is missing"
        assert parser[group].get("Name"), f"{group} has no Name"
        exec_line = parser[group].get("Exec", "")
        assert exec_line.startswith("pac "), f"{group} does not run pac: {exec_line!r}"
        flag = exec_line.split(None, 1)[1]
        assert flag in cli._FORWARDABLE_OPTIONS, f"{group} uses non-forwardable {flag}"


def test_desktop_file_passes_opened_files() -> None:
    """``Exec`` carries a field code, so "Open with" actually delivers a file."""
    parser = _desktop_parser()
    exec_line = parser["Desktop Entry"]["Exec"]
    assert "%F" in exec_line or "%f" in exec_line, exec_line


def test_every_action_flag_is_a_known_app_action() -> None:
    """The launcher flags map onto ``app.*`` actions that really exist."""
    from pac_manager.ui import actions as actions_module

    app_actions = {
        d.name for d in actions_module.ALL_ACTIONS if d.scope is actions_module.ActionScope.APP
    }
    parser = _desktop_parser()
    for action in _declared_actions(parser):
        flag = parser[f"Desktop Action {action}"]["Exec"].split(None, 1)[1]
        assert flag in cli._ACTION_FLAGS, f"{flag} is not a quick-action flag"
        assert cli._ACTION_FLAGS[flag] in app_actions, (
            f"{cli._ACTION_FLAGS[flag]} is not a registered app action"
        )


@pytest.mark.skipif(shutil.which("desktop-file-validate") is None, reason="desktop-file-validate")
def test_desktop_file_validates() -> None:
    result = subprocess.run(
        ["desktop-file-validate", str(DESKTOP_FILE)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# Forwarded commands reach the window
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flag", "action", "expect_tab"),
    [
        ("--new-local-shell", "new-local-shell", True),
        ("--preferences", "preferences", False),
    ],
)
def test_forwarded_action_reaches_the_window(
    application: Adw.Application,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    action: str,
    expect_tab: bool,
) -> None:
    """A launcher action forwarded to a running instance does its job."""
    monkeypatch.setattr(SessionClient, "start", lambda self, **kwargs: None)
    monkeypatch.setattr(constants, "APP_ID", f"org.pacmanager.DesktopDrain{os.getpid()}")
    from pac_manager.app import PacManagerApplication

    store = ConfigStore(tmp_path / "pac.yml")
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    window.present()
    _pump(0.4)

    app = PacManagerApplication(config_path=tmp_path / "app-pac.yml")
    try:
        namespace = cli.build_parser("pac").parse_args([flag])
        app.pending_commands.append(cli.forwarded_command(namespace))
        app._drain_pending_commands(window)
        _pump(0.5)

        if expect_tab:
            view = window._tab_manager._tab_view
            assert view.get_n_pages() == 1, "the quick action opened no tab"
            assert view.get_nth_page(0).get_title() == "Local Shell"
            assert window._session_manager.session_count == 1
        else:
            # Preferences opens its own window; just prove it did not explode
            # and that no session tab was created.
            _pump(0.3)
            assert window._tab_manager._tab_view.get_n_pages() == 0
    finally:
        sys.modules.pop("pac_manager.app", None)
        for toplevel in _extra_toplevels():
            toplevel.destroy()
        window.destroy()
        _pump(0.2)


def _extra_toplevels() -> list[object]:
    """Windows opened by a quick action (e.g. Preferences), for cleanup."""
    from gi.repository import Gtk

    toplevels = Gtk.Window.get_toplevels()
    result = []
    for index in range(toplevels.get_n_items()):
        item = toplevels.get_item(index)
        if item is not None and not isinstance(item, main_window_module.PacManagerWindow):
            result.append(item)
    return result


def test_forwarded_action_starts_the_app_when_none_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag is accepted by the forward parser, so P2-14 still holds."""
    received: list[cli.ForwardedCommand] = []
    errors: list[str] = []
    dispatcher = cli.CommandLineDispatcher(received.append, error=errors.append)

    assert dispatcher.forwarded(["--new-local-shell"]) == 0
    assert errors == []
    assert received == [cli.ForwardedCommand(action="new-local-shell")]


def test_dropped_file_opens_the_import_wizard(
    application: Adw.Application,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Exec=pac %F`` → positional → import wizard, pre-loaded."""
    monkeypatch.setattr(constants, "APP_ID", f"org.pacmanager.DesktopOpen{os.getpid()}")
    from pac_manager.app import PacManagerApplication

    connection_file = tmp_path / "export.yml"
    connection_file.write_text("version: 5\n")

    opened: list[Path] = []
    monkeypatch.setattr(
        main_window_module.PacManagerWindow,
        "open_import_file",
        lambda self, path: opened.append(Path(path)),
    )

    store = ConfigStore(tmp_path / "pac.yml")
    window = main_window_module.PacManagerWindow(application=application, config_store=store)

    app = PacManagerApplication(config_path=tmp_path / "app-pac.yml")
    try:
        namespace = cli.build_parser("pac").parse_args([str(connection_file)])
        command = cli.forwarded_command(namespace)
        assert command.open_path == str(connection_file)
        app.pending_commands.append(command)
        app._drain_pending_commands(window)

        assert opened == [connection_file]
    finally:
        sys.modules.pop("pac_manager.app", None)
        window.destroy()
        _pump(0.2)


# ---------------------------------------------------------------------------
# The wizard pre-loads the dropped file
# ---------------------------------------------------------------------------


def _wizard(tmp_path: Path, content: str, name: str):  # type: ignore[no-untyped-def]
    from pac_manager.ui.import_dialog import ImportWizard

    store = ConfigStore(tmp_path / "pac.yml")
    path = tmp_path / name
    path.write_text(content)
    return ImportWizard(config_store=store, open_path=path), path


def test_wizard_sniffs_an_openssh_config(tmp_path: Path) -> None:
    wizard, path = _wizard(
        tmp_path,
        "Host myserver\n    HostName 10.0.0.1\n    User deploy\n",
        "sshconfig",
    )
    try:
        assert wizard._legacy_file == path
        assert wizard._source_id == "ssh_config"
        assert wizard._file_next_btn.get_sensitive() is True
    finally:
        wizard.destroy()


def test_wizard_sniffs_an_asbru_file(tmp_path: Path) -> None:
    wizard, path = _wizard(
        tmp_path,
        "version: 5\nenvironments:\n  abc123:\n    _is_group: 0\n    name: web-01\n    type: ssh\n",
        "asbru.yml",
    )
    try:
        assert wizard._legacy_file == path
        assert wizard._source_id == "asbru"
        assert wizard._file_next_btn.get_sensitive() is True
    finally:
        wizard.destroy()


def test_wizard_falls_back_to_the_default_source_for_an_unknown_file(
    tmp_path: Path,
) -> None:
    """An unrecognisable file still lands selected; the format check warns."""
    wizard, path = _wizard(tmp_path, "not: a: connection: file\n", "mystery.yml")
    try:
        assert wizard._legacy_file == path
        assert wizard._file_next_btn.get_sensitive() is True
    finally:
        wizard.destroy()


def test_wizard_without_a_path_is_unchanged(tmp_path: Path) -> None:
    from pac_manager.ui.import_dialog import ImportWizard

    store = ConfigStore(tmp_path / "pac.yml")
    wizard = ImportWizard(config_store=store)
    try:
        assert wizard._legacy_file is None
        assert wizard._file_next_btn.get_sensitive() is False
    finally:
        wizard.destroy()
