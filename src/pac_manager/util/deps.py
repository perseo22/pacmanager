"""Dependency detection and diagnostics (plan P6-05).

Provides detection of required/optional external binaries with version probing,
cached results, and distro-specific install hints.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pac_manager.constants import get_bundled_binary, is_flatpak

logger = logging.getLogger(__name__)


class BinaryStatus(Enum):
    """Status of a binary check."""

    AVAILABLE = "available"
    MISSING = "missing"
    ERROR = "error"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class BinaryInfo:
    """Information about a required/optional binary."""

    name: str
    """Binary name (e.g., 'ssh', 'mosh', 'xfreerdp')."""

    display_name: str
    """Human-readable name (e.g., 'OpenSSH', 'MOSH', 'FreeRDP')."""

    purpose: str
    """What this binary is used for (e.g., 'SSH connections')."""

    required_for: frozenset[str]
    """Connection types that require this binary."""

    version_args: tuple[str, ...] = ("--version",)
    """Arguments to get version string."""

    min_version: str | None = None
    """Minimum required version (optional)."""

    install_hints: dict[str, str] = field(default_factory=dict)
    """Distro-specific install commands: distro -> package name/command."""

    optional: bool = False
    """Whether this binary is optional (true) or required (false)."""


# Binary definitions - matches plan §P6-05 requirements
BINARIES: tuple[BinaryInfo, ...] = (
    BinaryInfo(
        name="ssh",
        display_name="OpenSSH",
        purpose="SSH connections",
        required_for=frozenset(["ssh"]),
        version_args=("-V",),
        install_hints={
            "debian": "apt install openssh-client",
            "ubuntu": "apt install openssh-client",
            "fedora": "dnf install openssh-clients",
            "arch": "pacman -S openssh",
            "opensuse": "zypper install openssh",
            "alpine": "apk add openssh-client",
        },
    ),
    BinaryInfo(
        name="mosh",
        display_name="MOSH",
        purpose="MOSH connections (mobile shell)",
        required_for=frozenset(["mosh"]),
        version_args=("--version",),
        install_hints={
            "debian": "apt install mosh",
            "ubuntu": "apt install mosh",
            "fedora": "dnf install mosh",
            "arch": "pacman -S mosh",
            "opensuse": "zypper install mosh",
            "alpine": "apk add mosh",
        },
        optional=True,
    ),
    BinaryInfo(
        name="telnet",
        display_name="Telnet",
        purpose="Telnet connections",
        required_for=frozenset(["telnet"]),
        version_args=("--version",),
        install_hints={
            "debian": "apt install telnet",
            "ubuntu": "apt install telnet",
            "fedora": "dnf install telnet",
            "arch": "pacman -S inetutils",
            "opensuse": "zypper install inetutils",
            "alpine": "apk add busybox-extras",
        },
        optional=True,
    ),
    BinaryInfo(
        name="xfreerdp",
        display_name="FreeRDP (X11)",
        purpose="RDP connections on X11",
        required_for=frozenset(["rdp"]),
        version_args=("/version",),
        install_hints={
            "debian": "apt install freerdp2-x11",
            "ubuntu": "apt install freerdp2-x11",
            "fedora": "dnf install freerdp",
            "arch": "pacman -S freerdp",
            "opensuse": "zypper install freerdp",
            "alpine": "apk add freerdp",
        },
    ),
    BinaryInfo(
        name="wlfreerdp",
        display_name="FreeRDP (Wayland)",
        purpose="RDP connections on Wayland",
        required_for=frozenset(["rdp"]),
        version_args=("/version",),
        install_hints={
            "debian": "apt install freerdp2-wayland",
            "ubuntu": "apt install freerdp2-wayland",
            "fedora": "dnf install freerdp",
            "arch": "pacman -S freerdp",
            "opensuse": "zypper install freerdp",
            "alpine": "apk add freerdp",
        },
    ),
    BinaryInfo(
        name="vncviewer",
        display_name="TigerVNC Viewer",
        purpose="VNC connections",
        required_for=frozenset(["vnc"]),
        version_args=("-Version",),  # Note: capital V for TigerVNC
        install_hints={
            "debian": "apt install tigervnc-viewer",
            "ubuntu": "apt install tigervnc-viewer",
            "fedora": "dnf install tigervnc",
            "arch": "pacman -S tigervnc",
            "opensuse": "zypper install tigervnc",
            "alpine": "apk add tigervnc",
        },
    ),
    BinaryInfo(
        name="gvncviewer",
        display_name="GNOME VNC Viewer",
        purpose="VNC connections (GTK)",
        required_for=frozenset(["vnc"]),
        version_args=("--version",),
        install_hints={
            "debian": "apt install gnome-remote-desktop",
            "ubuntu": "apt install gnome-remote-desktop",
            "fedora": "dnf install gnome-remote-desktop",
            "arch": "pacman -S gnome-remote-desktop",
            "opensuse": "zypper install gnome-remote-desktop",
        },
        optional=True,
    ),
    BinaryInfo(
        name="tigervnc-viewer",
        display_name="TigerVNC Viewer (alt)",
        purpose="VNC connections (alternative)",
        required_for=frozenset(["vnc"]),
        version_args=("-Version",),
        install_hints={
            "debian": "apt install tigervnc-viewer",
            "ubuntu": "apt install tigervnc-viewer",
            "fedora": "dnf install tigervnc",
            "arch": "pacman -S tigervnc",
            "opensuse": "zypper install tigervnc",
            "alpine": "apk add tigervnc",
        },
        optional=True,
    ),
    BinaryInfo(
        name="xtightvncviewer",
        display_name="TightVNC Viewer",
        purpose="VNC connections (TightVNC)",
        required_for=frozenset(["vnc"]),
        version_args=("-version",),
        install_hints={
            "debian": "apt install tightvncviewer",
            "ubuntu": "apt install tightvncviewer",
            "fedora": "dnf install tightvnc",
            "arch": "pacman -S tightvnc",
            "opensuse": "zypper install tightvnc",
        },
        optional=True,
    ),
    BinaryInfo(
        name="mosh-client",
        display_name="MOSH Client (alt)",
        purpose="MOSH connections (alternative binary name)",
        required_for=frozenset(["mosh"]),
        version_args=("--version",),
        install_hints={
            "debian": "apt install mosh",
            "ubuntu": "apt install mosh",
            "fedora": "dnf install mosh",
            "arch": "pacman -S mosh",
            "opensuse": "zypper install mosh",
            "alpine": "apk add mosh",
        },
        optional=True,
    ),
    BinaryInfo(
        name="ssh-askpass",
        display_name="SSH Askpass",
        purpose="SSH password prompts (GUI)",
        required_for=frozenset(["ssh"]),
        version_args=(),
        install_hints={
            "debian": "apt install ssh-askpass",
            "ubuntu": "apt install ssh-askpass-gnome",
            "fedora": "dnf install openssh-askpass",
            "arch": "pacman -S ssh-askpass",
            "opensuse": "zypper install openssh-askpass",
        },
        optional=True,
    ),
    BinaryInfo(
        name="wmctrl",
        display_name="WMCTRL",
        purpose="Focus external windows (X11 only)",
        required_for=frozenset(),
        version_args=("-v",),
        install_hints={
            "debian": "apt install wmctrl",
            "ubuntu": "apt install wmctrl",
            "fedora": "dnf install wmctrl",
            "arch": "pacman -S wmctrl",
            "opensuse": "zypper install wmctrl",
            "alpine": "apk add wmctrl",
        },
        optional=True,
    ),
)


@dataclass(frozen=True, slots=True)
class BinaryCheckResult:
    """Result of a binary check."""

    binary: BinaryInfo
    status: BinaryStatus
    path: str | None = None
    version: str | None = None
    error: str | None = None
    checked_at: float = field(default_factory=time.monotonic)


def _detect_distro() -> str:
    """Detect the Linux distribution for install hints."""
    # Check /etc/os-release first
    try:
        with open("/etc/os-release") as f:
            content = f.read().lower()
            if "debian" in content or "ubuntu" in content:
                return "ubuntu" if "ubuntu" in content else "debian"
            if "fedora" in content:
                return "fedora"
            if "arch" in content or "manjaro" in content or "endeavour" in content:
                return "arch"
            if "opensuse" in content or "suse" in content:
                return "opensuse"
            if "alpine" in content:
                return "alpine"
    except OSError:
        pass

    # Fallback: check package managers
    for distro, cmd in [
        ("debian", "apt"),
        ("fedora", "dnf"),
        ("arch", "pacman"),
        ("opensuse", "zypper"),
        ("alpine", "apk"),
    ]:
        if shutil.which(cmd):
            return distro

    return "unknown"


def _probe_binary(binary: BinaryInfo, timeout: float = 2.0) -> BinaryCheckResult:
    """Probe a single binary for availability and version."""
    path = shutil.which(binary.name)
    if path is None:
        return BinaryCheckResult(
            binary=binary,
            status=BinaryStatus.MISSING,
            error=f"Binary '{binary.name}' not found in PATH",
        )

    if not binary.version_args:
        return BinaryCheckResult(
            binary=binary,
            status=BinaryStatus.AVAILABLE,
            path=path,
        )

    try:
        result = subprocess.run(
            [path, *binary.version_args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        version_output = result.stdout.strip() or result.stderr.strip()
        version = version_output.split("\n")[0] if version_output else "unknown"

        return BinaryCheckResult(
            binary=binary,
            status=BinaryStatus.AVAILABLE,
            path=path,
            version=version,
        )
    except subprocess.TimeoutExpired:
        return BinaryCheckResult(
            binary=binary,
            status=BinaryStatus.TIMEOUT,
            path=path,
            error=f"Version probe timed out after {timeout}s",
        )
    except Exception as e:
        return BinaryCheckResult(
            binary=binary,
            status=BinaryStatus.ERROR,
            path=path,
            error=str(e),
        )


class DependencyChecker:
    """Detects and caches binary availability with version info."""

    def __init__(self, timeout: float = 2.0):
        self._timeout = timeout
        self._cache: dict[str, BinaryCheckResult] = {}
        self._lock = threading.Lock()
        self._distro: str | None = None

    @property
    def distro(self) -> str:
        """Get the detected distribution (cached)."""
        if self._distro is None:
            self._distro = _detect_distro()
        return self._distro

    def get_install_hint(self, binary_name: str) -> str | None:
        """Get the install command for the current distro."""
        for binary in BINARIES:
            if binary.name == binary_name:
                return binary.install_hints.get(self.distro)
        return None

    def check_binary(self, binary_name: str, use_cache: bool = True) -> BinaryCheckResult:
        """Check a single binary by name."""
        binary_info = next((b for b in BINARIES if b.name == binary_name), None)
        if binary_info is None:
            return BinaryCheckResult(
                binary=BinaryInfo(
                    name=binary_name,
                    display_name=binary_name,
                    purpose="Unknown",
                    required_for=frozenset(),
                ),
                status=BinaryStatus.ERROR,
                error=f"Unknown binary: {binary_name}",
            )

        # In Flatpak, check bundled binaries first
        if is_flatpak():
            bundled = get_bundled_binary(binary_name)
            if bundled and bundled.exists():
                # Probe version of bundled binary
                try:
                    proc = subprocess.run(
                        [str(bundled), *binary_info.version_args],
                        capture_output=True,
                        text=True,
                        timeout=self._timeout,
                    )
                    version_output = proc.stdout.strip() or proc.stderr.strip()
                    version = version_output.split("\n")[0] if version_output else "unknown"
                    return BinaryCheckResult(
                        binary=binary_info,
                        status=BinaryStatus.AVAILABLE,
                        path=str(bundled),
                        version=version,
                    )
                except Exception:
                    # If version probe fails, still report as available
                    return BinaryCheckResult(
                        binary=binary_info,
                        status=BinaryStatus.AVAILABLE,
                        path=str(bundled),
                        version="unknown",
                    )

        with self._lock:
            if use_cache and binary_name in self._cache:
                cached = self._cache[binary_name]
                # Cache for 5 minutes
                if time.monotonic() - cached.checked_at < 300:
                    return cached

            result = _probe_binary(binary_info, self._timeout)
            self._cache[binary_name] = result
            return result

    def check_all(self, use_cache: bool = True) -> dict[str, BinaryCheckResult]:
        """Check all registered binaries."""
        results = {}
        for binary in BINARIES:
            results[binary.name] = self.check_binary(binary.name, use_cache=use_cache)
        return results

    def check_for_connection_types(
        self, connection_types: set[str]
    ) -> dict[str, BinaryCheckResult]:
        """Check binaries required for specific connection types."""
        required_binaries = set()
        for binary in BINARIES:
            if binary.required_for & connection_types:
                required_binaries.add(binary.name)

        results = {}
        for name in required_binaries:
            results[name] = self.check_binary(name)
        return results

    def get_missing_for_connection_types(self, connection_types: set[str]) -> list[str]:
        """Get list of missing binaries for connection types."""
        results = self.check_for_connection_types(connection_types)
        return [name for name, result in results.items() if result.status != BinaryStatus.AVAILABLE]

    def is_available(self, binary_name: str) -> bool:
        """Quick check if a binary is available (uses cache)."""
        result = self.check_binary(binary_name)
        return result.status == BinaryStatus.AVAILABLE

    def get_diagnostics_rows(self) -> list[dict[str, Any]]:
        """Get diagnostics rows for UI display."""
        results = self.check_all()
        rows = []
        for binary in BINARIES:
            result = results[binary.name]
            install_hint = binary.install_hints.get(self.distro)
            rows.append(
                {
                    "name": binary.name,
                    "display_name": binary.display_name,
                    "purpose": binary.purpose,
                    "status": result.status.value,
                    "path": result.path,
                    "version": result.version,
                    "error": result.error,
                    "optional": binary.optional,
                    "install_hint": install_hint,
                    "required_for": ", ".join(sorted(binary.required_for)) or "N/A",
                }
            )
        return rows


# Global instance for convenience
_global_checker: DependencyChecker | None = None
_global_lock = threading.Lock()


def get_global_checker() -> DependencyChecker:
    """Get or create the global dependency checker."""
    global _global_checker
    with _global_lock:
        if _global_checker is None:
            _global_checker = DependencyChecker()
        return _global_checker


def reset_global_checker() -> None:
    """Reset the global checker (mainly for testing)."""
    global _global_checker
    with _global_lock:
        _global_checker = None


# Convenience functions
def check_binary(binary_name: str) -> BinaryCheckResult:
    """Check a single binary using the global checker."""
    return get_global_checker().check_binary(binary_name)


def check_all_binaries() -> dict[str, BinaryCheckResult]:
    """Check all binaries using the global checker."""
    return get_global_checker().check_all()


def get_diagnostics_rows() -> list[dict[str, Any]]:
    """Get diagnostics rows for UI."""
    return get_global_checker().get_diagnostics_rows()


def get_missing_for_connection_types(connection_types: set[str]) -> list[str]:
    """Get missing binaries for connection types."""
    return get_global_checker().get_missing_for_connection_types(connection_types)


__all__ = [
    "BINARIES",
    "BinaryCheckResult",
    "BinaryInfo",
    "BinaryStatus",
    "DependencyChecker",
    "check_all_binaries",
    "check_binary",
    "get_diagnostics_rows",
    "get_global_checker",
    "get_missing_for_connection_types",
    "reset_global_checker",
]
