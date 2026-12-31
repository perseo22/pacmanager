"""Preset prompt patterns for the regex tester (2026-12-27).

The presets are derived from the REAL Old PAC Manager defaults in
``/opt/asbru/lib/PACUtils.pm`` (``$DEFAULT_COMMAND_PROMPT``,
``$DEFAULT_USERNAME_PROMPT``, ``$DEFAULT_PASSWORD_PROMPT`` — lines
234-236), which is what Old PAC Manager writes into configs and what ``asbru_conn``
matches with (as UTF-8 **byte** strings, through Perl's ``Expect``).

Perl/Python parity was verified engine-to-engine (Perl 5.44 vs Python,
both in byte mode) over the defaults, the presets and a 24-string corpus:
every portable construct behaves identically (``[p|P]``-style classes with
a literal pipe, ``\\s``, ``\\w``, ``\\/``, ``\\033``, ``(?i)``, the ``$``
anchor).  Two caveats carry over:

* **The real ``$DEFAULT_COMMAND_PROMPT`` is Perl-only** — its first
  alternative uses a negative lookahead with a relative backreference
  (``\\g{-1}``), a Perl-only construct Python
  cannot compile.  The importer therefore drops it with a warning, and the
  shell-prompt preset here is a Python-portable equivalent (output ends
  with a prompt character, tolerating trailing terminal escapes — a naive
  ``[$#%>]\\s*$`` misses coloured prompts whose PS1 emits a colour reset
  AFTER the prompt character, found in the field 2026-12-28); Old PAC Manager's own
  default also misses ``PS C:\\> `` while this one catches it.
* **Byte mode** (shared by asbru_conn and PAC): ``\\s``/``\\w`` are
  ASCII-only and ``.`` matches one BYTE, so ``[cC]ontrase.a`` does not
  match ``Contraseña: `` in either engine — the Spanish password prompt
  needs a byte-aware pattern to work at all.

The username/password presets are Old PAC Manager's values **verbatim** (they are
Python-portable); names and descriptions are gettext msgids, built at call
time so the active locale is honoured (module-level ``_()`` calls would
freeze the language at import time).
"""

from __future__ import annotations

from dataclasses import dataclass
from gettext import gettext as _


@dataclass(frozen=True)
class PatternPreset:
    """One selectable preset for the regex tester."""

    #: Localised display name.
    name: str
    #: The regular expression itself (never translated).
    pattern: str
    #: Localised one-line hint describing when to use it.
    description: str
    #: Example terminal output demonstrating a match (not translated).
    sample: str


#: Old PAC Manager's real ``$DEFAULT_PASSWORD_PROMPT`` (PACUtils.pm), verbatim.
#: Note the ``\w+@[\w\-\.]+`` alternative: it also matches
#: "password for root@host:" and "root@host's password:" forms.  A bare
#: "password for david:" still does NOT match (the group needs " for "
#: followed by a colon or a user@host).
OLD_PAC_PASSWORD_PROMPT = (
    r"([pP]ass|[pP]ass[wW]or[dt](\s+for\s+|\w+@[\w\-\.]+)*|[cC]ontrase.a"
    r"|Enter passphrase for key '.+')\s*:\s*$"
)

#: Old PAC Manager's real ``$DEFAULT_USERNAME_PROMPT`` (PACUtils.pm), verbatim.
#: The ``.*`` after the name group also matches trailing text
#: ("username is required:").
OLD_PAC_USERNAME_PROMPT = r"([lL]ogin|[uU]suario|([uU]ser-?)*[nN]ame.*|[uU]ser)\s*:\s*$"

#: The shell-prompt preset: the output ends with a prompt character (#, %, $
#: or >), tolerating trailing terminal escape sequences (colour resets such
#: as ``\x1b[00m`` that coloured PS1s emit AFTER the prompt, window-title
#: OSC sequences, bracketed-paste mode) and whitespace. A naive
#: ``[$#%>]\s*$`` misses the coloured prompts (found in the field
#: 2026-12-28: the spinner ran to the connecting timeout); this mirrors
#: ``BehaviorSettings.connected_pattern`` (pinned equal by a unit test).
#:
#: When is the escape tail needed? Only for patterns that anchor to the
#: END of the output (``$``): the byte stream's end includes invisible
#: resets the terminal never shows, so "ends with" must look past them.
#: Plain unanchored substring patterns (``READY``, ``login:``, ``[#%$>]``)
#: need no escape handling at all — a search finds them wherever they
#: are — which is why prompt patterns written for the Perl Old PAC Manager
#: (which also matched raw, unstripped bytes) worked without ever
#: mentioning escapes.
SHELL_PROMPT_PATTERN = r"[$#%>](?:\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\s)*$"


def prompt_presets() -> list[PatternPreset]:
    """Return the tester's preset list, localised, fresh on every call."""
    return [
        PatternPreset(
            name=_("Shell prompt (bash, zsh, cmd, PowerShell)"),
            pattern=SHELL_PROMPT_PATTERN,
            description=_(
                "Matches when the output ends with a shell prompt character "
                "— use it as a connected pattern"
            ),
            sample=("Last login: Thu Dec 25 09:14:02 2025 from 192.168.1.10\ndavid@server:~$ "),
        ),
        PatternPreset(
            name=_("Username / login prompt"),
            pattern=OLD_PAC_USERNAME_PROMPT,
            description=_(
                "Matches SSH-style login prompts in English or Spanish, "
                "such as 'login:' or 'username:'"
            ),
            sample="Username: ",
        ),
        PatternPreset(
            name=_("Password prompt (Old PAC Manager default)"),
            pattern=OLD_PAC_PASSWORD_PROMPT,
            description=_(
                "Old PAC Manager's password detection pattern: English, Spanish and "
                "SSH key passphrase prompts"
            ),
            sample="Password: ",
        ),
    ]


__all__ = [
    "OLD_PAC_PASSWORD_PROMPT",
    "OLD_PAC_USERNAME_PROMPT",
    "SHELL_PROMPT_PATTERN",
    "PatternPreset",
    "prompt_presets",
]
