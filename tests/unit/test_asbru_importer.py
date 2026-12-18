"""Tests for Legacy Asbru importer (plan P8-06)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.importers.asbru import (  # noqa: E402
    ImportReport,
    convert,
)


class TestAsbruImporter:
    """Tests for the Asbru importer."""

    def test_minimal_config(self) -> None:
        """Test importing a minimal legacy config."""
        legacy = {
            "defaults": {
                "terminal font": "Monospace 10",
                "shell binary": "/bin/bash",
            },
            "environments": {
                "test-uuid-1": {
                    "_is_group": 0,
                    "name": "Test Connection",
                    "method": "SSH",
                    "ip": "example.com",
                    "port": 22,
                    "user": "testuser",
                },
            },
        }
        config, report = convert(legacy)
        assert config is not None
        assert isinstance(report, ImportReport)
        assert isinstance(config, dict)
        assert report.counts["connections"] == 1
        assert report.counts["groups"] == 0

    def test_group_and_connection(self) -> None:
        """Test importing a group with a connection."""
        legacy = {
            "defaults": {},
            "environments": {
                "group-1": {
                    "_is_group": 1,
                    "name": "Test Group",
                    "description": "A test group",
                },
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test Connection",
                    "method": "SSH",
                    "ip": "example.com",
                    "port": 22,
                    "user": "testuser",
                    "parent": "group-1",
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        assert "connections" in config
        assert len(config["connections"]) == 2
        group = next((c for c in config["connections"] if c["kind"] == "group"), None)
        conn = next((c for c in config["connections"] if c["kind"] == "connection"), None)
        assert group is not None
        assert conn is not None
        assert conn["parent"] == group["id"]

    def test_uuid_remapping(self) -> None:
        """Test that UUIDs are properly remapped."""
        legacy = {
            "defaults": {},
            "environments": {
                "not-a-valid-uuid": {
                    "_is_group": 0,
                    "name": "Test Connection",
                    "method": "SSH",
                    "ip": "example.com",
                },
            },
        }
        config, report = convert(legacy)
        assert isinstance(config, dict)
        assert "connections" in config
        assert len(config["connections"]) == 1
        conn = config["connections"][0]
        assert conn["id"] != "not-a-valid-uuid"
        # Check that the uuid_map has the remapping
        assert "not-a-valid-uuid" in report.uuid_map
        assert report.uuid_map["not-a-valid-uuid"] == conn["id"]

    def test_special_ids_preserved(self) -> None:
        """Test that special IDs are remapped to valid UUIDs."""
        legacy = {
            "defaults": {},
            "environments": {
                "__PAC__ROOT__": {
                    "_is_group": 1,
                    "name": "Root",
                },
            },
        }
        config, report = convert(legacy)
        assert isinstance(config, dict)
        assert "connections" in config
        group = config["connections"][0]
        assert group["id"] != "__PAC__ROOT__"
        # Should be a valid UUID
        import re

        UUID4_RE = re.compile(
            r"^[0-9a-f]{8}-?[0-9a-f]{4}-?4[0-9a-f]{3}-?[89ab][0-9a-f]{3}-?[0-9a-f]{12}$"
        )
        assert UUID4_RE.match(group["id"].lower())
        # Check that the uuid_map has the remapping
        assert "__PAC__ROOT__" in report.uuid_map
        assert report.uuid_map["__PAC__ROOT__"] == group["id"]

    def test_variable_parsing(self) -> None:
        """Test parsing of variables."""
        legacy = {
            "defaults": {
                "global variables": {
                    "VAR1": "value1",
                    "VAR2": {"value": "value2", "hide": True},
                },
            },
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                    "variables": {
                        "LOCAL_VAR": "local_value",
                    },
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        assert "global_variables" in config
        assert len(config["global_variables"]) == 2
        var1 = next((v for v in config["global_variables"] if v["name"] == "VAR1"), None)
        var2 = next((v for v in config["global_variables"] if v["name"] == "VAR2"), None)
        assert var1 is not None
        assert var1["value"] == "value1"
        assert var2 is not None
        assert var2["value"] == "value2"
        assert var2["secret"] is True

    def test_auth_method_mapping(self) -> None:
        """Test auth type mapping."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Password Auth",
                    "method": "SSH",
                    "ip": "example.com",
                    "auth type": "password",
                    "pass": "secret123",
                },
                "conn-2": {
                    "_is_group": 0,
                    "name": "Key Auth",
                    "method": "SSH",
                    "ip": "example.com",
                    "auth type": "public key",
                    "public key": "/home/user/.ssh/id_rsa",
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        assert "connections" in config
        assert len(config["connections"]) == 2
        conn1 = next((c for c in config["connections"] if c["name"] == "Password Auth"), None)
        conn2 = next((c for c in config["connections"] if c["name"] == "Key Auth"), None)
        assert conn1 is not None
        assert conn1["auth"]["method"] == "password"
        assert conn2 is not None
        assert conn2["auth"]["method"] == "key"
        assert conn2["auth"]["key_file"] == "/home/user/.ssh/id_rsa"

    def test_shlex_option_splitting(self) -> None:
        """Test that options are split with shlex."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                    "options": '-X -o "Foo=bar baz"',
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        assert "-X" in conn["options"]["extra_args"]
        assert "-o" in conn["options"]["extra_args"]
        assert "Foo=bar baz" in conn["options"]["extra_args"]

    def test_shlex_failure_fallback(self) -> None:
        """Test that shlex failure falls back to raw string."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                    "options": 'unmatched " quote',
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        # Should have the raw string as fallback
        assert len(conn["options"]["extra_args"]) == 1
        assert conn["options"]["extra_args"][0] == 'unmatched " quote'

    def test_reconnect_policy(self) -> None:
        """Test autoreconnect mapping."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                    "autoreconnect": 1,
                    "max retry on disconnect": 5,
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        assert conn["options"]["reconnect"]["enabled"] is True
        assert conn["options"]["reconnect"]["max_attempts"] == 5

    def test_expect_rules(self) -> None:
        """Test expect rules parsing."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                    "expect": [
                        {
                            "expect": "password:",
                            "send": "mypassword\n",
                            "hidden": 1,
                            "on_fail": 0,
                            "return": 1,
                            "time_out": 10,
                        },
                    ],
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        assert conn["expect"]["enabled"] is True
        assert len(conn["expect"]["rules"]) == 1
        rule = conn["expect"]["rules"][0]
        assert rule["expect"] == "password:"
        assert rule["send"] == "mypassword\n"
        assert rule["once"] is True

    def test_proxy_jump(self) -> None:
        """Test jump host proxy parsing - creates a jump connection."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "internal.example.com",
                    "jump ip": "jump.example.com",
                    "jump user": "jumpuser",
                    "jump port": 2222,
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        # Find the main connection (not the jump connection)
        conn = next((c for c in config["connections"] if c["name"] == "Test"), None)
        assert conn is not None, "Main connection not found"
        assert conn["proxy"]["type"] == "jump"
        # Jump should be a UUID referencing another connection
        import re

        UUID4_RE = re.compile(
            r"^[0-9a-f]{8}-?[0-9a-f]{4}-?4[0-9a-f]{3}-?[89ab][0-9a-f]{3}-?[0-9a-f]{12}$"
        )
        assert UUID4_RE.match(conn["proxy"]["jump"].lower())
        # Verify the jump connection exists
        jump_conn = next(
            (c for c in config["connections"] if c["id"] == conn["proxy"]["jump"]), None
        )
        assert jump_conn is not None, "Jump connection not found"
        assert jump_conn["name"] == "Jump: jump.example.com"

    def test_proxy_command(self) -> None:
        """Test proxy command parsing."""
        legacy = {
            "defaults": {
                "use proxy": 1,
                "proxy ip": "proxy.example.com",
                "proxy port": 8080,
            },
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        assert conn["proxy"]["type"] == "command"
        assert "proxy.example.com" in conn["proxy"]["command"]

    def test_rdp_settings(self) -> None:
        """Test RDP settings mapping."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "RDP Test",
                    "method": "RDP",
                    "ip": "rdp.example.com",
                    "port": 3389,
                    "user": "admin",
                    "domain": "CORP",
                    "resolution": "1920x1080",
                    "fullscreen": 1,
                    "colors": "32",
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        assert conn["type"] == "rdp"
        assert conn["rdp"]["domain"] == "CORP"
        assert conn["rdp"]["resolution"] == "1920x1080"
        assert conn["rdp"]["fullscreen"] is True

    def test_vnc_settings(self) -> None:
        """Test VNC settings mapping."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "VNC Test",
                    "method": "VNC",
                    "ip": "vnc.example.com",
                    "port": 5900,
                    "view only": 1,
                    "quality": 8,
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        conn = config["connections"][0]
        assert conn["type"] == "vnc"
        assert conn["vnc"]["view_only"] is True
        assert conn["vnc"]["quality"] == 8

    def test_cluster_parsing(self) -> None:
        """Test cluster parsing."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Server 1",
                    "method": "SSH",
                    "ip": "server1.example.com",
                },
                "conn-2": {
                    "_is_group": 0,
                    "name": "Server 2",
                    "method": "SSH",
                    "ip": "server2.example.com",
                },
            },
            "clusters": {
                "Web Cluster": {
                    "members": ["conn-1", "conn-2"],
                    "scripts": [
                        {
                            "name": "Restart",
                            "command": "systemctl restart nginx",
                            "send on open": 0,
                        },
                    ],
                },
            },
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        assert "clusters" in config
        assert len(config["clusters"]) == 1
        cluster = config["clusters"][0]
        assert cluster["name"] == "Web Cluster"
        assert len(cluster["members"]) == 2
        assert len(cluster["scripts"]) == 1
        assert cluster["scripts"][0]["name"] == "Restart"

    def test_macro_parsing(self) -> None:
        """Test macro parsing."""
        legacy = {
            "defaults": {},
            "environments": {},
            "macros": [
                {"txt": "ls -la\n", "keybind": "Ctrl+L"},
                {"txt": "cd /var/log\n", "keybind": ""},
            ],
        }
        config, _report = convert(legacy)
        assert isinstance(config, dict)
        assert "macros" in config
        assert len(config["macros"]) == 2
        macro1 = config["macros"][0]
        assert macro1["command"] == "ls -la\n"
        assert macro1["keybinding"] == "Ctrl+L"

    def test_dropped_features_reported(self) -> None:
        """Test that dropped features are reported."""
        legacy = {
            "defaults": {
                "screenshots": 1,
                "show screenshots": 1,
                "show statistics": 1,
                "show tray icon": 1,
                "close to tray": 1,
            },
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                },
            },
        }
        config, report = convert(legacy)
        assert isinstance(config, dict)
        assert "screenshots" in report.dropped_features
        assert "show statistics" in report.dropped_features
        assert (
            "tray settings" in report.dropped_features or "close to tray" in report.dropped_features
        )

    def test_report_counts(self) -> None:
        """Test that report counts are correct."""
        legacy = {
            "defaults": {
                "global variables": {"VAR1": "val1"},
            },
            "environments": {
                "group-1": {"_is_group": 1, "name": "Group 1"},
                "conn-1": {
                    "_is_group": 0,
                    "name": "Conn 1",
                    "method": "SSH",
                    "ip": "example.com",
                    "parent": "group-1",
                    "variables": {"LOCAL": "val"},
                },
                "conn-2": {
                    "_is_group": 0,
                    "name": "Conn 2",
                    "method": "SSH",
                    "ip": "example2.com",
                    "parent": "group-1",
                },
            },
            "clusters": {"Cluster 1": {"members": ["conn-1"]}},
            "macros": [{"txt": "test\n"}],
        }
        config, report = convert(legacy)
        assert isinstance(config, dict)
        # connections count only Connection objects, not Groups
        assert report.counts["connections"] == 2
        assert report.counts["groups"] == 1
        assert report.counts["clusters"] == 1
        assert report.counts["variables"] == 2
        assert report.counts["macros"] == 1

    def test_warnings_generated(self) -> None:
        """Test that warnings are generated for edge cases."""
        legacy = {
            "defaults": {},
            "environments": {
                "conn-1": {
                    "_is_group": 0,
                    "name": "Test",
                    "method": "SSH",
                    "ip": "example.com",
                    "options": 'unmatched " quote',
                },
            },
        }
        _config, report = convert(legacy)
        assert len(report.warnings) > 0
        # Check for shlex warning
        shlex_warnings = [w for w in report.warnings if "shlex" in w.message.lower()]
        assert len(shlex_warnings) > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


def test_convert_degrades_invalid_legacy_values() -> None:
    """Real-world legacy quirks must not abort the import (desktop report
    2026-12-17: importing the user's asbru.yml crashed the dry-run).

    Covers: ``mac: ''`` (empty string, not None), dashed legacy UUIDs
    (v5 ids are canonical lowercase hex), ``port: 0`` and negative
    terminal scrollback (out of model range).
    """
    from pac_manager.importers.asbru import convert

    legacy = {
        "version": 4,
        "environments": {
            "06D30458-5519-4BA8-8044-BDF00A665A89": {
                "name": "web",
                "method": "SSH",
                "ip": "10.0.0.1",
                "port": 0,
                "mac": "",
                "terminal options": {"terminal scrollback lines": -2},
            },
            "11111111-2222-4333-8444-555555555555": {"_is_group": 1, "name": "group"},
        },
    }
    doc, report = convert(legacy)
    conns = [e for e in doc["connections"] if e["kind"] == "connection"]
    assert len(conns) == 1
    conn = conns[0]
    # Dashed legacy UUID → canonical lowercase hex (no dashes).
    assert conn["id"] == "06d3045855194ba88044bdf00a665a89"
    assert conn["port"] is None
    assert conn["wol"]["mac"] is None
    assert conn["wol"]["enabled"] is False
    assert conn["terminal"]["scrollback"] is None
    messages = " ".join(w.message for w in report.warnings)
    assert "port" in messages.lower()
    assert "scrollback" in messages.lower()


def test_convert_orders_parents_before_children() -> None:
    """Legacy key order can list a connection before its group; the emitted
    v5 document must put parents first (import_subtree requires an existing
    parent when inserting)."""
    from pac_manager.importers.asbru import convert

    legacy = {
        "version": 4,
        "environments": {
            "11111111-1111-4111-8111-111111111111": {
                "name": "child",
                "method": "SSH",
                "ip": "h",
                "parent": "22222222-2222-4222-8222-222222222222",
            },
            "22222222-2222-4222-8222-222222222222": {"_is_group": 1, "name": "grp"},
        },
    }
    doc, _report = convert(legacy)
    kinds = [e["kind"] for e in doc["connections"]]
    assert kinds[0] == "group", "group must precede its child connection"
    conn = doc["connections"][1]
    group = doc["connections"][0]
    assert conn["parent"] == group["id"]


def test_convert_detaches_non_group_parents() -> None:
    """A legacy parent reference to a missing entity or a non-group would
    abort Tree.add later; the converter detaches it to top level with a
    warning instead."""
    from pac_manager.importers.asbru import convert

    legacy = {
        "version": 4,
        "environments": {
            "11111111-1111-4111-8111-111111111111": {
                "name": "orphan",
                "method": "SSH",
                "ip": "h",
                "parent": "33333333-3333-4333-8333-333333333333",  # missing
            },
            "44444444-4444-4444-8444-444444444444": {
                "name": "nested",
                "method": "SSH",
                "ip": "h",
                "parent": "55555555-5555-4555-8555-555555555555",  # a connection
            },
            "55555555-5555-4555-8555-555555555555": {
                "name": "other-conn",
                "method": "SSH",
                "ip": "h",
            },
        },
    }
    doc, report = convert(legacy)
    by_name = {e["name"]: e for e in doc["connections"]}
    assert by_name["orphan"]["parent"] is None
    assert by_name["nested"]["parent"] is None
    messages = " ".join(w.message for w in report.warnings)
    assert "not a group" in messages or "missing" in messages


def test_convert_recovers_secrets_for_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """Decrypted legacy passwords travel on the report (memory-only) so the
    import wizard can store them; the v5 document must never carry plaintext.

    Regression: the converter decrypted legacy 'pass' values and dropped
    them, so imported password connections stalled at the ssh prompt with
    nothing to inject (desktop report 2026-12-17: 'Demo-ActiveSwitching').
    """
    import pac_manager.importers.asbru as asbru_mod

    monkeypatch.setattr(asbru_mod, "is_legacy_encrypted", lambda v: True)
    monkeypatch.setattr(asbru_mod, "decrypt_legacy", lambda v: "recovered-pw")

    legacy = {
        "version": 4,
        "environments": {
            "11111111-1111-4111-8111-111111111111": {
                "name": "x",
                "method": "SSH",
                "ip": "h",
                "user": "u",
                "pass": "deadbeefdeadbeef",
                "passphrase": "deadbeefdeadbeefdeadbeef",
            },
        },
    }
    doc, report = asbru_mod.convert(legacy)
    conn = doc["connections"][0]
    assert "recovered-pw" not in str(doc), "plaintext secret leaked into the document"
    assert conn["auth"]["password_secret"] is True
    secrets = report.recovered_secrets[conn["id"]]
    assert secrets["password"] == "recovered-pw"
    assert secrets["key_passphrase"] == "recovered-pw"
