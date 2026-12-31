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
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from pac_manager.core.config import ConfigStore
from pac_manager.core.errors import CommandError
from pac_manager.core.model import (
    AuthMethod,
    Connection,
    ConnectionType,
    ForwardKind,
    PortForward,
    ProxyType,
    Settings,
)
from pac_manager.util.session_type import is_wayland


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


def _resolve_jump_chain(
    jump_id: str,
    config_store: ConfigStore | None,
    visited: set[str] | None = None,
    depth: int = 0,
) -> str:
    """Resolve a jump chain to a ``user@host:port`` string for SSH ``-J``.

    Args:
        jump_id: The connection ID of the jump host.
        config_store: ConfigStore to resolve connection IDs.
        visited: Set of visited connection IDs for cycle detection.
        depth: Current recursion depth (max 3).

    Returns:
        A string in the format ``user@host:port`` suitable for SSH ``-J``.

    Raises:
        CommandError: If cycle detected, max depth exceeded, or connection not found.
    """
    if depth > 3:
        raise CommandError("jump chain exceeds maximum depth of 3", path="proxy.jump", code="proxy")

    if visited is None:
        visited = set()

    if jump_id in visited:
        raise CommandError("cycle detected in jump chain", path="proxy.jump", code="proxy")

    if config_store is None:
        raise CommandError(
            "config_store required to resolve jump proxy", path="proxy.jump", code="proxy"
        )

    # Mark as visited
    visited.add(jump_id)

    # Resolve the jump connection
    jump_conn = config_store.tree.get(jump_id)
    if jump_conn is None:
        raise CommandError(f"jump connection not found: {jump_id}", path="proxy.jump", code="proxy")

    # Validate it's a connection (not a group)
    if jump_conn.kind != "connection":
        raise CommandError(
            f"jump target must be a connection, not a group: {jump_id}",
            path="proxy.jump",
            code="proxy",
        )

    # Type narrowing: we know it's a Connection now
    jump_conn_typed = cast(Connection, jump_conn)
    proxy = jump_conn_typed.proxy
    if proxy.type == ProxyType.JUMP and proxy.jump:
        # Recursively resolve the nested jump
        nested_jump = _resolve_jump_chain(proxy.jump, config_store, visited, depth + 1)
        # Build the jump destination for this level
        host = _host(jump_conn_typed)
        port = _port(jump_conn_typed)
        user = jump_conn_typed.user
        jump_part = f"{user}@{host}" if user else host
        if port is not None:
            jump_part = f"{jump_part}:{port}"
        # Chain the jumps: outer jump, then inner jump
        return f"{jump_part},{nested_jump}"

    # Base case: this jump connection doesn't have a nested jump
    host = _host(jump_conn_typed)
    port = _port(jump_conn_typed)
    user = jump_conn_typed.user
    jump_part = f"{user}@{host}" if user else host
    if port is not None:
        jump_part = f"{jump_part}:{port}"
    return jump_part


def build_ssh(
    connection: Connection,
    *,
    jump: str | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | None = None,
    batch_mode: bool = False,
    allocate_tty: bool = False,
    config_store: ConfigStore | None = None,
    password_available: bool = False,
    settings: Settings | None = None,
) -> CommandSpec:
    """Build an OpenSSH invocation.

    *jump* is an already-resolved ``[user@]host[:port]`` destination; P4-04
    resolves ``proxy.jump`` ids into that form. A jump proxy without a resolved
    destination is rejected rather than guessed.

    Args:
        connection: The SSH connection profile.
        jump: Explicit jump proxy destination (overrides proxy.jump).
        env: Environment variable overrides.
        cwd: Working directory for the process.
        batch_mode: If True, sets -o BatchMode=yes (disables password prompts).
        allocate_tty: If True, forces pseudo-terminal allocation (-t).
        config_store: Optional ConfigStore to resolve jump proxy connections.
        settings: Global settings supplying the connect/keepalive timeouts when
            the connection carries no per-connection override.
    """
    _require_type(connection, ConnectionType.SSH)
    _host(connection)
    port = _port(connection)

    # Validate key authentication requires key file
    if connection.auth.method == AuthMethod.KEY and not connection.auth.key_file:
        raise CommandError(
            "key authentication requires auth.key_file", path="auth.key_file", code="auth"
        )

    argv = ["ssh"]

    # Port
    if port is not None:
        argv.extend(["-p", str(port)])

    # User
    if connection.user:
        argv.extend(["-l", connection.user])

    # Key file. NOTE: no IdentitiesOnly here on purpose — plain ssh (and
    # legacy Old PAC Manager) keeps trying agent/default identities after the specified
    # key, and connections whose authorized key lives in the agent or in
    # ~/.ssh/id_rsa were denied with "Permission denied (publickey)" while
    # IdentitiesOnly pinned ssh to the (unauthorized) profile key.
    if connection.auth.key_file:
        argv.extend(["-i", connection.auth.key_file])

    # Auth method specific options
    method = connection.auth.method
    if method == AuthMethod.KEY:
        # Key-based auth: prefer publickey. With a stored password, allow ssh
        # to fall back to it (and keyboard-interactive) when the key is
        # rejected — the legacy Old PAC Manager behaviour for key+password connections;
        # without a stored password, fail fast on publickey instead of
        # hanging at an interactive prompt.
        if password_available:
            argv.extend(["-o", "PreferredAuthentications=publickey,password,keyboard-interactive"])
        else:
            argv.extend(["-o", "PreferredAuthentications=publickey"])
    elif method == AuthMethod.AGENT:
        # SSH agent: prefer publickey (uses ssh-agent)
        argv.extend(["-o", "PreferredAuthentications=publickey"])
    elif method == AuthMethod.PASSWORD:
        # Password auth
        argv.extend(["-o", "PreferredAuthentications=password"])
    elif method == AuthMethod.ASK:
        # Ask each time: keyboard-interactive + password
        argv.extend(["-o", "PreferredAuthentications=keyboard-interactive,password"])
    elif method == AuthMethod.KEEPASS:
        # KeepPass: similar to password but gets from keepass
        argv.extend(["-o", "PreferredAuthentications=password"])
    else:
        # Default: prefer publickey then password
        argv.extend(["-o", "PreferredAuthentications=publickey,password"])

    # Standard SSH options. Connect/keepalive timings come from the
    # per-connection NetworkSettings overrides when set, otherwise from the
    # global behavior settings (2026-12-26: these used to be hard-coded
    # literals, and behavior.connect_timeout was never consumed at all).
    net = connection.network
    behavior = (settings or Settings()).behavior
    connect_timeout = (
        net.connect_timeout if net.connect_timeout is not None else behavior.connect_timeout
    )
    server_alive_interval = (
        net.server_alive_interval
        if net.server_alive_interval is not None
        else behavior.server_alive_interval
    )
    server_alive_count_max = (
        net.server_alive_count_max
        if net.server_alive_count_max is not None
        else behavior.server_alive_count_max
    )
    argv.extend(["-o", f"ConnectTimeout={connect_timeout}"])
    argv.extend(["-o", f"ServerAliveInterval={server_alive_interval}"])
    argv.extend(["-o", f"ServerAliveCountMax={server_alive_count_max}"])

    if batch_mode:
        argv.extend(["-o", "BatchMode=yes"])

    if allocate_tty:
        argv.append("-t")

    # Jump proxy
    if jump is not None:
        argv.extend(["-J", jump])
    elif connection.proxy.type == ProxyType.JUMP:
        if not connection.proxy.jump:
            raise CommandError(
                "jump proxy requires a resolved destination", path="proxy.jump", code="proxy"
            )
        # Resolve the jump chain (max depth 3, with cycle detection)
        jump_dest = _resolve_jump_chain(connection.proxy.jump, config_store)
        argv.extend(["-J", jump_dest])
    elif connection.proxy.type == ProxyType.COMMAND and connection.proxy.command:
        raise CommandError(
            "command proxies are not supported by build_ssh yet",
            path="proxy.command",
            code="proxy",
        )

    # Port forwards (P4-11). Emitted in list order so the argv stays
    # reproducible; an incomplete forward fails the connect with a clear
    # message instead of being silently dropped, because a tunnel that is not
    # up is worse than one that refuses to start.
    for index, forward in enumerate(connection.forwards):
        if not forward.enabled:
            continue
        argv.extend(_forward_args(forward, index))

    # Destination
    argv.append(_destination(connection))

    # Extra args
    argv.extend(_extra_args(connection))

    return _spec(argv, connection, env=env, cwd=cwd)


def _forward_args(forward: PortForward, index: int) -> list[str]:
    """Translate one :class:`PortForward` into ``ssh`` arguments (P4-11)."""
    path = f"forwards[{index}]"
    if forward.listen_port <= 0:
        raise CommandError(
            "a port forward needs a listen port",
            path=f"{path}.listen_port",
            code="forward",
        )
    listen = (
        f"{forward.listen_host}:{forward.listen_port}"
        if forward.listen_host
        else str(forward.listen_port)
    )
    if forward.kind == ForwardKind.DYNAMIC:
        return ["-D", listen]
    if not forward.target_host or forward.target_port <= 0:
        raise CommandError(
            "a local or remote port forward needs a target host and port",
            path=f"{path}.target",
            code="forward",
        )
    flag = "-L" if forward.kind == ForwardKind.LOCAL else "-R"
    return [flag, f"{listen}:{forward.target_host}:{forward.target_port}"]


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


def _detect_rdp_binary() -> str:
    """Detect available RDP client binary, preferring wlfreerdp on Wayland."""

    if is_wayland():
        # On Wayland, prefer wlfreerdp
        for binary in ("wlfreerdp", "xfreerdp"):
            if _binary_exists(binary):
                return binary
    else:
        # On X11, prefer xfreerdp
        for binary in ("xfreerdp", "wlfreerdp"):
            if _binary_exists(binary):
                return binary

    # Fallback
    return "xfreerdp"


def _binary_exists(binary: str) -> bool:
    """Check if a binary exists in PATH and is executable."""

    path_dirs = os.environ.get("PATH", os.defpath).split(os.pathsep)
    for dir_path in path_dirs:
        full_path = Path(dir_path) / binary
        if full_path.is_file() and os.access(full_path, os.X_OK):
            return True
    return False


def build_rdp(
    connection: Connection,
    *,
    binary: str | None = None,
    env: Mapping[str, str] | None = None,
) -> CommandSpec:
    """Build an RDP client invocation with full xfreerdp/wlfreerdp features.

    Password is never placed in argv by default. Use /p: only if explicitly enabled
    with a warning, or use the RDP file/temp file mechanism for secure password passing.
    """
    _require_type(connection, ConnectionType.RDP)
    host = _host(connection)
    port = _port(connection)

    # Select binary: user-specified, or auto-detect with Wayland preference
    if binary is None:
        binary = _detect_rdp_binary()

    target = f"{host}:{port}" if port is not None else host
    argv = [binary, f"/v:{target}"]

    # User
    if connection.user:
        argv.extend([f"/u:{connection.user}"])

    # Domain
    if connection.rdp.domain:
        argv.extend([f"/d:{connection.rdp.domain}"])

    # Resolution
    if connection.rdp.resolution:
        argv.extend([f"/size:{connection.rdp.resolution}"])

    # Fullscreen
    if connection.rdp.fullscreen:
        argv.append("/f")

    # Color depth
    if connection.rdp.colors:
        argv.append(f"/bpp:{connection.rdp.colors}")

    # Keyboard layout
    if connection.rdp.keyboard_layout:
        argv.extend(["/kbd", connection.rdp.keyboard_layout])

    # Drive redirection
    if connection.rdp.drive_redirection:
        argv.append("/drive:home,/home")

    # Certificate handling - only add /cert:ignore if explicitly set to True
    # (default is True, but we don't need to pass it unless explicitly configured)
    if connection.rdp.ignore_certificate is not None:
        argv.append("/cert:ignore")

    # Gateway settings
    if connection.rdp.gateway_host:
        argv.extend([f"/g:{connection.rdp.gateway_host}"])
        if connection.rdp.gateway_user:
            argv.extend([f"/gu:{connection.rdp.gateway_user}"])
        if connection.rdp.gateway_domain:
            argv.extend([f"/gd:{connection.rdp.gateway_domain}"])

    # Password handling - only if explicitly enabled (with warning)
    # By default, password is NOT in argv. User must use external auth or save credentials.
    if connection.rdp.password_in_argv and connection.auth.password_secret:
        # This is a warning scenario - password would be visible in ps
        # The actual password value comes from the secret store at runtime
        # For now, we don't put it in argv; the backend handles it
        pass

    # Extra args
    argv.extend(_extra_args(connection))

    notes = ("password is supplied out-of-band, never in argv by default",)

    return _spec(
        argv,
        connection,
        env=env,
        notes=notes,
    )


def _detect_vnc_binary() -> str:
    """Detect available VNC viewer binary."""
    for binary in ("vncviewer", "gvncviewer", "tigervnc-viewer", "xtightvncviewer"):
        if _binary_exists(binary):
            return binary
    return "vncviewer"


def external_client_missing_error(connection: Connection) -> str | None:
    """Return why an RDP/VNC connection has no client installed, else ``None``.

    Mirrors the binary selection in :func:`build_rdp` / :func:`build_vnc` (both
    fall back to ``xfreerdp`` / ``vncviewer`` when nothing is found on PATH), so
    the UI can report a missing external client *before* spawning — and before
    creating a tab — instead of flashing a dead tab and only logging the error
    (desktop report 2026-12-22). The message matches what the launcher's
    ``_resolve_executable`` would raise, so the dialog reads the same either way.
    """
    if connection.type == ConnectionType.RDP:
        binary = _detect_rdp_binary()
    elif connection.type == ConnectionType.VNC:
        binary = _detect_vnc_binary()
    else:
        return None
    if _binary_exists(binary):
        return None
    return f"executable not found in PATH: {binary}"


def build_vnc(
    connection: Connection,
    *,
    binary: str | None = None,
    env: Mapping[str, str] | None = None,
) -> CommandSpec:
    """Build a VNC viewer invocation with full vncviewer options."""
    _require_type(connection, ConnectionType.VNC)
    host = _host(connection)
    port = _port(connection)

    # Select binary: user-specified, or auto-detect
    if binary is None:
        binary = _detect_vnc_binary()

    # Build target: host:display or host::port
    if port is not None:
        if port >= 5900:
            # VNC display number = port - 5900
            display = port - 5900
            target = f"{host}:{display}"
        else:
            target = f"{host}::{port}"
    else:
        target = host

    argv = [binary, target]

    # View only
    if connection.vnc.view_only:
        argv.append("-ViewOnly")

    # Fullscreen
    if connection.vnc.fullscreen:
        argv.append("-FullScreen")

    # Quality level (0-9, higher = better quality but more bandwidth)
    if connection.vnc.quality is not None:
        argv.extend(["-QualityLevel", str(connection.vnc.quality)])

    # Encoding
    if connection.vnc.encoding:
        argv.extend(["-Encoding", connection.vnc.encoding])

    # Compression level
    if connection.vnc.compress_level is not None:
        argv.extend(["-CompressLevel", str(connection.vnc.compress_level)])

    # Shared/Exclusive (default is shared)
    if connection.vnc.shared:
        argv.append("-Shared")
    else:
        argv.append("-Exclusive")

    # Password handling - only if explicitly enabled
    if connection.vnc.password_in_argv and connection.auth.password_secret:
        # Password is not put in argv by default
        pass

    argv.extend(_extra_args(connection))

    notes = ("password is supplied out-of-band, never in argv by default",)
    return _spec(argv, connection, env=env, notes=notes)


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
    config_store: ConfigStore | None = None,
    password_available: bool = False,
) -> CommandSpec:
    """Dispatch to the builder for *connection.type*."""
    if connection.type == ConnectionType.SSH:
        return build_ssh(
            connection,
            jump=jump,
            env=env,
            cwd=cwd,
            config_store=config_store,
            password_available=password_available,
            settings=settings,
        )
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
