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

_FORWARDABLE_OPTIONS = frozenset({"--start-uuid", "--open-cluster", "--separate-window"})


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

    @property
    def is_empty(self) -> bool:
        """Return whether the command asks the application to do nothing."""
        return not any((self.start_uuid, self.open_cluster, self.uuid, self.separate_window))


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
    parser.add_argument(
        "--new-instance",
        action="store_true",
        help="do not forward to an existing instance",
    )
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
        "--geometry",
        type=_geometry,
        metavar="WxH+X+Y",
        help="initial window geometry (X11; ignored on Wayland)",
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
    """Build the restricted parser used for secondary-instance arguments."""
    parser = PacArgumentParser(prog=prog, add_help=False)
    parser.add_argument("--start-uuid", type=_start_uuid, metavar="UUID[:CLUSTER]")
    parser.add_argument("--open-cluster", type=_non_empty, metavar="ID")
    parser.add_argument("--separate-window", action="store_true")
    parser.add_argument("uuid", nargs="?")
    return parser


def forwarded_command(namespace: argparse.Namespace) -> ForwardedCommand:
    """Convert a parsed namespace into the forwardable command subset."""
    start_uuid = getattr(namespace, "start_uuid", None)
    identifier: str | None = None
    cluster: str | None = None
    if start_uuid:
        identifier, cluster = split_start_uuid(start_uuid)
    return ForwardedCommand(
        start_uuid=identifier,
        cluster=cluster,
        open_cluster=getattr(namespace, "open_cluster", None),
        uuid=getattr(namespace, "uuid", None),
        separate_window=bool(getattr(namespace, "separate_window", False)),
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
                f"{self._prog}: {rejected} is not forwarded to a running instance; "
                "use --new-instance"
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


def _launch_gui(argv: Sequence[str], *, new_instance: bool, config_path: Path | None) -> int:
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
    application = create_application(new_instance=new_instance, config_path=config_path)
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

    return _launch_gui(
        arguments,
        new_instance=namespace.new_instance,
        config_path=namespace.config,
    )
