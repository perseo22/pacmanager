"""Connection test utilities (P4-09).

Provides async connection testing for SSH, local shell, RDP, VNC, Telnet,
MOSH, and Custom Command connections. Uses subprocess with timeout and
cancellation support.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
import threading
from dataclasses import dataclass
from typing import Any

from pac_manager.core.model import ConnectionType

log = logging.getLogger(__name__)


class TestCancelled(Exception):
    """Raised when a connection test is cancelled by the user."""

    __test__ = False  # not a pytest test class (name starts with "Test")
    pass


class TestError(Exception):
    """Raised when a connection test fails to execute."""

    __test__ = False  # not a pytest test class (name starts with "Test")

    def __init__(self, message: str, *, command: str | None = None) -> None:
        super().__init__(message)
        self.command = command


@dataclass
class TestResult:
    """Result of a connection test."""

    __test__ = False  # not a pytest test class (name starts with "Test")

    success: bool
    message: str
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    command: str | None = None

    @classmethod
    def success_result(cls, message: str, **kwargs: Any) -> TestResult:
        return cls(success=True, message=message, **kwargs)

    @classmethod
    def error_result(cls, message: str, **kwargs: Any) -> TestResult:
        return cls(success=False, message=message, **kwargs)


class ConnectionTester:
    """Tests connections asynchronously with cancellation support."""

    def __init__(self, timeout: float = 10.0) -> None:
        """Initialize the connection tester.

        Args:
            timeout: Default timeout in seconds for test commands.
        """
        self._timeout = timeout
        self._cancelled = False
        self._process: subprocess.Popen[Any] | None = None
        self._lock = threading.Lock()

    def cancel(self) -> None:
        """Cancel any running test."""
        with self._lock:
            self._cancelled = True
            if self._process and self._process.poll() is None:
                try:
                    self._process.terminate()
                    log.debug("Test process terminated")
                except Exception as e:
                    log.debug("Error terminating test process: %s", e)

    def _check_cancelled(self) -> None:
        """Check if test was cancelled and raise if so."""
        with self._lock:
            if self._cancelled:
                raise TestCancelled("Test cancelled by user")

    def test_ssh(
        self,
        host: str,
        port: int = 22,
        user: str | None = None,
        auth_method: str = "password",
        key_file: str | None = None,
        timeout: float | None = None,
    ) -> TestResult:
        """Test an SSH connection using batch mode.

        Uses `ssh -o BatchMode=yes -o ConnectTimeout=5` to test without
        interactive password prompts.

        Args:
            host: Target hostname or IP.
            port: SSH port.
            user: Username (optional).
            auth_method: Authentication method (password, key, agent).
            key_file: Path to private key (for key auth).
            timeout: Override default timeout.

        Returns:
            TestResult with success status and details.
        """
        test_timeout = timeout or self._timeout
        self._check_cancelled()

        # Build SSH command for batch mode test
        cmd = ["ssh"]
        cmd.extend(["-o", "BatchMode=yes"])
        cmd.extend(["-o", f"ConnectTimeout={int(test_timeout)}"])
        cmd.extend(["-o", "StrictHostKeyChecking=no"])
        cmd.extend(["-o", "UserKnownHostsFile=/dev/null"])
        cmd.extend(["-o", "PasswordAuthentication=no"])
        cmd.extend(["-o", "PubkeyAuthentication=yes"])

        if port != 22:
            cmd.extend(["-p", str(port)])
        if user:
            cmd.extend(["-l", user])
        if auth_method == "key" and key_file:
            cmd.extend(["-i", key_file])

        cmd.append(host)
        cmd.append("echo 'SSH test successful'")

        command_str = " ".join(shlex.quote(c) for c in cmd)
        log.info("Testing SSH connection: %s", command_str)

        self._check_cancelled()

        try:
            with self._lock:
                self._process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            self._check_cancelled()

            try:
                stdout, stderr = self._process.communicate(timeout=test_timeout)
                exit_code = self._process.returncode
            except subprocess.TimeoutExpired:
                with self._lock:
                    if self._process:
                        self._process.kill()
                return TestResult.error_result(
                    f"Connection timed out after {test_timeout}s",
                    command=command_str,
                    exit_code=None,
                )
            finally:
                with self._lock:
                    self._process = None

            self._check_cancelled()

            if exit_code == 0:
                return TestResult.success_result(
                    "SSH connection successful",
                    stdout=stdout,
                    stderr=stderr,
                    exit_code=exit_code,
                    command=command_str,
                )
            else:
                # Check for specific error types
                error_msg = stderr.strip() if stderr else "Unknown error"
                if "Permission denied" in error_msg:
                    return TestResult.error_result(
                        f"Authentication failed: {error_msg}",
                        stdout=stdout,
                        stderr=stderr,
                        exit_code=exit_code,
                        command=command_str,
                    )
                elif "Could not resolve hostname" in error_msg:
                    return TestResult.error_result(
                        f"Hostname resolution failed: {error_msg}",
                        stdout=stdout,
                        stderr=stderr,
                        exit_code=exit_code,
                        command=command_str,
                    )
                elif "Connection refused" in error_msg:
                    return TestResult.error_result(
                        f"Connection refused: {error_msg}",
                        stdout=stdout,
                        stderr=stderr,
                        exit_code=exit_code,
                        command=command_str,
                    )
                elif "timed out" in error_msg.lower():
                    return TestResult.error_result(
                        f"Connection timed out: {error_msg}",
                        stdout=stdout,
                        stderr=stderr,
                        exit_code=exit_code,
                        command=command_str,
                    )
                else:
                    return TestResult.error_result(
                        f"SSH test failed (exit {exit_code}): {error_msg}",
                        stdout=stdout,
                        stderr=stderr,
                        exit_code=exit_code,
                        command=command_str,
                    )

        except TestCancelled:
            return TestResult.error_result("Test cancelled by user", command=command_str)
        except FileNotFoundError:
            return TestResult.error_result("ssh command not found", command=command_str)
        except Exception as e:
            log.exception("Error testing SSH connection")
            return TestResult.error_result(f"Test error: {e}", command=command_str)

    def test_local(self, binary: str = "/bin/bash") -> TestResult:
        """Test a local shell by checking if the binary exists and runs.

        Args:
            binary: Path to shell binary.

        Returns:
            TestResult with success status.
        """
        self._check_cancelled()

        try:
            import os

            if not os.path.exists(binary):
                return TestResult.error_result(
                    f"Shell binary not found: {binary}",
                    command=binary,
                )

            # Test that it runs
            result = subprocess.run(
                [binary, "-c", "echo 'Local shell test successful'"],
                capture_output=True,
                text=True,
                timeout=5.0,
            )

            if result.returncode == 0:
                return TestResult.success_result(
                    "Local shell test successful",
                    stdout=result.stdout,
                    stderr=result.stderr,
                    exit_code=result.returncode,
                    command=binary,
                )
            else:
                return TestResult.error_result(
                    f"Shell test failed (exit {result.returncode}): {result.stderr}",
                    stdout=result.stdout,
                    stderr=result.stderr,
                    exit_code=result.returncode,
                    command=binary,
                )

        except subprocess.TimeoutExpired:
            return TestResult.error_result("Shell test timed out", command=binary)
        except TestCancelled:
            return TestResult.error_result("Test cancelled by user", command=binary)
        except Exception as e:
            log.exception("Error testing local shell")
            return TestResult.error_result(f"Test error: {e}", command=binary)

    def test_external_binary(self, binary: str, args: list[str] | None = None) -> TestResult:
        """Test an external binary (RDP, VNC, etc.) by checking if it exists and runs.

        Args:
            binary: Binary name or path.
            args: Optional test arguments.

        Returns:
            TestResult with success status.
        """
        self._check_cancelled()

        test_args = args or ["--help"]
        command_str = " ".join(shlex.quote(c) for c in [binary, *test_args])

        try:
            result = subprocess.run(
                [binary, *test_args],
                capture_output=True,
                text=True,
                timeout=5.0,
            )

            # For --help, non-zero exit might still mean binary exists
            # (some tools return non-zero for --help)
            stdout_lower = result.stdout.lower()
            stderr_lower = result.stderr.lower()
            if result.returncode == 0 or "usage" in stdout_lower or "usage" in stderr_lower:
                return TestResult.success_result(
                    f"{binary} found and executable",
                    stdout=result.stdout[:500],
                    stderr=result.stderr[:500],
                    exit_code=result.returncode,
                    command=command_str,
                )
            else:
                return TestResult.error_result(
                    f"{binary} test failed (exit {result.returncode})",
                    stdout=result.stdout[:500],
                    stderr=result.stderr[:500],
                    exit_code=result.returncode,
                    command=command_str,
                )

        except FileNotFoundError:
            return TestResult.error_result(
                f"{binary} not found in PATH",
                command=command_str,
            )
        except subprocess.TimeoutExpired:
            return TestResult.error_result(f"{binary} test timed out", command=command_str)
        except TestCancelled:
            return TestResult.error_result("Test cancelled by user", command=command_str)
        except Exception as e:
            log.exception("Error testing external binary %s", binary)
            return TestResult.error_result(f"Test error: {e}", command=command_str)

    def test_command(self, command: str) -> TestResult:
        """Test a custom command by running it with --help or dry-run.

        Args:
            command: Command string to test.

        Returns:
            TestResult with success status.
        """
        self._check_cancelled()

        try:
            argv = shlex.split(command, posix=True)
            if not argv:
                return TestResult.error_result("Empty command", command=command)

            # Try running with --help first
            test_argv = [*argv, "--help"]
            command_str = " ".join(shlex.quote(c) for c in test_argv)

            result = subprocess.run(
                test_argv,
                capture_output=True,
                text=True,
                timeout=5.0,
            )

            stdout_lower = result.stdout.lower()
            stderr_lower = result.stderr.lower()
            if result.returncode == 0 or "usage" in stdout_lower or "usage" in stderr_lower:
                return TestResult.success_result(
                    "Command test successful",
                    stdout=result.stdout[:500],
                    stderr=result.stderr[:500],
                    exit_code=result.returncode,
                    command=command_str,
                )
            else:
                # Try without --help (some commands don't support it)
                result2 = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                )
                if result2.returncode == 0:
                    return TestResult.success_result(
                        "Command test successful",
                        stdout=result2.stdout[:500],
                        stderr=result2.stderr[:500],
                        exit_code=result2.returncode,
                        command=command,
                    )
                return TestResult.error_result(
                    f"Command test failed (exit {result2.returncode})",
                    stdout=result2.stdout[:500],
                    stderr=result2.stderr[:500],
                    exit_code=result2.returncode,
                    command=command,
                )

        except FileNotFoundError:
            return TestResult.error_result("Command not found", command=command)
        except subprocess.TimeoutExpired:
            return TestResult.error_result("Command test timed out", command=command)
        except TestCancelled:
            return TestResult.error_result("Test cancelled by user", command=command)
        except Exception as e:
            log.exception("Error testing command")
            return TestResult.error_result(f"Test error: {e}", command=command)

    def test_connection(
        self,
        conn_type: ConnectionType,
        **kwargs: Any,
    ) -> TestResult:
        """Dispatch to the appropriate test method based on connection type.

        Args:
            conn_type: Type of connection to test.
            **kwargs: Arguments passed to the specific test method.

        Returns:
            TestResult from the specific test.
        """
        if conn_type == ConnectionType.SSH:
            return self.test_ssh(
                host=kwargs.get("host", ""),
                port=kwargs.get("port", 22),
                user=kwargs.get("user"),
                auth_method=kwargs.get("auth_method", "password"),
                key_file=kwargs.get("key_file"),
                timeout=kwargs.get("timeout"),
            )
        elif conn_type == ConnectionType.LOCAL:
            return self.test_local(binary=kwargs.get("binary", "/bin/bash"))
        elif conn_type == ConnectionType.RDP:
            return self.test_external_binary(
                binary=kwargs.get("binary", "xfreerdp"),
                args=kwargs.get("args", ["--version"]),
            )
        elif conn_type == ConnectionType.VNC:
            return self.test_external_binary(
                binary=kwargs.get("binary", "vncviewer"),
                args=kwargs.get("args", ["--help"]),
            )
        elif conn_type == ConnectionType.TELNET:
            return self.test_external_binary(
                binary=kwargs.get("binary", "telnet"),
                args=kwargs.get("args", ["--help"]),
            )
        elif conn_type == ConnectionType.MOSH:
            return self.test_external_binary(
                binary=kwargs.get("binary", "mosh"),
                args=kwargs.get("args", ["--help"]),
            )
        elif conn_type == ConnectionType.COMMAND:
            return self.test_command(kwargs.get("command", ""))
        else:
            return TestResult.error_result(
                f"Unknown connection type: {conn_type}",
                command=str(conn_type),
            )


def run_connection_test(
    conn_type: ConnectionType,
    timeout: float = 10.0,
    **kwargs: Any,
) -> TestResult:
    """Convenience function to test a connection.

    Args:
        conn_type: Type of connection to test.
        timeout: Timeout in seconds.
        **kwargs: Arguments passed to the specific test method.

    Returns:
        TestResult from the test.
    """
    tester = ConnectionTester(timeout=timeout)
    return tester.test_connection(conn_type, **kwargs)
