"""Tests for log path expansion and secret redaction (plan P1-10)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from pac_manager.core.errors import ValidationError
from pac_manager.core.log_rules import (
    DEFAULT_PATTERN,
    MAX_COMPONENT,
    MAX_PATH,
    REDACTED,
    LogContext,
    Redactor,
    _fit_path,
    expand_filename,
    resolve_log_path,
    sanitize_component,
)

NOW = datetime(2026, 12, 12, 9, 34, 56)


# -- sanitization ----------------------------------------------------------


def test_forbidden_characters_become_underscores() -> None:
    assert sanitize_component('a/b\\c:d*e?f"g<h>i|j') == "a_b_c_d_e_f_g_h_i_j"


@pytest.mark.parametrize("character", ["\x00", "\n", "\t", "\x1f", "\x7f", "\u200b", "\u2028"])
def test_control_characters_become_underscores(character: str) -> None:
    assert sanitize_component(f"a{character}b") == "a_b"


def test_spaces_collapse_and_are_stripped() -> None:
    assert sanitize_component("  a   b  ") == "a b"


def test_unicode_text_passes_through() -> None:
    assert sanitize_component("café-Ünïcode") == "café-Ünïcode"


@pytest.mark.parametrize("value", ["", ".", ".."])
def test_empty_and_dot_names_become_underscore(value: str) -> None:
    assert sanitize_component(value) == "_"


def test_default_component_cap_is_80() -> None:
    assert MAX_COMPONENT == 80
    assert sanitize_component("a" * 100) == "a" * 80


def test_custom_component_cap_truncates() -> None:
    assert sanitize_component("abcdef", limit=5) == "abcde"


def test_truncation_that_only_leaves_dots_falls_back_to_underscore() -> None:
    assert sanitize_component("....a", limit=3) == "_"


@pytest.mark.parametrize("limit", [0, -1])
def test_non_positive_limit_is_rejected(limit: int) -> None:
    with pytest.raises(ValidationError) as caught:
        sanitize_component("value", limit=limit)
    assert caught.value.path == "log.limit"
    assert caught.value.code == "range"


# -- token expansion -------------------------------------------------------


def test_every_simple_token_is_expanded_and_sanitized() -> None:
    context = LogContext(
        name="web/01",
        group="prod:web",
        host="web.example.com",
        user="deploy",
        type="ssh",
        connection_id="abcdef1234567890",
    )
    assert expand_filename("%n-%g-%h-%u-%t-%i", context, now=NOW) == (
        "web_01-prod_web-web.example.com-deploy-ssh-abcdef12"
    )


def test_strftime_tokens_and_literal_percent() -> None:
    assert expand_filename("%Y%m%d_%H%M%S.log", now=NOW) == "20261212_093456.log"
    assert expand_filename("100%%_%Y.log", now=NOW) == "100%_2026.log"


def test_unknown_token_and_trailing_percent_are_literal() -> None:
    assert expand_filename("a%qb%%", now=NOW) == "a%qb%"
    assert expand_filename("a%", now=NOW) == "a%"


def test_empty_tokens_expand_to_underscore() -> None:
    assert expand_filename("%n-%g-%h-%u-%t", LogContext(), now=NOW) == "_-_-_-_-_"


def test_short_connection_id_is_not_padded() -> None:
    context = LogContext(connection_id="abc")
    assert expand_filename("%i", context, now=NOW) == "abc"


def test_none_and_empty_patterns_use_the_default() -> None:
    context = LogContext(name="web")
    expected = "web_20261212_093456.log"
    assert DEFAULT_PATTERN == "%n_%Y%m%d_%H%M%S.log"
    assert expand_filename(None, context, now=NOW) == expected
    assert expand_filename("", context, now=NOW) == expected


def test_default_context_and_clock_are_used_when_omitted() -> None:
    expanded = expand_filename("plain.log")
    assert expanded.startswith("plain.log")


def test_expanded_filename_is_one_component_and_capped() -> None:
    expanded = expand_filename("x" * 300, now=NOW)
    assert "/" not in expanded
    assert len(expanded) == MAX_PATH


# -- path resolution -------------------------------------------------------


def test_resolve_returns_a_path_in_the_requested_directory(tmp_path: Path) -> None:
    directory = tmp_path / "logs"
    path = resolve_log_path(directory, "plain.log", exists=lambda _: False, now=NOW)
    assert path == directory / "plain.log"


def test_resolve_uses_path_exists_by_default(tmp_path: Path) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    path = resolve_log_path(directory, "plain.log", now=NOW)
    assert path == directory / "plain.log"


def test_collisions_get_increasing_suffixes(tmp_path: Path) -> None:
    directory = tmp_path / "logs"
    taken = {"app.log", "app_1.log"}
    path = resolve_log_path(
        directory,
        "app.log",
        exists=lambda candidate: candidate.name in taken,
        now=NOW,
    )
    assert path == directory / "app_2.log"


def test_collision_limit_is_enforced(tmp_path: Path) -> None:
    with pytest.raises(ValidationError) as caught:
        resolve_log_path(
            tmp_path,
            "app.log",
            exists=lambda _: True,
            max_collisions=0,
        )
    assert caught.value.path == "log.pattern"
    assert caught.value.code == "collision"


def test_traversal_in_a_token_cannot_escape_the_directory(tmp_path: Path) -> None:
    path = resolve_log_path(
        tmp_path / "logs",
        "%n.log",
        context=LogContext(name="../evil"),
        exists=lambda _: False,
        now=NOW,
    )
    assert path.parent == tmp_path / "logs"
    assert "/" not in path.name
    assert path.name == ".._evil.log"


def test_absolute_pattern_is_sanitized_to_a_single_component(tmp_path: Path) -> None:
    path = resolve_log_path(
        tmp_path / "logs",
        "/etc/passwd",
        exists=lambda _: False,
        now=NOW,
    )
    assert path.parent == tmp_path / "logs"
    assert path.name == "_etc_passwd"


def test_dot_dot_pattern_does_not_escape(tmp_path: Path) -> None:
    path = resolve_log_path(
        tmp_path / "logs",
        "../../secret.log",
        exists=lambda _: False,
        now=NOW,
    )
    assert path.parent == tmp_path / "logs"
    assert "/" not in path.name
    assert path.name == ".._.._secret.log"


def test_full_path_is_capped(tmp_path: Path) -> None:
    path = resolve_log_path(
        tmp_path / "logs",
        "a" * 400 + ".log",
        exists=lambda _: False,
        now=NOW,
    )
    assert len(str(path)) <= MAX_PATH
    assert path.parent == tmp_path / "logs"


def test_fit_path_keeps_a_short_path_unchanged() -> None:
    assert _fit_path(Path("/tmp"), "a.log") == Path("/tmp") / "a.log"


def test_fit_path_preserves_the_suffix_when_truncating() -> None:
    path = _fit_path(Path("/tmp"), "a" * 300 + ".log")
    assert len(str(path)) <= MAX_PATH
    assert path.name.endswith(".log")


def test_fit_path_raises_when_the_directory_leaves_no_room() -> None:
    with pytest.raises(ValidationError) as caught:
        _fit_path(Path("/" + "d" * 240), "a.log")
    assert caught.value.path == "log.directory"
    assert caught.value.code == "length"


def test_fit_path_truncates_the_whole_name_when_the_suffix_is_too_long() -> None:
    path = _fit_path(Path("/" + "d" * 230), "a.verylongsuffix")
    assert len(str(path)) <= MAX_PATH
    assert path.name == "a.verylo"


def test_fit_path_never_returns_a_dot_component() -> None:
    path = _fit_path(Path("/" + "d" * 236), "...")
    assert path.name == "_"


# -- redaction -------------------------------------------------------------


def test_redacts_longest_secret_first_to_avoid_partial_matches() -> None:
    redactor = Redactor(["abcde", "bcd"])
    assert redactor.redact("abcdef") == REDACTED + "f"


def test_overlapping_secrets_are_each_redacted() -> None:
    redactor = Redactor(["abcd", "bc"])
    assert redactor.redact("abcd xbc") == f"{REDACTED} x{REDACTED}"


def test_empty_and_one_character_secrets_are_ignored() -> None:
    redactor = Redactor(["", "x", "yy"])
    assert redactor.redact("x yy") == f"x {REDACTED}"


def test_password_assignments_are_redacted_with_their_key() -> None:
    redactor = Redactor()
    text = "password=secret PASSWD : hunter2 passphrase:abc"
    assert redactor.redact(text) == (f"password={REDACTED} PASSWD={REDACTED} passphrase={REDACTED}")


def test_binary_redaction_preserves_non_utf8_bytes() -> None:
    redactor = Redactor([b"hunter2"])
    data = b"\xffhunter2\x00password=secret"
    assert (
        redactor.redact(data) == b"\xff" + REDACTED.encode() + b"\x00password=" + REDACTED.encode()
    )


def test_text_secrets_also_redact_bytes() -> None:
    redactor = Redactor(["hunter2"])
    assert redactor.redact_bytes(b"hunter2") == REDACTED.encode()


def test_byte_secrets_also_redact_text() -> None:
    redactor = Redactor([b"hunter2"])
    assert redactor.redact("hunter2") == REDACTED


def test_multibyte_byte_secret_is_redacted_as_bytes_but_not_as_a_single_char() -> None:
    redactor = Redactor([b"\xc3\xa9"])
    assert redactor.redact("é") == "é"
    assert redactor.redact_bytes(b"\xc3\xa9") == REDACTED.encode()


def test_one_byte_secrets_are_ignored() -> None:
    redactor = Redactor([b"x"])
    assert redactor.redact_bytes(b"x marks") == b"x marks"


def test_setting_new_secrets_replaces_the_old_set() -> None:
    redactor = Redactor(["oldsecret"])
    redactor.set_secrets(["newsecret"])
    assert redactor.redact("oldsecret newsecret") == f"oldsecret {REDACTED}"


def test_empty_redactor_only_applies_the_password_pattern() -> None:
    redactor = Redactor()
    assert redactor.redact("nothing to hide") == "nothing to hide"
    assert redactor.redact_bytes(b"nothing to hide") == b"nothing to hide"
    assert redactor.redact("token=value") == "token=value"


def test_secret_types_other_than_str_or_bytes_are_rejected() -> None:
    with pytest.raises(TypeError):
        Redactor([1])  # type: ignore[list-item]
