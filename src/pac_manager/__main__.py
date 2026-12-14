"""Entry point for ``python -m pac_manager`` and the ``pac`` console script."""

from __future__ import annotations

import contextlib
import locale
from collections.abc import Sequence

# Set locale from environment BEFORE importing i18n
# This ensures gettext picks up the correct locale
with contextlib.suppress(locale.Error):
    locale.setlocale(locale.LC_ALL, "")

# Initialize i18n early, before any UI modules that use _()
from pac_manager import (
    cli,
    i18n,  # noqa: F401
)


def main(argv: Sequence[str] | None = None) -> int:
    """Run PAC Manager and return the process exit code."""
    return cli.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
