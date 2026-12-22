"""An external client whose executable is missing records the reason.

Desktop report 2026-12-22: launching an RDP/VNC connection whose client
(``xfreerdp`` / ``vncviewer``) is not installed only logged the error — the
empty tab closed with no feedback. ``_open_external_connection`` now stashes the
spawn reason via ``_open_errors`` (there is no session record to attach an error
event to when the open never produced one) so the window can explain it. These
tests cover that the reason is stored and retrievable; the window-level test in
``test_main_window.py`` covers surfacing it.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import Connection, ConnectionType  # noqa: E402
from pac_manager.secrets.base import ResolvedSecrets  # noqa: E402
from pac_manager.sessions import SessionManager  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@needs_display
def test_external_launch_failure_is_stored_for_the_ui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed external launch stores the reason instead of failing silently."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)
    # No stored password / KeePass references to resolve for this connection.
    monkeypatch.setattr(
        mgr._secret_resolver, "resolve_connection_secrets", lambda c: ResolvedSecrets()
    )

    conn = Connection(id=uuid.uuid4().hex, name="rdp-box", type=ConnectionType.RDP, host="h")
    bogus_command = SimpleNamespace(argv=["pac-no-such-client-xyz"], env={}, cwd=None)

    result = mgr._open_external_connection(conn, bogus_command, None, store, None)

    assert result is None, "a failed launch must not return a session record"
    reason = mgr.take_open_error(conn.id)
    assert reason is not None, "the launch failure reason must be stored"
    assert "pac-no-such-client-xyz" in reason
    # Consumed: a second read returns nothing (no stale leak).
    assert mgr.take_open_error(conn.id) is None


@needs_display
def test_take_open_error_is_per_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stored reasons are keyed by connection and do not leak across ids."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    mgr = SessionManager(config_store=store)
    monkeypatch.setattr(
        mgr._secret_resolver, "resolve_connection_secrets", lambda c: ResolvedSecrets()
    )

    a = Connection(id=uuid.uuid4().hex, name="a", type=ConnectionType.VNC, host="h")
    b = Connection(id=uuid.uuid4().hex, name="b", type=ConnectionType.VNC, host="h")
    cmd = SimpleNamespace(argv=["pac-no-such-client-xyz"], env={}, cwd=None)

    mgr._open_external_connection(a, cmd, None, store, None)
    mgr._open_external_connection(b, cmd, None, store, None)

    assert mgr.take_open_error(a.id) is not None
    assert mgr.take_open_error(b.id) is not None
    # Each is consumed exactly once.
    assert mgr.take_open_error(a.id) is None
    assert mgr.take_open_error(b.id) is None
    assert mgr.take_open_error(uuid.uuid4().hex) is None
