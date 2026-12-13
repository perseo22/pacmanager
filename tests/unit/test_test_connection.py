"""Tests for connection test utilities (P4-09)."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import pytest

from pac_manager.core.model import ConnectionType
from pac_manager.util.test_connection import (
    ConnectionTester,
    TestCancelled,
    TestError,
    TestResult,
    run_connection_test,
)


class TestTestResult:
    """Tests for TestResult dataclass."""

    def test_success_result(self) -> None:
        """Test creating a success result."""
        result = TestResult.success_result(
            "success message",
            stdout="out",
            stderr="err",
            exit_code=0,
            command="test_cmd",
        )
        assert result.success is True
        assert result.message == "success message"
        assert result.stdout == "out"
        assert result.stderr == "err"
        assert result.exit_code == 0
        assert result.command == "test_cmd"

    def test_error_result(self) -> None:
        """Test creating an error result."""
        result = TestResult.error_result(
            "error message",
            stdout="out",
            stderr="err",
            exit_code=1,
            command="test_cmd",
        )
        assert result.success is False
        assert result.message == "error message"
        assert result.stdout == "out"
        assert result.stderr == "err"
        assert result.exit_code == 1
        assert result.command == "test_cmd"


class TestConnectionTester:
    """Tests for ConnectionTester class."""

    def test_init_default_timeout(self) -> None:
        """Test default timeout initialization."""
        tester = ConnectionTester()
        assert tester._timeout == 10.0
        assert tester._cancelled is False
        assert tester._process is None

    def test_init_custom_timeout(self) -> None:
        """Test custom timeout initialization."""
        tester = ConnectionTester(timeout=30.0)
        assert tester._timeout == 30.0

    def test_cancel(self) -> None:
        """Test cancelling a test."""
        tester = ConnectionTester()
        tester.cancel()
        assert tester._cancelled is True

    def test_cancel_with_running_process(self) -> None:
        """Test cancelling a running process."""
        tester = ConnectionTester()
        mock_process = MagicMock()
        mock_process.poll.return_value = None  # Process is running
        tester._process = mock_process

        tester.cancel()

        assert tester._cancelled is True
        mock_process.terminate.assert_called_once()

    def test_check_cancelled_raises(self) -> None:
        """Test that _check_cancelled raises when cancelled."""
        tester = ConnectionTester()
        tester.cancel()
        with pytest.raises(TestCancelled):
            tester._check_cancelled()

    def test_check_cancelled_not_raises(self) -> None:
        """Test that _check_cancelled doesn't raise when not cancelled."""
        tester = ConnectionTester()
        tester._check_cancelled()  # Should not raise

    @patch("subprocess.Popen")
    def test_test_ssh_success(self, mock_popen: MagicMock) -> None:
        """Test successful SSH connection test."""
        tester = ConnectionTester(timeout=5.0)

        mock_process = MagicMock()
        mock_process.communicate.return_value = ("success output", "")
        mock_process.returncode = 0
        mock_popen.return_value = mock_process

        result = tester.test_ssh(
            host="example.com",
            port=22,
            user="testuser",
            auth_method="password",
        )

        assert result.success is True
        assert "successful" in result.message
        assert result.exit_code == 0
        assert "example.com" in result.command

        # Verify ssh command was called with correct args
        mock_popen.assert_called_once()
        call_args = mock_popen.call_args[0][0]
        assert call_args[0] == "ssh"
        assert "-o" in call_args
        assert "BatchMode=yes" in call_args
        assert "ConnectTimeout=5" in call_args
        assert "StrictHostKeyChecking=no" in call_args
        assert "example.com" in call_args

    @patch("subprocess.Popen")
    def test_test_ssh_permission_denied(self, mock_popen: MagicMock) -> None:
        """Test SSH test with permission denied."""
        tester = ConnectionTester(timeout=5.0)

        mock_process = MagicMock()
        mock_process.communicate.return_value = ("", "Permission denied (publickey)")
        mock_process.returncode = 255
        mock_popen.return_value = mock_process

        result = tester.test_ssh(host="example.com")

        assert result.success is False
        assert "Authentication failed" in result.message
        assert result.exit_code == 255

    @patch("subprocess.Popen")
    def test_test_ssh_hostname_resolution_failed(self, mock_popen: MagicMock) -> None:
        """Test SSH test with hostname resolution failure."""
        tester = ConnectionTester(timeout=5.0)

        mock_process = MagicMock()
        mock_process.communicate.return_value = ("", "Could not resolve hostname")
        mock_process.returncode = 255
        mock_popen.return_value = mock_process

        result = tester.test_ssh(host="nonexistent.example.com")

        assert result.success is False
        assert "Hostname resolution failed" in result.message

    @patch("subprocess.Popen")
    def test_test_ssh_connection_refused(self, mock_popen: MagicMock) -> None:
        """Test SSH test with connection refused."""
        tester = ConnectionTester(timeout=5.0)

        mock_process = MagicMock()
        mock_process.communicate.return_value = ("", "Connection refused")
        mock_process.returncode = 255
        mock_popen.return_value = mock_process

        result = tester.test_ssh(host="example.com")

        assert result.success is False
        assert "Connection refused" in result.message

    @patch("subprocess.Popen")
    def test_test_ssh_timeout(self, mock_popen: MagicMock) -> None:
        """Test SSH test timeout."""
        tester = ConnectionTester(timeout=5.0)

        mock_process = MagicMock()
        mock_process.communicate.side_effect = subprocess.TimeoutExpired("ssh", 5.0)
        mock_popen.return_value = mock_process

        result = tester.test_ssh(host="example.com")

        assert result.success is False
        assert "timed out" in result.message.lower()
        mock_process.kill.assert_called_once()

    def test_test_ssh_ssh_not_found(self) -> None:
        """Test SSH test when ssh command not found."""
        tester = ConnectionTester(timeout=5.0)

        with patch("subprocess.Popen", side_effect=FileNotFoundError("ssh not found")):
            result = tester.test_ssh(host="example.com")

        assert result.success is False
        assert "ssh command not found" in result.message

    def test_test_local_success(self) -> None:
        """Test successful local shell test."""
        tester = ConnectionTester()

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout="Local shell test successful\n",
                stderr="",
            )
            result = tester.test_local(binary="/bin/bash")

        assert result.success is True
        assert "successful" in result.message
        assert result.command == "/bin/bash"

    def test_test_local_binary_not_found(self) -> None:
        """Test local shell test when binary not found."""
        tester = ConnectionTester()

        with patch("os.path.exists", return_value=False):
            result = tester.test_local(binary="/nonexistent/bash")

        assert result.success is False
        assert "not found" in result.message

    def test_test_local_failure(self) -> None:
        """Test local shell test failure."""
        tester = ConnectionTester()

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=1,
                stdout="",
                stderr="command not found",
            )
            result = tester.test_local(binary="/bin/bash")

        assert result.success is False
        assert "failed" in result.message

    def test_test_external_binary_success(self) -> None:
        """Test successful external binary test."""
        tester = ConnectionTester()

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout="usage: xfreerdp [options]",
                stderr="",
            )
            result = tester.test_external_binary("xfreerdp", ["--version"])

        assert result.success is True
        assert "found and executable" in result.message

    def test_test_external_binary_not_found(self) -> None:
        """Test external binary not found."""
        tester = ConnectionTester()

        with patch("subprocess.run", side_effect=FileNotFoundError("not found")):
            result = tester.test_external_binary("nonexistent", ["--version"])

        assert result.success is False
        assert "not found in PATH" in result.message

    def test_test_command_success(self) -> None:
        """Test successful custom command test."""
        tester = ConnectionTester()

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout="usage: docker [options]",
                stderr="",
            )
            result = tester.test_command("docker exec -it container /bin/bash")

        assert result.success is True
        assert "successful" in result.message

    def test_test_command_empty(self) -> None:
        """Test empty custom command."""
        tester = ConnectionTester()

        result = tester.test_command("")

        assert result.success is False
        assert "Empty command" in result.message

    def test_test_command_not_found(self) -> None:
        """Test custom command not found."""
        tester = ConnectionTester()

        with patch("subprocess.run", side_effect=FileNotFoundError("not found")):
            result = tester.test_command("nonexistent command")

        assert result.success is False
        assert "not found" in result.message


class TestTestConnectionFunction:
    """Tests for the run_connection_test convenience function."""

    def test_convenience_function_ssh(self) -> None:
        """Test run_connection_test with SSH type."""
        with patch.object(ConnectionTester, "test_connection") as mock_test:
            mock_test.return_value = TestResult.success_result("SSH OK")
            result = run_connection_test(ConnectionType.SSH, host="example.com", timeout=5.0)

        assert result.success is True
        mock_test.assert_called_once()

    def test_convenience_function_local(self) -> None:
        """Test run_connection_test with LOCAL type."""
        with patch.object(ConnectionTester, "test_connection") as mock_test:
            mock_test.return_value = TestResult.success_result("Local OK")
            result = run_connection_test(ConnectionType.LOCAL, binary="/bin/bash", timeout=5.0)

        assert result.success is True

    def test_convenience_function_rdp(self) -> None:
        """Test run_connection_test with RDP type."""
        with patch.object(ConnectionTester, "test_connection") as mock_test:
            mock_test.return_value = TestResult.success_result("RDP OK")
            result = run_connection_test(ConnectionType.RDP, timeout=5.0)

        assert result.success is True


class TestTestCancelled:
    """Tests for TestCancelled exception."""

    def test_test_cancelled(self) -> None:
        """Test TestCancelled exception."""
        exc = TestCancelled("Test cancelled")
        assert str(exc) == "Test cancelled"


class TestTestError:
    """Tests for TestError exception."""

    def test_test_error(self) -> None:
        """Test TestError exception."""
        exc = TestError("Test error", command="test_cmd")
        assert str(exc) == "Test error"
        assert exc.command == "test_cmd"

    def test_test_error_no_command(self) -> None:
        """Test TestError without command."""
        exc = TestError("Test error")
        assert str(exc) == "Test error"
        assert exc.command is None
