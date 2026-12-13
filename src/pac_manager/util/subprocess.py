"""Safe local subprocess execution (plan §4.10, P4-07).

Never builds shell strings; always uses argv lists. Includes timeout,
output capture, and redaction support.
"""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass

from pac_manager.core.variables import ExpansionContext, expand

logger = logging.getLogger(__name__)


class LocalCommandError(Exception):
    """Raised when a local command fails to execute or returns non-zero."""

    def __init__(
        self,
        message: str,
        *,
        command: str | None = None,
        argv: Sequence[str] | None = None,
        exit_code: int | None = None,
        stdout: str | None = None,
        stderr: str | None = None,
    ) -> None:
        super().__init__(message)
        self.command = command
        self.argv = argv
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr


@dataclass
class LocalCommandResult:
    """Result of a local command execution."""

    exit_code: int
    stdout: str
    stderr: str
    argv: list[str]

    @property
    def success(self) -> bool:
        return self.exit_code == 0


def _split_command(command: str) -> list[str]:
    """Split a command string into argv using shell-like rules (no shell expansion).

    This is a safe subset of shlex that does not perform variable expansion,
    globbing, or any shell features. It only handles quoting.
    """
    try:
        return shlex.split(command, posix=True)
    except ValueError as exc:
        raise LocalCommandError(f"failed to parse command: {exc}", command=command) from None


def run_local_command(
    command: str,
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    timeout: float = 30.0,
    capture_output: bool = True,
    check: bool = True,
    redact_values: Sequence[str] = (),
) -> LocalCommandResult:
    """Run a local command safely with argv list, timeout, and output capture.

    Args:
        command: Command string to execute (will be split with shlex).
        env: Environment variables to add/override.
        cwd: Working directory.
        timeout: Timeout in seconds.
        capture_output: Whether to capture stdout/stderr.
        check: If True, raise LocalCommandError on non-zero exit.
        redact_values: Values to redact from logs (secrets).

    Returns:
        LocalCommandResult with exit code, stdout, stderr, and argv.

    Raises:
        LocalCommandError: If command fails to start, times out,
            or exits non-zero (when check=True).
    """
    argv = _split_command(command)
    if not argv:
        raise LocalCommandError("empty command", command=command)

    # Build environment
    full_env = dict(os.environ)
    if env:
        full_env.update(env)

    # Redact sensitive values from command for logging
    def _redact(text: str) -> str:
        result = text
        for value in redact_values:
            if value:
                result = result.replace(value, "***REDACTED***")
        return result

    logger.info("Running local command: %s", _redact(" ".join(shlex.quote(a) for a in argv)))

    try:
        result = subprocess.run(
            argv,
            env=full_env,
            cwd=cwd,
            timeout=timeout,
            capture_output=capture_output,
            text=True,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        logger.error("Local command timed out after %.1fs: %s", timeout, _redact(command))
        raise LocalCommandError(
            f"command timed out after {timeout}s",
            command=command,
            argv=argv,
        ) from exc
    except FileNotFoundError as exc:
        logger.error("Local command not found: %s", _redact(argv[0]))
        raise LocalCommandError(
            f"command not found: {argv[0]}",
            command=command,
            argv=argv,
        ) from exc
    except Exception as exc:
        logger.exception("Failed to run local command: %s", _redact(command))
        raise LocalCommandError(
            f"failed to run command: {exc}",
            command=command,
            argv=argv,
        ) from exc

    stdout = result.stdout or ""
    stderr = result.stderr or ""

    if capture_output:
        logger.debug(
            "Local command exited %d: stdout=%s stderr=%s",
            result.returncode,
            _redact(stdout[:200]),
            _redact(stderr[:200]),
        )

    if check and result.returncode != 0:
        logger.error(
            "Local command failed (exit %d): %s",
            result.returncode,
            _redact(command),
        )
        raise LocalCommandError(
            f"command exited with code {result.returncode}",
            command=command,
            argv=argv,
            exit_code=result.returncode,
            stdout=stdout,
            stderr=stderr,
        )

    return LocalCommandResult(
        exit_code=result.returncode,
        stdout=stdout,
        stderr=stderr,
        argv=argv,
    )


def run_local_commands(
    commands: Sequence[str],
    *,
    context: ExpansionContext,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    timeout: float = 30.0,
    check: bool = True,
    redact_values: Sequence[str] = (),
) -> list[LocalCommandResult]:
    """Run multiple local commands with variable expansion.

    Each command is expanded using the provided ExpansionContext, then executed.
    Expansion warnings are collected in the context.

    Args:
        commands: List of command strings (may contain <V:...>, <GV:...>, etc.).
        context: ExpansionContext with variables, globals, environ, etc.
        env: Additional environment variables.
        cwd: Working directory.
        timeout: Timeout per command in seconds.
        check: If True, raise on first non-zero exit.
        redact_values: Values to redact from logs.

    Returns:
        List of LocalCommandResult for each command.

    Raises:
        LocalCommandError: If any command fails (when check=True).
        ValidationError: If expansion fails (e.g., <ASK:> in non-interactive context).
    """
    results: list[LocalCommandResult] = []
    for cmd in commands:
        # Expand variables in the command
        expanded_cmd = expand(cmd, context)
        if context.warnings:
            for warning in context.warnings:
                logger.warning("Variable expansion warning: %s", warning.message)

        if not expanded_cmd.strip():
            logger.debug("Skipping empty command after expansion: %s", cmd)
            continue

        # Merge context.environ with provided env (context takes precedence for expansion,
        # but provided env overrides for actual subprocess env)
        merged_env = dict(context.environ)
        if env:
            merged_env.update(env)

        result = run_local_command(
            expanded_cmd,
            env=merged_env,
            cwd=cwd,
            timeout=timeout,
            check=check,
            redact_values=redact_values,
        )
        results.append(result)

    return results


__all__ = [
    "LocalCommandError",
    "LocalCommandResult",
    "run_local_command",
    "run_local_commands",
]
