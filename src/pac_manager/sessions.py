"""Session manager (P3-11, P4-06, P4-07).

Single owner of running sessions. Registry of session_id -> SessionRecord,
open/close/close_all, lookup by connection id, signals for UI,
shutdown integration with app quit, max-sessions guard.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pac_manager.backends.client import SessionClient
from pac_manager.backends.protocol import LogConfig
from pac_manager.core.commands import build
from pac_manager.core.errors import CommandError
from pac_manager.core.model import Connection, TerminalSettings
from pac_manager.core.profiles import EffectiveProfile, resolve
from pac_manager.core.variables import ExpansionContext
from pac_manager.secrets import SecretResolver, get_secret_store
from pac_manager.util import LocalCommandError, run_local_commands

if __name__ == "__main__":
    import gi

    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
else:
    gi = None
    GLib = None

logger = logging.getLogger(__name__)


@dataclass
class SessionRecord:
    """Record of a running session."""

    session_id: str
    connection_id: str
    connection: Connection
    client: SessionClient
    tab_page: Any = None  # Adw.TabPage
    terminal_widget: Any = None  # TerminalWidget
    start_time: float = 0.0  # time.monotonic()
    # For post-commands: store the effective profile and expansion context
    profile: EffectiveProfile | None = None
    expansion_context: ExpansionContext | None = None


class SessionManager:
    """Manages all running terminal sessions.

    Acts as the single source of truth for active sessions.
    """

    def __init__(
        self,
        max_sessions: int = 200,
        on_session_started: Callable[[SessionRecord], None] | None = None,
        on_session_ended: Callable[[SessionRecord], None] | None = None,
        on_session_error: Callable[[SessionRecord, str, str], None] | None = None,
        secret_store: Any = None,
        config_store: Any = None,
    ) -> None:
        """Initialize the session manager.

        Args:
            max_sessions: Maximum number of concurrent sessions
            on_session_started: Callback when a session is successfully started
            on_session_ended: Callback when a session ends
            on_session_error: Callback when a session error occurs
            secret_store: SecretStore instance (optional, uses auto-detection if None)
            config_store: ConfigStore instance for getting secret backend setting
        """
        self._max_sessions = max_sessions
        self._on_session_started = on_session_started
        self._on_session_ended = on_session_ended
        self._on_session_error = on_session_error
        self._config_store = config_store

        # Initialize secret store
        if secret_store is not None:
            self._secret_store = secret_store
        elif config_store is not None:
            backend = config_store.config.settings.secrets.backend
            self._secret_store = get_secret_store(backend)
        else:
            self._secret_store = get_secret_store("auto")

        self._secret_resolver = SecretResolver(self._secret_store)

        # Registry: session_id -> SessionRecord
        self._sessions: dict[str, SessionRecord] = {}

    def _build_expansion_context(
        self,
        profile: EffectiveProfile,
        connection: Connection,
        resolved_secrets: Any,
    ) -> ExpansionContext:
        """Build an ExpansionContext from the effective profile and secrets."""
        # Build variables dict from profile (includes connection, group, cluster, global)
        variables = dict(profile.variables)

        # Build globals dict
        globals_dict = {}
        if self._config_store:
            for var in self._config_store.config.global_variables:
                globals_dict[var.name] = var.value

        # Build environment
        environ = dict(os.environ)

        # Literals
        literals = {
            "UUID": connection.id,
            "TITLE": connection.name,
            "HOST": profile.host or "",
            "USER": profile.user or "",
            "TYPE": profile.type.value,
        }

        # Add secret values to variables for expansion (they're in resolved_secrets)
        # The secret resolver puts them in a dict-like object
        if hasattr(resolved_secrets, "password") and resolved_secrets.password:
            variables["PASSWORD"] = resolved_secrets.password
        if hasattr(resolved_secrets, "key_passphrase") and resolved_secrets.key_passphrase:
            variables["KEY_PASSPHRASE"] = resolved_secrets.key_passphrase

        return ExpansionContext(
            variables=variables,
            globals=globals_dict,
            environ=environ,
            literals=literals,
            interactive=False,  # Pre/post commands run non-interactively
            cmd_runner=None,  # <CMD:> not supported in pre/post for safety
        )

    def _should_run_local_commands(self, connection: Connection, config_store: Any) -> bool:
        """Check if local commands are allowed for this connection."""
        # Check global setting
        if config_store:
            global_allow = config_store.config.settings.behavior.allow_local_commands
            if not global_allow:
                return False
        # Check per-connection setting
        return connection.options.allow_local_commands

    def _run_pre_commands(
        self,
        connection: Connection,
        profile: EffectiveProfile,
        expansion_context: ExpansionContext,
        config_store: Any,
    ) -> None:
        """Run pre-connect commands with variable expansion."""
        pre_commands = connection.commands.pre
        if not pre_commands:
            return

        # Check if local commands are allowed
        if not self._should_run_local_commands(connection, config_store):
            logger.info(
                "Local commands disabled for connection %s, skipping pre-commands",
                connection.id,
            )
            return

        # Collect values to redact from logs
        redact_values = []
        if expansion_context.variables:
            for val in expansion_context.variables.values():
                if val:
                    redact_values.append(val)
        for val in expansion_context.globals.values():
            if val:
                redact_values.append(val)

        try:
            run_local_commands(
                pre_commands,
                context=expansion_context,
                check=True,  # Fail on error
                redact_values=redact_values,
            )
            logger.info("Pre-commands completed for connection %s", connection.id)
        except LocalCommandError as e:
            logger.error("Pre-command failed for %s: %s", connection.id, e)
            raise CommandError(f"Pre-command failed: {e}") from e
        except Exception as e:
            logger.exception("Unexpected error running pre-commands for %s", connection.id)
            raise CommandError(f"Pre-command error: {e}") from e

    def _run_post_commands(
        self,
        connection: Connection,
        profile: EffectiveProfile,
        expansion_context: ExpansionContext,
        config_store: Any,
    ) -> None:
        """Run post-disconnect commands with variable expansion."""
        post_commands = connection.commands.post
        if not post_commands:
            return

        # Check if local commands are allowed
        if not self._should_run_local_commands(connection, config_store):
            logger.info(
                "Local commands disabled for connection %s, skipping post-commands",
                connection.id,
            )
            return

        # Collect values to redact from logs
        redact_values = []
        if expansion_context.variables:
            for val in expansion_context.variables.values():
                if val:
                    redact_values.append(val)
        for val in expansion_context.globals.values():
            if val:
                redact_values.append(val)

        try:
            run_local_commands(
                post_commands,
                context=expansion_context,
                check=False,  # Don't fail the session cleanup on post-command errors
                redact_values=redact_values,
            )
            logger.info("Post-commands completed for connection %s", connection.id)
        except LocalCommandError as e:
            logger.warning("Post-command failed for %s: %s", connection.id, e)
        except Exception:
            logger.exception("Unexpected error running post-commands for %s", connection.id)

    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    @property
    def session_count(self) -> int:
        return len(self._sessions)

    def can_open_session(self) -> bool:
        """Check if we can open a new session without exceeding the limit."""
        return self.session_count < self._max_sessions

    def get_session(self, session_id: str) -> SessionRecord | None:
        """Get a session by its ID."""
        return self._sessions.get(session_id)

    def get_sessions_for_connection(self, connection_id: str) -> list[SessionRecord]:
        """Get all sessions for a given connection ID."""
        return [
            record for record in self._sessions.values() if record.connection_id == connection_id
        ]

    def get_all_sessions(self) -> list[SessionRecord]:
        """Get all active sessions."""
        return list(self._sessions.values())

    def open_connection(
        self,
        connection: Connection,
        *,
        terminal_widget: Any = None,
        tab_page: Any = None,
        config_store: Any = None,
    ) -> SessionRecord | None:
        """Open a new session for the given connection.

        Args:
            connection: The connection profile to open
            terminal_widget: The TerminalWidget to use for this session
            tab_page: The Adw.TabPage to associate with this session
            config_store: ConfigStore for settings (optional, uses instance store if not provided)

        Returns:
            The SessionRecord if successful, None if max sessions reached
        """
        if not self.can_open_session():
            logger.warning("Max sessions (%d) reached, cannot open new session", self._max_sessions)
            return None

        # Use instance config_store if not provided
        if config_store is None:
            config_store = self._config_store

        # Resolve effective profile (variables, terminal settings, etc.)
        profile: EffectiveProfile | None = None
        if config_store:
            try:
                profile = resolve(config_store.config, connection.id)
            except Exception as e:
                logger.error("Failed to resolve profile for %s: %s", connection.id, e)
                self._notify_error(connection.id, "profile_error", str(e))
                return None

        # Build command line
        settings = config_store.config.settings if config_store else None
        try:
            command_spec = build(connection, settings=settings, config_store=config_store)
        except CommandError as e:
            logger.error("Failed to build command for %s: %s", connection.id, e)
            self._notify_error(connection.id, "command_error", str(e))
            return None

        # Create terminal widget if not provided
        if terminal_widget is None:
            from pac_manager.ui.terminal import TerminalWidget

            terminal_settings = TerminalSettings()
            if config_store:
                terminal_settings = config_store.config.settings.terminal
            terminal_widget = TerminalWidget(settings=terminal_settings, config_store=config_store)

        # Create SessionClient
        client = SessionClient()

        # Set up callbacks
        session_id = uuid.uuid4().hex[:12]

        def on_ready(tty: str, pid: int) -> None:
            logger.info("Session %s ready: tty=%s, pid=%d", session_id, tty, pid)

        def on_output(data: bytes) -> None:
            if terminal_widget:
                terminal_widget.feed(data)

        def on_exit(code: int | None, signal: str | None, duration_ms: int) -> None:
            logger.info(
                "Session %s exited: code=%s, signal=%s, duration=%dms",
                session_id,
                code,
                signal,
                duration_ms,
            )
            self._cleanup_session(session_id, code, signal)

        def on_error(code: str, message: str, details: str) -> None:
            logger.error("Session %s error: %s - %s", session_id, code, message)
            self._notify_error(connection.id, code, message)

        client.on_ready = on_ready
        client.on_output = on_output
        client.on_exit = on_exit
        client.on_error = on_error

        # Resolve secrets for this connection
        resolved_secrets = self._secret_resolver.resolve_connection_secrets(connection)
        redact = resolved_secrets.redact_list

        # Build expansion context for pre/post commands
        if profile:
            expansion_context = self._build_expansion_context(profile, connection, resolved_secrets)
        else:
            expansion_context = ExpansionContext()

        # Run pre-commands BEFORE starting the session
        if profile:
            try:
                self._run_pre_commands(connection, profile, expansion_context, config_store)
            except CommandError as e:
                logger.error("Pre-commands failed for %s: %s", connection.id, e)
                self._notify_error(connection.id, "pre_command_failed", str(e))
                return None

        # Get terminal size from the widget
        terminal = terminal_widget.get_terminal()
        rows = terminal.get_row_count() if terminal.get_row_count() > 0 else 24
        cols = terminal.get_column_count() if terminal.get_column_count() > 0 else 80

        # Expect rules from connection
        expect_rules = []
        if connection.expect and connection.expect.enabled:
            for rule in connection.expect.rules:
                # Expand variables in expect/send using resolved secrets
                send_expanded = rule.send
                # Note: Full variable expansion with secret values happens in the backend
                # via the ExpectEngine. We pass the secret values in redact for logging.
                # The actual substitution of <V:SECRET_NAME> happens when the backend
                # processes the expect rules.
                expect_rules.append(
                    {
                        "expect": rule.expect,
                        "send": send_expanded,
                        "delay_ms": rule.delay_ms,
                        "timeout_ms": rule.timeout_ms,
                        "once": rule.once,
                        "enabled": rule.enabled,
                    }
                )

        # Logging config
        log_config = LogConfig(
            enabled=False,  # TODO: enable based on connection settings
            path="",
            timestamp_lines=False,
            rotate_size_mb=0,
        )

        # Environment
        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        env["LANG"] = "C.UTF-8"
        env["LC_ALL"] = "C.UTF-8"
        cwd = os.environ.get("HOME", "/tmp")

        # Add SSH_ASKPASS for password authentication if we have a password
        # This allows SSH to prompt via our backend instead of the terminal
        if resolved_secrets.password and connection.type.value == "ssh":
            # We'll use the expect engine to send the password when prompted
            # SSH_ASKPASS is an alternative but more complex
            pass

        try:
            client.start(
                argv=command_spec.argv,
                env=env,
                cwd=cwd,
                rows=rows,
                cols=cols,
                expect_rules=expect_rules,
                log=log_config,
                redact=redact,
                close_on_child_exit=True,
            )
        except Exception as e:
            logger.exception("Failed to start session for %s: %s", connection.id, e)
            self._notify_error(connection.id, "start_failed", str(e))
            return None

        # Create session record with profile and expansion context for post-commands
        record = SessionRecord(
            session_id=session_id,
            connection_id=connection.id,
            connection=connection,
            client=client,
            tab_page=tab_page,
            terminal_widget=terminal_widget,
            start_time=time.monotonic(),
            profile=profile,
            expansion_context=expansion_context,
        )

        self._sessions[session_id] = record

        # Notify
        if self._on_session_started:
            self._on_session_started(record)

        logger.info("Opened session %s for connection %s", session_id, connection.id)
        return record

    def close_session(self, session_id: str, grace_ms: int = 2000) -> bool:
        """Close a session gracefully.

        Args:
            session_id: The session to close
            grace_ms: Grace period in milliseconds before force-killing

        Returns:
            True if session was found and close initiated, False otherwise
        """
        record = self._sessions.get(session_id)
        if not record:
            return False

        record.client.stop(grace_ms=grace_ms)
        return True

    def close_all_sessions(self, grace_ms: int = 2000) -> None:
        """Close all running sessions."""
        for session_id in list(self._sessions.keys()):
            self.close_session(session_id, grace_ms)

    def _cleanup_session(self, session_id: str, code: int | None, signal: str | None) -> None:
        """Clean up a session after it exits."""
        record = self._sessions.pop(session_id, None)
        if not record:
            return

        # Run post-commands after session ends
        if record.profile and record.expansion_context and self._config_store:
            try:
                self._run_post_commands(
                    record.connection,
                    record.profile,
                    record.expansion_context,
                    self._config_store,
                )
            except Exception:
                # Log but don't propagate - session is already ending
                logger.exception("Error running post-commands for %s", record.connection_id)

        # Notify
        if self._on_session_ended:
            self._on_session_ended(record)

    def _notify_error(self, connection_id: str, code: str, message: str) -> None:
        """Notify error callback."""
        if self._on_session_error:
            # Find a session for this connection to pass to callback
            record = None
            for r in self._sessions.values():
                if r.connection_id == connection_id:
                    record = r
                    break
            if record:
                self._on_session_error(record, code, message)

    def shutdown(self, grace_ms: int = 3000) -> None:
        """Shutdown all sessions (called on app quit).

        Args:
            grace_ms: Grace period before force-killing
        """
        logger.info("SessionManager shutdown with grace_ms=%d", grace_ms)
        self.close_all_sessions(grace_ms)

    # For backward compatibility
    def get_session_by_connection(self, connection_id: str) -> list[SessionRecord]:
        """Alias for get_sessions_for_connection."""
        return self.get_sessions_for_connection(connection_id)
