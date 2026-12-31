"""Session manager (P3-11, P4-06, P4-07).

Single owner of running sessions. Registry of session_id -> SessionRecord,
open/close/close_all, lookup by connection id, signals for UI,
shutdown integration with app quit, max-sessions guard.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from gi.repository import GLib

from pac_manager import constants
from pac_manager.backends.client import SessionClient
from pac_manager.backends.external import ExternalHandle
from pac_manager.backends.external import launch as launch_external
from pac_manager.backends.external import terminate as terminate_external
from pac_manager.backends.protocol import LogConfig
from pac_manager.constants import is_flatpak
from pac_manager.core.broadcast import ClusterCoordinator
from pac_manager.core.commands import build
from pac_manager.core.errors import CommandError
from pac_manager.core.model import (
    Connection,
    ConnectionType,
    ExpectRule,
    TerminalSettings,
)
from pac_manager.core.profiles import EffectiveProfile, resolve
from pac_manager.core.variables import ExpansionContext
from pac_manager.secrets import ResolvedSecrets, SecretError, SecretResolver, get_secret_store
from pac_manager.util import LocalCommandError, run_local_commands

logger = logging.getLogger(__name__)


@dataclass
class SessionRecord:
    """Record of a running session."""

    session_id: str
    connection_id: str
    connection: Connection
    client: SessionClient | None = None  # None for external clients
    tab_page: Any = None  # Adw.TabPage
    terminal_widget: Any = None  # TerminalWidget
    start_time: float = 0.0  # time.monotonic()
    # For post-commands: store the effective profile and expansion context
    profile: EffectiveProfile | None = None
    expansion_context: ExpansionContext | None = None
    # Reconnect state
    reconnect_attempt: int = 0
    reconnect_cancelled: bool = False
    reconnect_timer_id: int | None = None  # GLib timeout source ID
    # Logging state
    log_path: str | None = None
    log_enabled: bool = False
    # P3-14: True while the recording is a disposable scratch file that must be
    # deleted when the session's tab closes (and at program stop/start). Set to
    # False once the user saved it, or when it was written straight into the
    # configured log folder.
    log_scratch: bool = False
    # True once the user kept this recording ("Save Session Log…").
    log_kept: bool = False
    # External process tracking
    external_handle: ExternalHandle | None = None
    is_external: bool = False
    # Set when the backend reported an error; lets the UI keep the tab open
    # and explain a failed connection instead of vanishing (desktop report
    # 2026-12-17: "the tab gets closed immediately ... shouldn't happen").
    error_message: str | None = None
    # Exit code captured at cleanup time: the client drops its process object
    # on exit, so the UI cannot poll it any more (desktop report 2026-12-17:
    # failed sessions still closed their tab without a word).
    exit_code: int | None = None
    # True when the user (or shutdown) closed the session on purpose: a
    # killed session must not be reported as a connection failure.
    user_closed: bool = False
    # True when the session's split pane was already closed by the user:
    # its exit must not close the whole tab (live sibling panes remain).
    pane_closed: bool = False
    # True once the backend reported ready: a session that ran and then
    # exited (ctrl-d, `exit`, remote shutdown) is NOT a connection failure,
    # however its exit code looks (ctrl-d showed up as 130).
    was_ready: bool = False
    # The window that opened this session (P2-12). Fallback owner used when
    # the tab page has no root (unrealized window, tests); the page's
    # ``get_root()`` wins because it follows the tab across windows.
    owner_window: Any = None


_PASSWORD_PROMPT_RE = re.compile(rb"(?i)(password|passphrase|passcode)\s*:? ?$")


def _resolve_password_prompt_re(connection: Connection, settings: Any) -> re.Pattern[bytes]:
    """Compile the password-prompt detection regex for *connection*.

    The per-connection ``network.password_prompt`` override wins; otherwise the
    global ``behavior.password_prompt`` setting is used. An invalid pattern
    falls back to the built-in default (logged) rather than breaking the
    session. Returns a *bytes* pattern because it is matched against the raw
    pty output buffer.
    """
    pattern: str | None = None
    network = getattr(connection, "network", None)
    if network is not None and network.password_prompt is not None:
        pattern = network.password_prompt
    elif settings is not None:
        pattern = getattr(getattr(settings, "behavior", None), "password_prompt", None)
    if not pattern:
        return _PASSWORD_PROMPT_RE
    try:
        return re.compile(pattern.encode("utf-8"))
    except re.error:
        logger.warning("invalid password_prompt pattern %r; using the built-in default", pattern)
        return _PASSWORD_PROMPT_RE


# Rolling output buffer for connected-pattern matching (a prompt or banner can
# span chunks, so we match against recent output rather than a single read).
_CONNECTED_BUFFER_BYTES = 256


def _resolve_connected_pattern(connection: Connection, settings: Any) -> re.Pattern[bytes] | None:
    """Compile the connection-detection pattern for *connection*.

    The per-connection ``network.connected_pattern`` wins (an explicit ``""``
    there means "always treat the first output as connected"); otherwise the
    global ``behavior.connected_pattern`` is used. Returns ``None`` when no
    pattern is set — the historical "first output marks connected" behaviour.
    An invalid pattern falls back to ``None`` (logged). Returns a *bytes*
    pattern because it is matched against the raw pty output.
    """
    pattern: str | None = None
    network = getattr(connection, "network", None)
    if network is not None:
        pattern = getattr(network, "connected_pattern", None)
    if pattern is None and settings is not None:
        pattern = getattr(getattr(settings, "behavior", None), "connected_pattern", None)
    if not pattern:
        return None
    try:
        return re.compile(pattern.encode("utf-8"))
    except re.error:
        logger.warning("invalid connected_pattern %r; using first-output detection", pattern)
        return None


def _output_marks_connected(state: dict[str, object], data: bytes) -> bool:
    """Whether *data* marks this session connected (checked once per session).

    No ``connected_pattern`` set -> the first output marks it connected (the
    historical behaviour). With a pattern -> connected once the pattern appears
    in the recent output, tracked with a rolling buffer so a prompt or banner
    split across chunks still matches.
    """
    pattern = state.get("connected_pattern")
    if not isinstance(pattern, re.Pattern):
        return True
    prev = state.get("connected_buf")
    buf = ((prev if isinstance(prev, bytes) else b"") + data)[-_CONNECTED_BUFFER_BYTES:]
    state["connected_buf"] = buf
    return bool(pattern.search(buf))


def tab_page_owner(tab_page: Any) -> Any | None:
    """Return the window (``Gtk.Root``) that *tab_page* belongs to, if any.

    ``Adw.TabPage`` is not a widget, so its root is reached through the page's
    child widget. This is how a session is attributed to a window once the
    manager is shared by every window of the application (P2-12): the page
    follows tab transfers between windows, so its root is the authoritative
    owner — a live session keeps working after its tab moves.
    """
    if tab_page is None:
        return None

    get_root = getattr(tab_page, "get_root", None)
    if callable(get_root):
        try:
            root = get_root()
        except Exception:
            root = None
        if root is not None:
            return root

    get_child = getattr(tab_page, "get_child", None)
    if not callable(get_child):
        return None
    try:
        child = get_child()
    except Exception:
        return None
    get_root = getattr(child, "get_root", None)
    if not callable(get_root):
        return None
    try:
        return get_root()
    except Exception:
        return None


def harden_log_permissions(path: str | os.PathLike[str]) -> None:
    """Make a session log private (``0600``).

    A recording contains everything the terminal showed, which can be
    anything; plan §9.5 requires log files to be `0600`. The backend opens
    them with the process umask, so the UI tightens them once it knows the
    path. Best effort — never raises.
    """
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def prune_session_logs(directory: Path | None = None) -> int:
    """Delete leftover scratch recordings; return how many were removed.

    Called at program start (to clear what a crashed or killed previous run
    left behind) and at program stop. Only ``*.log`` files in the disposable
    directory are touched, so a user's own log folder is never at risk.
    """
    target = directory if directory is not None else constants.scratch_logs_dir()
    try:
        entries = list(target.iterdir())
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if entry.is_file() and entry.name.endswith(".log"):
            with contextlib.suppress(OSError):
                entry.unlink()
                removed += 1
    if removed:
        logger.info("pruned %d leftover session recording(s) from %s", removed, target)
    return removed


def delete_session_log(record: SessionRecord) -> None:
    """Remove a session's scratch recording, unless the user kept it."""
    if not record.log_scratch or record.log_kept or not record.log_path:
        return
    with contextlib.suppress(OSError):
        os.remove(record.log_path)
        logger.debug("removed temporary session recording %s", record.log_path)


def save_session_log(
    record: SessionRecord,
    *,
    directory: str,
    pattern: str,
) -> Path:
    """Promote a session's scratch recording into the user's log folder.

    The file is *moved*, not copied, so the disposable original cannot
    outlive the session, and it is chmod `0600` like every other log. The
    destination name comes from the configured pattern (plan §9.5 tokens),
    with the usual collision suffix.

    Returns the kept path. Raises :class:`CommandError` when there is nothing
    to save (no recording, or it is already kept).
    """
    from pac_manager.core.log_rules import LogContext, resolve_log_path

    if not record.log_path:
        raise CommandError("this session has no log to save", code="no_log")
    if not record.log_scratch:
        # Already kept — written straight to the log folder, or saved earlier.
        return Path(record.log_path)

    source = Path(record.log_path)
    if not source.exists():
        raise CommandError("the session log file no longer exists", code="no_log")

    connection = record.connection
    profile = record.profile
    context = LogContext(
        name=profile.name if profile else connection.name,
        group=profile.group_names[-1] if profile and profile.group_names else "",
        host=(profile.host if profile else connection.host) or "",
        user=(profile.user if profile else connection.user) or "",
        type=profile.type.value if profile else connection.type.value,
        connection_id=connection.id,
    )
    target_dir = Path(directory).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination = resolve_log_path(target_dir, pattern, context=context)
    shutil.move(str(source), str(destination))
    harden_log_permissions(destination)

    record.log_kept = True
    record.log_scratch = False
    record.log_path = str(destination)
    logger.info("saved session log for %s to %s", connection.id, destination)
    return destination


def _maybe_autosend_password(client: SessionClient, state: dict[str, object], data: bytes) -> None:
    """Inject the saved password when the pty shows a password prompt.

    Legacy Old PAC Manager answered the prompt itself; without this, password-auth
    connections stall at "…'s password:" forever (desktop report
    2026-12-17: "Demo-ActiveSwitching expects the password, which is never
    sent"), and key auth with a stored password fallback never completes.
    """
    password = state.get("password")
    if not password or state.get("sent"):
        return
    prev = state.get("buf")
    buf = ((prev if isinstance(prev, bytes) else b"") + data)[-128:]
    state["buf"] = buf
    prompt_re = cast("re.Pattern[bytes]", state.get("prompt_re") or _PASSWORD_PROMPT_RE)
    if prompt_re.search(buf):
        # If an enabled user expect rule matches this exact prompt, the
        # backend ExpectEngine will answer it (e.g. a rule using a custom
        # literal); do not also auto-send. Rules for *other* prompts (a sudo
        # challenge, say) must not block the SSH login auto-send.
        handlers = cast("list[re.Pattern[str]] | None", state.get("expect_handlers"))
        if handlers:
            text = buf.decode("utf-8", errors="replace")
            if any(pattern.search(text) for pattern in handlers):
                return
        state["sent"] = True
        client.write((str(password) + "\n").encode("utf-8"))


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
        on_reconnect: Callable[[SessionRecord, int, int], None] | None = None,
        on_session_connected: Callable[[SessionRecord], None] | None = None,
        secret_store: Any = None,
        config_store: Any = None,
        owner_resolver: Callable[[SessionRecord], Any] | None = None,
    ) -> None:
        """Initialize the session manager.

        Args:
            max_sessions: Maximum number of concurrent sessions
            on_session_started: Callback when a session is successfully started
            on_session_ended: Callback when a session ends
            on_session_error: Callback when a session error occurs
            on_reconnect: Callback when a reconnect attempt occurs
                (record, attempt, max_attempts)
            on_session_connected: Callback once when the first PTY output
                arrives (remote side reached: banner, password prompt, shell)
            secret_store: SecretStore instance (optional, uses auto-detection if None)
            config_store: ConfigStore instance for getting secret backend setting
            owner_resolver: Optional callable returning the window that owns a
                record (P2-12). Used by the shared, application-level manager
                so UI callbacks land on the window showing the tab; when it
                returns nothing the manager falls back to the tab page's root
                and then to ``record.owner_window``.
        """
        self._max_sessions = max_sessions
        self._on_session_started = on_session_started
        self._on_session_ended = on_session_ended
        self._on_session_error = on_session_error
        self._on_reconnect = on_reconnect
        self._on_session_connected = on_session_connected
        self._owner_resolver = owner_resolver
        self._config_store = config_store

        # Reason the last open of a connection failed (keyed by connection id),
        # so the UI can explain a user-initiated open that could not start
        # (e.g. an external client's executable is missing). Consumed via
        # take_open_error(); there is no session record to hang an error event
        # on when the open never produced one.
        self._open_errors: dict[str, str] = {}

        # Initialize secret store: use the configured backend and, for the
        # encrypted backend, the shared secrets.enc beside the config store.
        if secret_store is not None:
            self._secret_store = secret_store
        elif config_store is not None:
            backend = config_store.config.settings.secrets.backend
            name = getattr(backend, "value", backend)
            # Pass the encrypted-store path for "auto" too: if Auto falls back
            # to the encrypted store it must sit beside *this* config file, not
            # at the default location (matters for a non-standard --config).
            path = (
                config_store.path.parent / "secrets.enc" if name in ("encrypted", "auto") else None
            )
            self._secret_store = get_secret_store(name, path=path)
        else:
            self._secret_store = get_secret_store("auto")

        self._secret_resolver = SecretResolver(self._secret_store)

        # Flatpak detection
        self._is_flatpak = is_flatpak()
        if self._is_flatpak:
            logger.info("Running inside Flatpak sandbox")
            # RDP/VNC are not supported in Flatpak
            self._flatpak_unsupported_msg = (
                "RDP and VNC connections are not supported inside the Flatpak sandbox. "
                "Please use the native package for RDP/VNC support."
            )

        # Registry: session_id -> SessionRecord
        self._sessions: dict[str, SessionRecord] = {}

        # Sessions whose process exited while an automatic reconnect is
        # scheduled. They are no longer live in ``_sessions`` (so session
        # limits and sidebar counts reflect reality), but the timer still
        # needs the record's tab/terminal/connection/attempt state.
        self._pending_reconnects: dict[str, SessionRecord] = {}

        # Finished sessions whose disposable recording outlives the record
        # because their tab is still open (P3-14):
        # session_id -> (tab_page, path). Deleted when that tab closes.
        self._scratch_logs: dict[str, tuple[Any, str]] = {}

        # Windows that want running-state changes for sessions they do not
        # own (sidebar badges, P2-12). A shared manager serves several
        # windows, and only the owner gets the session callbacks — everyone
        # else still needs to know when a connection starts/stops running.
        self._ui_listeners: list[Any] = []

        # App-level "first output" hooks (cluster send-on-open scripts, P7-04).
        # Owner routing delivers ``connected`` to the owning window only; a
        # window that *opened* a cluster may not own the tab (separate-window
        # open, exploded tabs), so it registers here instead.
        self._connected_callbacks: list[Callable[[SessionRecord], None]] = []

        # Cluster broadcast coordinator
        self._cluster_coordinator = ClusterCoordinator(config_store)

        # Membership edits (assigning/removing connections or clusters, the
        # editors, deletions) are written to the ConfigStore; reconcile every
        # active broadcast against the new membership and live sessions so
        # changed members join/leave immediately instead of waiting for a
        # session restart. Ephemeral add/prune also reconciles (prune removes
        # last-member groups after the last session already left).
        subscribe = getattr(config_store, "subscribe", None)
        if callable(subscribe):
            subscribe(self._reconcile_broadcast)
        subscribe_ephemeral = getattr(config_store, "subscribe_ephemeral", None)
        if callable(subscribe_ephemeral):
            subscribe_ephemeral(self._reconcile_broadcast)

    def _reconcile_broadcast(self, _store: Any = None) -> None:
        """Reconcile active broadcasts after a config/membership change."""
        self._cluster_coordinator.reconcile_active(self.get_all_sessions())

    def add_ui_listener(self, listener: Any) -> None:
        """Register a window that follows running-state changes (idempotent)."""
        if listener not in self._ui_listeners:
            self._ui_listeners.append(listener)

    def remove_ui_listener(self, listener: Any) -> None:
        """Unregister a UI listener (no-op if absent)."""
        with contextlib.suppress(ValueError):
            self._ui_listeners.remove(listener)

    def add_connected_callback(self, callback: Callable[[SessionRecord], None]) -> None:
        """Register an app-level first-output hook (idempotent)."""
        if callback not in self._connected_callbacks:
            self._connected_callbacks.append(callback)

    def remove_connected_callback(self, callback: Callable[[SessionRecord], None]) -> None:
        """Unregister a first-output hook (no-op if absent)."""
        with contextlib.suppress(ValueError):
            self._connected_callbacks.remove(callback)

    def _notify_running_changed(self, record: SessionRecord, running: bool) -> None:
        """Fan a running-state change out to every registered UI listener."""
        for listener in list(self._ui_listeners):
            method = getattr(listener, "_on_session_running_changed", None)
            if not callable(method):
                continue
            try:
                method(record, running)
            except Exception:
                logger.exception("ui listener _on_session_running_changed failed")

    def _build_expansion_context(
        self,
        profile: EffectiveProfile,
        connection: Connection,
        resolved_secrets: Any,
        ask_values: dict[str, str] | None = None,
    ) -> ExpansionContext:
        """Build an ExpansionContext from the effective profile and secrets."""
        # Build variables dict from profile (includes connection, group, cluster, global)
        variables = dict(profile.variables)
        # Secrets resolved at connect time (e.g. KeePass references) override
        # the placeholders from the config.
        if resolved_secrets.variables:
            variables.update(resolved_secrets.variables)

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

        # Create ask callback if we have cached values
        ask_callback = None
        if ask_values:

            def ask_callback(prompt: str) -> str:
                # Normalize prompt to lookup key
                key = prompt.strip().lower().replace(" ", "_")
                return ask_values.get(key, "")

        return ExpansionContext(
            variables=variables,
            globals=globals_dict,
            environ=environ,
            literals=literals,
            interactive=False,  # Pre/post commands run non-interactively
            cmd_runner=None,  # <CMD:> not supported in pre/post for safety
            ask=ask_callback,
        )

    def _build_log_config(
        self,
        connection: Connection,
        profile: EffectiveProfile | None,
        config_store: Any,
        session_id: str,
    ) -> tuple[LogConfig, bool]:
        """Build the recording config for a session; returns ``(config, scratch)``.

        Recording is **always on** (P3-14): every terminal session captures
        everything it shows, with no size limit and no rotation. By default the
        file is a disposable *scratch* recording under
        ``<state>/session-logs`` — deleted when the session's tab closes, when
        the application stops, and at the next startup. The "Save Session
        Log…" action promotes one into the user's log folder.

        When session logging is switched on (globally, or per connection) *and*
        a directory and pattern are configured, the recording is written
        straight into that folder instead and kept, so ``scratch`` is False.
        """
        pattern: str | None = None
        directory: str | None = None
        timestamp_lines = False
        rotate_size_mb = 0
        keep = False

        if config_store:
            global_log = config_store.config.settings.logging
            conn_log = connection.logging

            # Logging switched on (globally or per connection) means "keep it".
            keep = bool(conn_log.enabled) or bool(global_log.enabled)

            # Get pattern (connection override takes precedence)
            pattern = conn_log.pattern or global_log.filename_pattern

            # Get directory (connection override takes precedence)
            directory = conn_log.directory or global_log.directory

            # Timestamp lines (connection override takes precedence)
            timestamp_lines = True if conn_log.header else global_log.timestamp_lines

            # Rotation size (connection override takes precedence)
            # Note: connection logging doesn't have rotate_size_mb, so use global
            rotate_size_mb = global_log.rotate_size_mb

        if keep and pattern and directory:
            try:
                from pac_manager.core.log_rules import LogContext, resolve_log_path

                log_context = LogContext(
                    name=profile.name if profile else connection.name,
                    group=profile.group_names[-1] if profile and profile.group_names else "",
                    host=(profile.host if profile else connection.host) or "",
                    user=(profile.user if profile else connection.user) or "",
                    type=profile.type.value if profile else connection.type.value,
                    connection_id=connection.id,
                )
                log_dir = Path(directory).expanduser()
                log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                log_path = resolve_log_path(log_dir, pattern, context=log_context)
                return (
                    LogConfig(
                        enabled=True,
                        path=str(log_path),
                        timestamp_lines=timestamp_lines,
                        rotate_size_mb=rotate_size_mb,
                    ),
                    False,
                )
            except Exception as e:
                logger.error(
                    "Failed to resolve log path for %s; recording to a temporary file instead: %s",
                    connection.id,
                    e,
                )

        # Disposable scratch recording. Never rotated: the user asked for
        # "no matter the size", and rotating a file that is about to be deleted
        # would only strand the rotated copy.
        scratch_dir = constants.scratch_logs_dir()
        try:
            scratch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as e:
            logger.error("Cannot create the session-recording directory %s: %s", scratch_dir, e)
            return (
                LogConfig(
                    enabled=False,
                    path="",
                    timestamp_lines=False,
                    rotate_size_mb=0,
                ),
                False,
            )
        return (
            LogConfig(
                enabled=True,
                path=str(scratch_dir / f"{session_id}.log"),
                timestamp_lines=timestamp_lines,
                rotate_size_mb=0,
            ),
            True,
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

    def _command_timeout(self, config_store: Any) -> float:
        """Configured pre/post local-command timeout in seconds (2026-12-26).

        Previously a hard-coded 30 s default in :func:`run_local_commands`; now
        read from ``behavior.command_timeout_seconds``. Falls back to 30 s when
        no store/settings are available.
        """
        store = config_store if config_store is not None else self._config_store
        try:
            return float(store.config.settings.behavior.command_timeout_seconds)
        except (AttributeError, TypeError, ValueError):
            return 30.0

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
                timeout=self._command_timeout(config_store),
                redact_values=redact_values,
            )
            logger.info("Pre-commands completed for connection %s", connection.id)
        except LocalCommandError as e:
            logger.error("Pre-command failed for %s: %s", connection.id, e)
            raise CommandError(f"Pre-command failed: {e}") from e
        except Exception as e:
            logger.exception("Unexpected error running pre-commands for %s", connection.id)
            raise CommandError(f"Pre-command error: {e}") from e

    def _send_wol(self, connection: Connection, config_store: Any) -> bool:
        """Send Wake-on-LAN magic packet for the connection.

        Returns True on success, False on failure.
        """
        wol_settings = connection.wol
        if not wol_settings or not wol_settings.enabled:
            return True  # Not enabled, consider it success

        if not wol_settings.mac:
            logger.warning("WOL enabled but no MAC address configured for %s", connection.id)
            return False

        # Build minimal expansion context for MAC expansion
        from pac_manager.core.variables import ExpansionContext, expand

        globals_dict = (
            {var.name: var.value for var in self._config_store.config.global_variables}
            if self._config_store
            else {}
        )
        variables_dict = {var.name: var.value for var in connection.variables}
        expansion_context = ExpansionContext(
            variables=variables_dict,
            globals=globals_dict,
            environ=dict(os.environ),
            literals={
                "UUID": connection.id,
                "TITLE": connection.name,
                "HOST": connection.host or "",
                "USER": connection.user or "",
                "TYPE": connection.type.value,
            },
            interactive=False,
            cmd_runner=None,
        )

        # Expand MAC address if it contains variables
        mac = expand(wol_settings.mac or "", expansion_context)

        try:
            from pac_manager.core.wol import send_magic_packet

            # Send magic packet
            send_magic_packet(
                mac,
                broadcast=wol_settings.broadcast,
                port=wol_settings.port,
            )

            # Wait if configured
            if wol_settings.wait_seconds > 0:
                import time

                time.sleep(wol_settings.wait_seconds)

            logger.info("Sent WOL magic packet for connection %s to %s", connection.id, mac)
            # Toast notification would need to be sent via callback to UI
            return True

        except Exception as e:
            logger.error("Failed to send WOL packet for %s: %s", connection.id, e)
            return False

    def _resolve_additional_secrets(
        self,
        connection: Connection,
        resolved_secrets: ResolvedSecrets,
    ) -> None:
        """Resolve KeePass references in global variables from the configured store.

        RDP/VNC passwords are resolved by :class:`SecretResolver` itself.
        """
        if not self._config_store:
            return

        # Resolve KeePass entry references
        # Keys would be like: keepass/<entity_id>/<field>
        # For now, we just check if there are any KeePass references in variables
        for var in self._config_store.config.global_variables:
            if var.secret and var.value.startswith("keepass://"):
                # This is a KeePass reference, resolve it
                keepass_key = var.value.replace("keepass://", "keepass/")
                try:
                    value = self._secret_store.get(keepass_key)
                except SecretError as e:
                    logger.warning("Secret store unavailable for KeePass reference: %s", e)
                    continue
                if value:
                    # Add to resolved secrets for variable expansion
                    resolved_secrets.variables[var.name] = value
                    resolved_secrets.add_for_redaction(value)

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
                timeout=self._command_timeout(config_store),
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

    @property
    def cluster_coordinator(self) -> ClusterCoordinator:
        """Get the cluster broadcast coordinator."""
        return self._cluster_coordinator

    # -- Owner routing (P2-12) -------------------------------------------------

    @staticmethod
    def _page_root(tab_page: Any) -> Any | None:
        """Return the window (Gtk.Root) that *tab_page* belongs to, if any."""
        return tab_page_owner(tab_page)

    def resolve_owner(self, record: SessionRecord) -> Any | None:
        """Return the window that owns *record*'s tab, if one can be found.

        The tab page is the source of truth: after a page is transferred to
        another window (move-to-window / explode, P2-12) ``get_root()``
        returns the *new* owner, so a live session follows its tab instead of
        dying with the window that happened to open it. Records without a
        rooted page fall back to the owner recorded when the session opened.
        """
        if self._owner_resolver is not None:
            try:
                owner = self._owner_resolver(record)
            except Exception:
                logger.exception("session owner resolver failed")
                owner = None
            if owner is not None:
                return owner
        root = self._page_root(getattr(record, "tab_page", None))
        if root is not None:
            return root
        return getattr(record, "owner_window", None)

    def _emit(self, event: str, record: SessionRecord, *args: Any) -> None:
        """Fire a session event on the owning window, else on our callback.

        *event* is one of ``started`` / ``ended`` / ``error`` / ``connected``.
        A shared, application-level manager serves several windows, so each
        record is routed to the window that owns its tab and the UI update
        lands on the right window. A standalone manager (no owner found) uses
        the callback passed to the constructor, which keeps the existing
        unit/integration-test behaviour intact.
        """
        if event in ("started", "ended"):
            # Every window follows the running state, not just the owner:
            # the sidebar badge must clear even when the session lives in
            # another window (exploded/moved tabs, P2-12).
            self._notify_running_changed(record, event == "started")

        if event == "ended":
            # "Open in Cluster" groups a one-off selection in an ephemeral
            # cluster; drop it once this session's connection was its last
            # open member.
            self._prune_ephemeral_clusters(record)

        if event == "connected":
            # App-level hooks run regardless of which window owns the tab
            # (cluster send-on-open scripts must fire from the window that
            # opened the cluster, not necessarily the tab's owner).
            for hook in list(self._connected_callbacks):
                try:
                    hook(record)
                except Exception:
                    logger.exception("connected callback failed")

        callback = getattr(self, f"_on_session_{event}", None)
        owner = self.resolve_owner(record)
        if owner is not None:
            method = getattr(owner, f"_on_session_{event}", None)
            if callable(method):
                try:
                    method(record, *args)
                except Exception:
                    logger.exception("owner callback _on_session_%s failed", event)
                return
        # No owner (or an owner that cannot handle the event): fall back to the
        # constructor callback. The shared manager has none — routing to the
        # owning window *is* its callback.
        if callback is not None:
            callback(record, *args)

    def _prune_ephemeral_clusters(self, record: SessionRecord) -> None:
        """Drop ephemeral clusters (created by "Open in Cluster") that this
        session's connection was a member of and that now have no open members.

        Called on session end. Only clusters containing the closed connection
        are candidates, so a cluster whose sessions are still opening is never
        pruned by an unrelated session ending.
        """
        if self._config_store is None:
            return
        open_ids = {s.connection_id for s in self._sessions.values()}
        self._config_store.prune_ephemeral_for(record.connection_id, open_ids)

    def can_open_session(self) -> bool:
        """Check if we can open a new session without exceeding the limit."""
        return self.session_count < self._max_sessions

    def get_session(self, session_id: str) -> SessionRecord | None:
        """Get a session by its ID."""
        return self._sessions.get(session_id)

    def take_open_error(self, connection_id: str) -> str | None:
        """Pop and return the reason the last open of *connection_id* failed.

        Set when an open could not start (e.g. an external client's executable
        is missing) and there is no session record to attach an error event to.
        The caller that surfaces the failure consumes it.
        """
        return self._open_errors.pop(connection_id, None)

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
        ask_values: dict[str, str] | None = None,
        cluster_id: str | None = None,
    ) -> SessionRecord | None:
        """Open a new session for the given connection.

        Args:
            connection: The connection profile to open
            terminal_widget: The TerminalWidget to use for this session
            tab_page: The Adw.TabPage to associate with this session
            config_store: ConfigStore for settings (optional, uses instance store if not provided)
            ask_values: Pre-collected ASK prompt values (key -> value)
            cluster_id: Saved cluster being opened (applies its variables)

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
                if connection.id in config_store.config.tree:
                    saved_cluster_id = cluster_id
                    if saved_cluster_id is not None and not any(
                        cluster.id == saved_cluster_id for cluster in config_store.config.clusters
                    ):
                        # Stale reconnect path or an ephemeral group (whose
                        # throwaway membership carries no variables): no
                        # cluster context instead of a hard failure.
                        saved_cluster_id = None
                    profile = resolve(
                        config_store.config, connection.id, cluster_id=saved_cluster_id
                    )
                else:
                    # Ad-hoc connection (local shell, quick connect, session
                    # restore): not part of the config tree; resolve against
                    # the global settings without group inheritance.
                    profile = resolve(config_store.config, connection=connection)
            except Exception as e:
                logger.error("Failed to resolve profile for %s: %s", connection.id, e)
                self._notify_error(connection.id, "profile_error", str(e))
                return None

        # Resolve secrets before building the command: key-auth connections
        # with a stored password get a publickey->password fallback (the
        # legacy Old PAC Manager behaviour), and the pty auto-send injects the password
        # at password prompts.
        resolved_secrets = self._secret_resolver.resolve_connection_secrets(connection)
        self._resolve_additional_secrets(connection, resolved_secrets)
        redact = resolved_secrets.redact_list
        # Saved-password auto-send state (see _maybe_autosend_password). The
        # password and matching user expect handlers are filled in below.
        autosend_state: dict[str, object] = {
            "password": None,
            "sent": False,
            "buf": b"",
            "expect_handlers": None,
        }

        # Build command line
        settings = config_store.config.settings if config_store else None
        # Password-prompt detection regex: per-connection override, else the
        # global setting (2026-12-26: previously a hard-coded module constant).
        autosend_state["prompt_re"] = _resolve_password_prompt_re(connection, settings)
        # Connection-detection pattern (None = the first output marks connected).
        autosend_state["connected_pattern"] = _resolve_connected_pattern(connection, settings)
        try:
            command_spec = build(
                connection,
                settings=settings,
                config_store=config_store,
                password_available=bool(resolved_secrets.password),
            )
        except CommandError as e:
            logger.error("Failed to build command for %s: %s", connection.id, e)
            self._notify_error(connection.id, "command_error", str(e))
            return None

        # Check if this is an external client (RDP/VNC)
        is_external = connection.type in (ConnectionType.RDP, ConnectionType.VNC)

        if is_external:
            # Handle external client (RDP/VNC) - use external process launcher
            return self._open_external_connection(
                connection=connection,
                command_spec=command_spec,
                profile=profile,
                config_store=config_store,
                tab_page=tab_page,
                ask_values=ask_values,
            )

        # Create terminal widget if not provided (for PTY-based sessions)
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
            rec = self._sessions.get(session_id)
            if rec is not None:
                rec.was_ready = True

        def on_output(data: bytes) -> None:
            if terminal_widget:
                terminal_widget.feed(data)
            _maybe_autosend_password(client, autosend_state, data)
            # "connected" fires once per session: on the first output by
            # default, or — when a connected_pattern is configured — once that
            # pattern appears in the output. It lets the UI stop showing its
            # "connecting" state and triggers cluster send-on-open scripts.
            if not autosend_state.get("connected_notified") and _output_marks_connected(
                autosend_state, data
            ):
                rec = self._sessions.get(session_id)
                if rec is not None:
                    autosend_state["connected_notified"] = True
                    self._emit("connected", rec)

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
            self._notify_error(connection.id, code, message, session_id=session_id)

        # The backend resolves the recording path itself (it adds a collision
        # suffix if the name is taken), so capture what it actually opened,
        # keep the record in step, and tighten the file's permissions.
        resolved_log_path: list[str | None] = [None]

        def on_log(path: str, started: bool) -> None:
            if not started:
                return
            resolved_log_path[0] = path
            harden_log_permissions(path)
            rec = self._sessions.get(session_id)
            if rec is not None:
                rec.log_path = path

        client.on_ready = on_ready
        client.on_output = on_output
        client.on_exit = on_exit
        client.on_error = on_error
        client.on_log = on_log

        # Build expansion context for pre/post commands
        if profile:
            expansion_context = self._build_expansion_context(
                profile, connection, resolved_secrets, ask_values
            )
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

        # Send Wake-on-LAN magic packet if enabled
        if connection.wol and connection.wol.enabled:
            wol_success = self._send_wol(connection, config_store)
            if not wol_success:
                policy = connection.wol.failure_policy if connection.wol else "warn"
                if policy == "abort" or policy == "required":
                    logger.error("WOL failed and policy is %s, aborting connection", policy)
                    self._notify_error(
                        connection.id, "wol_failed", "Wake-on-LAN failed to send magic packet"
                    )
                    return None
                else:
                    logger.warning("WOL failed but policy is %s, continuing anyway", policy)
                    # Toast would need UI callback

        # Get terminal size from the widget
        terminal = terminal_widget.get_terminal()
        rows = terminal.get_row_count() if terminal.get_row_count() > 0 else 24
        cols = terminal.get_column_count() if terminal.get_column_count() > 0 else 80

        # Expect rules from the connection. These MUST be ExpectRule *model
        # objects*: the wire encoder (_expect_rule_to_dict) reads attributes and
        # the decoder requires every field (case_sensitive, on_timeout included).
        # Plain dicts raised AttributeError on encode / KeyError on decode, which
        # open_connection's except swallowed -> the session silently never opened.
        # <V:...> tokens in send are expanded by the backend's writer.
        # A rule with timeout_ms=0 means "use the default". Resolve that to the
        # configured global default *here*, app-side: the backend ExpectEngine's
        # own default is not part of the wire protocol, so populating the
        # per-rule field is what makes the setting take effect.
        expect_default_timeout_ms = (
            settings.behavior.expect_default_timeout_ms if settings is not None else 15000
        )
        expect_rules: list[ExpectRule] = []
        if connection.expect and connection.expect.enabled:
            for rule in connection.expect.rules:
                expect_rules.append(
                    ExpectRule(
                        expect=rule.expect,
                        send=rule.send,
                        delay_ms=rule.delay_ms,
                        timeout_ms=rule.timeout_ms or expect_default_timeout_ms,
                        once=rule.once,
                        case_sensitive=rule.case_sensitive,
                        on_timeout=rule.on_timeout,
                        enabled=rule.enabled,
                        expand=rule.expand,
                    )
                )

        # Saved passwords are auto-sent by the pty output handler
        # (_maybe_autosend_password), which covers both password auth and
        # key-auth fallback. Do not also add a backend expect rule here: doing
        # both sent the password twice, leaving the second copy in the tty
        # input buffer to be echoed and run as a shell command after login.
        # The handler skips a prompt when an enabled user expect rule matches
        # that same prompt (the backend rule answers it instead).
        expect_handlers: list[re.Pattern[str]] = []
        for rule in expect_rules:
            if not rule.enabled:
                continue
            flags = 0 if rule.case_sensitive else re.IGNORECASE
            with contextlib.suppress(re.error):
                expect_handlers.append(re.compile(rule.expect, flags))
        autosend_state["expect_handlers"] = expect_handlers

        # Logging config - resolve path from connection and global settings
        log_config, log_scratch = self._build_log_config(
            connection, profile, config_store, session_id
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

        # Build variables dict for backend expect expansion
        # Combine connection variables, global variables, and literals
        backend_variables: dict[str, str] = {}
        if profile:
            backend_variables.update(profile.variables)
            if self._config_store:
                for var in self._config_store.config.global_variables:
                    backend_variables[var.name] = var.value
            # Add literals
            backend_variables.update(
                {
                    "UUID": connection.id,
                    "TITLE": connection.name,
                    "HOST": profile.host or "",
                    "USER": profile.user or "",
                    "TYPE": profile.type.value,
                }
            )
            # Add resolved secrets (only if referenced in expect rules - for now include all)
            if hasattr(resolved_secrets, "password") and resolved_secrets.password:
                backend_variables["PASSWORD"] = resolved_secrets.password
            if hasattr(resolved_secrets, "key_passphrase") and resolved_secrets.key_passphrase:
                backend_variables["KEY_PASSPHRASE"] = resolved_secrets.key_passphrase

        # Resolved secrets must be available for <V:...> expansion even when no
        # profile was resolved (e.g. a user expect rule using <V:PASSWORD>), so
        # set them unconditionally when present. Strictly additive — never
        # overwrites.
        if "PASSWORD" not in backend_variables:
            _pw = getattr(resolved_secrets, "password", None)
            if _pw:
                backend_variables["PASSWORD"] = _pw
        if "KEY_PASSPHRASE" not in backend_variables:
            _kp = getattr(resolved_secrets, "key_passphrase", None)
            if _kp:
                backend_variables["KEY_PASSPHRASE"] = _kp

        # Fill the auto-send password now that we know whether a user rule
        # already answers the prompt.
        autosend_state["password"] = getattr(resolved_secrets, "password", None)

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
                variables=backend_variables,
            )
        except Exception as e:
            logger.exception("Failed to start session for %s: %s", connection.id, e)
            self._notify_error(connection.id, "start_failed", str(e))
            return None

        # Connect terminal commit signal to send user input to backend and broadcast.
        # VTE's "commit" signal hands the handler (terminal, text, size) — the
        # instance first, then the utf8 text and its length. The old 2-arg
        # handler raised "takes 2 positional arguments but 3 were given" on
        # every keystroke, so nothing reached the shell; ``text`` is a ``str``
        # and both write/broadcast_input want bytes.
        vte_terminal = terminal_widget.get_terminal()

        def _on_commit(_term: Any, text: str, _size: int) -> None:
            data = text.encode("utf-8")
            client.write(data)
            self._cluster_coordinator.broadcast_input(session_id, data)

        vte_terminal.connect("commit", _on_commit)

        # Create session record with profile and expansion context for post-commands
        record = SessionRecord(
            session_id=session_id,
            connection_id=connection.id,
            connection=connection,
            client=client,
            tab_page=tab_page,
            owner_window=self._page_root(tab_page),
            terminal_widget=terminal_widget,
            start_time=time.monotonic(),
            profile=profile,
            expansion_context=expansion_context,
            log_path=log_config.path if log_config.enabled else None,
            log_enabled=log_config.enabled,
            log_scratch=log_scratch,
        )

        self._sessions[session_id] = record

        # The backend may have opened a different (collision-free) name than
        # the one we proposed, and the event can land before the record
        # existed; prefer whatever it actually reported.
        if resolved_log_path[0] and resolved_log_path[0] != record.log_path:
            record.log_path = resolved_log_path[0]
            harden_log_permissions(record.log_path)

        # Notify broadcast coordinator about new session. Ephemeral clusters
        # ("Open in Cluster") are not in connection.cluster_ids, so merge them
        # in: a member session reopened while its ephemeral cluster still
        # broadcasts must rejoin it.
        cluster_ids = (
            self._config_store.cluster_ids_for(connection)
            if self._config_store is not None
            else connection.cluster_ids
        )
        for cluster_id in cluster_ids:
            self._cluster_coordinator.handle_session_added(cluster_id, record)

        # Notify
        self._emit("started", record)

        logger.info("Opened session %s for connection %s", session_id, connection.id)
        return record

    def _open_external_connection(
        self,
        connection: Connection,
        command_spec: Any,
        profile: Any,
        config_store: Any,
        tab_page: Any,
        ask_values: dict[str, str] | None = None,
    ) -> SessionRecord | None:
        """Open an external connection (RDP/VNC) using the external process launcher."""
        # Block RDP/VNC in Flatpak
        if self._is_flatpak and connection.type in (ConnectionType.RDP, ConnectionType.VNC):
            raise CommandError(self._flatpak_unsupported_msg)

        session_id = uuid.uuid4().hex[:12]

        # Resolve secrets for this connection
        resolved_secrets = self._secret_resolver.resolve_connection_secrets(connection)
        self._resolve_additional_secrets(connection, resolved_secrets)

        # Build expansion context for pre/post commands
        if profile:
            expansion_context = self._build_expansion_context(
                profile, connection, resolved_secrets, ask_values
            )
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

        # Build environment
        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        env["LANG"] = "C.UTF-8"
        env["LC_ALL"] = "C.UTF-8"

        # Launch external process
        def on_external_exit(code: int | None, signal: int | None) -> None:
            signal_str = str(signal) if signal is not None else None
            logger.info(
                "External session %s exited: code=%s, signal=%s",
                session_id,
                code,
                signal_str,
            )
            self._cleanup_session(session_id, code, signal_str)

        try:
            external_handle = launch_external(
                argv=command_spec.argv,
                env=command_spec.env,
                cwd=command_spec.cwd,
                on_exit=on_external_exit,
            )
        except Exception as e:
            logger.exception("Failed to launch external process for %s: %s", connection.id, e)
            # No session record exists yet; _notify_error stashes the reason in
            # _open_errors so the UI can explain the failure (e.g. "executable
            # not found in PATH: xfreerdp").
            self._notify_error(connection.id, "start_failed", str(e))
            return None

        # Create session record for external connection
        record = SessionRecord(
            session_id=session_id,
            connection_id=connection.id,
            connection=connection,
            client=None,  # No SessionClient for external connections
            tab_page=tab_page,
            owner_window=self._page_root(tab_page),
            terminal_widget=None,  # No terminal widget for external clients
            start_time=time.monotonic(),
            profile=profile,
            expansion_context=expansion_context,
            log_path=None,  # External clients don't use session logging
            log_enabled=False,
            external_handle=external_handle,
            is_external=True,
        )

        self._sessions[session_id] = record

        # Notify
        self._emit("started", record)

        logger.info("Opened external session %s for connection %s", session_id, connection.id)
        return record

    def _close_grace_ms(self) -> int:
        """Configured SIGTERM->SIGKILL grace for closing a session (ms)."""
        try:
            return int(self._config_store.config.settings.behavior.session_close_grace_ms)
        except (AttributeError, TypeError, ValueError):
            return 2000

    def _shutdown_grace_ms(self) -> int:
        """Configured grace period for application shutdown (ms)."""
        try:
            return int(self._config_store.config.settings.behavior.session_shutdown_grace_ms)
        except (AttributeError, TypeError, ValueError):
            return 3000

    def close_session(self, session_id: str, grace_ms: int | None = None) -> bool:
        """Close a session gracefully.

        Args:
            session_id: The session to close
            grace_ms: Grace period in milliseconds before force-killing. When
                None, the configured ``behavior.session_close_grace_ms`` is used
                (2026-12-26: previously a hard-coded 2000 ms). Callers passing an
                explicit value (e.g. the faster window-close reap) keep it.

        Returns:
            True if session was found and close initiated, False otherwise
        """
        if grace_ms is None:
            grace_ms = self._close_grace_ms()
        record = self._sessions.get(session_id)
        if not record:
            return False

        # Cancel any pending reconnect - user explicitly closed
        self.cancel_reconnect(session_id)
        # A deliberate close is not a connection failure.
        record.user_closed = True

        if record.is_external and record.external_handle:
            # External process - use external terminate
            terminate_external(record.external_handle, grace_ms)
        elif record.client:
            # PTY-based session
            record.client.stop(grace_ms=grace_ms)
        return True

    def close_all_sessions(self, grace_ms: int | None = None) -> None:
        """Close all running sessions (None = configured close grace)."""
        for session_id in list(self._pending_reconnects.keys()):
            self.cancel_reconnect(session_id)
        for session_id in list(self._sessions.keys()):
            self.close_session(session_id, grace_ms)

    # -- Scratch recording bookkeeping (P3-14) --------------------------------

    def _remember_scratch_log(self, record: SessionRecord) -> None:
        """Track a finished session's disposable recording until its tab goes.

        The session is over, but the tab may be kept open (a failed session, or
        ``close_tab_on_exit`` off), so the file outlives the record and is
        deleted when that tab closes instead of immediately.
        """
        if record.log_scratch and not record.log_kept and record.log_path:
            self._scratch_logs[record.session_id] = (record.tab_page, record.log_path)

    def discard_scratch_log(self, session_id: str) -> bool:
        """Delete a finished session's scratch recording, if still tracked."""
        entry = self._scratch_logs.pop(session_id, None)
        if entry is None:
            return False
        _page, path = entry
        with contextlib.suppress(OSError):
            os.remove(path)
            logger.debug("removed temporary session recording %s", path)
            return True
        return False

    def discard_scratch_logs_for_page(self, tab_page: Any) -> int:
        """Delete every finished session's recording that lived on *tab_page*."""
        stale = [
            session_id
            for session_id, (page, _path) in self._scratch_logs.items()
            if page is tab_page
        ]
        return sum(1 for session_id in stale if self.discard_scratch_log(session_id))

    def discard_all_scratch_logs(self) -> int:
        """Delete every tracked scratch recording (application shutdown)."""
        removed = 0
        for session_id in list(self._scratch_logs):
            if self.discard_scratch_log(session_id):
                removed += 1
        self._scratch_logs.clear()
        return removed

    def _cleanup_session(self, session_id: str, code: int | None, signal: str | None) -> None:
        """Clean up a session after it exits."""
        record = self._sessions.pop(session_id, None)
        if not record:
            return
        # Preserve the exit code for the UI: the client clears its process
        # object on exit, so poll() is unavailable by the time the ended
        # callback runs.
        record.exit_code = code

        # The recording is disposable unless the user saved it (P3-14). The tab
        # may stay open, so hand the file to the bookkeeping above and let the
        # window delete it when the tab goes.
        self._remember_scratch_log(record)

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

        # Handle broadcast cleanup
        self._cluster_coordinator.handle_session_ended(session_id)

        # Check if we should attempt reconnect
        if self._should_reconnect(record, code, signal):
            # The record left the live registry; update running indicators
            # now (the replacement's started event flips them back).
            self._notify_running_changed(record, False)
            self._schedule_reconnect(record)
        else:
            # No reconnect - notify session ended
            self._emit("ended", record)

    def _should_reconnect(
        self,
        record: SessionRecord,
        exit_code: int | None,
        signal: str | None,
    ) -> bool:
        """Check if the session should be reconnected."""
        reconnect = record.connection.options.reconnect
        if not reconnect.enabled:
            return False

        # Don't reconnect if cancelled (user closed the tab)
        if record.reconnect_cancelled:
            return False

        # Check max attempts
        if record.reconnect_attempt >= reconnect.max_attempts:
            logger.info(
                "Max reconnect attempts (%d) reached for %s, giving up",
                reconnect.max_attempts,
                record.connection_id,
            )
            # Show toast notification
            self._notify_reconnect_gave_up(record)
            return False

        # Check if exit code matches only_on_exit_codes (if configured)
        if reconnect.only_on_exit_codes and (
            exit_code is None or exit_code not in reconnect.only_on_exit_codes
        ):
            logger.info(
                "Exit code %s not in allowed reconnect codes %s for %s",
                exit_code,
                reconnect.only_on_exit_codes,
                record.connection_id,
            )
            return False

        # Don't reconnect on user-initiated close (signal = "close" or similar)
        return signal != "close"

    def _notify_reconnect_gave_up(self, record: SessionRecord) -> None:
        """Show a notification when reconnect gives up."""
        self._notify_error(
            record.connection_id,
            "reconnect_failed",
            f"Reconnect failed after {record.reconnect_attempt} attempts",
            record=record,
        )

    def _schedule_reconnect(self, record: SessionRecord) -> None:
        """Schedule a reconnect attempt with backoff."""
        reconnect = record.connection.options.reconnect
        backoff_ms = reconnect.backoff_ms

        # Increment attempt counter
        record.reconnect_attempt += 1
        attempt = record.reconnect_attempt

        # Keep the record reachable for the timer callback: it has already
        # been removed from the live registry because its process exited.
        self._pending_reconnects[record.session_id] = record

        logger.info(
            "Scheduling reconnect attempt %d/%d for %s in %dms",
            attempt,
            reconnect.max_attempts,
            record.connection_id,
            backoff_ms,
        )

        # Notify reconnect callback
        if self._on_reconnect:
            self._on_reconnect(record, attempt, reconnect.max_attempts)

        # Update tab subtitle to show reconnect attempt
        if record.tab_page:
            with contextlib.suppress(Exception):
                record.tab_page.set_tooltip(
                    f"Reconnecting... (attempt {attempt}/{reconnect.max_attempts})"
                )

        # Schedule reconnect using GLib timeout
        if GLib:
            record.reconnect_timer_id = GLib.timeout_add(
                backoff_ms, self._execute_reconnect, record.session_id
            )
        else:
            # Fallback for non-GTK contexts (tests)
            import threading

            def delayed_reconnect() -> None:
                self._execute_reconnect(record.session_id)

            timer = threading.Timer(backoff_ms / 1000.0, delayed_reconnect)
            timer.start()
            record.reconnect_timer_id = id(timer)

    def _execute_reconnect(self, session_id: str) -> bool:
        """Execute a reconnect attempt. Returns False to not repeat the timer."""
        record = self._pending_reconnects.pop(session_id, None)
        if record is None:
            # Compatibility for records still present in the live registry
            # (unit/integration callers that seed _sessions directly).
            record = self._sessions.get(session_id)
        if not record:
            return False

        # Clear the timer ID
        record.reconnect_timer_id = None

        # Check if cancelled
        if record.reconnect_cancelled:
            logger.info("Reconnect cancelled for %s", record.connection_id)
            self._emit("ended", record)
            return False

        logger.info(
            "Executing reconnect attempt %d for %s",
            record.reconnect_attempt,
            record.connection_id,
        )

        # Try to open a new session for the same connection, keeping its
        # saved cluster context (cluster variables) across the reconnect.
        reconnect_cluster_id = None
        if (
            record.profile is not None
            and record.profile.cluster_id is not None
            and (
                self._config_store is None
                or any(
                    cluster.id == record.profile.cluster_id
                    for cluster in self._config_store.config.clusters
                )
            )
        ):
            reconnect_cluster_id = record.profile.cluster_id
        try:
            new_record = self.open_connection(
                record.connection,
                tab_page=record.tab_page,
                terminal_widget=record.terminal_widget,
                config_store=self._config_store,
                cluster_id=reconnect_cluster_id,
            )
        except Exception:
            logger.exception("Reconnect attempt failed for %s", record.connection_id)
            new_record = None

        if new_record:
            self._open_errors.pop(record.connection_id, None)
            # Transfer reconnect state to new record
            new_record.reconnect_attempt = record.reconnect_attempt
            new_record.reconnect_cancelled = record.reconnect_cancelled

            # Update the page's session pointer and tab subtitle.
            if new_record.tab_page is not None:
                with contextlib.suppress(Exception):
                    setattr(new_record.tab_page, "_pac_session_record", new_record)  # noqa: B010
                with contextlib.suppress(Exception):
                    reconnect = record.connection.options.reconnect
                    new_record.tab_page.set_tooltip(
                        f"Reconnected (attempt {record.reconnect_attempt}/{reconnect.max_attempts})"
                    )
        else:
            # Any open error stashed by open_connection belongs to this failed
            # attempt, not to the next user-initiated open.
            self._open_errors.pop(record.connection_id, None)
            # Reconnect failed: schedule the next attempt while available,
            # otherwise report the failure and let the UI treat the session
            # as ended (no ghost "Reconnecting..." tab forever).
            reconnect = record.connection.options.reconnect
            if record.reconnect_cancelled:
                self._emit("ended", record)
            elif record.reconnect_attempt < reconnect.max_attempts and self._should_reconnect(
                record, record.exit_code, None
            ):
                self._schedule_reconnect(record)
            else:
                self._notify_reconnect_gave_up(record)
                self._emit("ended", record)

        return False  # Don't repeat the timer

    def cancel_reconnect(self, session_id: str) -> bool:
        """Cancel any pending reconnect for a session.

        Call this when the user explicitly closes a tab.
        """
        record = self._pending_reconnects.pop(session_id, None)
        if record is None:
            record = self._sessions.get(session_id)
        if not record:
            return False

        record.reconnect_cancelled = True

        # Cancel the timer if scheduled
        if record.reconnect_timer_id and GLib:
            with contextlib.suppress(Exception):
                GLib.source_remove(record.reconnect_timer_id)
            record.reconnect_timer_id = None

        logger.info("Reconnect cancelled for session %s", session_id)
        return True

    def get_pending_reconnects(self) -> list[SessionRecord]:
        """Return sessions waiting for an automatic reconnect timer."""
        return list(self._pending_reconnects.values())

    def cancel_reconnects_for_page(self, tab_page: Any) -> int:
        """Cancel every pending reconnect tied to *tab_page*."""
        stale = [
            session_id
            for session_id, record in self._pending_reconnects.items()
            if record.tab_page is tab_page
        ]
        return sum(1 for session_id in stale if self.cancel_reconnect(session_id))

    def cancel_reconnects_for_terminal(self, terminal: Any) -> int:
        """Cancel every pending reconnect tied to *terminal*."""
        stale = [
            session_id
            for session_id, record in self._pending_reconnects.items()
            if record.terminal_widget is terminal
        ]
        return sum(1 for session_id in stale if self.cancel_reconnect(session_id))

    def toggle_logging(self, session_id: str) -> bool:
        """Toggle logging on/off for a session.

        Args:
            session_id: The session to toggle logging for

        Returns:
            True if logging state was toggled, False if session not found
        """
        record = self._sessions.get(session_id)
        if not record:
            return False

        if record.is_external:
            # External sessions don't support logging
            logger.warning("Toggle logging not supported for external sessions")
            return False

        assert record.client is not None, "Internal session must have a client"

        if record.log_enabled:
            # Disable logging - stop logging in backend
            record.client.toggle_logging(False)
            record.log_enabled = False
            record.log_path = None
            logger.info("Logging disabled for session %s", session_id)
        else:
            # Enable logging - need to resolve path and start in backend
            # For now, we can only disable since we'd need to resolve path again
            # This is a limitation - full toggle on would require re-resolving path
            logger.warning("Toggle logging on not fully implemented - only off supported")
            return False

        return True

    def open_log_folder(self, session_id: str) -> bool:
        """Open the log file's folder in the file manager.

        Args:
            session_id: The session whose log folder to open

        Returns:
            True if folder was opened, False if no log path or session not found
        """
        record = self._sessions.get(session_id)
        if not record or not record.log_path:
            return False

        log_path = Path(record.log_path)
        if not log_path.exists():
            logger.warning("Log file does not exist: %s", record.log_path)
            return False

        # Open parent directory in file manager
        folder = log_path.parent
        try:
            import subprocess

            subprocess.Popen(["xdg-open", str(folder)])
            return True
        except Exception as e:
            logger.error("Failed to open log folder: %s", e)
            return False

    def _notify_error(
        self,
        connection_id: str,
        code: str,
        message: str,
        *,
        session_id: str | None = None,
        record: SessionRecord | None = None,
    ) -> None:
        """Deliver a session error to the record's owning window or stash it.

        Runtime errors (backend error, reconnect give-up) are routed through
        :meth:`_emit` to the window owning the record's tab — the shared
        manager has no constructor callbacks, so gating on
        ``self._on_session_error`` silently dropped every error. A runtime
        error is looked up by *session_id* rather than connection id so split
        panes sharing one connection don't mark the wrong record. Failures
        before a record exists (profile/command/pre-command/spawn) are kept
        in ``_open_errors`` for the open-failure dialog.
        """
        if record is None and session_id is not None:
            record = self._sessions.get(session_id)
        if record is not None:
            record.error_message = message
            self._emit("error", record, code, message)
            return
        if session_id is None:
            self._open_errors[connection_id] = message

    def shutdown(self, grace_ms: int | None = None) -> None:
        """Shutdown all sessions (called on app quit).

        Args:
            grace_ms: Grace period before force-killing. When None, the
                configured ``behavior.session_shutdown_grace_ms`` is used
                (2026-12-26: previously a hard-coded 3000 ms).
        """
        if grace_ms is None:
            grace_ms = self._shutdown_grace_ms()
        logger.info("SessionManager shutdown with grace_ms=%d", grace_ms)
        self.close_all_sessions(grace_ms)

    # For backward compatibility
    def get_session_by_connection(self, connection_id: str) -> list[SessionRecord]:
        """Alias for get_sessions_for_connection."""
        return self.get_sessions_for_connection(connection_id)


# ---------------------------------------------------------------------------
# Shared, application-level manager (P2-12)
# ---------------------------------------------------------------------------

# (id(application), id(config_store)) -> (application, config_store, manager).
# The strong references stored alongside the ids keep both objects alive, so
# an id can never be recycled and hand a window the wrong manager.
_SHARED_SESSION_MANAGERS: dict[tuple[int, int], tuple[Any, Any, SessionManager]] = {}


def shared_session_manager(
    application: Any,
    config_store: Any = None,
    **kwargs: Any,
) -> SessionManager:
    """Return the single :class:`SessionManager` shared by *application*'s windows.

    Sessions are an application-wide resource (plan §4.7 / ADR-007: one
    process, many windows). One manager per (application, config store) pair
    means a tab moved or exploded into another window keeps its live session
    even when the window that opened it closes, because the records, the
    backend clients and the reconnect timers all live on the shared
    manager and the UI callbacks are routed to the window that owns the tab.

    Keying on the config store as well matters for tests: a module-scoped
    ``Adw.Application`` fixture is reused with a different ``ConfigStore``
    per test, and those must not share stale sessions.

    The manager is created without UI callbacks — :meth:`SessionManager._emit`
    routes every event to the owning window itself.
    """
    key = (id(application), id(config_store))
    existing = _SHARED_SESSION_MANAGERS.get(key)
    if existing is not None:
        return existing[2]
    manager = SessionManager(config_store=config_store, **kwargs)
    _SHARED_SESSION_MANAGERS[key] = (application, config_store, manager)
    return manager


def reset_shared_session_managers() -> None:
    """Drop the shared-manager cache (tests only)."""
    _SHARED_SESSION_MANAGERS.clear()
