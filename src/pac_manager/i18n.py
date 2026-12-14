"""Internationalization (i18n) support for PAC Manager.

This module sets up gettext for translation support. It must be imported
early in the application lifecycle, before any UI modules that use `_()`.
"""

from __future__ import annotations

import contextlib
import gettext
import locale
import os
from pathlib import Path


def setup_gettext() -> gettext.GNUTranslations | gettext.NullTranslations:
    """Set up gettext for the application.

    Returns the translation object for the current locale.
    """
    # Initialize locale from environment variables (LANG, LC_ALL, etc.)
    # This must be called before gettext.translation() to pick up the right locale
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")

    # Determine the locale directory
    # First check if we're running from source (development)
    # __file__ is .../src/pac_manager/i18n.py, so parents[2] is the project root
    src_locale_dir = Path(__file__).parents[2] / "po"
    if src_locale_dir.exists():
        locale_dir = str(src_locale_dir)
    else:
        # Fallback to system locale directory
        # Could also be XDG_DATA_DIRS + /locale
        locale_dir = os.environ.get("PAC_MANAGER_LOCALE_DIR", "/usr/share/locale")

    # Set up gettext
    gettext.bindtextdomain("pac-manager", locale_dir)
    gettext.textdomain("pac-manager")

    # Get the translation for the current locale
    current_locale = locale.getlocale()[0]
    languages = [current_locale] if current_locale else None
    translation = gettext.translation(
        "pac-manager",
        localedir=locale_dir,
        languages=languages,
        fallback=True,
    )

    return translation


def get_translation() -> gettext.GNUTranslations | gettext.NullTranslations:
    """Get the current translation object."""
    return setup_gettext()


def refresh_translation() -> gettext.GNUTranslations | gettext.NullTranslations:
    """Refresh the translation object (useful after locale change)."""
    global _translation
    _translation = setup_gettext()
    return _translation


# Initialize translation on module import
_translation = setup_gettext()

# Re-export gettext function for convenience
gettext_func = _translation.gettext
ngettext = _translation.ngettext
