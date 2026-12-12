"""Wake-on-LAN magic packets (plan §9.9, P1-11).

The module parses the three MAC formats PAC Manager 5.0 uses, builds the
standard magic packet (six ``0xFF`` bytes followed by the MAC repeated sixteen
times), and sends it over UDP. The socket factory is injectable, so unit tests
never touch the network; callers treat a send failure as a warning and continue
connecting unless ``wol.required`` asks otherwise.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Callable
from typing import Protocol

from pac_manager.core.errors import ValidationError

DEFAULT_BROADCAST = "255.255.255.255"
DEFAULT_PORT = 9
PREFIX = b"\xff" * 6
REPETITIONS = 16
MAC_LENGTH = 6

_COLON_MAC = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_HYPHEN_MAC = re.compile(r"[0-9A-Fa-f]{2}(?:-[0-9A-Fa-f]{2}){5}")
_DOTTED_MAC = re.compile(r"[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2}")


class DatagramSocket(Protocol):
    """The small socket surface the sender needs."""

    def setsockopt(self, level: int, option: int, value: int) -> None: ...  # pragma: no cover

    def sendto(self, data: bytes, address: tuple[str, int]) -> int: ...  # pragma: no cover

    def close(self) -> None: ...  # pragma: no cover


SocketFactory = Callable[[int, int], DatagramSocket]


def parse_mac(value: str) -> bytes:
    """Parse ``aa:bb:cc:dd:ee:ff``, ``aa-bb-...``, or ``aabb.ccdd.eeff``.

    Upper- and lower-case hexadecimal digits are accepted. Anything else raises
    :class:`ValidationError` with the ``mac`` path.
    """
    if not isinstance(value, str):
        raise ValidationError("mac", "type", "must be a MAC address string")

    if _COLON_MAC.fullmatch(value):
        digits = value.replace(":", "")
    elif _HYPHEN_MAC.fullmatch(value):
        digits = value.replace("-", "")
    elif _DOTTED_MAC.fullmatch(value):
        digits = value.replace(".", "")
    else:
        raise ValidationError(
            "mac",
            "format",
            "must be aa:bb:cc:dd:ee:ff, aa-bb-cc-dd-ee-ff, or aabb.ccdd.eeff",
        )

    return bytes.fromhex(digits)


def build_magic_packet(mac: str | bytes) -> bytes:
    """Return the 102-byte magic packet for *mac*.

    *mac* may be any string accepted by :func:`parse_mac` or the already parsed
    six bytes.
    """
    if isinstance(mac, bytes):
        if len(mac) != MAC_LENGTH:
            raise ValidationError("mac", "format", "parsed MAC must be exactly 6 bytes")
        raw = mac
    elif isinstance(mac, str):
        raw = parse_mac(mac)
    else:
        raise ValidationError("mac", "type", "must be a MAC address string or 6 bytes")

    return PREFIX + raw * REPETITIONS


def send_magic_packet(
    mac: str | bytes,
    *,
    broadcast: str = DEFAULT_BROADCAST,
    port: int = DEFAULT_PORT,
    socket_factory: SocketFactory = socket.socket,
) -> None:
    """Send a magic packet to *broadcast*:*port* over UDP.

    ``SO_BROADCAST`` is enabled before sending so the kernel permits a directed
    broadcast. The socket is always closed; an ``OSError`` is allowed to
    propagate for the caller to turn into a non-fatal warning.
    """
    if not isinstance(broadcast, str) or not broadcast.strip():
        raise ValidationError("wol.broadcast", "required", "broadcast address is required")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValidationError("wol.port", "range", "port must be 1..65535")

    packet = build_magic_packet(mac)
    sock = socket_factory(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast, port))
    finally:
        sock.close()


__all__ = [
    "DEFAULT_BROADCAST",
    "DEFAULT_PORT",
    "MAC_LENGTH",
    "PREFIX",
    "REPETITIONS",
    "build_magic_packet",
    "parse_mac",
    "send_magic_packet",
]
