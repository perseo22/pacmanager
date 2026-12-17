"""GUI tests for the multi-source import wizard (ledger D9, phase 1)."""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib  # noqa: E402

from pac_manager.core.config import ConfigStore  # noqa: E402
from pac_manager.core.model import (  # noqa: E402
    Connection,
    ConnectionType,
)
from pac_manager.ui.import_dialog import _SOURCE_DEFS, ImportWizard  # noqa: E402

needs_display = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="GUI tests require DISPLAY or WAYLAND_DISPLAY",
)


@needs_display
def test_wizard_source_picker_lists_phase_one_sources(tmp_path: Path) -> None:
    """The file page offers the approved sources and switching resets the
    selection (a file picked for one source must not leak into another)."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    wizard = ImportWizard(None, store)
    try:
        combo = wizard._source_combo
        assert combo is not None
        assert isinstance(combo, Adw.ComboRow)
        model = combo.get_model()
        assert model is not None
        assert model.get_n_items() == len(_SOURCE_DEFS) == 4

        wizard._legacy_file = Path("something.yml")
        wizard._file_label.set_visible(True)
        wizard._file_next_btn.set_sensitive(True)

        combo.set_selected(1)
        assert wizard._source_id == "ssh_config"
        assert wizard._legacy_file is None
        assert not wizard._file_label.get_visible()
        assert not wizard._file_next_btn.get_sensitive()

        combo.set_selected(3)
        assert wizard._source_id == "putty"
    finally:
        wizard.destroy()


@needs_display
def test_wizard_title_is_source_neutral(tmp_path: Path) -> None:
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    wizard = ImportWizard(None, store)
    try:
        assert wizard.get_title() == "Import Configuration"
    finally:
        wizard.destroy()


@needs_display
def test_wizard_imports_ssh_config_end_to_end(tmp_path: Path) -> None:
    """Switching the source to OpenSSH and importing writes the converted
    connections into the config store (the final import step dispatches
    through the source registry, not the YAML path)."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    src = tmp_path / "ssh_config"
    src.write_text("Host web-01\n  HostName 10.0.0.5\n  User admin\n", encoding="utf-8")

    wizard = ImportWizard(None, store)
    try:
        assert wizard._source_combo is not None
        wizard._source_combo.set_selected(1)
        assert wizard._source_id == "ssh_config"
        wizard._legacy_file = src

        wizard._run_dry_run()  # synchronous; UI updates queue on idle
        for _ in range(20):
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            time.sleep(0.01)
            if wizard._report is not None:
                break
        assert wizard._report is not None
        assert wizard._report.counts["connections"] == 1

        wizard._on_report_import(None)  # type: ignore[arg-type]
        store.load()
        names = [c.name for c in store.config.tree.entities.values() if hasattr(c, "host")]
        assert "web-01" in names
    finally:
        wizard.destroy()


@needs_display
def test_wizard_merges_without_clobbering_existing_config(tmp_path: Path) -> None:
    """The final import merges into the running config (fresh ids) instead
    of overwriting it — the wizard must be safe mid-session."""
    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    existing = Connection(id=uuid.uuid4().hex, name="existing", type=ConnectionType.SSH, host="h")
    store.add_connection(existing)

    src = tmp_path / "ssh_config"
    src.write_text("Host web-01\n  HostName 10.0.0.5\n", encoding="utf-8")

    wizard = ImportWizard(None, store)
    try:
        assert wizard._source_combo is not None
        wizard._source_combo.set_selected(1)
        wizard._legacy_file = src
        wizard._run_dry_run()
        for _ in range(20):
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            time.sleep(0.01)
            if wizard._report is not None:
                break
        wizard._on_report_import(None)  # type: ignore[arg-type]
        names = [e.name for e in store.config.tree.entities.values() if e.kind == "connection"]
        assert "existing" in names, "existing config was clobbered"
        assert "web-01" in names
    finally:
        wizard.destroy()


@needs_display
def test_populate_report_with_warnings_terminates_and_replaces(tmp_path: Path) -> None:
    """Populating the report page with warnings must terminate (the old
    "clear children" loop never removed anything — a fresh Adw.ExpanderRow
    owns an internal child box — and hung the main thread forever) and must
    replace previous content on re-population."""
    import threading

    from pac_manager.importers.report import ImportReport, ImportWarning

    Adw.init()
    store = ConfigStore(tmp_path / "pac.yml")
    store.load()
    wizard = ImportWizard(None, store)
    try:
        report = ImportReport()
        report.add_warning(
            ImportWarning(entity_id=None, entity_name="x", category="type", message="w1")
        )
        doc: dict = {"connections": []}
        for _ in range(2):  # twice: exercises the replacement path
            worker = threading.Thread(target=wizard._populate_report, args=(doc, report))
            worker.start()
            worker.join(5)
            assert not worker.is_alive(), "populate_report hung"

        box = wizard._warnings_expander.get_child()
        assert box is not None
        labels = 0
        child = box.get_first_child()
        while child is not None:
            labels += 1
            child = child.get_next_sibling()
        assert labels == 1, f"expected exactly one warning label, got {labels}"
    finally:
        wizard.destroy()
