"""Tests for Wake-on-LAN packet building and sending (plan P1-11)."""

from __future__ import annotations

import socket
from typing import Any

import pytest

from pac_manager.core.errors import ValidationError
from pac_manager.core.wol import (
    DEFAULT_BROADCAST,
    DEFAULT_PORT,
    PREFIX,
    REPETITIONS,
    build_magic_packet,
    parse_mac,
    send_magic_packet,
)

MAC_BYTES = bytes.fromhex("aabbccddeeff")


class FakeSocket:
    """A recording socket double; no network is touched."""

    def __init__(self) -> None:
        self.options: list[tuple[int, int, int]] = []
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False
        self.error: OSError | None = None

    def setsockopt(self, level: int, option: int, value: int) -> None:
        self.options.append((level, option, value))

    def sendto(self, data: bytes, address: tuple[str, int]) -> int:
        if self.error is not None:
            raise self.error
        self.sent.append((data, address))
        return len(data)

    def close(self) -> None:
        self.closed = True


class FakeFactory:
    def __init__(self, sock: FakeSocket | None = None) -> None:
        self.sock = sock or FakeSocket()
        self.calls: list[tuple[int, int]] = []

    def __call__(self, family: int, kind: int) -> FakeSocket:
        self.calls.append((family, kind))
        return self.sock


# -- parsing ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "aa:bb:cc:dd:ee:ff",
        "AA:BB:CC:DD:EE:FF",
        "aa-bb-cc-dd-ee-ff",
        "aa:bb:cc:dd:ee:ff".upper(),
        "aabb.ccdd.eeff",
        "AABB.CCDD.EEFF",
    ],
)
def test_all_three_mac_formats_parse_to_the_same_six_bytes(value: str) -> None:
    assert parse_mac(value) == MAC_BYTES


@pytest.mark.parametrize(
    "value",
    [
        "",
        "aa:bb",
        "aa:bb:cc:dd:ee",
        "gg:bb:cc:dd:ee:ff",
        "aa:bb-cc:dd:ee:ff",
        "aabbccddeeff",
        " aa:bb:cc:dd:ee:ff",
        "aa:bb:cc:dd:ee:ff ",
        "aa.bb.cc.dd.ee.ff",
    ],
)
def test_invalid_mac_text_raises(value: str) -> None:
    with pytest.raises(ValidationError) as caught:
        parse_mac(value)
    assert caught.value.path == "mac"
    assert caught.value.code == "format"


def test_non_string_mac_raises_a_type_error() -> None:
    with pytest.raises(ValidationError) as caught:
        parse_mac(123)  # type: ignore[arg-type]
    assert caught.value.code == "type"


# -- packet ----------------------------------------------------------------


@pytest.mark.parametrize("value", ["aa:bb:cc:dd:ee:ff", "aabb.ccdd.eeff", MAC_BYTES])
def test_magic_packet_is_six_ff_bytes_then_sixteen_macs(value: str | bytes) -> None:
    packet = build_magic_packet(value)
    assert len(packet) == 6 + 16 * 6
    assert packet == PREFIX + MAC_BYTES * REPETITIONS
    assert REPETITIONS == 16


def test_parsed_mac_must_be_six_bytes() -> None:
    with pytest.raises(ValidationError) as caught:
        build_magic_packet(b"\x00" * 5)
    assert caught.value.path == "mac"
    assert caught.value.code == "format"


def test_mac_must_be_text_or_bytes() -> None:
    with pytest.raises(ValidationError) as caught:
        build_magic_packet(123)  # type: ignore[arg-type]
    assert caught.value.code == "type"


# -- sending ---------------------------------------------------------------


def test_sender_uses_configured_broadcast_and_port() -> None:
    factory = FakeFactory()
    send_magic_packet(
        "aa:bb:cc:dd:ee:ff",
        broadcast="192.168.1.255",
        port=7,
        socket_factory=factory,
    )

    assert factory.calls == [(socket.AF_INET, socket.SOCK_DGRAM)]
    assert factory.sock.options == [(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)]
    assert factory.sock.sent == [(build_magic_packet(MAC_BYTES), ("192.168.1.255", 7))]
    assert factory.sock.closed is True


def test_sender_defaults_match_the_plan() -> None:
    assert DEFAULT_BROADCAST == "255.255.255.255"
    assert DEFAULT_PORT == 9

    factory = FakeFactory()
    send_magic_packet(MAC_BYTES, socket_factory=factory)
    assert factory.sock.sent[0][1] == (DEFAULT_BROADCAST, DEFAULT_PORT)


def test_sender_accepts_a_parsed_mac() -> None:
    factory = FakeFactory()
    send_magic_packet(MAC_BYTES, socket_factory=factory)
    assert factory.sock.sent[0][0] == PREFIX + MAC_BYTES * REPETITIONS


def test_sender_closes_the_socket_when_send_fails() -> None:
    factory = FakeFactory()
    factory.sock.error = OSError("network down")

    with pytest.raises(OSError):
        send_magic_packet(MAC_BYTES, socket_factory=factory)

    assert factory.sock.closed is True


@pytest.mark.parametrize("broadcast", ["", "   ", None, 123])
def test_invalid_broadcast_raises_before_creating_a_socket(broadcast: Any) -> None:
    factory = FakeFactory()
    with pytest.raises(ValidationError) as caught:
        send_magic_packet(MAC_BYTES, broadcast=broadcast, socket_factory=factory)
    assert caught.value.path == "wol.broadcast"
    assert caught.value.code == "required"
    assert factory.calls == []


@pytest.mark.parametrize("port", [True, False, "9", 0, -1, 65536, 1.5])
def test_invalid_port_raises_before_creating_a_socket(port: Any) -> None:
    factory = FakeFactory()
    with pytest.raises(ValidationError) as caught:
        send_magic_packet(MAC_BYTES, port=port, socket_factory=factory)
    assert caught.value.path == "wol.port"
    assert caught.value.code == "range"
    assert factory.calls == []


def test_invalid_mac_raises_before_creating_a_socket() -> None:
    factory = FakeFactory()
    with pytest.raises(ValidationError):
        send_magic_packet("not-a-mac", socket_factory=factory)
    assert factory.calls == []
