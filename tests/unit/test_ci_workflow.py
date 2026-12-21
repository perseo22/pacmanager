"""Tests for the CI workflow definition (P0-06)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def _workflow() -> dict[str, Any]:
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_workflow_is_valid_yaml_with_expected_jobs() -> None:
    document = _workflow()
    jobs = document["jobs"]
    assert set(jobs) == {"lint", "unit", "gui-smoke"}


def test_unit_matrix_covers_python_3_11_and_3_12() -> None:
    matrix = _workflow()["jobs"]["unit"]["strategy"]["matrix"]
    assert matrix["python-version"] == ["3.11", "3.12"]


def test_lint_job_runs_the_static_gate() -> None:
    steps = _workflow()["jobs"]["lint"]["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    assert "make lint" in commands
    assert "make format-check" in commands
    assert "make typecheck" in commands


def test_gui_job_installs_gtk_and_uses_xvfb() -> None:
    job = _workflow()["jobs"]["gui-smoke"]
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "apt-get install" in commands
    assert "gir1.2-gtk-4.0" in commands
    assert "gir1.2-adw-1" in commands
    assert "gir1.2-gtksource-5" in commands
    assert "xvfb-run -a" in commands
    assert "tests/gui" in commands


def test_pip_is_cached_and_no_secrets_are_used() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "cache: pip" in text or "actions/cache@" in text
    assert "secrets." not in text
