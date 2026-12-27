"""Unit tests for the prompt-pattern presets (2026-12-27).

The presets back the regex tester's picker. These guard the invariants the
UI relies on: every pattern compiles, every sample actually matches its own
pattern (so picking a preset never shows a misleading "No match"), and the
password preset is Ásbrú's value verbatim.
"""

from __future__ import annotations

import re

from pac_manager.util.pattern_presets import (
    ASBRU_PASSWORD_PROMPT,
    PatternPreset,
    prompt_presets,
)


def test_presets_is_a_non_empty_list_of_pattern_presets() -> None:
    presets = prompt_presets()
    assert presets, "expected at least one preset"
    assert all(isinstance(p, PatternPreset) for p in presets)


def test_every_preset_pattern_compiles() -> None:
    for preset in prompt_presets():
        re.compile(preset.pattern)  # raises re.error if invalid


def test_every_preset_sample_matches_its_own_pattern() -> None:
    """Picking a preset must demonstrate a match, not a misleading 'No match'."""
    for preset in prompt_presets():
        assert re.search(preset.pattern, preset.sample), (
            f"preset {preset.name!r} sample does not match its pattern"
        )


def test_preset_names_and_descriptions_are_non_empty() -> None:
    for preset in prompt_presets():
        assert preset.name.strip()
        assert preset.description.strip()
        assert preset.sample.strip()


def test_password_preset_is_asbru_verbatim() -> None:
    """The password preset carries Ásbrú's clean value unchanged."""
    password_preset = next(p for p in prompt_presets() if "Password" in p.name)
    assert password_preset.pattern == ASBRU_PASSWORD_PROMPT


def test_password_preset_matches_common_password_prompts() -> None:
    pat = re.compile(ASBRU_PASSWORD_PROMPT)
    for prompt in (
        "Password: ",
        "password: ",
        "Contraseña: ",
        "Enter passphrase for key '/home/u/.ssh/id_rsa': ",
        "[sudo] password: ",
    ):
        assert pat.search(prompt), f"should match {prompt!r}"


def test_password_preset_documented_for_group_limitation() -> None:
    """Ásbrú's value does NOT match "password for USER:" style prompts.

    Its ``(\\s+for\\s+)*`` group demands whitespace on BOTH sides of "for",
    so it can never consume " for:" or " for david:" — the group is dead
    weight and only direct-colon prompts match ("Password:", "[sudo]
    password: ").  Kept verbatim anyway (the import maps Ásbrú's value
    as-is and the preset mirrors it); users who need "password for …"
    detection can extend the pattern in the tester.
    """
    pat = re.compile(ASBRU_PASSWORD_PROMPT)
    assert pat.search("[sudo] password: ")
    assert not pat.search("[sudo] password for david: ")
    assert not pat.search("Password for: ")
    assert not pat.search("password for root@host: ")


def test_shell_preset_matches_typical_prompts() -> None:
    pat = re.compile(next(p for p in prompt_presets() if "Shell" in p.name).pattern)
    assert pat.search("david@host:~$ ")
    assert pat.search("root@host:# ")
    assert pat.search("C:\\Windows\\System32> ")
    assert pat.search("PS C:\\> ")


def test_username_preset_matches_login_prompts() -> None:
    pat = re.compile(next(p for p in prompt_presets() if "Username" in p.name).pattern)
    assert pat.search("login: ")
    assert pat.search("Username: ")
    assert pat.search("user name: ")
    assert pat.search("usuario: ")
