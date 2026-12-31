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
from gettext import gettext as _
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib  # noqa: E402  (require_version must run first)

from pac_manager import cli, constants  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.errors import ConfigError, ConfigLockError  # noqa: E402
from pac_manager.sessions import prune_session_logs  # noqa: E402
from pac_manager.ui import actions  # noqa: E402
from pac_manager.ui.dialog_utils import alert_dialog  # noqa: E402
from pac_manager.ui.import_dialog import ImportWizardResult, show_import_dialog  # noqa: E402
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
        config_path: Path | None = None,
    ) -> None:
        # Strictly single-instance (plan §4.7): no Gio.ApplicationFlags.NON_UNIQUE,
        # so a second launch always forwards its command line to the running
        # application and exits. Two UI instances can never start.
        flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN
        super().__init__(application_id=constants.APP_ID, flags=flags)
        self._first_command_line = True
        self.pending_commands: list[cli.ForwardedCommand] = []
        self._config_store = ConfigStore(config_path)
        self._accel_overrides: dict[str, str] = {}
        self._first_run_handled = False
        self._secrets_unlock_prompted = False
        self._stale_logs_pruned = False
        self._startup_error: str | None = None
        try:
            load_result = self._config_store.load()
            if load_result.created:
                self._config_store.save()
        except ConfigLockError:
            # The advisory config lock is held (plan §4.7 / P5-12).
            #
            # This is *normal* for a second launch: GApplication decides
            # whether this process is the primary only inside run(), i.e. after
            # the constructor has already tried to load the config. A process
            # that is merely forwarding its command line therefore always hits
            # the lock, so it is logged at debug level here — _show_startup_error
            # (reached from do_activate, which only the primary runs) logs it at
            # error level and shows the dialog when it really is a problem.
            self._startup_error = _(
                "The configuration is locked by another running instance.\n"
                "Close the other instance, or wait for it to exit and try again."
            )
            log.debug("configuration lock held; error deferred to activate (if primary)")
        except ConfigError as exc:
            self._startup_error = _("The configuration could not be loaded:\n{error}").format(
                error=exc
            )
            log.exception("configuration load failed")

        # Load accelerator overrides from config
        self._load_accelerator_overrides()

        # Register application actions
        actions.register_application_actions(self, accelerator_overrides=self._accel_overrides)
        self._connect_application_action_handlers()

    def _connect_application_action_handlers(self) -> None:
        """Attach handlers to ``app.*`` actions.

        The handlers live on the window (they need window state), so the
        application dispatches every activation to its active window via
        :meth:`PacManagerWindow.run_app_action`.
        """
        for defn in actions._APP_ACTIONS:
            action = self.lookup_action(defn.name)
            if action is None:
                continue
            if defn.name == "quit":
                action.connect("activate", self._on_quit_action)
            elif defn.state_type == "b":
                action.connect("change-state", self._on_app_state_action, defn.name)
            else:
                action.connect("activate", self._on_app_action, defn.name)

    def _action_window(self) -> PacManagerWindow | None:
        """Return the window that should receive an application action."""
        window = self.get_active_window()
        if window is None:
            windows = self.get_windows()
            window = windows[0] if windows else None
        return window if isinstance(window, PacManagerWindow) else None

    def _on_app_action(
        self,
        action: Gio.SimpleAction,
        param: object,
        name: str,
    ) -> None:
        """Dispatch a parameterless/parameterized app action to the window."""
        window = self._action_window()
        if window is not None:
            window.run_app_action(name, param)

    def _on_app_state_action(
        self,
        action: Gio.SimpleAction,
        value: GLib.Variant,
        name: str,
    ) -> None:
        """Dispatch a stateful app action (toggle) to the window.

        Connecting ``change-state`` replaces ``GSimpleAction``'s default
        handler, so this callback must also store the new state with
        ``action.set_state()``.  Without it the action's state never moves
        from its initial value, and every later activation requests the
        same state again — e.g. F9 hid the sidebar once and could never
        show it again.
        """
        window = self._action_window()
        if window is not None:
            window.run_app_action(name, value, action=action)
        action.set_state(value)

    def _on_quit_action(self, action: Gio.SimpleAction, param: object) -> None:
        """Quit the application (``app.quit``)."""
        self.quit()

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
        if self._startup_error is not None:
            self._show_startup_error(self._startup_error)
            return

        self._prune_stale_session_logs()

        window = self.get_active_window()
        if window is None:
            window = PacManagerWindow(
                application=self,
                config_store=self._config_store,
                accelerator_overrides=self._accel_overrides,
            )

        # Handle first-run migration before presenting the window
        if not self._first_run_handled:
            self._first_run_handled = True
            self._maybe_show_first_run_wizard(window)

        window.present()
        self._maybe_unlock_secrets(window)
        self._drain_pending_commands(window)

    def _prune_stale_session_logs(self) -> None:
        """Delete session recordings left behind by a previous run (P3-14).

        Recordings are disposable: they exist so nothing the terminal shows is
        ever missed, and they are removed at session end, at program stop and
        here at program start. Only the primary instance reaches
        ``do_activate``, so a process that is merely forwarding its command
        line never touches the running instance's live recordings.
        """
        if self._stale_logs_pruned:
            return
        self._stale_logs_pruned = True
        try:
            prune_session_logs()
        except Exception:
            log.exception("could not prune leftover session recordings")

    def _maybe_unlock_secrets(self, window: PacManagerWindow) -> None:
        """Prompt once at startup to unlock the encrypted secret store.

        Only when the store exists and is locked; the master password is
        *created* on first password save (not here), per the user's choice.
        No-op for other backends or when the cryptography extra is absent.
        """
        if self._secrets_unlock_prompted:
            return
        self._secrets_unlock_prompted = True
        from pac_manager.ui.master_password import get_active_password_store, startup_unlock

        # Resolve the active backend (Auto may land on the encrypted store on a
        # keyring-less machine); startup_unlock only prompts for the encrypted
        # one when it exists and is locked.
        startup_unlock(window, get_active_password_store(self._config_store))

    def create_window(self) -> PacManagerWindow:
        """Create an additional window sharing this app's config store.

        Used by "open in new window", "move tab to new window" and the CLI's
        --separate-window. Each window owns its own SessionManager; sessions
        started in one window are owned by that window (a transferred tab
        keeps working until its original window closes — documented
        limitation). Secondary windows save/restore their own session keyed
        by a generated window_id.
        """
        window = PacManagerWindow(
            application=self,
            config_store=self._config_store,
            accelerator_overrides=self._accel_overrides,
            is_secondary=True,
            # window_id will be auto-generated (UUID) in PacManagerWindow.__init__
        )
        return window

    def _show_startup_error(self, message: str) -> None:
        """Show a fatal startup error dialog; quit when it is dismissed.

        Only the primary instance reaches here (a forwarding process never
        activates), so this is where a startup failure is really reported.
        """
        log.error("startup failed: %s", message.replace("\n", " "))
        dialog = alert_dialog(
            _("PAC Manager — Configuration Error"),
            message,
            [("close", _("Close"))],
            suggested_response="close",
            close_response="close",
        )

        def on_response(_dialog: Adw.AlertDialog, _response: str) -> None:
            self.quit()

        dialog.connect("response", on_response)
        dialog.present()

    def _drain_pending_commands(self, window: PacManagerWindow) -> None:
        """Open connections/clusters requested before the window existed."""
        from gi.repository import GLib

        while self.pending_commands:
            command = self.pending_commands.pop(0)
            target = command.start_uuid or command.uuid
            if target:
                identifier, _, cluster = target.partition(":")
                if cluster:
                    log.warning(
                        "cluster-scoped start (%s) is not implemented; opening %s",
                        cluster,
                        identifier,
                    )
                # --separate-window: give the session its own window. It
                # used to be parsed, forwarded and then dropped; fall back
                # to a tab in the main window when it cannot be honoured.
                if not (
                    command.separate_window
                    and window.open_connection_in_new_window_by_id(identifier)
                ):
                    window.run_app_action("open-connection", GLib.Variant("s", identifier))
            elif command.open_cluster:
                window.run_app_action("open-cluster", GLib.Variant("s", command.open_cluster))
            elif command.action:
                # P2-15: an app-level quick action, typically from a desktop
                # file ``Actions=`` entry (launcher right-click). The action
                # already exists and is bound to the window; running it here is
                # what makes it work both when the app was already up and when
                # this launch started it.
                window.run_app_action(command.action, None)
            elif command.open_path:
                # P2-16: a connection file opened from the desktop.
                window.open_import_file(Path(command.open_path))

    def _maybe_show_first_run_wizard(self, window: PacManagerWindow) -> None:
        """Show the import wizard on first run if no config exists and legacy config is detected."""
        # Check if first run is already done
        if self._config_store.config.settings.ui.first_run_done:
            return

        # Check if legacy config exists
        legacy_path = self._detect_legacy_config()
        if not legacy_path:
            # No legacy config found - mark first run as done so we don't prompt again
            self._mark_first_run_done()
            return

        # Legacy config found - show import wizard in welcome mode
        # The wizard will auto-detect the legacy config
        show_import_dialog(
            parent=window,
            config_store=self._config_store,
            welcome_mode=True,
            on_done=self._on_first_run_wizard_done,
        )

    def _on_first_run_wizard_done(self, result: ImportWizardResult) -> None:
        """Called after the first-run wizard completes (import or start fresh)."""
        self._mark_first_run_done()

    def _mark_first_run_done(self) -> None:
        """Mark first run as complete and save config."""
        try:
            with self._config_store.transaction():
                self._config_store.config.settings.ui.first_run_done = True
        except Exception:
            log.exception("failed to mark first run as done")

    def _detect_legacy_config(self) -> Path | None:
        """Detect legacy Old PAC Manager 4.x configuration files."""
        from gi.repository import GLib

        home = Path(GLib.get_home_dir())
        legacy_paths = [
            home / ".config" / "asbru" / "asbru.yml",
            home / ".config" / "pac" / "pac.yml",
            home / ".asbru" / "asbru.yml",
        ]

        for path in legacy_paths:
            if path.exists():
                return path
        return None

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
        """Save configuration and sessions on shutdown."""
        # Session-restore safety net (proposal #2): windows save their tab
        # layout on close-request, but a direct quit() may destroy windows
        # without emitting it. Best-effort; never blocks shutdown.
        for window in self.get_windows():
            save_session = getattr(window, "save_session", None)
            if callable(save_session):
                try:
                    save_session()
                except Exception:
                    log.exception("failed to save session on shutdown")
            # Then detach the window from the shared, application-level
            # resources: that reaps the sessions whose tabs it owns and stops
            # the shared manager from calling back into a window that is
            # going away (P2-12). Saved first so the layout — including any
            # tabs currently exploded into other windows — is still intact.
            release = getattr(window, "_release_shared_resources", None)
            if callable(release):
                try:
                    release()
                except Exception:
                    log.exception("failed to release window resources on shutdown")

        if self._config_store.dirty:
            try:
                self._config_store.save()
            except Exception:
                log.exception("failed to save config on shutdown")

        # Disposable session recordings do not survive the application
        # (P3-14); anything the user kept already lives in their log folder.
        try:
            prune_session_logs()
        except Exception:
            log.exception("failed to prune session recordings on shutdown")

        # Clear secret service cache on quit
        from pac_manager.secrets import get_secret_service

        try:
            secret_service = get_secret_service()
            secret_service.clear_cache()
        except Exception:
            log.exception("failed to clear secret cache on shutdown")

        # Chain up explicitly: ``super().do_shutdown()`` resolves to the public
        # ``Gio.Application.shutdown()`` in this PyGObject version and raises a
        # TypeError, which leaves GLib's "failed to chain up" warning on stderr.
        Gio.Application.do_shutdown(self)


def create_application(*, config_path: Path | None = None) -> PacManagerApplication:
    """Create the ``Adw.Application`` used by the ``pac`` entry point.

    Single-instance: ``Gio.Application`` claims ``constants.APP_ID`` on the
    session bus, so a second ``pac`` launch is forwarded to this one instead
    of starting a second UI.
    """
    return PacManagerApplication(config_path=config_path)
