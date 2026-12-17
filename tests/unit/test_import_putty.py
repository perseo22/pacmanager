"""Unit tests for the PuTTY session importer (importers/putty.py)."""

from __future__ import annotations

import pytest

from pac_manager.importers import putty

SAMPLE = """
[web-01]
hostName=web-01.example.com
port=22
userName=admin
pubkeyFile=/home/u/.ssh/id_rsa

[Terminal]
LineSpaceLogic=1

[db]
hostname=db.example.com
port=not-a-number
"""


def test_convert_sessions_only() -> None:
    doc, report = putty.convert(SAMPLE)
    conns = doc["connections"]
    assert [c["name"] for c in conns] == ["web-01", "db"]

    web = conns[0]
    assert web["host"] == "web-01.example.com"
    assert web["port"] == 22
    assert web["user"] == "admin"
    assert web["auth"]["method"] == "key"
    assert web["auth"]["key_file"] == "/home/u/.ssh/id_rsa"

    assert conns[1]["port"] is None  # invalid port reported, default kept
    assert report.warnings
    assert report.counts["connections"] == 2


def test_convert_case_insensitive_keys() -> None:
    doc, _report = putty.convert("[s]\nHOSTNAME=h\nPort=2200\nUSERNAME=u\n")
    conn = doc["connections"][0]
    assert conn["host"] == "h"
    assert conn["port"] == 2200
    assert conn["user"] == "u"


def test_convert_without_hostname_sections_ignored() -> None:
    doc, report = putty.convert("[SSH]\nCipher=AES\n[X11]\nForwarding=1\n")
    assert doc["connections"] == []
    assert report.counts["connections"] == 0


def test_convert_invalid_ini_raises() -> None:
    with pytest.raises(ValueError):
        putty.convert("[unclosed\nhostname=x\n")
