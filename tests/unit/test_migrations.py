"""Tests for the schema migration chain runner (plan P1-05)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from pac_manager.core.errors import MigrationError
from pac_manager.core.migrations import (
    MIGRATIONS,
    Migration,
    migrate,
    needs_migration,
)
from pac_manager.core.schema import SCHEMA_VERSION


def versioned(version: Any, **extra: Any) -> dict[str, Any]:
    document: dict[str, Any] = {"version": version, "name": "doc", **extra}
    return document


def step_1_to_2(calls: list[str]) -> Migration:
    def upgrade(document: dict[str, Any]) -> dict[str, Any]:
        calls.append("1->2")
        document["version"] = 2
        document.setdefault("steps", []).append(1)
        return document

    return upgrade


def step_2_to_3(calls: list[str]) -> Migration:
    def upgrade(document: dict[str, Any]) -> dict[str, Any]:
        calls.append("2->3")
        document["version"] = 3
        document.setdefault("steps", []).append(2)
        return document

    return upgrade


def test_current_schema_returns_an_equal_deep_copy() -> None:
    document = versioned(SCHEMA_VERSION, nested={"items": [1, 2]})
    result = migrate(document)

    assert result == document
    assert result is not document
    assert result["nested"] is not document["nested"]
    assert result["nested"]["items"] is not document["nested"]["items"]


def test_chain_executes_steps_in_ascending_order() -> None:
    calls: list[str] = []
    registry = {1: step_1_to_2(calls), 2: step_2_to_3(calls)}

    result = migrate(versioned(1), target_version=3, registry=registry)

    assert calls == ["1->2", "2->3"]
    assert result == {"version": 3, "name": "doc", "steps": [1, 2]}


def test_missing_step_names_the_gap() -> None:
    calls: list[str] = []
    registry = {1: step_1_to_2(calls)}

    with pytest.raises(MigrationError) as caught:
        migrate(versioned(1), target_version=3, registry=registry)

    assert calls == ["1->2"]
    assert "missing migration step 2->3" in str(caught.value)
    assert caught.value.from_version == 2
    assert caught.value.to_version == 3


def test_missing_first_step_names_the_gap() -> None:
    with pytest.raises(MigrationError) as caught:
        migrate(versioned(1), target_version=2, registry={})
    assert str(caught.value) == "missing migration step 1->2"


def test_document_already_at_target_does_not_call_the_registry() -> None:
    def explode(_document: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("should not run")

    result = migrate(versioned(3), target_version=3, registry={3: explode})
    assert result == versioned(3)


def test_document_newer_than_target_is_rejected() -> None:
    with pytest.raises(MigrationError) as caught:
        migrate(versioned(6), target_version=5)
    assert "cannot downgrade" in str(caught.value)
    assert caught.value.from_version == 6
    assert caught.value.to_version == 5


@pytest.mark.parametrize("version", ["5", True, None, 5.0])
def test_non_integer_versions_are_rejected(version: Any) -> None:
    with pytest.raises(MigrationError) as caught:
        migrate(versioned(version), target_version=5)
    assert "must be an integer" in str(caught.value)


def test_missing_version_is_treated_as_target() -> None:
    document = {"name": "no version"}
    result = migrate(document, target_version=5, registry={})
    assert result == {"name": "no version"}


def test_input_is_never_mutated_even_when_a_step_mutates_its_argument() -> None:
    original = versioned(1, nested={"items": [1]})
    snapshot = copy.deepcopy(original)

    def destructive(document: dict[str, Any]) -> dict[str, Any]:
        document["nested"]["items"].append(2)
        document["version"] = 2
        document["added"] = True
        return document

    result = migrate(original, target_version=2, registry={1: destructive})

    assert original == snapshot
    assert result["nested"]["items"] == [1, 2]
    assert result["added"] is True


def test_migration_must_return_a_mapping() -> None:
    def bad(_document: dict[str, Any]) -> Any:
        return None

    with pytest.raises(MigrationError) as caught:
        migrate(versioned(1), target_version=2, registry={1: bad})
    assert "did not return a mapping" in str(caught.value)


def test_migration_must_set_the_next_version() -> None:
    def forgetful(document: dict[str, Any]) -> dict[str, Any]:
        document["touched"] = True
        return document

    with pytest.raises(MigrationError) as caught:
        migrate(versioned(1), target_version=2, registry={1: forgetful})
    assert "returned version 1" in str(caught.value)
    assert caught.value.from_version == 1
    assert caught.value.to_version == 2


def test_a_non_mapping_document_is_rejected() -> None:
    with pytest.raises(MigrationError) as caught:
        migrate([])  # type: ignore[arg-type]
    assert "document must be a mapping" in str(caught.value)


def test_custom_target_version_can_stop_before_the_schema_version() -> None:
    calls: list[str] = []
    result = migrate(
        versioned(1),
        target_version=2,
        registry={1: step_1_to_2(calls), 2: step_2_to_3(calls)},
    )
    assert calls == ["1->2"]
    assert result["version"] == 2


def test_registry_argument_does_not_touch_the_global_registry() -> None:
    before = dict(MIGRATIONS)
    migrate(
        versioned(1), target_version=2, registry={1: lambda document: {**document, "version": 2}}
    )
    assert before == MIGRATIONS


def test_global_registry_is_empty_while_v5_is_current() -> None:
    assert SCHEMA_VERSION == 5
    assert MIGRATIONS == {}


def test_needs_migration() -> None:
    assert needs_migration({"version": 4}) is True
    assert needs_migration({"version": 5}) is False
    assert needs_migration({}) is False
    assert needs_migration({"version": 6}) is False
    assert needs_migration({"version": "5"}) is False
    assert needs_migration({"version": 4}, target_version=3) is False
