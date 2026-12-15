"""Effective profile resolution (plan §5.4/§5.5, P1-07).

:func:`resolve` answers "what settings does this connection actually use?" and
returns one frozen :class:`EffectiveProfile`.

Resolution order
----------------
1. Global ``settings`` defaults.
2. Ancestor group defaults, root first, so the deepest group wins.
3. The connection's own non-null fields.
4. Terminal overrides: the connection's terminal block applies when
   ``inherit`` is false (and resets to the global defaults); otherwise the
   ancestor chain supplies the nearest value for each field.
5. Variables: connection > nearest group > ... > root group > cluster >
   global. The winning definition is recorded with its source so the UI can
   show a "where did this come from?" tooltip.

Secrets are *not* resolved here; secret variable values are carried exactly as
stored and a later ``SecretResolver`` replaces them at connect time.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from pac_manager.core.errors import TreeError, ValidationError
from pac_manager.core.model import (
    AuthSettings,
    Cluster,
    CommandSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    Entity,
    ExpectSettings,
    Group,
    LoggingOverrides,
    ProxySettings,
    Settings,
    TerminalOverrides,
    TerminalSettings,
    Variable,
    WolSettings,
)

if TYPE_CHECKING:
    from pac_manager.core.config import PACConfig

_TERMINAL_FIELDS = ("font", "theme", "scrollback")
"""Per-field terminal values that participate in inheritance."""


@dataclass(frozen=True)
class VariableSource:
    """One effective variable and the node that supplied it."""

    name: str
    value: str
    secret: bool
    source: str
    """``connection``, ``group``, ``cluster``, or ``global``."""
    source_id: str | None = None
    """Entity/cluster id, or ``None`` for a global variable."""
    source_name: str | None = None
    """Human-readable owner name for tooltips."""


@dataclass(frozen=True)
class EffectiveProfile:
    """The fully resolved view of one connection."""

    connection_id: str
    name: str
    type: ConnectionType
    host: str | None
    port: int | None
    user: str | None
    group_path: tuple[str, ...]
    group_names: tuple[str, ...]
    cluster_id: str | None
    cluster_name: str | None
    broadcast: bool
    settings: Settings
    terminal: TerminalSettings
    terminal_sources: Mapping[str, str]
    variables: Mapping[str, str]
    variable_sources: tuple[VariableSource, ...]
    auth: AuthSettings
    expect: ExpectSettings
    commands: CommandSettings
    proxy: ProxySettings
    logging: LoggingOverrides
    wol: WolSettings
    options: ConnectionOptions

    @property
    def secret_variable_names(self) -> tuple[str, ...]:
        """Names of effective variables marked ``secret: true``."""
        return tuple(item.name for item in self.variable_sources if item.secret)


def _as_connection(entity: Entity) -> Connection:
    if isinstance(entity, Connection):
        return entity
    raise TreeError(
        f"entity {entity.id!r} is not a connection",
        path=entity.id,
        code="not-a-connection",
    )


def _ancestor_groups(config: PACConfig, connection_id: str) -> list[Group]:
    path = config.tree.ancestors(connection_id)
    groups: list[Group] = []
    for ancestor in path:
        if not isinstance(ancestor, Group):
            raise TreeError(
                f"entity {ancestor.id!r} is not a group",
                path=ancestor.id,
                code="parent-kind",
            )
        groups.append(ancestor)
    return groups


def _find_cluster(config: PACConfig, cluster_id: str | None) -> Cluster | None:
    if cluster_id is None:
        return None
    for cluster in config.clusters:
        if cluster.id == cluster_id:
            return cluster
    raise ValidationError("cluster_id", "not-found", f"unknown cluster {cluster_id!r}")


def _connection_values(
    connection: Connection, groups: Sequence[Group]
) -> tuple[str | None, int | None]:
    user: str | None = None
    port: int | None = None
    for group in groups:
        if group.defaults.user is not None:
            user = group.defaults.user
        if group.defaults.port is not None:
            port = group.defaults.port
    if connection.user is not None:
        user = connection.user
    if connection.port is not None:
        port = connection.port
    return user, port


def _apply_terminal(
    global_terminal: TerminalSettings,
    base: TerminalSettings,
    sources: dict[str, str],
    overrides: TerminalOverrides,
    source: str,
    *,
    reset: bool,
) -> TerminalSettings:
    if reset:
        base = copy.deepcopy(global_terminal)
        for name in _TERMINAL_FIELDS:
            sources[name] = "global"
    for name in _TERMINAL_FIELDS:
        value = getattr(overrides, name)
        if value is not None:
            setattr(base, name, value)
            sources[name] = source
    return base


def _resolve_terminal(
    settings: Settings,
    connection: Connection,
    groups: Sequence[Group],
) -> tuple[TerminalSettings, Mapping[str, str]]:
    terminal = copy.deepcopy(settings.terminal)
    sources: dict[str, str] = {name: "global" for name in _TERMINAL_FIELDS}

    for group in groups:
        overrides = group.defaults.terminal
        if overrides is None:
            continue
        terminal = _apply_terminal(
            settings.terminal,
            terminal,
            sources,
            overrides,
            group.id,
            reset=not overrides.inherit,
        )

    if not connection.terminal.inherit:
        terminal = _apply_terminal(
            settings.terminal,
            terminal,
            sources,
            connection.terminal,
            connection.id,
            reset=True,
        )

    return terminal, MappingProxyType(sources)


def _resolve_variables(
    config: PACConfig,
    connection: Connection,
    groups: Sequence[Group],
    cluster: Cluster | None,
) -> tuple[Mapping[str, str], tuple[VariableSource, ...]]:
    winners: dict[str, VariableSource] = {}

    def offer(
        variable: Variable,
        source: str,
        source_id: str | None,
        source_name: str | None,
    ) -> None:
        if variable.name in winners:
            return
        winners[variable.name] = VariableSource(
            name=variable.name,
            value=variable.value,
            secret=variable.secret,
            source=source,
            source_id=source_id,
            source_name=source_name,
        )

    for variable in connection.variables:
        offer(variable, "connection", connection.id, connection.name)
    for group in reversed(groups):
        for variable in group.variables:
            offer(variable, "group", group.id, group.name)
    if cluster is not None:
        for variable in cluster.variables:
            offer(variable, "cluster", cluster.id, cluster.name)
    for variable in config.global_variables:
        offer(variable, "global", None, None)

    values = MappingProxyType({name: item.value for name, item in winners.items()})
    return values, tuple(winners.values())


def resolve(
    config: PACConfig,
    connection_id: str | None = None,
    cluster_id: str | None = None,
    *,
    connection: Connection | None = None,
) -> EffectiveProfile:
    """Resolve the effective settings for a connection (plan §5.4).

    Provide either *connection_id* — resolved through the config tree with
    full group inheritance — or an ad-hoc *connection* object that is not
    part of the tree (local shell, quick connect). An ad-hoc connection has
    no group ancestors, so it resolves against the global settings only.
    """
    if connection is None:
        if connection_id is None:
            raise ValidationError(
                "connection_id", "required", "connection_id or connection is required"
            )
        connection = _as_connection(config.tree.get(connection_id))
        groups = _ancestor_groups(config, connection.id)
    else:
        groups = []
    cluster = _find_cluster(config, cluster_id)
    user, port = _connection_values(connection, groups)
    terminal, terminal_sources = _resolve_terminal(config.settings, connection, groups)
    variables, variable_sources = _resolve_variables(config, connection, groups, cluster)

    return EffectiveProfile(
        connection_id=connection.id,
        name=connection.name,
        type=connection.type,
        host=connection.host,
        port=port,
        user=user,
        group_path=tuple(group.id for group in groups),
        group_names=tuple(group.name for group in groups),
        cluster_id=cluster.id if cluster is not None else None,
        cluster_name=cluster.name if cluster is not None else None,
        broadcast=bool(cluster is not None and config.settings.cluster.default_broadcast),
        settings=copy.deepcopy(config.settings),
        terminal=terminal,
        terminal_sources=terminal_sources,
        variables=variables,
        variable_sources=variable_sources,
        auth=copy.deepcopy(connection.auth),
        expect=copy.deepcopy(connection.expect),
        commands=copy.deepcopy(connection.commands),
        proxy=copy.deepcopy(connection.proxy),
        logging=copy.deepcopy(connection.logging),
        wol=copy.deepcopy(connection.wol),
        options=copy.deepcopy(connection.options),
    )


__all__ = ["EffectiveProfile", "VariableSource", "resolve"]
