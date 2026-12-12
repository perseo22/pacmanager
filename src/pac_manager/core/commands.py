"""Safe argv builders for every connection type (plan §8.6, P1-08).

Every builder returns a :class:`CommandSpec` that is ready for
``execvpe``/``posix_spawn``: an argv list, environment overrides, an optional
working directory, and advisory notes. No builder ever returns a shell string
and no credential is placed in argv; callers must never re-join these elements
through a shell.

The builders are deliberately small at this milestone. Later tasks (P4/P6) add
SSH auth/profile details, jump chains, RDP/VNC-specific fields, and runtime
binary detection without changing the ``CommandSpec`` contract.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pac_manager.core.errors import CommandError
from pac_manager.core.model import (
    AuthMethod,
    Connection,
    ConnectionType,
    ProxyType,
    Settings,
)


@dataclass(frozen=True)
class CommandSpec:
    """A fully-formed, shell-free process invocation."""

    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    notes: tuple[str, ...] = ()


def _require_type(connection: Connection, expected: ConnectionType) -> None:
    if connection.type != expected:
        raise CommandError(
            f"connection type {connection.type.value!r} cannot be built as {expected.value!r}",
            path="type",
            code="type",
        )


def _host(connection: Connection) -> str:
    host = connection.host
    if host is None or not host.strip():
        raise CommandError("host is required", path="host", code="required")
    return host.strip()


def _port(connection: Connection) -> int | None:
    port = connection.port
    if port is None:
        return None
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise CommandError("port must be 1..65535", path="port", code="range")
    return port


def _extra_args(connection: Connection) -> list[str]:
    arguments = list(connection.options.extra_args)
    for index, value in enumerate(arguments):
        if not isinstance(value, str):
            raise CommandError(
                f"extra_args[{index}] must be a string", path="options.extra_args", code="type"
            )
    return arguments


def _validate_env(values: Mapping[Any, Any]) -> None:
    for key, value in values.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise CommandError(
                "environment keys and values must be strings", path="env", code="type"
            )


def _env(connection: Connection, overrides: Mapping[str, str] | None) -> dict[str, str]:
    _validate_env(connection.options.env)
    _validate_env(overrides or {})
    env = copy.deepcopy(dict(connection.options.env))
    env.update(overrides or {})
    return env


def _destination(connection: Connection) -> str:
    host = _host(connection)
    if connection.user:
        return f"{connection.user}@{host}"
    return host


def _spec(
    argv: list[str],
    connection: Connection,
    *,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    notes: Sequence[str] = (),
) -> CommandSpec:
    return CommandSpec(argv=argv, env=_env(connection, env), cwd=cwd, notes=tuple(notes))


def build_ssh(
    connection: Connection,
    *,
    jump: str | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> CommandSpec:
    """Build an OpenSSH invocation.

    *jump* is an already-resolved ``[user@]host[:port]`` destination; P4-04
    resolves ``proxy.jump`` ids into that form. A jump proxy without a resolved
    destination is rejected rather than guessed.
    """
    _require_type(connection, ConnectionType.SSH)
    _host(connection)
    port = _port(connection)

    if connection.auth.method == AuthMethod.KEY and not connection.auth.key_file:
        raise CommandError(
            "key authentication requires auth.key_file", path="auth.key_file", code="auth"
        )

    argv = ["ssh"]
    if port is not None:
        argv.extend(["-p", str(port)])
    if connection.auth.key_file:
        argv.extend(["-i", connection.auth.key_file])
    if jump is not None:
        argv.extend(["-J", jump])
    elif connection.proxy.type == ProxyType.JUMP:
        if not connection.proxy.jump:
            raise CommandError(
                "jump proxy requires a resolved destination", path="proxy.jump", code="proxy"
            )
        argv.extend(["-J", connection.proxy.jump])
    elif connection.proxy.type == ProxyType.COMMAND and connection.proxy.command:
        raise CommandError(
            "command proxies are not supported by build_ssh yet",
            path="proxy.command",
            code="proxy",
        )

    argv.append(_destination(connection))
    argv.extend(_extra_args(connection))
    return _spec(argv, connection, env=env, cwd=cwd)


def build_local(
    connection: Connection,
    *,
    settings: Settings | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> CommandSpec:
    """Build the configured local shell (plan §5.2 ``settings.local_shell``)."""
    _require_type(connection, ConnectionType.LOCAL)
    shell = (settings or Settings()).local_shell
    argv = [shell.binary, *shell.options]
    if not connection.commands.local_shell_login:
        argv = [arg for arg in argv if arg not in {"-login", "--login", "-l"}]
    argv.extend(_extra_args(connection))
    return _spec(
        argv,
        connection,
        env=env,
        cwd=cwd if cwd is not None else shell.directory,
    )


def build_mosh(connection: Connection, *, env: Mapping[str, str] | None = None) -> CommandSpec:
    """Build a MOSH invocation; the SSH port is passed through ``--ssh``."""
    _require_type(connection, ConnectionType.MOSH)
    _host(connection)
    port = _port(connection)

    argv = ["mosh"]
    if port is not None:
        argv.append(f"--ssh=ssh -p {port}")
    argv.append(_destination(connection))
    argv.extend(_extra_args(connection))
    notes = ("MOSH needs UDP connectivity",)
    return _spec(argv, connection, env=env, notes=notes)


def build_telnet(connection: Connection, *, env: Mapping[str, str] | None = None) -> CommandSpec:
    """Build a Telnet invocation with the host and port as separate arguments."""
    _require_type(connection, ConnectionType.TELNET)
    host = _host(connection)
    port = _port(connection)

    argv = ["telnet"]
    if connection.user:
        argv.extend(["-l", connection.user])
    argv.append(host)
    if port is not None:
        argv.append(str(port))
    argv.extend(_extra_args(connection))
    return _spec(argv, connection, env=env)


def build_rdp(
    connection: Connection,
    *,
    binary: str = "xfreerdp",
    env: Mapping[str, str] | None = None,
) -> CommandSpec:
    """Build an RDP client invocation without ever putting a password in argv."""
    _require_type(connection, ConnectionType.RDP)
    host = _host(connection)
    port = _port(connection)

    target = f"{host}:{port}" if port is not None else host
    argv = [binary, f"/v:{target}"]
    if connection.user:
        argv.extend([f"/u:{connection.user}"])
    argv.extend(_extra_args(connection))
    return _spec(
        argv,
        connection,
        env=env,
        notes=("password is supplied out-of-band, never in argv",),
    )


def build_vnc(
    connection: Connection,
    *,
    binary: str = "vncviewer",
    env: Mapping[str, str] | None = None,
) -> CommandSpec:
    """Build a VNC viewer invocation using an explicit TCP port."""
    _require_type(connection, ConnectionType.VNC)
    host = _host(connection)
    port = _port(connection)

    target = f"{host}::{port}" if port is not None else host
    argv = [binary, target]
    argv.extend(_extra_args(connection))
    return _spec(argv, connection, env=env)


def build_custom(connection: Connection, *, env: Mapping[str, str] | None = None) -> CommandSpec:
    """Build an explicit argv for a ``command`` connection; never uses a shell.

    The argv lives in ``options.extra_args``. If that list is empty, a single
    ``host`` value is used as the executable, which keeps simple legacy
    command entries working without splitting a string.
    """
    _require_type(connection, ConnectionType.COMMAND)
    argv = _extra_args(connection)
    if not argv:
        argv = [_host(connection)]
    return _spec(argv, connection, env=env, notes=("custom argv runs without a shell",))


def build(
    connection: Connection,
    *,
    settings: Settings | None = None,
    jump: str | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
) -> CommandSpec:
    """Dispatch to the builder for *connection.type*."""
    if connection.type == ConnectionType.SSH:
        return build_ssh(connection, jump=jump, env=env, cwd=cwd)
    if connection.type == ConnectionType.LOCAL:
        return build_local(connection, settings=settings, env=env, cwd=cwd)
    if connection.type == ConnectionType.MOSH:
        return build_mosh(connection, env=env)
    if connection.type == ConnectionType.TELNET:
        return build_telnet(connection, env=env)
    if connection.type == ConnectionType.RDP:
        return build_rdp(connection, env=env)
    if connection.type == ConnectionType.VNC:
        return build_vnc(connection, env=env)
    if connection.type == ConnectionType.COMMAND:
        return build_custom(connection, env=env)
    raise CommandError(f"unsupported connection type {connection.type!r}", path="type", code="type")


__all__ = [
    "CommandError",
    "CommandSpec",
    "build",
    "build_custom",
    "build_local",
    "build_mosh",
    "build_rdp",
    "build_ssh",
    "build_telnet",
    "build_vnc",
]
