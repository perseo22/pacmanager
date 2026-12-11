"""Entry point for ``python -m pac_manager`` and the ``pac`` console script."""

from __future__ import annotations

from collections.abc import Sequence

from pac_manager import cli


def main(argv: Sequence[str] | None = None) -> int:
    """Run PAC Manager and return the process exit code."""
    return cli.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
