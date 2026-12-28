"""Unit tests for the connection tunables exposed on 2026-12-26.

These pin the values that used to be hard-coded and are now settings:

* ``build_ssh`` connect/keepalive resolution (global setting, per-connection
  ``NetworkSettings`` override, and the historical-literal defaults);
* the password-prompt detection regex resolver (override / global / fallback);
* the connection-detection pattern resolver + the first-output-vs-pattern
  matcher (``connected_pattern``);
* the session close / shutdown / command grace-timeout helpers;
* the new ``BehaviorSettings`` / ``NetworkSettings`` defaults and validation.

GTK-free.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from pac_manager.core.commands import CommandSpec, build_ssh
from pac_manager.core.config import ConfigStore
from pac_manager.core.errors import ValidationError
from pac_manager.core.model import (
    BehaviorSettings,
    Connection,
    ConnectionType,
    NetworkSettings,
    Settings,
)
from pac_manager.sessions import (
    SessionManager,
    _output_marks_connected,
    _resolve_connected_pattern,
    _resolve_password_prompt_re,
)


def _conn(**overrides: object) -> Connection:
    values: dict[str, object] = {
        "id": uuid.uuid4().hex,
        "name": "c",
        "type": ConnectionType.SSH,
        "host": "example.com",
    }
    values.update(overrides)
    return Connection(**values)  # type: ignore[arg-type]


def _opt(spec: CommandSpec, name: str) -> str | None:
    """The value of the ``-o <name>=...`` option *name* in *spec*."""
    argv = spec.argv
    for i, tok in enumerate(argv):
        if tok == "-o" and i + 1 < len(argv) and argv[i + 1].startswith(f"{name}="):
            return argv[i + 1].split("=", 1)[1]
    return None


@pytest.fixture
def store(tmp_path: Path):  # type: ignore[no-untyped-def]
    s = ConfigStore(tmp_path / "pac.yml")
    s.load()
    yield s
    s.close()


# ---------------------------------------------------------------------------
# build_ssh: connect / keepalive resolution
# ---------------------------------------------------------------------------


def test_build_ssh_defaults_match_the_historical_literals() -> None:
    """With no settings the wired values equal the old hard-coded literals."""
    spec = build_ssh(_conn())
    assert _opt(spec, "ConnectTimeout") == "10"
    assert _opt(spec, "ServerAliveInterval") == "60"
    assert _opt(spec, "ServerAliveCountMax") == "3"


def test_build_ssh_uses_global_settings() -> None:
    s = Settings()
    s.behavior.connect_timeout = 25
    s.behavior.server_alive_interval = 90
    s.behavior.server_alive_count_max = 5
    spec = build_ssh(_conn(), settings=s)
    assert _opt(spec, "ConnectTimeout") == "25"
    assert _opt(spec, "ServerAliveInterval") == "90"
    assert _opt(spec, "ServerAliveCountMax") == "5"


def test_build_ssh_per_connection_override_wins() -> None:
    c = _conn(
        network=NetworkSettings(
            connect_timeout=5, server_alive_interval=0, server_alive_count_max=7
        )
    )
    s = Settings()
    s.behavior.connect_timeout = 25
    s.behavior.server_alive_interval = 90
    spec = build_ssh(c, settings=s)
    assert _opt(spec, "ConnectTimeout") == "5"
    assert _opt(spec, "ServerAliveInterval") == "0"  # 0 = keepalive disabled
    assert _opt(spec, "ServerAliveCountMax") == "7"


def test_build_ssh_partial_override_inherits_the_rest() -> None:
    c = _conn(network=NetworkSettings(connect_timeout=30))
    s = Settings()
    s.behavior.server_alive_interval = 45
    spec = build_ssh(c, settings=s)
    assert _opt(spec, "ConnectTimeout") == "30"  # override
    assert _opt(spec, "ServerAliveInterval") == "45"  # inherited
    assert _opt(spec, "ServerAliveCountMax") == "3"  # global default


# ---------------------------------------------------------------------------
# password-prompt detection regex
# ---------------------------------------------------------------------------


def test_password_prompt_default_when_unset() -> None:
    rx = _resolve_password_prompt_re(_conn(), None)
    assert rx.search(b"host's password: ")
    assert rx.search(b"Enter passphrase:")


def test_password_prompt_global_setting() -> None:
    s = Settings()
    s.behavior.password_prompt = r"(?i)enter passphrase"
    rx = _resolve_password_prompt_re(_conn(), s)
    assert rx.search(b"Enter Passphrase:")
    assert rx.search(b"password: ") is None


def test_password_prompt_per_connection_override() -> None:
    c = _conn(network=NetworkSettings(password_prompt=r"(?i)sudo"))
    s = Settings()  # global default would NOT match a bare "sudo" challenge
    rx = _resolve_password_prompt_re(c, s)
    assert rx.search(b"[sudo] password for u:")
    assert rx.search(b"password: ") is None


def test_password_prompt_invalid_pattern_falls_back_to_default() -> None:
    """An un-compilable pattern (defensive: models validate, so this only
    happens with a hand-built object) falls back to the built-in default."""
    conn = SimpleNamespace(network=SimpleNamespace(password_prompt="[unclosed"))
    rx = _resolve_password_prompt_re(conn, None)  # type: ignore[arg-type]
    assert rx.search(b"password: ")


# ---------------------------------------------------------------------------
# connection-detection pattern (connected_pattern)
# ---------------------------------------------------------------------------


def test_connected_pattern_default_is_shell_prompt() -> None:
    """The default detects shell prompts (flipped 2026-12-27, human decision).

    An explicit "" anywhere still means the historical first-output
    behaviour; no settings at all resolves to None.
    """
    s = Settings()  # behavior.connected_pattern defaults to the prompt regex
    rx = _resolve_connected_pattern(_conn(), s)
    assert rx is not None and rx.search(b"david@host:~$ ")
    assert _resolve_connected_pattern(_conn(), None) is None
    s_empty = Settings()
    s_empty.behavior.connected_pattern = ""
    assert _resolve_connected_pattern(_conn(), s_empty) is None


def test_connected_pattern_global_setting() -> None:
    s = Settings()
    s.behavior.connected_pattern = r"@host:~\$ $"
    rx = _resolve_connected_pattern(_conn(), s)
    assert rx is not None and rx.search(b"david@host:~$ ")


def test_connected_pattern_per_connection_override() -> None:
    c = _conn(network=NetworkSettings(connected_pattern=r"READY"))
    s = Settings()
    s.behavior.connected_pattern = r"@host:~\$ $"
    rx = _resolve_connected_pattern(c, s)
    assert rx is not None and rx.search(b"READY")
    assert rx.search(b"david@host:~$ ") is None  # the per-connection pattern wins


def test_connected_pattern_per_connection_empty_forces_first_output() -> None:
    """An explicit "" per-connection means first-output, even with a global pattern."""
    c = _conn(network=NetworkSettings(connected_pattern=""))
    s = Settings()
    s.behavior.connected_pattern = r"@host:~\$ $"
    assert _resolve_connected_pattern(c, s) is None


def test_connected_pattern_invalid_falls_back_to_first_output() -> None:
    """Defensive: an invalid pattern (the model blocks it) falls back to None."""
    conn = SimpleNamespace(network=SimpleNamespace(connected_pattern="[unclosed"))
    assert _resolve_connected_pattern(conn, None) is None  # type: ignore[arg-type]


def test_output_marks_connected_without_pattern_is_first_output() -> None:
    state: dict[str, object] = {"connected_pattern": None}
    assert _output_marks_connected(state, b"anything\r\n") is True


def test_output_marks_connected_with_pattern_matches() -> None:
    state: dict[str, object] = {"connected_pattern": re.compile(rb"@host:~\$ $")}
    assert _output_marks_connected(state, b"OpenSSH 9.0\r\n") is False  # banner only
    assert _output_marks_connected(state, b"david@host:~$ ") is True  # the prompt


def test_output_marks_connected_pattern_spans_chunks() -> None:
    """A rolling buffer lets a prompt split across output chunks still match."""
    state: dict[str, object] = {"connected_pattern": re.compile(rb"@host:~\$ $")}
    assert _output_marks_connected(state, b"david@ho") is False
    assert _output_marks_connected(state, b"st:~$ ") is True


def test_output_marks_connected_buffer_rolls() -> None:
    state: dict[str, object] = {"connected_pattern": re.compile(rb"@host:~\$ $")}
    assert _output_marks_connected(state, b"x" * 300) is False  # pushes old output out
    assert _output_marks_connected(state, b"david@host:~$ ") is True


# ---------------------------------------------------------------------------
# session lifecycle grace / command timeout helpers
# ---------------------------------------------------------------------------


def test_close_and_shutdown_grace_read_the_settings(store) -> None:  # type: ignore[no-untyped-def]
    store.config.settings.behavior.session_close_grace_ms = 4321
    store.config.settings.behavior.session_shutdown_grace_ms = 8765
    m = SessionManager(config_store=store)
    assert m._close_grace_ms() == 4321
    assert m._shutdown_grace_ms() == 8765


def test_grace_helpers_fall_back_without_a_store() -> None:
    m = SessionManager()
    assert m._close_grace_ms() == 2000
    assert m._shutdown_grace_ms() == 3000


def test_command_timeout_reads_the_setting(store) -> None:  # type: ignore[no-untyped-def]
    store.config.settings.behavior.command_timeout_seconds = 12.5
    m = SessionManager(config_store=store)
    assert m._command_timeout(store) == 12.5
    assert m._command_timeout(None) == 12.5  # falls back to the manager's store


def test_command_timeout_falls_back_without_a_store() -> None:
    assert SessionManager()._command_timeout(None) == 30.0


# ---------------------------------------------------------------------------
# model defaults & validation
# ---------------------------------------------------------------------------


def test_behavior_new_defaults() -> None:
    b = BehaviorSettings()
    assert b.connect_timeout == 10  # lowered from the dead 40 to the real value
    assert b.server_alive_interval == 60
    assert b.server_alive_count_max == 3
    assert b.startup_failure_seconds == 3.0
    assert b.connecting_timeout_seconds == 10
    assert b.test_timeout == 10.0
    assert b.session_close_grace_ms == 2000
    assert b.session_shutdown_grace_ms == 3000
    assert b.expect_default_timeout_ms == 15000
    assert b.command_timeout_seconds == 30.0
    # Default flipped 2026-12-27 (human decision): shell-prompt detection,
    # escape-tolerant tail added 2026-12-28 (coloured PS1s emit the reset
    # after the prompt character).
    assert b.connected_pattern == (
        r"[$#%>](?:\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\s)*$"
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"server_alive_interval": -1},
        {"server_alive_count_max": 0},
        {"startup_failure_seconds": -0.5},
        {"connecting_timeout_seconds": -1},
        {"test_timeout": 0},
        {"session_close_grace_ms": -1},
        {"session_shutdown_grace_ms": -1},
        {"expect_default_timeout_ms": -1},
        {"command_timeout_seconds": 0},
        {"password_prompt": "[unclosed"},
        {"connected_pattern": "[unclosed"},
    ],
)
def test_behavior_validation_rejects_bad_values(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        BehaviorSettings(**kwargs)  # type: ignore[arg-type]


def test_network_settings_defaults_and_validation() -> None:
    n = NetworkSettings()
    assert n.to_dict() == {
        "connect_timeout": None,
        "server_alive_interval": None,
        "server_alive_count_max": None,
        "password_prompt": None,
        "connected_pattern": None,
    }
    with pytest.raises(ValidationError):
        NetworkSettings(connect_timeout=0)
    with pytest.raises(ValidationError):
        NetworkSettings(server_alive_count_max=0)
    with pytest.raises(ValidationError):
        NetworkSettings(password_prompt="[unclosed")
    with pytest.raises(ValidationError):
        NetworkSettings(connected_pattern="[unclosed")
    ok = NetworkSettings(connect_timeout=5, server_alive_interval=0)
    assert ok.connect_timeout == 5
    assert ok.server_alive_interval == 0
