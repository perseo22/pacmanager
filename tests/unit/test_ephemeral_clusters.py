"""Unit tests for ephemeral clusters ("Open in Cluster").

An ephemeral cluster is an in-memory grouping created when the user opens a
selection in a cluster: it is never written to the config file, it is
resolvable by every consumer that should see both cluster kinds (PCC,
broadcast, the sidebar), and it disappears once its last member session
closes.

GTK-free: the lifecycle runs through ``SessionManager._emit`` with injected
records, and broadcast through ``ClusterCoordinator`` with stub sessions.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from pac_manager.core.broadcast import ClusterCoordinator
from pac_manager.core.config import ConfigStore
from pac_manager.core.model import Cluster, Connection, ConnectionType
from pac_manager.sessions import SessionManager, SessionRecord


@pytest.fixture
def store(tmp_path: Path) -> ConfigStore:
    s = ConfigStore(tmp_path / "pac.yml")
    s.load()
    yield s
    s.close()


def _record(session_id: str, connection_id: str) -> SessionRecord:
    return SessionRecord(
        session_id=session_id,
        connection_id=connection_id,
        connection=Connection(id=connection_id, name=f"c-{session_id}", type=ConnectionType.LOCAL),
    )


# ---------------------------------------------------------------------------
# Lifecycle: the group vanishes with its last open session
# ---------------------------------------------------------------------------


def test_last_member_session_end_prunes_the_ephemeral_cluster(store: ConfigStore) -> None:
    """The cluster survives while any member session is open and disappears
    once the last one closes."""
    manager = SessionManager(config_store=store)
    c1, c2 = uuid.uuid4().hex, uuid.uuid4().hex
    ephemeral = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[c1, c2])
    store.add_ephemeral_cluster(ephemeral)

    r1, r2 = _record("s1", c1), _record("s2", c2)
    manager._sessions["s1"] = r1
    manager._sessions["s2"] = r2

    # First member closes; the other is still open, so the group stays.
    manager._sessions.pop("s1")
    manager._emit("ended", r1)
    assert store.ephemeral_clusters == [ephemeral]

    # Last member closes: the ephemeral cluster is gone.
    manager._sessions.pop("s2")
    manager._emit("ended", r2)
    assert store.ephemeral_clusters == []


def test_unrelated_session_end_never_prunes(store: ConfigStore) -> None:
    """A session ending for a connection outside every ephemeral cluster
    leaves the groups alone — including one just created whose sessions have
    not started yet."""
    manager = SessionManager(config_store=store)
    member = uuid.uuid4().hex
    fresh = Cluster(id=uuid.uuid4().hex, name="fresh", members=[member])
    store.add_ephemeral_cluster(fresh)

    outsider = uuid.uuid4().hex
    r = _record("s1", outsider)
    manager._sessions["s1"] = r
    manager._sessions.pop("s1")
    manager._emit("ended", r)

    assert store.ephemeral_clusters == [fresh]


def test_pruning_notifies_ephemeral_subscribers(store: ConfigStore) -> None:
    """The sidebar (and any other listener) learns about the removal through
    the ephemeral subscription, not a config change."""
    manager = SessionManager(config_store=store)
    member = uuid.uuid4().hex
    store.add_ephemeral_cluster(Cluster(id=uuid.uuid4().hex, name="adhoc", members=[member]))
    changes: list[ConfigStore] = []
    store.subscribe_ephemeral(changes.append)

    r = _record("s1", member)
    manager._sessions["s1"] = r
    manager._sessions.pop("s1")
    manager._emit("ended", r)

    assert store.ephemeral_clusters == []
    assert changes == [store]


def test_manager_without_a_config_store_is_a_no_op() -> None:
    """A standalone manager (tests, headless runs) must not crash on end."""
    manager = SessionManager()
    manager._emit("ended", _record("s1", uuid.uuid4().hex))


# ---------------------------------------------------------------------------
# Broadcast: ephemeral groups are first-class broadcast targets
# ---------------------------------------------------------------------------


class _StubClient:
    """Stands in for a running SessionClient.

    A plain class (not SimpleNamespace): BroadcastSession is hashed, and
    SimpleNamespace instances are unhashable.
    """

    is_running = True

    def write(self, _data: bytes) -> None:  # pragma: no cover - not exercised
        pass


def _stub_session(session_id: str, connection_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        session_id=session_id,
        connection_id=connection_id,
        client=_StubClient(),
    )


def test_ephemeral_cluster_members_resolve_for_broadcast(store: ConfigStore) -> None:
    """The coordinator finds an ephemeral cluster's members even though the
    connections carry no saved cluster ids."""
    coordinator = ClusterCoordinator(store)
    c1, c2 = uuid.uuid4().hex, uuid.uuid4().hex
    cluster = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[c1, c2])
    store.add_ephemeral_cluster(cluster)

    assert coordinator._get_cluster_members(cluster.id) == {c1, c2}


def test_restarted_member_session_rejoins_active_ephemeral_broadcast(
    store: ConfigStore,
) -> None:
    """When a member's session restarts while the group still broadcasts, the
    new session rejoins it (the join path merges ephemeral membership)."""
    coordinator = ClusterCoordinator(store)
    c1, c2 = uuid.uuid4().hex, uuid.uuid4().hex
    cluster = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[c1, c2])
    store.add_ephemeral_cluster(cluster)

    coordinator.enable_broadcast(cluster, [_stub_session("s1", c1)])
    assert coordinator.is_broadcasting(cluster.id)

    # c2's session starts: ephemeral membership must pull it into the cluster.
    coordinator.handle_session_added(cluster.id, _stub_session("s2", c2))
    assert coordinator.is_session_broadcasting("s2")


# ---------------------------------------------------------------------------
# Membership changes and active broadcasts stay in sync
# ---------------------------------------------------------------------------


def _stub_client(running: bool = True) -> _StubClient:
    client = _StubClient()
    client.is_running = running  # type: ignore[misc]
    return client


def _stub_session_running(
    session_id: str, connection_id: str, running: bool = True
) -> SimpleNamespace:
    return SimpleNamespace(
        session_id=session_id,
        connection_id=connection_id,
        client=_stub_client(running),
    )


def test_reconcile_active_tracks_removed_added_and_dead_members(store: ConfigStore) -> None:
    """Removing a member drops its session from the broadcast; adding a
    running one pulls it in; a dead session is never added; an empty cluster
    is disabled through the normal state-change callback."""
    c1, c2, c3 = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[c1, c2])
    store.replace_clusters([cluster])
    coordinator = ClusterCoordinator(store)
    states: list[tuple[str, bool]] = []
    coordinator.add_broadcast_callback(lambda cid, active: states.append((cid, active)))

    s1 = _stub_session_running("s1", c1)
    s2 = _stub_session_running("s2", c2)
    s3_dead = _stub_session_running("s3", c3, running=False)
    sessions = [s1, s2, s3_dead]
    coordinator.enable_broadcast(cluster, [s1, s2])
    assert coordinator.is_session_broadcasting("s1")
    assert coordinator.is_session_broadcasting("s2")

    # c2 removed while the broadcast is active: s2 leaves, s1 remains.
    cluster.members = [c1]
    coordinator.reconcile_active(sessions)
    assert coordinator.is_broadcasting(cluster.id)
    assert coordinator.is_session_broadcasting("s1")
    assert not coordinator.is_session_broadcasting("s2")

    # c2 and c3 added: running s2 returns, dead s3 stays out.
    cluster.members = [c1, c2, c3]
    coordinator.reconcile_active(sessions)
    assert coordinator.is_session_broadcasting("s2")
    assert not coordinator.is_session_broadcasting("s3")

    # No running members left (dead s3, no others passed): disable.
    coordinator.reconcile_active([s3_dead])
    assert not coordinator.is_broadcasting(cluster.id)
    assert states == [(cluster.id, True), (cluster.id, False)]


def test_reconcile_active_disables_when_cluster_definition_disappears(store: ConfigStore) -> None:
    c1 = uuid.uuid4().hex
    cluster = Cluster(id=uuid.uuid4().hex, name="prod", members=[c1])
    store.replace_clusters([cluster])
    coordinator = ClusterCoordinator(store)
    s1 = _stub_session_running("s1", c1)
    coordinator.enable_broadcast(cluster, [s1])
    assert coordinator.is_broadcasting(cluster.id)

    store.replace_clusters([])
    coordinator.reconcile_active([s1])
    assert not coordinator.is_broadcasting(cluster.id)
    assert not coordinator.is_session_broadcasting("s1")


def test_reconcile_keeps_existing_owner_when_session_in_two_clusters(store: ConfigStore) -> None:
    """A session belongs to one broadcast at a time; the cluster that already
    owns it wins, and the other cluster is left without that session."""
    c1, c2 = uuid.uuid4().hex, uuid.uuid4().hex
    a = Cluster(id=uuid.uuid4().hex, name="A", members=[c1, c2])
    b = Cluster(id=uuid.uuid4().hex, name="B", members=[c1, c2])
    store.replace_clusters([a, b])
    coordinator = ClusterCoordinator(store)
    s1 = _stub_session_running("s1", c1)
    s2 = _stub_session_running("s2", c2)
    coordinator.enable_broadcast(a, [s1, s2])
    coordinator.enable_broadcast(b, [s1, s2])  # no eligible sessions: no-op

    assert coordinator.get_cluster_for_session("s1") == a.id
    assert not coordinator.is_broadcasting(b.id)

    coordinator.reconcile_active([s1, s2])
    assert coordinator.get_cluster_for_session("s1") == a.id
    assert coordinator.get_cluster_for_session("s2") == a.id
    assert coordinator.is_broadcasting(a.id)
    assert not coordinator.is_broadcasting(b.id)


def test_enable_broadcast_never_steals_session_owned_by_other_cluster(store: ConfigStore) -> None:
    c1 = uuid.uuid4().hex
    a = Cluster(id=uuid.uuid4().hex, name="A", members=[c1])
    b = Cluster(id=uuid.uuid4().hex, name="B", members=[c1])
    store.replace_clusters([a, b])
    coordinator = ClusterCoordinator(store)
    s1 = _stub_session_running("s1", c1)
    coordinator.enable_broadcast(a, [s1])

    coordinator.enable_broadcast(b, [s1])

    assert coordinator.is_broadcasting(a.id)
    assert not coordinator.is_broadcasting(b.id)
    assert coordinator.get_cluster_for_session("s1") == a.id


def test_session_manager_reconciles_active_broadcast_on_membership_edits(
    store: ConfigStore,
) -> None:
    """ConfigStore membership changes reach the manager's subscription:
    unassigning a running member stops mirroring to it, reassigning restores
    it, and deleting the last member disables the broadcast."""
    c1, c2 = uuid.uuid4().hex, uuid.uuid4().hex
    cid = uuid.uuid4().hex
    store.replace_clusters([Cluster(id=cid, name="prod", members=[c1, c2])])
    store.add_connection(
        Connection(id=c1, name="one", type=ConnectionType.LOCAL, cluster_ids=[cid])
    )
    store.add_connection(
        Connection(id=c2, name="two", type=ConnectionType.LOCAL, cluster_ids=[cid])
    )
    manager = SessionManager(config_store=store)
    s1 = _stub_session_running("s1", c1)
    s2 = _stub_session_running("s2", c2)
    manager._sessions["s1"] = s1  # type: ignore[assignment]
    manager._sessions["s2"] = s2  # type: ignore[assignment]
    coordinator = manager.cluster_coordinator
    cluster = store.config.clusters[0]
    coordinator.enable_broadcast(cluster, [s1, s2])

    store.set_connection_clusters(c2, [])
    assert coordinator.is_broadcasting(cid)
    assert coordinator.is_session_broadcasting("s1")
    assert not coordinator.is_session_broadcasting("s2")

    store.set_connection_clusters(c2, [cid])
    assert coordinator.is_session_broadcasting("s2")

    store.delete(c1)
    assert coordinator.is_broadcasting(cid)
    assert not coordinator.is_session_broadcasting("s1")
    assert coordinator.is_session_broadcasting("s2")

    store.delete(c2)
    assert not coordinator.is_broadcasting(cid)


def test_pruning_ephemeral_cluster_disables_its_active_broadcast(store: ConfigStore) -> None:
    c1, c2 = uuid.uuid4().hex, uuid.uuid4().hex
    ephemeral = Cluster(id=uuid.uuid4().hex, name="adhoc", members=[c1, c2])
    store.add_ephemeral_cluster(ephemeral)
    manager = SessionManager(config_store=store)
    s1 = _stub_session_running("s1", c1)
    s2 = _stub_session_running("s2", c2)
    manager._sessions["s1"] = s1  # type: ignore[assignment]
    manager._sessions["s2"] = s2  # type: ignore[assignment]
    coordinator = manager.cluster_coordinator
    coordinator.enable_broadcast(ephemeral, [s1, s2])
    assert coordinator.is_broadcasting(ephemeral.id)

    store.prune_ephemeral_for(c1, set())

    assert store.ephemeral_clusters == []
    assert not coordinator.is_broadcasting(ephemeral.id)
    assert not coordinator.is_session_broadcasting("s1")


def test_execute_reconnect_preserves_saved_cluster_context(store: ConfigStore) -> None:
    """Reconnect passes the session's saved cluster id again (cluster
    variables stay applied), but drops an id whose cluster was deleted."""
    from unittest.mock import patch

    conn = Connection(id=uuid.uuid4().hex, name="one", type=ConnectionType.LOCAL)
    cid = uuid.uuid4().hex
    store.replace_clusters([Cluster(id=cid, name="prod", members=[conn.id])])
    manager = SessionManager(config_store=store)
    record = SessionRecord(
        session_id="s1",
        connection_id=conn.id,
        connection=conn,
        profile=SimpleNamespace(cluster_id=cid, variables={}),  # type: ignore[arg-type]
    )
    manager._sessions["s1"] = record

    with patch.object(manager, "open_connection", return_value=None) as mock_open:
        assert manager._execute_reconnect("s1") is False
    assert mock_open.call_args.kwargs["cluster_id"] == cid

    store.replace_clusters([])
    with patch.object(manager, "open_connection", return_value=None) as mock_open:
        assert manager._execute_reconnect("s1") is False
    assert mock_open.call_args.kwargs["cluster_id"] is None
