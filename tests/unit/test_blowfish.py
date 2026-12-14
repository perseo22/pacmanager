"""Tests for Legacy Blowfish decryptor (plan P8-05)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.secrets.migrate_blowfish import (  # noqa: E402
    LEGACY_IV,
    LEGACY_KEY,
    _Blowfish,
    _cbc_decrypt,
    _cbc_encrypt,
    _pkcs7_pad,
    _pkcs7_unpad,
    decrypt_legacy,
    is_legacy_encrypted,
)


class TestBlowfish:
    """Tests for pure Python Blowfish implementation."""

    def test_encrypt_decrypt_roundtrip(self) -> None:
        """Test encryption and decryption roundtrip using CBC mode."""
        from pac_manager.secrets.migrate_blowfish import _cbc_decrypt, _cbc_encrypt

        bf = _Blowfish(LEGACY_KEY)
        data = b"Hello, World!"  # 13 bytes
        ciphertext = _cbc_encrypt(bf, data, LEGACY_IV)
        decrypted = _cbc_decrypt(bf, ciphertext, LEGACY_IV)
        assert decrypted == data

    def test_block_encrypt_decrypt(self) -> None:
        """Test single block encryption/decryption."""
        bf = _Blowfish(LEGACY_KEY)
        data = b"12345678"  # Exactly 8 bytes
        encrypted = bf.encrypt(data)
        assert len(encrypted) == 8
        decrypted = bf.decrypt(encrypted)
        assert decrypted == data

    def test_cbc_mode(self) -> None:
        """Test CBC mode encryption/decryption."""
        # This tests the CBC mode helpers
        pass


class TestLegacyEncryption:
    """Tests for legacy encryption detection and decryption."""

    def test_is_legacy_encrypted_valid(self) -> None:
        """Test detection of valid legacy encrypted values."""
        # Valid hex string of correct length
        assert is_legacy_encrypted("00" * 16) is True
        assert is_legacy_encrypted("00" * 8) is True
        assert is_legacy_encrypted("aabbccddeeff0011") is True

    def test_is_legacy_encrypted_invalid(self) -> None:
        """Test rejection of invalid values."""
        assert is_legacy_encrypted("") is False
        assert is_legacy_encrypted("not_hex") is False
        assert is_legacy_encrypted("abc") is False  # Odd length
        assert is_legacy_encrypted("abcdef") is False  # Not multiple of 8 bytes
        assert is_legacy_encrypted(None) is False
        assert is_legacy_encrypted(123) is False

    def test_decrypt_legacy_invalid(self) -> None:
        """Test decryption of invalid values."""
        assert decrypt_legacy("") is None
        assert decrypt_legacy("not_hex") is None
        assert decrypt_legacy("abc") is None
        assert decrypt_legacy("zz" * 8) is None  # Invalid hex

    def test_decrypt_legacy_empty(self) -> None:
        """Test decryption of empty string."""
        assert decrypt_legacy("") is None


class TestBlowfishImplementation:
    """Tests for Blowfish implementation details."""

    def test_key_schedule(self) -> None:
        """Test key schedule initialization."""
        bf = _Blowfish(LEGACY_KEY)
        assert len(bf._P) == 18
        assert len(bf._S) == 4
        assert all(len(s) == 256 for s in bf._S)

    def test_encrypt_decrypt_single_block(self) -> None:
        """Test single block encryption/decryption."""
        bf = _Blowfish(LEGACY_KEY)
        data = b"12345678"
        encrypted = bf.encrypt(data)
        decrypted = bf.decrypt(encrypted)
        assert decrypted == b"12345678"

    def test_cbc_encrypt_decrypt(self) -> None:
        """Test CBC mode encryption/decryption."""
        bf = _Blowfish(LEGACY_KEY)

        # Test with multiple blocks
        data = b"This is a test message for CBC mode encryption."
        ciphertext = _cbc_encrypt(bf, data, LEGACY_IV)
        decrypted = _cbc_decrypt(bf, ciphertext, LEGACY_IV)
        assert decrypted == data


class TestDecryptLegacy:
    """Tests for decrypt_legacy function."""

    def test_decrypt_invalid_hex(self) -> None:
        """Test decryption of invalid hex returns None."""
        assert decrypt_legacy("not_hex") is None
        assert decrypt_legacy("") is None
        assert decrypt_legacy("zz") is None

    def test_decrypt_invalid_format(self) -> None:
        """Test decryption of invalid format."""
        assert decrypt_legacy("zzzzzzzz") is None  # Not valid hex
        assert decrypt_legacy("") is None

    def test_decrypt_empty_string(self) -> None:
        """Test decryption of empty string."""
        assert decrypt_legacy("") is None


class TestBlowfishCBC:
    """Tests for CBC mode operations."""

    def test_pkcs7_pad_unpad(self) -> None:
        """Test PKCS#7 padding and unpadding."""

        data = b"Hello"
        padded = _pkcs7_pad(data)
        assert len(padded) % 8 == 0
        unpadded = _pkcs7_unpad(padded)
        assert unpadded == data

        # Test exact block size
        data8 = b"12345678"
        padded = _pkcs7_pad(data8)
        assert len(padded) == 16
        unpadded = _pkcs7_unpad(padded)
        assert unpadded == data8

    def test_invalid_padding(self) -> None:
        """Test detection of invalid padding."""
        # Invalid padding: last byte says 3 but padding bytes don't match (0x03, 0x03, 0x02)
        with pytest.raises(ValueError):
            _pkcs7_unpad(b"hello\x03\x03\x02")

        # Invalid padding: last byte says 2 but padding bytes don't match (0x02, 0x00)
        with pytest.raises(ValueError):
            _pkcs7_unpad(b"hello\x02\x00")

        # Empty data
        with pytest.raises(ValueError):
            _pkcs7_unpad(b"")

        # Pad length > data length
        with pytest.raises(ValueError):
            _pkcs7_unpad(b"\x05")

        # Pad length 0
        with pytest.raises(ValueError):
            _pkcs7_unpad(b"hello\x00")


class TestIsLegacyEncrypted:
    """Tests for is_legacy_encrypted function."""

    def test_valid_hex_even_length(self) -> None:
        assert is_legacy_encrypted("00" * 8) is True
        assert is_legacy_encrypted("aabbccddeeff0011") is True
        assert is_legacy_encrypted("a" * 32) is True

    def test_invalid_length(self) -> None:
        assert is_legacy_encrypted("") is False
        assert is_legacy_encrypted("abc") is False  # Odd length
        assert is_legacy_encrypted("abcd") is False  # Too short

    def test_invalid_hex(self) -> None:
        assert is_legacy_encrypted("gggggggg") is False
        assert is_legacy_encrypted("zz" * 8) is False

    def test_non_string(self) -> None:
        assert is_legacy_encrypted(None) is False
        assert is_legacy_encrypted(123) is False
        assert is_legacy_encrypted(b"bytes") is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
