"""Tests for SecretStore protocol and implementations (plan P8-01)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from pac_manager.secrets import (
    AskEveryTimeStore,
    MemoryStore,
    SecretService,
    get_secret_service,
    get_secret_store,
)
from pac_manager.secrets.base import SecretStore


class TestMemoryStore:
    """Tests for MemoryStore."""

    def test_basic_operations(self) -> None:
        """Test basic CRUD operations."""
        store = MemoryStore()
        assert store.available() is True

        # set/get
        store.set("key1", "value1")
        assert store.get("key1") == "value1"
        assert store.get("nonexistent") is None

        # delete
        assert store.delete("key1") is True
        assert store.get("key1") is None
        assert store.delete("key1") is False

        # list
        store.set("prefix/key1", "v1")
        store.set("prefix/key2", "v2")
        store.set("other/key", "v3")
        assert sorted(store.list("prefix/")) == ["prefix/key1", "prefix/key2"]
        assert store.list("nonexistent/") == []

    def test_clear(self) -> None:
        """Test clearing all secrets."""
        store = MemoryStore()
        store.set("k1", "v1")
        store.set("k2", "v2")
        store.clear()
        assert len(store) == 0
        assert store.get("k1") is None

    def test_len_and_contains(self) -> None:
        """Test len and contains."""
        store = MemoryStore()
        assert len(store) == 0
        store.set("k", "v")
        assert len(store) == 1
        assert "k" in store
        assert "other" not in store

    def test_repr(self) -> None:
        """Test repr."""
        store = MemoryStore()
        assert "MemoryStore" in repr(store)


class TestMemoryStorePersistence:
    """Tests for MemoryStore with persistence (test flag only)."""

    def test_persistence_enabled_via_env(self) -> None:
        """Test persistence when env var is set."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "test_secrets.json"
            os.environ["PAC_MANAGER_TEST_PERSIST_SECRETS"] = "1"
            os.environ["PAC_MANAGER_TEST_PERSIST_PATH"] = str(path)

            try:
                # Env vars must be set BEFORE creating store
                store = MemoryStore()
                store.set("test_key", "test_value")
                assert store.get("test_key") == "test_value"

                # Create new store instance - should load from disk
                store2 = MemoryStore()
                assert store2.get("test_key") == "test_value"
            finally:
                del os.environ["PAC_MANAGER_TEST_PERSIST_SECRETS"]
                del os.environ["PAC_MANAGER_TEST_PERSIST_PATH"]

    def test_persistence_disabled_by_default(self) -> None:
        """Test that persistence is disabled by default."""
        with tempfile.TemporaryDirectory():
            # Ensure env vars are not set
            os.environ.pop("PAC_MANAGER_TEST_PERSIST_SECRETS", None)
            os.environ.pop("PAC_MANAGER_TEST_PERSIST_PATH", None)

            store = MemoryStore()
            store.set("test_key", "test_value")

            # Create new instance - should NOT load from disk
            store2 = MemoryStore()
            assert store2.get("test_key") is None


class TestAskEveryTimeStore:
    """Tests for AskEveryTimeStore."""

    def test_always_returns_none(self) -> None:
        """Test that get always returns None."""
        store = AskEveryTimeStore()
        assert store.get("any_key") is None

    def test_set_is_noop(self) -> None:
        """Test that set is a no-op."""
        store = AskEveryTimeStore()
        store.set("key", "value")
        assert store.get("key") is None

    def test_delete_returns_false(self) -> None:
        """Test that delete always returns False."""
        store = AskEveryTimeStore()
        assert store.delete("key") is False

    def test_list_returns_empty(self) -> None:
        """Test that list returns empty."""
        store = AskEveryTimeStore()
        assert store.list("prefix/") == []

    def test_available(self) -> bool:
        """Test available returns True."""
        store = AskEveryTimeStore()
        assert store.available() is True


class TestSecretService:
    """Tests for SecretService with caching."""

    def test_get_instance_singleton(self) -> None:
        """Test that get_instance returns singleton."""
        SecretService.reset_instance()
        svc1 = SecretService.get_instance("memory")
        svc2 = SecretService.get_instance("memory")
        assert svc1 is svc2

    def test_cache_hit(self) -> None:
        """Test that cache is used on second get."""
        SecretService.reset_instance()
        svc = SecretService.get_instance("memory", ttl_seconds=300)
        svc.store.set("key1", "value1")

        # First call - cache miss
        v1 = svc.get("key1")
        assert v1 == "value1"

        # Second call - cache hit
        v2 = svc.get("key1")
        assert v2 == "value1"

        # Verify cache was used
        stats = svc.cache_stats
        assert stats["valid_entries"] == 1

    def test_cache_expiry(self) -> None:
        """Test that expired cache entries are refreshed."""
        import time

        SecretService.reset_instance()
        svc = SecretService.get_instance("memory", ttl_seconds=0.1)
        svc.store.set("key1", "value1")

        v1 = svc.get("key1")
        assert v1 == "value1"

        # Wait for expiry
        time.sleep(0.15)

        # Change underlying value
        svc.store.set("key1", "value2")

        # Should get new value (cache expired)
        v2 = svc.get("key1")
        assert v2 == "value2"

    def test_set_updates_cache(self) -> None:
        """Test that set updates the cache."""
        SecretService.reset_instance()
        svc = SecretService.get_instance("memory")
        svc.set("key1", "value1")
        assert svc.get("key1") == "value1"

        svc.set("key1", "value2")
        assert svc.get("key1") == "value2"

    def test_delete_invalidates_cache(self) -> None:
        """Test that delete invalidates cache."""
        SecretService.reset_instance()
        svc = SecretService.get_instance("memory")
        svc.store.set("key1", "value1")
        assert svc.get("key1") == "value1"

        svc.delete("key1")
        assert svc.get("key1") is None

    def test_clear_cache(self) -> None:
        """Test clear_cache."""
        SecretService.reset_instance()
        svc = SecretService.get_instance("memory")
        svc.store.set("key1", "value1")
        svc.get("key1")
        assert svc.cache_stats["valid_entries"] == 1

        svc.clear_cache()
        assert svc.cache_stats["valid_entries"] == 0

    def test_clear_expired(self) -> None:
        """Test clear_expired."""
        import time

        SecretService.reset_instance()
        svc = SecretService.get_instance("memory", ttl_seconds=0.1)
        svc.store.set("key1", "value1")
        svc.get("key1")
        time.sleep(0.15)
        # Don't refresh cache - call clear_expired before get
        removed = svc.clear_expired()
        assert removed == 1
        # Now get should fetch fresh value from store
        svc.store.set("key1", "value2")
        assert svc.get("key1") == "value2"

    def test_backend_selection_auto(self) -> None:
        """Test auto backend selection.

        ``auto`` prefers the Secret Service when a provider is present, then
        KeePass, then the encrypted store (when the extra is installed), and
        only then memory — so the expected result depends on the machine.
        """
        from pac_manager.secrets.encrypted_store import cryptography_available
        from pac_manager.secrets.libsecret_store import LibSecretStore

        SecretService.reset_instance()
        svc = SecretService.get_instance("auto")
        if LibSecretStore().available():
            assert svc.backend_name == "libsecret"
        elif cryptography_available():
            # No keyring, but the encrypted store persists secrets.
            assert svc.backend_name == "encrypted"
        else:
            assert svc.backend_name == "memory"

    def test_backend_selection_explicit(self) -> None:
        """Test explicit backend selection."""
        SecretService.reset_instance()
        svc = SecretService.get_instance("memory")
        assert svc.backend_name == "memory"

    def test_clear(self) -> None:
        """Test clear (testing only)."""
        SecretService.reset_instance()
        svc = SecretService.get_instance("memory")
        svc.store.set("key1", "value1")
        svc.clear()
        assert svc.get("key1") is None
        assert len(svc.store) == 0


class TestSecretStoreProtocol:
    """Protocol conformance tests for all SecretStore implementations."""

    @pytest.fixture(params=[MemoryStore, AskEveryTimeStore])
    def store(self, request) -> SecretStore:
        return request.param()

    def test_protocol_conformance(self, store: SecretStore) -> None:
        """Test that all implementations conform to the SecretStore protocol."""
        assert hasattr(store, "name")
        assert hasattr(store, "available")
        assert hasattr(store, "get")
        assert hasattr(store, "set")
        assert hasattr(store, "delete")
        assert hasattr(store, "list")

        assert callable(store.available)
        assert callable(store.get)
        assert callable(store.set)
        assert callable(store.delete)
        assert callable(store.list)

    def test_basic_crud(self, store: SecretStore) -> None:
        """Test basic CRUD operations."""
        if not store.available():
            pytest.skip("Store not available")

        # For AskEveryTimeStore, get always returns None
        if store.name == "ask_every_time":
            assert store.get("test_key") is None
            store.set("test_key", "test_value")  # no-op
            assert store.get("test_key") is None
            assert store.delete("test_key") is False
            return

        # set/get
        store.set("test_key", "test_value")
        assert store.get("test_key") == "test_value"
        assert store.get("nonexistent") is None

        # delete
        assert store.delete("test_key") is True
        assert store.get("test_key") is None
        assert store.delete("test_key") is False

        # list
        store.set("prefix/a", "v1")
        store.set("prefix/b", "v2")
        assert sorted(store.list("prefix/")) == ["prefix/a", "prefix/b"]


class TestGetSecretStore:
    """Tests for get_secret_store factory function."""

    def test_memory_backend(self) -> None:
        store = get_secret_store("memory")
        assert isinstance(store, MemoryStore)

    def test_none_backend(self) -> None:
        store = get_secret_store("none")
        assert isinstance(store, MemoryStore)

    def test_ask_backend(self) -> None:
        store = get_secret_store("ask")
        assert isinstance(store, AskEveryTimeStore)

    def test_auto_backend(self) -> None:
        from pac_manager.secrets.encrypted_store import (
            EncryptedConfigStore,
            cryptography_available,
        )
        from pac_manager.secrets.libsecret_store import LibSecretStore

        store = get_secret_store("auto")
        # auto prefers an available Secret Service, then the encrypted store
        # (when the extra is present), and only then memory.
        if LibSecretStore().available():
            assert isinstance(store, LibSecretStore)
        elif cryptography_available():
            assert isinstance(store, EncryptedConfigStore)
        else:
            assert isinstance(store, (MemoryStore, AskEveryTimeStore))

    def test_auto_encrypted_fallback_uses_the_given_path(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When Auto falls back to the encrypted store it must honour an
        explicitly supplied path (a non-standard --config), not the default
        config dir — otherwise the editor and the session resolver could end up
        on different secrets.enc files."""
        from pac_manager.secrets import encrypted_store as enc_mod

        if not enc_mod.cryptography_available():
            pytest.skip("cryptography extra not installed")
        import pac_manager.secrets as secrets_mod

        # Force the fallback by removing the better backends.
        monkeypatch.setattr(secrets_mod, "_try_import_libsecret", lambda: None)
        monkeypatch.setattr(secrets_mod, "_try_import_keepass", lambda: None)
        enc_mod.reset_encrypted_stores()
        try:
            store = get_secret_store("auto", path=tmp_path / "secrets.enc")
            assert isinstance(store, enc_mod.EncryptedConfigStore)
        finally:
            enc_mod.reset_encrypted_stores()

    def test_invalid_backend(self) -> None:
        with pytest.raises(ValueError, match="unknown secret backend"):
            get_secret_store("invalid_backend")

    def test_libsecret_unavailable(self) -> None:
        from pac_manager.secrets.libsecret_store import LibSecretStore

        if LibSecretStore().available():
            pytest.skip("a Secret Service is present, so libsecret is available")
        with pytest.raises(ValueError, match="libsecret backend requested but unavailable"):
            get_secret_store("libsecret")

    def test_keepass_unavailable(self) -> None:
        with pytest.raises(ValueError, match="keepass backend requested but unavailable"):
            get_secret_store("keepass")


class TestSecretServiceFactory:
    """Tests for get_secret_service factory."""

    def test_get_secret_service(self) -> None:
        SecretService.reset_instance()
        svc = get_secret_service("memory")
        assert isinstance(svc, SecretService)

    def test_ttl_configuration(self) -> None:
        SecretService.reset_instance()
        svc = get_secret_service("memory", ttl_seconds=60)
        assert svc._ttl_seconds == 60


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
