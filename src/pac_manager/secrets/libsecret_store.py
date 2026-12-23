"""Secret Service (freedesktop) backend for SecretStore, over raw D-Bus.

Historically this backend used the libsecret GObject-Introspection bindings
(``Secret.Service`` / ``Secret.Item``).  Those are unusable on some stacks:
PyGObject 3.58 mis-binds ``Secret.Service``/``Secret.Item`` as
``Gio.DBusProxy`` subclasses, so ``Secret.Service.new_sync()`` raises
``TypeError: DBusProxy constructor cannot be used to create instances of a
subclass Service``.  Rather than depend on those bindings, this implementation
talks to the freedesktop **Secret Service** (``org.freedesktop.secrets``)
directly over D-Bus via :class:`Gio.DBusProxy` — exactly the protocol libsecret
speaks, so it works with GNOME Keyring, KDE's kwallet (via its Secret Service
compatibility layer) and any other conformant provider.

A ``plain`` session is used: the keyring is already unlocked in the user's
login session, so secret values travel as plaintext bytes over the (local,
trusted) session bus — the same trade-off the other desktop keyring backends
make.

Item layout — keys are ``pac-manager/<entity_id>/<field>`` and map to a Secret
Service item whose lookup attributes are::

    {"application": "pac-manager", "entity_id": <id>, "field": <field>}

The item's secret is a ``Secret`` struct ``(session, parameters, value,
content_type)``; with a plain session ``value`` is the UTF-8 bytes.
"""

from __future__ import annotations

import logging
from typing import Any

from gi.repository import Gio, GLib

from pac_manager.core.errors import SecretError

log = logging.getLogger(__name__)

SERVICE_NAME = "org.freedesktop.secrets"
SERVICE_PATH = "/org/freedesktop/secrets"
SERVICE_IFACE = "org.freedesktop.Secret.Service"
COLLECTION_IFACE = "org.freedesktop.Secret.Collection"
ITEM_IFACE = "org.freedesktop.Secret.Item"
PROPERTIES_IFACE = "org.freedesktop.DBus.Properties"

APPLICATION = "pac-manager"
DEFAULT_ALIAS = "default"
COLLECTION_LABEL = "PAC Manager"
CONTENT_TYPE = "text/plain; charset=utf8"

# D-Bus calls to a local keyring are fast; a generous timeout keeps a wedged
# provider from hanging the UI forever without being so short it trips on a
# slow first activation.
_CALL_TIMEOUT_MS = 15_000


def _as_path(value: Any) -> str:
    """Normalise a D-Bus object-path output (str or GLib.Variant) to ``str``."""
    if isinstance(value, str):
        return value
    if hasattr(value, "unpack"):
        inner = value.unpack()
        return inner if isinstance(inner, str) else _as_path(inner)
    return str(value)


class LibSecretStore:
    """Secret Service backend implementing the :class SecretStore protocol.

    The D-Bus proxies and the plain session are created lazily and cached, so
    ``available()`` is cheap enough to call during backend auto-detection and
    the first real operation pays the connection cost once.
    """

    name = "libsecret"

    def __init__(self) -> None:
        self._service: Gio.DBusProxy | None = None
        self._session: str | None = None
        self._collection: str | None = None

    # -- connection / availability ----------------------------------------

    def _proxy(self, path: str, interface: str) -> Gio.DBusProxy:
        return Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION,
            Gio.DBusProxyFlags.NONE,
            None,
            SERVICE_NAME,
            path,
            interface,
            None,
        )

    def _service_proxy(self) -> Gio.DBusProxy:
        if self._service is None:
            try:
                self._service = self._proxy(SERVICE_PATH, SERVICE_IFACE)
            except Exception as e:  # pragma: no cover - depends on the system bus
                raise SecretError(f"no Secret Service available: {e}", code="no_service") from e
        return self._service

    def _call(self, proxy: Gio.DBusProxy, method: str, params: Any) -> Any:
        try:
            return proxy.call_sync(method, params, Gio.DBusCallFlags.NONE, _CALL_TIMEOUT_MS, None)
        except GLib.Error as e:
            raise self._to_secret_error(e) from e

    def _to_secret_error(self, error: GLib.Error) -> SecretError:
        text = error.message or str(error)
        lowered = text.lower()
        if "locked" in lowered:
            return SecretError(
                "the keyring is locked; unlock it (e.g. with KDE Wallet / "
                "GNOME Keyring) and try again",
                code="locked",
            )
        if "no such" in lowered or "not found" in lowered:
            return SecretError(text, code="not_found")
        return SecretError(f"Secret Service error: {text}", code="backend_error")

    def available(self) -> bool:
        """True when a Secret Service provider answers on the session bus."""
        try:
            service = self._service_proxy()
            # A Ping round-trip is enough to confirm a provider is present.
            service.call_sync(
                "org.freedesktop.DBus.Peer.Ping",
                None,
                Gio.DBusCallFlags.NONE,
                _CALL_TIMEOUT_MS,
                None,
            )
            return True
        except Exception:
            return False

    # -- session / collection ---------------------------------------------

    def _session_path(self) -> str:
        if self._session is None:
            result = self._call(
                self._service_proxy(),
                "OpenSession",
                GLib.Variant("(sv)", ("plain", GLib.Variant("ay", []))),
            )
            # (output variant, session object path)
            session = _as_path(result.unpack()[1])
            # A plain session may legitimately return "/" (no server-side state);
            # "/" is then used verbatim for GetSecrets/CreateItem.
            self._session = session
        return self._session

    def _collection_path(self) -> str:
        if self._collection is None:
            service = self._service_proxy()
            collection = _as_path(
                self._call(service, "ReadAlias", GLib.Variant("(s)", (DEFAULT_ALIAS,))).unpack()[0]
            )
            if not collection or collection == "/":
                props = {
                    "org.freedesktop.Secret.Collection.Label": GLib.Variant("s", COLLECTION_LABEL)
                }
                result = self._call(
                    service,
                    "CreateCollection",
                    GLib.Variant("(a{sv}s)", (props, DEFAULT_ALIAS)),
                )
                collection = _as_path(result.unpack()[0])
                if not collection or collection == "/":
                    raise SecretError(
                        "the Secret Service requires confirmation to create a "
                        "collection; unlock the keyring and retry",
                        code="prompt_required",
                    )
            self._collection = collection
        return self._collection

    # -- key <-> attributes ------------------------------------------------

    @staticmethod
    def _attrs_for_key(key: str) -> dict[str, str]:
        parts = key.split("/", 2)
        if len(parts) != 3 or parts[0] != APPLICATION:
            raise SecretError(f"Invalid key format: {key}", code="invalid_key")
        return {"application": APPLICATION, "entity_id": parts[1], "field": parts[2]}

    @staticmethod
    def _key_for_attrs(attrs: dict[str, str]) -> str | None:
        if attrs.get("application") != APPLICATION:
            return None
        entity_id = attrs.get("entity_id")
        field = attrs.get("field")
        if not entity_id or not field:
            return None
        return f"{APPLICATION}/{entity_id}/{field}"

    # -- SecretStore protocol ---------------------------------------------

    def _find_items(self, attrs: dict[str, str]) -> tuple[list[str], list[str]]:
        result = self._call(
            self._service_proxy(),
            "SearchItems",
            GLib.Variant("(a{ss})", (attrs,)),
        )
        unlocked, locked = result.unpack()
        return [str(p) for p in unlocked], [str(p) for p in locked]

    def _unlock(self, items: list[str]) -> None:
        if not items:
            return
        result = self._call(self._service_proxy(), "Unlock", GLib.Variant("(ao)", (items,)))
        _unlocked, prompt = result.unpack()
        prompt_path = _as_path(prompt)
        if prompt_path and prompt_path != "/":
            raise SecretError(
                "the keyring is locked and needs interactive unlock; unlock it and try again",
                code="locked",
            )

    def get(self, key: str) -> str | None:
        attrs = self._attrs_for_key(key)
        unlocked, locked = self._find_items(attrs)
        items = unlocked or locked
        if not items:
            return None
        if locked and not unlocked:
            self._unlock(locked)
        item = items[0]
        result = self._call(
            self._service_proxy(),
            "GetSecrets",
            GLib.Variant("(aoo)", ([item], self._session_path())),
        )
        secrets = result.unpack()[0]
        entry = secrets.get(item)
        if entry is None:
            return None
        # Secret struct: (session, parameters, value, content_type). GDBus
        # unpacks the ``ay`` value as a list of ints, not ``bytes``.
        value = entry[2]
        if isinstance(value, str):
            return value
        try:
            return bytes(value).decode("utf-8", errors="replace")
        except Exception:
            return str(value)

    def set(self, key: str, value: str) -> None:
        attrs = self._attrs_for_key(key)
        collection = self._proxy(self._collection_path(), COLLECTION_IFACE)
        label = f"{attrs['entity_id']} {attrs['field']}"
        props = {
            "org.freedesktop.Secret.Item.Label": GLib.Variant("s", label),
            "org.freedesktop.Secret.Item.Attributes": GLib.Variant("a{ss}", attrs),
        }
        secret = (self._session_path(), b"", value.encode("utf-8"), CONTENT_TYPE)
        result = self._call(
            collection,
            "CreateItem",
            GLib.Variant("(a{sv}(oayays)b)", (props, secret, True)),
        )
        item, _prompt = result.unpack()
        item_path = _as_path(item)
        if not item_path or item_path == "/":
            raise SecretError(
                "the keyring requires confirmation to store this secret; unlock it and try again",
                code="prompt_required",
            )

    def delete(self, key: str) -> bool:
        attrs = self._attrs_for_key(key)
        unlocked, locked = self._find_items(attrs)
        items = unlocked or locked
        if not items:
            return False
        if locked and not unlocked:
            self._unlock(locked)
        self._call(self._proxy(items[0], ITEM_IFACE), "Delete", None)
        return True

    def list(self, prefix: str) -> list[str]:
        """List PAC Manager keys under *prefix*.

        The Secret Service matches attributes exactly (no prefix search), so
        this finds every item tagged ``application=pac-manager`` and filters the
        reconstructed keys by prefix. Attributes are not secret, so this does
        not unlock anything.
        """
        try:
            unlocked, locked = self._find_items({"application": APPLICATION})
        except SecretError:
            return []
        keys: list[str] = []
        for item in unlocked + locked:
            try:
                result = self._call(
                    self._proxy(item, ITEM_IFACE),
                    f"{PROPERTIES_IFACE}.Get",
                    GLib.Variant("(ss)", (ITEM_IFACE, "Attributes")),
                )
                attrs_variant = result.unpack()[0]
                inner = (
                    attrs_variant.unpack() if hasattr(attrs_variant, "unpack") else attrs_variant
                )
                attrs = dict(inner)
            except Exception:
                continue
            key = self._key_for_attrs(attrs)
            if key is not None and key.startswith(prefix):
                keys.append(key)
        return keys


__all__ = ["LibSecretStore"]
