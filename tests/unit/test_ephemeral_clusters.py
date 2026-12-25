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
