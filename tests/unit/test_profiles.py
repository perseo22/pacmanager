"""Tests for effective profile resolution (plan §5.4/§5.5, P1-07)."""

from __future__ import annotations

import uuid
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

from pac_manager.core.config import PACConfig
from pac_manager.core.errors import TreeError, ValidationError
from pac_manager.core.model import (
    AuthSettings,
    Cluster,
    Connection,
    ConnectionType,
    Group,
    GroupDefaults,
    Settings,
    TerminalOverrides,
    Variable,
)
from pac_manager.core.profiles import EffectiveProfile, VariableSource, resolve
from pac_manager.core.tree import Tree


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


G1 = uid(1)
G2 = uid(2)
G3 = uid(3)
G4 = uid(4)
C1 = uid(10)
C2 = uid(11)
CL1 = uid(20)


def group(
    id_: str,
    name: str,
    *,
    parent: str | None = None,
    variables: list[Variable] | None = None,
    defaults: GroupDefaults | None = None,
) -> Group:
    return Group(
        id=id_,
        name=name,
        parent=parent,
        variables=variables or [],
        defaults=defaults or GroupDefaults(),
    )


def conn(
    id_: str = C1,
    name: str = "web-01",
    *,
    parent: str | None = G3,
    variables: list[Variable] | None = None,
    user: str | None = None,
    port: int | None = None,
    terminal: TerminalOverrides | None = None,
    **overrides: Any,
) -> Connection:
    return Connection(
        id=id_,
        name=name,
        parent=parent,
        variables=variables or [],
        user=user,
        port=port,
        terminal=terminal or TerminalOverrides(),
        **overrides,
    )


def config(
    *,
    entities: list[Any] | None = None,
    settings: Settings | None = None,
    global_variables: list[Variable] | None = None,
    clusters: list[Cluster] | None = None,
) -> PACConfig:
    return PACConfig(
        settings=settings or Settings(),
        global_variables=global_variables or [],
        clusters=clusters or [],
        tree=Tree(entities or []),
    )


def three_groups(**connection: Any) -> PACConfig:
    return config(
        entities=[
            group(G1, "Root"),
            group(G2, "Middle", parent=G1),
            group(G3, "Leaf", parent=G2),
            conn(**connection),
        ]
    )


# -- basic shape -----------------------------------------------------------


def test_resolves_connection_identity() -> None:
    profile = resolve(three_groups(), C1)

    assert isinstance(profile, EffectiveProfile)
    assert profile.connection_id == C1
    assert profile.name == "web-01"
    assert profile.type == ConnectionType.SSH
    assert profile.group_path == (G1, G2, G3)
    assert profile.group_names == ("Root", "Middle", "Leaf")
    assert profile.cluster_id is None
    assert profile.cluster_name is None
    assert profile.broadcast is False


def test_connection_fields_are_copied_not_aliased() -> None:
    entity = conn(auth=AuthSettings(method="key"))
    store = three_groups()
    store.tree.entities[C1] = entity
    profile = resolve(store, C1)

    entity.auth.method = "password"
    assert profile.auth.method.value == "key"


def test_profile_is_frozen() -> None:
    profile = resolve(three_groups(), C1)
    with pytest.raises(FrozenInstanceError):
        profile.name = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        profile.variables["X"] = "changed"  # type: ignore[index]


def test_secret_variable_names() -> None:
    profile = resolve(
        config(
            entities=[
                conn(
                    parent=None,
                    variables=[Variable("A", "1", secret=True), Variable("B", "2")],
                )
            ],
        ),
        C1,
    )
    assert profile.secret_variable_names == ("A",)


# -- group defaults --------------------------------------------------------


def test_three_level_group_defaults_are_deepest_first_and_connection_wins() -> None:
    store = config(
        entities=[
            group(G1, "Root", defaults=GroupDefaults(user="root-user", port=22)),
            group(G2, "Middle", parent=G1, defaults=GroupDefaults(user="mid-user")),
            group(G3, "Leaf", parent=G2, defaults=GroupDefaults(port=2222)),
            conn(user="conn-user"),
        ]
    )
    profile = resolve(store, C1)

    assert profile.user == "conn-user"
    assert profile.port == 2222


def test_connection_port_overrides_every_group() -> None:
    store = config(
        entities=[
            group(G1, "Root", defaults=GroupDefaults(port=22)),
            conn(parent=G1, port=2200),
        ]
    )
    assert resolve(store, C1).port == 2200


def test_group_defaults_apply_when_the_connection_has_none() -> None:
    store = config(
        entities=[
            group(G1, "Root", defaults=GroupDefaults(user="root-user", port=22)),
            group(G2, "Middle", parent=G1, defaults=GroupDefaults(user="mid-user")),
            group(G3, "Leaf", parent=G2),
            conn(),
        ]
    )
    profile = resolve(store, C1)
    assert (profile.user, profile.port) == ("mid-user", 22)


def test_missing_group_defaults_leave_fields_empty() -> None:
    profile = resolve(three_groups(), C1)
    assert profile.user is None
    assert profile.port is None


# -- variable precedence ---------------------------------------------------


def full_variable_config(connection_variables: list[Variable]) -> PACConfig:
    return config(
        entities=[
            group(G1, "Root", variables=[Variable("X", "root")]),
            group(G2, "Middle", parent=G1, variables=[Variable("X", "middle")]),
            group(G3, "Leaf", parent=G2, variables=[Variable("X", "leaf")]),
            conn(variables=connection_variables),
        ],
        global_variables=[Variable("X", "global")],
        clusters=[Cluster(id=CL1, name="Web tier", variables=[Variable("X", "cluster")])],
    )


@pytest.mark.parametrize(
    ("connection_variables", "expected", "source"),
    [
        ([Variable("X", "connection")], "connection", "connection"),
        ([], "leaf", "group"),
    ],
)
def test_variable_precedence_connection_then_groups(
    connection_variables: list[Variable], expected: str, source: str
) -> None:
    profile = resolve(full_variable_config(connection_variables), C1)
    assert profile.variables["X"] == expected
    assert profile.variable_sources[0].source == source


def test_nearest_group_wins_over_outer_groups() -> None:
    store = config(
        entities=[
            group(G1, "Root", variables=[Variable("X", "root")]),
            group(G2, "Middle", parent=G1, variables=[Variable("X", "middle")]),
            group(G3, "Leaf", parent=G2),
            conn(),
        ],
        global_variables=[Variable("X", "global")],
    )
    profile = resolve(store, C1)
    assert profile.variables["X"] == "middle"
    source = profile.variable_sources[0]
    assert (source.source, source.source_id, source.source_name) == ("group", G2, "Middle")


def test_cluster_overrides_global_but_not_groups() -> None:
    store = config(
        entities=[
            group(G1, "Root", variables=[Variable("GROUPED", "group")]),
            conn(parent=G1),
        ],
        global_variables=[Variable("GLOBAL_ONLY", "global"), Variable("BOTH", "global")],
        clusters=[
            Cluster(
                id=CL1,
                name="Web tier",
                variables=[Variable("BOTH", "cluster"), Variable("CLUSTER_ONLY", "cluster")],
            )
        ],
    )
    profile = resolve(store, C1, cluster_id=CL1)

    assert profile.variables["GROUPED"] == "group"
    assert profile.variables["GLOBAL_ONLY"] == "global"
    assert profile.variables["BOTH"] == "cluster"
    assert profile.variables["CLUSTER_ONLY"] == "cluster"
    assert profile.cluster_id == CL1
    assert profile.cluster_name == "Web tier"


def test_cluster_does_not_override_a_group_variable() -> None:
    store = config(
        entities=[group(G1, "Root", variables=[Variable("X", "group")]), conn(parent=G1)],
        clusters=[Cluster(id=CL1, name="Web tier", variables=[Variable("X", "cluster")])],
    )
    profile = resolve(store, C1, cluster_id=CL1)
    assert profile.variables["X"] == "group"


def test_global_variables_fill_in_last() -> None:
    store = config(
        entities=[conn(parent=None)],
        global_variables=[Variable("ONLY_GLOBAL", "yes")],
    )
    profile = resolve(store, C1)
    assert profile.variables["ONLY_GLOBAL"] == "yes"
    source = profile.variable_sources[0]
    assert (source.source, source.source_id, source.source_name) == ("global", None, None)


def test_variable_sources_record_every_unique_winner() -> None:
    store = config(
        entities=[
            group(
                G1, "Root", variables=[Variable("SHARED", "root"), Variable("SECRET", "s", True)]
            ),
            conn(
                parent=G1,
                variables=[Variable("SHARED", "connection"), Variable("ONLY", "one")],
            ),
        ],
    )
    profile = resolve(store, C1)

    assert profile.variables == {"SHARED": "connection", "ONLY": "one", "SECRET": "s"}
    assert [(item.name, item.value, item.source) for item in profile.variable_sources] == [
        ("SHARED", "connection", "connection"),
        ("ONLY", "one", "connection"),
        ("SECRET", "s", "group"),
    ]
    secret = next(item for item in profile.variable_sources if item.name == "SECRET")
    assert secret.secret is True
    assert (secret.source_id, secret.source_name) == (G1, "Root")


def test_first_definition_wins_within_one_scope() -> None:
    store = config(
        entities=[conn(parent=None, variables=[Variable("X", "first"), Variable("X", "second")])]
    )
    profile = resolve(store, C1)
    assert profile.variables["X"] == "first"
    assert len(profile.variable_sources) == 1


def test_variable_source_is_dataclass() -> None:
    source = VariableSource("X", "v", False, "global")
    assert (source.name, source.value, source.secret, source.source) == ("X", "v", False, "global")


# -- terminal inheritance --------------------------------------------------


def terminal_config(
    *,
    connection_terminal: TerminalOverrides | None = None,
    settings: Settings | None = None,
) -> PACConfig:
    return config(
        entities=[
            group(
                G1,
                "Root",
                defaults=GroupDefaults(
                    terminal=TerminalOverrides(font="Root Mono", theme="Root Theme")
                ),
            ),
            group(
                G2,
                "Middle",
                parent=G1,
                defaults=GroupDefaults(terminal=TerminalOverrides(scrollback=5000)),
            ),
            group(G3, "Leaf", parent=G2),
            conn(terminal=connection_terminal),
        ],
        settings=settings,
    )


def test_terminal_values_inherit_per_field_from_the_nearest_group() -> None:
    profile = resolve(terminal_config(), C1)

    assert profile.terminal.font == "Root Mono"
    assert profile.terminal.theme == "Root Theme"
    assert profile.terminal.scrollback == 5000
    assert profile.terminal_sources == {
        "font": G1,
        "theme": G1,
        "scrollback": G2,
    }


def test_connection_terminal_ignored_when_inherit_is_true() -> None:
    profile = resolve(
        terminal_config(connection_terminal=TerminalOverrides(font="Connection Mono")),
        C1,
    )
    assert profile.terminal.font == "Root Mono"
    assert profile.terminal_sources["font"] == G1


def test_connection_terminal_applies_and_resets_when_inherit_is_false() -> None:
    profile = resolve(
        terminal_config(
            connection_terminal=TerminalOverrides(
                inherit=False, font="Connection Mono", theme=None, scrollback=None
            )
        ),
        C1,
    )

    assert profile.terminal.font == "Connection Mono"
    assert profile.terminal.theme == "System"
    assert profile.terminal.scrollback == 10000
    assert profile.terminal_sources == {
        "font": C1,
        "theme": "global",
        "scrollback": "global",
    }


def test_group_terminal_with_inherit_false_resets_outer_values() -> None:
    store = config(
        entities=[
            group(
                G1,
                "Root",
                defaults=GroupDefaults(terminal=TerminalOverrides(font="Root Mono")),
            ),
            group(
                G2,
                "Middle",
                parent=G1,
                defaults=GroupDefaults(
                    terminal=TerminalOverrides(inherit=False, theme="Middle Theme")
                ),
            ),
            conn(parent=G2),
        ]
    )
    profile = resolve(store, C1)

    assert profile.terminal.font == "Monospace 11"
    assert profile.terminal.theme == "Middle Theme"
    assert profile.terminal_sources == {
        "font": "global",
        "theme": G2,
        "scrollback": "global",
    }


def test_terminal_falls_back_to_global_without_group_overrides() -> None:
    store = config(entities=[conn(parent=None)], settings=Settings())
    profile = resolve(store, C1)

    assert profile.terminal.font == "Monospace 11"
    assert profile.terminal_sources == {
        "font": "global",
        "theme": "global",
        "scrollback": "global",
    }


def test_global_terminal_custom_values_survive_a_reset() -> None:
    settings = Settings()
    settings.terminal.font = "Global Mono"
    settings.terminal.scrollback = 1234
    store = config(
        entities=[
            group(
                G2,
                "Middle",
                defaults=GroupDefaults(terminal=TerminalOverrides(inherit=False, theme="T")),
            ),
            conn(parent=G2, terminal=TerminalOverrides(inherit=False)),
        ],
        settings=settings,
    )
    profile = resolve(store, C1)
    assert profile.terminal.font == "Global Mono"
    assert profile.terminal.scrollback == 1234
    assert profile.terminal.theme == "System"


# -- cluster defaults ------------------------------------------------------


def test_cluster_broadcast_uses_the_cluster_setting_only_when_opened_via_cluster() -> None:
    settings = Settings()
    settings.cluster.default_broadcast = True
    store = config(
        entities=[conn(parent=None)],
        settings=settings,
        clusters=[Cluster(id=CL1, name="Web tier")],
    )

    other = Cluster(id=uid(21), name="Other")
    store.clusters.insert(0, other)

    assert resolve(store, C1).broadcast is False
    assert resolve(store, C1, cluster_id=CL1).broadcast is True


def test_cluster_broadcast_defaults_to_false() -> None:
    store = config(entities=[conn(parent=None)], clusters=[Cluster(id=CL1, name="Web tier")])
    assert resolve(store, C1, cluster_id=CL1).broadcast is False


# -- errors ----------------------------------------------------------------


def test_missing_connection_raises_tree_error() -> None:
    with pytest.raises(TreeError) as caught:
        resolve(three_groups(), uid(999))
    assert caught.value.code == "not-found"


def test_group_id_is_not_a_connection() -> None:
    with pytest.raises(TreeError) as caught:
        resolve(three_groups(), G3)
    assert caught.value.code == "not-a-connection"


def test_missing_parent_raises_tree_error() -> None:
    store = three_groups()
    store.tree.entities[C1].parent = uid(999)
    with pytest.raises(TreeError) as caught:
        resolve(store, C1)
    assert caught.value.code == "not-found"


def test_non_group_parent_raises_tree_error() -> None:
    store = config(entities=[conn(C2, "other", parent=None), conn(C1, parent=None)])
    store.tree.entities[C1].parent = C2
    with pytest.raises(TreeError) as caught:
        resolve(store, C1)
    assert caught.value.code == "parent-kind"


def test_unknown_cluster_raises_validation_error() -> None:
    with pytest.raises(ValidationError) as caught:
        resolve(three_groups(), C1, cluster_id=uid(999))
    assert caught.value.path == "cluster_id"
    assert caught.value.code == "not-found"


# -- ad-hoc connections (local shell, quick connect) --------------------------


def test_resolve_ad_hoc_connection_without_tree_membership() -> None:
    """An ad-hoc connection (not in the tree) resolves against globals only."""
    cfg = config(
        entities=[group(G1, "Root"), conn(C1, parent=G1)],
        global_variables=[Variable("REGION", "eu-west")],
    )
    ad_hoc = Connection(id=uid(77), name="Local Shell", type=ConnectionType.LOCAL)

    profile = resolve(cfg, connection=ad_hoc)

    assert profile.connection_id == ad_hoc.id
    assert profile.name == "Local Shell"
    assert profile.type == ConnectionType.LOCAL
    # No group inheritance for ad-hoc connections.
    assert profile.group_path == ()
    assert profile.group_names == ()
    # Global variables still apply.
    assert profile.variables["REGION"] == "eu-west"


def test_resolve_ad_hoc_ignores_group_defaults() -> None:
    cfg = config(
        entities=[
            group(G1, "Root", defaults=GroupDefaults(user="root-user", port=2222)),
        ],
        settings=Settings(),
    )
    ad_hoc = Connection(id=uid(78), name="adhoc", parent=G1)  # parent id set but not resolvable

    profile = resolve(cfg, connection=ad_hoc)

    # Ad-hoc resolution does not walk the tree, even if a parent id is set.
    assert profile.group_path == ()
    assert profile.user is None
    assert profile.port is None


def test_resolve_requires_id_or_connection() -> None:
    with pytest.raises(ValidationError):
        resolve(config())
