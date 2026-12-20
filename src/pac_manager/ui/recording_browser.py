"""Session recording browser (P3-15).

P3-14 made every terminal session record itself, but there was no way to find
or read a recording: the disposable ones live in ``<state>/session-logs`` and
the kept ones in the configured log folder, and the only integration was
"open the folder" in a file manager. This window lists both, lets the user
filter by name, open one externally, and delete a disposable recording.

The scanning logic is deliberately free of GTK widgets so it can be
unit-tested: :func:`scan_recordings` returns plain :class:`RecordingInfo`
values.
"""

from __future__ import annotations

import contextlib
import logging
import stat as stat_module
import subprocess
import time
from dataclasses import dataclass
from gettext import gettext as _
from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk  # noqa: E402

from pac_manager import constants  # noqa: E402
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

log = logging.getLogger(__name__)

#: Only these are recordings; anything else in the folders is left alone.
RECORDING_SUFFIX = ".log"


@dataclass(frozen=True)
class RecordingInfo:
    """One session recording found on disk."""

    path: Path
    size: int
    modified: float
    #: True for a disposable recording (``<state>/session-logs``), False for a
    #: kept one in the user's log folder.
    scratch: bool
    #: True when a live session is still writing to it.
    active: bool = False

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def folder(self) -> Path:
        return self.path.parent


def human_size(size: int) -> str:
    """Format a byte count the way a file manager would."""
    if size < 1024:
        return _("{size} B").format(size=size)
    value = float(size)
    for unit in ("KiB", "MiB", "GiB"):
        value /= 1024.0
        if value < 1024.0 or unit == "GiB":
            return _("{value:.1f} {unit}").format(value=value, unit=unit)
    return _("{value:.1f} GiB").format(value=value)


def recording_dirs(config_store: ConfigStore | None) -> tuple[Path, Path]:
    """Return ``(kept_dir, scratch_dir)`` for the configured log locations."""
    kept = constants.logs_dir()
    if config_store is not None:
        configured = config_store.config.settings.logging.directory
        if configured:
            kept = Path(configured).expanduser()
    return kept, constants.scratch_logs_dir()


def scan_recordings(
    kept_dir: Path,
    scratch_dir: Path,
    *,
    active_paths: set[str] | None = None,
) -> list[RecordingInfo]:
    """List the recordings in both folders, newest first.

    Missing or unreadable directories are simply skipped: a browser must not
    fail because a folder was removed or is not readable yet.
    """
    active = active_paths or set()
    found: list[RecordingInfo] = []
    for directory, scratch in ((kept_dir, False), (scratch_dir, True)):
        try:
            entries = list(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.name.endswith(RECORDING_SUFFIX):
                continue
            try:
                info = entry.stat()
            except OSError:
                continue
            if not stat_module.S_ISREG(info.st_mode):
                continue
            found.append(
                RecordingInfo(
                    path=entry,
                    size=info.st_size,
                    modified=info.st_mtime,
                    scratch=scratch,
                    active=str(entry) in active,
                )
            )
    found.sort(key=lambda item: item.modified, reverse=True)
    return found


def filter_recordings(recordings: list[RecordingInfo], query: str) -> list[RecordingInfo]:
    """Case-insensitive substring filter on the file name."""
    needle = query.strip().lower()
    if not needle:
        return list(recordings)
    return [item for item in recordings if needle in item.name.lower()]


def active_recording_paths(session_manager: SessionManager | None) -> set[str]:
    """The recording paths a live session is still writing to."""
    if session_manager is None:
        return set()
    paths: set[str] = set()
    with contextlib.suppress(Exception):
        for record in session_manager.get_all_sessions():
            if record.log_path:
                paths.add(str(record.log_path))
    return paths


def open_externally(path: Path) -> bool:
    """Hand *path* to the desktop's default handler. Best effort."""
    try:
        subprocess.Popen(
            ["xdg-open", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        log.warning("could not open %s", path, exc_info=True)
        return False


class RecordingBrowserWindow(Adw.Window):  # type: ignore[misc]
    """Lists the session recordings on disk and acts on them."""

    def __init__(
        self,
        config_store: ConfigStore | None = None,
        session_manager: SessionManager | None = None,
    ) -> None:
        super().__init__()
        self._config_store = config_store
        self._session_manager = session_manager
        self._recordings: list[RecordingInfo] = []

        self.set_title(_("Session Recordings"))
        self.set_default_size(CONTENT_WINDOW_WIDTH, CONTENT_WINDOW_HEIGHT)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)

        self._search = Gtk.SearchEntry()
        set_placeholder(self._search, _("Filter by file name…"))
        # ``changed``, not ``search-changed``: the latter is not emitted when
        # the text is set programmatically, so the list would go stale for
        # anything that is not literally typed (and it is what the tests
        # drive). ``changed`` covers both.
        self._search.connect("changed", lambda _entry: self._render())
        content.append(self._search)

        group = Adw.PreferencesGroup()
        group.set_title(_("Recordings"))
        group.set_description(
            _(
                "Everything a session recorded. Temporary recordings are deleted "
                "when their tab closes and when the application stops."
            )
        )
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        refresh = Gtk.Button()
        refresh.set_icon_name("view-refresh-symbolic")
        refresh.set_tooltip_text(_("Refresh"))
        refresh.connect("clicked", lambda _button: self._refresh())
        header.append(refresh)
        open_folder = Gtk.Button()
        open_folder.set_icon_name("folder-open-symbolic")
        open_folder.set_tooltip_text(_("Open the log folder"))
        open_folder.connect("clicked", lambda _button: self._open_log_folder())
        header.append(open_folder)
        group.set_header_suffix(header)

        self._list = Gtk.ListBox()
        self._list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._list.add_css_class("boxed-list")
        group.add(self._list)
        self._group = group
        content.append(group)

        self._empty = Adw.StatusPage()
        self._empty.set_icon_name("document-text-symbolic")
        self._empty.set_title(_("No recordings"))
        self._empty.set_description(
            _(
                "Session recordings appear here. Kept ones live in your log folder; "
                "temporary ones are removed with their tab."
            )
        )
        self._empty.set_vexpand(True)
        content.append(self._empty)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_child(content)

        wrap_with_headerbar(self, scrolled)
        close_on_escape(self)

        self._refresh()

    # -- listing ---------------------------------------------------------------

    def _refresh(self) -> None:
        kept_dir, scratch_dir = recording_dirs(self._config_store)
        self._recordings = scan_recordings(
            kept_dir,
            scratch_dir,
            active_paths=active_recording_paths(self._session_manager),
        )
        self._render()

    def _render(self) -> None:
        visible = filter_recordings(self._recordings, self._search.get_text())

        child = self._list.get_first_child()
        while child is not None:
            sibling = child.get_next_sibling()
            self._list.remove(child)
            child = sibling

        for info in visible:
            self._list.append(self._build_row(info))

        self._group.set_visible(bool(visible))
        self._empty.set_visible(not visible)

    def _build_row(self, info: RecordingInfo) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_hexpand(True)
        title = Gtk.Label(label=info.name)
        title.set_halign(Gtk.Align.START)
        title.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        title.add_css_class("heading")
        texts.append(title)

        subtitle = Gtk.Label(label=self._describe(info))
        subtitle.set_halign(Gtk.Align.START)
        subtitle.add_css_class("dim-label")
        subtitle.add_css_class("caption")
        texts.append(subtitle)
        box.append(texts)

        open_button = Gtk.Button()
        open_button.set_icon_name("document-open-symbolic")
        open_button.set_tooltip_text(_("Open"))
        open_button.connect("clicked", lambda _b, target=info: open_externally(target.path))
        box.append(open_button)

        if info.scratch:
            delete_button = Gtk.Button()
            delete_button.set_icon_name("user-trash-symbolic")
            delete_button.set_tooltip_text(_("Delete this recording"))
            delete_button.add_css_class("flat")
            delete_button.connect("clicked", lambda _b, target=info: self._delete_recording(target))
            box.append(delete_button)

        row.set_child(box)
        return row

    def _describe(self, info: RecordingInfo) -> str:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(info.modified))
        where = _("Temporary") if info.scratch else _("Saved")
        state = _(" — in progress") if info.active else ""
        return _("{where} · {size} · {modified}{state}").format(
            where=where, size=human_size(info.size), modified=stamp, state=state
        )

    # -- actions ---------------------------------------------------------------

    def _open_log_folder(self) -> None:
        kept_dir, _scratch = recording_dirs(self._config_store)
        with contextlib.suppress(OSError):
            kept_dir.mkdir(parents=True, exist_ok=True)
        if not open_externally(kept_dir):
            log.info("log folder: %s", kept_dir)

    def _delete_recording(self, info: RecordingInfo) -> None:
        """Delete a disposable recording, after confirming."""
        dialog = alert_dialog(
            _("Delete Recording?"),
            _(
                "Delete {name}? The session keeps recording to the same file "
                "handle, so it will not reappear."
            ).format(name=info.name),
            [("cancel", _("Cancel")), ("delete", _("Delete"))],
            suggested_response="cancel",
            close_response="cancel",
            destructive_response="delete",
        )

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "delete":
                return
            with contextlib.suppress(OSError):
                info.path.unlink()
                log.info("deleted session recording %s", info.path)
            self._refresh()

        dialog.connect("response", on_response)
        dialog.present(self)

    def set_sources(
        self,
        config_store: ConfigStore | None,
        session_manager: SessionManager | None,
    ) -> None:
        """Re-point an already-open window at the current sources."""
        self._config_store = config_store
        self._session_manager = session_manager
        self._refresh()


def show_recording_browser(
    config_store: ConfigStore | None = None,
    session_manager: SessionManager | None = None,
) -> RecordingBrowserWindow:
    """Show the session recording browser, reusing an open one.

    Like the PCC and Pipe Output windows there is exactly one; a second call
    re-points and re-presents the existing window instead of stacking another.
    """
    existing = _existing_window()
    if existing is not None:
        existing.set_sources(config_store, session_manager)
        existing.present()
        return existing

    window = RecordingBrowserWindow(config_store, session_manager)
    window.present()
    return window


def _existing_window() -> RecordingBrowserWindow | None:
    toplevels = Gtk.Window.get_toplevels()
    for index in range(toplevels.get_n_items()):
        item = toplevels.get_item(index)
        if isinstance(item, RecordingBrowserWindow):
            return item
    return None
