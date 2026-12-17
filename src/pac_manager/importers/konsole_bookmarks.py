"""Konsole SSH-bookmarks importer (``~/.local/share/konsole/bookmarks.xml``).

Konsole keeps its SSH bookmarks ("Open Tab → SSH") in an XBEL/KBookmarks
file.  ``ssh://user@host:port/`` entries become SSH connections; the
bookmark folders around them become groups (nested folders nest).
Non-ssh bookmarks (folders, file links) are skipped and counted.

Konsole bookmarks store no passwords, so nothing secret is migrated.
"""

from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urlparse

from pac_manager.core.model import Connection, ConnectionType, Group
from pac_manager.core.schema import default_document
from pac_manager.importers.report import ImportReport, ImportWarning


def _title_of(bookmark: ET.Element) -> str:
    title = bookmark.find("title")
    return (title.text or "").strip() if title is not None and title.text else ""


def convert(text: str) -> tuple[dict[str, Any], ImportReport]:
    """Convert Konsole bookmarks *text* to a v5 document plus an ImportReport."""
    report = ImportReport()
    report.counts["source_file"] = "konsole_bookmarks"

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"not a valid Konsole bookmarks file: {exc}") from exc

    parents: dict[ET.Element, ET.Element] = {}
    for parent in root.iter():
        for child in parent:
            parents[child] = parent

    groups: dict[tuple[str | None, str], Group] = {}

    def group_for(parent_id: str | None, name: str) -> Group:
        key = (parent_id, name)
        existing = groups.get(key)
        if existing is not None:
            return existing
        group = Group(id=uuid.uuid4().hex, name=name, parent=parent_id)
        groups[key] = group
        return group

    connections: list[Connection] = []
    seen_names: set[str] = set()
    ignored = 0

    for bookmark in root.iter("bookmark"):
        href = bookmark.get("href") or ""
        if not href.startswith("ssh://"):
            ignored += 1
            continue

        parsed = urlparse(href)
        host = parsed.hostname
        if not host:
            report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=href,
                    category="dropped",
                    message="Bookmark without a hostname; skipped.",
                    legacy_path="konsole_bookmarks",
                )
            )
            continue

        title = _title_of(bookmark)
        name = title or host
        if name in seen_names:
            report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=name,
                    category="dropped",
                    message="Duplicate bookmark name; skipped.",
                    legacy_path="konsole_bookmarks",
                )
            )
            continue
        seen_names.add(name)

        # Nearest folder ancestors (outermost first) become nested groups.
        parent_id: str | None = None
        chain: list[str] = []
        node = parents.get(bookmark)
        while node is not None:
            node_href = node.get("href") or ""
            if not node_href.startswith("ssh://"):
                node_title = _title_of(node)
                if node_title:
                    chain.append(node_title)
            node = parents.get(node)
        for folder in reversed(chain):
            parent_id = group_for(parent_id, folder).id

        connections.append(
            Connection(
                id=uuid.uuid4().hex,
                name=name,
                type=ConnectionType.SSH,
                host=host,
                port=parsed.port,
                user=parsed.username,
                parent=parent_id,
                description="Imported from Konsole SSH bookmarks",
            )
        )

    document = default_document()
    # v5 keeps groups and connections in ONE list, discriminated by "kind".
    document["connections"] = [g.to_dict() for g in groups.values()] + [
        c.to_dict() for c in connections
    ]
    report.counts["connections"] = len(connections)
    report.counts["groups"] = len(groups)
    if ignored:
        report.add_dropped(f"{ignored} non-ssh bookmark(s)")
    return document, report


__all__ = ["convert"]
