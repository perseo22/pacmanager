"""Entry point for ``python -m pac_manager`` and the ``pac`` console script.

The command-line parser and the GTK application are introduced in P0-04 and
P0-05. For now the skeleton deliberately does nothing and exits successfully,
which keeps packaging and smoke checks meaningful from the first commit.
"""

from __future__ import annotations


def main() -> int:
    """Run PAC Manager and return the process exit code."""
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
