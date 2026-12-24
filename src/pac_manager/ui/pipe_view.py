"""Pipe Output window (P7-07).

Provides a window for running local commands and viewing/injecting their output.
Features:
- Command field with variable expansion
- Run async capturing stdout+stderr
- Display exit code, duration
- Cancel (kills process group)
- "Insert into terminal" (default off)
- "Copy", "Save to file"
- Remembers last command per session
"""

from __future__ import annotations

import contextlib
import logging
import os
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from gettext import gettext as _
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")

from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from pac_manager.core.variables import (  # noqa: E402
    ExpansionContext,
    expand,
)
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    alert_dialog,
    close_on_escape,
    wrap_with_headerbar,
)
from pac_manager.ui.widgets import set_placeholder  # noqa: E402

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore
    from pac_manager.sessions import SessionManager
    from pac_manager.ui.terminal import TerminalWidget

log = logging.getLogger(__name__)

# Poll Popen for exit instead of GLib.child_watch_add(): Popen already reaps
# the child, and GLib's child watch racing that waitid() logs "waitid(...)
# failed: No child processes" on modern GLib. Popen stays the sole reaper.
_PROCESS_EXIT_POLL_MS = 25


@dataclass
class PipeResult:
    """Result of a pipe command execution."""

    command: str
    expanded_command: str
    stdout: str
    stderr: str
    exit_code: int | None
    duration_ms: int
    timestamp: datetime = field(default_factory=datetime.now)


class PipeViewWindow(Adw.Window):  # type: ignore[misc]
    """Pipe Output window."""

    def __init__(
        self,
        parent: Gtk.Window,
        session_manager: SessionManager,
        config_store: ConfigStore,
        terminal: TerminalWidget | None = None,
    ) -> None:
        super().__init__()
        self.set_title(_("Pipe Output"))
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)

        self._session_manager = session_manager
        self._config_store = config_store
        self._terminal = terminal
        self._process: subprocess.Popen[bytes] | None = None
        self._exit_timer_id: int | None = None
        self._duration_timer: int | None = None
        self._scroll_source_id: int | None = None
        self._start_time: float = 0.0
        self._cancelled = False
        self._last_command: str = ""

        # Load last command from config
        self._load_last_command()

        self._build_ui()
        close_on_escape(self)
        self._connect_signals()
        self.connect("close-request", self._on_close_request)

    def _build_ui(self) -> None:
        """Build the Pipe Output window UI."""
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.set_margin_top(6)
        main_box.set_margin_bottom(6)
        main_box.set_margin_start(6)
        main_box.set_margin_end(6)

        # Main content area
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_hexpand(True)
        content.set_vexpand(True)
        main_box.append(content)

        # Command entry section
        cmd_section = Adw.PreferencesGroup()
        cmd_section.set_title(_("Command"))
        cmd_section.set_description(_("Enter a local command to execute"))

        self._command_entry = Adw.EntryRow()
        self._command_entry.set_title(_("Command"))
        set_placeholder(self._command_entry, _("e.g., echo hello, ls -la, cat /etc/hosts"))
        self._command_entry.set_text(self._last_command)
        self._command_entry.connect("notify::text", self._on_command_changed)
        cmd_section.add(self._command_entry)

        # Expansion options
        self._expand_vars_switch = Adw.SwitchRow()
        self._expand_vars_switch.set_title(_("Expand Variables"))
        self._expand_vars_switch.set_subtitle(
            # Angle brackets escaped: libadwaita parses row subtitles as markup.
            _("Expand &lt;V:name&gt;, &lt;GV:name&gt;, &lt;ENV:name&gt;, etc. before running")
        )
        self._expand_vars_switch.set_active(True)
        cmd_section.add(self._expand_vars_switch)

        # Stream capture selectors
        self._stdout_switch = Adw.SwitchRow()
        self._stdout_switch.set_title(_("Capture stdout"))
        self._stdout_switch.set_subtitle(_("Show standard output in the output view"))
        self._stdout_switch.set_active(True)
        cmd_section.add(self._stdout_switch)

        self._stderr_switch = Adw.SwitchRow()
        self._stderr_switch.set_title(_("Capture stderr"))
        self._stderr_switch.set_subtitle(_("Show standard error in the output view"))
        self._stderr_switch.set_active(False)
        cmd_section.add(self._stderr_switch)

        content.append(cmd_section)

        # Run/Cancel buttons
        button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        button_box.set_halign(Gtk.Align.END)

        self._run_btn = Gtk.Button(label=_("Run"))
        self._run_btn.add_css_class("pac-primary")
        self._run_btn.connect("clicked", self._on_run_clicked)
        button_box.append(self._run_btn)

        self._cancel_btn = Gtk.Button(label=_("Cancel"))
        self._cancel_btn.set_sensitive(False)
        self._cancel_btn.connect("clicked", self._on_cancel_clicked)
        button_box.append(self._cancel_btn)

        content.append(button_box)

        # Status/Info section
        # Status, duration and exit code share one compact row.
        self._info_group = Adw.PreferencesGroup()
        self._info_group.set_title(_("Execution Info"))
        self._info_group.set_description(_("Status and timing information"))

        self._info_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._info_row.set_margin_top(6)
        self._info_row.set_margin_bottom(6)
        self._info_row.set_margin_start(6)
        self._info_row.set_margin_end(6)

        self._status_label = Gtk.Label()
        self._status_label.set_halign(Gtk.Align.START)
        self._status_label.set_hexpand(True)
        self._info_row.append(self._status_label)

        self._duration_label = Gtk.Label()
        self._duration_label.set_halign(Gtk.Align.CENTER)
        self._duration_label.set_hexpand(True)
        self._info_row.append(self._duration_label)

        self._exit_code_label = Gtk.Label()
        self._exit_code_label.set_halign(Gtk.Align.END)
        self._exit_code_label.set_hexpand(True)
        self._info_row.append(self._exit_code_label)

        self._set_status(_("Ready"))
        self._set_duration_ms(0)
        self._set_exit_code(_("N/A"))
        self._info_group.add(self._info_row)

        content.append(self._info_group)

        # Output section
        output_group = Adw.PreferencesGroup()
        output_group.set_title(_("Output"))
        output_group.set_description(_("Command stdout and stderr"))

        self._output_view = Gtk.TextView()
        self._output_view.set_hexpand(True)
        self._output_view.set_vexpand(True)
        self._output_view.set_editable(False)
        self._output_view.set_cursor_visible(False)
        self._output_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._output_view.set_monospace(True)
        # Tags must be registered before insert_with_tags_by_name() uses them;
        # otherwise stderr output raised "unknown text tag: stderr".
        self._output_view.get_buffer().create_tag("stderr", weight=Pango.Weight.BOLD)

        output_scrolled = Gtk.ScrolledWindow()
        output_scrolled.set_child(self._output_view)
        output_scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        output_scrolled.set_vexpand(True)
        output_scrolled.set_min_content_height(200)
        output_group.add(output_scrolled)

        # Output action buttons
        output_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        output_btns.set_halign(Gtk.Align.END)

        self._insert_btn = Gtk.Button(label=_("Insert into Terminal"))
        self._insert_btn.connect("clicked", self._on_insert_clicked)
        output_btns.append(self._insert_btn)

        copy_btn = Gtk.Button(label=_("Copy"))
        copy_btn.connect("clicked", self._on_copy_clicked)
        output_btns.append(copy_btn)

        save_btn = Gtk.Button(label=_("Save to File"))
        save_btn.connect("clicked", self._on_save_clicked)
        output_btns.append(save_btn)

        clear_btn = Gtk.Button(label=_("Clear"))
        clear_btn.connect("clicked", self._on_clear_clicked)
        output_btns.append(clear_btn)

        # Insert into terminal option (an Adw row: it must live in the
        # group's list box, never in the plain content box).
        self._insert_switch = Adw.SwitchRow()
        self._insert_switch.set_title(_("Insert into Terminal"))
        self._insert_switch.set_subtitle(
            _("Automatically insert output into the focused terminal after execution")
        )
        self._insert_switch.set_active(False)
        output_group.add(self._insert_switch)

        output_group.add(output_btns)
        content.append(output_group)

        # Wrap in our own toast overlay: the pipe window is transient-for no
        # window, so ``get_transient_for()`` is always None and the old
        # feedback-manager lookup silently dropped every toast (the same bug
        # already fixed in pcc.py).
        self._toast_overlay = Adw.ToastOverlay()
        self._toast_overlay.set_child(main_box)
        wrap_with_headerbar(self, self._toast_overlay)

    def _connect_signals(self) -> None:
        """Connect signals."""
        # Enter in the command entry runs the command. Adw.EntryRow emits
        # "entry-activated" for Enter (the inherited "activate" signal never
        # fires from keyboard input).
        self._command_entry.connect("entry-activated", self._on_entry_activated)

    def _on_entry_activated(self, _entry: Adw.EntryRow) -> None:
        """Run the command when Enter is pressed in the command entry."""
        self._on_run_clicked(None)

    def _load_last_command(self) -> None:
        """Load last command from config."""
        if self._config_store and self._config_store.config.settings:
            # Store last command in UI settings
            ui = self._config_store.config.settings.ui
            # Use a generic key for last pipe command
            # We could store per-session, but for simplicity use a global one
            self._last_command = getattr(ui, "last_pipe_command", "")

    def _save_last_command(self, command: str) -> None:
        """Save last command to config."""
        if self._config_store:
            # We'll add this as a transient attribute
            # In a real implementation, this would be in the schema
            self._last_command = command

    def _on_command_changed(self, _entry: Adw.EntryRow, _param: GLib.ParamSpec) -> None:
        """Handle command text change."""
        self._update_run_button_sensitivity()

    def _update_run_button_sensitivity(self) -> None:
        """Update run button sensitivity based on command text."""
        text = self._command_entry.get_text().strip()
        self._run_btn.set_sensitive(bool(text) and self._process is None)

    def _on_run_clicked(self, _btn: Gtk.Button | None) -> None:
        """Handle run button click / Enter in the command entry."""
        if self._process is not None:
            return
        command = self._command_entry.get_text().strip()
        if not command:
            self._show_toast(_("Command is empty"))
            return

        # Expand variables if enabled
        if self._expand_vars_switch.get_active():
            expanded = self._expand_command(command)
        else:
            expanded = command

        self._save_last_command(command)
        self._execute_command(expanded)

    def _expand_command(self, command: str) -> str:
        """Expand variables in the command."""
        if self._config_store is None:
            return command

        # Build expansion context
        variables: dict[str, str] = {}
        globals_dict: dict[str, str] = {}
        for var in self._config_store.config.global_variables:
            globals_dict[var.name] = var.value

        environ = dict(os.environ)
        literals = {
            "UUID": "",
            "TITLE": _("Pipe"),
            "HOST": "",
            "USER": "",
            "TYPE": "pipe",
        }

        ctx = ExpansionContext(
            variables=variables,
            globals=globals_dict,
            environ=environ,
            literals=literals,
            interactive=True,
            cmd_runner=None,
        )

        return expand(command, ctx)

    def _execute_command(self, command: str) -> None:
        """Execute the command asynchronously."""
        self._stop_exit_watch()
        if self._duration_timer is not None:
            GLib.source_remove(self._duration_timer)
            self._duration_timer = None
        self._process = None
        self._cancelled = False
        self._start_time = time.monotonic()

        # Update UI
        self._run_btn.set_sensitive(False)
        self._cancel_btn.set_sensitive(True)
        self._set_status(_("Running..."))
        self._set_duration_ms(0)
        self._set_exit_code(_("Running"))
        self._output_view.get_buffer().set_text("")

        # Parse command (no shell, so we split ourselves)
        try:
            # Use shlex to handle quoted arguments
            argv = shlex.split(command, posix=True)
        except ValueError as e:
            self._show_error(_("Invalid command: {}").format(e))
            self._reset_ui()
            return

        # Capture only the streams the user selected (uncaptured streams go
        # to /dev/null so they neither appear nor block).
        stdout = subprocess.PIPE if self._stdout_switch.get_active() else subprocess.DEVNULL
        stderr = subprocess.PIPE if self._stderr_switch.get_active() else subprocess.DEVNULL

        # Start the process in a new process group
        try:
            self._process = subprocess.Popen(
                argv,
                stdout=stdout,
                stderr=stderr,
                stdin=subprocess.DEVNULL,
                start_new_session=True,  # New process group for killpg
                env=os.environ,
            )
        except Exception as e:
            self._show_error(_("Failed to start command: {}").format(e))
            self._reset_ui()
            return

        # Start reading output
        self._read_output()

        # Start timeout watcher for duration updates
        self._duration_timer = GLib.timeout_add(100, self._update_duration)

    def _read_output(self) -> None:
        """Read stdout and stderr from the process."""
        if not self._process:
            return

        # Read stdout (priority is the second positional argument: PyGObject
        # deprecated the priority-less io_add_watch form)
        if self._process.stdout:
            GLib.io_add_watch(
                self._process.stdout.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IOCondition.IN | GLib.IOCondition.HUP,
                self._on_stdout_ready,
            )

        # Read stderr
        if self._process.stderr:
            GLib.io_add_watch(
                self._process.stderr.fileno(),
                GLib.PRIORITY_DEFAULT,
                GLib.IOCondition.IN | GLib.IOCondition.HUP,
                self._on_stderr_ready,
            )

        # Start polling for process exit (Popen stays the only reaper; see
        # _PROCESS_EXIT_POLL_MS)
        self._start_exit_watch()

    def _start_exit_watch(self) -> None:
        """Start polling the running process for exit."""
        if self._exit_timer_id is None:
            self._exit_timer_id = GLib.timeout_add(_PROCESS_EXIT_POLL_MS, self._poll_process_exit)

    def _stop_exit_watch(self) -> None:
        """Cancel the process-exit poll timer if active."""
        if self._exit_timer_id is not None:
            GLib.source_remove(self._exit_timer_id)
            self._exit_timer_id = None

    def _poll_process_exit(self) -> bool:
        """GLib timeout callback: detect process exit via ``Popen.poll()``."""
        self._exit_timer_id = None
        process = self._process
        if process is None:
            return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]
        code = process.poll()
        if code is None:
            self._exit_timer_id = GLib.timeout_add(_PROCESS_EXIT_POLL_MS, self._poll_process_exit)
            return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]
        self._on_process_exit(process.pid, code)
        return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

    def _on_stdout_ready(self, fd: int, condition: GLib.IOCondition) -> bool:
        """Handle stdout data ready."""
        if not self._process or not self._process.stdout:
            return False

        try:
            data = os.read(fd, 4096)
            if not data:
                return False

            text = data.decode("utf-8", errors="replace")
            self._append_output(text, is_stderr=False)
        except OSError as e:
            if e.errno != 11:  # EAGAIN
                log.error("Error reading stdout: %s", e)
                return False

        return True

    def _on_stderr_ready(self, fd: int, condition: GLib.IOCondition) -> bool:
        """Handle stderr data ready."""
        if not self._process or not self._process.stderr:
            return False

        try:
            data = os.read(fd, 4096)
            if not data:
                return False

            text = data.decode("utf-8", errors="replace")
            self._append_output(text, is_stderr=True)
        except OSError as e:
            if e.errno != 11:  # EAGAIN
                log.error("Error reading stderr: %s", e)
                return False

        return True

    def _on_process_exit(self, pid: int, status: int, user_data: object = None) -> None:
        """Handle process exit (``status`` is ``Popen.returncode``)."""
        self._stop_exit_watch()
        if self._process:
            self._process = None

        # Calculate duration
        duration_ms = int((time.monotonic() - self._start_time) * 1000)

        # Get exit code: Popen returncode is >= 0 for exit status,
        # negative (-signal) when terminated by a signal.
        exit_text = str(status) if status >= 0 else _("Signal {}").format(-status)

        # Status, duration and exit code share one row.
        self._set_status(_("Finished"))
        self._set_duration_ms(duration_ms)
        self._set_exit_code(exit_text)

        # Add completion message to output
        self._append_output(
            _("\n--- Command finished (exit: {}) ---\n").format(exit_text),
            is_stderr=False,
        )

        self._reset_ui()

    def _update_duration(self) -> bool:
        """Update duration display."""
        if self._process is None:
            self._duration_timer = None
            return False

        elapsed_ms = int((time.monotonic() - self._start_time) * 1000)
        self._set_duration_ms(elapsed_ms)
        return True

    def _set_status(self, status: str) -> None:
        """Update the status field in the info row."""
        self._status_label.set_label(_("Status: {}").format(status))

    def _set_duration_ms(self, milliseconds: int) -> None:
        """Update the duration field in the info row."""
        self._duration_label.set_label(_("Duration: {} ms").format(milliseconds))

    def _set_exit_code(self, exit_text: str) -> None:
        """Update the exit-code field in the info row."""
        self._exit_code_label.set_label(_("Exit Code: {}").format(exit_text))

    def _append_output(self, text: str, is_stderr: bool) -> None:
        """Append text to output view."""
        # Remember whether the user was at the bottom before appending. If they
        # scrolled up to read earlier output, new output must not yank them down.
        adj = self._output_view.get_vadjustment()
        was_at_bottom = adj.get_value() + adj.get_page_size() >= adj.get_upper() - 1.0

        buffer = self._output_view.get_buffer()
        end_iter = buffer.get_end_iter()

        if is_stderr:
            # "stderr" tag (bold) is created in _build_ui.
            buffer.insert_with_tags_by_name(end_iter, text, "stderr")
        else:
            buffer.insert(end_iter, text)

        if was_at_bottom:
            self._schedule_scroll_to_bottom()

    def _schedule_scroll_to_bottom(self) -> None:
        """Coalesce auto-scrolls into one idle callback after layout.

        Calling scroll_to_mark() immediately after inserting text runs before
        the new line height is laid out, so the adjustment lags behind and the
        view visibly jitters/blinks near the end of long output.
        """
        if self._scroll_source_id is None:
            self._scroll_source_id = GLib.idle_add(self._scroll_to_bottom)

    def _scroll_to_bottom(self) -> bool:
        """Idle callback: scroll to the current end (layout is up to date)."""
        self._scroll_source_id = None
        adj = self._output_view.get_vadjustment()
        bottom = max(0.0, adj.get_upper() - adj.get_page_size())
        adj.set_value(bottom)
        return GLib.SOURCE_REMOVE  # type: ignore[no-any-return]

    def _cancel_scroll_to_bottom(self) -> None:
        """Cancel a pending auto-scroll idle callback."""
        if self._scroll_source_id is not None:
            GLib.source_remove(self._scroll_source_id)
            self._scroll_source_id = None

    def _on_cancel_clicked(self, _btn: Gtk.Button) -> None:
        """Handle cancel button click."""
        if self._process:
            self._cancelled = True
            self._stop_exit_watch()
            if self._duration_timer is not None:
                GLib.source_remove(self._duration_timer)
                self._duration_timer = None
            # Kill the entire process group
            with contextlib.suppress(OSError, ProcessLookupError):
                os.killpg(os.getpgid(self._process.pid), 9)  # SIGKILL
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                self._process.wait(timeout=1.0)
            self._process = None
            self._append_output(_("\n--- Cancelled by user ---\n"), is_stderr=False)
            # Clear the run-specific labels: _reset_ui() must not do this (it
            # also runs after a normal completion, which has just set them),
            # so cancelling used to leave "Exit Code: Running" and a frozen
            # duration on screen until the next run overwrote them.
            self._set_duration_ms(0)
            self._set_exit_code(_("N/A"))
            self._reset_ui()

    def _on_close_request(self, *_args: object) -> bool:
        """Stop the command and its timers before closing the window."""
        self._stop_exit_watch()
        self._cancel_scroll_to_bottom()
        if self._duration_timer is not None:
            GLib.source_remove(self._duration_timer)
            self._duration_timer = None
        if self._process is not None:
            with contextlib.suppress(OSError, ProcessLookupError):
                os.killpg(os.getpgid(self._process.pid), 9)  # SIGKILL
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                self._process.wait(timeout=1.0)
            self._process = None
        return False  # Allow close

    def _reset_ui(self) -> None:
        """Reset UI to ready state.

        Deliberately does NOT touch the exit-code/duration labels: this also
        runs at the end of a normal completion (``_on_process_exit``), which
        has just set them, and resetting here would wipe the result. The
        cancel path clears them explicitly instead.
        """
        self._run_btn.set_sensitive(True)
        self._cancel_btn.set_sensitive(False)
        self._set_status(_("Ready"))
        self._update_run_button_sensitivity()

    def _on_insert_clicked(self, _btn: Gtk.Button) -> None:
        """Insert output into focused terminal."""
        if self._terminal is None:
            self._show_toast(_("No terminal to insert into"))
            return

        buffer = self._output_view.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        if not text.strip():
            self._show_toast(_("No output to insert"))
            return

        # Insert into terminal
        self._terminal.feed_child(text.encode("utf-8"))
        self._show_toast(_("Output inserted into terminal"))

    def _on_copy_clicked(self, _btn: Gtk.Button) -> None:
        """Copy output to clipboard."""
        buffer = self._output_view.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        if not text:
            self._show_toast(_("No output to copy"))
            return

        clipboard = self.get_clipboard()
        # GTK4 Gdk.Clipboard API: set() (set_text() is GTK3-only).
        clipboard.set(text)
        self._show_toast(_("Output copied to clipboard"))

    def _on_save_clicked(self, _btn: Gtk.Button) -> None:
        """Save output to file."""
        buffer = self._output_view.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)

        if not text:
            self._show_toast(_("No output to save"))
            return

        dialog = Gtk.FileDialog()
        dialog.set_title(_("Save Output"))
        dialog.set_default_name("pipe_output.txt")

        def on_save(dialog: Gtk.FileDialog, result: Gio.Task) -> None:
            try:
                file = dialog.save_finish(result)
                if file:
                    path = file.get_path()
                    if path:
                        with open(path, "w") as f:
                            f.write(text)
                        self._show_toast(_("Output saved to {}").format(path))
            except GLib.Error:
                # save_finish only fails when the dialog was dismissed;
                # cancelling is a normal outcome, not an error popup.
                log.info("Save dialog dismissed by user")

        dialog.save(self, None, on_save)

    def _on_clear_clicked(self, _btn: Gtk.Button) -> None:
        """Clear output."""
        self._cancel_scroll_to_bottom()
        self._output_view.get_buffer().set_text("")
        self._output_view.get_vadjustment().set_value(0.0)

    def _show_toast(self, message: str) -> None:
        """Show a toast message in the pipe window's own overlay.

        The pipe window is transient-for no window, so there is no parent
        feedback manager to borrow; it wraps its content in its own
        ``Adw.ToastOverlay`` (see ``_build_ui``). The old code read
        ``get_transient_for()``, which is always ``None`` here, so every
        toast was silently dropped.
        """
        overlay = getattr(self, "_toast_overlay", None)
        if overlay is None:
            return
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        overlay.add_toast(toast)

    def _show_error(self, message: str) -> None:
        """Show an error dialog."""
        dialog = alert_dialog(
            _("Error"),
            message,
            [("ok", _("OK"))],
            suggested_response="ok",
            close_response="ok",
        )
        dialog.present(self)


def show_pipe_view(
    parent: Gtk.Window,
    session_manager: SessionManager,
    config_store: ConfigStore,
    terminal: TerminalWidget | None = None,
) -> None:
    """Show the Pipe Output window."""
    window = PipeViewWindow(parent, session_manager, config_store, terminal)
    window.present()
