"""GUI tests for SSH port forwards in the connection editor (P4-11).

The argv side is covered by ``tests/unit/test_commands.py``; these cover the
editor: populating existing forwards, adding/removing rows, the dynamic-SOCKS
row hiding its (unused) target fields, validation blocking a bad save, and the
round trip back into the connection object.

Runs headlessly under ``xvfb-run``; never touches the live display.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
    ForwardKind,
    PortForward,
)
from pac_manager.ui.editor import connection_editor as editor_module  # noqa: E402
from pac_manager.ui.editor.connection_editor import ConnectionEditor  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@pytest.fixture(scope="module")
def application() -> Iterator[Adw.Application]:
    Adw.init()
    app = Adw.Application(
        application_id=f"org.pacmanager.PortForwards{os.getpid()}",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    yield app


def _store(tmp_path: Any) -> ConfigStore:
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    return store


def _connection(**overrides: Any) -> Connection:
    values: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "name": "tunnel-host",
        "type": ConnectionType.SSH,
        "host": "bastion.example.com",
        "user": "deploy",
    }
    values.update(overrides)
    return Connection(**values)


def _open(
    application: Adw.Application,
    store: ConfigStore,
    connection: Connection | None = None,
) -> tuple[ConnectionEditor, Gtk.Window]:
    parent = Gtk.Window(application=application)
    editor = ConnectionEditor(parent, store, connection)
    return editor, parent


class _FakeDialog:
    """Stands in for the alert dialog; ``Adw.AlertDialog.present`` ignores
    its optional parent, so the production call sites pass one."""

    def __init__(self) -> None:
        self.shown_with: tuple[Any, ...] = ()

    def present(self, *args: Any) -> None:
        self.shown_with = args

    def connect(self, signal: str, handler: Any) -> None:
        """Mock connect for present_dialog keep-alive."""
        pass


def _rows(editor: ConnectionEditor) -> list[Gtk.ListBoxRow]:
    return editor._forward_rows()


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Capture the (heading, body) of every alert dialog the editor raises."""
    recorded: list[tuple[str, str]] = []

    def fake_alert(heading: str, body: str, *args: Any, **kwargs: Any) -> _FakeDialog:
        recorded.append((heading, body))
        return _FakeDialog()

    monkeypatch.setattr(editor_module, "alert_dialog", fake_alert)
    return recorded


def test_editor_populates_existing_forwards(application: Adw.Application, tmp_path: Any) -> None:
    """A saved connection's forwards come back as rows."""
    connection = _connection(
        forwards=[
            PortForward(listen_port=5432, target_host="db.internal", target_port=5432),
            PortForward(kind=ForwardKind.DYNAMIC, listen_port=1080),
        ]
    )
    editor, parent = _open(application, _store(tmp_path), connection)
    try:
        rows = _rows(editor)
        assert len(rows) == 2
        first, second = rows

        assert first._pac_listen_port.get_text() == "5432"  # type: ignore[attr-defined]
        assert first._pac_target_host.get_text() == "db.internal"  # type: ignore[attr-defined]
        assert first._pac_target_port.get_text() == "5432"  # type: ignore[attr-defined]
        assert list(ForwardKind)[first._pac_kind.get_selected()] is ForwardKind.LOCAL  # type: ignore[attr-defined]

        # A dynamic row hides the target fields it cannot use.
        assert second._pac_target_host.get_visible() is False  # type: ignore[attr-defined]
        assert second._pac_target_port.get_visible() is False  # type: ignore[attr-defined]
        assert first._pac_target_host.get_visible() is True  # type: ignore[attr-defined]
    finally:
        editor.close()
        parent.destroy()


def test_collect_round_trips_the_rows(application: Adw.Application, tmp_path: Any) -> None:
    """Populate → collect gives back equivalent PortForward objects."""
    connection = _connection(
        forwards=[PortForward(listen_port=5432, target_host="db.internal", target_port=5432)]
    )
    editor, parent = _open(application, _store(tmp_path), connection)
    try:
        collected = editor._collect_forwards()
        assert len(collected) == 1
        assert collected[0].kind is ForwardKind.LOCAL
        assert collected[0].listen_host == "127.0.0.1"
        assert collected[0].listen_port == 5432
        assert collected[0].target_host == "db.internal"
        assert collected[0].target_port == 5432
        assert collected[0].enabled is True
    finally:
        editor.close()
        parent.destroy()


def test_add_and_remove_rows(application: Adw.Application, tmp_path: Any) -> None:
    editor, parent = _open(application, _store(tmp_path), _connection())
    try:
        assert _rows(editor) == []

        row = _rows(editor)
        editor._on_add_forward(Gtk.Button())
        rows = _rows(editor)
        assert len(rows) == 1
        row = rows[0]

        row._pac_kind.set_selected(list(ForwardKind).index(ForwardKind.REMOTE))  # type: ignore[attr-defined]
        row._pac_listen_host.set_text("0.0.0.0")  # type: ignore[attr-defined]
        row._pac_listen_port.set_text("9000")  # type: ignore[attr-defined]
        row._pac_target_host.set_text("localhost")  # type: ignore[attr-defined]
        row._pac_target_port.set_text("80")  # type: ignore[attr-defined]
        row._pac_enabled.set_active(False)  # type: ignore[attr-defined]

        collected = editor._collect_forwards()
        assert collected[0].kind is ForwardKind.REMOTE
        assert collected[0].listen_host == "0.0.0.0"
        assert collected[0].listen_port == 9000
        assert collected[0].target_host == "localhost"
        assert collected[0].target_port == 80
        assert collected[0].enabled is False

        editor._on_remove_forward(row)
        assert _rows(editor) == []
        assert editor._collect_forwards() == []
    finally:
        editor.close()
        parent.destroy()


def test_dynamic_forward_drops_its_target(application: Adw.Application, tmp_path: Any) -> None:
    """A SOCKS forward needs no target, and stale text must not leak into it."""
    editor, parent = _open(application, _store(tmp_path), _connection())
    try:
        editor._on_add_forward(Gtk.Button())
        row = _rows(editor)[0]
        row._pac_listen_port.set_text("1080")  # type: ignore[attr-defined]
        row._pac_target_host.set_text("should be ignored")  # type: ignore[attr-defined]
        row._pac_target_port.set_text("1")  # type: ignore[attr-defined]
        row._pac_kind.set_selected(list(ForwardKind).index(ForwardKind.DYNAMIC))  # type: ignore[attr-defined]

        collected = editor._collect_forwards()
        assert collected[0].kind is ForwardKind.DYNAMIC
        assert collected[0].target_host == ""
        assert collected[0].target_port == 0
        assert row._pac_target_host.get_visible() is False  # type: ignore[attr-defined]
    finally:
        editor.close()
        parent.destroy()


def test_a_forward_without_a_target_blocks_the_save(
    application: Adw.Application, tmp_path: Any, dialogs: list[tuple[str, str]]
) -> None:
    """Validation reports the problem instead of saving a broken tunnel."""
    editor, parent = _open(application, _store(tmp_path), _connection())
    try:
        editor._on_add_forward(Gtk.Button())
        row = _rows(editor)[0]
        row._pac_listen_port.set_text("5432")  # type: ignore[attr-defined]
        # No target host/port: invalid for a local forward.

        assert editor._validate_forwards() is False
        assert dialogs and dialogs[0][0] == "Invalid Port Forward"

        row._pac_target_host.set_text("db.internal")  # type: ignore[attr-defined]
        row._pac_target_port.set_text("5432")  # type: ignore[attr-defined]
        assert editor._validate_forwards() is True
        assert len(dialogs) == 1, dialogs
    finally:
        editor.close()
        parent.destroy()


def test_a_non_numeric_port_blocks_the_save(
    application: Adw.Application, tmp_path: Any, dialogs: list[tuple[str, str]]
) -> None:
    editor, parent = _open(application, _store(tmp_path), _connection())
    try:
        editor._on_add_forward(Gtk.Button())
        row = _rows(editor)[0]
        row._pac_listen_port.set_text("not a port")  # type: ignore[attr-defined]
        row._pac_target_host.set_text("db")  # type: ignore[attr-defined]
        row._pac_target_port.set_text("5432")  # type: ignore[attr-defined]

        assert editor._validate_forwards() is False
        assert "port forward 1: listen_port must be a number" in dialogs[0][1]
    finally:
        editor.close()
        parent.destroy()


def test_the_forward_cap_is_enforced(
    application: Adw.Application, tmp_path: Any, dialogs: list[tuple[str, str]]
) -> None:
    """Sixteen is the model's limit; the editor refuses the seventeenth."""
    editor, parent = _open(
        application,
        _store(tmp_path),
        _connection(forwards=[PortForward(listen_port=5000 + i) for i in range(16)]),
    )
    try:
        assert len(_rows(editor)) == 16
        editor._on_add_forward(Gtk.Button())
        assert len(_rows(editor)) == 16, "the cap was exceeded"
        assert any(heading == "Too Many Port Forwards" for heading, _ in dialogs)
    finally:
        editor.close()
        parent.destroy()


def test_an_empty_editor_collects_no_forwards(application: Adw.Application, tmp_path: Any) -> None:
    editor, parent = _open(application, _store(tmp_path), _connection())
    try:
        assert editor._collect_forwards() == []
        editor._collect_form_data()
        assert editor._connection.forwards == []
    finally:
        editor.close()
        parent.destroy()
