"""Unit tests for the shared cluster-script expansion/sending helpers (P7-04).

The PCC window and the main window's "send on open" auto-send share
``pac_manager.ui.cluster_scripts``; these cover expansion and the write
contract without GTK or a real session.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

from pac_manager.core.model import ClusterScript, Connection, ConnectionType, Variable
from pac_manager.sessions import SessionRecord
from pac_manager.ui.cluster_scripts import (
    expand_script_command,
    send_script_to_session,
    send_scripts_to_sessions,
)


class FakeClient:
    def __init__(self, running: bool = True) -> None:
        self.is_running = running
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)


def _session(
    *,
    variables: list[Variable] | None = None,
    running: bool = True,
    has_client: bool = True,
) -> SessionRecord:
    connection = Connection(
        id=uuid.uuid4().hex,
        name="web-01",
        type=ConnectionType.SSH,
        host="web.example",
        user="alice",
        variables=variables or [],
    )
    record = SessionRecord(
        session_id=uuid.uuid4().hex,
        connection_id=connection.id,
        connection=connection,
    )
    record.client = FakeClient(running) if has_client else None  # type: ignore[attr-defined]
    return record


def test_expand_script_command_resolves_connection_and_global_tokens() -> None:
    store = SimpleNamespace(config=SimpleNamespace(global_variables=[Variable("APP", "pac")]))
    session = _session(variables=[Variable("PORT", "2222")])
    command = "ssh -p <V:PORT> <GV:APP> <HOST> <USER> <TYPE>"
    expanded = expand_script_command(command, session, store)
    assert expanded == "ssh -p 2222 pac web.example alice ssh"


def test_send_script_to_session_appends_newline_and_expands() -> None:
    store = SimpleNamespace(config=SimpleNamespace(global_variables=[]))
    session = _session()
    script = ClusterScript(name="ping", command="echo <HOST>")
    assert send_script_to_session(script, session, store) is True
    assert session.client.written == [b"echo web.example\n"]  # type: ignore[attr-defined]


def test_send_script_to_session_without_running_client_fails() -> None:
    store = SimpleNamespace(config=SimpleNamespace(global_variables=[]))
    script = ClusterScript(name="ping", command="echo hi")
    assert send_script_to_session(script, _session(running=False), store) is False
    assert send_script_to_session(script, _session(has_client=False), store) is False


def test_send_scripts_to_sessions_counts_sends() -> None:
    store: Any = SimpleNamespace(config=SimpleNamespace(global_variables=[]))
    scripts = [
        ClusterScript(name="a", command="echo a"),
        ClusterScript(name="b", command="echo b"),
    ]
    sessions = [_session(), _session(), _session(running=False)]
    # 2 scripts x 2 running sessions; the dead session is skipped.
    assert send_scripts_to_sessions(scripts, sessions, store) == 4


def test_expand_script_command_prefers_effective_profile_variables() -> None:
    """Cluster/group/global variables come from the session's effective
    profile (connection < cluster < global), including secret-resolved values."""
    from types import SimpleNamespace

    store = SimpleNamespace(config=SimpleNamespace(global_variables=[Variable("APP", "pac")]))
    session = _session(variables=[Variable("PORT", "2222"), Variable("REGION", "local")])
    session.profile = SimpleNamespace(  # type: ignore[assignment]
        variables={"PORT": "2222", "REGION": "eu-west", "APP": "from-profile"}
    )
    command = "deploy --region <V:REGION> --app <V:APP> -p <V:PORT>"
    assert (
        expand_script_command(command, session, store)
        == "deploy --region eu-west --app from-profile -p 2222"
    )
