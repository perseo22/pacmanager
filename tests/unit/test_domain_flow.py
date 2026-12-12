"""End-to-end domain flow across storage, profiles, expansion, logs and import.

Plan P1-12: build a configuration from scratch, save and reload it, resolve an
effective profile, expand a command, generate a log path, and import an entity
subtree. This exercises the seams between the P1 modules rather than one unit.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

from pac_manager.core.config import ConfigStore
from pac_manager.core.log_rules import LogContext, resolve_log_path
from pac_manager.core.model import (
    AuthMethod,
    AuthSettings,
    Cluster,
    CommandSettings,
    Connection,
    ExpectRule,
    ExpectSettings,
    Group,
    GroupDefaults,
    TerminalOverrides,
    Variable,
)
from pac_manager.core.profiles import resolve
from pac_manager.core.variables import ExpansionContext, expand

NOW = datetime(2026, 12, 12, 10, 0, 0)


def uid(value: int) -> str:
    return uuid.UUID(int=value, version=4).hex


G1 = uid(1)  # Production
G2 = uid(2)  # Production/Web
C1 = uid(11)  # Production/Web/web-01
CL1 = uid(20)  # Web tier cluster


def test_full_domain_flow_from_scratch(tmp_path: Path) -> None:
    path = tmp_path / "pac.yml"
    log_dir = tmp_path / "logs"

    # -- build from scratch -------------------------------------------------
    store = ConfigStore(path)
    result = store.load()
    assert result.created is True

    store.config.settings.terminal.font = "Fira Code 12"
    store.config.settings.logging.filename_pattern = "%n_%Y%m%d_%H%M%S.log"
    store.config.settings.logging.directory = str(log_dir)
    store.config.global_variables = [
        Variable("REGION", "eu-west"),
        Variable("API_KEY", "global-secret", secret=True),
    ]
    store.config.clusters = [
        Cluster(
            id=CL1,
            name="Web tier",
            members=[C1],
            variables=[Variable("REGION", "cluster-region")],
        )
    ]

    production = Group(
        id=G1,
        name="Production",
        defaults=GroupDefaults(
            user="deploy",
            terminal=TerminalOverrides(font="Group Mono"),
        ),
    )
    web = Group(
        id=G2,
        name="Web",
        parent=G1,
        defaults=GroupDefaults(port=2222),
        variables=[Variable("TIER", "group")],
    )
    web_01 = Connection(
        id=C1,
        name="web-01",
        parent=G2,
        host="web-01.example.com",
        variables=[
            Variable("TIER", "connection"),
            Variable("SESSION_TOKEN", "connection-secret", secret=True),
        ],
        auth=AuthSettings(method=AuthMethod.KEY, key_file="~/.ssh/id_ed25519"),
        terminal=TerminalOverrides(inherit=True),
        expect=ExpectSettings(
            enabled=True,
            rules=[ExpectRule(expect="Password:", send="<V:SESSION_TOKEN>\\n")],
        ),
        commands=CommandSettings(pre=["echo <V:TIER>"]),
    )

    store.add_group(production)
    store.add_group(web)
    store.add_connection(web_01)
    assert store.validate() == []
    store.save()
    saved_text = path.read_text(encoding="utf-8")
    assert "web-01.example.com" in saved_text
    assert path.stat().st_mode & 0o777 == 0o600
    store.close()

    # -- reload -------------------------------------------------------------
    reloaded = ConfigStore(path)
    loaded = reloaded.load()
    assert loaded.created is False
    assert loaded.recovered_from is None
    assert loaded.warnings == ()
    assert reloaded.config.settings.terminal.font == "Fira Code 12"
    assert reloaded.config.settings.logging.directory == str(log_dir)
    assert [variable.name for variable in reloaded.config.global_variables] == [
        "REGION",
        "API_KEY",
    ]
    assert len(reloaded.config.clusters) == 1

    loaded_web_01 = reloaded.tree.get(C1)
    assert isinstance(loaded_web_01, Connection)
    assert loaded_web_01.host == "web-01.example.com"
    assert loaded_web_01.auth.method is AuthMethod.KEY

    # -- resolve the effective profile -------------------------------------
    profile = resolve(reloaded.config, C1, cluster_id=CL1)
    assert profile.group_names == ("Production", "Web")
    assert (profile.user, profile.port) == ("deploy", 2222)
    assert profile.terminal.font == "Group Mono"
    assert profile.terminal_sources["font"] == G1
    assert profile.variables["TIER"] == "connection"
    assert profile.variables["REGION"] == "cluster-region"
    assert profile.variables["API_KEY"] == "global-secret"
    assert profile.secret_variable_names == ("SESSION_TOKEN", "API_KEY")
    assert profile.cluster_name == "Web tier"
    assert profile.broadcast is False

    # -- expand a command with profile variables ---------------------------
    context = ExpansionContext(
        variables=dict(profile.variables),
        globals={variable.name: variable.value for variable in reloaded.config.global_variables},
        environ={"USER": "david"},
        literals={"UUID": C1, "TITLE": "web-01"},
    )
    expanded = expand("<V:TIER>-<GV:REGION>-<ENV:USER>-<UUID>", context)
    assert expanded == "connection-eu-west-david-" + C1
    assert context.warnings == []
    assert expand("<V:MISSING>", context) == "<V:MISSING>"
    assert [issue.code for issue in context.warnings] == ["unknown-variable"]

    # -- log path ----------------------------------------------------------
    log_path = resolve_log_path(
        log_dir,
        reloaded.config.settings.logging.filename_pattern,
        context=LogContext(
            name=profile.name,
            group=profile.group_names[-1],
            host=profile.host or "",
            user=profile.user or "",
            type=profile.type.value,
            connection_id=profile.connection_id,
        ),
        now=NOW,
        exists=lambda _: False,
    )
    assert log_path == log_dir / "web-01_20261212_100000.log"
    assert log_path.parent == log_dir

    # -- export/import an entity subtree ----------------------------------
    export_path = tmp_path / "web-export.yml"
    reloaded.export_subtree(G2, export_path)
    exported = export_path.read_text(encoding="utf-8")
    assert "connection-secret" not in exported
    assert "secret: true" in exported

    report = reloaded.import_subtree(export_path, parent=G1)
    assert len(report.imported) == 2
    assert report.warnings == ()

    imported_group = next(
        entity
        for entity in reloaded.tree
        if isinstance(entity, Group) and entity.id in report.imported and entity.name == "Web"
    )
    imported_connection = next(
        entity
        for entity in reloaded.tree
        if isinstance(entity, Connection)
        and entity.id in report.imported
        and entity.name == "web-01"
    )
    assert imported_group.parent == G1
    assert imported_connection.parent == imported_group.id
    assert imported_connection.id != C1
    assert imported_connection.host == "web-01.example.com"
    token = next(
        variable for variable in imported_connection.variables if variable.name == "SESSION_TOKEN"
    )
    assert token.secret is True
    assert token.value == ""

    # -- and the result is still saveable ----------------------------------
    reloaded.save()
    reloaded.close()
    assert ConfigStore(path).load().warnings == ()
