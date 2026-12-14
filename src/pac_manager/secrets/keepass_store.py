"""KeePass backend for SecretStore (plan P8-03).

Provides secret storage using KeePassXC database via keepassxc-cli.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pac_manager.secrets.base import SecretError

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)


@dataclass
class _CacheEntry:
    """Cache entry with timestamp."""

    value: str | None
    timestamp: float


class KeepassStoreError(SecretError):
    """Error wrapper for KeePass operations."""

    def __init__(self, message: str, code: str = "keepass") -> None:
        super().__init__(message, code=code)


class KeepassStore:
    """KeePass backend for SecretStore.

    Uses keepassxc-cli to interact with a KeePassXC database.
    Supports database/keyfile configuration, unlocked-DB cache for 15 min
    with explicit "Lock now", timeout/error mapping, and entry autocomplete.
    """

    name = "keepass"

    def __init__(
        self,
        *,
        database: str | None = None,
        keyfile: str | None = None,
        entry_group: str = "PAC Manager",
        cli_path: str | None = None,
        cache_ttl: float = 900.0,  # 15 minutes
    ) -> None:
        self._database = database
        self._keyfile = keyfile
        self._entry_group = entry_group
        self._cli_path = cli_path or "keepassxc-cli"
        self._cache_ttl = cache_ttl
        self._lock = threading.RLock()

        # Cache for unlocked database and entry lookups
        self._unlocked: bool = False
        self._cache: dict[str, _CacheEntry] = {}
        self._cache_lock = threading.RLock()
        self._db_password: str | None = None
        self._db_handle: int | None = None  # Not used directly, but for tracking

    def _build_cli_args(self, subcommand: str, *args: str) -> list[str]:
        """Build keepassxc-cli command line."""
        cmd = [self._cli_path, subcommand]

        if self._database:
            cmd.append(self._database)
        else:
            raise SecretError(
                "KeePass database not configured",
                code="no_database",
            )

        if self._keyfile:
            cmd.extend(["--key-file", self._keyfile])

        cmd.extend(args)
        return cmd

    def _run_cli(
        self,
        args: list[str],
        input_data: str | None = None,
        timeout: float = 30.0,
    ) -> subprocess.CompletedProcess[str]:
        """Run keepassxc-cli command with proper error handling."""
        try:
            result = subprocess.run(
                args,
                input=input_data,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return result
        except subprocess.TimeoutExpired as e:
            raise SecretError(
                f"keepassxc-cli timeout after {timeout}s",
                code="timeout",
            ) from e
        except FileNotFoundError:
            raise SecretError(
                f"keepassxc-cli not found at {self._cli_path}",
                code="cli_not_found",
            ) from None
        except Exception as e:
            raise SecretError(
                f"keepassxc-cli execution failed: {e}",
                code="execution_failed",
            ) from e

    def _parse_error(self, stderr: str, context: str) -> SecretError:
        """Parse stderr to determine error type."""
        stderr_lower = stderr.lower()

        if "unable to open database" in stderr_lower:
            return SecretError(
                "Cannot open database. Check path and keyfile.",
                code="db_open_failed",
            )
        if "wrong password" in stderr_lower or "incorrect password" in stderr_lower:
            return SecretError(
                "Wrong database password",
                code="wrong_password",
            )
        if "locked" in stderr_lower:
            return SecretError(
                "Database is locked. Unlock it first.",
                code="locked",
            )
        if "no such entry" in stderr_lower or "entry not found" in stderr_lower:
            return SecretError(
                "Entry not found",
                code="not_found",
            )
        if "keyfile" in stderr_lower and "invalid" in stderr_lower:
            return SecretError(
                "Invalid keyfile",
                code="invalid_keyfile",
            )
        if "database is locked" in stderr_lower:
            return SecretError(
                "Database is locked. Unlock it first.",
                code="locked",
            )
        if "permission denied" in stderr_lower:
            return SecretError(
                "Permission denied accessing database or keyfile",
                code="permission_denied",
            )

        return SecretError(
            f"keepassxc-cli error: {stderr}",
            code="cli_error",
        )

    def configure(
        self,
        database: str | None = None,
        keyfile: str | None = None,
        entry_group: str | None = None,
    ) -> None:
        """Update database configuration."""
        with self._lock:
            if database is not None:
                self._database = database
            if keyfile is not None:
                self._keyfile = keyfile
            if entry_group is not None:
                self._entry_group = entry_group

    def available(self) -> bool:
        """Check if keepassxc-cli is available and database is configured."""
        if not self._database:
            return False
        try:
            result = subprocess.run(
                [self._cli_path, "--version"],
                capture_output=True,
                timeout=5.0,
            )
            return result.returncode == 0
        except Exception:
            return False

    def _get_password(self) -> str | None:
        """Get database password from cache or prompt."""
        with self._lock:
            if self._db_password is not None:
                return self._db_password
            return None

    def _set_password(self, password: str) -> None:
        """Set database password in cache."""
        with self._lock:
            self._db_password = password

    def _clear_password(self) -> None:
        """Clear cached password."""
        with self._lock:
            self._db_password = None

    def unlock(self, password: str | None = None) -> bool:
        """Unlock the database with password. Returns True on success."""
        if password is None:
            return False

        # Test unlock by trying to list entries
        try:
            cmd = self._build_cli_args("ls")
            result = self._run_cli(cmd, input_data=password)
            if result.returncode == 0:
                with self._lock:
                    self._db_password = password
                return True
            return False
        except SecretError:
            return False

    def _clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()

    def lock(self) -> None:
        """Lock the database (clear cached password)."""
        with self._lock:
            self._db_password = None
            self._clear_cache()

    def is_unlocked(self) -> bool:
        """Check if database is currently unlocked (password cached)."""
        with self._lock:
            return self._db_password is not None

    def get(self, key: str) -> str | None:
        """Get a secret value by key.

        Key format: keepass/<entity_id>/<field>
        """
        # Check cache first
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is not None and time.time() - entry.timestamp < 900.0:  # 15 min TTL
                return entry.value

        # Ensure database is unlocked
        if not self._get_password():
            return None

        try:
            # Parse key: keepass/<entity_id>/<field>
            parts = key.split("/", 2)
            if len(parts) != 3 or parts[0] != "keepass":
                raise SecretError(f"Invalid key format: {key}", code="invalid_key")

            entity_id = parts[1]
            parts[2]

            # Build entry path: <group>/<entity_id>
            entry_path = f"{self._entry_group}/{entity_id}"

            # Run keepassxc-cli show
            cmd = self._build_cli_args(
                "show",
                "-s",  # show password only
                "-a",
                "password",  # show password attribute
                entry_path,
            )
            result = self._run_cli(cmd, input_data=self._get_password())

            if result.returncode != 0:
                error = self._parse_error(result.stderr, f"get {key}")
                if "not found" in result.stderr.lower():
                    return None
                raise error

            value = result.stdout.strip()
            if not value:
                return None

            # Cache the result
            with self._cache_lock:
                self._cache[key] = _CacheEntry(
                    value=value,
                    timestamp=time.time(),
                )
            return value

        except subprocess.TimeoutExpired as e:
            raise SecretError(
                f"keepassxc-cli timeout: {e}",
                code="timeout",
            ) from e
        except SecretError:
            raise
        except Exception as e:
            raise SecretError(f"Failed to get secret: {e}", code="get_failed") from e

    def set(self, key: str, value: str) -> None:
        """Store a secret value.

        Note: This creates/updates an entry in the database.
        """
        # Parse key: keepass/<entity_id>/<field>
        parts = key.split("/", 2)
        if len(parts) != 3 or parts[0] != "keepass":
            raise SecretError(f"Invalid key format: {key}", code="invalid_key")

        entity_id = parts[1]
        parts[2]

        if not self._get_password():
            raise SecretError("Database is locked. Unlock first.", code="locked")

        entry_path = f"{self._entry_group}/{entity_id}"

        # Check if entry exists
        cmd = self._build_cli_args("ls", f"{self._entry_group}/{entity_id}")
        result = self._run_cli(cmd, input_data=self._get_password())

        if result.returncode == 0:
            # Entry exists, edit it
            cmd = self._build_cli_args(
                "edit",
                "--password",  # will prompt for new password
                entry_path,
            )
            # For now, we only support password field
            # Full edit would require interactive mode
            raise SecretError(
                "Editing entries not yet implemented. Use KeePassXC GUI.",
                code="not_implemented",
            )
        else:
            # Create new entry
            cmd = self._build_cli_args(
                "add",
                entry_path,
                "-u",
                "",  # username (empty for password-only)
                "-p",
                "-",  # password from stdin
            )
            # Generate password if value is a password
            self._run_cli(cmd, input_data=value)

    def delete(self, key: str) -> bool:
        """Delete a secret. Returns True if it existed."""
        try:
            parts = key.split("/", 2)
            if len(parts) != 3 or parts[0] != "keepass":
                return False

            entity_id = parts[1]
            entry_path = f"{self._entry_group}/{entity_id}"

            if not self._get_password():
                return False

            cmd = self._build_cli_args("rm", entry_path)
            result = self._run_cli(cmd, input_data=self._get_password())
            if result.returncode == 0:
                # Remove from cache
                with self._cache_lock:
                    self._cache.pop(key, None)
                return True
            return False
        except Exception:
            return False

    def list(self, prefix: str) -> list[str]:
        """List all keys matching the given prefix.

        For KeePass, prefix matching on entity_id.
        """
        if not self._get_password():
            return []

        try:
            # List all entries in the group
            cmd = self._build_cli_args("ls", self._entry_group)
            result = self._run_cli(cmd, input_data=self._get_password())

            if result.returncode != 0:
                return []

            entries = []
            for line in result.stdout.strip().split("\n"):
                line = line.strip()
                if not line:
                    continue
                # Format: "Group/Entry (UUID)"
                # Extract entry name
                entry_name = line.split("(")[0].strip() if "(" in line else line.strip()

                # Convert to our key format: keepass/<entity_id>/password
                # We assume the standard field is "password"
                entries.append(f"keepass/{entry_path_sanitize(entry_name)}/password")

            return [k for k in entries if k.startswith(prefix)]
        except Exception:
            return []


def entry_path_sanitize(name: str) -> str:
    """Sanitize entry name for use in path."""
    # Replace spaces and special chars
    return name.replace(" ", "_").replace("/", "_")


__all__ = [
    "KeepassStore",
]
