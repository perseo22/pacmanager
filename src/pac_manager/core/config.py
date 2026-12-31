"""Crash-safe configuration storage (plan §5.6/§5.8).

:class:`ConfigStore` owns one :class:`PACConfig` (settings, variables, macros,
clusters and the entity tree), loads it from a canonical v5 document, and saves
it atomically:

1. serialize deterministically,
2. write ``pac.yml.tmp`` with mode ``0600`` in the same directory,
3. ``fsync`` the file,
4. rotate ``.bak`` … ``.bak.3``,
5. ``os.replace`` the temp file over the primary,
6. ``fsync`` the directory.

Writes are guarded by an advisory ``fcntl.flock`` on ``pac.yml.lock``, and a
stored ``(mtime_ns, size)`` signature detects external changes. A corrupt
primary is renamed to ``pac.yml.corrupt-<timestamp>`` and never overwritten;
loading then falls back to ``.bak`` … ``.bak.3`` and reports the recovery.
"""

from __future__ import annotations

import copy
import fcntl
import logging
import os
import shutil
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from pac_manager import constants
from pac_manager.core.errors import (
    ConfigConflictError,
    ConfigError,
    ConfigLockError,
    TreeError,
    ValidationError,
    ValidationIssue,
)
from pac_manager.core.model import (
    Cluster,
    Connection,
    Entity,
    Group,
    Macro,
    Settings,
    Variable,
    new_id,
)
from pac_manager.core.schema import (
    SCHEMA_VERSION,
    default_document,
    default_meta,
    load_document,
    serialize_document,
)
from pac_manager.core.tree import DeleteReport, Tree
from pac_manager.util.paths import ensure_dir

log = logging.getLogger(__name__)

BACKUP_COUNT = 3
"""Number of rotated backups kept (``.bak`` plus ``.bak.1`` … ``.bak.3``)."""


@dataclass
class PACConfig:
    """The in-memory configuration owned by :class:`ConfigStore`."""

    settings: Settings = field(default_factory=Settings)
    global_variables: list[Variable] = field(default_factory=list)
    macros: list[Macro] = field(default_factory=list)
    clusters: list[Cluster] = field(default_factory=list)
    tree: Tree = field(default_factory=Tree)
    meta: dict[str, Any] = field(default_factory=default_meta)


@dataclass(frozen=True)
class LoadResult:
    """What :meth:`ConfigStore.load` found and how it recovered."""

    config: PACConfig
    path: Path
    warnings: tuple[ValidationIssue, ...] = ()
    recovered_from: Path | None = None
    corrupt: Path | None = None
    created: bool = False


@dataclass(frozen=True)
class ImportReport:
    """Result of merging an exported subtree into the store."""

    imported: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    warnings: tuple[ValidationIssue, ...] = ()
    # Document id -> freshly generated store id. The wizard needs it to
    # re-key recovered secrets (stored per connection id) after the merge.
    id_map: dict[str, str] = field(default_factory=dict)


def _timestamp() -> str:
    """Return a second-resolution UTC timestamp in the §5.2 ``Z`` form."""
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _carry_extensions(fresh: Any, old: Any) -> Any:
    """Copy ``x-`` keys from *old* into *fresh* recursively.

    Only extension keys are copied; all real values stay as the caller built
    them. Mappings recurse by key and lists recurse by index.
    """
    if isinstance(fresh, dict) and isinstance(old, Mapping):
        for key, value in old.items():
            if isinstance(key, str) and key.startswith("x-"):
                fresh[key] = copy.deepcopy(value)
            elif key in fresh:
                fresh[key] = _carry_extensions(fresh[key], value)
    elif isinstance(fresh, list) and isinstance(old, list):
        for index in range(min(len(fresh), len(old))):
            fresh[index] = _carry_extensions(fresh[index], old[index])
    return fresh


def _build_config(document: Mapping[str, Any]) -> PACConfig:
    """Build typed entities from a canonical v5 document."""
    settings = cast(Settings, Settings.from_dict(dict(document.get("settings", {}))))
    variables = [
        cast(Variable, Variable.from_dict(dict(item)))
        for item in document.get("global_variables", [])
    ]
    macros = [cast(Macro, Macro.from_dict(dict(item))) for item in document.get("macros", [])]
    clusters = [
        cast(Cluster, Cluster.from_dict(dict(item))) for item in document.get("clusters", [])
    ]

    entities: list[Entity] = []
    for item in document.get("connections", []):
        data = dict(item)
        if data.get("kind") == "group":
            entities.append(Group.from_dict(data))
        else:
            entities.append(Connection.from_dict(data))

    config = PACConfig(
        settings=settings,
        global_variables=variables,
        macros=macros,
        clusters=clusters,
        tree=Tree(entities),
        meta=dict(document.get("meta", {})),
    )
    # §5 keeps membership in both Cluster.members and Connection.cluster_ids;
    # older/partial files may have filled only one side. Normalise at load so
    # PCC, broadcast and the editor all see the same memberships.
    _sync_cluster_memberships(config)
    return config


def _add_connection_memberships(config: PACConfig, connection: Connection) -> None:
    """Fold one newly-added connection into the cluster membership on both sides.

    Bidirectional and additive only: unlike :func:`_sync_cluster_memberships`
    this never prunes, so adding connections one at a time does not drop
    members that are not in the tree yet.
    """
    cluster_ids = {cluster.id for cluster in config.clusters}
    # connection.cluster_ids -> cluster.members
    for cluster in config.clusters:
        if cluster.id in connection.cluster_ids and connection.id not in cluster.members:
            cluster.members.append(connection.id)
    # cluster.members -> connection.cluster_ids
    for cluster in config.clusters:
        if connection.id in cluster.members and cluster.id not in connection.cluster_ids:
            connection.cluster_ids.append(cluster.id)
    # Drop cluster_ids that reference clusters which do not exist.
    connection.cluster_ids = [cid for cid in connection.cluster_ids if cid in cluster_ids]


def _sync_cluster_memberships(config: PACConfig) -> None:
    """Make ``Cluster.members`` and ``Connection.cluster_ids`` agree.

    The union is kept on both sides and dangling references to entities or
    clusters that no longer exist are removed. Existing order is preserved.
    """
    connections = [entity for entity in config.tree if isinstance(entity, Connection)]
    connection_ids = {connection.id for connection in connections}
    cluster_ids = {cluster.id for cluster in config.clusters}

    for cluster in config.clusters:
        members: list[str] = []
        for candidate in [
            *cluster.members,
            *(connection.id for connection in connections if cluster.id in connection.cluster_ids),
        ]:
            if candidate in connection_ids and candidate not in members:
                members.append(candidate)
        cluster.members = members

    for connection in connections:
        membership: list[str] = []
        for candidate in [
            *connection.cluster_ids,
            *(cluster.id for cluster in config.clusters if connection.id in cluster.members),
        ]:
            if candidate in cluster_ids and candidate not in membership:
                membership.append(candidate)
        connection.cluster_ids = membership


class ConfigStore:
    """Load, mutate and atomically persist one PAC configuration."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = (path or constants.config_file()).expanduser()
        self._config = PACConfig()
        self._warnings: list[ValidationIssue] = []
        self._baseline: dict[str, Any] | None = None
        self._loaded = False
        self._dirty = False
        self._lock_fd: int | None = None
        self._signature: tuple[int, int] | None = None
        self._subscribers: list[Callable[[ConfigStore], None]] = []
        self._transaction_depth = 0
        # Ephemeral clusters (see :attr:`ephemeral_clusters`). Runtime-only and
        # shared across every window because the ConfigStore is application-level.
        self.ephemeral_clusters: list[Cluster] = []
        # Separate subscriber list: ephemeral changes are NOT config changes
        # (they never mark the store dirty or touch the file), so they must
        # not ride the regular change notification.
        self._ephemeral_subscribers: list[Callable[[ConfigStore], None]] = []

    # -- ephemeral clusters -------------------------------------------------

    @property
    def all_clusters(self) -> list[Cluster]:
        """Saved clusters plus the in-memory ephemeral ones.

        Ephemeral clusters are created by "Open in Cluster" to group a one-off
        selection for broadcast; they are never written to the config file and
        disappear once their last connection closes. Consumers that should see
        both kinds (PCC, broadcast, the sidebar) read this instead of
        :attr:`PACConfig.clusters`.
        """
        return [*self._config.clusters, *self.ephemeral_clusters]

    def cluster_ids_for(self, connection: Connection) -> list[str]:
        """Every cluster *connection* belongs to: its saved ``cluster_ids``
        plus any ephemeral cluster that lists it as a member.

        Saved membership lives on the connection (and is synced with
        ``Cluster.members``); ephemeral membership lives only on the ephemeral
        cluster, so the two have to be merged for anything that maps a session
        to its clusters (PCC).
        """
        ids = list(connection.cluster_ids)
        for ephemeral in self.ephemeral_clusters:
            if connection.id in ephemeral.members and ephemeral.id not in ids:
                ids.append(ephemeral.id)
        return ids

    def add_ephemeral_cluster(self, cluster: Cluster) -> None:
        """Register an ephemeral cluster (never written to the config file).

        Notifies :meth:`subscribe_ephemeral` listeners so every window's
        sidebar picks the new group up.
        """
        self.ephemeral_clusters.append(cluster)
        self._notify_ephemeral()

    def add_ephemeral_members(self, cluster_id: str, connection_ids: list[str]) -> bool:
        """Add connections to an existing ephemeral cluster's membership.

        Joining a live temporary group is a one-sided mutation — ephemeral
        membership lives only on the cluster, never in
        ``Connection.cluster_ids`` (see :meth:`cluster_ids_for`). Appends the
        new member ids (deduplicated, order preserved), then notifies
        :meth:`subscribe_ephemeral` listeners when membership actually
        changed, so the sidebar and the broadcast reconciliation follow.
        Returns whether *cluster_id* names an ephemeral cluster; the config
        file is never touched. Callers pass ids of existing connections.
        """
        for cluster in self.ephemeral_clusters:
            if cluster.id != cluster_id:
                continue
            members = list(dict.fromkeys([*cluster.members, *connection_ids]))
            changed = members != cluster.members
            cluster.members = members
            if changed:
                self._notify_ephemeral()
            return True
        log.warning("unknown ephemeral cluster %s", cluster_id)
        return False

    def subscribe_ephemeral(self, callback: Callable[[ConfigStore], None]) -> Callable[[], None]:
        """Register an ephemeral-cluster change callback; returns an unsubscribe
        function. Same pattern as :meth:`subscribe`, but fired only for
        ephemeral-cluster adds/removals — never for config mutations."""
        self._ephemeral_subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._ephemeral_subscribers:
                self._ephemeral_subscribers.remove(callback)

        return unsubscribe

    def _notify_ephemeral(self) -> None:
        for callback in tuple(self._ephemeral_subscribers):
            try:
                callback(self)
            except Exception:  # a bad subscriber must not break the store
                log.exception("ephemeral cluster subscriber failed")

    def prune_ephemeral_for(self, closed_connection_id: str, open_connection_ids: set[str]) -> int:
        """Drop ephemeral clusters that contained *closed_connection_id* and now
        have no member with an open session.

        Only clusters containing the closed connection are considered, so a
        cluster that was just created (its sessions not open yet) is never
        pruned by some unrelated session ending. Returns how many clusters were
        dropped; notifies :meth:`subscribe_ephemeral` listeners when any were.
        """
        kept = [
            ephemeral
            for ephemeral in self.ephemeral_clusters
            if closed_connection_id not in ephemeral.members
            or any(member in open_connection_ids for member in ephemeral.members)
        ]
        removed = len(self.ephemeral_clusters) - len(kept)
        self.ephemeral_clusters = kept
        if removed:
            self._notify_ephemeral()
        return removed

    # -- state ------------------------------------------------------------

    @property
    def path(self) -> Path:
        """Primary configuration path."""
        return self._path

    @property
    def config(self) -> PACConfig:
        """The live configuration; use :meth:`snapshot` for safe copies."""
        return self._config

    @property
    def tree(self) -> Tree:
        """The live entity tree."""
        return self._config.tree

    @property
    def dirty(self) -> bool:
        """Whether the in-memory state differs from what was last loaded/saved."""
        return self._dirty

    @property
    def warnings(self) -> tuple[ValidationIssue, ...]:
        """Warnings from the last load or save."""
        return tuple(self._warnings)

    @property
    def lock_path(self) -> Path:
        """Advisory lock file next to the configuration."""
        return Path(str(self._path) + ".lock")

    def _backup_path(self, index: int) -> Path:
        suffix = ".bak" if index == 0 else f".bak.{index}"
        return Path(str(self._path) + suffix)

    # -- locking ----------------------------------------------------------

    def _acquire_lock(self) -> None:
        if self._lock_fd is not None:
            return
        ensure_dir(self._path.parent, 0o700)
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise ConfigLockError(
                f"configuration lock is held by another instance: {self.lock_path}"
            ) from exc
        self._lock_fd = fd

    def _release_lock(self) -> None:
        if self._lock_fd is None:
            return
        try:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(self._lock_fd)
            self._lock_fd = None

    def close(self) -> None:
        """Release the advisory lock; safe to call repeatedly."""
        self._release_lock()

    def __enter__(self) -> ConfigStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- load -------------------------------------------------------------

    def load(self, path: Path | None = None) -> LoadResult:
        """Load the primary, falling back to backups, or start empty."""
        if path is not None:
            self._path = path.expanduser()
        self._release_lock()
        ensure_dir(self._path.parent, 0o700)
        self._acquire_lock()

        if not self._path.exists():
            return self._reset(PACConfig(), created=True)

        try:
            text = self._path.read_text(encoding="utf-8")
            document, warnings = load_document(text)
            config = _build_config(document)
        except (OSError, ValueError) as primary_error:
            if isinstance(primary_error, OSError):
                self._release_lock()
                raise ConfigError(f"cannot read {self._path}: {primary_error}") from primary_error
            return self._recover(primary_error)

        self._config = config
        self._warnings = list(warnings)
        self._baseline = copy.deepcopy(document)
        self._loaded = True
        self._dirty = False
        self._signature = self._signature_of(self._path)
        return LoadResult(config, self._path, tuple(warnings))

    def _recover(self, primary_error: Exception) -> LoadResult:
        """Quarantine a corrupt primary and try each backup in order."""
        corrupt = self._quarantine()
        for index in range(BACKUP_COUNT + 1):
            backup = self._backup_path(index)
            if not backup.exists():
                continue
            try:
                document, warnings = load_document(backup.read_text(encoding="utf-8"))
                config = _build_config(document)
            except (OSError, ValueError):
                continue
            warning = ValidationIssue(
                "document",
                "recovered",
                f"primary was unreadable ({primary_error}); recovered {backup.name}",
                "warning",
            )
            self._config = config
            self._warnings = [*warnings, warning]
            self._baseline = copy.deepcopy(document)
            self._loaded = True
            self._dirty = False
            self._signature = None
            log.warning("recovered configuration from %s", backup)
            return LoadResult(
                config,
                self._path,
                tuple(self._warnings),
                recovered_from=backup,
                corrupt=corrupt,
            )

        warning = ValidationIssue(
            "document",
            "corrupt",
            f"configuration unreadable ({primary_error}); started with defaults",
            "error",
        )
        log.error("configuration %s is unreadable; starting empty", self._path)
        result = self._reset(PACConfig(), created=True, warnings=[warning])
        return LoadResult(
            result.config,
            result.path,
            result.warnings,
            corrupt=corrupt,
            created=True,
        )

    def _reset(
        self,
        config: PACConfig,
        *,
        created: bool = False,
        warnings: list[ValidationIssue] | None = None,
    ) -> LoadResult:
        self._config = config
        self._warnings = list(warnings or [])
        self._baseline = None
        self._loaded = True
        self._dirty = False
        self._signature = None
        return LoadResult(config, self._path, tuple(self._warnings), created=created)

    def _quarantine(self) -> Path:
        """Rename the unreadable primary aside; never overwrite it."""
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        target = self._path.with_name(f"{self._path.name}.corrupt-{stamp}")
        counter = 1
        while target.exists():
            target = self._path.with_name(f"{self._path.name}.corrupt-{stamp}-{counter}")
            counter += 1
        try:
            os.replace(self._path, target)
            target.chmod(0o600)
        except OSError as exc:
            raise ConfigError(f"cannot quarantine {self._path}: {exc}") from exc
        log.warning("quarantined unreadable configuration as %s", target)
        return target

    # -- save -------------------------------------------------------------

    def save(self, *, force: bool = False) -> None:
        """Serialize and atomically replace the primary configuration."""
        ensure_dir(self._path.parent, 0o700)
        self._acquire_lock()
        self._clean_stale_temp()
        if self._loaded and not force:
            self._check_conflict()

        now = _timestamp()
        if not self._config.meta.get("created"):
            self._config.meta["created"] = now
        self._config.meta["modified"] = now

        document = self.to_document()
        text, warnings = serialize_document(document)
        self._warnings = list(warnings)

        temp = Path(str(self._path) + ".tmp")
        self._write_temp(temp, text)
        self._rotate_backups()
        self._atomic_replace(temp, self._path)
        self._fsync_dir(self._path.parent)

        self._baseline = copy.deepcopy(document)
        self._signature = self._signature_of(self._path)
        self._dirty = False

    def to_document(self) -> dict[str, Any]:
        """Build the v5 document, carrying forward ``x-`` extensions."""
        fresh: dict[str, Any] = {
            "version": SCHEMA_VERSION,
            "meta": copy.deepcopy(self._config.meta),
            "settings": self._config.settings.to_dict(),
            "global_variables": [item.to_dict() for item in self._config.global_variables],
            "macros": [item.to_dict() for item in self._config.macros],
            "clusters": [item.to_dict() for item in self._config.clusters],
            "connections": [entity.to_dict() for entity in self._config.tree.flatten()],
        }

        old = self._baseline
        if old is None:
            return fresh

        for key, value in old.items():
            if isinstance(key, str) and key.startswith("x-"):
                fresh[key] = copy.deepcopy(value)
        for section in ("meta", "settings"):
            if section in old:
                fresh[section] = _carry_extensions(fresh[section], old[section])
        for section in ("global_variables", "macros", "clusters"):
            fresh[section] = _carry_extensions(fresh[section], old.get(section, []))

        old_entities = {
            item.get("id"): item for item in old.get("connections", []) if isinstance(item, Mapping)
        }
        merged: list[Any] = []
        for item in fresh["connections"]:
            base = old_entities.get(item.get("id"))
            merged.append(_carry_extensions(item, base) if base is not None else item)
        fresh["connections"] = merged
        return fresh

    def _check_conflict(self) -> None:
        current = self._signature_of(self._path)
        if current != self._signature:
            raise ConfigConflictError(
                str(self._path),
                "configuration changed on disk since it was loaded",
            )

    def check_conflict(self) -> bool:
        """Return ``True`` when the file changed on disk since load/save.

        Non-raising variant of :meth:`_check_conflict` for UI conflict
        detection (plan P5-12). Returns ``False`` before the first load.
        """
        if not self._loaded:
            return False
        return self._signature_of(self._path) != self._signature

    def save_as(self, path: Path) -> None:
        """Save the current state to *path* and make it the working file.

        Used by the "Save As…" conflict-resolution path (plan P5-12): the
        lock is released, the working path switches, and the new file is
        written without a conflict check (it is a new location).
        """
        self._release_lock()
        self._path = path.expanduser()
        self.save(force=True)

    def _clean_stale_temp(self) -> None:
        """Remove a ``.tmp`` leftover from a crashed earlier run.

        Safe because the advisory lock is held: no other process can be
        mid-save on this path.
        """
        stale = Path(str(self._path) + ".tmp")
        if stale.exists():
            log.warning("removing stale temp file %s", stale)
            stale.unlink(missing_ok=True)

    @staticmethod
    def _signature_of(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    @staticmethod
    def _write_temp(temp: Path, text: str) -> None:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        temp.chmod(0o600)

    def _rotate_backups(self) -> None:
        """Shift older backups and copy the current primary to ``.bak``."""
        if self._backup_path(2).exists():
            os.replace(self._backup_path(2), self._backup_path(3))
        if self._backup_path(1).exists():
            os.replace(self._backup_path(1), self._backup_path(2))
        if self._backup_path(0).exists():
            os.replace(self._backup_path(0), self._backup_path(1))
        if self._path.exists():
            shutil.copy2(self._path, self._backup_path(0))
            self._backup_path(0).chmod(0o600)

    @staticmethod
    def _atomic_replace(temp: Path, target: Path) -> None:
        os.replace(temp, target)

    @staticmethod
    def _fsync_dir(path: Path) -> None:
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        except OSError:
            return
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    # -- snapshots and change notification --------------------------------

    def snapshot(self) -> PACConfig:
        """Return a deep copy safe to mutate without touching the store."""
        return copy.deepcopy(self._config)

    def subscribe(self, callback: Callable[[ConfigStore], None]) -> Callable[[], None]:
        """Register a change callback; returns an unsubscribe function."""
        self._subscribers.append(callback)

        def unsubscribe() -> None:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

        return unsubscribe

    def _notify(self) -> None:
        for callback in tuple(self._subscribers):
            try:
                callback(self)
            except Exception:  # a bad subscriber must not break the store
                log.exception("configuration change subscriber failed")

    def _changed(self) -> None:
        self._dirty = True
        if self._transaction_depth == 0:
            self._notify()

    @contextmanager
    def transaction(self) -> Iterator[ConfigStore]:
        """Batch mutations into one change notification and one undo point."""
        if self._transaction_depth:
            self._transaction_depth += 1
            try:
                yield self
            finally:
                self._transaction_depth -= 1
            return

        before = self.snapshot()
        before_dirty = self._dirty
        self._transaction_depth = 1
        try:
            yield self
        except BaseException:
            self._config = before
            self._dirty = before_dirty
            self._transaction_depth = 0
            raise
        else:
            self._dirty = True
            self._transaction_depth = 0
            self._notify()

    # -- mutations (plan §5.8) -------------------------------------------

    def add_connection(self, connection: Connection) -> None:
        """Add a connection to the tree."""
        self._config.tree.add(connection)
        _add_connection_memberships(self._config, connection)
        self._changed()

    def add_group(self, group: Group) -> None:
        """Add a group to the tree."""
        self._config.tree.add(group)
        self._changed()

    def move(self, entity_id: str, new_parent: str | None, position: int | None = None) -> None:
        """Reparent/reorder an entity with cycle validation."""
        self._config.tree.move(entity_id, new_parent, position)
        self._changed()

    def delete(self, entity_id: str, recursive: bool = False) -> DeleteReport:
        """Delete an entity and return what was removed or reparented."""
        report = self._config.tree.delete(entity_id, recursive=recursive)
        self._prune_cluster_memberships(report.deleted)
        self._changed()
        return report

    def duplicate(self, entity_id: str, copy_secrets: bool = False) -> str:
        """Duplicate an entity and return the new id."""
        new = self._config.tree.duplicate(entity_id, copy_secrets=copy_secrets)
        clone = self._config.tree.get(new)
        if isinstance(clone, Connection):
            _add_connection_memberships(self._config, clone)
        self._changed()
        return new

    def set_connection_clusters(self, connection_id: str, cluster_ids: list[str]) -> None:
        """Set a connection's memberships and keep ``Cluster.members`` in sync."""
        entity = self._config.tree.get(connection_id)
        if not isinstance(entity, Connection):
            raise TreeError(
                f"entity {connection_id!r} is not a connection",
                path=connection_id,
                code="kind",
            )
        # Preserve order, remove duplicates; ignore unknown clusters.
        new_ids = list(dict.fromkeys(cluster_ids))
        valid_cluster_ids = {c.id for c in self._config.clusters}
        new_ids = [cid for cid in new_ids if cid in valid_cluster_ids]
        new_set = set(new_ids)
        # Remove from every cluster not in the new list (authoritative set).
        for cluster in self._config.clusters:
            if cluster.id not in new_set:
                cluster.members = [m for m in cluster.members if m != connection_id]
        entity.cluster_ids = new_ids
        # Add to newly listed clusters.
        for cluster in self._config.clusters:
            if cluster.id in new_set and connection_id not in cluster.members:
                cluster.members.append(connection_id)
        self._changed()

    def replace_clusters(self, clusters: list[Cluster]) -> None:
        """Replace the saved clusters and keep memberships consistent both ways.

        The cluster editor works on a copy of the cluster list and treats its
        member checkboxes as authoritative. Replacing the list therefore has
        to rebuild every connection's ``cluster_ids`` from the new clusters:
        removed clusters and unchecked members disappear from the connection,
        newly checked members are added. A member id that is not in the tree
        is kept on ``Cluster.members`` so opening the cluster still reports it
        as missing; deleted connections are pruned by the delete path. Emits
        one change notification.
        """
        new_clusters = list(clusters)
        for cluster in new_clusters:
            cluster.members = list(dict.fromkeys(cluster.members))

        member_sets = {cluster.id: set(cluster.members) for cluster in new_clusters}
        valid_cluster_ids = set(member_sets)
        for entity in self._config.tree:
            if not isinstance(entity, Connection):
                continue
            membership = [
                cluster_id
                for cluster_id in entity.cluster_ids
                if cluster_id in valid_cluster_ids and entity.id in member_sets[cluster_id]
            ]
            for cluster in new_clusters:
                if entity.id in member_sets[cluster.id] and cluster.id not in membership:
                    membership.append(cluster.id)
            entity.cluster_ids = membership

        self._config.clusters = new_clusters
        self._changed()

    def sync_cluster_members(self) -> None:
        """Reconcile ``Cluster.members`` and ``Connection.cluster_ids``."""
        _sync_cluster_memberships(self._config)
        self._changed()

    def _prune_cluster_memberships(self, deleted_ids: tuple[str, ...]) -> None:
        """Remove deleted entities from both cluster membership representations."""
        if not deleted_ids:
            return
        removed = set(deleted_ids)
        for cluster in self._config.clusters:
            cluster.members = [member for member in cluster.members if member not in removed]
        for entity in self._config.tree:
            if isinstance(entity, Connection):
                entity.cluster_ids = [
                    cluster_id for cluster_id in entity.cluster_ids if cluster_id not in removed
                ]

    def find(self, query: str) -> list[Entity]:
        """Search the tree."""
        return self._config.tree.find(query)

    def validate(self) -> list[ValidationIssue]:
        """Collect tree and entity validation problems instead of raising."""
        issues: list[ValidationIssue] = []
        try:
            self._config.tree.validate()
        except TreeError as exc:
            issues.append(ValidationIssue(exc.path, exc.code, str(exc)))
        for entity in self._config.tree:
            try:
                if isinstance(entity, Connection):
                    Connection.from_dict(entity.to_dict())
                else:
                    Group.from_dict(entity.to_dict())
            except ValidationError as exc:
                issues.append(exc.issue)
        return issues

    # -- subtree import/export -------------------------------------------

    def export_subtree(self, entity_id: str, path: Path) -> None:
        """Write a v5 document containing *entity_id* and descendants.

        Secret variable values are blanked; only the ``secret: true`` marker is
        exported (plan §6).
        """
        entity = self._config.tree.get(entity_id)
        nodes = [entity, *self._config.tree.flatten(entity_id)]
        serialized: list[dict[str, Any]] = []
        for node in nodes:
            data = node.to_dict()
            if node.id == entity_id:
                data["parent"] = None
            for variable in data.get("variables", []):
                if variable.get("secret"):
                    variable["value"] = ""
            serialized.append(data)

        document = default_document()
        document["connections"] = serialized
        text, _ = serialize_document(document)

        target = path.expanduser()
        ensure_dir(target.parent, 0o700)
        target.write_text(text, encoding="utf-8")
        target.chmod(0o600)

    def export_all(self, path: Path) -> None:
        """Write a v5 document with every entity and sanitized secrets.

        This backs ``app.export`` (plan §7.4). Secret variable values are
        blanked; only the ``secret: true`` marker is exported (plan §6).
        """
        document = self.to_document()
        for section in ("global_variables", "connections"):
            for item in document.get(section, []) or []:
                for variable in item.get("variables", []) or []:
                    if isinstance(variable, dict) and variable.get("secret"):
                        variable["value"] = ""

        text, _ = serialize_document(document)
        target = path.expanduser()
        ensure_dir(target.parent, 0o700)
        target.write_text(text, encoding="utf-8")
        target.chmod(0o600)

    def import_subtree(self, path: Path, parent: str | None = None) -> ImportReport:
        """Merge an exported subtree with fresh ids under *parent*."""
        if parent is not None:
            parent_entity = self._config.tree.get(parent)
            if not isinstance(parent_entity, Group):
                raise TreeError(f"parent {parent} is not a group", path=parent, code="parent-kind")

        text = path.expanduser().read_text(encoding="utf-8")
        document, warnings = load_document(text)
        raw = document.get("connections", [])
        if not isinstance(raw, list):
            raise ValidationError("connections", "type", "expected a list")

        id_map = {item["id"]: new_id() for item in raw}
        entities: list[Entity] = []
        for item in raw:
            data = dict(item)
            data["id"] = id_map[item["id"]]
            old_parent = item.get("parent")
            data["parent"] = parent if old_parent is None else id_map.get(old_parent)
            if data.get("kind") == "group":
                entities.append(Group.from_dict(data))
            else:
                entities.append(Connection.from_dict(data))

        imported: list[str] = []
        with self.transaction():
            # Add in parent-before-child order: documents may list a child
            # before its parent (the Old PAC Manager converter interleaves by legacy
            # key order), and Tree.add requires an existing parent.
            pending = list(entities)
            while pending:
                progressed = False
                remaining: list[Entity] = []
                for entity in pending:
                    if entity.parent is None or entity.parent in self._config.tree.entities:
                        self._config.tree.add(entity)
                        imported.append(entity.id)
                        progressed = True
                    else:
                        remaining.append(entity)
                pending = remaining
                if not progressed:
                    stuck = ", ".join(e.id for e in pending)
                    raise TreeError(
                        f"entities have unknown parents: {stuck}",
                        path=pending[0].id,
                        code="not-found",
                    )
            # Imported documents may carry cluster_ids for clusters that were
            # not (or not yet) merged; reconcile after the ids are final.
            self.sync_cluster_members()
        return ImportReport(imported=tuple(imported), warnings=tuple(warnings), id_map=id_map)


__all__ = [
    "BACKUP_COUNT",
    "ConfigStore",
    "ImportReport",
    "LoadResult",
    "PACConfig",
]
