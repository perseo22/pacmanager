"""Tests for import fixtures (P8-08)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.importers.asbru import convert  # noqa: E402

FIXTURES_DIR = Path(__file__).parent.parent / "fixtures"


class TestFixtures:
    """Tests for import fixtures."""

    def test_minimal_fixture_imports(self) -> None:
        """Test that asbru-min.yml imports successfully."""
        path = FIXTURES_DIR / "asbru-min.yml"
        assert path.exists(), f"Fixture not found: {path}"

        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, report = convert(legacy)

        # Should have 1 group + 1 connection = 2 items in connections list
        assert report.counts["connections"] == 1  # Only actual connections
        assert report.counts["groups"] == 1
        assert report.counts["clusters"] == 0
        assert report.counts["variables"] == 0
        assert report.counts["macros"] == 0

        # The password in the fixture is actually a legacy encrypted value
        # that gets decrypted during import
        assert report.counts["secrets_failed"] == 0
        assert report.counts["secrets_recovered"] == 1

        # Config should be valid
        assert config is not None
        assert config["version"] == 5
        assert len(config["connections"]) == 2

    def test_blowfish_fixture_imports(self) -> None:
        """Test that asbru-blowfish.yml imports with secret decryption."""
        path = FIXTURES_DIR / "asbru-blowfish.yml"
        assert path.exists(), f"Fixture not found: {path}"

        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, report = convert(legacy)

        # Should have 1 group + 1 connection = 1 connection (groups not counted in connections)
        assert report.counts["connections"] == 1
        assert report.counts["groups"] == 1

        # Secret should be recovered
        assert report.counts["secrets_recovered"] >= 1
        assert report.counts["secrets_failed"] == 0

        # Check that the connection has decrypted auth
        conn = next(c for c in config["connections"] if c["kind"] == "connection")
        assert conn["auth"]["method"] == "password"
        # The password should be decrypted
        # Note: The actual secret value is stored in secret store, not in config
        # But the import report should show it was recovered

    def test_weird_fixture_imports(self) -> None:
        """Test that asbru-weird.yml imports with warnings but no crashes."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        assert path.exists(), f"Fixture not found: {path}"

        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, report = convert(legacy)

        # Should import successfully despite edge cases
        assert config is not None
        assert report is not None

        # Should have connections and groups
        assert report.counts["connections"] > 0
        assert report.counts["groups"] > 0

        # Should have warnings for edge cases
        assert len(report.warnings) > 0

        # Should have dropped features reported
        assert len(report.dropped_features) > 0

        # Should have UUID remappings for invalid IDs
        assert len(report.uuid_map) > 0

    def test_golden_comparison_minimal(self) -> None:
        """Test that asbru-min.yml produces expected v5 output."""
        path = FIXTURES_DIR / "asbru-min.yml"
        expected_path = FIXTURES_DIR / "expected-v5.yml"

        assert path.exists(), f"Fixture not found: {path}"
        assert expected_path.exists(), f"Expected fixture not found: {expected_path}"

        with open(path) as f:
            legacy = yaml.safe_load(f)

        with open(expected_path) as f:
            expected = yaml.safe_load(f)

        config, _report = convert(legacy)

        # Normalize UUIDs for comparison (they're generated)
        normalized_config = self._normalize_uuids(config)
        normalized_expected = self._normalize_uuids(expected)

        # Compare the structures (excluding meta timestamps)
        self._assert_configs_equal(normalized_config, normalized_expected)

    def _normalize_uuids(self, config: dict) -> dict:
        """Replace UUIDs with placeholder for comparison."""
        import copy
        import re

        result = copy.deepcopy(config)
        # Match both standard UUID format (8-4-4-4-12) and compact format (32 hex chars)
        uuid_pattern = re.compile(
            r"(?:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}|[0-9a-f]{32})"
        )

        def replace_uuids(obj):
            if isinstance(obj, dict):
                return {k: replace_uuids(v) for k, v in obj.items()}
            elif isinstance(obj, list):
                return [replace_uuids(item) for item in obj]
            elif isinstance(obj, str) and uuid_pattern.fullmatch(obj):
                return "UUID_PLACEHOLDER"
            return obj

        return replace_uuids(result)

    def _assert_configs_equal(self, actual: dict, expected: dict, path: str = "") -> None:
        """Assert two configs are equal, with detailed error messages."""
        assert type(actual) is type(expected), (
            f"{path}: type mismatch {type(actual)} vs {type(expected)}"
        )

        if isinstance(actual, dict):
            for key in expected:
                assert key in actual, f"{path}.{key}: missing in actual"
                # Skip meta.created and meta.modified as they're generated at save time
                if "meta" in path and key in ("created", "modified"):
                    continue
                self._assert_configs_equal(actual[key], expected[key], f"{path}.{key}")
            # Check for extra keys in actual (warn but don't fail for extensibility)
        elif isinstance(actual, list):
            assert len(actual) == len(expected), (
                f"{path}: list length mismatch {len(actual)} vs {len(expected)}"
            )
            for i, (a, e) in enumerate(zip(actual, expected, strict=False)):
                self._assert_configs_equal(a, e, f"{path}[{i}]")
        else:
            assert actual == expected, f"{path}: value mismatch {actual!r} != {expected!r}"


class TestFixtureEdgeCases:
    """Tests for specific edge cases covered by fixtures."""

    def test_blowfish_secret_recovery(self) -> None:
        """Test that Blowfish-encrypted secrets are properly decrypted."""
        path = FIXTURES_DIR / "asbru-blowfish.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, report = convert(legacy)

        # The secret should be recovered
        assert report.counts["secrets_recovered"] >= 1

        # Find the connection
        conn = next(c for c in config["connections"] if c["kind"] == "connection")
        assert conn["name"] == "SSH with Encrypted Secrets"
        assert conn["auth"]["method"] == "password"

    def test_duplicate_uuid_handling(self) -> None:
        """Test that duplicate UUIDs are remapped."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        _config, report = convert(legacy)

        # Should have remapped the duplicate UUIDs
        assert len(report.uuid_map) > 0

    def test_missing_parent_warning(self) -> None:
        """Test that missing parent references generate warnings."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        _config, report = convert(legacy)

        # Should have warning about missing parent
        missing_parent_warnings = [
            w
            for w in report.warnings
            if "parent" in w.message.lower() or "missing" in w.message.lower()
        ]
        assert len(missing_parent_warnings) > 0

    def test_unknown_type_fallback(self) -> None:
        """Test that unknown connection types fall back to SSH."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        # Find the unknown type connection
        conn = next((c for c in config["connections"] if c.get("name") == "Unknown Type"), None)
        assert conn is not None
        # Should fall back to SSH
        assert conn["type"] == "ssh"

    def test_non_dict_variables_warning(self) -> None:
        """Test that non-dict variables generate warnings."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        _config, report = convert(legacy)

        # Should have warning about non-dict variables
        var_warnings = [
            w
            for w in report.warnings
            if "variable" in w.message.lower() and "type" in w.message.lower()
        ]
        assert len(var_warnings) > 0

    def test_numeric_name_handling(self) -> None:
        """Test that numeric names are handled."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        # Should handle numeric name
        conn = next((c for c in config["connections"] if c.get("name") == "12345"), None)
        assert conn is not None

    def test_unicode_name_handling(self) -> None:
        """Test that unicode names are preserved."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        conn = next((c for c in config["connections"] if "测试" in c.get("name", "")), None)
        assert conn is not None
        assert "测试连接 🚀" in conn["name"]

    def test_very_long_name_handling(self) -> None:
        """Test that very long names are handled."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        conn = next((c for c in config["connections"] if len(c.get("name", "")) > 100), None)
        assert conn is not None

    def test_favourite_flag_preserved(self) -> None:
        """The legacy `favourite` flag is PRESERVED, not dropped (2026-12-21).

        The port once dropped it ("Recent replaces it"); the sidebar has a
        Favourites tab again, so the importer keeps the flag on the connection.
        """
        path = FIXTURES_DIR / "asbru-min.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        # Mark the (single) connection as a favourite in the legacy document.
        for env in legacy["environments"].values():
            if not env.get("_is_group"):
                env["favourite"] = 1

        config, report = convert(legacy)

        conn = next(c for c in config["connections"] if c["kind"] == "connection")
        assert conn["favourite"] is True, "legacy favourite flag was not preserved"
        # And no "favourite dropped" warning any more.
        assert not any(
            "favourite" in w.message.lower() and "drop" in w.message.lower()
            for w in report.warnings
        )

    def test_favourite_flag_absent_defaults_false(self) -> None:
        """A legacy connection without `favourite` imports as favourite=False."""
        path = FIXTURES_DIR / "asbru-min.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)
        for env in legacy["environments"].values():
            if not env.get("_is_group"):
                env.pop("favourite", None)
        config, _report = convert(legacy)
        conn = next(c for c in config["connections"] if c["kind"] == "connection")
        assert conn.get("favourite", False) is False

    def test_dropped_features_reported(self) -> None:
        """Test that dropped features are reported."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        _config, report = convert(legacy)

        assert len(report.dropped_features) > 0
        # Should report tabs position as dropped (fixed to top in 5.0.0)
        dropped = report.dropped_features
        assert any("tabs position" in f.lower() for f in dropped)

    def test_cluster_parsing(self) -> None:
        """Test that clusters are parsed correctly."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, report = convert(legacy)

        assert len(config["clusters"]) >= 1
        assert report.counts["clusters"] >= 1

    def test_macro_parsing(self) -> None:
        """Test that macros are parsed correctly."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, report = convert(legacy)

        assert len(config["macros"]) >= 1
        assert report.counts["macros"] >= 1

    def test_deep_nesting(self) -> None:
        """Test that deeply nested groups are handled."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        # Should have deep nesting preserved
        deep_conn = next(
            (c for c in config["connections"] if c.get("name") == "Deep Connection"), None
        )
        assert deep_conn is not None
        # Parent should be remapped
        assert deep_conn["parent"] is not None

    def test_circular_reference_handling(self) -> None:
        """Test that circular references don't crash."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        # Should handle circular reference without infinite loop
        assert config is not None
        # The circular group should be handled gracefully

    def test_long_description_handling(self) -> None:
        """Test that very long descriptions are handled."""
        path = FIXTURES_DIR / "asbru-weird.yml"
        with open(path) as f:
            legacy = yaml.safe_load(f)

        config, _report = convert(legacy)

        long_conn = next(
            (c for c in config["connections"] if c.get("name") == "Long Description"), None
        )
        assert long_conn is not None
        assert len(long_conn.get("description", "")) > 400


class TestPromptRegexMapping:
    """Ásbrú terminal-options prompt regexes map onto NetworkSettings (2026-12-27).

    ``command prompt`` → ``network.connected_pattern``, ``password prompt`` →
    ``network.password_prompt``, mapped verbatim; ``username prompt`` has no
    PAC 5.0.0 home and is dropped with a warning.
    """

    def _load_min(self) -> dict:
        path = FIXTURES_DIR / "asbru-min.yml"
        with open(path) as f:
            return yaml.safe_load(f)

    def _conn_network(self, legacy: dict) -> dict:
        config, _report = convert(legacy)
        conn = next(c for c in config["connections"] if c["kind"] == "connection")
        return conn["network"]

    def test_command_prompt_maps_verbatim_to_connected_pattern(self) -> None:
        """A Python-portable command prompt maps verbatim.

        The fixture carries Ásbrú's REAL $DEFAULT_COMMAND_PROMPT, which is
        Perl-only (see the drop test below); this test swaps in a portable
        value to pin the verbatim mapping itself.
        """
        legacy = self._load_min()
        portable = r"[$#%>]\s*$"
        for env in legacy["environments"].values():
            if not env.get("_is_group"):
                env["terminal options"]["command prompt"] = portable
        net = self._conn_network(legacy)
        assert net["connected_pattern"] == portable

    def test_perl_only_command_prompt_dropped_with_warning(self) -> None:
        """Ásbrú's real default command prompt is Perl-only — dropped.

        ``$DEFAULT_COMMAND_PROMPT`` (PACUtils.pm) uses the Perl relative
        backreference ``\\g{-1}``, which Python cannot compile; the importer
        drops it with a warning instead of importing a broken pattern.
        """
        legacy = self._load_min()
        src = legacy["environments"]["conn-ssh"]["terminal options"]["command prompt"]
        assert "\\g{-1}" in src  # the fixture carries the real Perl default
        net = self._conn_network(legacy)
        assert net["connected_pattern"] is None
        _config, report = convert(legacy)
        dropped = [
            w
            for w in report.warnings
            if w.category == "dropped"
            and "does not compile" in w.message
            and w.legacy_path == "terminal options.command prompt"
        ]
        assert len(dropped) == 1

    def test_password_prompt_maps_verbatim_to_password_prompt(self) -> None:
        legacy = self._load_min()
        src = legacy["environments"]["conn-ssh"]["terminal options"]["password prompt"]
        net = self._conn_network(legacy)
        assert net["password_prompt"] == src

    def test_username_prompt_dropped_with_warning(self) -> None:
        legacy = self._load_min()
        _config, report = convert(legacy)
        dropped = [
            w for w in report.warnings if w.category == "dropped" and "username prompt" in w.message
        ]
        assert len(dropped) == 1
        assert dropped[0].legacy_path == "terminal options.username prompt"

    def test_invalid_regex_dropped_with_warning(self) -> None:
        legacy = self._load_min()
        for env in legacy["environments"].values():
            if not env.get("_is_group"):
                env["terminal options"]["command prompt"] = "[unclosed"
                env["terminal options"]["password prompt"] = "*"
        config, report = convert(legacy)
        conn = next(c for c in config["connections"] if c["kind"] == "connection")
        assert conn["network"]["connected_pattern"] is None
        assert conn["network"]["password_prompt"] is None
        assert len([w for w in report.warnings if "does not compile" in w.message]) == 2

    def test_no_terminal_options_leaves_prompts_inherited(self) -> None:
        legacy = self._load_min()
        for env in legacy["environments"].values():
            if not env.get("_is_group"):
                env.pop("terminal options", None)
        net = self._conn_network(legacy)
        assert net["connected_pattern"] is None
        assert net["password_prompt"] is None

    def test_empty_prompt_values_not_imported(self) -> None:
        legacy = self._load_min()
        for env in legacy["environments"].values():
            if not env.get("_is_group"):
                env["terminal options"]["command prompt"] = ""
                env["terminal options"]["password prompt"] = ""
        net = self._conn_network(legacy)
        assert net["connected_pattern"] is None
        assert net["password_prompt"] is None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
