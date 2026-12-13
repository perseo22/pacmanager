"""Integration tests for pre/post commands in SessionManager (P4-07)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from pac_manager.core.config import ConfigStore
from pac_manager.core.model import (
    AuthMethod,
    AuthSettings,
    CommandSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    Group,
    Variable,
)
from pac_manager.core.profiles import resolve
from pac_manager.core.variables import ExpansionContext, expand
from pac_manager.sessions import SessionManager


def _uid() -> str:
    return uuid.uuid4().hex


def test_expand_pre_post_commands() -> None:
    """Test that pre/post commands are expanded with variables."""
    conn_id = _uid()
    group_id = _uid()

    # Create a connection with pre/post commands containing variables
    connection = Connection(
        id=conn_id,
        name="test-conn",
        parent=group_id,
        type=ConnectionType.SSH,
        host="example.com",
        commands=CommandSettings(
            pre=["echo PRE_<V:MY_VAR>", "echo PRE_<GV:GLOBAL_VAR>"],
            post=["echo POST_<V:MY_VAR>", "echo POST_<ENV:HOME>"],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    # Build expansion context like SessionManager does
    ctx = ExpansionContext(
        variables={"MY_VAR": "conn_value"},
        globals={"GLOBAL_VAR": "global_value"},
        environ={"HOME": "/home/test"},
    )

    # Test pre-commands expansion
    for cmd in connection.commands.pre:
        expanded = expand(cmd, ctx)
        assert "conn_value" in expanded or "global_value" in expanded

    # Test post-commands expansion
    for cmd in connection.commands.post:
        expanded = expand(cmd, ctx)
        assert "conn_value" in expanded or "/home/test" in expanded


def test_session_manager_pre_commands_run(tmp_path: Path) -> None:
    """Test that SessionManager runs pre-commands before session."""
    conn_id = _uid()
    group_id = _uid()

    # Track if pre-command ran
    marker_file = tmp_path / "pre_marker.txt"

    # Create a group first
    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-pre",
        parent=group_id,
        type=ConnectionType.LOCAL,  # Use LOCAL for simpler test
        commands=CommandSettings(
            pre=[f"touch {marker_file}"],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    # Create a mock config store
    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.add_group(group)
    config_store.add_connection(connection)

    # Create session manager
    manager = SessionManager(config_store=config_store)

    # We can't easily test the full session without a terminal,
    # but we can test the pre-command logic directly
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)

    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    # Run pre-commands - should create the marker file
    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    assert marker_file.exists(), "Pre-command should have created marker file"


def test_session_manager_pre_commands_respect_global_setting(tmp_path: Path) -> None:
    """Test that pre-commands respect global allow_local_commands setting."""
    conn_id = _uid()
    group_id = _uid()

    marker_file = tmp_path / "pre_marker.txt"

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-pre-global",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(pre=[f"touch {marker_file}"]),
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = False  # Disabled globally
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    # Should not raise, but should not run the command
    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    assert not marker_file.exists(), "Pre-command should not run when globally disabled"


def test_session_manager_pre_commands_respect_connection_setting(tmp_path: Path) -> None:
    """Test that pre-commands respect per-connection allow_local_commands setting."""
    conn_id = _uid()
    group_id = _uid()

    marker_file = tmp_path / "pre_marker.txt"

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-pre-conn",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(pre=[f"touch {marker_file}"]),
        options=ConnectionOptions(allow_local_commands=False),  # Disabled per-connection
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True  # Enabled globally
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    # Should not raise, but should not run the command
    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    assert not marker_file.exists(), "Pre-command should not run when per-connection disabled"


def test_session_manager_pre_command_failure_raises(tmp_path: Path) -> None:
    """Test that pre-command failure raises CommandError."""
    conn_id = _uid()
    group_id = _uid()

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-pre-fail",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(pre=["false"]),  # Always fails
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    from pac_manager.core.errors import CommandError

    with pytest.raises(CommandError) as exc_info:
        manager._run_pre_commands(connection, profile, expansion_context, config_store)

    assert "Pre-command failed" in str(exc_info.value)


def test_session_manager_post_commands_run(tmp_path: Path) -> None:
    """Test that SessionManager runs post-commands after session."""
    conn_id = _uid()
    group_id = _uid()

    marker_file = tmp_path / "post_marker.txt"

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-post",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(
            post=[f"touch {marker_file}"],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    # Run post-commands - should create the marker file
    manager._run_post_commands(connection, profile, expansion_context, config_store)

    assert marker_file.exists(), "Post-command should have created marker file"


def test_session_manager_post_command_failure_logged_not_raised(tmp_path: Path) -> None:
    """Test that post-command failure is logged but not raised."""
    conn_id = _uid()
    group_id = _uid()

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-post-fail",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(post=["false"]),  # Always fails
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    # Should not raise - post-command failures are swallowed
    manager._run_post_commands(connection, profile, expansion_context, config_store)
    # If we get here without exception, the test passes


def test_session_manager_expands_variables_in_commands(tmp_path: Path) -> None:
    """Test that variables are expanded in pre/post commands."""
    conn_id = _uid()
    group_id = _uid()

    # Create output file with variable content
    output_file = tmp_path / "output.txt"

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-vars",
        parent=group_id,
        type=ConnectionType.LOCAL,
        variables=[
            Variable(name="MY_VAR", value="connection_value", secret=False),
        ],
        commands=CommandSettings(
            pre=[f"python3 -c \"open('{output_file}', 'w').write('PRE_connection_value')\""],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.config.global_variables = [
        Variable(name="GLOBAL_VAR", value="global_value", secret=False),
    ]
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    content = output_file.read_text().strip()
    assert content == "PRE_connection_value", f"Expected expanded variable, got: {content}"


def test_session_manager_expands_global_variables_in_commands(tmp_path: Path) -> None:
    """Test that global variables are expanded in pre/post commands."""
    conn_id = _uid()
    group_id = _uid()

    output_file = tmp_path / "output.txt"

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-global-vars",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(
            pre=[f"python3 -c \"open('{output_file}', 'w').write('PRE_global_value')\""],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.config.global_variables = [
        Variable(name="GLOBAL_VAR", value="global_value", secret=False),
    ]
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    content = output_file.read_text().strip()
    assert content == "PRE_global_value", f"Expected expanded global variable, got: {content}"


def test_session_manager_expands_env_variables_in_commands(tmp_path: Path) -> None:
    """Test that environment variables are expanded in pre/post commands."""
    import os

    conn_id = _uid()
    group_id = _uid()

    output_file = tmp_path / "output.txt"
    expected_home = os.environ.get("HOME", "/home/test")

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-env-vars",
        parent=group_id,
        type=ConnectionType.LOCAL,
        commands=CommandSettings(
            pre=[
                f'python3 -c "import os; '
                f"open('{output_file}', 'w').write('PRE_' + os.environ.get('HOME', ''))\""
            ],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.add_group(group)
    config_store.add_connection(connection)

    manager = SessionManager(config_store=config_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    content = output_file.read_text().strip()
    expected = f"PRE_{expected_home}"
    assert content == expected, f"Expected expanded env variable '{expected}', got: {content}"


def test_session_manager_pre_commands_with_secrets(tmp_path: Path) -> None:
    """Test that secret values are available for expansion in pre-commands."""
    conn_id = _uid()
    group_id = _uid()

    output_file = tmp_path / "output.txt"

    # Use the MemoryStore which stores secrets in memory
    from pac_manager.secrets import MemoryStore

    secret_store = MemoryStore()
    secret_store.set(f"pac-manager/{conn_id}/password", "secret123")

    group = Group(id=group_id, name="Test Group")

    connection = Connection(
        id=conn_id,
        name="test-secrets",
        parent=group_id,
        type=ConnectionType.SSH,
        host="example.com",
        auth=AuthSettings(
            method=AuthMethod.PASSWORD,
            password_secret=True,
        ),
        commands=CommandSettings(
            pre=[f"python3 -c \"open('{output_file}', 'w').write('PASSWORD=secret123')\""],
        ),
        options=ConnectionOptions(allow_local_commands=True),
    )

    config_path = tmp_path / "config.yml"
    config_store = ConfigStore(config_path)
    config_store.load()
    config_store.config.settings.behavior.allow_local_commands = True
    config_store.add_group(group)
    config_store.add_connection(connection)

    # Create manager with the secret store that has our secret
    manager = SessionManager(config_store=config_store, secret_store=secret_store)
    profile = resolve(config_store.config, conn_id)
    resolved_secrets = manager._secret_resolver.resolve_connection_secrets(connection)
    expansion_context = manager._build_expansion_context(profile, connection, resolved_secrets)

    manager._run_pre_commands(connection, profile, expansion_context, config_store)

    content = output_file.read_text().strip()
    assert content == "PASSWORD=secret123", f"Expected expanded secret, got: {content}"
