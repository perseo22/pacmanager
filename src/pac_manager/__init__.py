"""PAC Manager — a modern Linux connection manager.

This package is the root of the PAC Manager 5.0.0 implementation. The
architecture and task breakdown live in ``PAC-Manager-5.0.0-PLAN.md`` next to
the repository.
"""

from __future__ import annotations

__all__ = ["__version__", "i18n"]

__version__ = "5.0.0"

from pac_manager import i18n
