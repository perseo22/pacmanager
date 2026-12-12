# AGENTS.md

Instructions for AI agents and new maintainers working in this repository.

This file is a pointer, not a replacement for the plan. The plan is
authoritative for scope, architecture, and tasks; the ledger is authoritative
for live status.

## Read these first, in order

1. [`../PAC-Manager-5.0.0-PLAN.md`](../PAC-Manager-5.0.0-PLAN.md) — read the
   **entire** file, including §4 (architecture), §5 (schema), §10 (CLI), §13
   (testing), §14 (task list), and §16 (change control). Do not skim §14.
2. [`../PAC-Manager-5.0.0-PROGRESS.md`](../PAC-Manager-5.0.0-PROGRESS.md) —
   read it completely, then re-read the current **HANDOFF** block and the last
   ten log entries.
3. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and
   [`CONTRIBUTING.md`](CONTRIBUTING.md) for the local summary and workflow.

These documents live one directory above the repository checkout. If they are
missing, stop and ask the human; do not invent scope.

## Mandatory startup sequence (plan §0.1)

1. Read the plan in full.
2. Read the ledger in full.
3. Read the handoff block and the last ten log entries.
4. `cd` into this repository.
5. `git status --short` and `git log --oneline -15`.
   - Uncommitted, complete, tests passing → commit it with the task ID.
   - Uncommitted, incomplete → finish it, or stash it and record why in the
     ledger. Never leave unknown half-work silently uncommitted.
6. Run the verification command the ledger names (`make check` once it
   exists).
7. Pick work **only** from plan §14, in dependency order, respecting the WIP
   limit: one task in progress, at most one in review.
8. Update the ledger **before** stopping for any reason.

## Ground rules (plan §0.2)

- `make check` must be green before every commit.
- Commit messages start with the task ID, e.g. `P3-04: implement ...`.
- Ship tests with the feature, in the same commit.
- Never change the config schema silently; migrations and fixtures are
  mandatory.
- Never store secrets in plaintext.
- No new runtime dependency without an ADR in plan §2.5 and packaging checks.
- No Perl, and no porting Perl line by line.
- UI strings are translatable from day one.
- Never block the GTK main loop; I/O that may exceed 50 ms is async or
  off-thread.
- Use `logging`, never `print()`, in application code.
- Reap every spawned process and kill children on window close.
- `pac_manager/core` must never import `gi`; `tests/test_architecture.py`
  enforces this.

## Commands

```sh
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"

make check        # ruff check + format check + mypy + pytest
make test         # pytest only
make test-cov     # coverage report
make fmt          # reformat and autofix
make run          # run the app from src/
make dist         # build a wheel into dist/
```

`--system-site-packages` is required to see the distribution's PyGObject and
GTK/libadwaita typelibs. PyYAML and the dev tools come from `.[dev]`.

## Where things live

- `src/pac_manager/` — application package (`cli.py`, `app.py`, `core/`,
  `secrets/`, `backends/`, `ui/`, `importers/`, `util/`).
- `tests/unit/` — GTK-free unit tests.
- `tests/gui/` — window smoke tests, skipped without a display.
- `tests/test_architecture.py` — import/layer guards.
- `data/styles/` — application CSS.
- `.github/workflows/ci.yml` — lint, Python 3.11/3.12 test matrix, Xvfb GUI
  smoke.

## Change control (plan §16)

Small implementation deviations (file names, widget choice, helper layout)
need no approval but must be recorded in the ledger's **Deviations** section.
Anything that changes scope, non-goals, runtime dependencies, the backend wire
protocol, the app ID, or the binary names is proposed in the ledger under
**Decisions proposed** and waits for a human answer. Do not implement it
first.

## Before you stop

Use the handoff template in plan §0.6. At minimum:

- [ ] `make check` green (or the ledger explains a red tree).
- [ ] Task status updated with commit sha and evidence.
- [ ] A dated log entry added.
- [ ] The handoff block rewritten: current state, exact next action, known
      problems, decisions, questions.
- [ ] Working tree committed, or stashed with a recorded reason.
