"""Command-line interface and single-instance argument forwarding.

This module is deliberately free of GTK imports: ``--version``, ``--help``,
``--list``, ``--list-json``, ``--dump-config``, and ``--no-ui`` all work
without a display or a graphical toolkit. The GTK application is imported
lazily only when a graphical launch is actually requested.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

import yaml

from pac_manager import constants, logging_setup

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CONFIG_INVALID = 3
EXIT_IMPORT_FAILED = 4

CONNECTION_TYPES = frozenset({"ssh", "local", "rdp", "vnc", "telnet", "mosh", "command"})
_GEOMETRY_PATTERN = re.compile(r"^[0-9]+x[0-9]+(?:[+-][0-9]+[+-][0-9]+)?$")

_FORWARDABLE_OPTIONS = frozenset(
    {
        "--start-uuid",
        "--open-cluster",
        "--separate-window",
        # P2-15: app-level quick actions. A launcher right-click (the desktop
        # file's ``Actions=``) or a user-written shortcut can drive a running
        # instance through these, so they must survive forwarding.
        "--new-local-shell",
        "--quick-connect",
        "--new-connection",
        "--preferences",
    }
)

# CLI flag -> the ``app.*`` action name it triggers. The desktop file's action
# groups call these; :func:`forwarded_command` turns them into a single
# ``ForwardedCommand.action``.
_ACTION_FLAGS: dict[str, str] = {
    "--new-local-shell": "new-local-shell",
    "--quick-connect": "quick-connect",
    "--new-connection": "new-connection",
    "--preferences": "preferences",
}


class UsageError(Exception):
    """A command line that argparse would normally reject with exit code 2."""

    def __init__(self, message: str, usage: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.usage = usage


class PacArgumentParser(argparse.ArgumentParser):
    """Argument parser that raises instead of calling ``sys.exit(2)``."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message, self.format_usage())


class ConfigInvalidError(Exception):
    """The configuration file exists but cannot be used."""


@dataclass(frozen=True)
class ForwardedCommand:
    """The subset of a command line that a primary instance can act on."""

    start_uuid: str | None = None
    cluster: str | None = None
    open_cluster: str | None = None
    uuid: str | None = None
    separate_window: bool = False
    # P2-15: an app-level quick action (``app.*`` name), e.g. from a desktop
    # file ``Actions=`` entry. See ``_ACTION_FLAGS``.
    action: str | None = None
    # P2-16: a connection file to import, opened from the desktop ("Open with
    # PAC Manager", i.e. ``Exec=pac %F``) or passed as a path argument.
    open_path: str | None = None

    @property
    def is_empty(self) -> bool:
        """Return whether the command asks the application to do nothing."""
        return not any(
            (
                self.start_uuid,
                self.open_cluster,
                self.uuid,
                self.separate_window,
                self.action,
                self.open_path,
            )
        )


ForwardHandler = Callable[[ForwardedCommand], None]
ErrorSink = Callable[[str], None]


def _geometry(value: str) -> str:
    if not _GEOMETRY_PATTERN.match(value):
        raise argparse.ArgumentTypeError("expected WxH or WxH+X+Y, e.g. 1100x720+100+50")
    return value


def _start_uuid(value: str) -> str:
    identifier, separator, cluster = value.partition(":")
    if not identifier or (separator and not cluster):
        raise argparse.ArgumentTypeError("expected UUID[:CLUSTER]")
    return value


def _non_empty(value: str) -> str:
    if not value:
        raise argparse.ArgumentTypeError("must not be empty")
    return value


def split_start_uuid(value: str) -> tuple[str, str | None]:
    """Split ``UUID[:CLUSTER]`` into its identifier and optional cluster."""
    identifier, separator, cluster = value.partition(":")
    return identifier, cluster if separator else None


# A connection id is a canonical lowercase UUID4 hex string (32 chars); older
# fixtures used shorter hex. Anything that does not look like one *may* be a
# file path.
_HEX_ID_RE = re.compile(r"^[0-9a-f]{8,64}$", re.IGNORECASE)


def is_openable_file(value: str) -> bool:
    """True when *value* names an existing file rather than a connection id.

    The positional ``uuid`` argument is a compatibility hook, and a desktop
    entry's ``Exec=pac %F`` delivers an opened file through exactly that slot.
    Telling the two apart means "Open with PAC Manager" imports the file
    instead of looking for a connection with that name (P2-16).
    """
    if not value or _HEX_ID_RE.match(value):
        return False
    try:
        return Path(value).is_file()
    except (OSError, ValueError):
        return False


def build_parser(prog: str = "pac") -> PacArgumentParser:
    """Build the normative CLI parser from plan §10.1."""
    parser = PacArgumentParser(
        prog=prog,
        description="PAC Manager — a modern Linux connection manager",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{constants.APP_NAME} {constants.VERSION}",
    )
    parser.add_argument("--config", type=Path, metavar="PATH", help="alternate config file")
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    # There is deliberately no --new-instance: PAC Manager is strictly
    # single-instance (plan §4.7, §10.1). A second launch always forwards to
    # the running one and exits, so two UI instances can never start.
    parser.add_argument(
        "--start-uuid",
        type=_start_uuid,
        metavar="UUID[:CLUSTER]",
        help="open a connection, optionally within a cluster",
    )
    parser.add_argument(
        "--open-cluster",
        type=_non_empty,
        metavar="ID",
        help="open all cluster members",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help='print connections as "uuid<TAB>name<TAB>type"',
    )
    parser.add_argument("--list-json", action="store_true", help="machine-readable listing")
    parser.add_argument(
        "--dump-config",
        action="store_true",
        help="print the effective config with secrets redacted and exit",
    )
    parser.add_argument(
        "--import",
        dest="import_path",
        type=Path,
        metavar="PATH",
        help="run legacy import into the current config, then exit",
    )
    parser.add_argument(
        "--export",
        dest="export_path",
        type=Path,
        metavar="PATH",
        help="export all connections, then exit",
    )
    parser.add_argument(
        "--no-ui",
        action="store_true",
        help="validate the config and exit (for packaging tests)",
    )
    parser.add_argument(
        "--migrate-secrets",
        dest="migrate_secrets",
        metavar="TARGET",
        choices=("auto", "encrypted", "libsecret", "keepass", "none"),
        help=(
            "copy every saved secret from the configured backend to TARGET and "
            "switch the config to it, then exit; the source copies are never "
            "deleted (an encrypted source asks for the master password)"
        ),
    )
    parser.add_argument(
        "--geometry",
        type=_geometry,
        metavar="WxH+X+Y",
        help="initial window geometry (X11; ignored on Wayland)",
    )
    # P2-15: launcher quick actions. Each maps to an existing ``app.*`` action
    # and is forwardable, so it works whether or not PAC Manager is running.
    parser.add_argument(
        "--new-local-shell",
        action="store_true",
        help="open a local shell (launcher quick action)",
    )
    parser.add_argument(
        "--quick-connect",
        action="store_true",
        help="open the quick connect dialog (launcher quick action)",
    )
    parser.add_argument(
        "--new-connection",
        action="store_true",
        help="create a new connection profile (launcher quick action)",
    )
    parser.add_argument(
        "--preferences",
        action="store_true",
        help="open preferences (launcher quick action)",
    )
    parser.add_argument(
        "--separate-window",
        action="store_true",
        help="open the connection in a new window",
    )
    parser.add_argument(
        "--log-level",
        choices=("debug", "info", "warning", "error"),
        help="console log level",
    )
    parser.add_argument("uuid", nargs="?", help="connection UUID (compatibility argument)")
    return parser


def build_forward_parser(prog: str = "pac") -> PacArgumentParser:
    """Build the restricted parser used for secondary-instance arguments.

    Every option here must also appear in :data:`_FORWARDABLE_OPTIONS`; the
    dispatcher rejects anything the running instance cannot act on, so a
    secondary launch can never change the primary's configuration.
    """
    parser = PacArgumentParser(prog=prog, add_help=False)
    parser.add_argument("--start-uuid", type=_start_uuid, metavar="UUID[:CLUSTER]")
    parser.add_argument("--open-cluster", type=_non_empty, metavar="ID")
    parser.add_argument("--separate-window", action="store_true")
    # P2-15: launcher quick actions.
    parser.add_argument("--new-local-shell", action="store_true")
    parser.add_argument("--quick-connect", action="store_true")
    parser.add_argument("--new-connection", action="store_true")
    parser.add_argument("--preferences", action="store_true")
    parser.add_argument("uuid", nargs="?")
    return parser


def forwarded_command(namespace: argparse.Namespace) -> ForwardedCommand:
    """Convert a parsed namespace into the forwardable command subset."""
    start_uuid = getattr(namespace, "start_uuid", None)
    identifier: str | None = None
    cluster: str | None = None
    if start_uuid:
        identifier, cluster = split_start_uuid(start_uuid)
    action: str | None = None
    for flag, name in _ACTION_FLAGS.items():
        attribute = flag[2:].replace("-", "_")
        if getattr(namespace, attribute, False):
            action = name
            break
    # P2-16: a positional that is an existing file is a connection file to
    # import ("Open with PAC Manager"), not a connection id.
    positional = getattr(namespace, "uuid", None)
    open_path: str | None = None
    if positional and is_openable_file(positional):
        open_path = positional
        positional = None
    return ForwardedCommand(
        start_uuid=identifier,
        cluster=cluster,
        open_cluster=getattr(namespace, "open_cluster", None),
        uuid=positional,
        separate_window=bool(getattr(namespace, "separate_window", False)),
        action=action,
        open_path=open_path,
    )


class CommandLineDispatcher:
    """Route local and forwarded command lines without importing GTK.

    The primary handler receives only the forwardable subset; the dispatcher
    rejects anything that cannot be forwarded, which keeps a secondary launch
    from silently changing the running instance's configuration.
    """

    def __init__(
        self,
        primary: ForwardHandler,
        *,
        prog: str = "pac",
        error: ErrorSink | None = None,
        error_stream: TextIO | None = None,
    ) -> None:
        self._primary = primary
        self._prog = prog
        self._initial_parser = build_parser(prog)
        self._forward_parser = build_forward_parser(prog)
        if error is not None:
            self._error: ErrorSink = error
        else:
            stream = sys.stderr if error_stream is None else error_stream
            self._error = lambda message: print(message, file=stream)

    def initial(self, argv: Sequence[str]) -> int:
        """Handle the command line of the process that became the primary."""
        try:
            namespace = self._initial_parser.parse_args(list(argv))
        except UsageError as exc:
            self._report_usage_error(exc)
            return EXIT_USAGE
        self._primary(forwarded_command(namespace))
        return EXIT_OK

    def forwarded(self, argv: Sequence[str]) -> int:
        """Handle arguments forwarded by a secondary instance."""
        rejected = self._non_forwardable(argv)
        if rejected is not None:
            self._error(
                f"{self._prog}: {rejected} cannot be applied to a running instance; "
                "it is ignored because PAC Manager is single-instance"
            )
            return EXIT_USAGE
        try:
            namespace = self._forward_parser.parse_args(list(argv))
        except UsageError as exc:
            self._report_usage_error(exc)
            return EXIT_USAGE
        self._primary(forwarded_command(namespace))
        return EXIT_OK

    def _non_forwardable(self, argv: Sequence[str]) -> str | None:
        for argument in argv:
            if argument == "--":
                break
            if not argument.startswith("-"):
                continue
            name = argument.split("=", 1)[0]
            if name not in _FORWARDABLE_OPTIONS:
                return name
        return None

    def _report_usage_error(self, exc: UsageError) -> None:
        if exc.usage:
            self._error(exc.usage.rstrip())
        self._error(f"{self._prog}: error: {exc.message}")


def _listing(document: dict[str, Any]) -> list[dict[str, str]]:
    connections = document.get("connections", [])
    if not isinstance(connections, list):
        raise ConfigInvalidError("connections must be a list")
    listing: list[dict[str, str]] = []
    for index, entry in enumerate(connections):
        if not isinstance(entry, dict):
            raise ConfigInvalidError(f"connections[{index}] must be a mapping")
        if entry.get("kind", "connection") != "connection":
            continue
        identifier = entry.get("id")
        name = entry.get("name")
        kind = entry.get("type")
        if not isinstance(identifier, str) or not identifier:
            raise ConfigInvalidError(f"connections[{index}].id must be a non-empty string")
        if not isinstance(name, str):
            raise ConfigInvalidError(f"connections[{index}].name must be a string")
        if kind not in CONNECTION_TYPES:
            raise ConfigInvalidError(
                f"connections[{index}].type must be one of {sorted(CONNECTION_TYPES)}"
            )
        listing.append({"uuid": identifier, "name": name, "type": kind})
    return listing


def load_document(path: Path) -> dict[str, Any]:
    """Load and lightly validate a config document.

    This is intentionally read-only scaffolding for the P0 command line; the
    authoritative loader and full schema validation arrive with
    ``core.config``/``core.schema`` in P1. A missing file is valid and means
    "start with defaults".
    """
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigInvalidError(f"cannot read {path}: {exc}") from exc
    try:
        document = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigInvalidError(f"invalid YAML in {path}: {exc}") from exc
    if document is None:
        return {}
    if not isinstance(document, dict):
        raise ConfigInvalidError(f"{path}: top level must be a mapping")
    version = document.get("version")
    if version is not None and version != 5:
        raise ConfigInvalidError(f"{path}: unsupported schema version {version!r}")
    # Validate the parts the CLI exposes so a broken file fails here rather
    # than later in the UI.
    _listing(document)
    return document


def _write_document(document: dict[str, Any]) -> str:
    return yaml.safe_dump(document, sort_keys=False, allow_unicode=True, default_flow_style=False)


def _configure_logging(namespace: argparse.Namespace) -> None:
    logging_setup.configure(debug=True if namespace.debug else None)
    if namespace.log_level:
        logging_setup.set_level(logging.getLevelName(namespace.log_level.upper()))


def _display_available() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _launch_gui(argv: Sequence[str], *, config_path: Path | None) -> int:
    if not _display_available():
        print(
            "pac: no display; cannot open the graphical interface (use --no-ui or --list)",
            file=sys.stderr,
        )
        return EXIT_ERROR
    try:
        from pac_manager.app import create_application
    except ImportError as exc:  # pragma: no cover - depends on host packages
        print(f"pac: GTK4/libadwaita is required for the UI: {exc}", file=sys.stderr)
        return EXIT_ERROR
    application = create_application(config_path=config_path)
    try:
        return int(application.run([sys.argv[0], *argv]))
    except KeyboardInterrupt:
        # PyGObject's Gio.Application.run() installs a SIGINT handler that
        # calls quit(), then re-raises KeyboardInterrupt from its context
        # manager exit. Shutdown already ran (config/session saved, sessions
        # stopped), so treat the interrupt as a normal exit: no traceback.
        return EXIT_OK


def _export_document(path: Path, document: dict[str, Any]) -> int:
    data = _write_document(document).encode("utf-8")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        path.chmod(0o600)
    except OSError as exc:
        print(f"pac: cannot export to {path}: {exc}", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_OK


def _ask_master_password(prompt: str = "Master password: ") -> str:
    """Prompt for the master password on the terminal.

    Split out so the migration tests can monkeypatch it instead of typing on a
    real TTY.
    """
    import getpass

    return getpass.getpass(prompt)


def _migrate_secrets(config_path: Path, target: str) -> int:
    """Headless backend switch: copy every secret, then repoint the config.

    Mirrors the Preferences "Switch and migrate" action for scripts and remote
    shells. The source copies are never deleted, and the config is only
    repointed once the whole copy verified clean, so a failed migration leaves
    the backend unchanged. An encrypted source prompts for its master password.
    """
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import SecretBackend
    from pac_manager.secrets import get_secret_store
    from pac_manager.secrets.encrypted_store import EncryptedConfigStore
    from pac_manager.secrets.migration import migrate_secrets

    if not config_path.exists():
        # Never invent a config here: migrating implies an existing store of
        # secrets to move, and ConfigStore.load() would otherwise silently
        # create a default one and "migrate" nothing.
        print(f"pac: no config at {config_path}; nothing to migrate.", file=sys.stderr)
        return EXIT_ERROR

    enc_path = config_path.parent / "secrets.enc"

    try:
        store = ConfigStore(config_path)
        store.load()
    except Exception as exc:  # lock contention, unreadable/invalid file, ...
        print(f"pac: cannot load the config: {exc}", file=sys.stderr)
        return EXIT_ERROR

    try:
        source_name = str(store.config.settings.secrets.backend)
        if source_name == target:
            print(f"pac: already using the '{target}' secret backend; nothing to do.")
            return EXIT_OK

        try:
            source = get_secret_store(
                source_name, path=enc_path if source_name in ("encrypted", "auto") else None
            )
            target_store = get_secret_store(
                target, path=enc_path if target in ("encrypted", "auto") else None
            )
        except ValueError as exc:
            print(f"pac: {exc}", file=sys.stderr)
            return EXIT_ERROR

        # An encrypted source must be unlocked before its secrets can be read.
        if (
            isinstance(source, EncryptedConfigStore)
            and source.is_initialized()
            and not source.is_unlocked()
        ):
            password = _ask_master_password()
            if not source.unlock(password):
                print("pac: incorrect master password.", file=sys.stderr)
                return EXIT_ERROR

        result = migrate_secrets(source, target_store)
        for key, message in result.errors:
            print(f"pac: {key or '(secret list)'}: {message}", file=sys.stderr)
        print(
            f"pac: migrated {result.moved}/{result.total} secrets "
            f"from '{source_name}' to '{target}'."
        )
        if result.errors:
            print(
                "pac: the backend was NOT switched; fix the errors above and retry.",
                file=sys.stderr,
            )
            return EXIT_ERROR

        with store.transaction():
            store.config.settings.secrets.backend = SecretBackend(target)
            store.save()
        print(f"pac: secret backend is now '{target}'.")
        return EXIT_OK
    finally:
        store.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the process exit code."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser("pac")

    try:
        namespace = parser.parse_args(arguments)
    except UsageError as exc:
        if exc.usage:
            sys.stderr.write(exc.usage)
        sys.stderr.write(f"pac: error: {exc.message}\n")
        return EXIT_USAGE

    if namespace.config is not None:
        config_path = namespace.config.expanduser()
    else:
        config_path = constants.config_file()

    _configure_logging(namespace)
    logger = logging.getLogger(logging_setup.LOGGER_NAME)
    logger.debug("command line: %s", arguments)
    logger.debug("config file: %s", config_path)

    if namespace.migrate_secrets is not None:
        return _migrate_secrets(config_path, namespace.migrate_secrets)

    wants_document = bool(
        namespace.no_ui
        or namespace.list
        or namespace.list_json
        or namespace.dump_config
        or namespace.export_path
    )
    document: dict[str, Any] | None = None
    if wants_document:
        try:
            document = load_document(config_path)
        except ConfigInvalidError as exc:
            print(f"pac: {exc}", file=sys.stderr)
            return EXIT_CONFIG_INVALID

    if namespace.no_ui:
        return EXIT_OK

    if namespace.list:
        assert document is not None
        for entry in _listing(document):
            print(f"{entry['uuid']}\t{entry['name']}\t{entry['type']}")
        return EXIT_OK

    if namespace.list_json:
        assert document is not None
        print(json.dumps(_listing(document), ensure_ascii=False, indent=2))
        return EXIT_OK

    if namespace.dump_config:
        assert document is not None
        print(logging_setup.redact(_write_document(document)).rstrip())
        return EXIT_OK

    if namespace.import_path is not None:
        print(
            "pac: legacy import is not available yet; it arrives with the importer milestone",
            file=sys.stderr,
        )
        return EXIT_ERROR

    if namespace.export_path is not None:
        assert document is not None
        return _export_document(namespace.export_path.expanduser(), document)

    return _launch_gui(arguments, config_path=namespace.config)
