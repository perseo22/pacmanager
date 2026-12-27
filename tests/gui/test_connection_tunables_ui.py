"""GUI tests for the connection tunables exposed on 2026-12-26.

Covers the two UI surfaces that make the previously hard-coded values
configurable:

* the Preferences **Connection and Timeouts** group (rows write + persist,
  and an invalid password-prompt regex is refused);
* the connection editor's **Network override** switch/fields (build,
  populate-from-an-existing-override, and validation);
* the main-window ``on_save`` whitelist actually persists ``network``
  (and the pre-existing ``forwards`` gap it also fixes).

Runs headlessly under ``xvfb-run``; no real shell is spawned.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.errors import ValidationError  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
    ForwardKind,
    NetworkSettings,
    PortForward,
)
from pac_manager.ui import main_window as main_window_module  # noqa: E402
from pac_manager.ui.editor.connection_editor import ConnectionEditor  # noqa: E402
from pac_manager.ui.preferences import PreferencesWindow  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.ConnTunables{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _store(tmp_path: Path, conns: list[Connection]) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    for c in conns:
        store.add_connection(c)
    return store


def _conn(**overrides: Any) -> Connection:  # type: ignore[no-untyped-def]
    values: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "name": "c",
        "type": ConnectionType.SSH,
        "host": "example.com",
    }
    values.update(overrides)
    return Connection(**values)


# ---------------------------------------------------------------------------
# Preferences: the Connection and Timeouts group
# ---------------------------------------------------------------------------


@needs_display
def test_preferences_connection_rows_write_and_persist(
    application: Adw.Application, tmp_path: Path
) -> None:
    """Editing a row in the new group persists to the config; an invalid
    password-prompt regex is refused (the last valid value stands)."""
    store = _store(tmp_path, [])
    parent = Gtk.Window()
    prefs = PreferencesWindow(store, parent)
    try:
        prefs._connect_timeout_row.set_value(77)
        assert store.config.settings.behavior.connect_timeout == 77

        prefs._server_alive_interval_row.set_value(120)
        assert store.config.settings.behavior.server_alive_interval == 120

        prefs._server_alive_count_row.set_value(6)
        assert store.config.settings.behavior.server_alive_count_max == 6

        prefs._startup_failure_row.set_value(5.5)
        assert store.config.settings.behavior.startup_failure_seconds == 5.5

        prefs._connecting_timeout_row.set_value(20)
        assert store.config.settings.behavior.connecting_timeout_seconds == 20

        prefs._test_timeout_row.set_value(15.0)
        assert store.config.settings.behavior.test_timeout == 15.0

        prefs._close_grace_row.set_value(4000)
        assert store.config.settings.behavior.session_close_grace_ms == 4000

        prefs._shutdown_grace_row.set_value(9000)
        assert store.config.settings.behavior.session_shutdown_grace_ms == 9000

        prefs._expect_timeout_row.set_value(20000)
        assert store.config.settings.behavior.expect_default_timeout_ms == 20000

        prefs._command_timeout_row.set_value(45.0)
        assert store.config.settings.behavior.command_timeout_seconds == 45.0

        # password prompt: a valid pattern persists, an invalid one is refused.
        prefs._password_prompt_row.set_text(r"(?i)passwort:")
        assert store.config.settings.behavior.password_prompt == r"(?i)passwort:"
        prefs._password_prompt_row.set_text("[unclosed")
        assert store.config.settings.behavior.password_prompt == r"(?i)passwort:"
        prefs._password_prompt_row.set_text("")
        assert store.config.settings.behavior.password_prompt == r"(?i)passwort:"

        # connected_pattern: empty is valid here (first-output); a valid regex
        # persists; an invalid one is refused (last valid value stands).
        prefs._connected_pattern_row.set_text(r"@host:~\$ $")
        assert store.config.settings.behavior.connected_pattern == r"@host:~\$ $"
        prefs._connected_pattern_row.set_text("[unclosed")
        assert store.config.settings.behavior.connected_pattern == r"@host:~\$ $"
        prefs._connected_pattern_row.set_text("")
        assert store.config.settings.behavior.connected_pattern == ""
    finally:
        prefs.destroy()
        parent.destroy()


# ---------------------------------------------------------------------------
# Connection editor: the Network override group
# ---------------------------------------------------------------------------


@needs_display
def test_editor_network_override_build_and_validate(
    application: Adw.Application, tmp_path: Path
) -> None:
    """The override switch drives the built NetworkSettings; an invalid
    password prompt raises (so Save can refuse it)."""
    conn = _conn()
    store = _store(tmp_path, [conn])
    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, conn)
    try:
        # Fresh connection: override off => inherit (all None).
        assert not editor._network_override_switch.get_active()
        assert editor._build_network_settings() == NetworkSettings()

        editor._network_override_switch.set_active(True)
        assert editor._network_overrides_group.get_sensitive()
        editor._net_connect_timeout_row.set_value(42)
        editor._net_alive_interval_row.set_value(0)
        editor._net_alive_count_row.set_value(9)
        editor._net_password_prompt_row.set_text("")
        editor._net_connected_pattern_row.set_text(r"READY")
        built = editor._build_network_settings()
        assert built.connect_timeout == 42
        assert built.server_alive_interval == 0
        assert built.server_alive_count_max == 9
        assert built.password_prompt is None
        assert built.connected_pattern == "READY"

        editor._net_password_prompt_row.set_text("[unclosed")
        with pytest.raises(ValidationError):
            editor._build_network_settings()
        editor._net_password_prompt_row.set_text("")
        editor._net_connected_pattern_row.set_text("[bad")
        with pytest.raises(ValidationError):
            editor._build_network_settings()
    finally:
        editor.destroy()
        parent.destroy()


@needs_display
def test_editor_populates_existing_network_override(
    application: Adw.Application, tmp_path: Path
) -> None:
    """A connection that already has overrides opens with the switch on and
    the values filled in; unset fields fall back to the global defaults."""
    conn = _conn(
        network=NetworkSettings(
            connect_timeout=33, server_alive_interval=15, connected_pattern=r"PROMPT"
        )
    )
    store = _store(tmp_path, [conn])
    parent = Gtk.Window()
    editor = ConnectionEditor(parent, store, conn)
    try:
        assert editor._network_override_switch.get_active()
        assert editor._net_connect_timeout_row.get_value() == 33
        assert editor._net_alive_interval_row.get_value() == 15
        # count max was None on the connection => the global default (3).
        assert editor._net_alive_count_row.get_value() == 3
        # connected_pattern was set on the connection => populated from it.
        assert editor._net_connected_pattern_row.get_text() == r"PROMPT"
        # The collect path reproduces the populated values.
        editor._collect_form_data()
        assert editor._connection.network.connect_timeout == 33
        assert editor._connection.network.server_alive_interval == 15
        assert editor._connection.network.connected_pattern == r"PROMPT"
    finally:
        editor.destroy()
        parent.destroy()


# ---------------------------------------------------------------------------
# main_window on_save: network (and the forwards gap) persist to the tree
# ---------------------------------------------------------------------------


@needs_display
def test_on_save_persists_network_and_forwards(
    application: Adw.Application, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save callback's field whitelist writes ``network`` (new) and
    ``forwards`` (a pre-existing omission) back onto the tree entity."""
    captured: dict[str, Any] = {}

    def fake_show(
        parent: Any,
        config_store: Any,
        connection: Any = None,
        group_id: Any = None,
        on_save: Any = None,
    ) -> None:
        captured["on_save"] = on_save

    monkeypatch.setattr(main_window_module, "show_connection_editor", fake_show)

    conn = _conn()
    store = _store(tmp_path, [conn])
    window = main_window_module.PacManagerWindow(application=application, config_store=store)
    try:
        window._show_connection_editor(conn)
        on_save = captured["on_save"]
        assert on_save is not None

        edited = Connection(
            id=conn.id,
            name="c",
            type=ConnectionType.SSH,
            host="example.com",
            network=NetworkSettings(connect_timeout=42, server_alive_interval=15),
            forwards=[
                PortForward(
                    kind=ForwardKind.LOCAL, listen_port=8080, target_host="tgt", target_port=80
                )
            ],
        )
        on_save(edited)

        reloaded = store.tree.get(conn.id)
        assert isinstance(reloaded, Connection)
        assert reloaded.network.connect_timeout == 42
        assert reloaded.network.server_alive_interval == 15
        assert len(reloaded.forwards) == 1
        assert reloaded.forwards[0].listen_port == 8080
    finally:
        window.destroy()
