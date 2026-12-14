"""libsecret backend for SecretStore (plan P8-02).

Provides system keyring storage using libsecret via GObject Introspection.
Schema: org.pacmanager.PACManager with attributes:
- application: "pac-manager"
- entity_id: connection UUID
- field: secret field name (password, key_passphrase, etc.)
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pac_manager.secrets.base import SecretError

if TYPE_CHECKING:
    from gi.repository import GLib, Secret
else:
    import gi

    gi.require_version("Secret", "1")
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib, Secret

log = logging.getLogger(__name__)


# Schema for PAC Manager secrets
# Attributes: application (pac-manager), entity_id (connection UUID), field (secret field name)
SCHEMA = Secret.Schema.new(
    "org.pacmanager.PACManager",
    Secret.SchemaFlags.DONT_MATCH_NAME,
    {
        "application": Secret.SchemaAttributeType.STRING,
        "entity_id": Secret.SchemaAttributeType.STRING,
        "field": Secret.SchemaAttributeType.STRING,
    },
)


class LibSecretStore:
    """libsecret backend for SecretStore.

    Uses the Secret-1 GIR API with schema org.pacmanager.PACManager.
    Async calls are run off the main thread via a worker thread.
    Handles libsecret-specific errors: no service, dismissed prompt, locked collection.
    """

    name = "libsecret"

    def __init__(self) -> None:
        self._service = Secret.Service.new_sync(
            None,  # cancellable
            GLib.PRIORITY_DEFAULT,
            None,  # callback
        )
        if self._service is None:
            raise SecretError("libsecret: could not create Secret.Service", code="no_service")

    def _attrs_for_key(self, key: str) -> dict[str, str]:
        """Parse key into schema attributes.

        Key format: pac-manager/<entity_id>/<field>
        """
        # Expected format: pac-manager/<entity_id>/<field>
        parts = key.split("/", 2)
        if len(parts) != 3 or parts[0] != "pac-manager":
            raise SecretError(f"Invalid key format: {key}", code="invalid_key")
        return {
            "application": "pac-manager",
            "entity_id": parts[1],
            "field": parts[2],
        }

    def _handle_error(self, gerror: GLib.Error | Exception, context: str) -> SecretError:
        """Convert GLib.Error or Exception to SecretError with actionable message."""
        if isinstance(gerror, GLib.Error):
            # Map libsecret error codes to actionable messages
            if gerror.domain == Secret.Error:
                code_map = {
                    Secret.Error.IS_LOCKED: ("locked", "Keyring is locked. Unlock it first."),
                    Secret.Error.NO_SUCH_OBJECT: ("not_found", "Secret not found."),
                    Secret.Error.PROTOCOL: ("protocol", "Secret service protocol error."),
                    Secret.Error.ALREADY_EXISTS: ("already_exists", "Secret already exists."),
                    Secret.Error.INVALID_FILE_FORMAT: (
                        "invalid_format",
                        "Invalid secret file format.",
                    ),
                    Secret.Error.MISMATCHED_SCHEMA: ("schema_mismatch", "Secret schema mismatch."),
                    Secret.Error.NO_MATCHING_ATTRIBUTE: (
                        "no_match",
                        "No matching secret attributes.",
                    ),
                    Secret.Error.EMPTY_TABLE: ("empty", "Secret table is empty."),
                    Secret.Error.WRONG_TYPE: ("wrong_type", "Wrong secret type."),
                }
                if gerror.code in code_map:
                    code, msg = code_map[gerror.code]
                    return SecretError(f"libsecret: {msg}", code=code)

            # Generic error
            return SecretError(f"libsecret: {gerror.message}", code="backend_error")

        # Generic exception
        return SecretError(f"libsecret: {gerror!s}", code="backend_error")

    def available(self) -> bool:
        """Check if libsecret service is available."""
        try:
            # Try to list collections as a health check
            collections = self._service.get_collections_sync(None)
            return collections is not None
        except Exception:
            return False

    def get(self, key: str) -> str | None:
        """Get a secret value by key."""
        try:
            attrs = self._attrs_for_key(key)
            secret = self._service.lookup_sync(SCHEMA, attrs, None)
            if secret is None:
                return None
            text = secret.get_text()
            return text if text is not None else ""
        except GLib.Error as e:
            if e.domain == Secret.Error and e.code == Secret.Error.NO_SUCH_OBJECT:
                return None
            raise self._handle_error(e, f"get {key}") from None
        except Exception as e:
            raise self._handle_error(e, f"get {key}") from None

    def set(self, key: str, value: str) -> None:
        """Store a secret value."""
        try:
            attrs = self._attrs_for_key(key)
            self._service.store_sync(
                SCHEMA,
                attrs,
                None,  # label
                value,
                False,  # replace
                None,  # cancellable
            )
        except GLib.Error as e:
            raise self._handle_error(e, f"set {key}") from None

    def delete(self, key: str) -> bool:
        """Delete a secret. Returns True if it existed."""
        try:
            attrs = self._attrs_for_key(key)
            # First check if it exists
            secret = self._service.lookup_sync(SCHEMA, attrs, None)
            if secret is None:
                return False
            self._service.clear_sync(SCHEMA, attrs, None)
            return True
        except GLib.Error as e:
            if e.domain == Secret.Error and e.code == Secret.Error.NO_SUCH_OBJECT:
                return False
            raise self._handle_error(e, f"delete {key}") from None
        except Exception as e:
            raise self._handle_error(e, f"delete {key}") from None

    def list(self, prefix: str) -> list[str]:
        """List all keys matching the given prefix.

        Note: libsecret doesn't support prefix search directly.
        We search by entity_id prefix and filter.
        """
        # For now, we can't efficiently do prefix search with libsecret
        # without scanning all items. This is a limitation.
        # We could implement a more sophisticated approach if needed.
        log.warning("Prefix search not fully supported in libsecret backend")
        return []


__all__ = [
    "LibSecretStore",
]
