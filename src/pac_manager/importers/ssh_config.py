"""OpenSSH client-config importer (``~/.ssh/config``).

Parses ``Host`` blocks into v5 SSH connections.  Only connection-relevant
directives are mapped (HostName / Port / User / IdentityFile); the rest
(ProxyJump, Include, forwards, Match blocks, wildcard patterns) is reported
as dropped so the user knows what did not make it across.

``ssh_config`` stores no passwords, so nothing secret is migrated.
"""

from __future__ import annotations

import shlex
import uuid
from typing import Any

from pac_manager.core.model import (
    AuthMethod,
    AuthSettings,
    Connection,
    ConnectionType,
)
from pac_manager.core.schema import default_document
from pac_manager.importers.report import ImportReport, ImportWarning

#: Directives that are connection-relevant but have no v5 equivalent yet.
_UNSUPPORTED = (
    "proxyjump",
    "proxycommand",
    "include",
    "identityagent",
    "forwardagent",
    "localforward",
    "remoteforward",
    "dynamicforward",
    "setenv",
    "sendenv",
)


def _parse_blocks(text: str) -> list[tuple[str, list[str], dict[str, str]]]:
    """Split ssh_config text into (kind, names, directives) blocks."""
    blocks: list[tuple[str, list[str], dict[str, str]]] = []
    current: tuple[str, list[str], dict[str, str]] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            parts = shlex.split(line, comments=True)
        except ValueError:  # unbalanced quotes — keep the line as one token blob
            parts = line.split()
        if not parts:
            continue
        directive = parts[0].lower()
        args = parts[1:]
        if directive in ("host", "match"):
            current = (directive, args, {})
            blocks.append(current)
        elif current is not None:
            key = directive
            value = " ".join(args)
            if key not in current[2]:
                current[2][key] = value
    return blocks


def convert(text: str) -> tuple[dict[str, Any], ImportReport]:
    """Convert ssh_config *text* to a v5 document dict plus an ImportReport."""
    report = ImportReport()
    report.counts["source_file"] = "ssh_config"

    connections: list[Connection] = []
    seen_names: set[str] = set()

    for kind, names, directives in _parse_blocks(text):
        if kind == "match":
            report.add_dropped("Match blocks")
            continue
        if not names:
            continue
        if any("*" in n or "?" in n for n in names):
            report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=names[0],
                    category="dropped",
                    message="Wildcard Host patterns cannot be imported; skipped.",
                    legacy_path="ssh_config",
                )
            )
            continue

        name = names[0]
        if name in seen_names:
            report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=name,
                    category="dropped",
                    message="Duplicate host name; later block skipped.",
                    legacy_path="ssh_config",
                )
            )
            continue
        seen_names.add(name)

        for directive in directives:
            if directive in _UNSUPPORTED:
                report.add_dropped(f"ssh_config {directive}")

        host = directives.get("hostname") or name
        port: int | None = None
        port_text = directives.get("port", "").strip()
        if port_text:
            try:
                port = int(port_text)
            except ValueError:
                report.add_warning(
                    ImportWarning(
                        entity_id=None,
                        entity_name=name,
                        category="dropped",
                        message=f"Port {port_text!r} is not a number; using default.",
                        legacy_path="ssh_config",
                    )
                )
        key_file = directives.get("identityfile")
        auth = (
            AuthSettings(method=AuthMethod.KEY, key_file=key_file) if key_file else AuthSettings()
        )

        connections.append(
            Connection(
                id=uuid.uuid4().hex,
                name=name,
                type=ConnectionType.SSH,
                host=host,
                port=port,
                user=directives.get("user") or None,
                auth=auth,
                description="Imported from OpenSSH config",
            )
        )

    document = default_document()
    document["connections"] = [c.to_dict() for c in connections]
    report.counts["connections"] = len(connections)
    return document, report


__all__ = ["convert"]
