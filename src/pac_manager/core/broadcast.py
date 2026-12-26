"""Cluster broadcast coordination (P7-05).

Provides ClusterCoordinator: manages broadcast input across cluster members.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pac_manager.core.model import Cluster
    from pac_manager.sessions import SessionRecord

log = logging.getLogger(__name__)


@dataclass(frozen=True, unsafe_hash=True)
class BroadcastSession:
    """A session participating in broadcast.

    ``client`` is ``compare=False``: it is excluded from ``__eq__`` and
    ``__hash__``. The real :class:`~pac_manager.backends.client.SessionClient`
    is a plain ``@dataclass`` and therefore unhashable (``__hash__ = None``),
    so hashing it — which the member *set* does on every ``add`` — raised
    ``TypeError: unhashable type: 'SessionClient'`` and silently broke
    broadcast for every real session. A member is identified by its
    ``session_id``; the client is an opaque payload carried alongside.
    """

    session_id: str
    client: Any = field(compare=False, repr=False)  # SessionClient
    cluster_id: str
    connection_id: str


class ClusterCoordinator:
    """Coordinates broadcast input across cluster members.

    When broadcast is enabled for a cluster, all keystrokes typed in any
    member session are mirrored to all other member sessions.
    """

    def __init__(self, config_store: Any = None) -> None:
        self._config_store = config_store
        # cluster_id -> set of BroadcastSession
        self._active_clusters: dict[str, set[BroadcastSession]] = {}
        # session_id -> cluster_id (for quick lookup)
        self._session_to_cluster: dict[str, str] = {}
        # Callbacks for UI updates (badge, header). A list, not a single
        # callable: with the shared application-level session manager
        # (P2-12) every open window must hear about a broadcast change.
        self._broadcast_callbacks: list[Callable[[str, bool], None]] = []

    @property
    def active_clusters(self) -> set[str]:
        """Return set of cluster IDs that have broadcast enabled."""
        return set(self._active_clusters.keys())

    def is_broadcasting(self, cluster_id: str) -> bool:
        """Check if broadcast is active for a cluster."""
        return cluster_id in self._active_clusters

    def is_session_broadcasting(self, session_id: str) -> bool:
        """Check if a session is currently broadcasting."""
        return session_id in self._session_to_cluster

    def get_cluster_for_session(self, session_id: str) -> str | None:
        """Get the cluster ID for a session if it's broadcasting."""
        return self._session_to_cluster.get(session_id)

    def set_broadcast_callback(self, callback: Callable[[str, bool], None]) -> None:
        """Replace the broadcast-state callback with a single one.

        Kept for compatibility; new code should use
        :meth:`add_broadcast_callback` so several windows can listen.
        """
        self._broadcast_callbacks.clear()
        self.add_broadcast_callback(callback)

    def add_broadcast_callback(self, callback: Callable[[str, bool], None]) -> None:
        """Register a callback for broadcast state changes (idempotent)."""
        if callback not in self._broadcast_callbacks:
            self._broadcast_callbacks.append(callback)

    def remove_broadcast_callback(self, callback: Callable[[str, bool], None]) -> None:
        """Unregister a previously added callback (no-op if absent)."""
        with contextlib.suppress(ValueError):
            self._broadcast_callbacks.remove(callback)

    def _notify_broadcast_changed(self, cluster_id: str, is_active: bool) -> None:
        """Fan a broadcast state change out to every registered listener."""
        for callback in list(self._broadcast_callbacks):
            try:
                callback(cluster_id, is_active)
            except Exception:
                log.exception("broadcast callback failed for cluster %s", cluster_id)

    def enable_broadcast(
        self,
        cluster: Cluster,
        sessions: list[SessionRecord],
    ) -> None:
        """Enable broadcast for a cluster with the given sessions."""
        if cluster.id in self._active_clusters:
            log.warning("Broadcast already enabled for cluster %s", cluster.id)
            return

        # Build the set of sessions for this cluster
        broadcast_sessions = set()
        for record in sessions:
            if (
                record.connection_id in cluster.members
                and record.client
                and record.client.is_running
            ):
                bs = BroadcastSession(
                    session_id=record.session_id,
                    client=record.client,
                    cluster_id=cluster.id,
                    connection_id=record.connection_id,
                )
                broadcast_sessions.add(bs)
                self._session_to_cluster[record.session_id] = cluster.id

        if not broadcast_sessions:
            log.warning("No active sessions for cluster %s members", cluster.id)
            return

        self._active_clusters[cluster.id] = broadcast_sessions
        log.info(
            "Enabled broadcast for cluster %s with %d sessions",
            cluster.id,
            len(broadcast_sessions),
        )

        self._notify_broadcast_changed(cluster.id, True)

    def disable_broadcast(self, cluster_id: str) -> None:
        """Disable broadcast for a cluster."""
        if cluster_id not in self._active_clusters:
            log.warning("Broadcast not enabled for cluster %s", cluster_id)
            return

        # Remove session mappings
        for bs in self._active_clusters[cluster_id]:
            self._session_to_cluster.pop(bs.session_id, None)

        del self._active_clusters[cluster_id]
        log.info("Disabled broadcast for cluster %s", cluster_id)

        self._notify_broadcast_changed(cluster_id, False)

    def toggle_broadcast(
        self,
        cluster: Cluster,
        sessions: list[SessionRecord],
    ) -> bool:
        """Toggle broadcast for a cluster. Returns new state (True=enabled)."""
        if cluster.id in self._active_clusters:
            self.disable_broadcast(cluster.id)
            return False
        else:
            self.enable_broadcast(cluster, sessions)
            return True

    def broadcast_input(self, source_session_id: str, data: bytes) -> None:
        """Broadcast input from one session to all others in the same cluster.

        This is called when a session receives user input (not program output).
        The loop guard ensures we don't re-broadcast received output.
        """
        cluster_id = self._session_to_cluster.get(source_session_id)
        if not cluster_id:
            return  # Not a broadcasting session

        cluster_sessions = self._active_clusters.get(cluster_id)
        if not cluster_sessions:
            return

        # Send to all OTHER sessions in the cluster
        for bs in cluster_sessions:
            if bs.session_id != source_session_id:
                try:
                    bs.client.write(data)
                except Exception as e:
                    log.error(
                        "Failed to broadcast to session %s: %s",
                        bs.session_id,
                        e,
                    )

    def handle_session_ended(self, session_id: str) -> None:
        """Handle a session ending (clean up from broadcast)."""
        cluster_id = self._session_to_cluster.pop(session_id, None)
        if cluster_id and cluster_id in self._active_clusters:
            # Remove the session from the cluster
            self._active_clusters[cluster_id] = {
                bs for bs in self._active_clusters[cluster_id] if bs.session_id != session_id
            }
            # If no more sessions, disable broadcast for this cluster
            if not self._active_clusters[cluster_id]:
                self.disable_broadcast(cluster_id)

    def handle_session_added(
        self,
        cluster_id: str,
        record: SessionRecord,
    ) -> None:
        """Handle a new session being added to an active broadcast cluster."""
        if cluster_id not in self._active_clusters:
            return

        if (
            record.connection_id in self._get_cluster_members(cluster_id)
            and record.client
            and record.client.is_running
        ):
            bs = BroadcastSession(
                session_id=record.session_id,
                client=record.client,
                cluster_id=cluster_id,
                connection_id=record.connection_id,
            )
            self._active_clusters[cluster_id].add(bs)
            self._session_to_cluster[record.session_id] = cluster_id
            log.info(
                "Added session %s to broadcast cluster %s",
                record.session_id,
                cluster_id,
            )

    def _get_cluster_members(self, cluster_id: str) -> set[str]:
        """Get member connection IDs for a cluster (saved or ephemeral)."""
        if self._config_store is None:
            return set()
        # all_clusters includes ephemeral clusters (Open in Cluster); fall back
        # to the saved list if the store predates that.
        clusters = getattr(self._config_store, "all_clusters", None)
        if clusters is None:
            clusters = self._config_store.config.clusters
        cluster = None
        for c in clusters:
            if c.id == cluster_id:
                cluster = c
                break
        if cluster is None:
            return set()
        return set(cluster.members)

    def get_active_sessions(self, cluster_id: str) -> list[str]:
        """Get list of active session IDs for a cluster."""
        if cluster_id not in self._active_clusters:
            return []
        return [bs.session_id for bs in self._active_clusters[cluster_id]]
