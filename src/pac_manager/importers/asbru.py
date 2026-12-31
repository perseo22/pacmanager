"""Legacy Old PAC Manager 4.x importer (plan P8-06).

Maps legacy Old PAC Manager 4.x configuration to v5 PACConfig.
Pure function: convert(legacy_dict) -> (PACConfig, ImportReport).
"""

from __future__ import annotations

import contextlib
import re
import shlex
import uuid
from typing import Any

from pac_manager.core.errors import ValidationError
from pac_manager.core.model import (
    AuthMethod,
    AuthSettings,
    BehaviorSettings,
    Cluster,
    ClusterScript,
    ClusterSettings,
    CommandSettings,
    Connection,
    ConnectionOptions,
    ConnectionType,
    CursorShape,
    Entity,
    ExpectRule,
    ExpectSettings,
    Group,
    GroupDefaults,
    LocalShellSettings,
    LoggingOverrides,
    LoggingSettings,
    Macro,
    MacroScope,
    NetworkSettings,
    ProxySettings,
    ProxyType,
    RdpSettings,
    ReconnectPolicy,
    SecretsSettings,
    Settings,
    TerminalOverrides,
    TerminalSettings,
    TimeoutAction,
    UISettings,
    Variable,
    VncSettings,
    WolSettings,
)
from pac_manager.core.schema import (
    SCHEMA_VERSION,
    default_meta,
)
from pac_manager.importers.report import ImportReport, ImportWarning  # re-exported
from pac_manager.secrets.migrate_blowfish import decrypt_legacy, is_legacy_encrypted

# UUID validation regex (canonical lowercase UUID4 hex)
UUID4_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?4[0-9a-f]{3}-?[89ab][0-9a-f]{3}-?[0-9a-f]{12}$")


class _ImportContext:
    """Mutable state during import."""

    def __init__(self, legacy: dict[str, Any], report: ImportReport) -> None:
        self.legacy = legacy
        self.report = report
        self.uuid_map: dict[str, str] = {}
        self.entities: dict[str, Entity] = {}
        self.clusters: list[Cluster] = []
        self.macros: list[Macro] = []
        self.global_variables: list[Variable] = []
        self.legacy_proxy: dict[str, Any] | None = None
        # Decrypted legacy secrets per new entity id (see ImportReport).
        self.recovered: dict[str, dict[str, str]] = {}

        # Special IDs that must never be remapped
        self.SPECIAL_IDS = frozenset({"__PAC__ROOT__", "__PAC_SHELL__"})

    def remap_uuid(self, legacy_id: str | None) -> str | None:
        """Remap a legacy UUID to a new canonical one if needed."""
        if legacy_id is None:
            return None
        # Special IDs should NOT be preserved as-is (they're not valid UUIDs)
        # but should be mapped to new valid UUIDs
        # If already remapped (i.e., it's a value in uuid_map), return as-is
        if legacy_id in self.uuid_map.values():
            return legacy_id
        if legacy_id in self.uuid_map:
            return self.uuid_map[legacy_id]
        # Check if legacy_id is already a valid UUID4; v5 ids are canonical
        # lowercase HEX (no dashes), so normalise here — passing the dashed
        # legacy form through used to fail Connection(id=...) validation.
        if UUID4_RE.match(legacy_id.lower()) and legacy_id not in self.uuid_map.values():
            canonical = uuid.UUID(legacy_id).hex
            self.uuid_map[legacy_id] = canonical
            return canonical
        # Generate new UUID
        new_id = uuid.uuid4().hex
        self.uuid_map[legacy_id] = new_id
        self.report.add_warning(
            ImportWarning(
                entity_id=None,
                entity_name=None,
                category="uuid",
                message=f"Generated new UUID for invalid legacy ID: {legacy_id} → {new_id}",
                legacy_path=legacy_id,
            )
        )
        return new_id

    def _is_special_id(self, legacy_id: str) -> bool:
        """Check if a legacy ID is a special ID that should be preserved."""
        return legacy_id in self.SPECIAL_IDS

    def decrypt_secret(self, value: str | None) -> str | None:
        """Decrypt a legacy Blowfish-encrypted secret value."""
        if not value:
            return None
        if is_legacy_encrypted(value):
            decrypted = decrypt_legacy(value)
            if decrypted is not None:
                self.report.counts["secrets_recovered"] += 1
                return decrypted
            self.report.counts["secrets_failed"] += 1
            self.report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=None,
                    category="secret",
                    message=f"Failed to decrypt legacy secret (value: {value[:16]}...)",
                )
            )
            return None
        # Not encrypted, return as-is
        return value

    def parse_variables(self, legacy_vars: Any, entity_id: str, entity_name: str) -> list[Variable]:
        """Parse legacy variables list into v5 Variable objects."""
        variables: list[Variable] = []
        if not legacy_vars:
            return variables

        items: list[tuple[str, Any]] = []
        if isinstance(legacy_vars, dict):
            items = list(legacy_vars.items())
        elif isinstance(legacy_vars, list):
            items = []
            for item in legacy_vars:
                if isinstance(item, dict):
                    # Legacy format: {name: value} or {txt: ..., hide: ...}
                    if "txt" in item and "value" not in item:
                        name = item.get("txt", "")
                        val = item.get("value", "")
                        hide = item.get("hide", False)
                        items.append((name, {"value": val, "hide": hide}))
                    elif "name" in item:
                        items.append((item["name"], item))
                    elif len(item) == 1:
                        k, v = next(iter(item.items()))
                        items.append((k, {"value": v, "hide": False}))
                else:
                    items.append((str(item), {"value": str(item), "hide": False}))
        else:
            self.report.add_warning(
                ImportWarning(
                    entity_id=entity_id,
                    entity_name=entity_name,
                    category="type",
                    message=f"Variables has unexpected type: {type(legacy_vars).__name__}",
                )
            )
            return variables

        for name, spec in items:
            if not isinstance(name, str):
                continue
            if isinstance(spec, dict):
                value = str(spec.get("value", ""))
                secret = bool(spec.get("hide", False))
                desc = str(spec.get("description", ""))
            else:
                value = str(spec)
                secret = False
                desc = ""
            # Decrypt if it's a legacy encrypted value
            if secret and is_legacy_encrypted(value):
                decrypted = self.decrypt_secret(value)
                if decrypted is not None:
                    value = decrypted
                else:
                    # Keep encrypted value as-is, mark as failed
                    self.report.counts["secrets_failed"] += 1
            variables.append(Variable(name=name, value=value, secret=secret, description=desc))
            self.report.counts["variables"] += 1
        return variables


def convert(legacy_dict: dict[str, Any]) -> tuple[dict[str, Any], ImportReport]:
    """Convert a legacy Old PAC Manager 4.x configuration dict to v5 document dict.

    Args:
        legacy_dict: Parsed legacy YAML dict (from asbru.yml or pac.yml)

    Returns:
        Tuple of (v5 document dict, ImportReport)
    """
    report = ImportReport()
    report.counts["source_file"] = legacy_dict.get("version", "legacy")

    ctx = _ImportContext(legacy_dict, report)

    # 1. Parse top-level settings from defaults
    defaults = legacy_dict.get("defaults", {})
    settings = _parse_settings(defaults, ctx)

    # 2. Parse global variables
    global_vars = defaults.get("global variables", {})
    ctx.global_variables = ctx.parse_variables(global_vars, "__global__", "global")

    # 3. Parse environments (connections + groups)
    environments = legacy_dict.get("environments", {})
    _parse_environments(environments, ctx)

    # 4. Parse clusters
    clusters_legacy = legacy_dict.get("clusters", {})
    _parse_clusters(clusters_legacy, ctx)

    # 5. Parse macros
    macros_legacy = legacy_dict.get("macros", [])
    _parse_macros(macros_legacy, ctx)

    # 6. Build final v5 document dict
    config = {
        "version": SCHEMA_VERSION,
        "meta": default_meta(
            created=None,  # Filled on save
            modified=None,
            generator="pac-manager-import",
        ),
        "settings": settings.to_dict(),
        "global_variables": [v.to_dict() for v in ctx.global_variables],
        "macros": [m.to_dict() for m in ctx.macros],
        "clusters": [c.to_dict() for c in ctx.clusters],
        "connections": [e.to_dict() for e in _ordered_entities(ctx.entities)],
    }

    # Update report with final counts
    report.counts["connections"] = sum(
        1 for e in ctx.entities.values() if isinstance(e, Connection)
    )
    report.counts["groups"] = sum(1 for e in ctx.entities.values() if isinstance(e, Group))
    report.counts["clusters"] = len(ctx.clusters)
    report.counts["macros"] = len(ctx.macros)
    report.uuid_map = ctx.uuid_map
    report.recovered_secrets = ctx.recovered

    return config, report


def _ordered_entities(entities: dict[str, Entity]) -> list[Entity]:
    """Order entities parents-before-children.

    v5 documents are consumed by code that requires an existing parent when
    inserting (``ConfigStore.import_subtree``), and legacy YAML key order can
    interleave a child before its group.
    """
    added: set[str] = set()
    ordered: list[Entity] = []
    pool = list(entities.values())
    while pool:
        progressed = False
        remaining: list[Entity] = []
        for entity in pool:
            if entity.parent is None or entity.parent in added:
                ordered.append(entity)
                added.add(entity.id)
                progressed = True
            else:
                remaining.append(entity)
        pool = remaining
        if not progressed:  # cycle guard: keep a deterministic order
            ordered.extend(pool)
            break
    return ordered


def _parse_settings(defaults: dict[str, Any], ctx: _ImportContext) -> Settings:
    """Parse legacy defaults into v5 Settings."""
    terminal = TerminalSettings()
    behavior = BehaviorSettings()
    local_shell = LocalShellSettings()
    logging = LoggingSettings()
    secrets = SecretsSettings()
    ui = UISettings()
    cluster = ClusterSettings()

    # Terminal settings
    if "terminal font" in defaults:
        terminal.font = defaults["terminal font"]
    if "terminal scrollback lines" in defaults:
        with contextlib.suppress(ValueError, TypeError):
            value = int(defaults["terminal scrollback lines"])
            if value >= 0:
                terminal.scrollback = value
            else:
                ctx.report.add_warning(
                    ImportWarning(
                        entity_id=None,
                        entity_name=None,
                        category="type",
                        message=f"Negative default terminal scrollback '{value}', keeping default",
                        legacy_path="terminal scrollback lines",
                    )
                )
    if "cursor shape" in defaults:
        shape = str(defaults["cursor shape"]).lower()
        if shape in ("block", "ibeam", "underline"):
            terminal.cursor_shape = CursorShape(shape)
    if "word characters" in defaults:
        terminal.word_chars = str(defaults["word characters"])
    if "selection to clipboard" in defaults:
        terminal.copy_on_select = bool(defaults["selection to clipboard"])

    # Behavior
    if "sort groups first" in defaults:
        ui.groups_first = bool(defaults["sort groups first"])
    if "timeout connect" in defaults:
        with contextlib.suppress(ValueError, TypeError):
            behavior.connect_timeout = int(defaults["timeout connect"])
    if "timeout command" in defaults:
        # Not directly mapped, could be used for expect rules
        pass

    # Local shell
    if "shell binary" in defaults:
        local_shell.binary = str(defaults["shell binary"])
    if "shell options" in defaults:
        opts = defaults["shell options"]
        if isinstance(opts, str):
            local_shell.options = shlex.split(opts)
        elif isinstance(opts, list):
            local_shell.options = [str(x) for x in opts]

    # Logging
    if "save session logs" in defaults:
        logging.enabled = bool(defaults["save session logs"])
    if "session logs folder" in defaults:
        logging.directory = str(defaults["session logs folder"])
    if "session log pattern" in defaults:
        pattern = str(defaults["session log pattern"])
        # Convert legacy tokens to Python strftime
        pattern = _convert_log_pattern(pattern)
        logging.filename_pattern = pattern

    # Secrets
    if "keepass" in defaults:
        kp = defaults["keepass"]
        if isinstance(kp, dict):
            secrets.keepass.database = kp.get("database") or None
            secrets.keepass.keyfile = kp.get("keyfile") or None
            secrets.keepass.entry_group = kp.get("pathcli") or "PAC Manager"

    # UI
    if "open connections in tabs" in defaults and not bool(defaults["open connections in tabs"]):
        # Always tabs in 5.0.0, just warn if different
        ctx.report.add_warning(
            ImportWarning(
                entity_id=None,
                entity_name=None,
                category="mapped",
                message="open connections in tabs was false; 5.0.0 always uses tabs",
            )
        )
    if "start main maximized" in defaults:
        ui.window.width = 1920 if bool(defaults["start main maximized"]) else 1100
        ui.window.height = 1080 if bool(defaults["start main maximized"]) else 720
    if "tabs position" in defaults:
        ctx.report.add_dropped("tabs position (fixed to top in 5.0.0)")

    # Dropped features warnings
    dropped_keys = [
        "screenshots",
        "show screenshots",
        "show statistics",
        "show tray icon",
        "close to tray",
        "minimize to tray",
        "start iconified",
        "use bw icon",
        "check versions at start",
        "auto save",
        "save on exit",
        "ping port before connect",
        "debug",
        "only one instance",
    ]
    for key in dropped_keys:
        if defaults.get(key):
            ctx.report.add_dropped(key)

    # Proxy settings (global, but only mapped if connection uses them)
    # We store them in a hidden field for per-connection mapping
    if "use proxy" in defaults:
        ctx.legacy_proxy = {
            "use": bool(defaults.get("use proxy")),
            "ip": defaults.get("proxy ip"),
            "port": defaults.get("proxy port", 8080),
            "user": defaults.get("proxy user"),
            "pass": defaults.get("proxy pass"),
        }

    return Settings(
        terminal=terminal,
        behavior=behavior,
        local_shell=local_shell,
        logging=logging,
        secrets=secrets,
        ui=ui,
        cluster=cluster,
    )


def _convert_log_pattern(pattern: str) -> str:
    """Convert legacy log pattern tokens to Python strftime."""
    replacements = {
        "<UUID>": "%n",
        "<NAME>": "%n",
        "<DATE_Y>": "%Y",
        "<DATE_M>": "%m",
        "<DATE_D>": "%d",
        "<TIME_H>": "%H",
        "<TIME_M>": "%M",
        "<TIME_S>": "%S",
    }
    for old, new in replacements.items():
        pattern = pattern.replace(old, new)
    return pattern


def _parse_environments(environments: dict[str, Any], ctx: _ImportContext) -> None:
    """Parse legacy environments into connections and groups."""
    # First pass: create all entities with remapped UUIDs
    for legacy_id, env in environments.items():
        if not isinstance(env, dict):
            ctx.report.add_warning(
                ImportWarning(
                    entity_id=legacy_id,
                    entity_name=None,
                    category="type",
                    message=f"Environment entry is not a dict: {type(env).__name__}",
                )
            )
            continue

        is_group = env.get("_is_group", 0) == 1
        legacy_uuid = legacy_id

        # Remap UUID
        new_id = ctx.remap_uuid(legacy_uuid)
        assert new_id is not None, "remap_uuid should never return None for valid input"

        if is_group:
            group = _parse_group(env, new_id, legacy_uuid, ctx)
            if group:
                ctx.entities[new_id] = group
        else:
            conn = _parse_connection(env, new_id, legacy_uuid, ctx)
            if conn:
                ctx.entities[new_id] = conn

    # Second pass: fix parent references using remapped UUIDs.  A parent
    # that resolves to a missing entity or a non-group (legacy files do
    # contain such references) would abort Tree.add later, so detach with a
    # warning instead.
    for entity in ctx.entities.values():
        if entity.parent:
            remapped = ctx.remap_uuid(entity.parent) or entity.parent
            parent = ctx.entities.get(remapped)
            if parent is None or not isinstance(parent, Group):
                ctx.report.add_warning(
                    ImportWarning(
                        entity_id=entity.id,
                        entity_name=entity.name,
                        category="dropped",
                        message=(
                            f"parent {entity.parent!r} is missing or not a group; "
                            "attached to top level"
                        ),
                        legacy_path=entity.parent,
                    )
                )
                entity.parent = None
            else:
                entity.parent = remapped


def _parse_group(
    env: dict[str, Any], new_id: str, legacy_id: str, ctx: _ImportContext
) -> Group | None:
    """Parse a legacy group environment."""
    name = env.get("name", "Unnamed Group")
    if not name:
        ctx.report.add_warning(
            ImportWarning(
                entity_id=legacy_id,
                entity_name=None,
                category="type",
                message="Group has empty name",
            )
        )
        return None

    parent: str | None = env.get("parent")
    if parent:
        parent = ctx.remap_uuid(parent)

    variables = ctx.parse_variables(env.get("variables", {}), new_id, name)

    defaults_legacy = env.get("defaults", {})
    group_defaults = GroupDefaults()
    if "user" in defaults_legacy:
        group_defaults.user = str(defaults_legacy["user"])
    if "port" in defaults_legacy:
        with contextlib.suppress(ValueError, TypeError):
            group_defaults.port = int(defaults_legacy["port"])
    if "terminal" in defaults_legacy:
        term = defaults_legacy["terminal"]
        if isinstance(term, dict):
            group_defaults.terminal = TerminalOverrides(
                inherit=term.get("inherit", True),
                font=term.get("font"),
                theme=term.get("theme"),
                scrollback=term.get("scrollback"),
            )

    description = str(env.get("description", ""))
    icon = env.get("icon")
    color = env.get("color")
    expanded = bool(env.get("expanded", True))
    position = env.get("position", 0)
    try:
        position = int(position)
    except (ValueError, TypeError):
        position = 0

    return Group(
        id=new_id,
        name=name,
        parent=parent,
        position=position,
        description=description,
        icon=icon,
        color=color,
        variables=variables,
        expanded=expanded,
        defaults=group_defaults,
    )


def _parse_connection(
    env: dict[str, Any], new_id: str, legacy_id: str, ctx: _ImportContext
) -> Connection | None:
    """Parse a legacy connection environment."""
    name = env.get("name", "Unnamed Connection")
    if not name:
        ctx.report.add_warning(
            ImportWarning(
                entity_id=legacy_id,
                entity_name=None,
                category="type",
                message="Connection has empty name",
            )
        )
        return None

    parent: str | None = env.get("parent")
    if parent:
        parent = ctx.remap_uuid(parent)

    # Type
    method = str(env.get("method", "SSH")).lower()
    conn_type = _map_method_to_type(method)

    # Host/port/user
    host = env.get("ip") or env.get("host")
    port = env.get("port")
    # Handle non-numeric or out-of-range ports gracefully (legacy files
    # carry port: 0 for "unset"; the v5 model requires 1-65535).
    if port is not None:
        try:
            port = int(port)
        except (ValueError, TypeError):
            port = None
        if port is not None and not (1 <= port <= 65535):
            port = None
        if port is None and env.get("port") is not None:
            ctx.report.add_warning(
                ImportWarning(
                    entity_id=legacy_id,
                    entity_name=env.get("name"),
                    category="type",
                    message=f"Invalid port value '{env.get('port')}', ignoring",
                    legacy_path="port",
                )
            )
    user = env.get("user")

    # Auth
    auth = _parse_auth(env, ctx, new_id)

    # Terminal overrides
    terminal = _parse_terminal_overrides(env, ctx)

    # Expect
    expect = _parse_expect(env, ctx)

    # Commands (pre/post)
    commands = _parse_commands(env, ctx)

    # Proxy
    proxy = _parse_proxy(env, ctx)

    # Logging
    logging = _parse_logging(env, ctx)

    # WOL
    wol = _parse_wol(env, ctx)

    # RDP/VNC settings
    rdp = _parse_rdp(env, ctx)
    vnc = _parse_vnc(env, ctx)

    # Cluster IDs
    cluster_ids = []
    cluster_legacy = env.get("cluster", [])
    if isinstance(cluster_legacy, list):
        for cid in cluster_legacy:
            mapped = ctx.remap_uuid(cid)
            if mapped:
                cluster_ids.append(mapped)

    # Options
    options = _parse_options(env, ctx)

    # Variables
    variables = ctx.parse_variables(env.get("variables", {}), new_id, name)

    # Position
    position = env.get("position", 0)
    try:
        position = int(position)
    except (ValueError, TypeError):
        position = 0

    # Description
    str(env.get("description", ""))

    # Icon/color
    icon = env.get("icon")
    color = env.get("color")

    # Favourite (Old PAC Manager parity): PRESERVE the legacy flag instead of dropping
    # it — the sidebar has a Favourites tab again (2026-12-21). Truthy like the
    # _protected flag below; YAML parses `favourite: true/false` to a bool.
    favourite = bool(env.get("favourite", False))

    # Protected (map to color dot)
    if env.get("_protected"):
        ctx.report.add_warning(
            ImportWarning(
                entity_id=new_id,
                entity_name=name,
                category="mapped",
                message="_protected flag mapped to color dot",
            )
        )

    # Description
    desc = str(env.get("description", ""))

    conn = Connection(
        id=new_id,
        name=name,
        parent=parent,
        position=position,
        description=desc,
        icon=icon,
        color=color,
        variables=variables,
        type=conn_type,
        host=host,
        port=port,
        user=user,
        auth=auth,
        terminal=terminal,
        expect=expect,
        commands=commands,
        proxy=proxy,
        logging=logging,
        wol=wol,
        rdp=rdp,
        vnc=vnc,
        cluster_ids=cluster_ids,
        favourite=favourite,
        options=options,
        network=_parse_connection_prompts(env, ctx, new_id, name),
    )
    return conn


def _parse_connection_prompts(
    env: dict[str, Any], ctx: _ImportContext, new_id: str, name: str
) -> NetworkSettings:
    """Map Old PAC Manager's per-connection prompt regexes onto the v5 NetworkSettings.

    Old PAC Manager keeps three prompt regexes under each connection's ``terminal
    options``: ``command prompt`` (shell-prompt detection — maps to our
    ``connected_pattern``), ``password prompt`` (auto-send detection — maps to
    our ``password_prompt``) and ``username prompt``. PAC 5.0.0 has no
    username-prompt feature, so that one is dropped with a warning. Values are
    mapped verbatim (the source config's own escaping is preserved).
    """
    term_opts = env.get("terminal options")
    if not isinstance(term_opts, dict):
        term_opts = {}
    command = term_opts.get("command prompt")
    password = term_opts.get("password prompt")
    username = term_opts.get("username prompt")
    if username:
        ctx.report.add_warning(
            ImportWarning(
                entity_id=new_id,
                entity_name=name,
                category="dropped",
                message="username prompt regex has no PAC 5.0.0 equivalent; dropped",
                legacy_path="terminal options.username prompt",
            )
        )
    return NetworkSettings(
        connected_pattern=_validated_prompt(
            command, ctx, new_id, name, "terminal options.command prompt"
        ),
        password_prompt=_validated_prompt(
            password, ctx, new_id, name, "terminal options.password prompt"
        ),
    )


def _validated_prompt(
    value: Any,
    ctx: _ImportContext,
    new_id: str,
    name: str,
    legacy_path: str,
) -> str | None:
    """Return *value* as a string if it is a valid regex, else ``None``.

    An uncompilable pattern is dropped with a warning instead of being
    imported: the session layer would silently fall back to first-output
    detection anyway, and the import report gives the user immediate
    feedback instead.
    """
    if not value:
        return None
    text = str(value)
    try:
        re.compile(text)
    except re.error:
        ctx.report.add_warning(
            ImportWarning(
                entity_id=new_id,
                entity_name=name,
                category="dropped",
                # Old PAC Manager's defaults are Perl regexes; $DEFAULT_COMMAND_PROMPT
                # in particular uses the Perl-only \g{-1} backreference.
                message=(
                    "prompt regex does not compile; dropped "
                    "(Perl-specific syntax does not port to Python): "
                    f"{legacy_path}"
                ),
                legacy_path=legacy_path,
            )
        )
        return None
    return text


def _map_method_to_type(method: str) -> ConnectionType:
    """Map legacy method string to v5 ConnectionType."""
    method = method.lower().strip()
    if method in ("ssh", "scp", "sftp"):
        return ConnectionType.SSH
    elif method in ("shell", "local", "local shell", "shell (local)"):
        return ConnectionType.LOCAL
    elif method in ("rdp", "remote desktop", "remote desktop (rdp)"):
        return ConnectionType.RDP
    elif method in ("vnc", "remote framebuffer", "vnc viewer"):
        return ConnectionType.VNC
    elif method in ("telnet",):
        return ConnectionType.TELNET
    elif method in ("mosh", "mobile shell"):
        return ConnectionType.MOSH
    elif method in ("command", "custom command", "custom"):
        return ConnectionType.COMMAND
    else:
        return ConnectionType.SSH


def _parse_auth(
    env: dict[str, Any], ctx: _ImportContext, new_id: str | None = None
) -> AuthSettings:
    """Parse legacy authentication settings."""
    auth_type = str(env.get("auth type", "password")).lower()
    method = _map_auth_type(auth_type)

    key_file = env.get("public key")
    if key_file == "":
        key_file = None
    key_passphrase = env.get("passphrase")
    if key_passphrase == "":
        key_passphrase = None
    password = env.get("pass")
    if password == "":
        password = None

    # Decrypt secrets
    if key_passphrase:
        key_passphrase = ctx.decrypt_secret(key_passphrase)
    if password:
        password = ctx.decrypt_secret(password)

    # Recovered secrets travel with the report so the caller can store them
    # (the v5 document must never carry plaintext secrets).
    if new_id is not None and (password or key_passphrase):
        recovered = ctx.recovered.setdefault(new_id, {})
        if password:
            recovered["password"] = password
        if key_passphrase:
            recovered["key_passphrase"] = key_passphrase

    # KeePass
    keepass_entry = None
    keepass_query = None
    if env.get("use_keepass"):
        kpx_regexp = env.get("KPX title regexp")
        if kpx_regexp:
            keepass_query = str(kpx_regexp)
        else:
            keepass_entry = str(env.get("keepass", ""))

    return AuthSettings(
        method=method,
        key_file=key_file,
        key_passphrase_secret=bool(key_passphrase),
        password_secret=bool(password),
        keepass_entry=keepass_entry,
        keepass_query=keepass_query,
    )


def _map_auth_type(legacy: str) -> AuthMethod:
    legacy = legacy.lower().strip()
    if legacy in ("password", "userpass", "user", "user+pass"):
        return AuthMethod.PASSWORD
    elif legacy in ("public key", "key", "publickey", "identity", "private key"):
        return AuthMethod.KEY
    elif legacy in ("system", "agent", "ssh-agent", "gpg-agent"):
        return AuthMethod.AGENT
    elif legacy in ("ask", "prompt"):
        return AuthMethod.ASK
    elif legacy in ("keepass", "keepassxc", "kpx"):
        return AuthMethod.KEEPASS
    else:
        return AuthMethod.PASSWORD


def _parse_terminal_overrides(env: dict[str, Any], ctx: _ImportContext) -> TerminalOverrides:
    """Parse terminal options."""
    term_opts = env.get("terminal options", {})
    inherit = term_opts.get("use personal settings", True)
    font = term_opts.get("terminal font")
    theme = term_opts.get("theme")
    scrollback = term_opts.get("terminal scrollback lines")
    try:
        scrollback = int(scrollback) if scrollback else None
    except (ValueError, TypeError):
        scrollback = None
    if scrollback is not None and scrollback < 0:
        # Legacy files carry negative scrollback for "unset"; the v5 model
        # requires >= 0 — degrade to "no override" with a warning.
        ctx.report.add_warning(
            ImportWarning(
                entity_id=None,
                entity_name=env.get("name"),
                category="type",
                message=f"Negative terminal scrollback '{scrollback}', ignoring",
                legacy_path="terminal scrollback lines",
            )
        )
        scrollback = None

    return TerminalOverrides(
        inherit=bool(inherit),
        font=font,
        theme=theme,
        scrollback=scrollback,
    )


def _parse_expect(env: dict[str, Any], ctx: _ImportContext) -> ExpectSettings:
    """Parse legacy expect rules."""
    expect_legacy = env.get("expect", [])
    rules = []
    if isinstance(expect_legacy, list):
        for rule in expect_legacy:
            if not isinstance(rule, dict):
                continue
            exp = rule.get("expect", "")
            if not exp:
                continue
            send = rule.get("send", "")
            bool(rule.get("hidden", 0))
            on_fail = rule.get("on_fail", -1)
            rule.get("on_match", -1)
            return_val = rule.get("return", 1)
            timeout = rule.get("time_out", -1)

            # Map on_timeout
            on_timeout_action = TimeoutAction.NOTIFY
            if on_fail == 0:
                on_timeout_action = TimeoutAction.DISCONNECT
            elif on_fail == 1:
                on_timeout_action = TimeoutAction.IGNORE

            # Map timeout
            timeout_ms = 0
            with contextlib.suppress(ValueError, TypeError):
                timeout_ms = int(timeout) if timeout > 0 else 0

            rules.append(
                ExpectRule(
                    expect=exp,
                    send=send,
                    delay_ms=0,
                    timeout_ms=timeout_ms,
                    once=bool(return_val == 1),
                    case_sensitive=False,
                    on_timeout=on_timeout_action,
                    enabled=True,
                    expand=True,
                )
            )

    return ExpectSettings(enabled=bool(rules), rules=rules)


def _parse_commands(env: dict[str, Any], ctx: _ImportContext) -> CommandSettings:
    """Parse pre/post/local commands."""
    pre: list[str] = []
    post: list[str] = []

    # local before + use prepend command
    local_before = env.get("local before", [])
    use_prepend = env.get("use prepend command", 0)
    if local_before and use_prepend:
        if isinstance(local_before, list):
            pre.extend(str(x) for x in local_before)
        elif isinstance(local_before, str):
            pre.append(local_before)

    # local after + use postpend command
    local_after = env.get("local after", [])
    use_postpend = env.get("use postpend command", 0)
    if local_after and use_postpend:
        if isinstance(local_after, list):
            post.extend(str(x) for x in local_after)
        elif isinstance(local_after, str):
            post.append(local_after)

    # startup script (legacy "commands" box)
    startup_script = env.get("startup script", "")
    if startup_script:
        pre.append(str(startup_script))

    # Local shell login
    local_shell_login = bool(env.get("use login shell to connect", True))

    return CommandSettings(pre=pre, post=post, local_shell_login=local_shell_login)


def _parse_proxy(env: dict[str, Any], ctx: _ImportContext) -> ProxySettings:
    """Parse proxy/jump settings."""
    # Check connection-level proxy first
    proxy_ip = env.get("proxy ip")
    proxy_port = env.get("proxy port")
    proxy_user = env.get("proxy user")
    proxy_pass = env.get("proxy pass")

    # Check global proxy
    global_proxy = getattr(ctx, "legacy_proxy", None)
    if not proxy_ip and global_proxy and global_proxy.get("use"):
        proxy_ip = global_proxy.get("ip")
        proxy_port = global_proxy.get("port", 8080)
        proxy_user = global_proxy.get("user")
        proxy_pass = global_proxy.get("pass")

    if proxy_pass:
        proxy_pass = ctx.decrypt_secret(proxy_pass)

    # Jump host - create a separate connection for the jump host
    jump_ip = env.get("jump ip")
    jump_port = env.get("jump port", 22)
    jump_user = env.get("jump user")
    jump_pass = env.get("jump pass")
    jump_key = env.get("jump key")

    if jump_pass:
        jump_pass = ctx.decrypt_secret(jump_pass)

    if jump_ip:
        # Create a jump connection
        jump_id = uuid.uuid4().hex
        jump_conn = Connection(
            id=jump_id,
            name=f"Jump: {jump_ip}",
            parent=None,
            position=0,
            description=f"Jump host for {env.get('name', 'connection')}",
            icon=None,
            color=None,
            variables=[],
            type=ConnectionType.SSH,
            host=jump_ip,
            port=jump_port,
            user=jump_user,
            auth=AuthSettings(
                method=AuthMethod.KEY if jump_key else AuthMethod.PASSWORD,
                key_file=jump_key,
                password_secret=bool(jump_pass),
                keepass_entry=None,
                keepass_query=None,
            ),
            terminal=TerminalOverrides(),
            expect=ExpectSettings(),
            commands=CommandSettings(),
            proxy=ProxySettings(),
            logging=LoggingOverrides(),
            wol=WolSettings(),
            rdp=RdpSettings(),
            vnc=VncSettings(),
            cluster_ids=[],
            options=ConnectionOptions(),
        )
        # Add the jump connection to entities
        ctx.entities[jump_id] = jump_conn

        return ProxySettings(
            type=ProxyType.JUMP,
            jump=jump_id,
        )
    elif proxy_ip:
        cmd_parts = ["ssh", "-W", "%h:%p"]
        if proxy_user:
            cmd_parts.insert(1, f"-l {proxy_user}")
        if proxy_port and proxy_port != 22:
            cmd_parts.insert(1, f"-p {proxy_port}")
        if proxy_pass:
            # Can't put password in command, warn
            ctx.report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=None,
                    category="secret",
                    message="Proxy password cannot be passed in command proxy; use SSH key",
                )
            )
        cmd_parts.append(proxy_ip)
        return ProxySettings(
            type=ProxyType.COMMAND,
            command=" ".join(cmd_parts),
        )

    return ProxySettings()


def _parse_logging(env: dict[str, Any], ctx: _ImportContext) -> LoggingOverrides:
    """Parse session logging settings."""
    enabled = bool(env.get("save session logs", 0))
    pattern = env.get("session log pattern")
    if pattern:
        pattern = _convert_log_pattern(str(pattern))
    directory = env.get("session logs folder")
    return LoggingOverrides(
        enabled=enabled,
        pattern=pattern,
        directory=directory,
    )


def _parse_wol(env: dict[str, Any], ctx: _ImportContext) -> WolSettings:
    """Parse Wake-on-LAN settings.

    Legacy files carry ``mac: ''`` for "no MAC" (and occasionally junk);
    the v5 validator accepts only ``None`` or a valid address, so an empty
    or invalid string used to abort the whole import.  Normalise empty to
    ``None`` and degrade invalid values to disabled-with-warning.
    """
    mac = env.get("mac")
    if isinstance(mac, str):
        mac = mac.strip() or None
    if mac is not None and not isinstance(mac, str):
        ctx.report.add_warning(
            ImportWarning(
                entity_id=None,
                entity_name=None,
                category="dropped",
                message=f"WoL MAC {mac!r} is not a string; ignored.",
                legacy_path="wol",
            )
        )
        mac = None
    try:
        return WolSettings(enabled=bool(mac), mac=mac)
    except ValidationError:
        ctx.report.add_warning(
            ImportWarning(
                entity_id=None,
                entity_name=None,
                category="dropped",
                message=f"WoL MAC {mac!r} is invalid; ignored.",
                legacy_path="wol",
            )
        )
        return WolSettings(enabled=False, mac=None)


def _parse_rdp(env: dict[str, Any], ctx: _ImportContext) -> RdpSettings:
    """Parse RDP settings."""
    rdp = RdpSettings()
    # Map relevant fields
    rdp.domain = env.get("domain")
    rdp.resolution = str(env.get("resolution", "1920x1080"))
    rdp.fullscreen = bool(env.get("fullscreen", True))
    rdp.colors = str(env.get("colors", "32"))
    rdp.keyboard_layout = env.get("keyboard layout")
    rdp.password_in_argv = bool(env.get("password in argv", False))
    rdp.gateway_host = env.get("gateway host")
    rdp.gateway_user = env.get("gateway user")
    rdp.gateway_domain = env.get("gateway domain")
    rdp.drive_redirection = bool(env.get("drive redirection", False))
    rdp.ignore_certificate = env.get("ignore certificate")
    return rdp


def _parse_vnc(env: dict[str, Any], ctx: _ImportContext) -> VncSettings:
    """Parse VNC settings."""
    vnc = VncSettings()
    vnc.view_only = bool(env.get("view only", False))
    vnc.fullscreen = bool(env.get("fullscreen", True))
    try:
        vnc.quality = int(env.get("quality", 6))
    except (ValueError, TypeError):
        vnc.quality = 6
    vnc.password_in_argv = bool(env.get("password in argv", False))
    vnc.encoding = env.get("encoding")
    try:
        vnc.compress_level = int(env.get("compress level", 6))
    except (ValueError, TypeError):
        vnc.compress_level = 6
    vnc.shared = bool(env.get("shared", True))
    return vnc


def _parse_options(env: dict[str, Any], ctx: _ImportContext) -> ConnectionOptions:
    """Parse extra options and session settings."""
    # Parse legacy 'options' string with shlex
    options_str = str(env.get("options", "")).strip()
    extra_args = []
    if options_str:
        try:
            extra_args = shlex.split(options_str)
        except ValueError:
            # If shlex fails, keep raw string as fallback
            ctx.report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=None,
                    category="mapped",
                    message=f"Failed to split options string with shlex: {options_str}",
                )
            )
            extra_args = [options_str]

    # AutoSSH -> extra_args
    if env.get("autossh"):
        extra_args.extend(["-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3"])

    # Reconnect
    autoreconnect = env.get("autoreconnect", 0)
    max_retry = env.get("max retry on disconnect", 50)
    reconnect = ReconnectPolicy(
        enabled=bool(autoreconnect),
        max_attempts=int(max_retry) if max_retry else 3,
        backoff_ms=2000,
    )

    return ConnectionOptions(
        extra_args=extra_args,
        reconnect=reconnect,
    )


def _parse_clusters(clusters_legacy: dict[str, Any], ctx: _ImportContext) -> None:
    """Parse legacy clusters."""
    for name, cluster_data in clusters_legacy.items():
        if not isinstance(cluster_data, dict):
            continue
        if name == "auto" or name == "auto cluster":
            ctx.report.add_warning(
                ImportWarning(
                    entity_id=None,
                    entity_name=name,
                    category="dropped",
                    message=f"Cluster '{name}' is auto/unnamed, skipped",
                )
            )
            ctx.report.add_dropped("auto cluster")
            continue

        members = []
        for mid in cluster_data.get("members", []):
            mapped = ctx.remap_uuid(mid)
            if mapped:
                members.append(mapped)

        variables = ctx.parse_variables(cluster_data.get("variables", {}), f"cluster-{name}", name)

        scripts = []
        for script in cluster_data.get("scripts", []):
            if isinstance(script, dict):
                scripts.append(
                    ClusterScript(
                        name=str(script.get("name", "")),
                        command=str(script.get("command", "")),
                        send_on_open=bool(script.get("send on open", False)),
                    )
                )

        cluster = Cluster(
            id=ctx.remap_uuid(uuid.uuid4().hex) or uuid.uuid4().hex,
            # Clusters don't have UUIDs in legacy
            name=name,
            variables=variables,
            members=members,
            scripts=scripts,
        )
        ctx.clusters.append(cluster)
        ctx.report.counts["clusters"] += 1


def _parse_macros(macros_legacy: list[Any], ctx: _ImportContext) -> None:
    """Parse legacy macros."""
    for macro in macros_legacy:
        if not isinstance(macro, dict):
            continue
        txt = str(macro.get("txt", "")).strip()
        if not txt:
            continue
        keybind = macro.get("keybind", "")
        # Truncate name to reasonable length
        name = txt[:50] if len(txt) > 50 else txt
        if not name:
            name = "macro"
        macro_obj = Macro(
            id=str(uuid.uuid4().hex),
            name=name,
            command=txt + "\n",
            scope=MacroScope.GLOBAL,
            keybinding=keybind if keybind else None,
            confirm=True,
        )
        ctx.macros.append(macro_obj)
        ctx.report.counts["macros"] += 1


__all__ = [
    "ImportReport",
    "ImportWarning",
    "convert",
]
