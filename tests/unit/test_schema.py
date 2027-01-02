"""Tests for the deterministic v5 document schema (plan P1-02)."""

from __future__ import annotations

import pytest
import yaml

from pac_manager import __version__
from pac_manager.core.errors import ValidationError
from pac_manager.core.model import Settings
from pac_manager.core.schema import (
    ENTITY_KINDS,
    META_ORDER,
    SCHEMA_VERSION,
    TOP_LEVEL_ORDER,
    _canonicalize_plain_mapping,
    _canonicalize_value,
    _copy_plain,
    _is_extension,
    _join,
    _merge_defaults,
    canonicalize_document,
    dataclass_like,
    default_document,
    default_meta,
    default_settings,
    dump_document,
    load_document,
    normalize_document,
    serialize_document,
)

UUID_A = "a1b2c3d4e5f6478a9b0c1d2e3f405162"
UUID_B = "b1b2c3d4e5f6478a9b0c1d2e3f405163"


def connection_doc(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "id": UUID_A,
        "name": "prod-web-01",
        "type": "ssh",
        "host": "prod-web-01.example.com",
        "port": 22,
    }
    values.update(overrides)
    return values


def test_constants() -> None:
    assert SCHEMA_VERSION == 5
    assert TOP_LEVEL_ORDER == (
        "version",
        "meta",
        "settings",
        "global_variables",
        "macros",
        "clusters",
        "connections",
    )
    assert META_ORDER == ("app", "created", "modified", "generator")
    assert ENTITY_KINDS == ("connection", "group")


def test_default_settings_matches_plan_section_5_2() -> None:
    settings = default_settings()
    assert settings == Settings()
    assert settings.terminal.font == "Monospace 10"
    assert settings.terminal.scrollback == 10000
    assert settings.logging.filename_pattern == "%n_%Y%m%d_%H%M%S.log"
    assert settings.ui.window.width == 1100
    assert settings.ui.keybindings == {}


def test_default_meta_is_deterministic() -> None:
    meta = default_meta()
    assert meta == {
        "app": "pac-manager",
        "created": None,
        "modified": None,
        "generator": __version__,
    }
    assert default_meta(created="C", modified="M", generator="G") == {
        "app": "pac-manager",
        "created": "C",
        "modified": "M",
        "generator": "G",
    }


def test_default_document_is_complete_and_ordered() -> None:
    document = default_document()
    assert tuple(document) == TOP_LEVEL_ORDER
    assert document["version"] == 5
    assert document["meta"] == default_meta()
    assert document["settings"] == default_settings().to_dict()
    assert document["global_variables"] == []
    assert document["macros"] == []
    assert document["clusters"] == []
    assert document["connections"] == []


def test_empty_input_canonicalizes_to_the_default_document() -> None:
    document, warnings = canonicalize_document({})
    assert document == default_document()
    assert warnings == []

    assert canonicalize_document(None)[0] == default_document()


def test_default_document_round_trips_without_warnings() -> None:
    document, warnings = canonicalize_document(default_document())
    assert document == default_document()
    assert warnings == []


def test_serialization_is_byte_stable_and_yaml_round_trips() -> None:
    document = default_document()
    document["connections"] = [connection_doc()]

    first = dump_document(document)
    second = dump_document(document)
    assert first == second
    assert yaml.safe_load(first) == canonicalize_document(document)[0]

    text, warnings = serialize_document(document)
    assert text == first
    assert warnings == []


def test_top_level_and_meta_order_are_canonical() -> None:
    raw = {
        "connections": [],
        "settings": {},
        "meta": {"generator": "g", "app": "a", "created": "c"},
        "version": 5,
    }
    document, _ = canonicalize_document(raw)
    assert tuple(document) == TOP_LEVEL_ORDER
    assert tuple(document["meta"]) == META_ORDER
    assert document["meta"]["modified"] is None


def test_unknown_top_level_key_is_dropped_with_a_warning() -> None:
    document, warnings = canonicalize_document({"version": 5, "bogus": 1})
    assert "bogus" not in document
    assert len(warnings) == 1
    assert warnings[0].path == "bogus"
    assert warnings[0].code == "unknown-key"
    assert warnings[0].severity == "warning"
    assert "dropped" in warnings[0].message


def test_unknown_nested_keys_are_dropped_with_paths() -> None:
    raw = {
        "version": 5,
        "meta": {"bogus": 0},
        "settings": {"terminal": {"font": "Mono", "bogus": 1}},
        "connections": [connection_doc(bogus=2)],
    }
    document, warnings = canonicalize_document(raw)
    assert "bogus" not in document["meta"]
    assert "bogus" not in document["settings"]["terminal"]
    assert document["settings"]["terminal"]["font"] == "Mono"
    assert document["connections"][0]["name"] == "prod-web-01"
    paths = {warning.path for warning in warnings}
    assert paths == {"meta.bogus", "settings.terminal.bogus", "connections[0].bogus"}


def test_extension_keys_survive_at_every_level_and_are_sorted() -> None:
    raw = {
        "version": 5,
        "x-top": {"z": 1, "a": 2},
        "meta": {"x-meta": True},
        "settings": {"terminal": {"x-term": [1, 2]}},
        "connections": [connection_doc(**{"x-conn": "yes"})],
    }
    document, warnings = canonicalize_document(raw)
    assert warnings == []
    assert list(document["x-top"]) == ["a", "z"]
    assert document["meta"]["x-meta"] is True
    assert document["settings"]["terminal"]["x-term"] == [1, 2]
    assert document["connections"][0]["x-conn"] == "yes"


def test_extension_keys_are_dropped_for_other_versions() -> None:
    document, warnings = canonicalize_document({"version": 4, "x-top": 1})
    assert "x-top" not in document
    assert [(warning.path, warning.code) for warning in warnings] == [("x-top", "unknown-key")]


def test_settings_defaults_are_filled_recursively() -> None:
    document, warnings = canonicalize_document(
        {"version": 5, "settings": {"terminal": {"font": "Fira Mono"}}}
    )
    terminal = document["settings"]["terminal"]
    assert warnings == []
    assert terminal["font"] == "Fira Mono"
    assert terminal["scrollback"] == 10000
    assert terminal["cursor_shape"] == "block"
    # Additive settings default even when an older config omits them.
    assert document["settings"]["ui"]["window"]["sidebar_position"] == "left"


def test_sidebar_position_is_canonicalized_and_preserved() -> None:
    document, warnings = canonicalize_document(
        {"version": 5, "settings": {"ui": {"window": {"sidebar_position": "right"}}}}
    )
    assert warnings == []
    window = document["settings"]["ui"]["window"]
    assert window["sidebar_position"] == "right"
    assert window["sidebar_width"] == 280
    assert window["sidebar_visible"] is True


def test_settings_maps_are_sorted_and_explicit_values_kept() -> None:
    raw = {
        "version": 5,
        "settings": {
            "ui": {"keybindings": {"z": "1", "a": "2"}},
            "terminal": {"palette": {"z": "#fff", "a": "#000"}},
        },
        "connections": [connection_doc(options={"env": {"Z": "1", "A": "2"}})],
    }
    document, warnings = canonicalize_document(raw)
    assert warnings == []
    assert list(document["settings"]["ui"]["keybindings"]) == ["a", "z"]
    assert list(document["settings"]["terminal"]["palette"]) == ["a", "z"]
    assert list(document["connections"][0]["options"]["env"]) == ["A", "Z"]


def test_collection_order_is_preserved() -> None:
    raw = {
        "version": 5,
        "global_variables": [
            {"name": "B", "value": "2"},
            {"name": "A", "value": "1"},
        ],
        "connections": [
            connection_doc(id=UUID_B, name="second"),
            connection_doc(name="first"),
        ],
    }
    document, _ = canonicalize_document(raw)
    assert [item["name"] for item in document["global_variables"]] == ["B", "A"]
    assert [item["name"] for item in document["connections"]] == ["second", "first"]


def test_group_entities_use_the_group_schema() -> None:
    raw = {
        "version": 5,
        "connections": [
            {
                "kind": "group",
                "id": UUID_B,
                "name": "Production",
                "expanded": True,
                "port": 22,
            }
        ],
    }
    document, warnings = canonicalize_document(raw)
    entity = document["connections"][0]
    assert entity["kind"] == "group"
    assert entity["expanded"] is True
    assert "port" not in entity
    assert [warning.path for warning in warnings] == ["connections[0].port"]


def test_missing_kind_defaults_to_connection() -> None:
    document, warnings = canonicalize_document({"version": 5, "connections": [connection_doc()]})
    assert document["connections"][0]["kind"] == "connection"
    assert warnings == []


def test_unknown_entity_kind_warns_and_falls_back_to_connection() -> None:
    document, warnings = canonicalize_document(
        {"version": 5, "connections": [connection_doc(kind="mystery")]}
    )
    assert document["connections"][0]["kind"] == "connection"
    assert [(warning.path, warning.code) for warning in warnings] == [
        ("connections[0].kind", "enum")
    ]


@pytest.mark.parametrize(
    ("raw", "path"),
    [
        ([], "document"),
        ({"version": 5, "settings": []}, "settings"),
        ({"version": 5, "meta": []}, "meta"),
        ({"version": 5, "connections": "nope"}, "connections"),
        ({"version": 5, "connections": [1]}, "connections[0]"),
        ({"version": 5, "global_variables": "nope"}, "global_variables"),
        (
            {"version": 5, "connections": [connection_doc(options={"env": "nope"})]},
            "connections[0].options.env",
        ),
    ],
)
def test_invalid_shapes_raise_validation_errors(raw: object, path: str) -> None:
    with pytest.raises(ValidationError) as caught:
        canonicalize_document(raw)  # type: ignore[arg-type]
    assert caught.value.path == path


def test_load_document_parses_yaml_and_returns_warnings() -> None:
    text = f"""
version: 5
bogus: 1
connections:
  - id: {UUID_A}
    name: n
    type: ssh
"""
    document, warnings = load_document(text)
    assert document["version"] == 5
    assert document["connections"][0]["id"] == UUID_A
    assert [warning.path for warning in warnings] == ["bogus"]


def test_load_document_empty_is_the_default_document() -> None:
    assert load_document("")[0] == default_document()


def test_load_document_rejects_invalid_yaml() -> None:
    with pytest.raises(ValidationError) as caught:
        load_document("[")
    assert caught.value.code == "yaml"
    assert caught.value.path == "document"


def test_load_document_uses_safe_load() -> None:
    with pytest.raises(ValidationError) as caught:
        load_document("!!python/object:os.system 'echo pwned'")
    assert caught.value.code == "yaml"


def test_normalize_document_alias() -> None:
    assert normalize_document({"version": 5}) == canonicalize_document({"version": 5})


def test_private_helpers_cover_ordering_and_defaults() -> None:
    assert _join("", "a") == "a"
    assert _join("a", "b") == "a.b"
    assert _is_extension("x-a") is True
    assert _is_extension("a") is False
    assert _is_extension(1) is False
    assert dataclass_like(Settings) is True
    assert dataclass_like(int) is False

    assert _copy_plain({"b": 1, "a": [2, {"d": 4, "c": 3}]}) == {
        "a": [2, {"c": 3, "d": 4}],
        "b": 1,
    }
    assert _copy_plain(5) == 5

    assert _merge_defaults({"a": 1}, {"a": 2, "b": 3}) == {"a": 2, "b": 3}
    assert _merge_defaults({"a": {"b": 1}}, {"a": {"c": 2}}) == {"a": {"b": 1, "c": 2}}
    assert _merge_defaults({"a": 1}, "not-a-mapping") == "not-a-mapping"
    assert _merge_defaults(1, 2) == 2

    assert _canonicalize_value(5, int | str, "p", [], True) == 5
    assert _canonicalize_value({}, Settings, "p", [], True) == {}
    assert _canonicalize_value("x", int, "p", [], True) == "x"
    with pytest.raises(ValidationError) as caught:
        _canonicalize_value("x", list[str], "p", [], True)
    assert caught.value.path == "p"
    with pytest.raises(ValidationError) as caught:
        _canonicalize_value("x", dict[str, str], "p", [], True)
    assert caught.value.path == "p"

    with pytest.raises(ValidationError) as caught:
        _canonicalize_plain_mapping([], "meta", META_ORDER, [], True)
    assert caught.value.path == "meta"


def test_dump_document_returns_text_for_none() -> None:
    assert dump_document(None) == dump_document(default_document())
