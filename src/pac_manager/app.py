"""GTK application shell and single-instance command-line bridge.

Importing this module requires GTK4 and libadwaita, so ``cli.py`` imports it
lazily only for graphical launches. The application follows plan §4.7 and
§10.2: it registers with ``HANDLES_COMMAND_LINE | HANDLES_OPEN`` and accepts
forwarded ``--start-uuid``/``--open-cluster``/UUID/``--separate-window``
arguments from a secondary process. Window construction arrives in P2-01 with
ConfigStore integration. Registers application actions and menus in P2-02.
"""

from __future__ import annotations

import io
import logging
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio  # noqa: E402  (require_version must run first)

from pac_manager import cli, constants  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.ui import actions  # noqa: E402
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
    """Application object owning lifecycle, config, actions, and forwarded commands."""

    def __init__(
        self,
        *,
        new_instance: bool = False,
        config_path: Path | None = None,
    ) -> None:
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN
        if new_instance:
            flags |= Gio.ApplicationFlags.NON_UNIQUE
        super().__init__(application_id=constants.APP_ID, flags=flags)
        self._first_command_line = True
        self.pending_commands: list[cli.ForwardedCommand] = []
        self._config_store = ConfigStore(config_path)
        self._accel_overrides: dict[str, str] = {}
        load_result = self._config_store.load()
        if load_result.created:
            self._config_store.save()

        # Load accelerator overrides from config
        self._load_accelerator_overrides()

        # Register application actions
        actions.register_application_actions(self, accelerator_overrides=self._accel_overrides)

    def _load_accelerator_overrides(self) -> None:
        """Load user-defined accelerator overrides from config."""
        if self._config_store is None:
            return
        keybindings = self._config_store.config.settings.ui.keybindings
        if isinstance(keybindings, dict):
            self._accel_overrides = {k: v for k, v in keybindings.items() if isinstance(v, str)}

    @property
    def config_store(self) -> ConfigStore:
        """The loaded configuration store."""
        return self._config_store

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
            window = PacManagerWindow(
                application=self,
                config_store=self._config_store,
                accelerator_overrides=self._accel_overrides,
            )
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

    def do_shutdown(self) -> None:
        """Save configuration on shutdown."""
        if self._config_store.dirty:
            try:
                self._config_store.save()
            except Exception:
                log.exception("failed to save config on shutdown")

        # Clear secret service cache on quit
        from pac_manager.secrets import get_secret_service

        try:
            secret_service = get_secret_service()
            secret_service.clear_cache()
        except Exception:
            log.exception("failed to clear secret cache on shutdown")

        super().do_shutdown()


def create_application(
    *, new_instance: bool = False, config_path: Path | None = None
) -> PacManagerApplication:
    """Create the ``Adw.Application`` used by the ``pac`` entry point."""
    return PacManagerApplication(new_instance=new_instance, config_path=config_path)
