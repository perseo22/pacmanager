"""PAC Manager — a modern Linux connection manager.

This package is the root of the PAC Manager implementation. The
architecture and task breakdown live in the project plan next to the
repository.
"""

from __future__ import annotations

__all__ = ["__version__", "i18n"]

__version__ = "5.0.1"

from pac_manager import i18n
