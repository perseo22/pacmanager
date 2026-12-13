"""Session type detection and Wayland/X11 behavior (plan P6-06).

Provides utilities to detect the current session type (Wayland/X11/TTY)
and adjust application behavior accordingly.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache

logger = logging.getLogger(__name__)


class SessionType(Enum):
    """Type of display server session."""

    WAYLAND = "wayland"
    X11 = "x11"
    TTY = "tty"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class SessionTypeInfo:
    """Information about the current session type."""

    type: SessionType
    """The detected session type."""

    is_wayland: bool
    """True if running under Wayland."""

    is_x11: bool
    """True if running under X11."""

    is_tty: bool
    """True if running on a TTY (no display server)."""

    display: str | None
    """Value of $DISPLAY environment variable."""

    wayland_display: str | None
    """Value of $WAYLAND_DISPLAY environment variable."""

    xdg_session_type: str | None
    """Value of $XDG_SESSION_TYPE environment variable."""

    xdg_current_desktop: str | None
    """Value of $XDG_CURRENT_DESKTOP environment variable."""


@lru_cache(maxsize=1)
def detect_session_type() -> SessionTypeInfo:
    """Detect the current session type.

    Returns:
        SessionTypeInfo with detected session type and related info.

    The detection is cached since it won't change during the application lifetime.
    """
    # Check XDG_SESSION_TYPE first (most reliable)
    xdg_session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()

    # Check Wayland-specific environment
    wayland_display = os.environ.get("WAYLAND_DISPLAY")
    display = os.environ.get("DISPLAY")

    # Determine session type
    if xdg_session_type == "wayland" or wayland_display is not None:
        session_type = SessionType.WAYLAND
        is_wayland = True
        is_x11 = False
        is_tty = False
    elif xdg_session_type == "x11" or display is not None:
        session_type = SessionType.X11
        is_wayland = False
        is_x11 = True
        is_tty = False
    else:
        # No display server detected - likely TTY or SSH
        session_type = SessionType.TTY
        is_wayland = False
        is_x11 = False
        is_tty = True

    return SessionTypeInfo(
        type=session_type,
        is_wayland=is_wayland,
        is_x11=is_x11,
        is_tty=is_tty,
        display=display or None,
        wayland_display=wayland_display or None,
        xdg_session_type=xdg_session_type or None,
        xdg_current_desktop=os.environ.get("XDG_CURRENT_DESKTOP") or None,
    )


def is_wayland() -> bool:
    """Quick check if running under Wayland."""
    return detect_session_type().is_wayland


def is_x11() -> bool:
    """Quick check if running under X11."""
    return detect_session_type().is_x11


def is_tty() -> bool:
    """Quick check if running on TTY (no display server)."""
    return detect_session_type().is_tty


# Feature flags based on session type
@lru_cache(maxsize=1)
def get_feature_flags() -> dict[str, bool]:
    """Get feature availability flags based on session type.

    Returns:
        Dict of feature names to availability booleans.
    """
    info = detect_session_type()

    return {
        "global_hotkeys": not info.is_wayland,  # Global hotkeys only work on X11
        "x11_window_geometry": info.is_x11,  # Window geometry only on X11
        "focus_client_window": info.is_x11,  # Focus external window only on X11
        "wayland_rdp_prefer_wlfreerdp": info.is_wayland,  # Prefer wlfreerdp on Wayland
        "screen_capture": True,  # Available on both (different APIs)
        "clipboard_sync": True,  # Available on both (different APIs)
    }


def get_wayland_limitations() -> list[str]:
    """Get list of Wayland-specific limitations for user-facing messages."""
    info = detect_session_type()
    if not info.is_wayland:
        return []

    return [
        "Global keyboard shortcuts are disabled on Wayland "
        "(security restriction). Use in-app shortcuts instead.",
        "External window management (focus, geometry) is limited on Wayland.",
        "Some X11-specific features are unavailable.",
    ]


# Thread-safe one-time toast flag
_wayland_toast_shown = False
_wayland_toast_lock = threading.Lock()


def should_show_wayland_toast() -> bool:
    """Check if the Wayland info toast should be shown (once per session)."""
    global _wayland_toast_shown
    if not detect_session_type().is_wayland:
        return False

    with _wayland_toast_lock:
        if _wayland_toast_shown:
            return False
        _wayland_toast_shown = True
        return True


def mark_wayland_toast_shown() -> None:
    """Mark the Wayland toast as shown."""
    global _wayland_toast_shown
    with _wayland_toast_lock:
        _wayland_toast_shown = True


def reset_wayland_toast_for_testing() -> None:
    """Reset the toast flag for testing."""
    global _wayland_toast_shown
    with _wayland_toast_lock:
        _wayland_toast_shown = False


__all__ = [
    "SessionType",
    "SessionTypeInfo",
    "detect_session_type",
    "get_feature_flags",
    "get_wayland_limitations",
    "is_tty",
    "is_wayland",
    "is_x11",
    "mark_wayland_toast_shown",
    "reset_wayland_toast_for_testing",
    "should_show_wayland_toast",
]
