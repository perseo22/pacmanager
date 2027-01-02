"""Typed, validated domain entities (plan §5).

Every entity is a plain dataclass so it can be created, compared, copied and
serialized without GTK. Validation happens in ``__post_init__`` and raises
:class:`~pac_manager.core.errors.ValidationError` with a field path; the
constructors also accept the string values used in YAML, coercing them to the
enums defined here.

``to_dict``/``from_dict`` are intentionally schema-version agnostic. The
deterministic v5 document, defaults and migration rules live in
``core.schema`` (P1-02); this module owns the shape and the invariants.
"""

from __future__ import annotations

import re
import types
import uuid
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from enum import Enum, StrEnum
from functools import cache
from typing import Any, TypeAlias, Union, get_args, get_origin, get_type_hints

from pac_manager.core.errors import ValidationError

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class ConnectionType(StrEnum):
    """Connection kinds supported by the 5.0.0 UI and argv builders."""

    SSH = "ssh"
    LOCAL = "local"
    RDP = "rdp"
    VNC = "vnc"
    TELNET = "telnet"
    MOSH = "mosh"
    COMMAND = "command"


class AuthMethod(StrEnum):
    """How a connection obtains its credential."""

    PASSWORD = "password"
    KEY = "key"
    AGENT = "agent"
    ASK = "ask"
    KEEPASS = "keepass"


class ProxyType(StrEnum):
    """Proxy strategy (plan §4.5 / P4 proxy task)."""

    NONE = "none"
    JUMP = "jump"
    COMMAND = "command"


class ForwardKind(StrEnum):
    """Kind of SSH port forward attached to a connection (P4-11)."""

    #: ``-L`` — reach a service on the *remote* side from here.
    LOCAL = "local"
    #: ``-R`` — expose a service on *this* machine to the remote side.
    REMOTE = "remote"
    #: ``-D`` — a SOCKS proxy through the connection.
    DYNAMIC = "dynamic"


class OpenIn(StrEnum):
    """Where a VTE-backed session opens."""

    TAB = "tab"
    WINDOW = "window"


class CursorShape(StrEnum):
    """VTE cursor styles."""

    BLOCK = "block"
    IBEAM = "ibeam"
    UNDERLINE = "underline"


class BellMode(StrEnum):
    """Terminal bell behaviour."""

    VISUAL = "visual"
    SYSTEM = "system"
    NONE = "none"


class DoubleClickAction(StrEnum):
    """Tree double-click behaviour."""

    CONNECT = "connect"
    EDIT = "edit"


class SidebarPosition(StrEnum):
    """Which side of the main window hosts the connections sidebar."""

    LEFT = "left"
    RIGHT = "right"


class SecretBackend(StrEnum):
    """Secret-store selection (plan §6)."""

    AUTO = "auto"
    LIBSECRET = "libsecret"
    KEEPASS = "keepass"
    ENCRYPTED = "encrypted"
    NONE = "none"


class TimeoutAction(StrEnum):
    """Expect-rule action when its timeout expires (plan §9.4)."""

    IGNORE = "ignore"
    DISCONNECT = "disconnect"
    NOTIFY = "notify"


class MacroScope(StrEnum):
    """Where a macro is available (plan §9.6)."""

    GLOBAL = "global"
    CONNECTION = "connection"
    CLUSTER = "cluster"


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------


class _Model:
    """Mixin providing dict serialization and construction for entities."""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON/YAML-compatible mapping (enums become strings)."""
        encoded = _encode(self)
        assert isinstance(encoded, dict)
        return encoded

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> _Model:
        """Build an instance from a mapping, validating every field."""
        result: _Model = _from_mapping(cls, data, "")
        return result


def _encode(value: Any) -> Any:
    """Recursively convert dataclasses and enums into plain Python values."""
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _encode(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, dict):
        return {key: _encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    return value


@cache
def _type_hints(cls: type) -> dict[str, Any]:
    """Resolve postponed annotations once per dataclass."""
    return get_type_hints(cls)


def _join(path: str, name: str) -> str:
    """Append a field name to a dotted path."""
    return f"{path}.{name}" if path else name


def _allows_none(hint: Any) -> bool:
    """Return whether *hint* is an optional union."""
    origin = get_origin(hint)
    return origin in (Union, types.UnionType) and type(None) in get_args(hint)


def _decode(value: Any, hint: Any, path: str) -> Any:
    """Convert one raw value into the type described by *hint*."""
    if value is None:
        if _allows_none(hint):
            return None
        raise ValidationError(path, "type", f"expected {hint}, got null")

    origin = get_origin(hint)
    args = get_args(hint)

    if origin in (Union, types.UnionType):
        candidates = [item for item in args if item is not type(None)]
        if len(candidates) == 1:
            return _decode(value, candidates[0], path)
        return value

    if origin is list:
        if not isinstance(value, list):
            raise ValidationError(path, "type", "expected a list")
        item_hint = args[0]
        return [_decode(item, item_hint, f"{path}[{index}]") for index, item in enumerate(value)]

    if origin is dict:
        if not isinstance(value, dict):
            raise ValidationError(path, "type", "expected a mapping")
        value_hint = args[1]
        return {key: _decode(item, value_hint, f"{path}[{key!r}]") for key, item in value.items()}

    if isinstance(hint, type) and issubclass(hint, Enum):
        try:
            return hint(value)
        except ValueError:
            allowed = ", ".join(repr(item.value) for item in hint)
            raise ValidationError(
                path, "enum", f"expected one of {allowed}, got {value!r}"
            ) from None

    if isinstance(hint, type) and is_dataclass(hint):
        if not isinstance(value, dict):
            raise ValidationError(path, "type", f"expected a mapping for {hint.__name__}")
        return _from_mapping(hint, value, path)

    return value


def _from_mapping(cls: type, data: dict[str, Any], path: str) -> Any:
    """Instantiate *cls* from *data*, prefixing nested error paths."""
    if not isinstance(data, dict):
        raise ValidationError(
            path or cls.__name__, "type", f"expected a mapping for {cls.__name__}"
        )

    hints = _type_hints(cls)
    kwargs: dict[str, Any] = {}
    for item in fields(cls):
        if item.name in data:
            kwargs[item.name] = _decode(data[item.name], hints[item.name], _join(path, item.name))
        elif item.default is MISSING and item.default_factory is MISSING:
            raise ValidationError(_join(path, item.name), "required", f"{item.name} is required")

    try:
        return cls(**kwargs)
    except ValidationError as exc:
        if path:
            raise ValidationError(_join(path, exc.path), exc.code, exc.message) from None
        raise


def _check_kind(data: Any, expected: str) -> None:
    """Reject a mapping whose ``kind`` contradicts the target dataclass."""
    if not isinstance(data, dict):
        return
    kind = data.get("kind")
    if kind is not None and kind != expected:
        raise ValidationError("kind", "enum", f"expected kind {expected!r}, got {kind!r}")


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

_UUID4_HEX_RE = re.compile(r"^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$")
_MAC_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


def _require_text(value: Any, path: str, *, allow_empty: bool = False) -> None:
    """Require a string; names/commands must also be non-blank."""
    if not isinstance(value, str):
        raise ValidationError(path, "type", "must be a string")
    if not allow_empty and not value.strip():
        raise ValidationError(path, "required", "must not be empty")


def _optional_text(value: Any, path: str) -> None:
    """Allow ``None`` or require a string."""
    if value is None:
        return
    if not isinstance(value, str):
        raise ValidationError(path, "type", "must be a string or null")


def _int_in_range(
    value: Any,
    path: str,
    minimum: int,
    maximum: int | None = None,
) -> None:
    """Require an integer within an inclusive range (bools are rejected)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(path, "type", "must be an integer")
    if value < minimum:
        raise ValidationError(path, "range", f"must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(path, "range", f"must be <= {maximum}")


def _optional_int(
    value: Any,
    path: str,
    minimum: int,
    maximum: int | None = None,
) -> None:
    """Allow ``None`` or validate an integer range."""
    if value is None:
        return
    _int_in_range(value, path, minimum, maximum)


def _number_in_range(
    value: Any,
    path: str,
    minimum: float,
    maximum: float | None = None,
) -> None:
    """Require an int/float (bools rejected) within an inclusive range.

    Used for the fractional-second timeout settings; a YAML ``3`` and ``3.0``
    both validate, so an integer in the file is accepted where a float is
    expected.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(path, "type", "must be a number")
    if value < minimum:
        raise ValidationError(path, "range", f"must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValidationError(path, "range", f"must be <= {maximum}")


def _uuid4_hex(value: Any, path: str, *, optional: bool = False) -> None:
    """Require a canonical lowercase UUID4 hex string."""
    if value is None:
        if optional:
            return
        raise ValidationError(path, "required", "must be a UUID4 hex string")
    if not isinstance(value, str) or not _UUID4_HEX_RE.fullmatch(value):
        raise ValidationError(path, "uuid", "must be a lowercase UUID4 hex string")


def _enum_value(value: Any, enum_type: type[Enum], path: str) -> Any:
    """Coerce a YAML string to *enum_type* or raise a path-aware error."""
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(value)
    except ValueError:
        allowed = ", ".join(repr(item.value) for item in enum_type)
        raise ValidationError(path, "enum", f"expected one of {allowed}, got {value!r}") from None


def _regex(value: str, path: str) -> None:
    """Require a valid, non-empty regular expression."""
    _require_text(value, path)
    try:
        re.compile(value)
    except re.error as exc:
        raise ValidationError(path, "regex", f"invalid regular expression: {exc}") from None


def _mac_address(value: Any, path: str) -> None:
    """Allow ``None`` or a colon/hyphen/dot separated MAC address."""
    if value is None:
        return
    if not isinstance(value, str):
        raise ValidationError(path, "type", "must be a MAC address string or null")
    normalized = value.replace(":", "").replace("-", "").replace(".", "")
    if not _MAC_RE.fullmatch(normalized):
        raise ValidationError(
            path, "format", "must be aa:bb:cc:dd:ee:ff, aa-bb-..., or aabb.ccdd.eeff"
        )


def _text_list(values: Any, path: str, *, uuid_items: bool = False) -> None:
    """Require a list of strings, optionally validating UUID members."""
    if not isinstance(values, list):
        raise ValidationError(path, "type", "must be a list")
    for index, item in enumerate(values):
        item_path = f"{path}[{index}]"
        if uuid_items:
            _uuid4_hex(item, item_path)
        elif not isinstance(item, str):
            raise ValidationError(item_path, "type", "must be a string")


def _int_list(values: Any, path: str) -> None:
    """Require a list of plain integers."""
    if not isinstance(values, list):
        raise ValidationError(path, "type", "must be a list")
    for index, item in enumerate(values):
        _int_in_range(item, f"{path}[{index}]", -(2**31))


def _string_map(values: Any, path: str) -> None:
    """Require a mapping with string keys and string values."""
    if not isinstance(values, dict):
        raise ValidationError(path, "type", "must be a mapping")
    for key, item in values.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise ValidationError(path, "type", "keys and values must be strings")


def _model_list(values: Any, model_type: type, path: str) -> None:
    """Require a list whose members are instances of *model_type*."""
    if not isinstance(values, list):
        raise ValidationError(path, "type", "must be a list")
    for index, item in enumerate(values):
        if not isinstance(item, model_type):
            raise ValidationError(f"{path}[{index}]", "type", f"must be a {model_type.__name__}")


# ---------------------------------------------------------------------------
# Settings entities (plan §5.2)
# ---------------------------------------------------------------------------


@dataclass
class TerminalSettings(_Model):
    """Global terminal appearance and interaction defaults."""

    # Default lowered from "Monospace 11" at the user's request ("reduce the
    # default font size 1 or 2 points"). Existing configs that explicitly
    # stored a font keep theirs.
    font: str = "Monospace 10"
    scrollback: int = 10000
    cursor_shape: CursorShape = CursorShape.BLOCK
    cursor_blink: bool = True
    bell: BellMode = BellMode.VISUAL
    theme: str = "System"
    palette: dict[str, str] | None = None
    copy_on_select: bool = False
    middle_click_paste: bool = True
    word_chars: str = "-A-Za-z0-9,./?%&#:_"
    # Opacity/transparency (0.0 = fully transparent, 1.0 = opaque). None = use
    # theme default (which for VTE is 1.0). Only applied when a theme doesn't
    # explicitly set background with alpha.
    opacity: float | None = None

    def __post_init__(self) -> None:
        _require_text(self.font, "font")
        _int_in_range(self.scrollback, "scrollback", 0)
        self.cursor_shape = _enum_value(self.cursor_shape, CursorShape, "cursor_shape")
        self.bell = _enum_value(self.bell, BellMode, "bell")
        _require_text(self.theme, "theme")
        if self.palette is not None:
            _string_map(self.palette, "palette")
        _require_text(self.word_chars, "word_chars", allow_empty=True)
        if self.opacity is not None:
            _number_in_range(self.opacity, "opacity", 0.0, 1.0)


@dataclass
class BehaviorSettings(_Model):
    """Global application behaviour defaults."""

    close_tab_on_exit: bool = True
    confirm_close_multiple_tabs: bool = True
    restore_last_session: bool = False
    double_click_action: DoubleClickAction = DoubleClickAction.CONNECT
    show_hidden_files: bool = False
    allow_local_commands: bool = True
    # SSH connect timeout (seconds). This field already existed with a
    # Preferences row but was never consumed — ``build_ssh`` hard-coded
    # ``ConnectTimeout=10``. It is now wired; the default is lowered 40 -> 10 to
    # match the long-standing *effective* value, so wiring it does not silently
    # slow dead-host detection. Configs that stored an explicit value keep it.
    connect_timeout: int = 10
    max_sessions: int = 200
    # P2-13: whether a tab moved or exploded into another window may keep its
    # live session running after the window it came from is closed. Off by
    # default: closing the main window (or any window that spawned exploded
    # windows) then ends every session in the application, so nothing lingers
    # unnoticed. Additive with a default — old configs simply get ``False``.
    sessions_outlive_window: bool = False
    # --- Connection detection, timeouts & lifecycle (2026-12-26) -----------
    # Previously hard-coded constants, now surfaced in Preferences. Defaults
    # preserve the historical effective values exactly.
    server_alive_interval: int = 60  # SSH keepalive probe interval (s); 0 disables
    server_alive_count_max: int = 3  # probes before ssh declares the link dead
    startup_failure_seconds: float = 3.0  # a fast non-zero exit counts as a failure
    connecting_timeout_seconds: int = 10  # stop the "Connecting…" spinner after this long
    test_timeout: float = 10.0  # default "Test Connection" probe timeout (s)
    password_prompt: str = r"(?i)(password|passphrase|passcode)\s*:? ?$"
    # Connection-detection regex. The default (flipped 2026-12-27, human
    # decision) detects a shell prompt — the session is marked connected once
    # the output ends with a prompt character (#, %, $ or >), Old PAC Manager-style;
    # this mirrors the shell-prompt preset in util/pattern_presets.py (kept
    # in sync by a unit test). Trailing terminal escape sequences are
    # tolerated (colour resets like \x1b[00m that shells emit AFTER the
    # prompt character — a plain "[$#%>]\s*$" misses those and the spinner
    # would run to the connecting timeout; found via the real-world
    # coloured PS1 on 2026-12-28). An explicit "" means "first output marks
    # the session connected" (the historical behaviour, still available).
    connected_pattern: str = (
        r"[$#%>](?:\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\s)*$"
    )
    session_close_grace_ms: int = 2000  # SIGTERM -> SIGKILL window per session
    session_shutdown_grace_ms: int = 3000  # application-shutdown grace window
    expect_default_timeout_ms: int = 15000  # used when a rule's timeout_ms is 0
    command_timeout_seconds: float = 30.0  # pre/post + local command execution

    def __post_init__(self) -> None:
        self.double_click_action = _enum_value(
            self.double_click_action, DoubleClickAction, "double_click_action"
        )
        _int_in_range(self.connect_timeout, "connect_timeout", 1)
        _int_in_range(self.max_sessions, "max_sessions", 1)
        _int_in_range(self.server_alive_interval, "server_alive_interval", 0)
        _int_in_range(self.server_alive_count_max, "server_alive_count_max", 1)
        _number_in_range(self.startup_failure_seconds, "startup_failure_seconds", 0.0)
        _int_in_range(self.connecting_timeout_seconds, "connecting_timeout_seconds", 0)
        _number_in_range(self.test_timeout, "test_timeout", 0.1)
        _regex(self.password_prompt, "password_prompt")
        if self.connected_pattern:
            _regex(self.connected_pattern, "connected_pattern")
        _int_in_range(self.session_close_grace_ms, "session_close_grace_ms", 0)
        _int_in_range(self.session_shutdown_grace_ms, "session_shutdown_grace_ms", 0)
        _int_in_range(self.expect_default_timeout_ms, "expect_default_timeout_ms", 0)
        _number_in_range(self.command_timeout_seconds, "command_timeout_seconds", 0.1)


@dataclass
class LocalShellSettings(_Model):
    """Default local shell invocation."""

    binary: str = "/bin/bash"
    options: list[str] = field(default_factory=lambda: ["-login"])
    directory: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.binary, "binary")
        _text_list(self.options, "options")
        _optional_text(self.directory, "directory")


@dataclass
class LoggingSettings(_Model):
    """Session logging defaults (plan §9.5)."""

    enabled: bool = False
    directory: str | None = None
    filename_pattern: str = "%n_%Y%m%d_%H%M%S.log"
    timestamp_lines: bool = False
    rotate_size_mb: int = 0

    def __post_init__(self) -> None:
        _optional_text(self.directory, "directory")
        _require_text(self.filename_pattern, "filename_pattern")
        _int_in_range(self.rotate_size_mb, "rotate_size_mb", 0)


@dataclass
class KeepassSettings(_Model):
    """KeePassXC CLI integration settings."""

    database: str | None = None
    keyfile: str | None = None
    entry_group: str = "PAC Manager"

    def __post_init__(self) -> None:
        _optional_text(self.database, "database")
        _optional_text(self.keyfile, "keyfile")
        _require_text(self.entry_group, "entry_group")


@dataclass
class MigrationSettings(_Model):
    """One-time secret-migration bookkeeping."""

    legacy_blowfish_done: bool = False


@dataclass
class SecretsSettings(_Model):
    """Secret backend selection and configuration."""

    # Default to AUTO (user decision 2026-12-23, superseding 2026-12-16's
    # "encrypted-in-config by default"): AUTO prefers the desktop keyring via
    # the Secret Service, then KeePass, then the master-password encrypted
    # store (when the `cryptography` extra is present), and only then memory.
    # So a normal desktop install gets keyring-backed secrets with no master
    # password, while a keyring-less machine still persists to secrets.enc
    # rather than silently losing secrets to an in-memory store. Existing
    # configs are unaffected: the serializer always writes `backend:`
    # explicitly, so this default only reaches brand-new installs.
    backend: SecretBackend = SecretBackend.AUTO
    keepass: KeepassSettings = field(default_factory=KeepassSettings)
    migration: MigrationSettings = field(default_factory=MigrationSettings)

    def __post_init__(self) -> None:
        self.backend = _enum_value(self.backend, SecretBackend, "backend")


@dataclass
class WindowSettings(_Model):
    """Restored main-window geometry."""

    width: int = 1100
    height: int = 720
    sidebar_width: int = 280
    sidebar_visible: bool = True
    sidebar_position: SidebarPosition = SidebarPosition.LEFT
    # X11 window position (not used on Wayland)
    x: int = -1
    y: int = -1

    def __post_init__(self) -> None:
        _int_in_range(self.width, "width", 1)
        _int_in_range(self.height, "height", 1)
        _int_in_range(self.sidebar_width, "sidebar_width", 0)
        self.sidebar_position = _enum_value(
            self.sidebar_position, SidebarPosition, "sidebar_position"
        )


@dataclass
class UISettings(_Model):
    """Locale, theme, recent items and keybindings."""

    language: str | None = None
    theme: str = "System"
    groups_first: bool = True
    show_recent: bool = True
    recent: list[str] = field(default_factory=list)
    keybindings: dict[str, str] = field(default_factory=dict)
    window: WindowSettings = field(default_factory=WindowSettings)
    first_run_done: bool = False

    def __post_init__(self) -> None:
        _optional_text(self.language, "language")
        _require_text(self.theme, "theme")
        _text_list(self.recent, "recent", uuid_items=True)
        if len(self.recent) > 10:
            raise ValidationError("recent", "range", "at most 10 recent connections")
        _string_map(self.keybindings, "keybindings")


@dataclass
class ClusterSettings(_Model):
    """Cluster defaults independent of a specific cluster."""

    default_broadcast: bool = False
    show_badge_on_tabs: bool = True


@dataclass
class Settings(_Model):
    """The top-level ``settings:`` block of a v5 document."""

    terminal: TerminalSettings = field(default_factory=TerminalSettings)
    behavior: BehaviorSettings = field(default_factory=BehaviorSettings)
    local_shell: LocalShellSettings = field(default_factory=LocalShellSettings)
    logging: LoggingSettings = field(default_factory=LoggingSettings)
    secrets: SecretsSettings = field(default_factory=SecretsSettings)
    ui: UISettings = field(default_factory=UISettings)
    cluster: ClusterSettings = field(default_factory=ClusterSettings)


# ---------------------------------------------------------------------------
# Variables, expect rules, clusters and macros
# ---------------------------------------------------------------------------


@dataclass
class Variable(_Model):
    """A named substitution variable; secret values live in the secret store."""

    name: str
    value: str = ""
    secret: bool = False
    description: str = ""

    def __post_init__(self) -> None:
        _require_text(self.name, "name")
        _require_text(self.value, "value", allow_empty=True)
        _require_text(self.description, "description", allow_empty=True)


@dataclass
class ExpectRule(_Model):
    """One ordered Expect rule (plan §9.4)."""

    expect: str
    send: str = ""
    delay_ms: int = 0
    timeout_ms: int = 0
    once: bool = True
    case_sensitive: bool = False
    on_timeout: TimeoutAction = TimeoutAction.NOTIFY
    enabled: bool = True
    expand: bool = True

    def __post_init__(self) -> None:
        _regex(self.expect, "expect")
        _require_text(self.send, "send", allow_empty=True)
        _int_in_range(self.delay_ms, "delay_ms", 0)
        _int_in_range(self.timeout_ms, "timeout_ms", 0)
        self.on_timeout = _enum_value(self.on_timeout, TimeoutAction, "on_timeout")


@dataclass
class ExpectSettings(_Model):
    """The ``expect:`` block of a connection."""

    enabled: bool = False
    rules: list[ExpectRule] = field(default_factory=list)

    def __post_init__(self) -> None:
        _model_list(self.rules, ExpectRule, "rules")
        if len(self.rules) > 50:
            raise ValidationError("rules", "range", "at most 50 Expect rules")


@dataclass
class ClusterScript(_Model):
    """A named command the Power Cluster Controller can broadcast."""

    name: str
    command: str
    send_on_open: bool = False

    def __post_init__(self) -> None:
        _require_text(self.name, "name")
        _require_text(self.command, "command")


@dataclass
class Cluster(_Model):
    """A named group of connections that can receive the same input."""

    id: str
    name: str
    variables: list[Variable] = field(default_factory=list)
    members: list[str] = field(default_factory=list)
    scripts: list[ClusterScript] = field(default_factory=list)

    def __post_init__(self) -> None:
        _uuid4_hex(self.id, "id")
        _require_text(self.name, "name")
        _model_list(self.variables, Variable, "variables")
        _text_list(self.members, "members", uuid_items=True)
        _model_list(self.scripts, ClusterScript, "scripts")


@dataclass
class Macro(_Model):
    """A saved command sent to the focused terminal (plan §9.6)."""

    id: str
    name: str
    command: str
    scope: MacroScope = MacroScope.GLOBAL
    keybinding: str | None = None
    confirm: bool = True

    def __post_init__(self) -> None:
        # Macro ids are opaque in §9.6 (the example uses "m1"), unlike the
        # UUID4 ids of tree entities and clusters.
        _require_text(self.id, "id")
        _require_text(self.name, "name")
        _require_text(self.command, "command")
        self.scope = _enum_value(self.scope, MacroScope, "scope")
        _optional_text(self.keybinding, "keybinding")


# ---------------------------------------------------------------------------
# Connection sub-structures
# ---------------------------------------------------------------------------


@dataclass
class AuthSettings(_Model):
    """Authentication configuration referenced by a connection."""

    method: AuthMethod = AuthMethod.PASSWORD
    key_file: str | None = None
    key_passphrase_secret: bool = True
    password_secret: bool = True
    keepass_entry: str | None = None
    keepass_query: str | None = None

    def __post_init__(self) -> None:
        self.method = _enum_value(self.method, AuthMethod, "method")
        _optional_text(self.key_file, "key_file")
        _optional_text(self.keepass_entry, "keepass_entry")
        _optional_text(self.keepass_query, "keepass_query")


@dataclass
class TerminalOverrides(_Model):
    """Per-connection or per-group terminal overrides."""

    inherit: bool = True
    font: str | None = None
    theme: str | None = None
    scrollback: int | None = None
    opacity: float | None = None

    def __post_init__(self) -> None:
        _optional_text(self.font, "font")
        _optional_text(self.theme, "theme")
        _optional_int(self.scrollback, "scrollback", 0)
        if self.opacity is not None:
            _number_in_range(self.opacity, "opacity", 0.0, 1.0)


@dataclass
class CommandSettings(_Model):
    """Pre/post commands and local-shell login behaviour."""

    pre: list[str] = field(default_factory=list)
    post: list[str] = field(default_factory=list)
    local_shell_login: bool = True

    def __post_init__(self) -> None:
        _text_list(self.pre, "pre")
        _text_list(self.post, "post")


@dataclass
class ProxySettings(_Model):
    """Proxy/jump configuration for a connection."""

    type: ProxyType = ProxyType.NONE
    jump: str | None = None
    command: str | None = None

    def __post_init__(self) -> None:
        self.type = _enum_value(self.type, ProxyType, "type")
        _uuid4_hex(self.jump, "jump", optional=True)
        _optional_text(self.command, "command")


@dataclass
class PortForward(_Model):
    """One SSH port forward opened with a connection (P4-11, plan §3.2).

    Translated into ``ssh`` arguments by :mod:`pac_manager.core.commands`:

    ==================  ==========================================
    ``ForwardKind``     argv
    ==================  ==========================================
    ``LOCAL``           ``-L [bind:]listen_port:target_host:target_port``
    ``REMOTE``          ``-R [bind:]listen_port:target_host:target_port``
    ``DYNAMIC``         ``-D [bind:]listen_port``
    ==================  ==========================================

    ``listen_host`` empty means "let ssh decide" (it binds to loopback for
    ``-L``/``-R`` and to every interface for ``-D``, which is rarely what a
    user wants, so the UI defaults it to ``127.0.0.1``).
    """

    kind: ForwardKind = ForwardKind.LOCAL
    listen_host: str = "127.0.0.1"
    listen_port: int = 0
    target_host: str = ""
    target_port: int = 0
    enabled: bool = True

    def __post_init__(self) -> None:
        self.kind = _enum_value(self.kind, ForwardKind, "kind")
        _optional_text(self.listen_host, "listen_host")
        _optional_text(self.target_host, "target_host")
        _int_in_range(self.listen_port, "listen_port", 0, 65535)
        _int_in_range(self.target_port, "target_port", 0, 65535)

    def validate(self) -> None:
        """Check the fields that only make sense together.

        A dynamic forward needs just a listen port; local and remote ones need
        a complete target. Kept out of ``__post_init__`` so a partially filled
        row in the editor does not raise while the user is still typing.
        """
        if self.listen_port <= 0:
            raise ValidationError(
                "forwards.listen_port", "range", "a port forward needs a listen port"
            )
        if self.kind == ForwardKind.DYNAMIC:
            return
        if not self.target_host:
            raise ValidationError(
                "forwards.target_host", "required", "a local/remote forward needs a target host"
            )
        if self.target_port <= 0:
            raise ValidationError(
                "forwards.target_port", "range", "a local/remote forward needs a target port"
            )


@dataclass
class LoggingOverrides(_Model):
    """Per-connection session logging overrides."""

    enabled: bool = False
    pattern: str | None = None
    directory: str | None = None
    header: bool = False

    def __post_init__(self) -> None:
        _optional_text(self.pattern, "pattern")
        _optional_text(self.directory, "directory")


@dataclass
class WolSettings(_Model):
    """Wake-on-LAN settings (plan §9.9)."""

    enabled: bool = False
    mac: str | None = None
    broadcast: str = "255.255.255.255"
    port: int = 9
    wait_seconds: float = 0.0
    failure_policy: str = "warn"  # warn | abort | required

    def __post_init__(self) -> None:
        _mac_address(self.mac, "mac")
        _require_text(self.broadcast, "broadcast")
        _int_in_range(self.port, "port", 1, 65535)
        if self.failure_policy not in ("warn", "abort", "required"):
            raise ValidationError(
                "wol.failure_policy",
                "value",
                "must be 'warn', 'abort', or 'required'",
            )


@dataclass
class RdpSettings(_Model):
    """RDP-specific settings for a connection (plan §P6-02)."""

    domain: str | None = None
    resolution: str = "1920x1080"  # WxH format
    fullscreen: bool = True
    colors: str = "32"  # Color depth
    keyboard_layout: str | None = None
    # Password handling: if true, password is passed via /p: (warning: visible in ps)
    password_in_argv: bool = False
    # Gateway settings
    gateway_host: str | None = None
    gateway_user: str | None = None
    gateway_domain: str | None = None
    # Drive redirection
    drive_redirection: bool = False
    # Certificate handling (None = use default behavior, True = ignore, False = validate)
    ignore_certificate: bool | None = None

    def __post_init__(self) -> None:
        _optional_text(self.domain, "domain")
        _optional_text(self.keyboard_layout, "keyboard_layout")
        _optional_text(self.gateway_host, "gateway_host")
        _optional_text(self.gateway_user, "gateway_user")
        _optional_text(self.gateway_domain, "gateway_domain")


@dataclass
class VncSettings(_Model):
    """VNC-specific settings for a connection (plan §P6-03)."""

    view_only: bool = False
    fullscreen: bool = True
    quality: int = 6  # Quality level 0-9
    # Password handling
    password_in_argv: bool = False
    # Encoding preference
    encoding: str | None = None  # e.g., "tight", "zrle", "hextile"
    # Compression level
    compress_level: int = 6  # 0-9
    # Shared/Exclusive
    shared: bool = True

    def __post_init__(self) -> None:
        _int_in_range(self.quality, "quality", 0, 9)
        _int_in_range(self.compress_level, "compress_level", 0, 9)
        _optional_text(self.encoding, "encoding")


@dataclass
class ReconnectPolicy(_Model):
    """Opt-in reconnect behaviour (plan §9.10)."""

    enabled: bool = False
    max_attempts: int = 3
    backoff_ms: int = 2000
    only_on_exit_codes: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        _int_in_range(self.max_attempts, "max_attempts", 0)
        _int_in_range(self.backoff_ms, "backoff_ms", 0)
        _int_list(self.only_on_exit_codes, "only_on_exit_codes")


@dataclass
class ConnectionOptions(_Model):
    """Extra argv, environment and session-open options."""

    extra_args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    open_in: OpenIn = OpenIn.TAB
    ask_before_close: bool = False
    allow_local_commands: bool = True
    reconnect: ReconnectPolicy = field(default_factory=ReconnectPolicy)

    def __post_init__(self) -> None:
        _text_list(self.extra_args, "extra_args")
        _string_map(self.env, "env")
        self.open_in = _enum_value(self.open_in, OpenIn, "open_in")


@dataclass
class NetworkSettings(_Model):
    """Per-connection network/timeout overrides (2026-12-26).

    Every field is optional: ``None`` means *inherit the global value* from
    ``settings.behavior`` / ``settings.cluster``. These let a slow or flaky
    host be tuned without changing the global defaults. Additive with
    defaults, so existing configs load unchanged (the block simply materialises
    with all-``None`` overrides on the next save).
    """

    # SSH ``-o ConnectTimeout`` in seconds (None = behavior.connect_timeout).
    connect_timeout: int | None = None
    # SSH keepalive probe interval / count (None = behavior.server_alive_*).
    server_alive_interval: int | None = None
    server_alive_count_max: int | None = None
    # Auto-send saved-password detection regex (None = behavior.password_prompt).
    password_prompt: str | None = None
    # Connection-detection regex (None = behavior.connected_pattern; "" = always
    # treat the first output as connected, overriding a global pattern).
    connected_pattern: str | None = None

    def __post_init__(self) -> None:
        _optional_int(self.connect_timeout, "connect_timeout", 1)
        _optional_int(self.server_alive_interval, "server_alive_interval", 0)
        _optional_int(self.server_alive_count_max, "server_alive_count_max", 1)
        if self.password_prompt is not None:
            _regex(self.password_prompt, "password_prompt")
        if self.connected_pattern:
            _regex(self.connected_pattern, "connected_pattern")


@dataclass
class GroupDefaults(_Model):
    """Optional values inherited by a group's descendants (plan §5.4)."""

    user: str | None = None
    port: int | None = None
    terminal: TerminalOverrides | None = None

    def __post_init__(self) -> None:
        _optional_text(self.user, "user")
        _optional_int(self.port, "port", 1, 65535)
        if self.terminal is not None and not isinstance(self.terminal, TerminalOverrides):
            raise ValidationError("terminal", "type", "must be a TerminalOverrides or null")


# ---------------------------------------------------------------------------
# Tree entities
# ---------------------------------------------------------------------------


@dataclass
class _EntityBase(_Model):
    """Fields shared by connections and groups (plan §5.3)."""

    id: str
    name: str
    parent: str | None = None
    position: int = 0
    description: str = ""
    icon: str | None = None
    color: str | None = None
    variables: list[Variable] = field(default_factory=list)

    def __post_init__(self) -> None:
        _uuid4_hex(self.id, "id")
        _require_text(self.name, "name")
        _uuid4_hex(self.parent, "parent", optional=True)
        _int_in_range(self.position, "position", 0)
        _require_text(self.description, "description", allow_empty=True)
        _optional_text(self.icon, "icon")
        _optional_text(self.color, "color")
        _model_list(self.variables, Variable, "variables")


@dataclass
class Connection(_EntityBase):
    """A saved connection profile (``kind: connection``)."""

    type: ConnectionType = ConnectionType.SSH
    host: str | None = None
    port: int | None = None
    user: str | None = None
    auth: AuthSettings = field(default_factory=AuthSettings)
    terminal: TerminalOverrides = field(default_factory=TerminalOverrides)
    expect: ExpectSettings = field(default_factory=ExpectSettings)
    commands: CommandSettings = field(default_factory=CommandSettings)
    proxy: ProxySettings = field(default_factory=ProxySettings)
    # P4-11: SSH port forwards opened with the connection (-L/-R/-D).
    forwards: list[PortForward] = field(default_factory=list)
    logging: LoggingOverrides = field(default_factory=LoggingOverrides)
    wol: WolSettings = field(default_factory=WolSettings)
    rdp: RdpSettings = field(default_factory=RdpSettings)
    vnc: VncSettings = field(default_factory=VncSettings)
    cluster_ids: list[str] = field(default_factory=list)
    # Favourite (Old PAC Manager parity, 2026-12-21): a pinned connection for quick
    # access in the sidebar's Favourites tab. Additive (default False), so
    # existing configs load unchanged; the importer now PRESERVES the legacy
    # flag instead of dropping it.
    favourite: bool = False
    options: ConnectionOptions = field(default_factory=ConnectionOptions)
    # Per-connection network/timeout overrides (2026-12-26). Additive with a
    # default: existing connections load unchanged and gain an all-``None``
    # override block on the next save. ``None`` fields inherit the global value.
    network: NetworkSettings = field(default_factory=NetworkSettings)

    @property
    def kind(self) -> str:
        """Discriminator written to YAML."""
        return "connection"

    def __post_init__(self) -> None:
        super().__post_init__()
        self.type = _enum_value(self.type, ConnectionType, "type")
        _optional_text(self.host, "host")
        _optional_int(self.port, "port", 1, 65535)
        _optional_text(self.user, "user")
        _text_list(self.cluster_ids, "cluster_ids", uuid_items=True)
        _model_list(self.forwards, PortForward, "forwards")
        if len(self.forwards) > 16:
            raise ValidationError("forwards", "range", "at most 16 port forwards")

    def to_dict(self) -> dict[str, Any]:
        """Serialize including the ``kind`` discriminator."""
        data = super().to_dict()
        data["kind"] = self.kind
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Connection:
        """Build a connection, rejecting a contradicting ``kind``."""
        _check_kind(data, "connection")
        return super().from_dict(data)  # type: ignore[return-value]


@dataclass
class Group(_EntityBase):
    """A folder that may contain connections and other groups."""

    expanded: bool = True
    defaults: GroupDefaults = field(default_factory=GroupDefaults)

    @property
    def kind(self) -> str:
        """Discriminator written to YAML."""
        return "group"

    def to_dict(self) -> dict[str, Any]:
        """Serialize including the ``kind`` discriminator."""
        data = super().to_dict()
        data["kind"] = self.kind
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Group:
        """Build a group, rejecting a contradicting ``kind``."""
        _check_kind(data, "group")
        return super().from_dict(data)  # type: ignore[return-value]


Entity: TypeAlias = Connection | Group
"""A node in the connection tree (always a :class:`Connection` or :class:`Group`)."""


def new_id() -> str:
    """Return a fresh lowercase UUID4 hex id (plan §5.3 rule 1)."""
    return uuid.uuid4().hex
