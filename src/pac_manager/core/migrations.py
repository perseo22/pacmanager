"""Schema migration registry and chain runner (plan §5.6, P1-05).

A migration upgrades a raw document from version ``N`` to ``N + 1``. It must
be a pure function of its input: it may mutate the copy it receives but must
return the upgraded mapping with ``version`` set to ``N + 1``. The runner in
:func:`migrate` always deep-copies the caller's document first, so the caller's
object is never modified even when a migration mutates its argument.

``MIGRATIONS`` maps the *source* version to the step. It is empty while v5 is
the only released schema; future schema bumps add one entry per version and a
fixture test in ``tests/unit/test_migrations.py``.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from typing import Any

from pac_manager.core.errors import MigrationError
from pac_manager.core.schema import SCHEMA_VERSION

Migration = Callable[[dict[str, Any]], dict[str, Any]]
"""Upgrade one document from version N to N + 1."""

MIGRATIONS: dict[int, Migration] = {}
"""Registry of source version -> migration step."""


def migrate(
    document: Mapping[str, Any],
    *,
    target_version: int = SCHEMA_VERSION,
    registry: Mapping[int, Migration] | None = None,
) -> dict[str, Any]:
    """Return a migrated deep copy of *document*.

    Steps run in ascending order from the document's version. A missing step
    raises :class:`~pac_manager.core.errors.MigrationError` naming the gap; a
    document newer than *target_version* is rejected rather than downgraded.
    """
    if not isinstance(document, Mapping):
        raise MigrationError("document must be a mapping")

    steps = MIGRATIONS if registry is None else registry
    current = copy.deepcopy(dict(document))
    version = current.get("version", target_version)

    if isinstance(version, bool) or not isinstance(version, int):
        raise MigrationError(
            f"document version must be an integer, got {version!r}",
            from_version=None,
            to_version=target_version,
        )
    if version > target_version:
        raise MigrationError(
            f"cannot downgrade document from version {version} to {target_version}",
            from_version=version,
            to_version=target_version,
        )

    while version < target_version:
        step = steps.get(version)
        if step is None:
            raise MigrationError(
                f"missing migration step {version}->{version + 1}",
                from_version=version,
                to_version=version + 1,
            )

        result = step(current)
        if not isinstance(result, Mapping):
            raise MigrationError(
                f"migration {version}->{version + 1} did not return a mapping",
                from_version=version,
                to_version=version + 1,
            )
        current = dict(result)
        produced = current.get("version")
        if produced != version + 1:
            raise MigrationError(
                f"migration {version}->{version + 1} returned version {produced!r}",
                from_version=version,
                to_version=version + 1,
            )
        version += 1

    return current


def needs_migration(document: Mapping[str, Any], *, target_version: int = SCHEMA_VERSION) -> bool:
    """Return whether *document* is older than *target_version*."""
    version = document.get("version", target_version)
    return isinstance(version, int) and not isinstance(version, bool) and version < target_version


__all__ = ["MIGRATIONS", "Migration", "migrate", "needs_migration"]
