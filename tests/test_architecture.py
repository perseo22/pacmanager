"""Architecture guards for layering and the public module map (P0-07).

Imports are inspected as ASTs rather than executed, so these tests run in the
GTK-free unit environment and cannot be fooled by conditional imports inside
functions. Plan §4.3 defines the layers:

- ``core``, ``secrets``, and ``backends/protocol.py`` must stay GTK-free.
- ``ui`` must not import the session backend executable.
- Every public module in the §4.3 map exists.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPO_ROOT / "src" / "pac_manager"

GTK_FREE_PATHS = (
    "core",
    "secrets/base.py",
    "secrets/memory_store.py",
    "secrets/service.py",
    "backends/protocol.py",
)
SESSION_BACKEND_MODULE = "backends.session_backend"

# Plan §4.3 (module responsibilities). Modules owned by later milestones are
# present as docstring-only placeholders so the guard is active from day one.
PUBLIC_MODULES = (
    "core/model.py",
    "core/config.py",
    "core/tree.py",
    "core/variables.py",
    "core/commands.py",
    "core/expect.py",
    "backends/session_backend.py",
    "backends/client.py",
    "ui/pane.py",
    "ui/terminal.py",
    "app.py",
)


@dataclass(frozen=True)
class ImportRef:
    """A single imported module name and the line it appears on."""

    module: str
    line: int


def iter_imports(path: Path) -> Iterator[ImportRef]:
    """Yield every absolute module imported by *path*."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield ImportRef(alias.name, node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield ImportRef(node.module, node.lineno)


def python_files(target: Path) -> list[Path]:
    """Return the Python files for a module path or package directory."""
    if target.is_dir():
        return sorted(target.rglob("*.py"))
    if target.is_file():
        return [target]
    return []


def gtk_imports(files: Iterable[Path]) -> list[tuple[Path, ImportRef]]:
    """Return imports of ``gi``/``gi.repository`` in *files*."""
    return [
        (path, ref)
        for path in files
        for ref in iter_imports(path)
        if ref.module == "gi" or ref.module.startswith("gi.")
    ]


def imports_module(module: str, target: str) -> bool:
    """Return whether *module* is *target* or a submodule of it."""
    return module == target or module.endswith("." + target)


def forbidden_imports(files: Iterable[Path], target: str) -> list[tuple[Path, ImportRef]]:
    """Return imports of *target* (absolute or relative) in *files*."""
    return [
        (path, ref)
        for path in files
        for ref in iter_imports(path)
        if imports_module(ref.module, target)
    ]


def format_offenders(offenders: Iterable[tuple[Path, ImportRef]]) -> str:
    return "\n".join(
        f"{path.relative_to(REPO_ROOT)}:{ref.line}: import {ref.module}" for path, ref in offenders
    )


@pytest.mark.parametrize("relative", GTK_FREE_PATHS)
def test_gtk_free_layers_do_not_import_gi(relative: str) -> None:
    target = PACKAGE_ROOT / relative
    files = python_files(target)
    assert files, f"no Python sources found for {relative}"

    offenders = gtk_imports(files)
    assert not offenders, format_offenders(offenders)


def test_ui_does_not_import_the_session_backend() -> None:
    files = python_files(PACKAGE_ROOT / "ui")
    assert files

    offenders = forbidden_imports(files, SESSION_BACKEND_MODULE)
    assert not offenders, format_offenders(offenders)


@pytest.mark.parametrize("relative", PUBLIC_MODULES)
def test_public_module_exists(relative: str) -> None:
    assert (PACKAGE_ROOT / relative).is_file(), (
        f"{relative} is listed in plan §4.3 but does not exist"
    )


def test_gtk_scanner_flags_violations(tmp_path: Path) -> None:
    module = tmp_path / "bad.py"
    module.write_text(
        "import gi\nfrom gi.repository import Gtk\n",
        encoding="utf-8",
    )

    assert [(ref.module, ref.line) for _, ref in gtk_imports([module])] == [
        ("gi", 1),
        ("gi.repository", 2),
    ]


def test_gtk_scanner_ignores_unrelated_imports(tmp_path: Path) -> None:
    module = tmp_path / "clean.py"
    module.write_text(
        "import logging\nfrom pathlib import Path\nfrom pac_manager import cli\n",
        encoding="utf-8",
    )

    assert gtk_imports([module]) == []


def test_backend_scanner_flags_violations(tmp_path: Path) -> None:
    absolute = tmp_path / "absolute.py"
    absolute.write_text(
        "from pac_manager.backends.session_backend import main\n",
        encoding="utf-8",
    )
    relative = tmp_path / "relative.py"
    relative.write_text(
        "from ..backends.session_backend import main\n",
        encoding="utf-8",
    )

    offenders = forbidden_imports([absolute, relative], SESSION_BACKEND_MODULE)
    assert len(offenders) == 2
