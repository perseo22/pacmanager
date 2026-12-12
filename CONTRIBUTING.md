# Contributing

PAC Manager 5.0.0 is a GTK4/libadwaita/VTE rewrite in Python 3.11+. This file
covers the local workflow. Scope and task order come from
[`../PAC-Manager-5.0.0-PLAN.md`](../PAC-Manager-5.0.0-PLAN.md); live status
comes from [`../PAC-Manager-5.0.0-PROGRESS.md`](../PAC-Manager-5.0.0-PROGRESS.md).

## Set up

```sh
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
make check
```

`--system-site-packages` is required so PyGObject and the GTK/libadwaita/VTE
typelibs are visible. PyYAML and the development tools are installed into the
virtualenv. `.venv/` is ignored by git.

## Branching and commits

- `main` is the integration branch.
- Work happens on a short-lived branch or directly on `main` for small tasks;
  never rewrite published history.
- One task per commit series. Commit messages start with the task ID:

  ```text
  P3-04: implement SplitController.rotate()

  - what changed and why
  - tests added
  ```

- Commit only a green tree. `make check` must pass first.
- Do not commit `.venv/`, build output, coverage data, caches, secrets, or
  generated fixtures.
- Never commit credentials or plaintext secrets. Logs and configs may contain
  personal data; scrub them before attaching them to a report.

## Definition of done

A task is complete when:

- [ ] It implements the acceptance criteria in plan §14.
- [ ] Logic has unit tests; process boundaries have integration tests.
- [ ] `make check` passes.
- [ ] The feature was exercised manually and the steps are in the ledger.
- [ ] Public classes and functions have docstrings.
- [ ] User-visible strings are wrapped for translation.
- [ ] Schema changes include a migration and fixtures.
- [ ] The ledger records the task as `done` with the commit sha and evidence.
- [ ] The working tree is committed and clean.

## Quality gates

```sh
make check        # ruff check, ruff format --check, mypy, pytest
make test         # pytest
make test-cov     # coverage
make fmt          # format and autofix
```

GUI tests:

```sh
pytest tests/gui
xvfb-run -a pytest tests/gui     # headless, as CI does
```

They skip when `DISPLAY` and `WAYLAND_DISPLAY` are both unset. CI runs them
under `dbus-run-session` with `GSK_RENDERER=cairo` on Xvfb.

## Tests

- `tests/unit/` must stay GTK-free and display-free.
- `tests/gui/` covers window construction and interaction.
- `tests/test_architecture.py` enforces layering; do not weaken it to land a
  change. If a new module belongs in plan §4.3, add it there too.
- Use `tmp_path` and the XDG-isolating fixtures from `tests/conftest.py`;
  never touch the real user config or state.
- No network access in tests. No sleeps longer than a few milliseconds, and
  never to "wait for" UI state.

## Style

- Ruff formats and lints; mypy checks types. Follow the surrounding code.
- Use `logging`, never `print()`, in application code.
- Keep `pac_manager/core` free of `gi`.
- UI text is translatable from day one (`_()` + gettext).
- Do not block the GTK main loop; anything over 50 ms is async or off-thread.
- Prefer argv lists over shell strings, and `shell=True` is forbidden.

## Adding dependencies

Runtime dependencies are constrained by plan §2.5 and must be packaged for
Flatpak, Debian, Fedora, and Arch. Propose the change in the ledger under
**Decisions proposed** and wait for approval before implementing it.
Development-only tools belong in the `dev` extra.

## Reporting bugs

Include the PAC Manager version (`pac --version`), distribution and session
type (X11/Wayland), the exact steps, and relevant log excerpts with secrets
removed. Crash logs live in the XDG state directory (`pac-manager/`).
