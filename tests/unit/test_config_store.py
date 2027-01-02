"""Tests for crash-safe configuration storage (plan P1-04)."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from pac_manager.core.config import (
    BACKUP_COUNT,
    ConfigStore,
    ImportReport,
    LoadResult,
    PACConfig,
    _carry_extensions,
)
from pac_manager.core.errors import (
    ConfigConflictError,
    ConfigError,
    ConfigLockError,
    TreeError,
    ValidationError,
    ValidationIssue,
)
from pac_manager.core.model import (
    Connection,
    Group,
    Settings,
    SidebarPosition,
    Variable,
)
from pac_manager.core.schema import default_document, default_meta, serialize_document
from pac_manager.core.tree import DeleteReport


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


G1 = uid(1)
C1 = uid(11)
C2 = uid(12)
C3 = uid(13)


def conn(
    id_: str = C1,
    name: str = "alpha",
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


def group(
    id_: str = G1,
    name: str = "Production",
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


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "pac.yml"


def test_default_path_uses_the_isolated_environment() -> None:
    store = ConfigStore()
    assert str(store.path).endswith("pac-manager/pac.yml")


def test_pac_config_defaults() -> None:
    config = PACConfig()
    assert config.settings == Settings()
    assert config.global_variables == []
    assert config.macros == []
    assert config.clusters == []
    assert len(config.tree) == 0
    assert config.meta == default_meta()


def test_load_missing_file_starts_empty_and_writes_nothing(path: Path) -> None:
    store = ConfigStore(path)
    result = store.load()

    assert isinstance(result, LoadResult)
    assert result.created is True
    assert result.path == path
    assert result.config.settings == Settings()
    assert len(result.config.tree) == 0
    assert result.warnings == ()
    assert not path.exists()
    assert store.lock_path.exists()
    store.close()


def test_legacy_config_without_sidebar_position_defaults_left(path: Path) -> None:
    document = default_document()
    del document["settings"]["ui"]["window"]["sidebar_position"]
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    store = ConfigStore(path)
    result = store.load()
    assert result.config.settings.ui.window.sidebar_position is SidebarPosition.LEFT
    store.close()


def test_save_creates_private_file_and_round_trips(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    store.add_group(group())
    store.add_connection(conn(parent=G1))
    store.save()

    assert path.exists()
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert os.stat(store.lock_path).st_mode & 0o777 == 0o600

    store.close()
    reloaded = ConfigStore(path)
    result = reloaded.load()
    assert result.created is False
    assert [entity.name for entity in result.config.tree] == ["Production", "alpha"]
    assert result.config.tree.get(C1).parent == G1
    assert result.config.meta["created"] is not None
    assert result.config.meta["modified"] is not None
    reloaded.close()


def test_save_updates_timestamps_and_keeps_created(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    store.save()
    created = store.config.meta["created"]
    first_modified = store.config.meta["modified"]
    assert created == first_modified
    store.add_connection(conn())
    store.save()
    assert store.config.meta["created"] == created
    assert store.config.meta["modified"] is not None
    store.close()


def test_simulated_crash_before_replace_leaves_original_intact(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ConfigStore(path)
    store.load()
    store.add_connection(conn())
    store.save()
    original = path.read_text(encoding="utf-8")

    store.add_connection(conn(C2, "beta", position=1))

    def boom(temp: Path, target: Path) -> None:
        raise OSError("simulated crash before replace")

    monkeypatch.setattr(store, "_atomic_replace", boom)
    with pytest.raises(OSError):
        store.save()

    assert path.read_text(encoding="utf-8") == original
    store.close()


def test_backups_rotate_and_keep_only_three(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    for index in range(5):
        store.add_connection(conn(uid(100 + index), f"item{index}", position=index))
        store.save()

    for index in range(BACKUP_COUNT + 1):
        backup = Path(str(path) + (".bak" if index == 0 else f".bak.{index}"))
        assert backup.exists()
        assert backup.stat().st_mode & 0o777 == 0o600
    assert not Path(str(path) + ".bak.4").exists()

    counts = []
    for index in range(BACKUP_COUNT + 1):
        backup = Path(str(path) + (".bak" if index == 0 else f".bak.{index}"))
        counts.append(len(yaml.safe_load(backup.read_text(encoding="utf-8"))["connections"]))
    # .bak is the previous save, .bak.3 the oldest retained.
    assert counts == [4, 3, 2, 1]
    store.close()


def test_concurrent_lock_fails_cleanly_then_succeeds_after_release(path: Path) -> None:
    first = ConfigStore(path)
    first.load()

    second = ConfigStore(path)
    with pytest.raises(ConfigLockError):
        second.load()

    first.close()
    second.load()
    second.close()


def test_load_recovers_from_backup_and_quarantines_primary(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    store.add_connection(conn())
    store.save()
    store.save()
    store.close()

    path.write_text("[not yaml", encoding="utf-8")

    recovered = ConfigStore(path)
    result = recovered.load()

    assert result.recovered_from == Path(str(path) + ".bak")
    assert result.corrupt is not None
    assert result.corrupt.exists()
    assert not path.exists()
    assert result.config.tree.get(C1).name == "alpha"
    assert [warning.code for warning in result.warnings] == ["recovered"]
    recovered.close()


def test_load_falls_back_through_backup_chain(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    for index in range(3):
        store.add_connection(conn(uid(100 + index), f"item{index}", position=index))
        store.save()
    store.close()

    path.write_text("[", encoding="utf-8")
    Path(str(path) + ".bak").write_text("[", encoding="utf-8")

    recovered = ConfigStore(path)
    result = recovered.load()
    assert result.recovered_from == Path(str(path) + ".bak.1")
    assert len(result.config.tree) == 1
    recovered.close()


def test_load_with_every_source_corrupt_starts_empty_and_quarantines(path: Path) -> None:
    path.write_text("[", encoding="utf-8")
    Path(str(path) + ".bak").write_text("[", encoding="utf-8")

    store = ConfigStore(path)
    result = store.load()

    assert result.created is True
    assert result.config.settings == Settings()
    assert result.corrupt is not None
    assert result.corrupt.exists()
    assert [warning.code for warning in result.warnings] == ["corrupt"]
    assert not path.exists()
    store.close()


def test_invalid_entity_in_primary_triggers_recovery(path: Path) -> None:
    document = default_document()
    document["connections"] = [{"kind": "connection", "id": "not-a-uuid", "name": "bad"}]
    path.write_text(serialize_document(document)[0], encoding="utf-8")
    Path(str(path) + ".bak").write_text(serialize_document(default_document())[0], encoding="utf-8")

    store = ConfigStore(path)
    result = store.load()
    assert result.recovered_from == Path(str(path) + ".bak")
    assert len(result.config.tree) == 0
    store.close()


def test_external_modification_is_detected_and_force_overwrites(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    store.add_connection(conn())
    store.save()

    store.add_connection(conn(C2, "beta", position=1))
    path.write_text(path.read_text(encoding="utf-8") + "# external edit\n", encoding="utf-8")

    with pytest.raises(ConfigConflictError):
        store.save()

    store.save(force=True)
    text = path.read_text(encoding="utf-8")
    assert "# external edit" not in text
    assert "beta" in text
    store.close()


def test_externally_created_file_conflicts_with_an_empty_load(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    path.write_text("version: 5\n", encoding="utf-8")
    with pytest.raises(ConfigConflictError):
        store.save()
    store.close()


def test_unreadable_primary_raises_config_error(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ConfigStore(path)
    store.load()
    store.save()

    def deny(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(ConfigError):
        store.load()
    store.close()


def test_transaction_batches_one_notification_and_rolls_back(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    notifications: list[bool] = []
    unsubscribe = store.subscribe(lambda _store: notifications.append(True))

    with store.transaction():
        store.add_connection(conn())
        with store.transaction():
            store.add_connection(conn(C2, "beta", position=1))

    assert len(store.tree) == 2
    assert notifications == [True]
    assert store.dirty is True

    with pytest.raises(RuntimeError), store.transaction():
        store.add_connection(conn(C3, "gamma", position=2))
        raise RuntimeError("rollback")

    assert len(store.tree) == 2
    assert C3 not in store.tree
    assert notifications == [True]

    unsubscribe()
    store.add_connection(conn(C3, "gamma", position=2))
    assert notifications == [True]
    store.close()


def test_mutations_delegate_to_the_tree_and_notify(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    notifications: list[bool] = []
    store.subscribe(lambda _store: notifications.append(True))

    store.add_group(group())
    store.add_connection(conn(parent=G1))
    store.add_connection(conn(C2, "beta", parent=G1, position=1))

    store.move(C1, None, 0)
    assert store.tree.get(C1).parent is None

    clone = store.duplicate(G1)
    assert store.tree.get(clone).name == "Production (copy)"

    report = store.delete(C1)
    assert isinstance(report, DeleteReport)
    assert C1 not in store.tree

    assert [entity.name for entity in store.find("beta")] == ["beta", "beta (copy)"]
    assert store.validate() == []
    assert notifications
    assert store.dirty is True
    store.close()


def test_validate_reports_orphans() -> None:
    store = ConfigStore()
    store.load()
    store.add_connection(conn())
    store.tree.get(C1).parent = uid(999)
    issues = store.validate()
    assert [issue.code for issue in issues] == ["orphan"]
    store.close()


def test_extensions_are_preserved_across_load_and_save(path: Path) -> None:
    document = default_document()
    document["x-top"] = {"b": 2, "a": 1}
    document["meta"]["x-meta"] = True
    document["settings"]["terminal"]["x-term"] = "keep"
    document["connections"] = [
        {
            "kind": "group",
            "id": G1,
            "name": "Production",
            "variables": [{"name": "TOKEN", "value": "v", "x-var": 1}],
            "x-entity": "group-extension",
        }
    ]
    path.write_text(serialize_document(document)[0], encoding="utf-8")

    store = ConfigStore(path)
    store.load()
    store.save()
    store.close()

    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["x-top"] == {"a": 1, "b": 2}
    assert saved["meta"]["x-meta"] is True
    assert saved["settings"]["terminal"]["x-term"] == "keep"
    assert saved["connections"][0]["x-entity"] == "group-extension"
    assert saved["connections"][0]["variables"][0]["x-var"] == 1


def test_export_subtree_blanks_secret_values_and_import_remaps_ids(
    path: Path, tmp_path: Path
) -> None:
    store = ConfigStore(path)
    store.load()
    store.add_group(
        group(
            variables=[
                Variable("TOKEN", "s3cr3t", secret=True),
                Variable("PUBLIC", "visible"),
            ]
        )
    )
    store.add_connection(conn(parent=G1, variables=[Variable("PASS", "pw", secret=True)]))

    export_path = tmp_path / "export.yml"
    store.export_subtree(G1, export_path)
    text = export_path.read_text(encoding="utf-8")
    assert "s3cr3t" not in text
    assert "pw" not in text
    assert "visible" in text
    assert "secret: true" in text
    assert export_path.stat().st_mode & 0o777 == 0o600

    target = group(uid(50), "Imported")
    store.add_group(target)
    report = store.import_subtree(export_path, parent=target.id)

    assert isinstance(report, ImportReport)
    assert len(report.imported) == 2
    imported_group = next(
        entity
        for entity in store.tree.children(target.id)
        if isinstance(entity, Group) and entity.name == "Production"
    )
    assert imported_group.id != G1
    children = store.tree.children(imported_group.id)
    assert [child.name for child in children] == ["alpha"]
    assert all(variable.value == "" for variable in children[0].variables if variable.secret)
    store.close()


def test_import_subtree_rejects_a_non_group_parent(path: Path, tmp_path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    store.add_connection(conn())
    export_path = tmp_path / "export.yml"
    store.export_subtree(C1, export_path)

    with pytest.raises(TreeError):
        store.import_subtree(export_path, parent=C1)
    store.close()


def test_import_subtree_rejects_invalid_connections_shape(path: Path, tmp_path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    bad = tmp_path / "bad.yml"
    bad.write_text("version: 5\nconnections: nope\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        store.import_subtree(bad)
    store.close()


def test_load_merges_settings_defaults(path: Path) -> None:
    path.write_text("version: 5\nsettings:\n  terminal:\n    font: Fira\n", encoding="utf-8")
    store = ConfigStore(path)
    result = store.load()
    assert result.config.settings.terminal.font == "Fira"
    assert result.config.settings.terminal.scrollback == 10000
    store.close()


def test_warnings_from_unknown_keys_are_reported(path: Path) -> None:
    path.write_text("version: 5\nbogus: 1\n", encoding="utf-8")
    store = ConfigStore(path)
    result = store.load()
    assert [warning.path for warning in result.warnings] == ["bogus"]
    assert store.warnings == result.warnings
    store.close()


def test_quarantine_names_are_unique(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ConfigStore(path)
    store.load()
    store.close()
    path.write_text("[", encoding="utf-8")
    existing = path.with_name(f"{path.name}.corrupt-20260101T000000Z")
    existing.write_text("old", encoding="utf-8")

    class FixedDatetime:
        @staticmethod
        def now(tz: object = None) -> Any:
            return datetime(2026, 1, 1, tzinfo=UTC)

    import pac_manager.core.config as config_module

    monkeypatch.setattr(config_module, "datetime", FixedDatetime)
    result = store.load()
    assert result.corrupt == path.with_name(f"{path.name}.corrupt-20260101T000000Z-1")
    store.close()


def test_validation_issue_is_stored_on_the_warning_list() -> None:
    issue = ValidationIssue("document", "corrupt", "bad", "error")
    assert issue.severity == "error"
    assert issue.to_dict()["code"] == "corrupt"


def test_context_manager_and_path_override(tmp_path: Path) -> None:
    other = tmp_path / "other.yml"
    with ConfigStore() as store:
        result = store.load(other)
        assert result.path == other
        store.save()

    reopened = ConfigStore(other)
    reopened.load()
    reopened.close()


def test_unsubscribe_is_idempotent_and_subscriber_errors_are_isolated(path: Path) -> None:
    store = ConfigStore(path)
    store.load()
    notifications: list[bool] = []

    def explode(_store: ConfigStore) -> None:
        raise RuntimeError("subscriber failure")

    unsubscribe_explode = store.subscribe(explode)
    unsubscribe = store.subscribe(lambda _store: notifications.append(True))

    store.add_connection(conn())
    assert notifications == [True]
    unsubscribe()
    unsubscribe()
    unsubscribe_explode()
    store.close()


def test_validate_reports_entity_validation_problems() -> None:
    store = ConfigStore()
    store.load()
    store.add_connection(conn())
    store.tree.get(C1).name = ""
    issues = store.validate()
    assert [(issue.path, issue.code) for issue in issues] == [("name", "required")]
    store.close()


def test_carry_extensions_helper_branches() -> None:
    assert _carry_extensions({"a": 1}, {"b": 2}) == {"a": 1}
    assert _carry_extensions([], [{"x-extra": 1}]) == []
    assert _carry_extensions({"a": {"b": 1}}, {"a": {"x-extra": 2}}) == {
        "a": {"b": 1, "x-extra": 2}
    }


def test_fsync_dir_ignores_missing_directories() -> None:
    ConfigStore._fsync_dir(Path("/nonexistent/pac-manager-directory"))


def test_import_subtree_rejects_a_non_list_connections_value(
    path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pac_manager.core.config as config_module

    store = ConfigStore(path)
    store.load()
    bad = tmp_path / "bad.yml"
    bad.write_text("version: 5\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "load_document", lambda _text: ({"connections": "nope"}, []))
    with pytest.raises(ValidationError):
        store.import_subtree(bad)
    store.close()


def test_quarantine_failure_is_reported(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import pac_manager.core.config as config_module

    store = ConfigStore(path)
    store.load()
    path.write_text("[", encoding="utf-8")

    def deny_replace(_src: object, _dst: object) -> None:
        raise PermissionError("cannot rename")

    monkeypatch.setattr(config_module.os, "replace", deny_replace)
    with pytest.raises(ConfigError):
        store.load()
    store.close()


def test_to_document_tolerates_a_sparse_baseline() -> None:
    store = ConfigStore()
    store.load()
    store._baseline = {}
    document = store.to_document()
    assert document["version"] == 5
    assert document["connections"] == []
    store.close()


def test_import_subtree_handles_child_before_parent(tmp_path: Path) -> None:
    """A document listing a connection before its group must still import:
    import_subtree adds in parent-before-child order (Tree.add requires an
    existing parent)."""
    import uuid

    import yaml

    from pac_manager.core.config import ConfigStore
    from pac_manager.core.schema import default_document

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()

    gid = uuid.uuid4().hex
    cid = uuid.uuid4().hex
    document = default_document()
    document["connections"] = [
        {"kind": "connection", "id": cid, "name": "child", "parent": gid},
        {"kind": "group", "id": gid, "name": "grp", "parent": None},
    ]
    path = tmp_path / "subtree.yml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    report = store.import_subtree(path, None)
    assert len(report.imported) == 2
    entities = list(store.tree.entities.values())
    kinds = sorted(e.kind for e in entities)
    assert kinds == ["connection", "group"]
    group = next(e for e in entities if e.kind == "group")
    conn = next(e for e in entities if e.kind == "connection")
    assert conn.parent == group.id


def test_import_subtree_reports_id_map(tmp_path: Path) -> None:
    """import_subtree exposes document-id -> store-id so callers (the wizard's
    secret persistence) can re-key per-connection data after the merge."""
    import uuid

    import yaml

    from pac_manager.core.config import ConfigStore
    from pac_manager.core.schema import default_document

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    doc = default_document()
    doc["connections"] = [{"kind": "connection", "id": uuid.uuid4().hex, "name": "x"}]
    path = tmp_path / "subtree.yml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")

    report = store.import_subtree(path, None)
    doc_id = doc["connections"][0]["id"]
    assert report.id_map[doc_id] in store.tree.entities
    assert store.tree.entities[report.id_map[doc_id]].name == "x"


def test_cluster_membership_normalizes_both_representations(path: Path) -> None:
    """§5 stores membership twice; loading must union Cluster.members and
    Connection.cluster_ids so PCC/broadcast/editor cannot disagree."""
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    cluster = Cluster(id=uid(21), name="web", members=[C1])
    store.config.clusters.append(cluster)
    store.add_connection(conn(id_=C1, name="alpha"))
    store.add_connection(conn(id_=C2, name="beta", cluster_ids=[cluster.id]))

    assert cluster.members == [C1, C2]
    assert store.tree.get(C2).cluster_ids == [cluster.id]

    # The normalised form survives a save/load round-trip.
    store.save()
    store.close()
    reloaded = ConfigStore(path)
    reloaded.load()
    assert reloaded.config.clusters[0].members == [C1, C2]
    assert reloaded.tree.get(C2).cluster_ids == [cluster.id]
    reloaded.close()


def test_set_connection_clusters_updates_both_representations(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    cluster_a = Cluster(id=uid(21), name="a", members=[C1])
    cluster_b = Cluster(id=uid(22), name="b")
    store.config.clusters.extend([cluster_a, cluster_b])
    store.add_connection(conn(id_=C1, name="alpha"))

    store.set_connection_clusters(C1, [cluster_b.id, cluster_b.id])

    assert store.tree.get(C1).cluster_ids == [cluster_b.id]
    assert cluster_a.members == []
    assert cluster_b.members == [C1]

    with pytest.raises(TreeError):
        store.set_connection_clusters(G1, [])
    store.close()


def test_delete_prunes_cluster_membership(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    cluster = Cluster(id=uid(21), name="web", members=[C1, C2])
    store.config.clusters.append(cluster)
    store.add_connection(conn(id_=C1, name="alpha"))
    store.add_connection(conn(id_=C2, name="beta"))

    store.delete(C1)

    assert cluster.members == [C2]
    assert store.tree.get(C2).cluster_ids == [cluster.id]
    store.close()


def test_duplicate_folds_cluster_membership(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    cluster = Cluster(id=uid(21), name="web")
    store.config.clusters.append(cluster)
    store.add_connection(conn(id_=C1, name="alpha", cluster_ids=[cluster.id]))

    duplicate_id = store.duplicate(C1)

    assert store.tree.get(duplicate_id).cluster_ids == [cluster.id]
    assert cluster.members == [C1, duplicate_id]
    store.close()


# -- ephemeral clusters ("Open in Cluster") ----------------------------------


def test_ephemeral_clusters_are_runtime_only(path: Path) -> None:
    """all_clusters merges saved + ephemeral; the saved config knows neither
    the ephemeral clusters nor any membership references to them."""
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    saved = Cluster(id=uid(31), name="prod")
    store.config.clusters.append(saved)
    ephemeral = Cluster(id=uid(32), name="adhoc", members=[C1])
    store.add_ephemeral_cluster(ephemeral)

    assert store.all_clusters == [saved, ephemeral]
    # Membership stays purely on the ephemeral cluster: nothing is written to
    # the connection (whose cluster_ids the config sync prunes against saved
    # clusters) and nothing enters the serialized document.
    assert store.config.clusters == [saved]
    document = serialize_document(store.to_document())[0]
    assert "adhoc" not in document


def test_add_ephemeral_cluster_notifies_only_ephemeral_subscribers(path: Path) -> None:
    """Ephemeral changes are not config changes: they must not mark the store
    dirty (which would prompt a save) and must not reach regular subscribers."""
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    config_changes: list[ConfigStore] = []
    ephemeral_changes: list[ConfigStore] = []
    store.subscribe(config_changes.append)
    unsubscribe = store.subscribe_ephemeral(ephemeral_changes.append)

    store.add_ephemeral_cluster(Cluster(id=uid(33), name="adhoc"))

    assert config_changes == []
    assert ephemeral_changes == [store]
    assert store.dirty is False

    unsubscribe()
    store.add_ephemeral_cluster(Cluster(id=uid(34), name="adhoc2"))
    assert len(ephemeral_changes) == 1


def test_add_ephemeral_members_appends_dedupes_and_notifies(path: Path) -> None:
    """Joining a live temporary group mutates the cluster only — no
    ``cluster_ids`` write, no config notification — and notifies the
    ephemeral subscribers exactly when membership changed."""
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    store.add_connection(conn(id_=C1, name="alpha"))
    store.add_connection(conn(id_=C2, name="beta"))
    ephemeral = Cluster(id=uid(35), name="adhoc", members=[C1])
    store.add_ephemeral_cluster(ephemeral)

    config_changes: list[ConfigStore] = []
    ephemeral_changes: list[ConfigStore] = []
    store.subscribe(config_changes.append)
    store.subscribe_ephemeral(ephemeral_changes.append)

    assert store.add_ephemeral_members(ephemeral.id, [C2, C1]) is True
    assert ephemeral.members == [C1, C2]  # deduped, existing order preserved
    assert ephemeral_changes == [store]
    # Ephemeral churn is not a config change: no regular notification, so
    # nothing new marks the store dirty (it is already dirty from the two
    # add_connection calls above) and no save is prompted by the join.
    assert config_changes == []
    # The saved config knows neither the group nor any membership reference.
    assert store.config.clusters == []
    assert store.tree.get(C2).cluster_ids == []

    # Re-adding an existing member changes nothing and notifies nobody.
    assert store.add_ephemeral_members(ephemeral.id, [C1]) is True
    assert ephemeral.members == [C1, C2]
    assert len(ephemeral_changes) == 1

    # An unknown cluster id is a no-op False.
    assert store.add_ephemeral_members(uid(36), [C1]) is False
    assert len(ephemeral_changes) == 1
    store.close()


def test_cluster_ids_for_merges_saved_and_ephemeral(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    # The saved cluster must exist before the connection references it, or
    # the add-time membership sync prunes the dangling id.
    store.config.clusters.append(Cluster(id=uid(41), name="prod", members=[C1]))
    store.add_connection(conn(id_=C1, name="alpha", cluster_ids=[uid(41)]))
    store.add_ephemeral_cluster(Cluster(id=uid(42), name="adhoc", members=[C1]))

    assert store.cluster_ids_for(store.tree.get(C1)) == [uid(41), uid(42)]
    # A connection no ephemeral cluster lists keeps just its saved ids.
    store.add_connection(conn(id_=C2, name="beta"))
    assert store.cluster_ids_for(store.tree.get(C2)) == []
    store.close()


def test_prune_ephemeral_for_drops_only_fully_closed_clusters(path: Path) -> None:
    """A cluster disappears when the connection that closed was its last open
    member; clusters with an open member — and unrelated clusters — survive."""
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    closed, still_open, unrelated_member = uid(81), uid(82), uid(83)
    e1 = Cluster(id=uid(51), name="one", members=[closed, still_open])
    e2 = Cluster(id=uid(52), name="two", members=[closed])
    unrelated = Cluster(id=uid(53), name="three", members=[unrelated_member])
    store.ephemeral_clusters = [e1, e2, unrelated]

    # The closed connection's session ended; the others still run.
    removed = store.prune_ephemeral_for(closed, {still_open, unrelated_member})

    assert removed == 1
    assert store.ephemeral_clusters == [e1, unrelated]


def test_prune_ephemeral_for_notifies_only_when_it_removes(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    closed = uid(84)
    store.add_ephemeral_cluster(Cluster(id=uid(61), name="one", members=[closed]))
    ephemeral_changes: list[ConfigStore] = []
    store.subscribe_ephemeral(ephemeral_changes.append)

    assert store.prune_ephemeral_for(closed, set()) == 1
    assert ephemeral_changes == [store]

    # A close that touches no ephemeral member is silent.
    assert store.prune_ephemeral_for(uid(85), set()) == 0
    assert len(ephemeral_changes) == 1


def test_ephemeral_membership_survives_cluster_membership_sync(path: Path) -> None:
    """The dual-membership sync prunes connection.cluster_ids against *saved*
    clusters; an ephemeral id must never leak into cluster_ids (it would be
    pruned and, worse, serialized as a dangling reference)."""
    from pac_manager.core.config import _sync_cluster_memberships
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    store.add_connection(conn(id_=C1, name="alpha"))
    ephemeral = Cluster(id=uid(71), name="adhoc", members=[C1])
    store.add_ephemeral_cluster(ephemeral)

    # Any membership sync (triggered by saved-cluster edits) leaves the
    # connection untouched; the ephemeral link lives on the cluster alone.
    _sync_cluster_memberships(store.config)
    assert store.tree.get(C1).cluster_ids == []
    assert ephemeral.members == [C1]
    assert store.cluster_ids_for(store.tree.get(C1)) == [uid(71)]
    store.close()


def test_replace_clusters_syncs_membership_both_ways_and_notifies_once(path: Path) -> None:
    """Saving the cluster editor's copy rewrites connection.cluster_ids from
    the clusters (add/remove members, drop removed clusters) in one change."""
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    a, b, c = uid(101), uid(102), uid(103)
    dangling = uid(104)
    store.replace_clusters([Cluster(id=a, name="A"), Cluster(id=b, name="B")])
    store.add_connection(conn(id_=C1, name="one", cluster_ids=[a]))
    store.add_connection(conn(id_=C2, name="two", cluster_ids=[b]))
    store.add_connection(conn(id_=C3, name="three"))

    changes: list[ConfigStore] = []
    store.subscribe(changes.append)

    # A: keeps C1, gains C2 + an unknown id; B is removed; C is new for C1.
    store.replace_clusters(
        [
            Cluster(id=a, name="A", members=[C1, C2, dangling, C1]),
            Cluster(id=c, name="C", members=[C1]),
        ]
    )

    clusters = {cluster.id: cluster for cluster in store.config.clusters}
    assert clusters[a].members == [C1, C2, dangling]
    assert clusters[c].members == [C1]
    assert store.tree.get(C1).cluster_ids == [a, c]
    assert store.tree.get(C2).cluster_ids == [a]
    assert store.tree.get(C3).cluster_ids == []
    # A foreign member id is kept so opening the cluster still reports it.
    assert b not in clusters
    assert len(changes) == 1
    assert store.dirty is True
    store.close()


def test_set_connection_clusters_is_authoritative_and_validated(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    a, b = uid(111), uid(112)
    store.replace_clusters([Cluster(id=a, name="A"), Cluster(id=b, name="B")])
    store.add_connection(conn(id_=C1, name="one"))

    store.set_connection_clusters(C1, [a, b, uid(999), a])
    assert store.tree.get(C1).cluster_ids == [a, b]
    assert store.config.clusters[0].members == [C1]
    assert store.config.clusters[1].members == [C1]

    # Assigning to only B removes the A side too.
    store.set_connection_clusters(C1, [b])
    assert store.tree.get(C1).cluster_ids == [b]
    assert store.config.clusters[0].members == []
    assert store.config.clusters[1].members == [C1]
    store.close()


def test_deleting_connection_prunes_cluster_members(path: Path) -> None:
    from pac_manager.core.model import Cluster

    store = ConfigStore(path)
    store.load()
    a = uid(121)
    store.replace_clusters([Cluster(id=a, name="A")])
    store.add_connection(conn(id_=C1, name="one", cluster_ids=[a]))
    store.add_connection(conn(id_=C2, name="two", cluster_ids=[a]))

    store.delete(C1)

    assert store.config.clusters[0].members == [C2]
    store.close()
