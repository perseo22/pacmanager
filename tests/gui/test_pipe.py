"""GUI tests for Pipe Output window (P7-07)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from pac_manager.ui.pipe_view import (  # noqa: E402
    PipeResult,
    PipeViewWindow,
)


class TestPipeView:
    """Tests for the Pipe Output window."""

    def test_pipe_result_creation(self) -> None:
        """Test PipeResult creation."""
        from datetime import datetime

        result = PipeResult(
            command="echo hello",
            expanded_command="echo hello",
            stdout="hello\n",
            stderr="",
            exit_code=0,
            duration_ms=100,
            timestamp=datetime.now(),
        )
        assert result.command == "echo hello"
        assert result.expanded_command == "echo hello"
        assert result.stdout == "hello\n"
        assert result.stderr == ""
        assert result.exit_code == 0
        assert result.duration_ms == 100

    def test_pipe_window_creation(self) -> None:
        """Test PipeViewWindow can be instantiated (requires display)."""
        assert PipeViewWindow is not None


class TestPipeFunctionality:
    """Construction tests for the Pipe Output window."""

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_pipe_window_creation(self, tmp_path: Path) -> None:
        """The window constructs without crashing (audit regression guard)."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.sessions import SessionManager

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        window = PipeViewWindow(parent, SessionManager(), store)
        assert window.get_title() == "Pipe Output"
        assert not window.get_modal()
        assert window.get_transient_for() is None
        parent.destroy()
        store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_stderr_output_is_appended_without_error(self, tmp_path: Path) -> None:
        """A command writing to stderr shows it (regression: unknown text tag)."""
        import shlex
        import time

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import GLib, Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.sessions import SessionManager

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        window = PipeViewWindow(parent, SessionManager(), store)
        try:
            script = "import sys; print('OUT'); print('ERR', file=sys.stderr)"
            window._command_entry.set_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
            )
            window._expand_vars_switch.set_active(False)
            window._on_run_clicked(None)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and window._process is not None:
                context = GLib.MainContext.default()
                while context.pending():
                    context.iteration(False)
                time.sleep(0.02)
            buffer = window._output_view.get_buffer()
            text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
            assert "OUT" in text
            assert "ERR" in text
            assert "Command finished" in text
            assert buffer.get_tag_table().lookup("stderr") is not None
        finally:
            window.destroy()
            parent.destroy()
            store.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
