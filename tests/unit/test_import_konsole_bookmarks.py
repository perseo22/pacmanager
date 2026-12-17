"""Unit tests for the Konsole SSH-bookmarks importer (importers/konsole_bookmarks.py)."""

from __future__ import annotations

import pytest

from pac_manager.importers import konsole_bookmarks

SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<xbel xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks">
 <bookmark href="file:///home/david">
  <title>Home</title>
  <bookmark href="ssh://admin@web-01:2222/">
   <title>web-01</title>
  </bookmark>
  <bookmark href="ssh://root@db-01/">
   <title>db-01</title>
  </bookmark>
  <bookmark href="file:///tmp">
   <title>scratch</title>
  </bookmark>
 </bookmark>
</xbel>
"""


def test_convert_entries_and_groups() -> None:
    doc, report = konsole_bookmarks.convert(SAMPLE)
    groups = [e for e in doc["connections"] if e["kind"] == "group"]
    conns = [e for e in doc["connections"] if e["kind"] == "connection"]

    assert [g["name"] for g in groups] == ["Home"]
    assert [c["name"] for c in conns] == ["web-01", "db-01"]
    assert conns[0]["host"] == "web-01"
    assert conns[0]["port"] == 2222
    assert conns[0]["user"] == "admin"
    assert conns[1]["host"] == "db-01"
    assert conns[1]["port"] is None
    # both entries live under the folder group
    assert all(c["parent"] == groups[0]["id"] for c in conns)

    assert report.counts["connections"] == 2
    assert report.counts["groups"] == 1
    assert any("non-ssh" in d for d in report.dropped_features)


def test_convert_titleless_entry_uses_host() -> None:
    sample = SAMPLE.replace("   <title>db-01</title>\n", "")
    doc, _report = konsole_bookmarks.convert(sample)
    conns = [e for e in doc["connections"] if e["kind"] == "connection"]
    assert "db-01" in [c["name"] for c in conns]


def test_convert_invalid_xml_raises() -> None:
    with pytest.raises(ValueError):
        konsole_bookmarks.convert("<xbel><bookmark")


def test_convert_empty_bookmarks() -> None:
    doc, report = konsole_bookmarks.convert(
        '<?xml version="1.0"?><xbel><bookmark href="file:///x"><title>a</title></bookmark></xbel>'
    )
    assert doc["connections"] == []
    assert report.counts["connections"] == 0
