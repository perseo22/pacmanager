"""Tests for the typed domain entities (plan P1-01)."""

from __future__ import annotations

import re
import uuid
from typing import Any

import pytest

from pac_manager.core.errors import ValidationError
from pac_manager.core.model import (
    AuthMethod,
    AuthSettings,
    BehaviorSettings,
    BellMode,
    Cluster,
    ClusterScript,
    ClusterSettings,
    CommandSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    CursorShape,
    DoubleClickAction,
    Entity,
    ExpectRule,
    ExpectSettings,
    ForwardKind,
    Group,
    GroupDefaults,
    KeepassSettings,
    LocalShellSettings,
    LoggingOverrides,
    LoggingSettings,
    Macro,
    MacroScope,
    MigrationSettings,
    OpenIn,
    PortForward,
    ProxySettings,
    ProxyType,
    ReconnectPolicy,
    SecretBackend,
    SecretsSettings,
    Settings,
    TerminalOverrides,
    TerminalSettings,
    TimeoutAction,
    UISettings,
    Variable,
    WhenNoTabs,
    WindowSettings,
    WolSettings,
    _decode,
    _encode,
    new_id,
)

UUID_A = "a1b2c3d4e5f6478a9b0c1d2e3f405162"
UUID_B = "b1b2c3d4e5f6478a9b0c1d2e3f405163"
UUID_C = "c1b2c3d4e5f6478a9b0c1d2e3f405164"


def make_connection(**overrides: Any) -> Connection:
    values: dict[str, Any] = {
        "id": UUID_A,
        "name": "prod-web-01",
        "parent": UUID_B,
        "position": 3,
        "description": "primary web node",
        "icon": "utilities-terminal-symbolic",
        "color": "#ff0000",
        "variables": [Variable("APP_ENV", "production")],
        "type": ConnectionType.SSH,
        "host": "prod-web-01.example.com",
        "port": 22,
        "user": "deploy",
        "auth": AuthSettings(
            method=AuthMethod.KEY,
            key_file="~/.ssh/id_ed25519",
            key_passphrase_secret=True,
            password_secret=False,
            keepass_entry="Servers/prod-web-01",
            keepass_query="prod-.*",
        ),
        "terminal": TerminalOverrides(
            inherit=False, font="Monospace 12", theme="Dark", scrollback=5000
        ),
        "expect": ExpectSettings(
            enabled=True,
            rules=[
                ExpectRule(
                    expect="(?i)password:",
                    send="<V:SUDO_PASS>\n",
                    delay_ms=200,
                    timeout_ms=15000,
                    once=False,
                    case_sensitive=True,
                    on_timeout=TimeoutAction.DISCONNECT,
                    enabled=False,
                    expand=False,
                )
            ],
        ),
        "commands": CommandSettings(pre=["echo pre"], post=["echo post"], local_shell_login=False),
        "proxy": ProxySettings(type=ProxyType.JUMP, jump=UUID_C, command="ssh -W %h:%p bastion"),
        "logging": LoggingOverrides(
            enabled=True, pattern="%n_%Y.log", directory="/tmp/logs", header=True
        ),
        "wol": WolSettings(
            enabled=True, mac="aa:bb:cc:dd:ee:ff", broadcast="192.168.1.255", port=7
        ),
        "cluster_ids": [UUID_C],
        "options": ConnectionOptions(
            extra_args=["-v"],
            env={"APP_ENV": "production"},
            open_in=OpenIn.WINDOW,
            ask_before_close=True,
            allow_local_commands=False,
            preflight_ping=True,
            reconnect=ReconnectPolicy(
                enabled=True, max_attempts=5, backoff_ms=100, only_on_exit_codes=[1, 255]
            ),
        ),
    }
    values.update(overrides)
    return Connection(**values)


def make_group(**overrides: Any) -> Group:
    values: dict[str, Any] = {
        "id": UUID_B,
        "name": "Production",
        "parent": None,
        "position": 1,
        "description": "prod hosts",
        "icon": "folder-symbolic",
        "color": None,
        "variables": [Variable("SUDO_PASS", "", secret=True)],
        "expanded": False,
        "defaults": GroupDefaults(
            user="deploy",
            port=2222,
            terminal=TerminalOverrides(inherit=False, font="Monospace 10"),
        ),
    }
    values.update(overrides)
    return Group(**values)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "terminal": TerminalSettings(
            font="Monospace 14",
            scrollback=1234,
            cursor_shape=CursorShape.IBEAM,
            cursor_blink=False,
            bell=BellMode.NONE,
            theme="Custom",
            palette={"background": "#000000"},
            copy_on_select=True,
            middle_click_paste=False,
            word_chars="abc",
        ),
        "behavior": BehaviorSettings(
            close_tab_on_exit=False,
            confirm_close_multiple_tabs=False,
            restore_last_session=True,
            single_click_open=True,
            double_click_action=DoubleClickAction.EDIT,
            show_hidden_files=True,
            auto_save_interval_seconds=0,
            allow_local_commands=False,
            when_no_tabs=WhenNoTabs.QUIT,
            connect_timeout=5,
            max_sessions=10,
        ),
        "local_shell": LocalShellSettings(binary="/bin/zsh", options=["-l"], directory="/tmp"),
        "logging": LoggingSettings(
            enabled=True,
            directory="/tmp/logs",
            filename_pattern="%n.log",
            timestamp_lines=True,
            rotate_size_mb=5,
        ),
        "secrets": SecretsSettings(
            backend=SecretBackend.KEEPASS,
            keepass=KeepassSettings(
                database="/tmp/pass.kdbx", keyfile="/tmp/key", entry_group="Group"
            ),
            migration=MigrationSettings(legacy_blowfish_done=True),
        ),
        "ui": UISettings(
            language="en",
            theme="Dark",
            groups_first=False,
            show_recent=False,
            recent=[UUID_A],
            keybindings={"win.new-tab": "<Primary>t"},
            window=WindowSettings(width=800, height=600, sidebar_width=0, sidebar_visible=False),
        ),
        "cluster": ClusterSettings(default_broadcast=True, show_badge_on_tabs=False),
    }
    values.update(overrides)
    return Settings(**values)


ROUND_TRIP_CASES = [
    Variable("APP_ENV", "production", False, "app environment"),
    ExpectRule("(?i)password:", "secret\n"),
    ClusterScript("Tail nginx", "tail -f /var/log/nginx/error.log", True),
    Cluster(
        id=UUID_C,
        name="Web tier",
        variables=[Variable("ROLE", "web")],
        members=[UUID_A, UUID_B],
        scripts=[ClusterScript("Tail nginx", "tail -f /var/log/nginx/error.log")],
    ),
    Macro(
        id="m1",
        name="Restart nginx",
        command="sudo systemctl restart nginx\n",
        scope=MacroScope.CLUSTER,
        keybinding="<Primary>r",
        confirm=False,
    ),
    make_connection(),
    make_group(),
    make_settings(),
]


@pytest.mark.parametrize("entity", ROUND_TRIP_CASES, ids=lambda item: type(item).__name__)
def test_round_trip_dict_and_object(entity: Any) -> None:
    data = entity.to_dict()
    assert isinstance(data, dict)
    assert type(entity).from_dict(data) == entity


def test_serialization_turns_enums_into_strings_and_adds_kind() -> None:
    connection = make_connection()
    data = connection.to_dict()

    assert data["kind"] == "connection"
    assert data["type"] == "ssh"
    assert data["auth"]["method"] == "key"
    assert data["proxy"]["type"] == "jump"
    assert data["options"]["open_in"] == "window"
    assert data["options"]["reconnect"]["only_on_exit_codes"] == [1, 255]

    group = make_group().to_dict()
    assert group["kind"] == "group"


def test_group_round_trip_and_kind() -> None:
    group = make_group()
    assert group.kind == "group"
    assert Group.from_dict(group.to_dict()) == group


def test_connection_favourite_flag_default_and_roundtrip() -> None:
    """`favourite` is an additive Connection flag (Ásbrú parity, 2026-12-21).

    Defaults to False (existing configs load unchanged), serialises, and
    round-trips through to_dict/from_dict.
    """
    assert make_connection().favourite is False
    assert make_connection().to_dict()["favourite"] is False

    fav = make_connection(favourite=True)
    assert fav.to_dict()["favourite"] is True
    assert Connection.from_dict(fav.to_dict()).favourite is True


def test_defaults_match_plan_section_5_2() -> None:
    settings = Settings()

    assert settings.terminal.font == "Monospace 10"
    assert settings.terminal.scrollback == 10000
    assert settings.terminal.cursor_shape is CursorShape.BLOCK
    assert settings.behavior.double_click_action is DoubleClickAction.CONNECT
    assert settings.behavior.when_no_tabs is WhenNoTabs.PLACEHOLDER
    assert settings.local_shell.binary == "/bin/bash"
    assert settings.local_shell.options == ["-login"]
    assert settings.logging.filename_pattern == "%n_%Y%m%d_%H%M%S.log"
    assert settings.secrets.backend is SecretBackend.ENCRYPTED
    assert settings.ui.window.width == 1100
    assert settings.cluster.show_badge_on_tabs is True


def test_new_id_is_lowercase_uuid4_hex() -> None:
    value = new_id()
    assert re.fullmatch(r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}", value)
    assert uuid.UUID(value).version == 4


def test_entity_alias_covers_connections_and_groups() -> None:
    assert isinstance(make_connection(), Entity.__args__)  # type: ignore[attr-defined]
    assert isinstance(make_group(), Entity.__args__)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Direct-construction validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "path", "code"),
    [
        ({"id": "not-a-uuid"}, "id", "uuid"),
        ({"id": None}, "id", "required"),
        ({"id": UUID_A.upper()}, "id", "uuid"),
        ({"id": UUID_A[:12] + "3" + UUID_A[13:]}, "id", "uuid"),
        ({"id": UUID_A[:16] + "c" + UUID_A[17:]}, "id", "uuid"),
        ({"parent": "nope"}, "parent", "uuid"),
        ({"position": -1}, "position", "range"),
        ({"position": True}, "position", "type"),
        ({"name": ""}, "name", "required"),
        ({"name": "   "}, "name", "required"),
        ({"name": 7}, "name", "type"),
        ({"description": 7}, "description", "type"),
        ({"icon": 7}, "icon", "type"),
        ({"color": 7}, "color", "type"),
        ({"variables": "nope"}, "variables", "type"),
        ({"variables": [{}]}, "variables[0]", "type"),
        ({"type": "bogus"}, "type", "enum"),
        ({"host": 7}, "host", "type"),
        ({"port": 0}, "port", "range"),
        ({"port": 65536}, "port", "range"),
        ({"port": True}, "port", "type"),
        ({"port": "22"}, "port", "type"),
        ({"user": 7}, "user", "type"),
        ({"cluster_ids": "nope"}, "cluster_ids", "type"),
        ({"cluster_ids": ["nope"]}, "cluster_ids[0]", "uuid"),
    ],
)
def test_connection_validation(kwargs: dict[str, Any], path: str, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        make_connection(**kwargs)
    assert caught.value.path == path
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("kwargs", "path", "code"),
    [
        ({"id": "bad"}, "id", "uuid"),
        ({"name": ""}, "name", "required"),
        ({"position": -1}, "position", "range"),
        ({"parent": "bad"}, "parent", "uuid"),
    ],
)
def test_group_validation(kwargs: dict[str, Any], path: str, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        make_group(**kwargs)
    assert caught.value.path == path
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("factory", "path", "code"),
    [
        (lambda: Variable(""), "name", "required"),
        (lambda: Variable(7), "name", "type"),
        (lambda: Variable("A", value=7), "value", "type"),
        (lambda: Variable("A", description=7), "description", "type"),
        (lambda: ExpectRule(""), "expect", "required"),
        (lambda: ExpectRule("("), "expect", "regex"),
        (lambda: ExpectRule("x", send=7), "send", "type"),
        (lambda: ExpectRule("x", delay_ms=-1), "delay_ms", "range"),
        (lambda: ExpectRule("x", timeout_ms=-1), "timeout_ms", "range"),
        (lambda: ExpectRule("x", on_timeout="bad"), "on_timeout", "enum"),
        (lambda: ExpectSettings(rules="nope"), "rules", "type"),
        (lambda: ExpectSettings(rules=[{}]), "rules[0]", "type"),
        (
            lambda: ExpectSettings(rules=[ExpectRule("x") for _ in range(51)]),
            "rules",
            "range",
        ),
        (lambda: Cluster(id="bad", name="c"), "id", "uuid"),
        (lambda: Cluster(id=UUID_A, name=""), "name", "required"),
        (lambda: Cluster(id=UUID_A, name="c", variables="nope"), "variables", "type"),
        (lambda: Cluster(id=UUID_A, name="c", members="nope"), "members", "type"),
        (lambda: Cluster(id=UUID_A, name="c", members=["bad"]), "members[0]", "uuid"),
        (lambda: Cluster(id=UUID_A, name="c", scripts="nope"), "scripts", "type"),
        (lambda: Cluster(id=UUID_A, name="c", scripts=[{}]), "scripts[0]", "type"),
        (lambda: ClusterScript("", "x"), "name", "required"),
        (lambda: ClusterScript("n", ""), "command", "required"),
        (lambda: Macro("", "n", "c"), "id", "required"),
        (lambda: Macro("m", "", "c"), "name", "required"),
        (lambda: Macro("m", "n", ""), "command", "required"),
        (lambda: Macro("m", "n", "c", scope="bad"), "scope", "enum"),
        (lambda: Macro("m", "n", "c", keybinding=7), "keybinding", "type"),
    ],
)
def test_leaf_validation(factory: Any, path: str, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        factory()
    assert caught.value.path == path
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("factory", "path", "code"),
    [
        (lambda: AuthSettings(method="bad"), "method", "enum"),
        (lambda: AuthSettings(key_file=7), "key_file", "type"),
        (lambda: AuthSettings(keepass_entry=7), "keepass_entry", "type"),
        (lambda: AuthSettings(keepass_query=7), "keepass_query", "type"),
        (lambda: TerminalOverrides(font=7), "font", "type"),
        (lambda: TerminalOverrides(theme=7), "theme", "type"),
        (lambda: TerminalOverrides(scrollback=-1), "scrollback", "range"),
        (lambda: CommandSettings(pre="nope"), "pre", "type"),
        (lambda: CommandSettings(pre=[7]), "pre[0]", "type"),
        (lambda: CommandSettings(post="nope"), "post", "type"),
        (lambda: ProxySettings(type="bad"), "type", "enum"),
        (lambda: ProxySettings(jump="bad"), "jump", "uuid"),
        (lambda: ProxySettings(command=7), "command", "type"),
        (lambda: LoggingOverrides(pattern=7), "pattern", "type"),
        (lambda: LoggingOverrides(directory=7), "directory", "type"),
        (lambda: WolSettings(mac=7), "mac", "type"),
        (lambda: WolSettings(mac="nope"), "mac", "format"),
        (lambda: WolSettings(broadcast=""), "broadcast", "required"),
        (lambda: WolSettings(port=0), "port", "range"),
        (lambda: WolSettings(port=65536), "port", "range"),
        (lambda: ReconnectPolicy(max_attempts=-1), "max_attempts", "range"),
        (lambda: ReconnectPolicy(backoff_ms=-1), "backoff_ms", "range"),
        (lambda: ReconnectPolicy(only_on_exit_codes="nope"), "only_on_exit_codes", "type"),
        (lambda: ReconnectPolicy(only_on_exit_codes=[True]), "only_on_exit_codes[0]", "type"),
        (lambda: ReconnectPolicy(only_on_exit_codes=["x"]), "only_on_exit_codes[0]", "type"),
        (lambda: ConnectionOptions(extra_args="nope"), "extra_args", "type"),
        (lambda: ConnectionOptions(extra_args=[7]), "extra_args[0]", "type"),
        (lambda: ConnectionOptions(env="nope"), "env", "type"),
        (lambda: ConnectionOptions(env={"A": 7}), "env", "type"),
        (lambda: ConnectionOptions(env={7: "A"}), "env", "type"),
        (lambda: ConnectionOptions(open_in="bad"), "open_in", "enum"),
        (lambda: GroupDefaults(user=7), "user", "type"),
        (lambda: GroupDefaults(port=0), "port", "range"),
        (lambda: GroupDefaults(terminal="bad"), "terminal", "type"),
    ],
)
def test_connection_subsystem_validation(factory: Any, path: str, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        factory()
    assert caught.value.path == path
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("factory", "path", "code"),
    [
        (lambda: TerminalSettings(font=""), "font", "required"),
        (lambda: TerminalSettings(scrollback=-1), "scrollback", "range"),
        (lambda: TerminalSettings(cursor_shape="bad"), "cursor_shape", "enum"),
        (lambda: TerminalSettings(bell="bad"), "bell", "enum"),
        (lambda: TerminalSettings(theme=""), "theme", "required"),
        (lambda: TerminalSettings(palette="nope"), "palette", "type"),
        (lambda: TerminalSettings(palette={"a": 7}), "palette", "type"),
        (lambda: TerminalSettings(palette={7: "a"}), "palette", "type"),
        (lambda: TerminalSettings(word_chars=7), "word_chars", "type"),
        (lambda: BehaviorSettings(double_click_action="bad"), "double_click_action", "enum"),
        (
            lambda: BehaviorSettings(auto_save_interval_seconds=-1),
            "auto_save_interval_seconds",
            "range",
        ),
        (lambda: BehaviorSettings(when_no_tabs="bad"), "when_no_tabs", "enum"),
        (lambda: BehaviorSettings(connect_timeout=0), "connect_timeout", "range"),
        (lambda: BehaviorSettings(max_sessions=0), "max_sessions", "range"),
        (lambda: LocalShellSettings(binary=""), "binary", "required"),
        (lambda: LocalShellSettings(options="nope"), "options", "type"),
        (lambda: LocalShellSettings(options=[7]), "options[0]", "type"),
        (lambda: LocalShellSettings(directory=7), "directory", "type"),
        (lambda: LoggingSettings(directory=7), "directory", "type"),
        (lambda: LoggingSettings(filename_pattern=""), "filename_pattern", "required"),
        (lambda: LoggingSettings(rotate_size_mb=-1), "rotate_size_mb", "range"),
        (lambda: KeepassSettings(database=7), "database", "type"),
        (lambda: KeepassSettings(keyfile=7), "keyfile", "type"),
        (lambda: KeepassSettings(entry_group=""), "entry_group", "required"),
        (lambda: SecretsSettings(backend="bad"), "backend", "enum"),
        (lambda: WindowSettings(width=0), "width", "range"),
        (lambda: WindowSettings(height=0), "height", "range"),
        (lambda: WindowSettings(sidebar_width=-1), "sidebar_width", "range"),
        (lambda: UISettings(language=7), "language", "type"),
        (lambda: UISettings(theme=""), "theme", "required"),
        (lambda: UISettings(recent="nope"), "recent", "type"),
        (lambda: UISettings(recent=["bad"]), "recent[0]", "uuid"),
        (lambda: UISettings(recent=[UUID_A] * 11), "recent", "range"),
        (lambda: UISettings(keybindings="nope"), "keybindings", "type"),
        (lambda: UISettings(keybindings={"a": 7}), "keybindings", "type"),
        (lambda: UISettings(keybindings={7: "a"}), "keybindings", "type"),
    ],
)
def test_settings_validation(factory: Any, path: str, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        factory()
    assert caught.value.path == path
    assert caught.value.code == code


def test_default_open_in_is_tab() -> None:
    """Sessions open in a tab by default; "Open In: Window" in the editor (or
    ``--separate-window``) opts a connection into its own independent window."""
    assert ConnectionOptions().open_in is OpenIn.TAB


def test_construction_coerces_enum_strings() -> None:
    assert make_connection(type="ssh").type is ConnectionType.SSH
    assert make_connection(auth=AuthSettings(method="key")).auth.method is AuthMethod.KEY
    assert (
        make_connection(proxy=ProxySettings(type="jump", jump=UUID_C)).proxy.type is ProxyType.JUMP
    )
    assert (
        make_connection(options=ConnectionOptions(open_in="window")).options.open_in
        is OpenIn.WINDOW
    )
    assert Macro("m", "n", "c", scope="cluster").scope is MacroScope.CLUSTER


@pytest.mark.parametrize(
    "mac",
    ["aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabb.ccdd.eeff"],
)
def test_wol_accepts_documented_mac_formats(mac: str) -> None:
    assert WolSettings(mac=mac).mac == mac


def test_optional_values_accept_none() -> None:
    connection = Connection(id=UUID_A, name="n", parent=None, host=None, port=None, user=None)
    assert connection.parent is None
    assert connection.port is None
    assert TerminalOverrides(scrollback=None).scrollback is None
    assert GroupDefaults(port=None, terminal=None).port is None
    assert ProxySettings(jump=None).jump is None
    assert WolSettings(mac=None).mac is None
    assert UISettings(language=None).language is None
    assert Macro("m", "n", "c", keybinding=None).keybinding is None


# ---------------------------------------------------------------------------
# from_dict behavior, including nested paths
# ---------------------------------------------------------------------------


def test_from_dict_uses_defaults_for_absent_optional_keys() -> None:
    connection = Connection.from_dict({"id": UUID_A, "name": "n"})
    assert connection.type is ConnectionType.SSH
    assert connection.auth == AuthSettings()
    assert connection.options == ConnectionOptions()
    assert connection.to_dict()["kind"] == "connection"

    group = Group.from_dict({"id": UUID_B, "name": "g"})
    assert group.defaults == GroupDefaults()

    settings = Settings.from_dict({})
    assert settings == Settings()


def test_from_dict_ignores_unknown_keys() -> None:
    connection = Connection.from_dict(
        {"id": UUID_A, "name": "n", "x-extension": {"kept": "by-schema-later"}}
    )
    assert connection.name == "n"
    assert "x-extension" not in connection.to_dict()


@pytest.mark.parametrize(
    ("data", "path", "code"),
    [
        (None, "Connection", "type"),
        ({"name": "n"}, "id", "required"),
        ({"id": UUID_A}, "name", "required"),
        ({"id": None, "name": "n"}, "id", "type"),
        ({"id": UUID_A, "name": "n", "kind": "group"}, "kind", "enum"),
        ({"id": UUID_A, "name": "n", "port": 0}, "port", "range"),
        ({"id": None, "name": "n"}, "id", "type"),
        ({"id": UUID_A, "name": "n", "variables": "nope"}, "variables", "type"),
        ({"id": UUID_A, "name": "n", "options": {"env": "nope"}}, "options.env", "type"),
        ({"id": UUID_A, "name": "n", "auth": []}, "auth", "type"),
        ({"id": UUID_A, "name": "n", "auth": {"method": "bad"}}, "auth.method", "enum"),
        (
            {
                "id": UUID_A,
                "name": "n",
                "expect": {"rules": [{"expect": "("}]},
            },
            "expect.rules[0].expect",
            "regex",
        ),
        (
            {"id": UUID_A, "name": "n", "expect": {"rules": [{"send": "x"}]}},
            "expect.rules[0].expect",
            "required",
        ),
        ({"id": UUID_A, "name": None}, "name", "type"),
    ],
)
def test_connection_from_dict_errors(data: Any, path: str, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        Connection.from_dict(data)
    assert caught.value.path == path
    assert caught.value.code == code


def test_group_from_dict_kind_and_errors() -> None:
    with pytest.raises(ValidationError) as caught:
        Group.from_dict({"id": UUID_B, "name": "g", "kind": "connection"})
    assert caught.value.path == "kind"
    assert caught.value.code == "enum"

    with pytest.raises(ValidationError) as caught:
        Group.from_dict(None)  # type: ignore[arg-type]
    assert caught.value.path == "Group"


def test_from_dict_decodes_nested_dicts_lists_and_enums() -> None:
    connection = make_connection()
    data = connection.to_dict()
    data["type"] = "ssh"
    data["auth"]["method"] = "key"
    data["options"]["env"] = {"A": "B"}
    data["variables"] = [{"name": "A", "value": "B"}]

    restored = Connection.from_dict(data)
    assert restored.type is ConnectionType.SSH
    assert restored.auth.method is AuthMethod.KEY
    assert restored.options.env == {"A": "B"}
    assert restored.variables == [Variable("A", "B")]


def test_decode_direct_branches() -> None:
    assert _decode("x", int | str, "p") == "x"
    assert _decode([], list, "p") == []
    assert _decode({}, dict, "p") == {}
    assert _decode(None, str | None, "p") is None

    with pytest.raises(ValidationError) as caught:
        _decode([], dict[str, str], "p")
    assert caught.value.code == "type"


def test_encode_direct_branches() -> None:
    assert _encode((1, 2)) == [1, 2]
    assert _encode(7) == 7


# ---------------------------------------------------------------------------
# ValidationError surface
# ---------------------------------------------------------------------------


def test_validation_error_exposes_plan_issue_format() -> None:
    error = ValidationError("connections[3].port", "range", "port must be 1..65535")
    assert error.path == "connections[3].port"
    assert error.code == "range"
    assert error.message == "port must be 1..65535"
    assert error.severity == "error"
    assert error.to_dict() == {
        "path": "connections[3].port",
        "code": "range",
        "message": "port must be 1..65535",
        "severity": "error",
    }
    assert str(error) == "connections[3].port: port must be 1..65535"
    assert isinstance(error, ValueError)


# ---------------------------------------------------------------------------
# P4-11: SSH port forwards
# ---------------------------------------------------------------------------


def test_port_forward_defaults() -> None:
    forward = PortForward()
    assert forward.kind is ForwardKind.LOCAL
    assert forward.listen_host == "127.0.0.1"
    assert forward.listen_port == 0
    assert forward.target_host == ""
    assert forward.target_port == 0
    assert forward.enabled is True


@pytest.mark.parametrize("port", [-1, 65536, 100000])
def test_port_forward_rejects_out_of_range_ports(port: int) -> None:
    with pytest.raises(ValidationError) as excinfo:
        PortForward(listen_port=port)
    assert "listen_port" in str(excinfo.value)
    with pytest.raises(ValidationError):
        PortForward(target_port=port)


def test_port_forward_accepts_the_port_range() -> None:
    assert PortForward(listen_port=1).listen_port == 1
    assert PortForward(listen_port=65535, target_port=65535).target_port == 65535


def test_port_forward_kind_is_an_enum() -> None:
    assert PortForward(kind="remote").kind is ForwardKind.REMOTE
    assert PortForward(kind="dynamic").kind is ForwardKind.DYNAMIC
    with pytest.raises(ValidationError):
        PortForward(kind="sideways")


def test_port_forward_validate_requires_a_target_for_local_and_remote() -> None:
    PortForward(listen_port=5432, target_host="db", target_port=5432).validate()
    with pytest.raises(ValidationError):
        PortForward(listen_port=5432).validate()
    with pytest.raises(ValidationError):
        PortForward(listen_port=5432, target_host="db").validate()


def test_port_forward_validate_dynamic_needs_no_target() -> None:
    PortForward(kind=ForwardKind.DYNAMIC, listen_port=1080).validate()


def test_port_forward_validate_requires_a_listen_port() -> None:
    with pytest.raises(ValidationError):
        PortForward(target_host="db", target_port=5432).validate()


def test_connection_forwards_round_trip() -> None:
    forwards = [
        PortForward(listen_port=5432, target_host="db.internal", target_port=5432),
        PortForward(
            kind=ForwardKind.DYNAMIC,
            listen_port=1080,
            enabled=False,
        ),
    ]
    connection = make_connection(forwards=forwards)
    restored = Connection.from_dict(connection.to_dict())

    assert len(restored.forwards) == 2
    assert restored.forwards[0].kind is ForwardKind.LOCAL
    assert restored.forwards[0].listen_port == 5432
    assert restored.forwards[0].target_host == "db.internal"
    assert restored.forwards[1].kind is ForwardKind.DYNAMIC
    assert restored.forwards[1].enabled is False


def test_connection_without_forwards_serialises_an_empty_list() -> None:
    assert make_connection().to_dict()["forwards"] == []


def test_connection_rejects_more_than_sixteen_forwards() -> None:
    forwards = [PortForward(listen_port=5000 + i) for i in range(17)]
    with pytest.raises(ValidationError) as excinfo:
        make_connection(forwards=forwards)
    assert "forwards" in str(excinfo.value)


def test_connection_rejects_a_non_port_forward_list() -> None:
    with pytest.raises(ValidationError):
        make_connection(forwards=["not a forward"])  # type: ignore[list-item]


def test_connection_allows_sixteen_forwards() -> None:
    forwards = [PortForward(listen_port=5000 + i) for i in range(16)]
    assert len(make_connection(forwards=forwards).forwards) == 16
