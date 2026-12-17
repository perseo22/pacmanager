"""PuTTY session importer (saved-session ``.ini``/``config`` files).

PuTTY stores one section per saved session (``[name]`` with ``HostName``,
``Port``, ``UserName``, ``PubkeyFile``…); generic sections (``[SSH]``,
``[Terminal]``, …) carry no HostName and are skipped.  Folder structures
(``~/.putty/sessions/<group>/<name>/config``) are not modelled — the wizard
imports a single file, so sessions stay top level.

PuTTY stores no passwords, so nothing secret is migrated.
"""

from __future__ import annotations

import configparser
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

#: PuTTY's own config sections, never sessions.
_SKIP_SECTIONS = {
    "hyper",
    "ssh",
    "x11",
    "terminal",
    "presentation",
    "logs",
    "telnet",
    "rlogin",
    "serial",
    "raw",
    "ldp",
    "sftp",
    "proxy",
}


def convert(text: str) -> tuple[dict[str, Any], ImportReport]:
    """Convert PuTTY *text* (INI) to a v5 document plus an ImportReport."""
    report = ImportReport()
    report.counts["source_file"] = "putty"

    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ValueError(f"not a valid PuTTY ini file: {exc}") from exc

    connections: list[Connection] = []
    seen_names: set[str] = set()

    for section in parser.sections():
        if section.strip().lower() in _SKIP_SECTIONS:
            continue
        options = {key.lower(): value for key, value in parser[section].items()}
        host = (options.get("hostname") or "").strip()
        if not host:
            continue

        name = section.strip()
        if name in seen_names:
            report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=name,
                    category="dropped",
                    message="Duplicate session name; later section skipped.",
                    legacy_path="putty",
                )
            )
            continue
        seen_names.add(name)

        port: int | None = None
        port_text = (options.get("port") or "").strip()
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
                        legacy_path="putty",
                    )
                )

        key_file = (options.get("pubkeyfile") or "").strip() or None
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
                user=(options.get("username") or "").strip() or None,
                auth=auth,
                description="Imported from PuTTY sessions",
            )
        )

    document = default_document()
    document["connections"] = [c.to_dict() for c in connections]
    report.counts["connections"] = len(connections)
    return document, report


__all__ = ["convert"]
