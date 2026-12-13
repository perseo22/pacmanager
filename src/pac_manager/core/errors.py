"""Domain exceptions shared by the GTK-free core.

The plan's §5.7 validation format is represented by :class:`ValidationIssue`.
A :class:`ValidationError` carries exactly one issue; callers may collect
several issues in a later ``ConfigStore.validate`` pass, but individual entity
constructors fail fast with the first problem and a field path.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


class PacManagerError(Exception):
    """Base class for expected, user-presentable application errors."""


@dataclass(frozen=True)
class ValidationIssue:
    """One machine-readable validation problem (plan §5.7)."""

    path: str
    code: str
    message: str
    severity: str = "error"

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-compatible representation from plan §5.7."""
        return asdict(self)


class ValidationError(PacManagerError, ValueError):
    """A value failed entity validation; ``path`` names the offending field."""

    def __init__(
        self,
        path: str,
        code: str,
        message: str,
        *,
        severity: str = "error",
    ) -> None:
        self.issue = ValidationIssue(path, code, message, severity)
        super().__init__(f"{path}: {message}")

    @property
    def path(self) -> str:
        """Field path such as ``port`` or ``expect.rules[0].expect``."""
        return self.issue.path

    @property
    def code(self) -> str:
        """Stable machine-readable category (``range``, ``enum``, ...)."""
        return self.issue.code

    @property
    def message(self) -> str:
        """Human-readable explanation."""
        return self.issue.message

    @property
    def severity(self) -> str:
        """``error`` blocks loading; ``warning`` is advisory."""
        return self.issue.severity

    def to_dict(self) -> dict[str, Any]:
        """Return the plan §5.7 issue dictionary."""
        return self.issue.to_dict()


class TreeError(PacManagerError, ValueError):
    """An invalid tree operation: missing node, cycle, or wrong parent kind."""

    def __init__(self, message: str, *, path: str = "tree", code: str = "tree") -> None:
        self.path = path
        self.code = code
        super().__init__(f"{path}: {message}")


class ConfigError(PacManagerError):
    """Base class for configuration storage failures."""


class ConfigLockError(ConfigError):
    """Another process or store already holds the configuration lock."""


class ConfigConflictError(ConfigError):
    """The file changed on disk after it was loaded; refusing to overwrite."""

    def __init__(self, path: str, detail: str = "configuration changed on disk") -> None:
        self.path = path
        self.detail = detail
        super().__init__(f"{path}: {detail}")


class MigrationError(PacManagerError):
    """A document cannot be migrated to the requested schema version."""

    def __init__(
        self,
        message: str,
        *,
        from_version: int | None = None,
        to_version: int | None = None,
    ) -> None:
        self.from_version = from_version
        self.to_version = to_version
        super().__init__(message)


class CommandError(PacManagerError, ValueError):
    """An argv builder rejected a connection before any process is spawned."""

    def __init__(self, message: str, *, path: str = "command", code: str = "command") -> None:
        self.path = path
        self.code = code
        super().__init__(f"{path}: {message}")


class ProtocolError(PacManagerError, ValueError):
    """A backend protocol message was malformed or violated invariants."""

    def __init__(self, message: str, *, code: str = "protocol") -> None:
        self.code = code
        super().__init__(message)


class SpawnError(PacManagerError, OSError):
    """Failed to spawn a child process under a PTY."""

    def __init__(self, message: str, *, errno: int | None = None, code: str = "spawn") -> None:
        self.errno = errno
        self.code = code
        # OSError expects errno as first positional arg or keyword
        if errno is not None:
            super().__init__(errno, message)
        else:
            super().__init__(message)


class BackendError(PacManagerError):
    """A backend process failed to start or communicate."""

    def __init__(self, message: str, *, code: str = "backend") -> None:
        self.code = code
        super().__init__(message)


class SecretError(PacManagerError):
    """A secret storage operation failed."""

    def __init__(self, message: str, *, code: str = "secret") -> None:
        self.code = code
        super().__init__(message)
