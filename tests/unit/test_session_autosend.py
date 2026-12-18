"""Unit tests for the saved-password auto-send helper (sessions.py)."""

from __future__ import annotations

from pac_manager.sessions import _maybe_autosend_password


class _FakeClient:
    def __init__(self) -> None:
        self.written: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.written.append(data)


def test_autosend_injects_at_password_prompt() -> None:
    client = _FakeClient()
    state = {"password": "secret", "sent": False, "buf": b""}
    _maybe_autosend_password(client, state, b"david@host's password: ")
    assert client.written == [b"secret\n"]
    # Only once per session: a later prompt is ignored.
    _maybe_autosend_password(client, state, b"\nPassword: ")
    assert len(client.written) == 1


def test_autosend_without_password_is_a_noop() -> None:
    client = _FakeClient()
    state = {"password": None, "sent": False, "buf": b""}
    _maybe_autosend_password(client, state, b"password: ")
    assert client.written == []


def test_autosend_ignores_non_prompt_output() -> None:
    client = _FakeClient()
    state = {"password": "pw", "sent": False, "buf": b""}
    _maybe_autosend_password(client, state, b"Last login: Thu Dec 18 10:00:00 2026\n")
    _maybe_autosend_password(client, state, b"Permission denied (publickey).\n")
    assert client.written == []
