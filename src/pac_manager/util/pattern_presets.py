"""Preset prompt patterns for the regex tester (2026-12-27).

Ásbrú ships prompt-detection regexes for shell prompts, login prompts and
password prompts.  The tester dialog offers a small set of ready-made
starting points derived from them:

* the password pattern is Ásbrú's own value, verbatim (it is the one of the
  three that is clean in Ásbrú's configs);
* the command/username patterns are correct functional equivalents — the
  copies Ásbrú leaves in the wild are over-escaped (``\\\\s`` instead of
  ``\\s``) and do not compile to what they look like, so they are not
  reusable as-is.

Names and descriptions are gettext msgids; :func:`prompt_presets` builds
the list at call time so the active locale is honoured (module-level
``_()`` calls would freeze the language at import time).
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


#: Ásbrú's password prompt pattern, verbatim.
ASBRU_PASSWORD_PROMPT = (
    r"([p|P]ass|[p|P]ass[w|W]or[d|t](\s+for\s+)*|[c|C]ontrase.a"
    r"|Enter passphrase for key '.+')\s*:\s*$"
)


def prompt_presets() -> list[PatternPreset]:
    """Return the tester's preset list, localised, fresh on every call."""
    return [
        PatternPreset(
            name=_("Shell prompt (bash, zsh, cmd, PowerShell)"),
            pattern=r"[$#%>]\s*$",
            description=_(
                "Matches when the output ends with a shell prompt character "
                "— use it as a connected pattern"
            ),
            sample=("Last login: Thu Dec 25 09:14:02 2025 from 192.168.1.10\ndavid@server:~$ "),
        ),
        PatternPreset(
            name=_("Username / login prompt"),
            pattern=r"(?i)(login|usuario|user[- ]?name)\s*:\s*$",
            description=_(
                "Matches SSH-style login prompts in English or Spanish, "
                "such as 'login:' or 'username:'"
            ),
            sample="Username: ",
        ),
        PatternPreset(
            name=_("Password prompt (Ásbrú default)"),
            pattern=ASBRU_PASSWORD_PROMPT,
            description=_(
                "Ásbrú's password detection pattern: English, Spanish and "
                "SSH key passphrase prompts"
            ),
            sample="Password: ",
        ),
    ]


__all__ = ["ASBRU_PASSWORD_PROMPT", "PatternPreset", "prompt_presets"]
