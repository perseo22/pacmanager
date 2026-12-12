"""Deterministic v5 document schema and serialization (plan §5.2/§5.6).

The domain model in :mod:`pac_manager.core.model` is the authoritative shape.
This module owns the surrounding document: the version marker, metadata,
top-level ordering, default settings, the ``x-`` extension namespace rule, and
a YAML serializer that is byte-for-byte stable across runs.

``canonicalize_document`` filters unknown keys, preserves ``x-`` extensions
only for the current schema version, applies defaults to the ``settings`` and
``meta`` blocks, and orders mappings deterministically. Unknown non-extension
keys become :class:`~pac_manager.core.errors.ValidationIssue` warnings with
``severity="warning"``; loading is not blocked by them.
"""

from __future__ import annotations

import copy
import types
from collections.abc import Mapping
from dataclasses import fields
from enum import Enum
from typing import Any, Union, get_args, get_origin, get_type_hints

import yaml

from pac_manager import __version__
from pac_manager.core.errors import ValidationError, ValidationIssue
from pac_manager.core.model import (
    Cluster,
    Connection,
    Group,
    Macro,
    Settings,
    Variable,
)

SCHEMA_VERSION = 5
"""Current on-disk document version (plan §5.2)."""

TOP_LEVEL_ORDER = (
    "version",
    "meta",
    "settings",
    "global_variables",
    "macros",
    "clusters",
    "connections",
)
"""Canonical section order; collections preserve their user-defined order."""

META_ORDER = ("app", "created", "modified", "generator")
"""Canonical ``meta:`` key order."""

ENTITY_KINDS = ("connection", "group")
"""Valid ``kind`` discriminators for entries in ``connections:``."""

TOP_LEVEL_KEYS = TOP_LEVEL_ORDER
META_KEYS = META_ORDER


def default_settings() -> Settings:
    """Return the §5.2 default ``settings:`` block."""
    return Settings()


def default_meta(
    *,
    created: str | None = None,
    modified: str | None = None,
    generator: str | None = None,
) -> dict[str, Any]:
    """Return deterministic metadata; callers fill timestamps when saving."""
    return {
        "app": "pac-manager",
        "created": created,
        "modified": modified,
        "generator": __version__ if generator is None else generator,
    }


def default_document() -> dict[str, Any]:
    """Return a complete, valid, empty v5 document with default settings."""
    return {
        "version": SCHEMA_VERSION,
        "meta": default_meta(),
        "settings": default_settings().to_dict(),
        "global_variables": [],
        "macros": [],
        "clusters": [],
        "connections": [],
    }


def _join(path: str, name: str) -> str:
    return f"{path}.{name}" if path else name


def _is_extension(key: Any) -> bool:
    return isinstance(key, str) and key.startswith("x-")


def _warn_unknown(path: str, key: Any, warnings: list[ValidationIssue]) -> None:
    warnings.append(
        ValidationIssue(
            _join(path, str(key)),
            "unknown-key",
            f"unknown key {key!r} dropped",
            "warning",
        )
    )


def _copy_plain(value: Any) -> Any:
    """Deep-copy arbitrary extension values, sorting mapping keys."""
    if isinstance(value, Mapping):
        return {key: _copy_plain(value[key]) for key in sorted(value, key=str)}
    if isinstance(value, list):
        return [_copy_plain(item) for item in value]
    return copy.deepcopy(value)


def _canonicalize_value(
    value: Any,
    hint: Any,
    path: str,
    warnings: list[ValidationIssue],
    preserve_extensions: bool,
) -> Any:
    """Order and filter one value according to its resolved type hint."""
    if value is None:
        return None

    origin = get_origin(hint)
    args = get_args(hint)

    if origin in (Union, types.UnionType):
        candidates = [item for item in args if item is not type(None)]
        if len(candidates) == 1:
            return _canonicalize_value(value, candidates[0], path, warnings, preserve_extensions)
        return _copy_plain(value)

    if origin is list:
        if not isinstance(value, list):
            raise ValidationError(path, "type", "expected a list")
        item_hint = args[0]
        return [
            _canonicalize_value(item, item_hint, f"{path}[{index}]", warnings, preserve_extensions)
            for index, item in enumerate(value)
        ]

    if origin is dict:
        if not isinstance(value, Mapping):
            raise ValidationError(path, "type", "expected a mapping")
        value_hint = args[1]
        return {
            key: _canonicalize_value(
                value[key], value_hint, f"{path}[{key!r}]", warnings, preserve_extensions
            )
            for key in sorted(value, key=str)
        }

    if isinstance(hint, type) and issubclass(hint, Enum):
        return value

    if isinstance(hint, type) and dataclass_like(hint):
        return _canonicalize_model(hint, value, path, warnings, preserve_extensions)

    return _copy_plain(value)


def dataclass_like(hint: Any) -> bool:
    """Return whether *hint* is a dataclass type (not an instance)."""
    return isinstance(hint, type) and hasattr(hint, "__dataclass_fields__")


def _canonicalize_model(
    cls: type,
    raw: Any,
    path: str,
    warnings: list[ValidationIssue],
    preserve_extensions: bool,
    *,
    extra_known: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Filter a mapping against *cls*'s fields and recurse into nested values."""
    if not isinstance(raw, Mapping):
        raise ValidationError(
            path or cls.__name__, "type", f"expected a mapping for {cls.__name__}"
        )

    hints = get_type_hints(cls)
    known = {item.name for item in fields(cls)} | set(extra_known)
    result: dict[str, Any] = {}

    for item in fields(cls):
        if item.name in raw:
            result[item.name] = _canonicalize_value(
                raw[item.name],
                hints[item.name],
                _join(path, item.name),
                warnings,
                preserve_extensions,
            )

    for key in sorted(raw, key=str):
        if key in known:
            continue
        if preserve_extensions and _is_extension(key):
            result[key] = _copy_plain(raw[key])
        else:
            _warn_unknown(path, key, warnings)

    return result


def _canonicalize_entity(
    raw: Any,
    path: str,
    warnings: list[ValidationIssue],
    preserve_extensions: bool,
) -> dict[str, Any]:
    """Canonicalize a ``connections:`` item using its ``kind`` discriminator."""
    if not isinstance(raw, Mapping):
        raise ValidationError(path or "connections", "type", "expected an entity mapping")

    kind = raw.get("kind", "connection")
    if kind == "group":
        cls: type = Group
    elif kind == "connection":
        cls = Connection
    else:
        warnings.append(
            ValidationIssue(
                _join(path, "kind"),
                "enum",
                f"unknown entity kind {kind!r}; treating it as a connection",
                "warning",
            )
        )
        kind = "connection"
        cls = Connection

    body = _canonicalize_model(
        cls,
        raw,
        path,
        warnings,
        preserve_extensions,
        extra_known=frozenset({"kind"}),
    )
    return {"kind": kind, **body}


def _canonicalize_plain_mapping(
    raw: Any,
    path: str,
    order: tuple[str, ...],
    warnings: list[ValidationIssue],
    preserve_extensions: bool,
) -> dict[str, Any]:
    """Canonicalize a mapping without a dataclass (used for ``meta``)."""
    if not isinstance(raw, Mapping):
        raise ValidationError(path or "document", "type", "expected a mapping")

    result: dict[str, Any] = {}
    for key in order:
        if key in raw:
            result[key] = _copy_plain(raw[key])

    for key in sorted(raw, key=str):
        if key in order:
            continue
        if preserve_extensions and _is_extension(key):
            result[key] = _copy_plain(raw[key])
        else:
            _warn_unknown(path, key, warnings)

    return result


def _merge_defaults(default: Any, value: Any) -> Any:
    """Fill missing settings/meta keys while preserving explicit values and x- keys."""
    if isinstance(default, Mapping) and isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, default_value in default.items():
            if key in value:
                result[key] = _merge_defaults(default_value, value[key])
            else:
                result[key] = _copy_plain(default_value)
        for key in value:
            if key not in default:
                result[key] = _copy_plain(value[key])
        return result
    return _copy_plain(value)


def canonicalize_document(
    raw: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """Return a canonical document plus warnings for dropped unknown keys.

    Missing sections are filled with defaults, ``settings``/``meta`` defaults
    are merged recursively, mappings are ordered deterministically, and
    ``x-`` keys survive only when the document version is current.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValidationError("document", "type", "document must be a mapping")

    version = raw.get("version", SCHEMA_VERSION)
    preserve_extensions = version == SCHEMA_VERSION
    warnings: list[ValidationIssue] = []

    meta_raw = raw.get("meta", default_meta())
    meta = _canonicalize_plain_mapping(meta_raw, "meta", META_ORDER, warnings, preserve_extensions)
    meta = _merge_defaults(default_meta(), meta)

    settings_raw = raw.get("settings", default_settings().to_dict())
    settings = _canonicalize_model(
        Settings, settings_raw, "settings", warnings, preserve_extensions
    )
    settings = _merge_defaults(default_settings().to_dict(), settings)

    global_variables = _canonicalize_value(
        raw.get("global_variables", []),
        list[Variable],
        "global_variables",
        warnings,
        preserve_extensions,
    )
    macros = _canonicalize_value(
        raw.get("macros", []), list[Macro], "macros", warnings, preserve_extensions
    )
    clusters = _canonicalize_value(
        raw.get("clusters", []), list[Cluster], "clusters", warnings, preserve_extensions
    )

    connections_raw = raw.get("connections", [])
    if not isinstance(connections_raw, list):
        raise ValidationError("connections", "type", "expected a list")
    connections = [
        _canonicalize_entity(item, f"connections[{index}]", warnings, preserve_extensions)
        for index, item in enumerate(connections_raw)
    ]

    document: dict[str, Any] = {
        "version": version,
        "meta": meta,
        "settings": settings,
        "global_variables": global_variables,
        "macros": macros,
        "clusters": clusters,
        "connections": connections,
    }

    for key in sorted(raw, key=str):
        if key in TOP_LEVEL_ORDER:
            continue
        if preserve_extensions and _is_extension(key):
            document[key] = _copy_plain(raw[key])
        else:
            _warn_unknown("", key, warnings)

    return document, warnings


def normalize_document(
    raw: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """Alias for :func:`canonicalize_document`."""
    return canonicalize_document(raw)


def _dump(document: Mapping[str, Any]) -> str:
    return yaml.safe_dump(
        document,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=4096,
    )


def serialize_document(
    raw: Mapping[str, Any] | None,
) -> tuple[str, list[ValidationIssue]]:
    """Serialize *raw* to stable YAML plus the warnings from normalization."""
    document, warnings = canonicalize_document(raw)
    return _dump(document), warnings


def dump_document(raw: Mapping[str, Any] | None) -> str:
    """Return stable YAML; use :func:`serialize_document` to keep warnings."""
    return serialize_document(raw)[0]


def load_document(text: str) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """Parse YAML with ``safe_load`` and return a canonical document + warnings."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValidationError("document", "yaml", f"invalid YAML: {exc}") from None
    return canonicalize_document(raw)


__all__ = [
    "ENTITY_KINDS",
    "META_KEYS",
    "META_ORDER",
    "SCHEMA_VERSION",
    "TOP_LEVEL_KEYS",
    "TOP_LEVEL_ORDER",
    "canonicalize_document",
    "dataclass_like",
    "default_document",
    "default_meta",
    "default_settings",
    "dump_document",
    "load_document",
    "normalize_document",
    "serialize_document",
]
