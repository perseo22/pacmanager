"""The saved SSH password is auto-sent at the prompt.

Desktop report 2026-12-16: "the password saved in the connection is not
used". The resolved secret was only exposed to the backend as a ``<V:PASSWORD>``
variable — nothing ever *sent* it, so ssh still prompted interactively.
``open_connection`` now adds an expect rule that matches the ssh password
challenge and sends the password followed by CR (exactly like typing it and
pressing Enter).

These tests also guard the wire format: expect rules must be ``ExpectRule``
*model* objects. Plain dicts raised ``AttributeError`` on encode / ``KeyError``
on decode, which ``open_connection``'s ``except Exception`` swallowed — the
session silently never opened.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw  # noqa: E402

from pac_manager.backends import protocol as P  # noqa: E402
from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.expect import ExpectEngine  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    AuthMethod,
    AuthSettings,
    Connection,
    ConnectionType,
    ExpectRule,
    TimeoutAction,
)
from pac_manager.secrets.base import ResolvedSecrets  # noqa: E402
from pac_manager.sessions import SessionManager  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


def _log_config() -> P.LogConfig:
    return P.LogConfig(enabled=False, path="", timestamp_lines=False, rotate_size_mb=0)


def _ssh_connection(store: ConfigStore, **overrides: object) -> Connection:
    conn = Connection(
        id=uuid.uuid4().hex,
        name="ssh-pw",
        type=ConnectionType.SSH,
        host="127.0.0.1",
        port=22,
        user="david",
        auth=AuthSettings(method=AuthMethod.PASSWORD),
    )
    store.add_connection(conn)
    return conn


@needs_display
def test_ssh_password_rule_auto_added_and_encodable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An SSH+PASSWORD connection with a stored password gets the auto rule."""
    Adw.init()
    from pac_manager.ui.terminal import TerminalWidget

    captured: dict[str, object] = {}

    def fake_start(self: SessionClient, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(SessionClient, "start", fake_start)

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)

    def fake_resolve(connection: Connection) -> ResolvedSecrets:
        rs = ResolvedSecrets()
        rs.password = "s3cr3t"
        return rs

    monkeypatch.setattr(mgr._secret_resolver, "resolve_connection_secrets", fake_resolve)

    conn = _ssh_connection(store)
    tw = TerminalWidget()
    record = mgr.open_connection(conn, terminal_widget=tw, config_store=store)
    assert record is not None, "open_connection failed"

    rules = captured["expect_rules"]
    variables = captured["variables"]
    assert isinstance(rules, list) and len(rules) == 1
    rule = rules[0]
    # Must be a model object (dicts crash the wire encoder/decoder).
    assert isinstance(rule, ExpectRule), f"rule must be ExpectRule, got {type(rule)}"
    assert rule.expect == "assword:"
    assert rule.send == "<V:PASSWORD>\r"
    assert rule.once is True
    assert rule.enabled is True
    # The password is available for the backend's <V:...> expansion.
    assert variables["PASSWORD"] == "s3cr3t"

    # The start message must encode + decode cleanly (the latent dict bug).
    msg = P.make_start(
        session_id="s",
        argv=["ssh"],
        env={},
        cwd="/",
        rows=24,
        cols=80,
        expect=rules,  # type: ignore[arg-type]
        log=_log_config(),
        redact=[],
        close_on_child_exit=True,
        variables=variables,  # type: ignore[arg-type]
    )
    back = P.decode(P.encode(msg))
    assert len(back.payload.expect) == 1
    assert back.payload.expect[0].expect == "assword:"
    assert back.payload.expect[0].send == "<V:PASSWORD>\r"


@needs_display
def test_no_password_rule_for_key_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Key-based SSH (no stored password) must NOT get the auto rule."""
    Adw.init()
    from pac_manager.ui.terminal import TerminalWidget

    captured: dict[str, object] = {}
    monkeypatch.setattr(SessionClient, "start", lambda self, **kw: captured.update(kw))

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)
    monkeypatch.setattr(
        mgr._secret_resolver, "resolve_connection_secrets", lambda c: ResolvedSecrets()
    )

    conn = Connection(
        id=uuid.uuid4().hex,
        name="ssh-key",
        type=ConnectionType.SSH,
        host="127.0.0.1",
        user="david",
        auth=AuthSettings(method=AuthMethod.KEY, key_file="~/.ssh/id_ed25519"),
    )
    store.add_connection(conn)
    tw = TerminalWidget()
    record = mgr.open_connection(conn, terminal_widget=tw, config_store=store)
    assert record is not None
    assert captured["expect_rules"] == [], "key auth must not add a password rule"


def test_start_variables_survive_wire_round_trip() -> None:
    """The Start payload's ``variables`` must be serialized to the wire.

    Regression (desktop 2026-12-16 — "the password sent is not working"):
    ``_payload_to_dict`` omitted ``variables``, so the backend always decoded
    ``state.variables = {}`` and its writer skipped ``<V:...>`` expansion — the
    saved SSH password went out as the literal text ``<V:PASSWORD>`` and ssh
    rejected it. The decoder already read ``variables``; only the encoder was
    missing it.
    """
    msg = P.make_start(
        session_id="s",
        argv=["ssh"],
        env={},
        cwd="/",
        rows=24,
        cols=80,
        expect=[],
        log=_log_config(),
        redact=[],
        close_on_child_exit=True,
        variables={"PASSWORD": "s3cr3t", "HOST": "example.com"},
    )
    back = P.decode(P.encode(msg))
    assert back.payload.variables == {"PASSWORD": "s3cr3t", "HOST": "example.com"}, (
        f"variables lost on the wire: {back.payload.variables!r}"
    )


def test_expect_engine_sends_expanded_password() -> None:
    """Feeding the ssh prompt makes the engine send password + CR.

    Mirrors the backend writer (decode -> expand <V:...> -> write to PTY) so
    this proves the whole chain: rule match -> send -> variable expansion.
    """
    import re

    rule = ExpectRule(
        expect="assword:",
        send="<V:PASSWORD>\r",
        delay_ms=0,
        timeout_ms=0,
        once=True,
        case_sensitive=False,
        on_timeout=TimeoutAction.NOTIFY,
        enabled=True,
        expand=True,
    )
    # Round-trip through the wire exactly as the backend receives it.
    msg = P.make_start(
        session_id="s",
        argv=["ssh"],
        env={},
        cwd="/",
        rows=24,
        cols=80,
        expect=[rule],
        log=_log_config(),
        redact=[],
        close_on_child_exit=True,
        variables={"PASSWORD": "s3cr3t"},
    )
    decoded_rules = P.decode(P.encode(msg)).payload.expect

    variables = {"PASSWORD": "s3cr3t"}
    sent: list[bytes] = []

    def writer(data: bytes) -> None:
        # Same expansion the backend's writer performs before os.write(pty).
        text = data.decode("utf-8", errors="replace")
        text = re.sub(r"<V:(\w+)>", lambda m: variables.get(m.group(1), m.group(0)), text)
        sent.append(text.encode("utf-8"))

    engine = ExpectEngine(rules=list(decoded_rules), writer=writer)
    engine.feed(b"david@127.0.0.1's password: ")
    assert sent == [b"s3cr3t\r"], f"expected password+CR, got {sent!r}"
