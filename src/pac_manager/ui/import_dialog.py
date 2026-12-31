"""Import wizard dialog (P8-07).

Provides a wizard for importing legacy Old PAC Manager 4.x configurations:
- File chooser for selecting the legacy config file
- Dry-run progress (off-thread for big files)
- Report view (counts, warnings expander, failed secrets list)
- Backup notice
- Import/Cancel buttons
- First-run welcome variant
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING, Any

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.importers import konsole_bookmarks, putty, ssh_config  # noqa: E402
from pac_manager.importers.asbru import ImportReport, convert  # noqa: E402
from pac_manager.ui.dialog_utils import (  # noqa: E402
    CONTENT_WINDOW_HEIGHT,
    CONTENT_WINDOW_WIDTH,
    close_on_escape,
    wrap_with_headerbar,
)

if TYPE_CHECKING:
    from pac_manager.core.config import ConfigStore

log = logging.getLogger(__name__)


def _parse_asbru_file(path: Path) -> tuple[dict[str, Any], ImportReport]:
    """Parse an Old PAC Manager 4.x YAML file into a v5 document."""
    import yaml

    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not data:
        raise ValueError("empty or invalid configuration file")
    return convert(data)


def _sniff_asbru(path: Path) -> bool:
    import yaml

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception:
        return False
    return isinstance(data, dict) and ("environments" in data or "defaults" in data)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


#: Import sources offered by the wizard (phase 1, approved 2026-12-17:
#: Old PAC Manager, OpenSSH config, Konsole SSH bookmarks, PuTTY sessions; see
#: ledger decision D9).  ``parse`` maps a file to (v5 document, report),
#: ``sniff`` is a cheap content check for the file label and ``defaults``
#: lists candidate paths for Auto-Detect.
_SOURCE_DEFS: list[dict[str, Any]] = [
    {
        "id": "asbru",
        "label": _("Old PAC Manager 4.x (YAML)"),
        "parse": _parse_asbru_file,
        "sniff": _sniff_asbru,
        "defaults": lambda: [
            Path(GLib.get_home_dir()) / ".config" / "asbru" / "asbru.yml",
            Path(GLib.get_home_dir()) / ".config" / "pac" / "pac.yml",
        ],
    },
    {
        "id": "ssh_config",
        "label": _("OpenSSH config (~/.ssh/config)"),
        "parse": lambda path: ssh_config.convert(_read_text(path)),
        "sniff": lambda path: bool(re.search(r"^\s*Host\s+\S", _read_text(path), re.MULTILINE)),
        "defaults": lambda: [Path(GLib.get_home_dir()) / ".ssh" / "config"],
    },
    {
        "id": "konsole",
        "label": _("Konsole SSH bookmarks"),
        "parse": lambda path: konsole_bookmarks.convert(_read_text(path)),
        "sniff": lambda path: "<xbel" in _read_text(path) or "<bookmark" in _read_text(path),
        "defaults": lambda: [
            Path(GLib.get_home_dir()) / ".local" / "share" / "konsole" / "bookmarks.xml"
        ],
    },
    {
        "id": "putty",
        "label": _("PuTTY sessions (INI)"),
        "parse": lambda path: putty.convert(_read_text(path)),
        "sniff": lambda path: bool(
            re.search(r"^\s*HostName\s*=", _read_text(path), re.MULTILINE | re.IGNORECASE)
        ),
        "defaults": lambda: [
            *sorted((Path(GLib.get_home_dir()) / ".putty" / "sessions").glob("*/config"))[:1],
            Path(GLib.get_home_dir()) / ".putty" / "putty.ini",
        ],
    },
]


@dataclass
class ImportWizardResult:
    """Result of the import wizard."""

    success: bool
    report: ImportReport | None = None
    config_path: Path | None = None


class ImportWizard(Adw.Window):  # type: ignore[misc]
    """Import wizard dialog for legacy Old PAC Manager 4.x configurations."""

    def __init__(
        self,
        parent: Gtk.Window | None = None,
        config_store: ConfigStore | None = None,
        welcome_mode: bool = False,
        on_done: Callable[[ImportWizardResult], None] | None = None,
        open_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._config_store = config_store
        self._welcome_mode = welcome_mode
        self._on_done = on_done
        self._import_thread: threading.Thread | None = None
        self._cancelled = False
        self._report: ImportReport | None = None
        self._legacy_file: Path | None = None
        self._source_id: str = "asbru"
        self._source_combo: Adw.ComboRow | None = None

        self.set_title(_("Import Configuration"))
        # *parent* is accepted for API compatibility. Like the other content
        # windows this is independent (non-modal, not transient): modal or
        # transient title bars lose minimize/maximize in libadwaita.
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)
        self.set_hide_on_close(True)

        self._build_ui()
        close_on_escape(self)
        # P2-16: a file opened from the desktop ("Open with PAC Manager")
        # starts here instead of making the user pick it again.
        if open_path is not None:
            self.preload_file(open_path)

    def preload_file(self, path: Path) -> None:
        """Choose *path* as the import source and validate its format.

        The source is picked by asking each source definition's ``sniff``
        predicate, so an OpenSSH config or a Konsole bookmark file lands on the
        right parser instead of always trying the Old PAC Manager one. Order matters: the
        combo assignment fires ``_on_source_changed``, which clears the file
        selection, so the file is assigned *after* it.
        """
        for index, definition in enumerate(_SOURCE_DEFS):
            sniff = definition.get("sniff")
            if sniff is None:
                continue
            try:
                if not sniff(path):
                    continue
            except Exception:
                log.debug("could not sniff %s as %s", path, definition.get("id"), exc_info=True)
                continue
            if self._source_combo is not None:
                self._source_combo.set_selected(index)
            self._source_id = str(definition["id"])
            break

        self._legacy_file = path
        self._file_label.set_label(str(path))
        self._file_label.set_visible(True)
        self._file_next_btn.set_sensitive(True)
        self._check_legacy_format(path)

    def _build_ui(self) -> None:
        """Build the main UI."""
        # Main container
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Main content area - stack for different pages
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)
        main_box.append(self._stack)

        # Build pages
        self._build_welcome_page()
        self._build_file_page()
        self._build_progress_page()
        self._build_report_page()

        # Set initial page
        if self._welcome_mode:
            self._stack.set_visible_child_name("welcome")
        else:
            self._stack.set_visible_child_name("file")

        # Footer bar with buttons
        self._build_footer()
        wrap_with_headerbar(self, main_box)

    def _build_welcome_page(self) -> None:
        """Build the first-run welcome page."""
        # Content box
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.set_margin_top(48)
        box.set_margin_bottom(48)
        box.set_margin_start(48)
        box.set_margin_end(48)
        box.set_valign(Gtk.Align.CENTER)

        page = Adw.NavigationPage()
        page.set_title(_("Welcome"))
        page.set_child(box)
        self._stack.add_named(page, "welcome")

        # Icon
        icon = Gtk.Image.new_from_icon_name("document-import-symbolic")
        icon.set_pixel_size(96)
        icon.set_halign(Gtk.Align.CENTER)
        box.append(icon)

        # Title
        title = Gtk.Label()
        title.set_markup(
            f"<span size='xx-large' weight='bold'>{_('Welcome to PAC Manager')}</span>"
        )
        title.set_halign(Gtk.Align.CENTER)
        box.append(title)

        # Subtitle
        subtitle = Gtk.Label()
        subtitle.set_markup(
            _(
                "No configuration found. Would you like to import your existing "
                "Old PAC Manager 4.x configuration, or start fresh?"
            )
        )
        subtitle.set_wrap(True)
        subtitle.set_justify(Gtk.Justification.CENTER)
        subtitle.set_max_width_chars(50)
        subtitle.set_halign(Gtk.Align.CENTER)
        subtitle.add_css_class("dim-label")
        box.append(subtitle)

        # Buttons
        btn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        btn_box.set_halign(Gtk.Align.CENTER)
        btn_box.set_margin_top(24)
        box.append(btn_box)

        # Import button
        import_btn = Gtk.Button(label=_("Import from Old PAC Manager"))
        import_btn.add_css_class("pac-primary")
        import_btn.set_size_request(280, 48)
        import_btn.connect("clicked", self._on_welcome_import)
        btn_box.append(import_btn)

        # Start fresh button
        fresh_btn = Gtk.Button(label=_("Start Fresh"))
        fresh_btn.set_size_request(280, 48)
        fresh_btn.connect("clicked", self._on_welcome_fresh)
        btn_box.append(fresh_btn)

        # Open file button
        open_btn = Gtk.Button(label=_("Open Config File"))
        open_btn.set_size_request(280, 48)
        open_btn.connect("clicked", self._on_welcome_open)
        btn_box.append(open_btn)

    def _build_file_page(self) -> None:
        """Build the file selection page."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)
        box.set_valign(Gtk.Align.CENTER)

        page = Adw.NavigationPage()
        page.set_title(_("Import Configuration"))
        page.set_child(box)
        self._stack.add_named(page, "file")

        # Title
        title = Gtk.Label()
        title.set_markup(f"<span size='x-large' weight='bold'>{_('Import Configuration')}</span>")
        title.set_halign(Gtk.Align.CENTER)
        box.append(title)

        # Source picker (which tool's configuration is imported)
        source_group = Adw.PreferencesGroup()
        source_group.set_title(_("Import from"))
        self._source_combo = Adw.ComboRow.new()
        self._source_combo.set_title(_("Source"))
        self._source_combo.set_model(Gtk.StringList.new([d["label"] for d in _SOURCE_DEFS]))
        self._source_combo.set_selected(0)
        self._source_combo.connect("notify::selected", self._on_source_changed)
        source_group.add(self._source_combo)
        box.append(source_group)

        # Description
        desc = Gtk.Label()
        desc.set_markup(
            _(
                "Select the configuration file to import. The importer performs a "
                "dry-run first to show you what will be imported."
            )
        )
        desc.set_wrap(True)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.set_max_width_chars(55)
        desc.set_halign(Gtk.Align.CENTER)
        desc.add_css_class("dim-label")
        box.append(desc)

        # File chooser
        self._file_button = Gtk.Button(label=_("Select Configuration File"))
        self._file_button.add_css_class("pac-primary")
        self._file_button.set_size_request(300, 48)
        self._file_button.connect("clicked", self._on_select_file)
        box.append(self._file_button)

        # Selected file label
        self._file_label = Gtk.Label()
        self._file_label.set_visible(False)
        self._file_label.set_halign(Gtk.Align.CENTER)
        self._file_label.add_css_class("dim-label")
        box.append(self._file_label)

        # Detect legacy config automatically
        auto_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        auto_box.set_halign(Gtk.Align.CENTER)
        box.append(auto_box)

        auto_btn = Gtk.Button(label=_("Auto-Detect"))
        auto_btn.connect("clicked", self._on_auto_detect)
        auto_box.append(auto_btn)

        # Next button
        self._file_next_btn = Gtk.Button(label=_("Next"))
        self._file_next_btn.add_css_class("pac-primary")
        self._file_next_btn.set_sensitive(False)
        self._file_next_btn.set_size_request(120, 40)
        self._file_next_btn.connect("clicked", self._on_file_next)
        box.append(self._file_next_btn)

    def _build_progress_page(self) -> None:
        """Build the dry-run progress page."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.set_margin_top(48)
        box.set_margin_bottom(48)
        box.set_margin_start(48)
        box.set_margin_end(48)
        box.set_valign(Gtk.Align.CENTER)

        page = Adw.NavigationPage()
        page.set_title(_("Analyzing Configuration"))
        page.set_child(box)
        self._stack.add_named(page, "progress")

        # Spinner
        self._spinner = Gtk.Spinner()
        self._spinner.set_size_request(48, 48)
        self._spinner.set_halign(Gtk.Align.CENTER)
        self._spinner.start()
        box.append(self._spinner)

        # Title
        title = Gtk.Label()
        title.set_markup(
            f"<span size='x-large' weight='bold'>{_('Analyzing Configuration')}</span>"
        )
        title.set_halign(Gtk.Align.CENTER)
        box.append(title)

        # Subtitle
        self._progress_label = Gtk.Label()
        self._progress_label.set_label(_("Performing dry-run analysis..."))
        self._progress_label.set_halign(Gtk.Align.CENTER)
        self._progress_label.add_css_class("dim-label")
        box.append(self._progress_label)

        # Progress bar
        self._progress_bar = Gtk.ProgressBar()
        self._progress_bar.set_pulse_step(0.1)
        self._progress_bar.set_show_text(False)
        box.append(self._progress_bar)

        # Cancel button
        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", self._on_cancel_import)
        box.append(cancel_btn)

    def _build_report_page(self) -> None:
        """Build the import report page."""
        # Scrolled window for report
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        scrolled.set_hexpand(True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)
        scrolled.set_child(box)

        page = Adw.NavigationPage()
        page.set_title(_("Import Report"))
        page.set_child(scrolled)
        self._stack.add_named(page, "report")

        # Header
        header_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header_box.set_halign(Gtk.Align.CENTER)
        box.append(header_box)

        self._report_icon = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
        self._report_icon.set_pixel_size(48)
        header_box.append(self._report_icon)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        header_box.append(title_box)

        self._report_title = Gtk.Label()
        self._report_title.set_markup(
            f"<span size='x-large' weight='bold'>{_('Import Ready')}</span>"
        )
        self._report_title.set_halign(Gtk.Align.START)
        title_box.append(self._report_title)

        self._report_subtitle = Gtk.Label()
        self._report_subtitle.set_label(_("Review the import summary below"))
        self._report_subtitle.set_halign(Gtk.Align.START)
        self._report_subtitle.add_css_class("dim-label")
        title_box.append(self._report_subtitle)

        # Summary grid
        self._summary_grid = Gtk.Grid()
        self._summary_grid.set_row_spacing(8)
        self._summary_grid.set_column_spacing(16)
        self._summary_grid.set_margin_top(16)
        self._summary_grid.set_margin_start(12)
        self._summary_grid.set_margin_end(12)
        box.append(self._summary_grid)

        # Warnings / failed secrets expanders. Adw.ExpanderRow is a
        # GtkListBoxRow subclass and must live inside a ListBox — bare rows
        # in a plain box misrender and warn at startup.
        expander_list = Gtk.ListBox()
        expander_list.set_selection_mode(Gtk.SelectionMode.NONE)

        self._warnings_expander = Adw.ExpanderRow.new()
        self._warnings_expander.set_title(_("Warnings"))
        self._warnings_expander.set_subtitle(_("Click to expand"))
        self._warnings_expander.set_enable_expansion(True)
        self._warnings_expander.set_expanded(False)
        expander_list.append(self._warnings_expander)

        self._secrets_expander = Adw.ExpanderRow.new()
        self._secrets_expander.set_title(_("Failed Secrets"))
        self._secrets_expander.set_subtitle(_("Click to expand"))
        self._secrets_expander.set_enable_expansion(True)
        self._secrets_expander.set_expanded(False)
        expander_list.append(self._secrets_expander)

        box.append(expander_list)

        # Backup notice
        self._backup_notice = Adw.Banner.new(_("Backup Created"))
        self._backup_notice.set_revealed(True)
        box.append(self._backup_notice)

        # Buttons
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        btn_box.set_halign(Gtk.Align.END)
        btn_box.set_margin_top(16)
        box.append(btn_box)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.connect("clicked", self._on_report_cancel)
        btn_box.append(cancel_btn)

        self._import_btn = Gtk.Button(label=_("Import"))
        self._import_btn.add_css_class("pac-primary")
        self._import_btn.connect("clicked", self._on_report_import)
        btn_box.append(self._import_btn)

    def _build_footer(self) -> None:
        """Build the footer bar (only for non-welcome pages)."""
        # Footer is handled per-page in this design

    def _call_done_callback(self, result: ImportWizardResult) -> None:
        """Call the done callback if set."""
        if self._on_done:
            try:
                self._on_done(result)
            except Exception:
                log.exception("Error in import wizard done callback")

    # -----------------------------------------------------------------------
    # Event handlers
    # -----------------------------------------------------------------------

    def _on_welcome_import(self, _btn: Gtk.Button) -> None:
        """Handle 'Import from Old PAC Manager' button on welcome page."""
        self._stack.set_visible_child_name("file")

    def _on_welcome_fresh(self, _btn: Gtk.Button) -> None:
        """Handle 'Start Fresh' button on welcome page."""
        self._call_done_callback(ImportWizardResult(success=False))
        self.close()

    def _on_welcome_open(self, _btn: Gtk.Button) -> None:
        """Handle 'Open Config File' button on welcome page."""
        self._stack.set_visible_child_name("file")

    def _on_select_file(self, _btn: Gtk.Button) -> None:
        """Handle file selection button click."""
        dialog = Gtk.FileDialog.new()
        dialog.set_title(_("Select Configuration File"))

        # Add filters
        filters = Gtk.FileFilter.new()
        filters.set_name(_("YAML Files"))
        filters.add_pattern("*.yml")
        filters.add_pattern("*.yaml")
        dialog.add_filter(filters)

        all_filter = Gtk.FileFilter.new()
        all_filter.set_name(_("All Files"))
        all_filter.add_pattern("*")
        dialog.add_filter(all_filter)

        # Set default folder to common locations
        GLib.get_home_dir()
        old_pac_path = Path(GLib.get_home_dir()) / ".config" / "asbru"
        if old_pac_path.exists():
            dialog.set_initial_folder(Gio.File.new_for_path(str(old_pac_path)))

        dialog.open(self, None, self._on_file_selected)

    def _source_def(self) -> dict[str, Any]:
        """The active source definition from :data:`_SOURCE_DEFS`."""
        for definition in _SOURCE_DEFS:
            if definition["id"] == self._source_id:
                return definition
        return _SOURCE_DEFS[0]

    def _on_source_changed(self, _combo: Adw.ComboRow, _param: Any) -> None:
        """Switch import source; the previous file selection no longer applies."""
        index = self._source_combo.get_selected() if self._source_combo else 0
        if 0 <= index < len(_SOURCE_DEFS):
            self._source_id = _SOURCE_DEFS[index]["id"]
        self._legacy_file = None
        self._file_label.set_visible(False)
        self._file_next_btn.set_sensitive(False)

    def _on_file_selected(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        """Handle file selection result."""
        try:
            file = dialog.open_finish(result)
            if file:
                path = file.get_path()
                if path:
                    self._legacy_file = Path(path)
                    self._file_label.set_label(str(self._legacy_file))
                    self._file_label.set_visible(True)
                    self._file_next_btn.set_sensitive(True)

                    # Quick check if it's a legacy format
                    self._check_legacy_format(self._legacy_file)
        except GLib.Error as e:
            log.warning("File selection cancelled or failed: %s", e)

    def _check_legacy_format(self, path: Path) -> None:
        """Quick check if file looks like a legacy format."""
        try:
            import yaml

            with open(path) as f:
                data = yaml.safe_load(f)
            if data and isinstance(data, dict) and ("environments" in data or "defaults" in data):
                self._file_label.add_css_class("success")
                self._file_label.set_label(f"{path.name} ✓")
            else:
                self._file_label.add_css_class("warning")
                self._file_label.set_label(f"{path.name} ⚠")
        except Exception:
            self._file_label.add_css_class("warning")
            self._file_label.set_label(f"{path.name} ⚠")

    def _on_auto_detect(self, _btn: Gtk.Button) -> None:
        """Auto-detect the configuration file of the selected source."""
        for path in self._source_def()["defaults"]():
            if path.exists():
                self._legacy_file = path
                self._file_label.set_label(str(path))
                self._file_label.set_visible(True)
                self._file_next_btn.set_sensitive(True)
                self._check_legacy_format(path)
                return

        # If not found, show message
        self._file_label.set_label(_("No configuration found for this source"))
        self._file_label.set_visible(True)

    def _on_file_next(self, _btn: Gtk.Button) -> None:
        """Handle Next button on file page - start dry-run."""
        if not self._legacy_file:
            return

        self._stack.set_visible_child_name("progress")
        self._cancelled = False
        self._start_dry_run()

    def _start_dry_run(self) -> None:
        """Start the dry-run analysis in a background thread."""
        self._import_thread = threading.Thread(target=self._run_dry_run, daemon=True)
        self._import_thread.start()
        # Pulse the progress bar
        GLib.timeout_add(100, self._pulse_progress)

    def _pulse_progress(self) -> bool:
        """Pulse the progress bar while analysis is running."""
        if self._import_thread and self._import_thread.is_alive():
            self._progress_bar.pulse()
            return True  # Continue
        return False  # Stop

    def _run_dry_run(self) -> None:
        """Run the dry-run analysis in background thread."""
        try:
            if not self._legacy_file:
                return

            # Run the selected source's converter (dry-run)
            config, report = self._source_def()["parse"](self._legacy_file)
            self._report = report

            # Update UI on main thread
            GLib.idle_add(self._on_dry_run_complete, config, report)

        except Exception as e:
            log.exception("Dry-run failed")
            GLib.idle_add(self._on_dry_run_failed, str(e))

    def _on_dry_run_complete(self, config: dict[str, Any], report: ImportReport) -> None:
        """Handle successful dry-run completion."""
        self._stack.set_visible_child_name("report")
        self._populate_report(config, report)

    def _on_dry_run_failed(self, error: str) -> None:
        """Handle dry-run failure."""
        self._stack.set_visible_child_name("file")
        # Show error dialog

        # We need access to the window's feedback manager
        # For now, show a simple error
        dialog = Adw.AlertDialog.new(
            _("Import Failed"), _("Failed to analyze configuration: {error}").format(error=error)
        )
        dialog.add_response("ok", _("OK"))
        dialog.present(self)

    def _populate_report(self, config: dict[str, Any], report: ImportReport) -> None:
        """Populate the report page with import summary."""
        # Update title based on success
        if report.counts.get("secrets_failed", 0) > 0:
            self._report_icon.set_from_icon_name("dialog-warning-symbolic")
            self._report_title.set_markup(
                f"<span size='x-large' weight='bold'>{_('Import Ready (with issues)')}</span>"
            )
            self._report_subtitle.set_label(_("Some secrets could not be recovered"))
        else:
            self._report_icon.set_from_icon_name("dialog-information-symbolic")
            self._report_title.set_markup(
                f"<span size='x-large' weight='bold'>{_('Import Ready')}</span>"
            )
            self._report_subtitle.set_label(_("Everything looks good"))

        # Clear existing summary
        self._clear_summary()

        # Add summary rows
        counts = report.counts
        summary_items = [
            (_("Connections"), str(counts.get("connections", 0))),
            (_("Groups"), str(counts.get("groups", 0))),
            (_("Clusters"), str(counts.get("clusters", 0))),
            (_("Variables"), str(counts.get("variables", 0))),
            (_("Macros"), str(counts.get("macros", 0))),
            (_("Secrets Recovered"), str(counts.get("secrets_recovered", 0))),
            (_("Secrets Failed"), str(counts.get("secrets_failed", 0))),
        ]

        for i, (label, value) in enumerate(summary_items):
            label_widget = Gtk.Label()
            label_widget.set_markup(f"<b>{label}:</b>")
            label_widget.set_halign(Gtk.Align.START)
            label_widget.set_margin_start(12)
            label_widget.set_margin_top(4)
            label_widget.set_margin_bottom(4)
            self._summary_grid.attach(label_widget, 0, i, 1, 1)

            value_widget = Gtk.Label()
            value_widget.set_label(value)
            value_widget.set_halign(Gtk.Align.END)
            value_widget.set_margin_end(12)
            value_widget.set_margin_top(4)
            value_widget.set_margin_bottom(4)
            value_widget.set_selectable(True)
            self._summary_grid.attach(value_widget, 1, i, 1, 1)

        # Dropped features
        if report.dropped_features:
            dropped_label = Gtk.Label()
            dropped_label.set_markup(f"<b>{_('Dropped Features:')}</b>")
            dropped_label.set_halign(Gtk.Align.START)
            dropped_label.set_margin_start(12)
            dropped_label.set_margin_top(8)
            self._summary_grid.attach(dropped_label, 0, len(summary_items), 2, 1)

            for i, feature in enumerate(report.dropped_features):
                feature_widget = Gtk.Label()
                feature_widget.set_label(f"  • {feature}")
                feature_widget.set_halign(Gtk.Align.START)
                feature_widget.set_margin_start(24)
                feature_widget.set_margin_top(2)
                feature_widget.set_margin_bottom(2)
                feature_widget.add_css_class("dim-label")
                self._summary_grid.attach(feature_widget, 0, len(summary_items) + 1 + i, 2, 1)

        # Warnings
        if report.warnings:
            self._warnings_expander.set_visible(True)
            # A fresh Adw.ExpanderRow already owns an internal child box, so
            # "clear children" must not loop on get_child(): the old loop
            # never removed anything and hung the main thread forever
            # (desktop report 2026-12-17: wizard frozen on
            # "Analyzing Configuration" whenever warnings existed).
            self._warnings_expander.set_child(None)

            # Add warning list
            warning_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            warning_box.set_margin_top(8)
            warning_box.set_margin_bottom(8)
            warning_box.set_margin_start(12)
            warning_box.set_margin_end(12)

            for warning in report.warnings:
                w_label = Gtk.Label()
                w_label.set_markup(f"<b>{warning.category}:</b> {warning.message}")
                w_label.set_halign(Gtk.Align.START)
                w_label.set_wrap(True)
                w_label.set_wrap_mode(3)  # WORD_CHAR
                w_label.set_max_width_chars(60)
                w_label.set_margin_top(4)
                w_label.set_margin_bottom(4)
                w_label.set_selectable(True)
                warning_box.append(w_label)

            self._warnings_expander.set_child(warning_box)
        else:
            self._warnings_expander.set_visible(False)

        # Failed secrets
        if report.counts.get("secrets_failed", 0) > 0:
            self._secrets_expander.set_visible(True)
            # Add failed secrets list
            secrets_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            secrets_box.set_margin_top(8)
            secrets_box.set_margin_bottom(8)
            secrets_box.set_margin_start(12)
            secrets_box.set_margin_end(12)

            s_label = Gtk.Label()
            s_label.set_label(_("The following secrets could not be decrypted:"))
            s_label.set_halign(Gtk.Align.START)
            s_label.set_margin_bottom(8)
            secrets_box.append(s_label)

            for warning in report.warnings:
                if warning.category == "secret":
                    w_label = Gtk.Label()
                    w_label.set_markup(f"• {warning.message}")
                    w_label.set_halign(Gtk.Align.START)
                    w_label.set_wrap(True)
                    w_label.set_wrap_mode(3)
                    w_label.set_max_width_chars(60)
                    w_label.set_margin_top(2)
                    w_label.set_margin_bottom(2)
                    w_label.set_selectable(True)
                    secrets_box.append(w_label)

            self._secrets_expander.set_child(secrets_box)
        else:
            self._secrets_expander.set_visible(False)

        # Backup notice
        config_path = Path(self._config_store.path) if self._config_store else None
        if config_path and config_path.exists():
            self._backup_notice.set_title(_("Backup Will Be Created"))
            self._backup_notice.set_revealed(True)
        else:
            self._backup_notice.set_revealed(False)

    def _clear_summary(self) -> None:
        """Clear the summary grid."""
        child = self._summary_grid.get_first_child()
        while child:
            self._summary_grid.remove(child)
            child = self._summary_grid.get_first_child()

    def _on_cancel_import(self, _btn: Gtk.Button) -> None:
        """Handle cancel during import."""
        self._cancelled = True
        if self._import_thread and self._import_thread.is_alive():
            self._import_thread.join(timeout=1.0)
        self._stack.set_visible_child_name("file")
        self._call_done_callback(ImportWizardResult(success=False))

    def _on_report_cancel(self, _btn: Gtk.Button) -> None:
        """Handle cancel on report page."""
        self._call_done_callback(ImportWizardResult(success=False))
        self.close()

    def _on_report_import(self, _btn: Gtk.Button) -> None:
        """Handle Import button on report page - perform actual import."""
        if not self._legacy_file or not self._report:
            return

        # Create backup
        if self._config_store and self._config_store.path.exists():
            backup_path = self._config_store.path.with_suffix(".yml.bak")
            try:
                import shutil

                shutil.copy2(self._config_store.path, backup_path)
            except Exception as e:
                log.warning("Failed to create backup: %s", e)

        # Run actual import (not dry-run)
        # The source's parse function already does the full conversion; the
        # converted document is then MERGED into the running config (fresh
        # ids) instead of overwriting it — the wizard must be safe to use
        # mid-session, not only on first run.
        if self._config_store is None:
            self._on_dry_run_failed(_("No configuration store available to import into"))
            return

        try:
            config, report = self._source_def()["parse"](self._legacy_file)

            from tempfile import NamedTemporaryFile

            from pac_manager.core.schema import serialize_document

            text, _warnings = serialize_document(config)
            with NamedTemporaryFile("w", suffix=".yml", delete=False, encoding="utf-8") as tmp_file:
                tmp_file.write(text)
                tmp_path = Path(tmp_file.name)
            try:
                merge_report = self._config_store.import_subtree(tmp_path, None)
            finally:
                tmp_path.unlink(missing_ok=True)
            # Recovered secrets are keyed by the NEW store ids: re-key them
            # through the merge's id map before storing.
            self._persist_recovered_secrets(report, merge_report)
            self._config_store.save()
            log.info("Imported %d item(s) from %s", len(merge_report.imported), self._legacy_file)

            # Show success and close
            self._show_success_toast()
            self._call_done_callback(
                ImportWizardResult(
                    success=True,
                    config_path=self._config_store.path,
                )
            )
            self.close()

        except Exception as e:
            log.exception("Import failed")
            dialog = Adw.AlertDialog.new(
                _("Import Failed"),
                _("Failed to import configuration: {error}").format(error=str(e)),
            )
            dialog.add_response("ok", _("OK"))
            dialog.present(self)

    def _persist_recovered_secrets(self, report: Any, merge_report: Any) -> None:
        """Write import-recovered legacy secrets into the secret store.

        The v5 document never carries plaintext secrets; the wizard is the
        only place that can store them, keyed by the NEW connection ids the
        converter generated. Without this, imported password connections
        stall at the ssh password prompt with nothing to inject.
        """
        if not getattr(report, "recovered_secrets", None) or self._config_store is None:
            return
        from pac_manager.secrets import get_secret_store

        # Same store the session resolver reads from (config backend), NOT
        # the SecretService singleton: auto-detection would happily pick
        # libsecret/keepass/memory and the secrets would never be found.
        backend = self._config_store.config.settings.secrets.backend
        name = getattr(backend, "value", backend)
        try:
            if name == "encrypted":
                store = get_secret_store(name, path=self._config_store.path.parent / "secrets.enc")
            else:
                store = get_secret_store(name)
        except Exception:
            log.warning("Secret store unavailable; recovered secrets not stored")
            return
        for doc_id, secrets in report.recovered_secrets.items():
            entity_id = merge_report.id_map.get(doc_id, doc_id)
            for secret_name in ("password", "key_passphrase"):
                value = secrets.get(secret_name)
                if not value:
                    continue
                try:
                    store.set(f"pac-manager/{entity_id}/{secret_name}", value)
                except Exception:
                    log.warning("Could not store recovered %s for %s", secret_name, entity_id)

    def _show_success_toast(self) -> None:
        """Show success toast (requires access to main window's feedback manager)."""
        # The toast overlay is on the main window, we can't easily access it from here
        # For now, just log
        log.info("Import completed successfully")


def show_import_dialog(
    parent: Gtk.Window | None = None,
    config_store: ConfigStore | None = None,
    welcome_mode: bool = False,
    on_done: Callable[[ImportWizardResult], None] | None = None,
    open_path: Path | None = None,
) -> None:
    """Show the import wizard dialog.

    *open_path* pre-selects a file (P2-16: a connection file opened from the
    desktop), so the user lands on the dry-run page instead of re-picking it.
    """
    dialog = ImportWizard(
        parent=parent,
        config_store=config_store,
        welcome_mode=welcome_mode,
        on_done=on_done,
        open_path=open_path,
    )
    dialog.present()


__all__ = [
    "ImportWizard",
    "ImportWizardResult",
    "show_import_dialog",
]
