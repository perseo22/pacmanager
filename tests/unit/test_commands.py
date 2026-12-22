"""Tests for the shell-free argv builders (plan P1-08)."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from pac_manager.core.commands import (
    build,
    build_custom,
    build_local,
    build_mosh,
    build_rdp,
    build_ssh,
    build_telnet,
    build_vnc,
    external_client_missing_error,
)
from pac_manager.core.config import ConfigStore
from pac_manager.core.errors import CommandError
from pac_manager.core.model import (
    AuthMethod,
    AuthSettings,
    CommandSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    LocalShellSettings,
    ProxySettings,
    ProxyType,
    Settings,
)


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


HOST = "prod.example.com"
JUMP_ID = uid(50)


def jump_conn(
    host: str = "jump.example.com",
    port: int | None = 22,
    user: str | None = "jumpuser",
) -> Connection:
    """Create a jump connection for testing."""
    return Connection(
        id=JUMP_ID,
        name="Jump Host",
        type=ConnectionType.SSH,
        host=host,
        port=port,
        user=user,
        auth=AuthSettings(),
        proxy=ProxySettings(),
        options=ConnectionOptions(),
        commands=CommandSettings(),
    )


def config_store_with_jump() -> ConfigStore:
    """Create a ConfigStore with a jump connection for testing."""
    import tempfile

    import yaml

    from pac_manager.core.schema import default_document

    doc = default_document()
    doc["connections"].append(jump_conn().to_dict())

    # Create temp file in current directory to avoid permission issues with /tmp
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False, dir=".") as f:
        yaml.safe_dump(doc, f)
        temp_path = f.name

    try:
        store = ConfigStore(Path(temp_path))
        store.load()  # Explicitly load the config
        return store
    finally:
        Path(temp_path).unlink(missing_ok=True)


def conn(
    type_: ConnectionType = ConnectionType.SSH,
    *,
    host: str | None = HOST,
    port: int | None = None,
    user: str | None = None,
    auth: AuthSettings | None = None,
    proxy: ProxySettings | None = None,
    options: ConnectionOptions | None = None,
    commands: CommandSettings | None = None,
    **overrides: Any,
) -> Connection:
    values: dict[str, Any] = {
        "id": uid(1),
        "name": "test",
        "type": type_,
        "host": host,
        "port": port,
        "user": user,
        "auth": auth or AuthSettings(),
        "proxy": proxy or ProxySettings(),
        "options": options or ConnectionOptions(),
        "commands": commands or CommandSettings(),
    }
    values.update(overrides)
    return Connection(**values)


# -- ssh -------------------------------------------------------------------


def test_ssh_golden_argv_with_user_port_and_key() -> None:
    spec = build_ssh(
        conn(
            port=2222,
            user="deploy",
            auth=AuthSettings(method="key", key_file="~/.ssh/id_ed25519"),
        )
    )
    assert spec.argv == [
        "ssh",
        "-p",
        "2222",
        "-l",
        "deploy",
        "-i",
        "~/.ssh/id_ed25519",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "deploy@prod.example.com",
    ]
    assert spec.env == {}
    assert spec.cwd is None


def test_ssh_jump_golden_argv() -> None:
    spec = build_ssh(conn(user="deploy"), jump="jump-user@jump.example.com:2222")
    assert spec.argv == [
        "ssh",
        "-l",
        "deploy",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "-J",
        "jump-user@jump.example.com:2222",
        "deploy@prod.example.com",
    ]


def test_ssh_uses_the_stored_jump_destination_when_not_supplied() -> None:
    spec = build_ssh(
        conn(proxy=ProxySettings(type=ProxyType.JUMP, jump=JUMP_ID)),
        config_store=config_store_with_jump(),
    )
    assert spec.argv == [
        "ssh",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "-J",
        "jumpuser@jump.example.com:22",
        "prod.example.com",
    ]


def test_ssh_rejects_a_jump_proxy_without_a_destination() -> None:
    with pytest.raises(CommandError) as caught:
        build_ssh(conn(proxy=ProxySettings(type=ProxyType.JUMP)))
    assert caught.value.code == "proxy"


def test_ssh_rejects_command_proxies() -> None:
    with pytest.raises(CommandError) as caught:
        build_ssh(conn(proxy=ProxySettings(type=ProxyType.COMMAND, command="nc proxy 22")))
    assert caught.value.code == "proxy"


def test_ssh_command_proxy_without_a_command_is_left_to_later_tasks() -> None:
    spec = build_ssh(conn(proxy=ProxySettings(type=ProxyType.COMMAND)))
    assert spec.argv == [
        "ssh",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "prod.example.com",
    ]


def test_ssh_chained_jump_two_hops() -> None:
    """Test chained jump with two hops (jump1 -> jump2 -> target)."""
    JUMP2_ID = uid(51)
    jump2_conn = Connection(
        id=JUMP2_ID,
        name="Jump Host 2",
        type=ConnectionType.SSH,
        host="jump2.example.com",
        port=2222,
        user="jumpuser2",
        auth=AuthSettings(),
        proxy=ProxySettings(),
        options=ConnectionOptions(),
        commands=CommandSettings(),
    )
    jump1_conn = Connection(
        id=JUMP_ID,
        name="Jump Host 1",
        type=ConnectionType.SSH,
        host="jump1.example.com",
        port=22,
        user="jumpuser1",
        auth=AuthSettings(),
        proxy=ProxySettings(type=ProxyType.JUMP, jump=JUMP2_ID),
        options=ConnectionOptions(),
        commands=CommandSettings(),
    )
    # The target connection should reference jump1 as its proxy
    target_conn = conn(proxy=ProxySettings(type=ProxyType.JUMP, jump=JUMP_ID))

    def config_store_with_chained_jumps() -> ConfigStore:
        import tempfile

        import yaml

        from pac_manager.core.schema import default_document

        doc = default_document()
        doc["connections"].append(jump2_conn.to_dict())
        doc["connections"].append(jump1_conn.to_dict())

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False, dir=".") as f:
            yaml.safe_dump(doc, f)
            temp_path = f.name

        try:
            store = ConfigStore(Path(temp_path))
            store.load()
            return store
        finally:
            Path(temp_path).unlink(missing_ok=True)

    spec = build_ssh(
        target_conn,
        config_store=config_store_with_chained_jumps(),
    )
    # Should chain the jumps: jumpuser1@jump1.example.com:22,jumpuser2@jump2.example.com:2222
    assert spec.argv == [
        "ssh",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "-J",
        "jumpuser1@jump1.example.com:22,jumpuser2@jump2.example.com:2222",
        "prod.example.com",
    ]


def test_ssh_jump_cycle_detection() -> None:
    """Test that cycles in jump chain are detected."""
    # Create a cycle: A -> B -> A
    CYCLE_A_ID = uid(60)
    CYCLE_B_ID = uid(61)

    cycle_b = Connection(
        id=CYCLE_B_ID,
        name="Cycle B",
        type=ConnectionType.SSH,
        host="cycle-b.example.com",
        port=22,
        user="user",
        auth=AuthSettings(),
        proxy=ProxySettings(type=ProxyType.JUMP, jump=CYCLE_A_ID),
        options=ConnectionOptions(),
        commands=CommandSettings(),
    )
    cycle_a = Connection(
        id=CYCLE_A_ID,
        name="Cycle A",
        type=ConnectionType.SSH,
        host="cycle-a.example.com",
        port=22,
        user="user",
        auth=AuthSettings(),
        proxy=ProxySettings(type=ProxyType.JUMP, jump=CYCLE_B_ID),
        options=ConnectionOptions(),
        commands=CommandSettings(),
    )

    def config_store_with_cycle() -> ConfigStore:
        import tempfile

        import yaml

        from pac_manager.core.schema import default_document

        doc = default_document()
        doc["connections"].append(cycle_a.to_dict())
        doc["connections"].append(cycle_b.to_dict())

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False, dir=".") as f:
            yaml.safe_dump(doc, f)
            temp_path = f.name

        try:
            store = ConfigStore(Path(temp_path))
            store.load()
            return store
        finally:
            Path(temp_path).unlink(missing_ok=True)

    with pytest.raises(CommandError) as caught:
        build_ssh(
            conn(proxy=ProxySettings(type=ProxyType.JUMP, jump=CYCLE_A_ID)),
            config_store=config_store_with_cycle(),
        )
    assert caught.value.code == "proxy"
    assert "cycle" in str(caught.value).lower()


def test_ssh_key_method_requires_a_key_file() -> None:
    with pytest.raises(CommandError) as caught:
        build_ssh(conn(auth=AuthSettings(method=AuthMethod.KEY)))
    assert caught.value.code == "auth"
    assert caught.value.path == "auth.key_file"


def test_ssh_no_user_uses_the_bare_host() -> None:
    assert build_ssh(conn()).argv == [
        "ssh",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "prod.example.com",
    ]


def test_ssh_keeps_ipv6_as_one_argument() -> None:
    spec = build_ssh(conn(host="2001:db8::1", user="deploy"))
    assert spec.argv[-1] == "deploy@2001:db8::1"


def test_ssh_appends_extra_args_as_separate_elements() -> None:
    spec = build_ssh(conn(options=ConnectionOptions(extra_args=["-vv", "-o", "Foo=bar"])))
    assert spec.argv == [
        "ssh",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=60",
        "-o",
        "ServerAliveCountMax=3",
        "prod.example.com",
        "-vv",
        "-o",
        "Foo=bar",
    ]


def test_ssh_never_adds_a_password() -> None:
    spec = build_ssh(conn(auth=AuthSettings(method=AuthMethod.PASSWORD)))
    # Password itself should not appear in argv, but "PreferredAuthentications=password" is OK
    joined = " ".join(spec.argv)
    assert "password" not in joined or "PreferredAuthentications=password" in joined
    # More precisely: no item should be exactly "password" or contain a password value
    for item in spec.argv:
        assert item != "password"
        assert not item.startswith("password=")


# -- local -----------------------------------------------------------------


def test_local_golden_argv_uses_global_settings() -> None:
    settings = Settings()
    settings.local_shell = LocalShellSettings(binary="/bin/zsh", options=["-l"], directory="/work")
    spec = build_local(conn(ConnectionType.LOCAL, host=None), settings=settings)

    assert spec.argv == ["/bin/zsh", "-l"]
    assert spec.cwd == "/work"


def test_local_removes_login_flags_when_login_is_disabled() -> None:
    settings = Settings()
    settings.local_shell = LocalShellSettings(binary="/bin/bash", options=["-login"])
    spec = build_local(
        conn(ConnectionType.LOCAL, host=None, commands=CommandSettings(local_shell_login=False)),
        settings=settings,
    )
    assert spec.argv == ["/bin/bash"]


def test_local_cwd_override_wins_over_the_shell_directory() -> None:
    settings = Settings()
    settings.local_shell = LocalShellSettings(directory="/from-settings")
    spec = build_local(conn(ConnectionType.LOCAL, host=None), settings=settings, cwd="/override")
    assert spec.cwd == "/override"


# -- mosh / telnet ---------------------------------------------------------


def test_mosh_golden_argv() -> None:
    spec = build_mosh(conn(ConnectionType.MOSH, port=2222, user="deploy"))
    assert spec.argv == ["mosh", "--ssh=ssh -p 2222", "deploy@prod.example.com"]
    assert spec.notes == ("MOSH needs UDP connectivity",)


def test_mosh_without_a_port_omits_the_ssh_option() -> None:
    assert build_mosh(conn(ConnectionType.MOSH)).argv == ["mosh", "prod.example.com"]


def test_telnet_golden_argv_with_host_and_port_separate() -> None:
    spec = build_telnet(conn(ConnectionType.TELNET, host="2001:db8::1", port=23, user="admin"))
    assert spec.argv == ["telnet", "-l", "admin", "2001:db8::1", "23"]


def test_telnet_without_user_or_port() -> None:
    assert build_telnet(conn(ConnectionType.TELNET)).argv == ["telnet", "prod.example.com"]


# -- rdp / vnc -------------------------------------------------------------


def test_rdp_golden_argv() -> None:
    spec = build_rdp(conn(ConnectionType.RDP, port=3389, user="Administrator"))
    # Enhanced RDP builder includes defaults: resolution, fullscreen, color depth, etc.
    expected = [
        "xfreerdp",
        "/v:prod.example.com:3389",
        "/u:Administrator",
        "/size:1920x1080",
        "/f",
        "/bpp:32",
    ]
    assert spec.argv == expected
    assert spec.notes == ("password is supplied out-of-band, never in argv by default",)


def test_rdp_can_use_wlfreerdp_and_host_only() -> None:
    assert build_rdp(conn(ConnectionType.RDP), binary="wlfreerdp").argv == [
        "wlfreerdp",
        "/v:prod.example.com",
        "/size:1920x1080",
        "/f",
        "/bpp:32",
    ]


def test_vnc_golden_argv_uses_an_explicit_port() -> None:
    spec = build_vnc(conn(ConnectionType.VNC, port=5901))
    # Enhanced VNC builder includes defaults: fullscreen, quality level 6, compress level 6, shared
    assert spec.argv == [
        "vncviewer",
        "prod.example.com:1",
        "-FullScreen",
        "-QualityLevel",
        "6",
        "-CompressLevel",
        "6",
        "-Shared",
    ]
    assert spec.notes == ("password is supplied out-of-band, never in argv by default",)


def test_vnc_without_a_port_uses_the_host() -> None:
    spec = build_vnc(conn(ConnectionType.VNC))
    assert spec.argv == [
        "vncviewer",
        "prod.example.com",
        "-FullScreen",
        "-QualityLevel",
        "6",
        "-CompressLevel",
        "6",
        "-Shared",
    ]


# -- custom ----------------------------------------------------------------


def test_custom_golden_argv() -> None:
    spec = build_custom(
        conn(
            ConnectionType.COMMAND,
            host=None,
            options=ConnectionOptions(extra_args=["/usr/bin/tool", "--flag", "value with space"]),
        )
    )
    assert spec.argv == ["/usr/bin/tool", "--flag", "value with space"]
    assert spec.notes == ("custom argv runs without a shell",)


def test_custom_falls_back_to_the_host_as_the_executable() -> None:
    assert build_custom(conn(ConnectionType.COMMAND, host="/bin/tool")).argv == ["/bin/tool"]


def test_custom_requires_an_argv_or_host() -> None:
    with pytest.raises(CommandError) as caught:
        build_custom(conn(ConnectionType.COMMAND, host=None))
    assert caught.value.code == "required"


# -- env and dispatcher ----------------------------------------------------


def test_env_merges_connection_options_and_overrides() -> None:
    spec = build_ssh(
        conn(options=ConnectionOptions(env={"A": "1", "B": "2"})),
        env={"B": "override", "C": "3"},
    )
    assert spec.env == {"A": "1", "B": "override", "C": "3"}


def test_env_values_must_be_strings() -> None:
    connection = conn()
    connection.options.env["A"] = 1  # type: ignore[assignment]
    with pytest.raises(CommandError):
        build_ssh(connection)


def test_env_override_keys_must_be_strings() -> None:
    with pytest.raises(CommandError):
        build_ssh(conn(), env={1: "x"})  # type: ignore[dict-item]


@pytest.mark.parametrize(
    ("type_", "builder"),
    [
        (ConnectionType.SSH, build_ssh),
        (ConnectionType.LOCAL, build_local),
        (ConnectionType.MOSH, build_mosh),
        (ConnectionType.TELNET, build_telnet),
        (ConnectionType.RDP, build_rdp),
        (ConnectionType.VNC, build_vnc),
        (ConnectionType.COMMAND, build_custom),
    ],
)
def test_build_dispatches_by_type(type_: ConnectionType, builder: Any) -> None:
    host = None if type_ is ConnectionType.LOCAL else HOST
    connection = conn(type_, host=host)
    assert build(connection).argv == builder(connection).argv


def test_build_rejects_an_unknown_type() -> None:
    connection = conn()
    connection.type = "bogus"  # type: ignore[assignment]
    with pytest.raises(CommandError) as caught:
        build(connection)
    assert caught.value.code == "type"


# -- validation ------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("host", None, "required"),
        ("host", "   ", "required"),
        ("port", 0, "range"),
        ("port", 65536, "range"),
        ("port", True, "range"),
        ("port", "22", "range"),
    ],
)
def test_invalid_fields_raise_before_spawn(field: str, value: Any, code: str) -> None:
    connection = conn()
    setattr(connection, field, value)
    with pytest.raises(CommandError) as caught:
        build_ssh(connection)
    assert caught.value.code == code


BUILDERS = {
    ConnectionType.SSH: build_ssh,
    ConnectionType.LOCAL: build_local,
    ConnectionType.MOSH: build_mosh,
    ConnectionType.TELNET: build_telnet,
    ConnectionType.RDP: build_rdp,
    ConnectionType.VNC: build_vnc,
    ConnectionType.COMMAND: build_custom,
}


@pytest.mark.parametrize("type_", list(BUILDERS))
def test_each_builder_rejects_the_wrong_connection_type(type_: ConnectionType) -> None:
    wrong = ConnectionType.VNC if type_ != ConnectionType.VNC else ConnectionType.SSH
    with pytest.raises(CommandError) as caught:
        BUILDERS[type_](conn(wrong))
    assert caught.value.code == "type"


def test_extra_args_must_all_be_strings() -> None:
    connection = conn()
    connection.options.extra_args = [1]  # type: ignore[list-item]
    with pytest.raises(CommandError) as caught:
        build_ssh(connection)
    assert caught.value.path == "options.extra_args"
    assert caught.value.code == "type"


def test_key_auth_password_fallback_only_when_password_available() -> None:
    """Key auth allows a publickey->password fallback only when a password
    is actually stored for the connection (legacy asbru behaviour for
    key+password profiles); otherwise it fails fast on publickey.
    Desktop report 2026-12-17: 'DemoBalancer' was denied with
    Permission denied (publickey) although asbru fell back to the password.
    """
    conn = Connection(
        id=uuid.uuid4().hex,
        name="k",
        type=ConnectionType.SSH,
        host="h",
        auth=AuthSettings(method=AuthMethod.KEY, key_file="~/.ssh/id_rsa"),
    )

    spec = build_ssh(conn, password_available=False)
    assert "PreferredAuthentications=publickey" in spec.argv

    spec = build_ssh(conn, password_available=True)
    assert "PreferredAuthentications=publickey,password,keyboard-interactive" in spec.argv


# ---------------------------------------------------------------------------
# P4-11: SSH port forwards (-L / -R / -D)
# ---------------------------------------------------------------------------


def local_forward(**overrides: Any):  # type: ignore[no-untyped-def]
    from pac_manager.core.model import ForwardKind, PortForward

    defaults: dict[str, Any] = {
        "kind": ForwardKind.LOCAL,
        "listen_host": "127.0.0.1",
        "listen_port": 5432,
        "target_host": "db.internal",
        "target_port": 5432,
    }
    defaults.update(overrides)
    return PortForward(**defaults)


def test_ssh_local_forward_golden_argv() -> None:
    """A local forward becomes ``-L bind:listen:target:targetport``."""
    spec = build_ssh(conn(forwards=[local_forward()]))
    assert spec.argv[-3:] == [
        "-L",
        "127.0.0.1:5432:db.internal:5432",
        "prod.example.com",
    ], spec.argv


def test_ssh_remote_forward_golden_argv() -> None:
    from pac_manager.core.model import ForwardKind

    spec = build_ssh(
        conn(
            forwards=[
                local_forward(
                    kind=ForwardKind.REMOTE,
                    listen_port=9000,
                    target_host="localhost",
                    target_port=80,
                )
            ]
        )
    )
    assert "-R" in spec.argv
    assert "127.0.0.1:9000:localhost:80" in spec.argv


def test_ssh_dynamic_forward_golden_argv() -> None:
    """A SOCKS forward needs no target."""
    from pac_manager.core.model import ForwardKind

    spec = build_ssh(
        conn(
            forwards=[
                local_forward(
                    kind=ForwardKind.DYNAMIC, listen_port=1080, target_host="", target_port=0
                )
            ]
        )
    )
    assert "-D" in spec.argv
    assert "127.0.0.1:1080" in spec.argv


def test_ssh_forwards_keep_their_list_order() -> None:
    from pac_manager.core.model import ForwardKind

    spec = build_ssh(
        conn(
            forwards=[
                local_forward(listen_port=5432),
                local_forward(kind=ForwardKind.DYNAMIC, listen_port=1080),
                local_forward(kind=ForwardKind.REMOTE, listen_port=9000),
            ]
        )
    )
    flags = [spec.argv[i] for i in range(len(spec.argv)) if spec.argv[i] in {"-L", "-R", "-D"}]
    assert flags == ["-L", "-D", "-R"]


def test_ssh_disabled_forward_is_skipped() -> None:
    spec = build_ssh(conn(forwards=[local_forward(enabled=False), local_forward(listen_port=8443)]))
    assert spec.argv.count("-L") == 1
    assert "127.0.0.1:8443:db.internal:5432" in spec.argv


def test_ssh_forward_without_a_listen_host_omits_the_bind() -> None:
    """An empty bind address lets ssh choose, rather than emitting ``:5432``."""
    spec = build_ssh(conn(forwards=[local_forward(listen_host="")]))
    assert "5432:db.internal:5432" in spec.argv
    assert "127.0.0.1:5432:db.internal:5432" not in spec.argv


def test_ssh_forward_before_a_jump_proxy() -> None:
    """Forwards are emitted before the destination, after the jump proxy."""
    spec = build_ssh(conn(forwards=[local_forward()]), jump="jump.example.com:22")
    jump_at = spec.argv.index("-J")
    forward_at = spec.argv.index("-L")
    assert jump_at < forward_at < len(spec.argv) - 1


def test_ssh_local_forward_requires_a_target() -> None:
    with pytest.raises(CommandError) as excinfo:
        build_ssh(conn(forwards=[local_forward(target_host="", target_port=0)]))
    assert excinfo.value.code == "forward"
    assert "forwards[0].target" in str(excinfo.value)


def test_ssh_forward_requires_a_listen_port() -> None:
    with pytest.raises(CommandError) as excinfo:
        build_ssh(conn(forwards=[local_forward(listen_port=0)]))
    assert excinfo.value.code == "forward"
    assert "forwards[0].listen_port" in str(excinfo.value)


def test_ssh_forward_path_names_the_offending_index() -> None:
    from pac_manager.core.model import ForwardKind

    with pytest.raises(CommandError) as excinfo:
        build_ssh(
            conn(
                forwards=[
                    local_forward(),
                    local_forward(kind=ForwardKind.DYNAMIC, listen_port=0),
                ]
            )
        )
    assert "forwards[1]" in str(excinfo.value)


def test_non_ssh_connections_ignore_forwards() -> None:
    """Forwards are an SSH concept; a local shell must not grow ``-L``."""
    spec = build_local(conn(ConnectionType.LOCAL, host=None, forwards=[local_forward()]))
    assert "-L" not in spec.argv
    assert "-D" not in spec.argv


# -- external client availability ------------------------------------------


def test_external_client_missing_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing RDP/VNC client is reported (with the fallback binary); else None.

    Mirrors what the launcher's ``_resolve_executable`` would raise, so the UI
    can warn before spawning (and before creating a tab).
    """
    rdp = conn(ConnectionType.RDP, port=3389)
    vnc = conn(ConnectionType.VNC, port=5901)
    ssh = conn(ConnectionType.SSH)

    # Nothing installed: the detect helpers fall back to xfreerdp / vncviewer.
    monkeypatch.setattr("pac_manager.core.commands._binary_exists", lambda b: False)
    assert external_client_missing_error(rdp) == "executable not found in PATH: xfreerdp"
    assert external_client_missing_error(vnc) == "executable not found in PATH: vncviewer"
    # Non-external types are never reported.
    assert external_client_missing_error(ssh) is None

    # A client is installed: no error for any type.
    monkeypatch.setattr("pac_manager.core.commands._binary_exists", lambda b: True)
    assert external_client_missing_error(rdp) is None
    assert external_client_missing_error(vnc) is None
    assert external_client_missing_error(ssh) is None
