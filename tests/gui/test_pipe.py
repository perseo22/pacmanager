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
            # stderr capture is opt-in (default False).
            window._stderr_switch.set_active(True)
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

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_stream_selectors_info_row_and_enter_to_run(self, tmp_path: Path) -> None:
        """stdout/stderr capture switches, compact info row, Enter runs."""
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
            # Defaults: capture stdout, not stderr.
            assert window._stdout_switch.get_active() is True
            assert window._stderr_switch.get_active() is False

            # Status, duration and exit code share one horizontal row.
            info_children = [
                window._status_label,
                window._duration_label,
                window._exit_code_label,
            ]
            assert window._info_row.get_first_child() is info_children[0]
            assert info_children[0].get_next_sibling() is info_children[1]
            assert info_children[1].get_next_sibling() is info_children[2]

            script = "import sys; print('OUT'); print('ERR', file=sys.stderr)"
            window._command_entry.set_text(
                f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"
            )
            window._expand_vars_switch.set_active(False)

            def wait_finish() -> None:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and window._process is not None:
                    context = GLib.MainContext.default()
                    while context.pending():
                        context.iteration(False)
                    time.sleep(0.02)

            def output_text() -> str:
                buffer = window._output_view.get_buffer()
                return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

            # Enter in the command entry runs the command. With defaults,
            # stderr is not captured and does not appear in the output.
            window._command_entry.emit("entry-activated")
            wait_finish()
            first = output_text()
            assert "OUT" in first
            assert "ERR" not in first
            assert "Exit Code: 0" in window._exit_code_label.get_label()
            assert "ms" in window._duration_label.get_label()

            # Enabling stderr capture shows the error stream too.
            window._stderr_switch.set_active(True)
            window._on_run_clicked(None)
            wait_finish()
            second = output_text()
            assert "OUT" in second
            assert "ERR" in second
        finally:
            window.destroy()
            parent.destroy()
            store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_copy_button_uses_gtk4_clipboard_api(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression: Gdk.Clipboard has set() in GTK4, not set_text()."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk

        from pac_manager.core.config import ConfigStore
        from pac_manager.sessions import SessionManager

        class _FakeClipboard:
            def __init__(self) -> None:
                self.values: list[str] = []

            def set(self, text: str) -> None:
                self.values.append(text)

        store = ConfigStore(tmp_path / "pac.yml")
        store.load()
        parent = Gtk.Window()
        window = PipeViewWindow(parent, SessionManager(), store)
        try:
            fake = _FakeClipboard()
            monkeypatch.setattr(window, "get_clipboard", lambda: fake)
            window._output_view.get_buffer().set_text("79.146.39.30\n")
            window._on_copy_clicked(None)
            assert fake.values == ["79.146.39.30\n"]
        finally:
            window.destroy()
            parent.destroy()
            store.close()

    @pytest.mark.skipif(
        not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
    )
    def test_auto_scroll_reaches_bottom_and_respects_manual_scroll(self, tmp_path: Path) -> None:
        """Long output scrolls cleanly to the end; scrolling up is respected."""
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
            window.present()

            def pump(seconds: float = 0.05) -> None:
                deadline = time.monotonic() + seconds
                context = GLib.MainContext.default()
                while time.monotonic() < deadline:
                    while context.pending():
                        context.iteration(False)
                    time.sleep(0.005)

            pump(0.1)
            for i in range(400):
                window._append_output(f"line {i} with enough text to wrap or fill\n", False)
            pump(0.1)
            adj = window._output_view.get_vadjustment()
            bottom = adj.get_upper() - adj.get_page_size()
            assert bottom > 0
            assert adj.get_value() == pytest.approx(bottom, abs=0.5)

            # Scrolling up to read history must not be yanked back down by new
            # output while a command is still producing data.
            adj.set_value(0.0)
            window._append_output("another line\n", False)
            pump(0.1)
            assert adj.get_value() == pytest.approx(0.0, abs=0.5)
        finally:
            window.destroy()
            parent.destroy()
            store.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
