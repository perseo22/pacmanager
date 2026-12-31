"""Unit tests for the prompt-pattern presets (2026-12-27).

The presets back the regex tester's picker. These guard the invariants the
UI relies on: every pattern compiles, every sample actually matches its own
pattern (so picking a preset never shows a misleading "No match"), and the
password preset is Ásbrú's value verbatim.
"""

from __future__ import annotations

import re

from pac_manager.core.model import BehaviorSettings
from pac_manager.util.pattern_presets import (
    OLD_PAC_PASSWORD_PROMPT,
    OLD_PAC_USERNAME_PROMPT,
    SHELL_PROMPT_PATTERN,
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


def test_password_preset_is_old_pac_verbatim() -> None:
    """The password preset carries Old PAC Manager's clean value unchanged."""
    password_preset = next(p for p in prompt_presets() if "Password" in p.name)
    assert password_preset.pattern == OLD_PAC_PASSWORD_PROMPT


def test_shell_preset_matches_the_connected_pattern_default() -> None:
    """The model default and the shell-preset stay in sync.

    ``BehaviorSettings.connected_pattern`` defaults to the same regex the
    tester offers as the "Shell prompt" preset (flipped 2026-12-27); if
    either side changes, this test forces the divergence to be a decision.
    """
    shell_preset = next(p for p in prompt_presets() if "Shell" in p.name)
    assert BehaviorSettings().connected_pattern == shell_preset.pattern


def test_password_preset_matches_common_password_prompts() -> None:
    pat = re.compile(OLD_PAC_PASSWORD_PROMPT)
    for prompt in (
        "Password: ",
        "password: ",
        "Contraseña: ",
        "Enter passphrase for key '/home/u/.ssh/id_rsa': ",
        "[sudo] password: ",
        # The real PACUtils.pm value's user@host alternative:
        "root@host's password: ",
        "password for root@host: ",
    ):
        assert pat.search(prompt), f"should match {prompt!r}"


def test_password_preset_documented_bare_user_limitation() -> None:
    """Old PAC Manager's value does NOT match bare "password for USER:" prompts.

    The real ``$DEFAULT_PASSWORD_PROMPT`` repeats ``(\\s+for\\s+|
    \\w+@[\\w\\-\\.]+)`` — " for " only chains when followed by another
    alternative or a colon, so a bare "password for david:" (no @host)
    slips through while "password for root@host:" and the SSH
    "root@host's password:" form match.  Kept verbatim anyway (the import
    maps Old PAC Manager's value as-is and the preset mirrors it); users who need
    bare-"for" detection can extend the pattern in the tester.
    """
    pat = re.compile(OLD_PAC_PASSWORD_PROMPT)
    assert pat.search("[sudo] password: ")
    assert not pat.search("[sudo] password for david: ")
    assert not pat.search("Password for: ")


def test_password_preset_bytes_mode_spanish_caveat() -> None:
    """Engine fidelity: in BYTES mode [cC]ontrase.a misses Contraseña.

    Both Old PAC Manager (encode('utf8', …) + Expect) and PAC (pattern.compile
    on .encode("utf-8"), bytes buffer) match byte strings, where ``.`` is
    one BYTE — the 2-byte ñ breaks the class+dot+literal alignment.  The
    pattern works in str mode only; documented in the presets module.
    """
    byte_pat = re.compile(OLD_PAC_PASSWORD_PROMPT.encode("utf-8"))
    assert not byte_pat.search("Contraseña: ".encode())
    # The same pattern in str mode DOES match — the caveat is byte-mode only.
    assert re.compile(OLD_PAC_PASSWORD_PROMPT).search("Contraseña: ")


def test_shell_preset_matches_typical_prompts() -> None:
    pat = re.compile(next(p for p in prompt_presets() if "Shell" in p.name).pattern)
    assert pat.search("david@host:~$ ")
    assert pat.search("root@host:# ")
    assert pat.search("C:\\Windows\\System32> ")
    assert pat.search("PS C:\\> ")


def test_shell_preset_tolerates_trailing_terminal_escapes() -> None:
    """Coloured prompts emit escape sequences AFTER the prompt character.

    Field report 2026-12-28: a coloured PS1 whose colour reset
    (``\\x1b[00m``) follows the ``$`` made the naive ``[$#%>]\\s*$`` never
    match — the connecting spinner ran to its timeout on a healthy
    session. The preset/default tolerate CSI and OSC tails; the real
    captured bytes from the reporter's shell are pinned here.
    """
    pat = re.compile(SHELL_PROMPT_PATTERN.encode("utf-8"))
    # Real capture (2026-12-28, this machine's bashrc coloured PS1).
    real_capture = b"[david@host\x1b[01;37m ~\x1b[01;32m]$\x1b[00m "
    assert pat.search(real_capture)
    # The naive pattern really did miss it — the pinned bug:
    assert not re.compile(rb"[$#%>]\s*$").search(real_capture)
    # Other realistic tails: colour reset, window-title OSC, bracketed
    # paste mode — and the plain forms still match.
    assert pat.search(b"host:~$ \x1b[0m")
    assert pat.search(b"host:~$ \x1b]0;david@host:~\x07")
    assert pat.search(b"host:~$ \x1b[?2004h")
    assert pat.search(b"david@host:~$ ")
    # MOTD noise still does not match at the end.
    assert not pat.search(b"Welcome to the server\nsome text")


def test_username_preset_matches_login_prompts() -> None:
    pat = re.compile(OLD_PAC_USERNAME_PROMPT)
    assert pat.search("login: ")
    assert pat.search("Username: ")
    assert pat.search("user name: ")
    assert pat.search("usuario: ")
    # The real default's `.*` also handles trailing text and the bare form.
    assert pat.search("username is required: ")
    assert pat.search("user: ")
    assert not pat.search("what is your name? ")
