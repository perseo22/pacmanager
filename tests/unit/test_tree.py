"""Tests for tree invariants and mutations (plan P1-03)."""

from __future__ import annotations

import contextlib
import random
import uuid
from typing import Any

import pytest

from pac_manager.core.errors import TreeError
from pac_manager.core.model import Connection, Group, Variable
from pac_manager.core.tree import DeleteReport, Tree


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


G1 = uid(1)
G2 = uid(2)
G3 = uid(3)
C1 = uid(11)
C2 = uid(12)
C3 = uid(13)


def group(
    id_: str,
    name: str,
    *,
    parent: str | None = None,
    position: int = 0,
    **overrides: Any,
) -> Group:
    values: dict[str, Any] = {
        "id": id_,
        "name": name,
        "parent": parent,
        "position": position,
    }
    values.update(overrides)
    return Group(**values)


def conn(
    id_: str,
    name: str,
    *,
    parent: str | None = None,
    position: int = 0,
    **overrides: Any,
) -> Connection:
    values: dict[str, Any] = {
        "id": id_,
        "name": name,
        "parent": parent,
        "position": position,
        "host": f"{name}.example.com",
        "user": "deploy",
    }
    values.update(overrides)
    return Connection(**values)


def sample_tree() -> Tree:
    """Production(G1) > [alpha(C1), Web(G2) > beta(C2)], plus root C3, Zeta(G3)."""
    return Tree(
        [
            group(G1, "Production", position=0),
            conn(C3, "root-conn", position=1),
            conn(C1, "alpha", parent=G1, position=0),
            group(G2, "Web", parent=G1, position=1),
            conn(C2, "beta", parent=G2, position=0),
            group(G3, "Zeta", position=2),
        ]
    )


# ---------------------------------------------------------------------------
# Basic access
# ---------------------------------------------------------------------------


def test_length_containment_and_iteration() -> None:
    tree = sample_tree()
    assert len(tree) == 6
    assert G1 in tree
    assert "missing" not in tree
    assert {entity.id for entity in tree} == {G1, G2, G3, C1, C2, C3}


def test_get_returns_entities_and_rejects_missing() -> None:
    tree = sample_tree()
    assert tree.get(C2).name == "beta"
    with pytest.raises(TreeError) as caught:
        tree.get("missing")
    assert caught.value.code == "not-found"
    assert caught.value.path == "missing"


def test_children_are_groups_first_then_position_then_name() -> None:
    tree = sample_tree()
    assert [item.id for item in tree.children(None)] == [G1, G3, C3]
    assert [item.id for item in tree.children(G1)] == [G2, C1]
    assert [item.id for item in tree.children(G2)] == [C2]
    assert tree.children(C1) == []

    tree.get(C3).position = 0
    tree.get(G1).position = 0
    tree.get(G3).position = 0
    assert [item.id for item in tree.children(None)] == [G1, G3, C3]


def test_groups_precede_connections_without_disturbing_either_order() -> None:
    """The kind partition is stable: position/name order survives inside each kind."""
    tree = Tree(
        [
            conn(uid(21), "zeta-connection", position=0),
            group(uid(22), "beta-group", position=1),
            conn(uid(23), "alpha-connection", position=2),
            group(uid(24), "alpha-group", position=3),
        ]
    )

    assert [item.name for item in tree.children(None)] == [
        "beta-group",
        "alpha-group",
        "zeta-connection",
        "alpha-connection",
    ]


def test_children_of_missing_parent_raises() -> None:
    with pytest.raises(TreeError) as caught:
        sample_tree().children("missing")
    assert caught.value.code == "not-found"


def test_flatten_is_depth_first_and_can_skip_groups() -> None:
    tree = sample_tree()
    assert [item.id for item in tree.flatten()] == [G1, G2, C2, C1, G3, C3]
    assert [item.id for item in tree.flatten(include_groups=False)] == [C2, C1, C3]
    assert [item.id for item in tree.flatten(G1)] == [G2, C2, C1]
    assert tree.flatten(C1) == []


def test_flatten_of_missing_parent_raises() -> None:
    with pytest.raises(TreeError):
        sample_tree().flatten("missing")


def test_path_and_ancestors_are_root_first() -> None:
    tree = sample_tree()
    assert [item.id for item in tree.path(C2)] == [G1, G2, C2]
    assert [item.id for item in tree.ancestors(C2)] == [G1, G2]
    assert [item.id for item in tree.path(G1)] == [G1]
    assert tree.ancestors(G1) == []
    with pytest.raises(TreeError):
        tree.path("missing")


def test_is_descendant() -> None:
    tree = sample_tree()
    assert tree.is_descendant(C2, G1) is True
    assert tree.is_descendant(C2, G2) is True
    assert tree.is_descendant(G2, G1) is True
    assert tree.is_descendant(G1, G2) is False
    assert tree.is_descendant(C1, G3) is False


# ---------------------------------------------------------------------------
# add and move
# ---------------------------------------------------------------------------


def test_add_appends_and_compacts_positions() -> None:
    tree = sample_tree()
    new = conn(uid(52), "new", parent=G1, position=99)
    tree.add(new, position=1)
    assert [item.id for item in tree.children(G1)] == [G2, uid(52), C1]
    assert [item.position for item in tree.children(G1)] == [0, 1, 2]


def test_add_at_end_and_root() -> None:
    tree = sample_tree()
    new = group(uid(53), "new-group", parent=None)
    tree.add(new)
    assert [item.id for item in tree.children(None)] == [G1, G3, uid(53), C3]


def test_add_rejects_duplicate_and_bad_parent() -> None:
    tree = sample_tree()
    with pytest.raises(TreeError) as caught:
        tree.add(conn(C1, "duplicate", parent=None))
    assert caught.value.code == "duplicate"

    with pytest.raises(TreeError) as caught:
        tree.add(conn(uid(99), "orphan", parent=uid(999)))
    assert caught.value.code == "not-found"

    with pytest.raises(TreeError) as caught:
        tree.add(conn(uid(99), "bad", parent=C1))
    assert caught.value.code == "parent-kind"


def test_move_between_parents_updates_both_sides() -> None:
    tree = sample_tree()
    tree.move(C1, G2, 0)
    assert tree.get(C1).parent == G2
    assert [item.id for item in tree.children(G1)] == [G2]
    assert [item.id for item in tree.children(G2)] == [C1, C2]
    assert [item.position for item in tree.children(G2)] == [0, 1]


def test_move_to_root_and_back() -> None:
    tree = sample_tree()
    tree.move(G2, None, 0)
    assert tree.get(G2).parent is None
    assert [item.id for item in tree.children(None)] == [G2, G1, G3, C3]
    assert [item.id for item in tree.children(G2)] == [C2]

    tree.move(G2, G1, 1)
    assert tree.get(G2).parent == G1
    assert [item.id for item in tree.children(G1)] == [G2, C1]


def test_move_clamps_position_and_rejects_bad_targets() -> None:
    tree = sample_tree()
    tree.move(C1, G1, -5)
    assert [item.id for item in tree.children(G1)] == [G2, C1]
    tree.move(C1, G1, 99)
    assert [item.id for item in tree.children(G1)] == [G2, C1]

    with pytest.raises(TreeError) as caught:
        tree.move(C2, C1)
    assert caught.value.code == "parent-kind"

    with pytest.raises(TreeError) as caught:
        tree.move(C1, "missing")
    assert caught.value.code == "not-found"

    with pytest.raises(TreeError):
        tree.move("missing", None)


def test_move_rejects_cycles_and_self_parent() -> None:
    tree = sample_tree()
    with pytest.raises(TreeError) as caught:
        tree.move(G1, G2)
    assert caught.value.code == "cycle"

    with pytest.raises(TreeError) as caught:
        tree.move(G1, G1)
    assert caught.value.code == "cycle"

    with pytest.raises(TreeError) as caught:
        tree.move(G2, G2)
    assert caught.value.code == "cycle"


def test_move_within_same_parent_reorders() -> None:
    tree = sample_tree()
    tree.move(C1, G1, 1)
    assert [item.id for item in tree.children(G1)] == [G2, C1]
    assert [item.position for item in tree.children(G1)] == [0, 1]


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


def test_delete_connection_compacts_siblings() -> None:
    tree = sample_tree()
    report = tree.delete(C1)
    assert report == DeleteReport(deleted=(C1,))
    assert C1 not in tree
    assert [item.id for item in tree.children(G1)] == [G2]
    assert tree.get(G2).position == 0


def test_delete_group_non_recursive_reparents_children_in_order() -> None:
    tree = sample_tree()
    report = tree.delete(G1)
    assert report == DeleteReport(deleted=(G1,), reparented=(G2, C1))
    assert G1 not in tree
    assert tree.get(C1).parent is None
    assert tree.get(G2).parent is None
    assert [item.id for item in tree.children(None)] == [G2, G3, C1, C3]
    assert [item.position for item in tree.children(None)] == [0, 1, 2, 3]
    # Subtrees move intact.
    assert tree.get(C2).parent == G2


def test_delete_nested_group_non_recursive() -> None:
    tree = sample_tree()
    report = tree.delete(G2)
    assert report == DeleteReport(deleted=(G2,), reparented=(C2,))
    assert tree.get(C2).parent == G1
    assert [item.id for item in tree.children(G1)] == [C2, C1]


def test_delete_group_recursive_removes_the_whole_subtree() -> None:
    tree = sample_tree()
    report = tree.delete(G1, recursive=True)
    assert report.deleted == (G1, G2, C2, C1)
    assert report.reparented == ()
    assert set(tree.entities) == {C3, G3}
    assert tree.get(G3).position == 0
    assert tree.get(C3).position == 1


def test_delete_empty_group_and_missing() -> None:
    tree = sample_tree()
    report = tree.delete(G3)
    assert report == DeleteReport(deleted=(G3,))
    assert G3 not in tree

    with pytest.raises(TreeError) as caught:
        tree.delete("missing")
    assert caught.value.code == "not-found"


# ---------------------------------------------------------------------------
# duplicate
# ---------------------------------------------------------------------------


def test_duplicate_connection_copies_metadata_and_blanks_secrets_by_default() -> None:
    tree = Tree(
        [
            group(G1, "Production"),
            conn(
                C1,
                "alpha",
                parent=G1,
                variables=[
                    Variable("SECRET", "s3", secret=True),
                    Variable("PUBLIC", "p"),
                ],
            ),
            conn(C3, "other", parent=G1, position=1),
        ]
    )
    new_id = tree.duplicate(C1)

    clone = tree.get(new_id)
    assert isinstance(clone, Connection)
    assert clone.id != C1
    assert clone.name == "alpha (copy)"
    assert clone.parent == G1
    assert [item.id for item in tree.children(G1)] == [C1, new_id, C3]
    assert clone.host == tree.get(C1).host
    assert [variable.value for variable in clone.variables] == ["", "p"]
    assert [variable.value for variable in tree.get(C1).variables] == ["s3", "p"]


def test_duplicate_connection_can_copy_secrets_and_override_name() -> None:
    tree = Tree(
        [
            group(G1, "Production"),
            conn(C1, "alpha", parent=G1, variables=[Variable("SECRET", "s3", secret=True)]),
        ]
    )
    new_id = tree.duplicate(C1, copy_secrets=True, name="alpha copy")
    clone = tree.get(new_id)
    assert clone.name == "alpha copy"
    assert clone.variables[0].value == "s3"


def test_duplicate_group_copies_the_subtree_with_new_ids() -> None:
    tree = sample_tree()
    original_ids = set(tree.entities)
    new_g1 = tree.duplicate(G1)

    clone = tree.get(new_g1)
    assert isinstance(clone, Group)
    assert clone.name == "Production (copy)"
    assert clone.parent is None
    assert [item.id for item in tree.children(None)] == [G1, new_g1, G3, C3]

    clone_children = tree.children(new_g1)
    assert [item.name for item in clone_children] == ["Web (copy)", "alpha (copy)"]
    assert clone_children[0].id not in original_ids
    clone_grandchildren = tree.children(clone_children[0].id)
    assert [item.name for item in clone_grandchildren] == ["beta (copy)"]
    assert clone_grandchildren[0].id not in original_ids

    # The original subtree is untouched.
    assert [item.name for item in tree.children(G1)] == ["Web", "alpha"]
    assert [item.name for item in tree.children(G2)] == ["beta"]


def test_duplicate_group_blanks_secret_variables_recursively() -> None:
    tree = Tree(
        [
            group(G1, "Production", variables=[Variable("TOKEN", "t0p", secret=True)]),
            conn(
                C1,
                "alpha",
                parent=G1,
                variables=[Variable("PASS", "pw", secret=True)],
            ),
        ]
    )
    new_g1 = tree.duplicate(G1)
    assert tree.get(new_g1).variables[0].value == ""
    child = tree.children(new_g1)[0]
    assert child.variables[0].value == ""
    assert tree.get(G1).variables[0].value == "t0p"
    assert tree.get(C1).variables[0].value == "pw"


def test_duplicate_missing_entity() -> None:
    with pytest.raises(TreeError):
        sample_tree().duplicate("missing")


# ---------------------------------------------------------------------------
# sort, normalize, find
# ---------------------------------------------------------------------------


def test_sort_is_alphabetical_within_the_groups_first_display_order() -> None:
    tree = Tree(
        [
            group(G1, "zeta", position=0),
            conn(C1, "Alpha", position=1),
            group(G2, "beta", position=2),
        ]
    )
    tree.sort()
    assert [item.name for item in tree.children(None)] == ["beta", "zeta", "Alpha"]
    assert [item.position for item in tree.children(None)] == [1, 2, 0]

    tree.sort(groups_first=True)
    assert [item.name for item in tree.children(None)] == ["beta", "zeta", "Alpha"]


def test_sort_is_recursive_and_can_be_limited() -> None:
    tree = Tree(
        [
            group(G1, "group", position=0),
            conn(C1, "z", parent=G1, position=0),
            conn(C2, "a", parent=G1, position=1),
        ]
    )
    tree.sort(G1, recursive=False)
    assert [item.name for item in tree.children(G1)] == ["a", "z"]

    tree = Tree(
        [
            group(G1, "group", position=0),
            conn(C1, "z", parent=G1, position=0),
            conn(C2, "a", parent=G1, position=1),
        ]
    )
    tree.sort()
    assert [item.name for item in tree.children(G1)] == ["a", "z"]


def test_sort_missing_parent() -> None:
    with pytest.raises(TreeError):
        sample_tree().sort("missing")


def test_normalize_positions_compacts_and_preserves_order() -> None:
    tree = sample_tree()
    tree.get(C3).position = 10
    tree.get(G1).position = 5
    tree.get(G3).position = 7
    tree.normalize_positions(None, recursive=False)
    assert [item.position for item in tree.children(None)] == [0, 1, 2]
    assert [item.id for item in tree.children(None)] == [G1, G3, C3]

    tree.get(C1).position = 9
    tree.get(G2).position = 2
    tree.normalize_positions()
    assert [item.position for item in tree.children(G1)] == [0, 1]
    assert [item.id for item in tree.children(G1)] == [G2, C1]


def test_normalize_single_parent_and_missing() -> None:
    tree = sample_tree()
    tree.get(C1).position = 9
    tree.get(G2).position = 2
    tree.normalize_positions(G1, recursive=False)
    assert [item.id for item in tree.children(G1)] == [G2, C1]
    with pytest.raises(TreeError):
        tree.normalize_positions("missing")


def test_find_matches_names_metadata_type_and_ids() -> None:
    tree = sample_tree()
    assert [item.id for item in tree.find("alpha")] == [C1]
    assert [item.id for item in tree.find("PRODUCTION")] == [G1]
    assert [item.id for item in tree.find("example.com")] == [C2, C1, C3]
    assert [item.id for item in tree.find("deploy")] == [C2, C1, C3]
    assert [item.id for item in tree.find("ssh")] == [C2, C1, C3]
    assert [item.id for item in tree.find(C3[-4:])] == [C3]
    assert tree.find("") == []
    assert tree.find("   ") == []
    assert tree.find("no-such-thing") == []


# ---------------------------------------------------------------------------
# Constructor validation
# ---------------------------------------------------------------------------


def test_constructor_rejects_duplicate_ids() -> None:
    with pytest.raises(TreeError) as caught:
        Tree([group(G1, "one"), group(G1, "two")])
    assert caught.value.code == "duplicate"


def test_validate_rejects_orphans() -> None:
    with pytest.raises(TreeError) as caught:
        Tree([conn(C1, "orphan", parent=G1)])
    assert caught.value.code == "orphan"
    assert caught.value.path == C1


def test_validate_rejects_non_group_parent() -> None:
    parent = conn(C1, "parent")
    child = group(G1, "child", parent=C1)
    with pytest.raises(TreeError) as caught:
        Tree([parent, child])
    assert caught.value.code == "parent-kind"


def test_validate_rejects_cycles() -> None:
    with pytest.raises(TreeError) as caught:
        Tree(
            [
                group(G1, "one", parent=G2),
                group(G2, "two", parent=G1),
            ]
        )
    assert caught.value.code == "cycle"


def test_validate_accepts_a_healthy_tree() -> None:
    sample_tree().validate()


# ---------------------------------------------------------------------------
# Randomized invariant loop (acceptance)
# ---------------------------------------------------------------------------


def test_randomized_move_and_delete_never_break_invariants() -> None:
    rng = random.Random(2026)
    tree = Tree([group(G1, "root")])
    for index in range(20):
        tree.add(group(uid(100 + index), f"g{index}", parent=G1))
    for index in range(40):
        tree.add(conn(uid(200 + index), f"c{index}", parent=G1))

    seed_counter = 0
    for _ in range(400):
        ids = list(tree.entities)
        if len(ids) < 2:
            seed_counter += 1
            tree.add(group(uid(5000 + seed_counter), "seed", parent=None))
            continue
        entity_id = rng.choice(ids)
        if rng.random() < 0.7:
            parents = [
                None,
                *[item.id for item in tree.entities.values() if isinstance(item, Group)],
            ]
            with contextlib.suppress(TreeError):
                tree.move(entity_id, rng.choice(parents), rng.randint(-3, 10))
        else:
            with contextlib.suppress(TreeError):
                tree.delete(entity_id, recursive=rng.random() < 0.5)

        tree.validate()
        for entity in tree:
            if entity.parent is not None:
                parent = tree.get(entity.parent)
                assert isinstance(parent, Group)
            seen = {entity.id}
            current = entity.parent
            while current is not None:
                assert current not in seen
                seen.add(current)
                current = tree.get(current).parent


# ---------------------------------------------------------------------------
# collect_connections (multi-select "Connect All" / "Open in Cluster")
# ---------------------------------------------------------------------------


def test_collect_connections_expands_groups_recursively() -> None:
    # Production(G1) > [Web(G2) > beta(C2), alpha(C1)]; the groups-first
    # display order makes G1 yield C2 before C1.
    tree = sample_tree()
    assert tree.collect_connections([G1]) == [C2, C1]


def test_collect_connections_single_connection_passes_through() -> None:
    tree = sample_tree()
    assert tree.collect_connections([C3]) == [C3]


def test_collect_connections_preserves_selection_order() -> None:
    tree = sample_tree()
    assert tree.collect_connections([C3, G1]) == [C3, C2, C1]


def test_collect_connections_deduplicates_overlapping_selection() -> None:
    # Selecting a member and then its group must not list the member twice.
    tree = sample_tree()
    assert tree.collect_connections([C1, G1]) == [C1, C2]


def test_collect_connections_skips_unknown_ids() -> None:
    tree = sample_tree()
    assert tree.collect_connections(["missing", C3]) == [C3]


def test_collect_connections_empty_group_contributes_nothing() -> None:
    tree = sample_tree()
    assert tree.collect_connections([G3]) == []
    assert tree.collect_connections([]) == []
