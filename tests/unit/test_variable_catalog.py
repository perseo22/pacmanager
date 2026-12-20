"""Unit tests for the variable-insertion catalogue (plan §9.1/§9.2, P5-13).

These cover the pure data logic — which tokens are offered for a given field.
The widget-level behaviour (cursor-accurate insertion, the popover, the icon
and suffix button) lives in ``tests/gui/test_variable_insert.py`` because it
needs a real ``Gtk.Editable``.
"""

from __future__ import annotations

import uuid
from typing import Any

from pac_manager.core.config import ConfigStore
from pac_manager.core.model import (
    Cluster,
    Connection,
    ConnectionType,
    Variable,
)
from pac_manager.ui.variable_insert import (
    DEFAULT_LITERALS,
    TokenChoice,
    sections_for_connection,
    variable_sections,
)


def _titles(sections: list) -> list[str]:
    return [s.title for s in sections]


def _tokens(section_title: str, sections: list) -> list[str]:
    for section in sections:
        if section.title == section_title:
            return [c.token for c in section.choices]
    return []


# -- variable_sections ------------------------------------------------------


def test_full_catalogue_has_all_sections() -> None:
    sections = variable_sections({"HOST": "h1"}, {"APP": "pac"})
    titles = _titles(sections)
    assert "Variables" in titles
    assert "Global variables" in titles
    assert "Literals" in titles
    assert "Prompts & commands" in titles
    assert "Control characters" in titles
    assert "Other" in titles


def test_variable_and_global_tokens_use_correct_prefix() -> None:
    sections = variable_sections({"HOST": "h1"}, {"APP": "pac"})
    assert "<V:HOST>" in _tokens("Variables", sections)
    assert "<GV:APP>" in _tokens("Global variables", sections)


def test_empty_variables_omits_section() -> None:
    sections = variable_sections({}, {"APP": "pac"})
    assert "Variables" not in _titles(sections)
    assert "Global variables" in _titles(sections)


def test_no_variables_at_all_still_offers_builtins() -> None:
    sections = variable_sections()
    titles = _titles(sections)
    assert "Variables" not in titles
    assert "Global variables" not in titles
    # The built-in sections are always useful.
    assert "Prompts & commands" in titles
    assert "Control characters" in titles
    assert "Other" in titles


def test_backend_only_restricted_to_v_and_gv() -> None:
    sections = variable_sections({"HOST": "h1"}, {"APP": "pac"}, backend_only=True)
    assert _titles(sections) == ["Variables", "Global variables"]


def test_literal_section_defaults_to_default_literals() -> None:
    sections = variable_sections({"A": "1"})
    literal_tokens = _tokens("Literals", sections)
    for name, _detail in DEFAULT_LITERALS:
        assert f"<{name}>" in literal_tokens


def test_literal_section_can_be_suppressed() -> None:
    sections = variable_sections({"A": "1"}, literals={})
    assert "Literals" not in _titles(sections)


def test_control_characters_cover_a_to_z() -> None:
    sections = variable_sections({"A": "1"})
    ctrl = _tokens("Control characters", sections)
    assert len(ctrl) == 26
    assert "<CTRL_A>" in ctrl
    assert "<CTRL_Z>" in ctrl


def test_angle_bracket_literal_offered() -> None:
    sections = variable_sections({"A": "1"})
    assert "<<" in _tokens("Other", sections)


def test_argument_tokens_carry_placeholder_selection() -> None:
    sections = variable_sections({"A": "1"})
    prompts = {c.token: c for c in _choices("Prompts & commands", sections)}
    # Each argument token selects its placeholder so the user can type over it.
    assert prompts["<ASK:Text>"].selection == (5, 9)
    assert prompts["<CMD:command>"].selection == (5, 12)
    assert prompts["<ENV:NAME>"].selection == (5, 9)


def _choices(section_title: str, sections: list) -> list[TokenChoice]:
    for section in sections:
        if section.title == section_title:
            return section.choices
    return []


def test_accepts_variable_objects_as_well_as_mappings() -> None:
    from_mapping = variable_sections({"HOST": "h"}, None)
    from_objects = variable_sections([Variable("HOST", "h")], None)
    assert _tokens("Variables", from_mapping) == _tokens("Variables", from_objects)


def _details(sections: list) -> dict[str, str]:
    """Map every token to its detail hint across all sections."""
    return {c.token: c.detail for s in sections for c in s.choices}


# -- secret values are never echoed -----------------------------------------


def test_secret_variable_value_is_not_echoed() -> None:
    # A secret variable's value can sit in the config in plaintext (the secret
    # store only holds SSH/RDP/VNC passwords today), so the catalogue must
    # never put it on screen.
    sections = variable_sections(
        [Variable("PLAIN", "visible", secret=False), Variable("SUDO", "hunter2", secret=True)]
    )
    details = _details(sections)
    assert details["<V:PLAIN>"] == "Value: visible"
    assert "hunter2" not in details["<V:SUDO>"]
    assert details["<V:SUDO>"] == "Secret"


def test_secret_global_value_is_not_echoed() -> None:
    sections = variable_sections(
        None, [Variable("APP", "pac"), Variable("TOKEN", "s3cr3t", secret=True)]
    )
    details = _details(sections)
    assert "s3cr3t" not in details["<GV:TOKEN>"]
    assert details["<GV:TOKEN>"] == "Secret"
    assert details["<GV:APP>"] == "Value: pac"


def test_sections_for_connection_preserves_secret_flag() -> None:
    conn = _connection(variables=[Variable("SUDO", "hunter2", secret=True)])
    store = _store(global_variables=[Variable("TOKEN", "s3cr3t", secret=True)])
    sections = sections_for_connection(conn, store)
    all_text = " ".join(_details(sections).values())
    assert "hunter2" not in all_text
    assert "s3cr3t" not in all_text
    # The token is still offered — only its value is hidden.
    assert "<V:SUDO>" in _tokens("Variables", sections)
    assert "<GV:TOKEN>" in _tokens("Global variables", sections)


def test_plain_mapping_is_treated_as_non_secret() -> None:
    # Back-compat: a bare name→value mapping carries no secret flag, so its
    # values are shown (mappings are only used for non-secret data / tests).
    sections = variable_sections({"HOST": "example.com"})
    assert _details(sections)["<V:HOST>"] == "Value: example.com"


# -- sections_for_connection ------------------------------------------------


def _store(**config_kwargs: Any) -> ConfigStore:
    store = ConfigStore()
    for key, value in config_kwargs.items():
        setattr(store.config, key, value)
    return store


def _uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


def _connection(**overrides: Any) -> Connection:
    base: dict[str, Any] = dict(
        id=_uid(1),
        name="web-01",
        type=ConnectionType.SSH,
        host="example.com",
    )
    base.update(overrides)
    return Connection(**base)


def test_sections_for_connection_gathers_own_cluster_and_global_variables() -> None:
    conn = _connection(variables=[Variable("CONN", "1")])
    cluster = Cluster(
        id=_uid(20), name="web", variables=[Variable("CLUSTER", "2")], members=[conn.id]
    )
    other = Cluster(id=_uid(21), name="db", variables=[Variable("DBONLY", "3")], members=[_uid(99)])
    store = _store(
        clusters=[cluster, other],
        global_variables=[Variable("GLOBAL", "4")],
    )

    sections = sections_for_connection(conn, store)

    assert "<V:CONN>" in _tokens("Variables", sections)
    assert "<V:CLUSTER>" in _tokens("Variables", sections)
    # A cluster the connection is not a member of must not contribute.
    assert "<V:DBONLY>" not in _tokens("Variables", sections)
    assert "<GV:GLOBAL>" in _tokens("Global variables", sections)


def test_sections_for_connection_connection_variable_wins_over_cluster() -> None:
    conn = _connection(variables=[Variable("X", "conn")])
    cluster = Cluster(
        id=_uid(20), name="web", variables=[Variable("X", "cluster")], members=[conn.id]
    )
    store = _store(clusters=[cluster])

    sections = sections_for_connection(conn, store)
    # Only one <V:X> — the connection's own value takes precedence.
    assert _tokens("Variables", sections).count("<V:X>") == 1


def test_sections_for_connection_backend_only() -> None:
    conn = _connection(variables=[Variable("CONN", "1")])
    store = _store(global_variables=[Variable("GLOBAL", "2")])

    sections = sections_for_connection(conn, store, backend_only=True)
    assert _titles(sections) == ["Variables", "Global variables"]


def test_sections_for_connection_tolerates_missing_store() -> None:
    conn = _connection(variables=[Variable("CONN", "1")])
    sections = sections_for_connection(conn, None)
    assert "<V:CONN>" in _tokens("Variables", sections)
    assert "Global variables" not in _titles(sections)


# -- insert_token (pure logic; no real widget needed for the bounds check) ---


def test_insert_token_is_importable_and_choice_is_frozen() -> None:
    # ``insert_token`` needs a real Gtk.Editable (covered in the GUI tests);
    # here we only pin the dataclass contract the GUI tests rely on.
    choice = TokenChoice("<V:HOST>", "detail", (1, 2))
    assert choice.token == "<V:HOST>"
    assert choice.selection == (1, 2)
    # Frozen: accidental mutation of a shared catalogue entry must fail loudly.
    try:
        choice.token = "other"  # type: ignore[misc]
    except Exception:
        pass
    else:  # pragma: no cover - only if frozen is ever removed
        raise AssertionError("TokenChoice should be frozen")
