"""Move saved secrets between secret-store backends.

Used when the user switches the secret backend (Preferences → Secrets, or the
``pac secrets migrate`` command): the passwords saved under the *old* backend
have to be copied into the *new* one, or they would be orphaned. The copy is
verified key-by-key so a partial/failed migration is reported instead of
silently losing credentials.

Backends are used only through the :class:`~pac_manager.secrets.base.SecretStore`
protocol, so any pair (encrypted, keyring/Secret Service, KeePass, memory) works.
An encrypted *source* must already be unlocked (the caller prompts for the master
password first); a locked store raises :class SecretStoreLocked, which is caught
and reported rather than crashing the migration.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from pac_manager.secrets.base import SecretError, SecretStore

log = logging.getLogger(__name__)

#: Every PAC Manager secret key starts with this prefix.
PREFIX = "pac-manager/"


@dataclass
class MigrationResult:
    """Outcome of a :func:`migrate_secrets` run."""

    moved: int = 0
    total: int = 0
    skipped: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """True when every discovered secret was copied and verified."""
        return not self.errors


def migrate_secrets(
    source: SecretStore,
    target: SecretStore,
    *,
    prefix: str = PREFIX,
    verify: bool = True,
) -> MigrationResult:
    """Copy every secret under *prefix* from *source* into *target*.

    Each value is read from *source*, written to *target*, and (by default) read
    back to confirm it matches. Keys that cannot be read/written/verified are
    reported in :attr:`MigrationResult.errors`; the migration never deletes from
    the source, so the old backend keeps its copies until the user removes them.
    """
    result = MigrationResult()
    try:
        keys = source.list(prefix)
    except SecretError as e:
        log.warning("secret migration: cannot list source backend: %s", e)
        result.errors.append(("", str(e)))
        return result

    result.total = len(keys)
    for key in keys:
        try:
            value = source.get(key)
        except SecretError as e:
            result.errors.append((key, str(e)))
            continue
        if value is None:
            result.skipped.append(key)
            continue
        try:
            target.set(key, value)
        except SecretError as e:
            result.errors.append((key, str(e)))
            continue
        if verify:
            try:
                read_back = target.get(key)
            except SecretError as e:
                result.errors.append((key, str(e)))
                continue
            if read_back != value:
                result.errors.append((key, "verification mismatch"))
                continue
        result.moved += 1

    log.info(
        "secret migration %s -> %s: %d/%d moved, %d skipped, %d errors",
        getattr(source, "name", "?"),
        getattr(target, "name", "?"),
        result.moved,
        result.total,
        len(result.skipped),
        len(result.errors),
    )
    return result


__all__ = ["PREFIX", "MigrationResult", "migrate_secrets"]
