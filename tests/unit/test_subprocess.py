"""Tests for local command execution (P4-07)."""

from __future__ import annotations

import pytest

from pac_manager.core.variables import ExpansionContext
from pac_manager.util.subprocess import (
    LocalCommandError,
    LocalCommandResult,
    run_local_command,
    run_local_commands,
)


class TestRunLocalCommand:
    """Tests for run_local_command."""

    def test_simple_command(self) -> None:
        """Test running a simple command."""
        result = run_local_command("echo hello", check=True)
        assert result.success
        assert result.stdout.strip() == "hello"
        assert result.exit_code == 0

    def test_command_with_args(self) -> None:
        """Test running a command with arguments."""
        result = run_local_command("echo hello world", check=True)
        assert result.success
        assert result.stdout.strip() == "hello world"

    def test_command_failure(self) -> None:
        """Test that failed commands raise LocalCommandError."""
        with pytest.raises(LocalCommandError) as exc_info:
            run_local_command("false", check=True)
        assert exc_info.value.exit_code == 1

    def test_command_failure_no_check(self) -> None:
        """Test that failed commands return result when check=False."""
        result = run_local_command("false", check=False)
        assert not result.success
        assert result.exit_code == 1

    def test_command_not_found(self) -> None:
        """Test that missing commands raise LocalCommandError."""
        with pytest.raises(LocalCommandError) as exc_info:
            run_local_command("nonexistent_command_xyz_123", check=True)
        # Should get an error about command not found or permission denied
        assert exc_info.value.argv == ["nonexistent_command_xyz_123"]

    def test_command_with_env(self) -> None:
        """Test running command with custom environment."""
        result = run_local_command(
            "printenv MY_VAR",
            env={"MY_VAR": "test_value"},
            check=True,
        )
        assert result.success
        assert result.stdout.strip() == "test_value"

    def test_command_with_cwd(self, tmp_path) -> None:
        """Test running command with custom working directory."""
        # Create a file in the temp directory
        test_file = tmp_path / "test.txt"
        test_file.write_text("content")

        result = run_local_command("cat test.txt", cwd=str(tmp_path), check=True)
        assert result.success
        assert result.stdout.strip() == "content"

    def test_command_timeout(self) -> None:
        """Test command timeout."""
        with pytest.raises(LocalCommandError) as exc_info:
            run_local_command("sleep 10", timeout=0.1, check=True)
        assert "timed out" in str(exc_info.value).lower()

    def test_empty_command(self) -> None:
        """Test that empty command raises error."""
        with pytest.raises(LocalCommandError) as exc_info:
            run_local_command("", check=True)
        assert "empty" in str(exc_info.value).lower()

    def test_quoted_arguments(self) -> None:
        """Test that quoted arguments are handled correctly."""
        result = run_local_command('echo "hello world"', check=True)
        assert result.success
        assert result.stdout.strip() == "hello world"

    def test_single_quoted_arguments(self) -> None:
        """Test that single-quoted arguments are handled correctly."""
        result = run_local_command("echo 'hello world'", check=True)
        assert result.success
        assert result.stdout.strip() == "hello world"


class TestRunLocalCommands:
    """Tests for run_local_commands with variable expansion."""

    def test_multiple_commands(self) -> None:
        """Test running multiple commands."""
        ctx = ExpansionContext()
        results = run_local_commands(
            ["echo first", "echo second"],
            context=ctx,
            check=True,
        )
        assert len(results) == 2
        assert all(r.success for r in results)
        assert results[0].stdout.strip() == "first"
        assert results[1].stdout.strip() == "second"

    def test_variable_expansion(self) -> None:
        """Test variable expansion in commands."""
        ctx = ExpansionContext(
            variables={"NAME": "world"},
            globals={"PREFIX": "hello"},
        )
        results = run_local_commands(
            ["echo <V:NAME>", "echo <GV:PREFIX>"],
            context=ctx,
            check=True,
        )
        assert len(results) == 2
        assert results[0].stdout.strip() == "world"
        assert results[1].stdout.strip() == "hello"

    def test_unknown_variable_preserved(self) -> None:
        """Test that unknown variables are preserved."""
        ctx = ExpansionContext()
        results = run_local_commands(
            ["echo <V:UNKNOWN>"],
            context=ctx,
            check=True,
        )
        # Unknown variables are left as-is
        assert "<V:UNKNOWN>" in results[0].stdout

    def test_empty_command_skipped(self) -> None:
        """Test that empty commands after expansion are skipped."""
        ctx = ExpansionContext(variables={"EMPTY": ""})
        results = run_local_commands(
            ["<V:EMPTY>", "echo kept"],
            context=ctx,
            check=True,
        )
        # Only "echo kept" should run
        assert len(results) == 1
        assert results[0].stdout.strip() == "kept"

    def test_command_failure_stops_execution(self) -> None:
        """Test that command failure stops execution when check=True."""
        ctx = ExpansionContext()
        with pytest.raises(LocalCommandError):
            run_local_commands(
                ["echo first", "false", "echo third"],
                context=ctx,
                check=True,
            )

    def test_command_failure_continues_when_check_false(self) -> None:
        """Test that command failure continues when check=False."""
        ctx = ExpansionContext()
        results = run_local_commands(
            ["echo first", "false", "echo third"],
            context=ctx,
            check=False,
        )
        assert len(results) == 3
        assert results[0].success
        assert not results[1].success
        assert results[2].success

    def test_env_variable_expansion(self) -> None:
        """Test environment variable expansion."""
        ctx = ExpansionContext(environ={"MY_ENV": "from_env"})
        results = run_local_commands(
            ["printenv MY_ENV"],
            context=ctx,
            check=True,
        )
        assert results[0].stdout.strip() == "from_env"

    def test_control_character_expansion(self) -> None:
        """Test control character expansion."""
        ctx = ExpansionContext()
        results = run_local_commands(
            ['printf "A<CTRL_B>C"'],
            context=ctx,
            check=True,
        )
        # CTRL_B is \x02
        assert results[0].stdout == "A\x02C"

    def test_literal_expansion(self) -> None:
        """Test literal token expansion."""
        ctx = ExpansionContext(literals={"UUID": "abc123"})
        results = run_local_commands(
            ["echo <UUID>"],
            context=ctx,
            check=True,
        )
        assert results[0].stdout.strip() == "abc123"


class TestLocalCommandResult:
    """Tests for LocalCommandResult."""

    def test_success_property(self) -> None:
        """Test the success property."""
        result = LocalCommandResult(exit_code=0, stdout="", stderr="", argv=["echo"])
        assert result.success

        result = LocalCommandResult(exit_code=1, stdout="", stderr="", argv=["false"])
        assert not result.success


class TestLocalCommandError:
    """Tests for LocalCommandError."""

    def test_error_attributes(self) -> None:
        """Test that error attributes are set correctly."""
        error = LocalCommandError(
            "test error",
            command="false",
            argv=["false"],
            exit_code=1,
            stdout="out",
            stderr="err",
        )
        assert error.command == "false"
        assert error.argv == ["false"]
        assert error.exit_code == 1
        assert error.stdout == "out"
        assert error.stderr == "err"
