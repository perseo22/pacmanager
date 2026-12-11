"""GTK application shell and single-instance command-line bridge.

Importing this module requires GTK4 and libadwaita, so ``cli.py`` imports it
lazily only for graphical launches. The application follows plan §4.7 and
§10.2: it registers with ``HANDLES_COMMAND_LINE | HANDLES_OPEN`` and accepts
forwarded ``--start-uuid``/``--open-cluster``/UUID/``--separate-window``
arguments from a secondary process. Window construction arrives in P0-05.
"""

from __future__ import annotations

import io
import logging

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio  # noqa: E402  (require_version must run first)

from pac_manager import cli, constants  # noqa: E402
from pac_manager.ui.main_window import PacManagerWindow  # noqa: E402

log = logging.getLogger(__name__)


class _CommandLineText(io.TextIOBase):
    """Write forwarded-command diagnostics back to the invoking process."""

    def __init__(self, command_line: Gio.ApplicationCommandLine) -> None:
        super().__init__()
        self._command_line = command_line

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if text:
            self._command_line.print_literal(text.rstrip("\n"))
        return len(text)


class PacManagerApplication(Adw.Application):  # type: ignore[misc]
    """Application object owning lifecycle and forwarded commands."""

    def __init__(self, *, new_instance: bool = False) -> None:
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN
        if new_instance:
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=constants.APP_ID, flags=flags)
        self._first_command_line = True
        self.pending_commands: list[cli.ForwardedCommand] = []

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        arguments = list(command_line.get_arguments())
        argv = arguments[1:] if arguments else []
        writer = _CommandLineText(command_line)

        def report(message: str) -> None:
            writer.write(message)

        dispatcher = cli.CommandLineDispatcher(
            self.open_for_command,
            error=report,
        )
        if self._first_command_line:
            self._first_command_line = False
            status = dispatcher.initial(argv)
        else:
            status = dispatcher.forwarded(argv)
        command_line.set_exit_status(status)
        if status == cli.EXIT_OK:
            self.activate()
        return status

    def do_activate(self) -> None:
        window = self.get_active_window()
        if window is None:
            window = PacManagerWindow(application=self)
        window.present()

    def open_for_command(self, command: cli.ForwardedCommand) -> None:
        """Receive a local or forwarded request; windows consume it later."""
        if command.is_empty:
            return
        log.info(
            "connection request: start_uuid=%s cluster=%s open_cluster=%s uuid=%s "
            "separate_window=%s",
            command.start_uuid,
            command.cluster,
            command.open_cluster,
            command.uuid,
            command.separate_window,
        )
        self.pending_commands.append(command)


def create_application(*, new_instance: bool = False) -> PacManagerApplication:
    """Create the ``Adw.Application`` used by the ``pac`` entry point."""
    return PacManagerApplication(new_instance=new_instance)
