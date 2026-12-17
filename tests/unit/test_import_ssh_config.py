"""Unit tests for the OpenSSH config importer (importers/ssh_config.py)."""

from __future__ import annotations

from pathlib import Path

from pac_manager.importers import ssh_config

SAMPLE = """\
# a comment line
Host web-01 db-01
    HostName 10.0.0.5
    User admin
    Port 2222

Host bastion
    HostName bastion.example.com
    IdentityFile ~/.ssh/id_ed25519

Host wild*
    HostName somewhere

Host web-01
    HostName dup.example.com

Match host foo
    User nobody
"""


def test_convert_maps_host_blocks() -> None:
    doc, report = ssh_config.convert(SAMPLE)
    conns = [c for c in doc["connections"] if c["kind"] == "connection"]
    assert [c["name"] for c in conns] == ["web-01", "bastion"]

    web = conns[0]
    assert web["host"] == "10.0.0.5"
    assert web["port"] == 2222
    assert web["user"] == "admin"

    bastion = conns[1]
    assert bastion["auth"]["method"] == "key"
    assert bastion["auth"]["key_file"] == "~/.ssh/id_ed25519"

    assert report.counts["connections"] == 2


def test_convert_reports_dropped_and_warnings() -> None:
    _doc, report = ssh_config.convert(SAMPLE)
    messages = " ".join(w.message for w in report.warnings)
    assert "Wildcard" in messages  # Host wild* skipped
    assert "Duplicate" in messages  # second Host web-01 skipped
    assert "Match blocks" in report.dropped_features


def test_convert_invalid_port_falls_back_to_default() -> None:
    doc, report = ssh_config.convert("Host x\n  HostName h\n  Port abc\n")
    conn = doc["connections"][0]
    assert conn["port"] is None
    assert report.warnings


def test_convert_empty_text() -> None:
    doc, report = ssh_config.convert("# nothing here\n")
    assert doc["connections"] == []
    assert report.counts["connections"] == 0


def test_convert_round_trips_through_model(tmp_path: Path) -> None:
    from pac_manager.core.model import Connection

    doc, _report = ssh_config.convert(SAMPLE)
    for data in doc["connections"]:
        assert Connection.from_dict(data).name
