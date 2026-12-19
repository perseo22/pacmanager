"""The saved SSH password is auto-sent once at the pty prompt.

Desktop report 2026-12-16: "the password saved in the connection is not
used". The resolved secret was only exposed to the backend as a
``<V:PASSWORD>`` variable — nothing ever *sent* it, so ssh still prompted
interactively. ``open_connection``'s pty output handler
(``_maybe_autosend_password``) now answers the prompt.

Desktop report 2026-12-19: the password was sent TWICE — an auto expect rule
had also been added, so the second copy stayed in the tty input queue, was
echoed after login, and ran as a shell command
(``-bash: <password>: command not found``). Only the pty auto-send remains;
a user-configured expect rule suppresses it only when that rule matches the
same prompt text (a sudo-prompt rule must not block the SSH login prompt).

These tests also guard the wire format for user expect rules: they must be
``ExpectRule`` *model* objects. Plain dicts raised ``AttributeError`` on
encode / ``KeyError`` on decode, which ``open_connection``'s
``except Exception`` swallowed — the session silently never opened.
"""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib  # noqa: E402

import pac_manager.sessions as sessions_mod  # noqa: E402
from pac_manager.backends import protocol as P  # noqa: E402
from pac_manager.backends.client import SessionClient  # noqa: E402
from pac_manager.core.commands import CommandSpec  # noqa: E402
from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.expect import ExpectEngine  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    AuthMethod,
    AuthSettings,
    Connection,
    ConnectionType,
    ExpectRule,
    ExpectSettings,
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


def _resolved_password(password: str) -> ResolvedSecrets:
    secrets = ResolvedSecrets()
    secrets.password = password
    return secrets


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
def test_ssh_password_auth_adds_no_duplicate_expect_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SSH+PASSWORD with a stored password must not add an auto expect rule.

    Regression (desktop 2026-12-19): both the auto rule and the pty auto-send
    injected the password, leaving a second copy in the tty input buffer.
    """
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

    assert captured["expect_rules"] == [], "must not duplicate pty password auto-send"
    variables = captured["variables"]
    assert isinstance(variables, dict)
    # Still available for user-defined expect rules using <V:PASSWORD>.
    assert variables["PASSWORD"] == "s3cr3t"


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


@needs_display
def test_user_password_expect_rule_suppresses_pty_autosend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user password-prompt rule replaces the built-in pty auto-send."""
    Adw.init()
    from pac_manager.ui.terminal import TerminalWidget

    captured: dict[str, object] = {}
    writes: list[bytes] = []

    def fake_start(self: SessionClient, **kwargs: object) -> None:
        captured["client"] = self
        captured.update(kwargs)

    monkeypatch.setattr(SessionClient, "start", fake_start)
    monkeypatch.setattr(SessionClient, "write", lambda self, data: writes.append(data))

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)
    monkeypatch.setattr(
        mgr._secret_resolver,
        "resolve_connection_secrets",
        lambda connection: _resolved_password("s3cr3t"),
    )
    conn = _ssh_connection(store)
    conn.expect = ExpectSettings(
        enabled=True,
        rules=[ExpectRule(expect="(?i)password:", send="<V:PASSWORD>\r")],
    )
    tw = TerminalWidget()
    record = mgr.open_connection(conn, terminal_widget=tw, config_store=store)
    assert record is not None

    assert len(captured["expect_rules"]) == 1
    on_output = captured["client"].on_output
    assert callable(on_output)
    on_output(b"david@host's password: ")
    assert writes == [], "user expect rule handles the prompt; pty must not double-send"


@needs_display
def test_user_rule_for_other_prompt_does_not_suppress_autosend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sudo-prompt rule must not block the SSH login auto-send.

    Regression (desktop 2026-12-19): Demo-ActiveSwitching has an imported
    expect rule ``assword for david:`` answering the remote ``sudo`` prompt.
    Substring matching treated it as a login-password rule and disabled the
    pty auto-send, so the connection stalled at the SSH prompt.
    """
    Adw.init()
    from pac_manager.ui.terminal import TerminalWidget

    captured: dict[str, object] = {}
    writes: list[bytes] = []

    def fake_start(self: SessionClient, **kwargs: object) -> None:
        captured["client"] = self
        captured.update(kwargs)

    monkeypatch.setattr(SessionClient, "start", fake_start)
    monkeypatch.setattr(SessionClient, "write", lambda self, data: writes.append(data))

    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)
    monkeypatch.setattr(
        mgr._secret_resolver,
        "resolve_connection_secrets",
        lambda connection: _resolved_password("s3cr3t"),
    )
    conn = _ssh_connection(store)
    conn.expect = ExpectSettings(
        enabled=True,
        rules=[ExpectRule(expect="assword for david:", send="sudo-password")],
    )
    tw = TerminalWidget()
    record = mgr.open_connection(conn, terminal_widget=tw, config_store=store)
    assert record is not None

    on_output = captured["client"].on_output
    assert callable(on_output)
    on_output(b"david@146.120.234.10's password: ")
    assert writes == [b"s3cr3t\n"], "SSH login prompt must still get the saved password"


def test_saved_password_sent_exactly_once_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real session backend + pty: the saved password is injected only once.

    Regression (desktop 2026-12-19): the auto expect rule and the pty
    auto-send both answered the ssh prompt; the second copy stayed in the tty
    input queue and ran as a shell command after login.
    """
    script = tmp_path / "fake_ssh.py"
    script.write_text(
        """
import os, select, sys, termios, time
attrs = termios.tcgetattr(0)
attrs[3] &= ~termios.ECHO
termios.tcsetattr(0, termios.TCSANOW, attrs)
os.write(1, b"SSH-2.0-FakeSSH\\r\\n")
time.sleep(0.05)
os.write(1, b"user@host's password: ")
line = os.read(0, 1024)
if line.strip() != b"testpass123":
    os.write(1, b"\\r\\nPASSWORD_BAD:" + line.strip() + b"\\r\\n")
else:
    os.write(1, b"\\r\\nPASSWORD_OK\\r\\nAccess granted\\r\\n$ ")
time.sleep(0.5)
ready, _, _ = select.select([0], [], [], 0)
if ready:
    leftover = os.read(0, 1024)
    os.write(1, b"\\r\\nLEFTOVER:" + leftover.strip() + b"\\r\\n")
else:
    os.write(1, b"\\r\\nLEFTOVER:none\\r\\n")
os.write(1, b"FIN\\r\\n")
sys.exit(0)
""",
        encoding="utf-8",
    )

    class _FakeVte:
        def get_row_count(self) -> int:
            return 24

        def get_column_count(self) -> int:
            return 80

        def connect(self, _signal: str, _callback: object) -> None:
            pass

    class _FakeTerminal:
        def __init__(self) -> None:
            self.output = bytearray()
            self._vte = _FakeVte()

        def get_terminal(self) -> _FakeVte:
            return self._vte

        def feed(self, data: bytes) -> None:
            self.output.extend(data)

    terminal = _FakeTerminal()
    monkeypatch.setattr(
        sessions_mod,
        "build",
        lambda *args, **kwargs: CommandSpec(argv=[sys.executable, str(script)], cwd=str(tmp_path)),
    )
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)
    monkeypatch.setattr(
        mgr._secret_resolver,
        "resolve_connection_secrets",
        lambda connection: _resolved_password("testpass123"),
    )
    conn = _ssh_connection(store)
    record = mgr.open_connection(conn, terminal_widget=terminal, config_store=store)
    assert record is not None
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            context = GLib.MainContext.default()
            while context.pending():
                context.iteration(False)
            if b"FIN" in terminal.output:
                break
            time.sleep(0.02)
        text = bytes(terminal.output)
        assert b"PASSWORD_OK" in text, f"password not injected correctly: {text!r}"
        assert b"Access granted" in text, f"session did not connect: {text!r}"
        assert b"LEFTOVER:none" in text, f"password sent more than once: {text!r}"
    finally:
        mgr.close_all_sessions(grace_ms=200)
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(0.02)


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
