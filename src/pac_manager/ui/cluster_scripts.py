"""Shared cluster-script expansion and sending (P7-04).

Cluster scripts are expanded per member session and written to the session's
stdin.  Two callers share this code so both expand commands identically:

* the Power Cluster Controller window (manual "run script"), and
* the main window's "send on open" auto-send when a cluster is opened.

Expansion follows plan §9.1/§9.2: connection variables, global variables,
the process environment and the literal tokens (``<HOST>``, ``<USER>``, …)
are available inside cluster scripts.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.core.model import ClusterScript
    from pac_manager.sessions import SessionRecord

log = logging.getLogger(__name__)


def expand_script_command(
    command: str, session: SessionRecord, config_store: ConfigStore | None
) -> str:
    """Expand the variable tokens in *command* for one member *session*."""
    from pac_manager.core.variables import ExpansionContext, expand

    # Use the session's effective variables (connection > group > cluster >
    # global, including the cluster context the tab was opened through) when
    # an effective profile is attached; fall back to connection + global
    # variables for lightweight records without one.
    profile = getattr(session, "profile", None)
    if profile is not None:
        variables_dict = dict(profile.variables)
    else:
        variables_dict = (
            {var.name: var.value for var in session.connection.variables}
            if session.connection.variables
            else {}
        )
    globals_dict: dict[str, str] = {}
    if config_store is not None:
        globals_dict = {var.name: var.value for var in config_store.config.global_variables}

    literals = {
        "UUID": session.connection.id,
        "TITLE": session.connection.name,
        "HOST": session.connection.host or "",
        "USER": session.connection.user or "",
        "TYPE": session.connection.type.value,
    }

    ctx = ExpansionContext(
        variables=variables_dict,
        globals=globals_dict,
        environ=dict(os.environ),
        literals=literals,
        interactive=True,
        cmd_runner=None,
    )
    return expand(command, ctx)


def send_script_to_session(
    script: ClusterScript, session: SessionRecord, config_store: ConfigStore | None
) -> bool:
    """Write *script* (expanded for *session*) to the session's stdin.

    Returns False when the session has no running client (external clients
    and ended sessions cannot receive typed input).
    """
    if session.client is None or not session.client.is_running:
        return False
    expanded = expand_script_command(script.command, session, config_store)
    if not expanded.endswith("\n"):
        expanded += "\n"
    try:
        session.client.write(expanded.encode("utf-8"))
    except Exception:
        log.exception(
            "failed to send cluster script %r to session %s", script.name, session.session_id
        )
        return False
    return True


def send_scripts_to_sessions(
    scripts: list[ClusterScript],
    sessions: list[SessionRecord],
    config_store: ConfigStore | None,
) -> int:
    """Send every *script* to every running *session*; returns the send count."""
    sent = 0
    for script in scripts:
        for session in sessions:
            if send_script_to_session(script, session, config_store):
                sent += 1
    return sent
