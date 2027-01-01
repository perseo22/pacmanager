"""Tree invariants and mutations for connections and groups (plan §5.3).

The tree is a flat ``id -> Entity`` mapping with an implicit root
(``parent is None``). Display ordering partitions siblings by kind — groups
before connections — then preserves the existing ``(position, name)`` order
within each partition, with names compared locale-aware. Mutations keep
positions compact, never create cycles, and never leave an entity whose parent
is missing or is not a :class:`Group`.
"""

from __future__ import annotations

import copy
import locale
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from pac_manager.core.errors import TreeError
from pac_manager.core.model import Connection, Entity, Group, new_id


@dataclass(frozen=True)
class DeleteReport:
    """What a :meth:`Tree.delete` call removed or reparented."""

    deleted: tuple[str, ...]
    reparented: tuple[str, ...] = ()


def _sort_key(entity: Entity) -> tuple[int, int, str, str]:
    """Display order: groups first, then sparse position, then locale-aware name."""
    return (
        0 if isinstance(entity, Group) else 1,
        entity.position,
        locale.strxfrm(entity.name.casefold()),
        entity.name,
    )


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(value, high))


class Tree:
    """A validated collection of connections and groups with safe mutations."""

    def __init__(self, entities: Iterable[Entity] = ()) -> None:
        self.entities: dict[str, Entity] = {}
        for entity in entities:
            if entity.id in self.entities:
                raise TreeError(
                    f"duplicate entity id {entity.id!r}", path=entity.id, code="duplicate"
                )
            self.entities[entity.id] = entity
        self.validate()

    # -- basic access -----------------------------------------------------

    def __len__(self) -> int:
        return len(self.entities)

    def __contains__(self, entity_id: object) -> bool:
        return entity_id in self.entities

    def __iter__(self) -> Iterator[Entity]:
        return iter(self.entities.values())

    def get(self, entity_id: str) -> Entity:
        """Return an entity or raise :class:`TreeError` when it is missing."""
        try:
            return self.entities[entity_id]
        except KeyError:
            raise TreeError(
                f"unknown entity {entity_id!r}", path=entity_id, code="not-found"
            ) from None

    def children(self, parent_id: str | None = None) -> list[Entity]:
        """Return direct children of *parent_id* (``None`` = root), sorted."""
        if parent_id is not None:
            self.get(parent_id)
        result = [entity for entity in self.entities.values() if entity.parent == parent_id]
        return sorted(result, key=_sort_key)

    def flatten(
        self,
        parent_id: str | None = None,
        *,
        include_groups: bool = True,
    ) -> list[Entity]:
        """Return descendants of *parent_id* in depth-first display order.

        The node named by *parent_id* is not included. Groups are included
        unless *include_groups* is false, but their children are still walked.
        """
        if parent_id is not None:
            self.get(parent_id)
        result: list[Entity] = []
        for child in self.children(parent_id):
            if include_groups or isinstance(child, Connection):
                result.append(child)
            if isinstance(child, Group):
                result.extend(self.flatten(child.id, include_groups=include_groups))
        return result

    def collect_connections(self, entity_ids: Sequence[str]) -> list[str]:
        """Expand *entity_ids* into connection ids, in the given order.

        Groups contribute their members recursively (nested groups are
        flattened), duplicates are collapsed, and ids that are not in the tree
        are skipped. The multi-select "Connect All" / "Open in Cluster"
        actions use this: like cluster members, those actions operate on
        connections only.
        """
        result: list[str] = []
        seen: set[str] = set()
        for entity_id in entity_ids:
            if entity_id not in self.entities:
                continue
            entity = self.get(entity_id)
            if isinstance(entity, Connection):
                candidates: list[Entity] = [entity]
            else:
                candidates = self.flatten(entity_id, include_groups=False)
            for child in candidates:
                if isinstance(child, Connection) and child.id not in seen:
                    seen.add(child.id)
                    result.append(child.id)
        return result

    def path(self, entity_id: str) -> list[Entity]:
        """Return the chain from the root group down to and including *entity_id*."""
        entity = self.get(entity_id)
        result = [entity]
        current = entity.parent
        while current is not None:
            parent = self.get(current)
            result.append(parent)
            current = parent.parent
        result.reverse()
        return result

    def ancestors(self, entity_id: str) -> list[Entity]:
        """Return the path without the entity itself (root first)."""
        return self.path(entity_id)[:-1]

    def is_descendant(self, candidate_id: str, ancestor_id: str) -> bool:
        """Return whether *candidate_id* sits below *ancestor_id*."""
        current = self.get(candidate_id).parent
        while current is not None:
            if current == ancestor_id:
                return True
            current = self.get(current).parent
        return False

    # -- invariants -------------------------------------------------------

    def validate(self) -> None:
        """Raise :class:`TreeError` on an orphan, wrong parent kind, or cycle."""
        for entity in self.entities.values():
            if entity.parent is None:
                continue
            parent = self.entities.get(entity.parent)
            if parent is None:
                raise TreeError(
                    f"entity {entity.id!r} has missing parent {entity.parent!r}",
                    path=entity.id,
                    code="orphan",
                )
            if not isinstance(parent, Group):
                raise TreeError(
                    f"entity {entity.id!r} has non-group parent {parent.id!r}",
                    path=entity.id,
                    code="parent-kind",
                )

        for entity in self.entities.values():
            seen = {entity.id}
            current = entity.parent
            while current is not None:
                if current in seen:
                    raise TreeError(
                        f"cycle detected at {current!r}",
                        path=entity.id,
                        code="cycle",
                    )
                seen.add(current)
                current = self.get(current).parent

    # -- mutations --------------------------------------------------------

    def add(self, entity: Entity, *, position: int | None = None) -> None:
        """Insert *entity* under its current parent and compact its siblings."""
        if entity.id in self.entities:
            raise TreeError(f"duplicate entity id {entity.id!r}", path=entity.id, code="duplicate")
        if entity.parent is not None:
            parent = self.get(entity.parent)
            if not isinstance(parent, Group):
                raise TreeError(
                    f"parent {parent.id!r} is not a group",
                    path=entity.parent,
                    code="parent-kind",
                )

        siblings = self.children(entity.parent)
        index = len(siblings) if position is None else _clamp(position, 0, len(siblings))
        self.entities[entity.id] = entity
        siblings.insert(index, entity)
        self._set_positions(siblings)

    def move(
        self,
        entity_id: str,
        new_parent: str | None,
        position: int | None = None,
    ) -> None:
        """Move *entity_id* under *new_parent*, rejecting cycles."""
        entity = self.get(entity_id)
        if new_parent is not None:
            parent = self.get(new_parent)
            if not isinstance(parent, Group):
                raise TreeError(
                    f"parent {new_parent!r} is not a group",
                    path=new_parent or "parent",
                    code="parent-kind",
                )
            if isinstance(entity, Group) and (
                new_parent == entity_id or self.is_descendant(new_parent, entity_id)
            ):
                raise TreeError(
                    f"cannot move group {entity_id!r} into itself or a descendant",
                    path=new_parent,
                    code="cycle",
                )

        old_parent = entity.parent
        entity.parent = new_parent
        siblings = [item for item in self.children(new_parent) if item.id != entity_id]
        index = len(siblings) if position is None else _clamp(position, 0, len(siblings))
        siblings.insert(index, entity)
        self._set_positions(siblings)
        if old_parent != new_parent:
            self.normalize_positions(old_parent)
            self.normalize_positions(new_parent)

    def delete(self, entity_id: str, *, recursive: bool = False) -> DeleteReport:
        """Delete an entity, optionally with its whole subtree.

        For a group with ``recursive=False``, its direct children move to the
        group's parent and keep their relative order.
        """
        entity = self.get(entity_id)

        if isinstance(entity, Connection):
            parent_id = entity.parent
            del self.entities[entity_id]
            self.normalize_positions(parent_id)
            return DeleteReport(deleted=(entity_id,))

        if recursive:
            removed = [entity, *self.flatten(entity_id)]
            for item in removed:
                del self.entities[item.id]
            self.normalize_positions(entity.parent)
            return DeleteReport(deleted=tuple(item.id for item in removed))

        parent_id = entity.parent
        siblings = self.children(parent_id)
        index = next(index for index, item in enumerate(siblings) if item.id == entity_id)
        moved = self.children(entity_id)
        del self.entities[entity_id]
        for child in moved:
            child.parent = parent_id
        ordered = [item for item in siblings if item.id != entity_id]
        for offset, child in enumerate(moved):
            ordered.insert(index + offset, child)
        self._set_positions(ordered)
        self.normalize_positions(parent_id)
        return DeleteReport(deleted=(entity_id,), reparented=tuple(child.id for child in moved))

    def duplicate(
        self,
        entity_id: str,
        *,
        copy_secrets: bool = False,
        name: str | None = None,
    ) -> str:
        """Deep-copy *entity_id* after the original and return the new id."""
        original = self.get(entity_id)
        clone = self._clone(original, copy_secrets, name)
        self._insert_clone(clone, original.parent, original.position + 1)
        if isinstance(original, Group):
            for child in self.children(original.id):
                self._duplicate_into(child, clone.id, copy_secrets)
        return clone.id

    def _duplicate_into(self, original: Entity, parent_id: str, copy_secrets: bool) -> str:
        clone = self._clone(original, copy_secrets, None)
        self._insert_clone(clone, parent_id, len(self.children(parent_id)))
        if isinstance(original, Group):
            for child in self.children(original.id):
                self._duplicate_into(child, clone.id, copy_secrets)
        return clone.id

    def _clone(self, entity: Entity, copy_secrets: bool, name: str | None) -> Entity:
        clone = copy.deepcopy(entity)
        clone.id = new_id()
        clone.name = name if name is not None else f"{entity.name} (copy)"
        if not copy_secrets:
            for variable in clone.variables:
                if variable.secret:
                    variable.value = ""
        return clone

    def _insert_clone(self, clone: Entity, parent_id: str | None, position: int) -> None:
        clone.parent = parent_id
        self.entities[clone.id] = clone
        siblings = [item for item in self.children(parent_id) if item.id != clone.id]
        siblings.insert(_clamp(position, 0, len(siblings)), clone)
        self._set_positions(siblings)

    # -- sorting, normalization and search --------------------------------

    def sort(
        self,
        parent_id: str | None = None,
        *,
        groups_first: bool = False,
        recursive: bool = True,
    ) -> None:
        """Sort children alphabetically, optionally groups first, and renumber."""
        if parent_id is not None:
            self.get(parent_id)

        def key(entity: Entity) -> tuple[int, str, str]:
            prefix = 0
            if groups_first:
                prefix = 0 if isinstance(entity, Group) else 1
            return (prefix, locale.strxfrm(entity.name.casefold()), entity.name)

        children = sorted(self.children(parent_id), key=key)
        self._set_positions(children)
        if recursive:
            for child in children:
                if isinstance(child, Group):
                    self.sort(child.id, groups_first=groups_first, recursive=True)

    def normalize_positions(
        self,
        parent_id: str | None = None,
        *,
        recursive: bool = True,
    ) -> None:
        """Renumber siblings 0..n-1, preserving the groups-first display order."""
        if parent_id is not None:
            self.get(parent_id)
        self._set_positions(sorted(self.children(parent_id), key=_sort_key))
        if recursive:
            for child in self.children(parent_id):
                if isinstance(child, Group):
                    self.normalize_positions(child.id, recursive=True)

    @staticmethod
    def _set_positions(entities: Iterable[Entity]) -> None:
        for index, entity in enumerate(entities):
            entity.position = index

    def find(self, query: str) -> list[Entity]:
        """Case-insensitive substring search over names, metadata, and ids."""
        needle = query.strip().casefold()
        if not needle:
            return []
        result: list[Entity] = []
        for entity in self.flatten():
            haystack = [entity.id, entity.name, entity.description]
            if isinstance(entity, Connection):
                haystack.extend(
                    [
                        entity.host or "",
                        entity.user or "",
                        entity.type.value,
                    ]
                )
            if any(needle in value.casefold() for value in haystack):
                result.append(entity)
        return result
