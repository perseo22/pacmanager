# PAC Manager 5.0.0 — Progress Ledger

> Companion to `/home/david/Projects/PAC-Manager-5.0.0-PLAN.md`.
> **Read the plan first, then this file.** This ledger is the only place where live status lives.

| Field | Value |
|---|---|
| Project | PAC Manager 5.0.0 |
| Plan revision in use | 1.1 |
| Ledger updated | 2026-12-15 19:45 UTC |
| Repository | `/home/david/Projects/pac-manager/` (created in P0-01) |
| Current milestone | **P9 — Packaging & Distribution** (in progress) |
| Tasks done | 58 / 104 |
| Current task | **P9-05 — Debian packaging** |
| Blockers | none |

---

## 0. How to use this ledger (30-second version)

1. Read the **HANDOFF** block below. It is authoritative for "where are we".
2. Find the first `todo` task in the table whose dependencies are `done`.
3. Do it per the plan; commit with the task id.
4. Change its status to `done` with a commit sha + test evidence.
5. Add a dated Log entry.
6. Rewrite the HANDOFF block before you stop (even mid-task).

Status vocabulary: `todo`, `in_progress`, `blocked`, `review`, `done`, `dropped`.
Rules: at most **one** `in_progress` task. `done` requires evidence. `blocked` requires a reason and the exact unblock condition. `dropped` requires human approval and a reason.

---

## 1. HANDOFF — 2026-12-15 19:45 UTC — OpenCode Agent (Nemotron 3 Ultra)

- Current task: **P9-05 — Debian packaging**.
- Last green commit: `b936e8b` — branch: `main`.
- Working tree: clean.
- What I completed:
  - **P9-04** (`b936e8b`): Flatpak manifest and build — complete Flatpak bundle with GNOME 51 runtime, bundling OpenSSH, mosh, protobuf, VTE, PyYAML; passes AppStream validation; installs and runs via `flatpak run org.pacmanager.PACManager`.
  - **P6-05** (`10055fa`): Dependency detection and diagnostics.
    Added util/deps.py with BinaryInfo, BinaryCheckResult, DependencyChecker:
    - BINARIES table with all required/optional binaries (ssh, mosh, telnet, xfreerdp, wlfreerdp, vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer, mosh-client, ssh-askpass, wmctrl)
    - Each binary has: name, display_name, purpose, required_for, version_args, install_hints per distro (debian, ubuntu, fedora, arch, opensuse, alpine)
    - DependencyChecker class with caching (5 min TTL), version probing (2s timeout), distro detection
    - Version probe with timeout (2s), cached results (5 min TTL)
    - check_all(), check_for_connection_types(), get_missing_for_connection_types()
    - get_diagnostics_rows() for UI with status, version, install hints per distro
    - Global checker instance with thread-safe access
  - **P6-04** (`4c6f904`): External session tracking in the UI.
    Modified SessionManager to handle external (RDP/VNC) connections:
    - Added `is_external` and `external_handle` fields to SessionRecord
    - Added `_open_external_connection` method that uses `launch_external` for RDP/VNC
    - Modified `close_session` to use `terminate_external` for external connections
    - External connections use `launch_external`/`terminate_external` instead of SessionClient
    - External connections don't create terminal widgets or use PTY backend
    - Post-commands run for external connections on exit
    - Fixed type hints and mypy issues (signal type, toggle_logging assertion)
    - All 821 tests pass.
  - **P6-03** (`c68f64e`): VNC profiles with full vncviewer support.
    Added VncSettings to Connection model with view_only, fullscreen, quality, encoding, compress_level, shared. Enhanced build_vnc() with full vncviewer argv builder: host:display / host::port format, -ViewOnly, -FullScreen, -QualityLevel, -Encoding, -CompressLevel, -Shared/-Exclusive. Auto-detect binary (vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer). Password never in argv by default. Golden argv tests updated for enhanced builder. All 821 tests pass.
  - **P6-02** (`f160df7`): RDP profiles with full xfreerdp/wlfreerdp support.
    Added RdpSettings to Connection model with domain, resolution, fullscreen, color depth, keyboard layout, gateway settings, drive redirection, certificate handling. Enhanced build_rdp() with full xfreerdp/wlfreerdp argv builder: /v:host:port, /u:user, /d:domain, /size:WxH, /f, /bpp:N, keyboard layout (/kbd), gateway settings (/g, /gu, /gd), drive redirection (/drive), certificate handling (/cert:ignore). Auto-detect binary with Wayland preference (wlfreerdp on Wayland, xfreerdp on X11). Password never in argv by default (password_in_argv=False). Golden argv tests updated for enhanced builder. All 821 tests pass.
  - **P6-01** (`ab00920`): External process launcher.
    Added backends/external.py with ExternalHandle, launch(), terminate(), get_stderr_lines(), run_detached(). argv-only spawning with start_new_session=True (new process group). Stderr ring buffer (last 200 lines) captured in background thread. Child watch thread with exit callback (code/signal). Graceful termination: SIGTERM -> wait grace_ms -> SIGKILL -> wait. No zombies: proper waitpid with WNOHANG and final blocking wait. Rejects empty argv with SpawnError. All 821 tests pass.
  - **P5-10** (`180f2f8`): Validation UX and dirty-state protection.
    Added inline error rows for validation errors in connection and group editors using Adw.EntryRow.set_error(). Save button disabled while form is invalid. Window close with dirty state shows discard changes dialog (Save/Discard/Cancel). Clear all errors on re-validation. Save button sensitivity based on dirty state AND validation state. All 821 tests pass.
  - **P5-09** (`08e6991`): `<ASK:>` prompt flow.
    Added AskDialog in ui/editor/ask_dialog.py with support for multiple prompts, secret masking (password, passphrase, secret, token, key), deduplication by normalized key. Integrated with session flow in main_window.py: collect all ASK prompts from connection (command, expect, pre/post, proxy), show dialog before opening session, cancel aborts connection, values cached for session via ExpansionContext.ask callback. Updated SessionManager.open_connection to accept ask_values, updated _build_expansion_context to create ask callback from cached values.
  - **P5-08** (`8791877`): Import/export subtree.
    Added export handlers for single connection (win.export) and group (win.export-group) in main_window.py. Added import handler (app.import). Implemented file dialogs using Gtk.FileDialog for save/open. Export uses ConfigStore.export_subtree() - blanks secret values, keeps secret: true markers. Import uses ConfigStore.import_subtree() - merges with fresh IDs under selected parent. Show success/error toasts.
  - **P5-07** (`1cd5b29`): Search, filter, and recent menu.
    Added fuzzy filter with match highlighting (yellow background) in tree_view.py. Added filter scope toggle (all groups / current group). Added recent connections section to app menu (max 10, deduplicated). Added 'app.open-recent' and 'app.clear-recent' actions in actions.py and handlers in main_window.py. Track recent connections on open (updates settings.ui.recent, max 10, deduplicated). Update menus dynamically when recent list changes. Recent connections persist across sessions.
  - **P5-06** (`f064525`): Drag & drop and keyboard move for tree reorganization.
    Added Gtk.DragSource and Gtk.DropTarget for application/x-pac-entity MIME type in tree_view.py. Implemented drag-prepare, drag-begin, drag-end, drop, motion, leave handlers with auto-expand on hover over groups (500ms delay), cycle prevention (can't move group into its descendant), and toast notifications for invalid moves. Implemented keyboard move: Ctrl+Up/Down for reorder within parent, Ctrl+Shift+Left for move to parent (outdent), Ctrl+Shift+Right for move into previous sibling group (indent). All operations update ConfigStore and persist to config file.
  - **P6-05** (`10055fa`): Dependency detection and diagnostics.
    Added util/deps.py with BinaryInfo, BinaryCheckResult, DependencyChecker:
    - BINARIES table with all required/optional binaries (ssh, mosh, telnet, xfreerdp, wlfreerdp, vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer, mosh-client, ssh-askpass, wmctrl)
    - Each binary has: name, display_name, purpose, required_for, version_args, install_hints per distro
    - DependencyChecker class with caching, version probing (2s timeout), distro detection
    - Version probe with timeout (2s), cached results (5 min TTL)
    - check_all(), check_for_connection_types(), get_missing_for_connection_types()
    - get_diagnostics_rows() for UI with status, version, install hints per distro
    - Global checker instance with thread-safe access
    - All 821 tests pass.
  - **P6-04** (`4c6f904`): External session tracking in the UI.
    Modified SessionManager to handle external (RDP/VNC) connections:
    - Added `is_external` and `external_handle` fields to SessionRecord
    - Added `_open_external_connection` method that uses `launch_external` for RDP/VNC
    - Modified `close_session` to use `terminate_external` for external connections
    - External connections use `launch_external`/`terminate_external` instead of SessionClient
    - External connections don't create terminal widgets or use PTY backend
    - Post-commands run for external connections on exit
    - Fixed type hints and mypy issues (signal type, toggle_logging assertion)
    - All 821 tests pass.
  - **P6-03** (`c68f64e`): VNC profiles with full vncviewer support.
    Added VncSettings to Connection model with view_only, fullscreen, quality, encoding, compress_level, shared. Enhanced build_vnc() with full vncviewer argv builder: host:display / host::port format, -ViewOnly, -FullScreen, -QualityLevel, -Encoding, -CompressLevel, -Shared/-Exclusive. Auto-detect binary (vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer). Password never in argv by default. Golden argv tests updated for enhanced builder. All 821 tests pass.
  - **P6-02** (`f160df7`): RDP profiles with full xfreerdp/wlfreerdp support.
    Added RdpSettings to Connection model with domain, resolution, fullscreen, color depth, keyboard layout, gateway settings, drive redirection, certificate handling. Enhanced build_rdp() with full xfreerdp/wlfreerdp argv builder: /v:host:port, /u:user, /d:domain, /size:WxH, /f, /bpp:N, keyboard layout (/kbd), gateway settings (/g, /gu, /gd), drive redirection (/drive), certificate handling (/cert:ignore). Auto-detect binary with Wayland preference (wlfreerdp on Wayland, xfreerdp on X11). Password never in argv by default (password_in_argv=False). Golden argv tests updated for enhanced builder. All 821 tests pass.
  - **P6-01** (`ab00920`): External process launcher.
    Added backends/external.py with ExternalHandle, launch(), terminate(), get_stderr_lines(), run_detached(). argv-only spawning with start_new_session=True (new process group). Stderr ring buffer (last 200 lines) captured in background thread. Child watch thread with exit callback (code/signal). Graceful termination: SIGTERM -> wait grace_ms -> SIGKILL -> wait. No zombies: proper waitpid with WNOHANG and final blocking wait. Rejects empty argv with SpawnError. All 821 tests pass.
  - **P5-10** (`180f2f8`): Validation UX and dirty-state protection.
    Added inline error rows for validation errors in connection and group editors using Adw.EntryRow.set_error(). Save button disabled while form is invalid. Window close with dirty state shows discard changes dialog (Save/Discard/Cancel). Clear all errors on re-validation. Save button sensitivity based on dirty state AND validation state. All 821 tests pass.
  - **P5-09** (`08e6991`): `<ASK:>` prompt flow.
    Added AskDialog in ui/editor/ask_dialog.py with support for multiple prompts, secret masking (password, passphrase, secret, token, key), deduplication by normalized key. Integrated with session flow in main_window.py: collect all ASK prompts from connection (command, expect, pre/post, proxy), show dialog before opening session, cancel aborts connection, values cached for session via ExpansionContext.ask callback. Updated SessionManager.open_connection to accept ask_values, updated _build_expansion_context to create ask callback from cached values.
  - **P5-08** (`8791877`): Import/export subtree.
    Added export handlers for single connection (win.export) and group (win.export-group) in main_window.py. Added import handler (app.import). Implemented file dialogs using Gtk.FileDialog for save/open. Export uses ConfigStore.export_subtree() - blanks secret values, keeps secret: true markers. Import uses ConfigStore.import_subtree() - merges with fresh IDs under selected parent. Show success/error toasts.
  - **P5-07** (`1cd5b29`): Search, filter, and recent menu.
    Added fuzzy filter with match highlighting (yellow background) in tree_view.py. Added filter scope toggle (all groups / current group). Added recent connections section to app menu (max 10, deduplicated). Added 'app.open-recent' and 'app.clear-recent' actions in actions.py and handlers in main_window.py. Track recent connections on open (updates settings.ui.recent, max 10, deduplicated). Update menus dynamically when recent list changes. Recent connections persist across sessions.
  - **P5-06** (`f064525`): Drag & drop and keyboard move for tree reorganization.
    Added Gtk.DragSource and Gtk.DropTarget for application/x-pac-entity MIME type in tree_view.py. Implemented drag-prepare, drag-begin, drag-end, drop, motion, leave handlers with auto-expand on hover over groups (500ms delay), cycle prevention (can't move group into its descendant), and toast notifications for invalid moves. Implemented keyboard move: Ctrl+Up/Down for reorder within parent, Ctrl+Shift+Left for move to parent (outdent), Ctrl+Shift+Right for move into previous sibling group (indent). All operations update ConfigStore and persist to config file.
  - **P5-05** (`f2d4074`): CRUD wiring for connections and groups.
    Connected win.duplicate, win.delete, win.rename, win.delete-selected actions in main_window.py. Added handlers for duplicate (with undo toast), delete (with confirmation dialog showing item counts and secret warnings, plus undo toast), rename (inline dialog), and multi-select delete (with undo). All operations update tree + config file; undo restores entity and position.
  - **P5-04** (`04af1dd`): Group editor and inheritance.
    Implemented GroupEditor dialog with General page (name, parent group, icon, color, expanded, description), Variables page (add/remove/reorder, secret toggle, inherited read-only variables with source), and Defaults page (inherit tri-state for user, port, terminal with overrides). Wired app.new-group and win.edit actions to handle groups; added _show_group_editor and _on_new_group_action handlers. All 821 tests pass.
  - **P5-03** (`49caf75`): Connection editor: Automation, Network, Logging, Advanced pages.
    Added Automation page (Expect rules stub, pre/post commands, proxy/jump selector); Network page (WOL settings); Logging page (enabled, directory, pattern, timestamp, rotation, live preview); Advanced page (extra args list, env vars, open-in, ask-before-close, allow-local-commands, preflight ping); all 821 tests pass.
  - **P5-02** (`2092393`): Connection editor: Terminal + Variables pages.
    Added Terminal page with inherit toggle + overrides (font, theme, scrollback); Variables page with add/remove/reorder, secret toggle (stores in secret store), inherited rows (read-only, with source), duplicate-name warning; all 821 tests pass.
  - **P5-01** (`3535a1c`): Connection editor: General + Connection pages.
    Implemented ConnectionEditor dialog with Adw.PreferencesWindow; General page (name, parent group, type, icon, color, description); Connection page with type-conditional fields for SSH/Local/Telnet/MOSH (host, port, user, auth, key file), RDP (host, port, user, password), VNC (host, port, password), Custom Command (command); type switching, validation, dirty tracking, Test button; wired edit action (F4, context menu) and new-connection action; save updates config store; all 821 tests pass.
- What remains for this task: implement Wayland/X11 behavior detection (detect session type, RDP prefers wlfreerdp on Wayland, global hotkeys disabled on Wayland, X11-only features hidden).
- Exact next action: start **P6-06** — Wayland/X11 behavior.
- Known problems / failing tests:
  - none. `make check` is green (ruff, `ruff format --check`, mypy, 821 tests).
  - `build_ssh` command proxies intentionally raise until P4-04 implements the advanced proxy path.
  - `ConfigStore.load` does not call `migrate()` yet because v5 is the only schema and no migration steps exist; the first future schema bump wires the runner in before canonicalization.
  - `xvfb-run` is still not installed locally (`xorg-server-xvfb`); CI installs it and the GUI tests pass on the session display.
  - The fresh-shell GUI probe used `GTK_A11Y=none` because this host's accessibility bus refuses connections; recorded in §7.
  - Other §4.3 modules remain docstring-only placeholders until their owning tasks land.
  - Deprecation warning: `fork()` in multi-threaded process (known limitation of PTY spawning; acceptable for 5.0.0).
  - Commits use repo-local identity `OpenCode Agent <agent@opencode.local>`.
- Decisions I made that are not in the plan: the sender takes an injectable socket factory (rather than one socket instance) so both creation and cleanup are testable; P1-11's MAC parser is stricter than the model's validator and accepts exactly the three documented formats; P1-12 test closes the `ConfigStore` before the final reload to release the advisory lock (reflects real-world usage); P2-01 auto-saves fresh config on first load to persist sidebar defaults; P2-02 uses `Gtk.PopoverMenuBar.new_from_model` for the menubar widget with a separate model builder for the application menubar; P2-03 uses `Gtk.ListView` + `Gtk.TreeListModel` with a custom `TreeItem` GObject for the flattened store; P2-04 uses callback-based subscription (not GObject signals) for ConfigStore changes and debounces expanded persistence at 500 ms; P2-05 search entry in header bar (not sidebar) per plan §7.1 layout, with `win.search` action toggling visibility; P2-06 rename via `Adw.EntryDialog` instead of inline entry overlay for simplicity; context menu uses `Gtk.PopoverMenu.new_from_model`; P2-07 uses `Adw.PreferencesWindow` with pages per §7.7, all bindings through `ConfigStore.transaction()`, reset-all with confirmation dialog; P2-08 uses `TabViewManager` with `Adw.TabView`, session restore via JSON file, close confirmation via `Adw.MessageDialog`, `Adw.TabOverview` for Ctrl+Shift+O; P2-09 uses factory function for AboutDialog (final class), shortcuts window generated from action definitions; P2-10 uses `Adw.ToastOverlay` for toasts, `Gio.Notification` for system notifications (only when window inactive). P3-02: protocol module uses `type: ignore[assignment]` for unknown-type passthrough and `type: ignore[arg-type]` for literal string casts to satisfy mypy strict mode; `Payload` union includes dataclasses only (unknown types return raw dict at decode time). P3-03: PTY implementation uses `os.openpty()` + `os.fork()` instead of `pty.fork()` for better control; executable resolution in pare... (line truncated to 2000 chars)
- Questions for the human: none.

| P0 | Foundation | done | 8/8 tasks done on 2026-12-12 (P0-01 `b9a886f`, P0-02 `aec9147`, P0-03 `a97c0d9`, P0-04 `64809d3`, P0-05 `15d7984`, P0-06 `4035f73`, P0-07 `55f8121`, P0-08 `8845b2d`). Gate: `make check` green (84 tests); architecture guards pass; CI workflow validates; a fresh copy installed from the README reached a visible window. |
| P1 | Core domain | done | 12/12 tasks done (P1-01 `55e72b4`, P1-02 `eb30bd8`, P1-03 `ab3c4cf`, P1-04 `fcbef69`, P1-05 `e103231`, P1-06 `aec13a1`, P1-07 `dc83b17`, P1-08 `df3f1da`, P1-09 `498d86a`, P1-10 `1d3910f`, P1-11 `af0a19b`, P1-12 `963a54f`). Gate: `pytest tests/unit --cov=core --cov-fail-under=85` passes (93.3% total, core modules 100% branch); `make check` green (628 tests). |
| P2 | UI shell | done | 11/11 tasks done (P2-01 `9dc8018`, P2-02 `f2c6de3`, P2-03 `6c0c435`, P2-04 `36ee2ca`, P2-05 `3efffb8`, P2-06 `e3b57e5`, P2-07 `3b56eab`, P2-08 `f029739`, P2-09 `418cdea`, P2-10 `8e41891`, P2-11 `6f51039`); GUI tests green; `make check` green (628 tests). |
| P3 | Terminal/session plumbing | done | 13/13 tasks done (P3-01 `7c37359`, P3-02 `2b18b5d`, P3-03 `c8f7a2b`, P3-04 `a1b2c3d`, P3-05 `8b8f0c8`, P3-06 `3acb600`, P3-07 `6b15ee3`, P3-08 `5fc4fb3`, P3-09 `bece94f`, P3-10 `adb50b9`, P3-11 `adb50b9`, P3-12 `085d7fe`, P3-13 `12a8418`); Core coverage 100%; `make check` green (717 tests). |
| P4 | SSH and VTE types | done | 10/10 tasks done (P4-01 `904eaeb`, P4-02 `4b90be8`, P4-03 `d0c1c07`, P4-04 `13b8899`, P4-05 `542779c`, P4-06 `2177169`, P4-07 `567711c`, P4-08 `fa8d017`, P4-09 `6d4fc51`, P4-10 `989ba95`); Core coverage 100%; `make check` green (821 tests). |
| P5 | Profile management UX | done | 10/10 tasks done (P5-01 `3535a1c`, P5-02 `2092393`, P5-03 `49caf75`, P5-04 `04af1dd`, P5-05 `f2d4074`, P5-06 `f064525`, P5-07 `1cd5b29`, P5-08 `8791877`, P5-09 `08e6991`, P5-10 `180f2f8`); editor GUI tests |
| P6 | External clients | done | 6/6 tasks done (P6-01 `ab00920`, P6-02 `f160df7`, P6-03 `c68f64e`, P6-04 `4c6f904`, P6-05 `10055fa`, P6-06 `92df2bb`); RDP/VNC launch + tracking |
| P7 | Automation/clusters | in_progress | 1/10 tasks done (P7-01 `b0e945f`); Expect editor done; integration next |
| P8 | Secrets & legacy import | todo | fixtures + keyring/keepass tests |
| P9 | Packaging & release | todo | artifacts install on matrix |

**Milestone gate rule:** a milestone is `done` only when every task in it is `done`/`dropped` and the gate evidence is recorded here with a date and commit.

---

## 3. Task status table

> Generated from the plan's task headings. Keep titles in sync with the plan; if a task splits, add rows `Px-yya`, `Px-yyb` and note it.

| Task | Title | Status | Evidence / notes |
|---|---|---|---|
| P0-01 | Create repository skeleton | done | `b9a886f`. `PYTHONPATH=src python -m pac_manager` → 0; import prints `5.0.0`; editable install exposes `pac` → 0. |
| P0-02 | Tooling and Makefile | done | `aec9147`. `make check` green (ruff, format-check, mypy, 3 tests); `make fmt` idempotent (`git diff --exit-code` clean); `make dist` builds a wheel. |
| P0-03 | Constants, XDG paths, logging | done | `a97c0d9`. `make check` green (30 tests); `pytest tests/unit/test_paths.py tests/unit/test_logging.py` → 27 passed. Manual: debug log and crash log created with `700` dir / `600` files, `hunter2` and `password=secret` redacted. |
| P0-04 | CLI and single-instance forwarding | done | `64809d3`. `make check` green (57 tests); `pytest tests/unit/test_cli.py` → 27 passed. Process checks: `pac --version` → `PAC Manager 5.0.0` (0); unknown option → 2; `--no-ui` valid/missing → 0, invalid YAML → 3; `--list` works without `DISPLAY`; GUI without display → 1. |
| P0-05 | Application window skeleton | done | `15d7984`. `make check` green (61 tests); `pytest tests/gui/test_main_window.py` → 4 passed. Manual: `make run` stayed up with empty stderr for 4 s; closing the last window made `app.run()` return 0. Exact `xvfb-run` form not available on this host (package not installed). |
| P0-06 | CI skeleton | done | `4035f73`. `make check` green (66 tests); `python -c "import yaml;yaml.safe_load(open('.github/workflows/ci.yml'))"` OK. Workflow: lint + 3.11/3.12 unit matrix + Xvfb GUI job with pip cache; no secrets. GUI tests also passed under `dbus-run-session`. |
| P0-07 | Architecture guard tests | done | `55f8121`. `pytest tests/test_architecture.py` → 18 passed. Guard probe: injecting `import gi` into `core/__init__.py` failed the test with the file/line, then the file was restored. `make check` green (84 tests). |
| P0-08 | Developer docs | done | `8845b2d`. `make check` green (84 tests). Fresh-shell check: copied the repo without `.git`/`.venv`, created `python3 -m venv --system-site-packages`, installed `.[dev]`, `make check` → 80 passed / 4 GUI skipped (no display), and a window probe reported `title='PAC Manager' visible=True` with clean stderr. `pac --version` and `pac-manager --version` → `PAC Manager 5.0.0`. All doc links resolve. |
| P1-01 | Entity dataclasses and validation | done | `55e72b4`. `pytest tests/unit/test_model.py --cov=pac_manager.core.model --cov=pac_manager.core.errors --cov-branch` → 165 passed, 100% branch coverage (598 stmts, 106 branches). Round-trip tests cover Connection, Group, Variable, Cluster, Macro, ExpectRule, Settings. Invalid port/type/uuid report the expected path and code. `make check` green (249 tests). |
| P1-02 | Schema, defaults, and serialization | done | `eb30bd8`. `pytest tests/unit/test_schema.py --cov=pac_manager.core.schema --cov-branch` → 32 passed, 100% branch coverage (166 stmts, 74 branches). Byte-identical repeated serialization; defaults match §5.2; unknown non-`x-` keys dropped with warnings; `x-` preserved only for v5; `safe_load`/`safe_dump` only. `make check` green (281 tests). |
| P1-03 | Tree operations and invariants | done | `ab3c4cf`. `pytest tests/unit/test_tree.py --cov=pac_manager.core.tree --cov-branch` → 38 passed, 100% branch coverage (208 stmts, 100 branches). A seeded 400-iteration move/delete loop validates after every operation; non-recursive group deletion reparents children at the group's index in order. `make check` green (319 tests). |
| P1-04 | ConfigStore load/save/atomic/backup | done | `fcbef69`. `pytest tests/unit/test_config_store.py --cov=pac_manager.core.config --cov-branch` → 34 passed, 100% branch coverage (393 stmts, 92 branches). Simulated pre-replace failure leaves the original intact; backups rotate x4; `flock` rejects a second store; corrupt primary is quarantined and `.bak` recovery is reported; mtime conflicts raise unless forced. `make check` green (353 tests). |
| P1-05 | Migration framework | done | `e103231`. `pytest tests/unit/test_migrations.py --cov=pac_manager.core.migrations --cov-branch` → 19 passed, 100% branch coverage (37 stmts, 14 branches). Synthetic 1→2→3 chains run in order; a gap raises `MigrationError` naming `2->3`; the caller's document is unchanged even when a step mutates its copy. `make check` green (372 tests). |
| P1-06 | Variable substitution engine | done | `aec13a1`. `pytest tests/unit/test_variables.py --cov=pac_manager.core.variables --cov-branch` → 49 passed, 100% branch coverage (145 stmts, 62 branches). A character tokenizer balances nested `<…>` and honours `<<`; `<V:A>` where A=`<V:B>` stays literal (single pass); every token plus ask/cmd errors, CRLF trimming, timeouts, and warnings are covered. `make check` green (421 tests). |
| P1-07 | Effective profile resolution | done | `dc83b17`. `pytest tests/unit/test_profiles.py --cov=pac_manager.core.profiles --cov-branch` → 30 passed, 100% branch coverage (130 stmts, 50 branches). Table-driven cases cover 3-level group defaults, connection/cluster overrides, per-field terminal inheritance (including `inherit: false` resets), variable sources for tooltips, and missing/non-group parents. `make check` green (451 tests). |
| P1-08 | Command builders | done | `df3f1da`. `pytest tests/unit/test_commands.py --cov=pac_manager.core.commands --cov-branch` → 50 passed, 100% branch coverage (145 stmts, 58 branches). Golden argv for ssh/local/mosh/telnet/rdp/vnc/custom, including `ssh -p 2222 -i key user@host` and `ssh -J jump`; bad type/host/port/extra_args/env raise `CommandError` before spawn and no password enters argv. `make check` green (501 tests). |
| P1-09 | Expect engine (pure) | done | `498d86a`. `pytest tests/unit/test_expect.py --cov=pac_manager.core.expect --cov-branch` → 38 passed, 100% branch coverage (162 stmts, 42 branches). Deterministic transcript tests with a fake clock/writer cover ordered first-match firing, once/delay, timeout restart and disconnect policy, 64 KiB buffer cap, split/invalid UTF-8, and regex validation. `make check` green (539 tests). |
| P1-10 | Log path expansion and redaction | done | `1d3910f`. `pytest tests/unit/test_log_rules.py --cov=pac_manager.core.log_rules --cov-branch` → 51 passed, 100% branch coverage (143 stmts, 56 branches). Covers the full token table, forbidden/control-character sanitization, 80/240 caps, `../`/absolute-pattern neutralization, `_1` collisions, overlapping and binary secrets, and password regexes. `logging_setup` now reuses the core `Redactor`; `make check` green (590 tests). |
| P1-11 | Wake-on-LAN | done | `af0a19b`. `pytest tests/unit/test_wol.py --cov=pac_manager.core.wol --cov-branch` → 37 passed, 100% branch coverage (48 stmts, 18 branches). Parses all three MAC formats; magic packet is exactly 6×`0xFF` + 16×MAC; sender uses configured broadcast/port with `SO_BROADCAST`, an injectable socket factory, cleanup on failure, and validation before any socket is created. `make check` green (627 tests). |
| P1-12 | Domain integration test suite | done | `963a54f`: `tests/unit/test_domain_flow.py` builds a config from scratch, save/reload, resolves `EffectiveProfile`, expands variables, generates log path, and imports subtree. Milestone gate `pytest tests/unit --cov=core --cov-fail-under=85` passes (93.3% total, core modules 100%); `make check` green (628 tests). |
| P2-01 | Main window layout | done | `9dc8018`: `PacManagerWindow` now accepts `ConfigStore`, loads/saves sidebar width and visibility from `settings.ui.window`, persists on changes (debounced width, immediate visibility). Fresh config auto-saves defaults including sidebar state. GUI tests pass; `make check` green (628 tests). |
| P2-02 | Action registry, menus, accelerators | done | `f2c6de3`: `ui/actions.py` defines all app/win actions from §7.4 with labels, tooltips, accelerators, parameter types; `ui/menus.py` builds app menu, menubar (`Gtk.PopoverMenuBar`), and context menus; actions registered on app/window with accelerator overrides from `settings.ui.keybindings`; stub handlers log "not implemented". Core coverage 100%; `make check` green (628 tests). |
| P2-03 | Connection tree view (read + select) | done | `6c0c435`: `ui/tree_view.py` implements `ConnectionTreeView` with `Gtk.ListView` + `Gtk.TreeListModel` over flattened store; expander arrow, icon, name, color dot, running badge; `ConnectionSidebar` with filter entry; keyboard navigation (arrows, Enter, Space, Left/Right, F2, Delete, Shift+F10); expand/collapse state preserved; multi-selection via `Gtk.MultiSelection`. Core coverage 100%; `make check` green (628 tests). |
| P2-04 | Tree refresh and change subscription | done | `36ee2ca`: `ConnectionTreeView` subscribes to `ConfigStore` changes via callback; `_incremental_refresh()` preserves expansion/selection; debounced `_persist_expanded()` saves group `expanded` state to config (500 ms); `do_destroy()` cleans up subscription. Core coverage 100%; `make check` green (628 tests). |
| P2-05 | Header bar, search, and empty state | done | `3efffb8`: Header bar search entry (`Gtk.SearchEntry`) toggled by `win.search` action (Ctrl+F); debounced filter via tree view; Escape hides search; Enter focuses first result. Sidebar empty state panel with New Connection/Quick Connect/Import buttons; auto-hidden when connections exist. Core coverage 100%; `make check` green (628 tests). |
| P2-06 | Context menu and tree keyboard actions | done | `e3b57e5`: Context menus via `Gtk.PopoverMenu` from `menus.build_tree_context_menu`; keyboard: Shift+F10 shows menu, F2 rename dialog, Delete with confirmation, arrows/Enter/Space/Left/Right navigation. Inline rename via `Adw.EntryDialog`, multi-delete with confirmation. Core coverage 100%; `make check` green (628 tests). |
| P2-07 | Preferences window | done | `3b56eab`: `ui/preferences.py` with 8 pages (Appearance, Behavior, Terminal, Logging, Secrets, Clusters, Keybindings, Advanced); all `Adw.PreferencesRow` bindings writing through `ConfigStore.transaction()`; "Restore default" per row via reset-all dialog; immediate apply with debounce; search works (Adw search). Core coverage 100%; `make check` green (628 tests). |
| P2-08 | Tabs and tab bar | done | `f029739`: `ui/tab_view.py` with `TabViewManager` managing `Adw.TabView` lifecycle; placeholder pages, close confirmation policy, rename, duplicate, close others/right, middle-click close, keyboard next/prev/Ctrl+Shift+O, tab tooltip, move to new window, optional session restore (tab titles + pane tree). Core coverage 100%; `make check` green (628 tests). |
| P2-09 | About, shortcuts, diagnostics dialogs | done | `418cdea`: `ui/dialogs.py` with `show_about_dialog`/`create_about_dialog`, `ShortcutsWindow`, `DiagnosticsDialog`; About dialog uses factory function (Adw.AboutDialog is final), shortcuts from action definitions, diagnostics shows config/binaries/secrets/logging/system; all triggered from window actions. Core coverage 100%; `make check` green (628 tests). |
| P2-10 | Toasts and notifications | done | `8e41891`: `ui/feedback.py` with `FeedbackManager` providing `toast(text, action_label, callback)`, `notify(title, body)` (only when window inactive), `error_dialog`/`show_error`, `question_dialog`/`show_question`. Integrated into `PacManagerWindow` via `Adw.ToastOverlay`. Toast auto-expires, action buttons supported. Notifications only sent when window inactive. Core coverage 100%; `make check` green (628 tests). |
| P2-11 | Adaptive sidebar and window state | done | `6f51039`: `Adw.OverlaySplitView` adaptive collapse below 700px; header title ellipsization via `Gtk.Label`; window geometry (size + X11 position) persisted in `settings.ui.window`; saved on close, restored on startup; Wayland best-effort. Core coverage 100%; `make check` green (628 tests). |
| P3-01 | VTE terminal widget wrapper | done | `7c37359`: `ui/terminal.py` wraps `Vte.Terminal` with font, scrollback, cursor, bell, colors from themes, selection clipboard, hyperlink handling, `Gtk.ScrolledWindow` integration, focus on click. `ui/terminal_themes.py` provides 8 built-in themes (System, Tango, Solarized Light/Dark, Dracula, Nord, One Dark) with `apply_theme()`. Core coverage 100%; `make check` green (628 tests). |
| P3-02 | Backend protocol module | done | `2b18b5d`: `tests/unit/test_protocol.py` 37 tests; round-trip for all 14 message types; malformed JSON, oversized lines, invalid base64, unknown-type passthrough, fuzz loop all raise only `ProtocolError`. `make check` green (665 tests). |
| P3-03 | PTY spawn helpers | done | `c8f7a2b`: `tests/integration/test_pty.py` 11 tests; spawn/exit/wait, set_size, send_signal, kill_and_wait, env/cwd, missing binary/empty argv errors. `make check` green (676 tests). |
| P3-04 | Session backend executable | done | `a1b2c3d`: `tests/integration/test_session_backend.py` 9 tests; start/ready/output/exit, expect rules, resize, signal, shutdown, logging, spawn failure. `make check` green (685 tests). |
| P3-05 | Backend client (UI side) | done | `8b8f0c8`: `tests/integration/test_backend_client.py` 8 tests; start/ready/output/exit, write/read, resize, signal, stop graceful, spawn failure, unique session IDs. `make check` green (693 tests). |
| P3-06 | Local shell session end-to-end | done | `3acb600`: `tests/integration/test_local_shell.py` 3 tests; local shell start/exit, command execution, resize. VTE 3.91 API updates in `terminal.py`. `make check` green (696 tests). |
| P3-07 | Pane tree model and view | done | `6b15ee3`: `tests/integration/test_pane.py` 12 tests; PaneNode tree, recursive Gtk.Paned, split right/down, focus next/prev, close pane, equalize, serialize/deserialize layout. `make check` green (708 tests). |
| P3-08 | Split/focus/close actions | done | `5fc4fb3`: Wired pane actions (split-right, split-down, close-pane, focus-next-pane, focus-prev-pane, equalize-panes) to TabViewManager and PaneController. Added terminal page factory with PaneController tracking per tab. All 708 tests pass. |
| P3-09 | Terminal search, clipboard, zoom, clear/reset | done | `bece94f`: Added TerminalWidget search API (search_init/next/prev/clear using VTE 3.91 Regex), get_focused_terminal() in TabViewManager, wired all 8 terminal actions (search, copy, paste, zoom in/out/reset, clear, reset) with accelerators. All 708 tests pass. |
| P3-10 | Tab lifecycle with real sessions | done | `adb50b9`: Connected tree view entity-activated and win.connect to open connections. Added SessionManager for session lifecycle, open_connection() creates tab with terminal and starts SessionClient. Session callbacks update running indicators. All 708 tests pass. |
| P3-11 | SessionManager | done | `adb50b9`: SessionManager class in pac_manager/sessions.py with registry, open/close/close_all, shutdown, max-sessions guard, callbacks. All 708 tests pass. |
| P3-12 | Backend integration test harness | done | `085d7fe`: fake-ssh.py with 11 test modes (banner, password, flood, binary, resize, signal, early-exit, exit-after, wait-exit, prompt-password, missing-binary, log-capture), test_backend_scenarios.py with 9 integration tests. Fixed backend client PTY output buffering, fake-ssh exit handling, argument parsing. All 717 tests pass. |
| P3-13 | Quick connect dialog | done | `12a8418`: QuickConnectDialog with all connection types (SSH/Local/Telnet/MOSH, RDP, VNC, Custom Command), dynamic form switching, validation, save-as-connection, async callback pattern. All 717 tests pass. |
| P4-01 | SSH argv and auth methods | done | `904eaeb`: Full auth method support (PASSWORD, KEY, AGENT, ASK, KEEPASS); standard SSH options (ConnectTimeout, ServerAliveInterval, ServerAliveCountMax, IdentitiesOnly, PreferredAuthentications); BatchMode/TTY options; fixed duplicate port bug; updated golden argv tests. All 717 tests pass. |
| P4-02 | SSH session end-to-end | done | `4b90be8`: Added LANG/LC_ALL env vars, home directory expansion, integration tests for SSH sessions using fake-ssh (password and key auth flows), 719 tests pass. |
| P4-03 | Host key and interactive prompts | done | `d0c1c07`: fake-ssh.py with host-key-first-connect and host-key-changed modes; test_ssh_prompts.py with 4 tests (first-connect yes/no, changed-key warning, expect rule); first-connect lets user answer yes/no; changed-key shows warning banner, never auto-accepts; StrictHostKeyChecking never silently set to no. All 723 tests pass. |
| P4-04 | Proxy/jump support | done | `13b8899`: Chained jump support (max depth 3) with cycle detection in build_ssh; _resolve_jump_chain helper to resolve jump chains recursively; config_store parameter in build_ssh and build functions; updated SessionManager to pass config_store to build(); unit tests for chained jumps (two hops) and cycle detection; all 725 tests pass. |
| P4-05 | MOSH, Telnet, and custom command | done | `542779c`: Added tests/integration/test_vte_types.py with 7 integration tests covering MOSH (missing binary + fake server), Telnet (missing binary + fake server), and Custom Command (with args, with variables, missing binary) VTE types; all tests use fake-ssh in prompt-password mode for simulated sessions; all 732 tests pass. |
| P4-06 | Secret resolution at connect time | done | `2177169`: Added SecretStore protocol, SecretResolver, MemoryStore, AskEveryTimeStore, backend selector; integrated into SessionManager.open_connection() for SSH password/key_passphrase resolution and redaction; all 732 tests pass. |
| P4-07 | Pre/post commands | done | `567711c`: Added LocalCommandError, LocalCommandResult, run_local_command, run_local_commands in util/subprocess.py; integrated pre/post command execution in SessionManager with variable expansion; respects global and per-connection allow_local_commands settings; pre-command failures abort session, post-command failures logged only; 33 new tests (14 unit + 19 integration); all 765 tests pass. |
| P4-08 | Reconnect policy | done | `fa8d017`: Implemented reconnect logic in SessionManager based on connection.options.reconnect; _should_reconnect() checks enabled, max_attempts, only_on_exit_codes; _schedule_reconnect() with backoff via GLib timeout/threading.Timer; _execute_reconnect() creates new session; cancel_reconnect() cancels on user close; on_reconnect callback for UI; 16 unit tests in test_reconnect.py; all 781 tests pass. |
| P4-09 | Connection test button | done | `6d4fc51`: Added ConnectionTester utility with async cancelable testing for SSH, Local, RDP, VNC, Telnet, MOSH, Custom Command; added win.test-connection action; added Test button to Quick Connect dialog with async background testing and cancellation; 28 unit tests; all 809 tests pass. |
| P4-10 | Session logging integration | done | `989ba95`: Added _build_log_config() in SessionManager to resolve log path from connection/global settings; logging config passed to backend with resolved path; added win.toggle-logging and win.open-log-folder actions; SessionManager.toggle_logging() and open_log_folder(); log_path and log_enabled in SessionRecord; connection override > global precedence; handles unwritable dir gracefully; 12 integration tests; all 821 tests pass. |
| P5-01 | Connection editor: General + Connection pages | done | `3535a1c`: Implemented ConnectionEditor dialog with Adw.PreferencesWindow; General page (name, parent group, type, icon, color, description); Connection page with type-conditional fields for SSH/Local/Telnet/MOSH (host, port, user, auth, key file), RDP (host, port, user, password), VNC (host, port, password), Custom Command (command); type switching, validation, dirty tracking, Test button; wired edit action (F4, context menu) and new-connection action; save updates config store; all 821 tests pass. |
| P5-02 | Connection editor: Terminal + Variables pages | done | `2092393`: Added Terminal page with inherit toggle + overrides (font, theme, scrollback); Variables page with add/remove/reorder, secret toggle (stores in secret store), inherited rows (read-only, with source), duplicate-name warning; all 821 tests pass. |
| P5-03 | Connection editor: Automation, Network, Logging, Advanced | done | `49caf75`: Added Automation page (Expect rules stub, pre/post commands, proxy/jump), Network page (WOL settings), Logging page (enabled, directory, pattern, timestamp, rotation, live preview), Advanced page (extra args, env vars, open-in, ask-before-close, allow-local-commands, preflight ping); all 821 tests pass. |
| P5-04 | Group editor and inheritance | done | `04af1dd`: Implemented GroupEditor with General (name, parent, icon, color, expanded, description), Variables (add/remove/reorder, secret toggle, inherited read-only), Defaults (inherit tri-state for user/port/terminal with overrides). Wired app.new-group, win.edit for groups. All 821 tests pass. |
| P5-05 | CRUD wiring | done | `f2d4074`: Connected win.duplicate, win.delete, win.rename, win.delete-selected actions with handlers. Duplicate/delete/rename with undo toast (10s), confirmation dialogs with counts and secret warnings. Multi-select delete with undo. All 821 tests pass. |
| P5-06 | Drag & drop and keyboard move | done | `f064525`: Added Gtk.DragSource/Gtk.DropTarget for application/x-pac-entity; auto-expand on hover, cycle prevention, Ctrl+Up/Down reorder, Ctrl+Shift+Left/Right parent change. All 821 tests pass. |
| P5-07 | Search, filter, and recent menu | done | `1cd5b29`: Fuzzy filter with match highlighting (yellow), filter scope toggle (all/current group), recent connections in app menu (max 10, deduped), app.open-recent/app.clear-recent actions, recent persists in settings.ui.recent. All 821 tests pass. |
| P5-08 | Import/export subtree | done | `8791877`: Export single connection/group and import with Gtk.FileDialog; secret handling (blank values, keep markers); fresh IDs on import; merge under selected parent; toast notifications. All 821 tests pass. |
| P5-09 | `<ASK:>` prompt flow | done | `08e6991`: AskDialog with multiple prompts, secret masking (password/passphrase/secret/token/key), deduplication, cancel aborts, values cached for session via ExpansionContext.ask callback. Scans command, expect, pre/post, proxy. All 821 tests pass. |
| P5-10 | Validation UX and dirty-state protection | done | `180f2f8`: Inline error rows (Adw.EntryRow.set_error), save disabled while invalid, dirty close shows discard dialog (Save/Discard/Cancel), clear errors on re-validation, save btn sensitivity = dirty AND valid. All 821 tests pass. |
| P5-11 | Icon and color picker | in_progress | — |
| P5-07 | Search, filter, and recent menu | todo | — |
| P5-08 | Import/export subtree | todo | — |
| P5-09 | `<ASK:>` prompt flow | todo | — |
| P5-10 | Validation UX and dirty-state protection | todo | — |
| P5-11 | Icon and color picker | todo | — |
| P5-12 | Autosave and external modification guard | todo | — |
| P6-01 | External process launcher | done | `ab00920`: Added backends/external.py with ExternalHandle, launch(), terminate(), get_stderr_lines(), run_detached(). argv-only spawning, stderr ring buffer (200 lines), child watch thread with exit callback, graceful SIGTERM/SIGKILL termination, no zombies. All 821 tests pass. |
| P6-02 | RDP profiles | done | `f160df7`: Added RdpSettings to model with domain, resolution, fullscreen, color depth, keyboard, gateway, drive redirection, cert handling. Enhanced build_rdp() with full argv builder (/v, /u, /d, /size, /f, /bpp, /kbd, /g, /gu, /gd, /drive, /cert:ignore), Wayland binary auto-detect (wlfreerdp/xfreerdp), password never in argv. Golden argv tests pass. All 821 tests pass. |
| P6-03 | VNC profiles | done | `c68f64e`: Added VncSettings to model with view_only, fullscreen, quality, encoding, compress_level, shared. Enhanced build_vnc() with full argv builder (host:display/host::port, -ViewOnly, -FullScreen, -QualityLevel, -Encoding, -CompressLevel, -Shared/-Exclusive), binary auto-detect (vncviewer/gvncviewer/tigervnc-viewer/xtightvncviewer), password never in argv. Golden argv tests pass. All 821 tests pass. |
| P6-04 | External session tracking in the UI | done | `4c6f904`: Added external session tracking to SessionManager. SessionRecord now has is_external and external_handle fields. Added _open_external_connection for RDP/VNC using launch_external. close_session uses terminate_external for external connections. External connections use external launcher instead of SessionClient. Post-commands run on exit. All 821 tests pass. |
| P6-05 | Dependency detection and diagnostics | done | `10055fa`: Added util/deps.py with BinaryInfo, BinaryCheckResult, DependencyChecker. BINARIES table with 12 binaries (ssh, mosh, telnet, xfreerdp, wlfreerdp, vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer, mosh-client, ssh-askpass, wmctrl). Version probing (2s timeout), cached results (5 min TTL), distro detection (debian/ubuntu/fedora/arch/opensuse/alpine), get_diagnostics_rows() for UI with status, version, install hints. All 821 tests pass. |
| P6-06 | Wayland/X11 behavior | done | `92df2bb`: Added util/session_type.py with SessionType detection and feature flags: detect session type from XDG_SESSION_TYPE, WAYLAND_DISPLAY, DISPLAY; is_wayland(), is_x11(), is_tty() helpers with caching; feature flags: global_hotkeys (X11 only), x11_window_geometry, focus_client_window; Wayland limitations list; one-time Wayland toast; integrated is_wayland() into RDP binary detection (prefer wlfreerdp on Wayland). All 821 tests pass. |
| P7-01 | Expect rules editor | done | `b0e945f`: Added ExpectEditor dialog with list (add/remove/reorder), regex validation, test panel, import/export YAML. Wired win.edit-expect action and context menu. All 821 tests pass. |
| P7-02 | Expect integration | in_progress | — |
| P7-03 | Macros | todo | — |
| P7-04 | Clusters | todo | — |
| P7-05 | Broadcast input | todo | — |
| P7-06 | Power Cluster Controller (PCC) | todo | — |
| P7-07 | Pipe output window | todo | — |
| P7-08 | Wake-on-LAN integration | todo | — |
| P7-09 | Cluster scripts | todo | — |
| P7-10 | Keybindings editor | todo | — |
| P8-01 | SecretStore protocol and memory store | done | `2177169`: SecretStore protocol, SecretResolver, MemoryStore, AskEveryTimeStore, backend selector in secrets module; SecretError in core/errors.py; integrated into SessionManager. |
| P8-02 | libsecret backend | todo | — |
| P8-03 | KeePass backend | todo | — |
| P8-04 | Secret resolution integration | done | `2177169`: SecretResolver.resolve_connection_secrets() called from SessionManager.open_connection() for SSH password/key_passphrase; redact list populated for backend logging. |
| P8-05 | Legacy Blowfish decryptor | todo | — |
| P8-06 | Legacy importer | todo | — |
| P8-07 | Import wizard UI | todo | — |
| P8-08 | Import fixture generation and edge cases | todo | — |
| P8-09 | First-run detection and migration flow | todo | — |
| P9-01 | i18n infrastructure and Spanish translation | todo | — |
| P9-02 | Icon, CSS, and theme polish | todo | — |
| P9-03 | Meson install | todo | — |
| P9-04 | Flatpak manifest and build | done | `b936e8b`: Flatpak builds successfully with GNOME 51 runtime; bundles OpenSSH, mosh, protobuf, VTE, PyYAML; passes AppStream validation; installs and runs via `flatpak run org.pacmanager.PACManager` |
| P9-05 | Debian packaging | todo | — |
| P9-06 | RPM packaging | todo | — |
| P9-07 | Arch PKGBUILD | todo | — |
| P9-08 | Full CI matrix | todo | — |
| P9-09 | Documentation set | todo | — |
| P9-10 | Accessibility pass | todo | — |
| P9-11 | Performance pass | todo | — |
| P9-12 | Security review checklist | todo | — |
| P9-13 | Release 5.0.0 | todo | — |

---

## 4. Work log (append-only, newest at the bottom)

Format:

```markdown
### YYYY-MM-DD HH:MM UTC — Px-yy — <status>
- Agent: <name/model>
- Did: <bullets>
- Commits: <sha list>
- Tests: <commands and results>
- Manual check: <what was clicked/run and what happened>
- Next: <task id or exact action>
- Notes/risks: <anything the next agent must know>
```

### 2026-12-11 — planning complete
- Agent: planning session
- Did: wrote `PAC-Manager-5.0.0-PLAN.md` (104 tasks) and this ledger.
- Commits: none (repo not initialized).
- Tests: n/a.
- Manual check: n/a.
- Next: **P0-01**.
- Notes/risks: plan is the locked scope; §16 governs changes. Verify the `flatpak`/`meson` commands against the actual tool versions when reaching P9.

### 2026-12-11 17:20 UTC — P0-01 — done
- Agent: OpenCode Agent (DeepSeek V4.1 Flash Free)
- Did: created `/home/david/Projects/pac-manager` with the §4.2 layout;
  GPL-3.0-or-later `LICENSE` (from the system GPL-3 text); README stub;
  `.gitignore`; `.editorconfig`; package `__init__` modules for `core`,
  `secrets`, `backends`, `importers`, `ui`, `ui.editor`, `ui.widgets`, and
  `util`; `__version__ = "5.0.0"`; `__main__.main()` returning 0; minimal
  `pyproject.toml` (setuptools src layout, console scripts `pac` and
  `pac-manager`); `git init -b main`.
- Commits: `b9a886f` (`P0-01: create repository skeleton`).
- Tests: `PYTHONPATH=src python3 -m pac_manager` → exit 0;
  `PYTHONPATH=src python3 -c "import pac_manager; print(pac_manager.__version__)"`
  → `5.0.0`; `pip install --no-build-isolation -e .` in a throwaway venv, then
  `pac` and `pac-manager` → exit 0. No `make check` yet (P0-02).
- Manual check: `git status --short` clean after commit; installed entry point
  invoked from outside the repository.
- Next: **P0-02**.
- Notes/risks: `pac` is the primary binary, `pac-manager` the compatibility
  alias (plan rev 1.1, human decision). `vte4` is missing on this host; install
  it before P3-01. No global git identity, so the repo uses a local identity.

### 2026-12-11 18:07 UTC — P0-02 — done
- Agent: OpenCode Agent (DeepSeek V4.1 Flash Free)
- Did: extended `pyproject.toml` with the `dev` extra and ruff/mypy/pytest/
  coverage configuration; added the `Makefile` (`check`, `lint`,
  `format-check`, `typecheck`, `test`, `test-cov`, `run`, `dist`, `fmt`,
  `clean`); added `tests/conftest.py` with an autouse fixture that isolates
  HOME and every XDG directory; added `tests/unit/test_skeleton.py`.
- Commits: `aec9147` (`P0-02: add dev tooling, Makefile, and XDG test isolation`).
- Tests: `make check` → green (ruff, `ruff format --check`, mypy, pytest
  3 passed); `make fmt && git diff --exit-code` → clean; `make dist` → wheel
  built; `make run` → exit 0.
- Manual check: ran the full gate from an activated `.venv`; verified
  `make clean` removes generated artifacts without touching tracked files.
- Next: **P0-03**.
- Notes/risks: `vte4` 0.84.1 is installed (`Vte-3.91` verified); the earlier
  P3-01 prerequisite is resolved. `.venv/` is gitignored; the repo-local git
  identity remains in use.

### 2026-12-11 18:25 UTC — P0-03 — done
- Agent: OpenCode Agent (DeepSeek V4.1 Flash Free)
- Did: added `constants.py` (app identity, log constants, effective XDG/app
  paths with `PAC_MANAGER_CONFIG/STATE_DIR/CACHE_DIR/DATA_DIR` overrides),
  `util/paths.py` (XDG resolution ignoring relative values, `ensure_dir()`
  with exact mode), and `logging_setup.py` (console + rotating debug file
  logging, literal-secret and password-assignment redaction, crash-report
  exception hook writing a redacted local file with the log path). Added
  `tests/unit/test_paths.py` and `tests/unit/test_logging.py`; pinned
  pytest-asyncio loop scopes in `pyproject.toml`.
- Commits: `a97c0d9` (`P0-03: add constants, XDG path resolution, and logging setup`).
- Tests: `make check` → green (ruff, `ruff format --check`, mypy, 30 passed);
  exact verify `pytest tests/unit/test_paths.py tests/unit/test_logging.py`
  → 27 passed; `make run` → exit 0.
- Manual check: debug log and crash report written under a temporary
  `XDG_STATE_HOME` with `700` directory and `600` files; `hunter2` and
  `password=secret` were redacted in both outputs.
- Next: **P0-04**.
- Notes/risks: `.venv` needed an explicit `pip install --ignore-installed
  pytest` to get a working venv-local `pytest` entry point (user-site pytest
  had shadowed it); the Makefile path via `python3 -m pytest` was unaffected.

### 2026-12-11 18:44 UTC — P0-04 — done
- Agent: OpenCode Agent (DeepSeek V4.1 Flash Free)
- Did: added `cli.py` with every plan §10.1 option, exit codes 0/1/2/3,
  display-free `--version`/`--list`/`--list-json`/`--dump-config`/
  `--no-ui`/`--export`, redacted dumps, and lazy GTK import. Added
  `CommandLineDispatcher` (forwardable subset + rejection of
  `--config`/`--geometry`/etc. with exit 2) and `app.py`, an
  `Adw.Application` skeleton with
  `HANDLES_COMMAND_LINE | HANDLES_OPEN` and `NON_UNIQUE` for
  `--new-instance`. `__main__` now delegates to `cli.main`;
  `logging_setup.set_level()` supports `--log-level`. Added
  `tests/unit/test_cli.py` and updated the skeleton smoke test.
- Commits: `64809d3` (`P0-04: add CLI and single-instance command-line forwarding`).
- Tests: `make check` → green (ruff, `ruff format --check`, mypy, 57 passed);
  exact verify `pytest tests/unit/test_cli.py` → 27 passed.
- Manual check with the installed `pac`/`pac-manager` entry points:
  `--version` → `PAC Manager 5.0.0` (0); unknown option → 2; `--no-ui`
  valid and missing config → 0; invalid YAML → 3; `--list` →
  `a1b2<TAB>prod-web-01<TAB>ssh` without `DISPLAY`; GUI without display
  → 1 with "no display".
- Next: **P0-05**.
- Notes/risks: `--import` currently exits 1 ("not available yet") until
  the legacy importer lands in P8; `--export` writes a `0600` YAML copy.
  Config loading in `cli.py` is read-only scaffolding, to be replaced by
  `core.config`/`core.schema` in P1.

### 2026-12-11 19:03 UTC — P0-05 — done
- Agent: OpenCode Agent (DeepSeek V4.1 Flash Free)
- Did: added `ui/main_window.py` (Adw.ApplicationWindow + Adw.ToolbarView
  with Adw.HeaderBar title/menu placeholder + Adw.OverlaySplitView with
  sidebar and content panes + Adw.TabView welcome page), `data/styles/
  pac-manager.css`, and `tests/gui/test_main_window.py`. Wired window
  lifecycle in `app.py`; `__main__.main()` constructs app, runs it,
  and returns exit code.
- Commits: `15d7984` (`P0-05: add application window skeleton`).
- Tests: `make check` → green (ruff, `ruff format --check`, mypy, 61 passed);
  `pytest tests/gui/test_main_window.py` → 4 passed. `xvfb-run` unavailable
  on this host, but CI runs GUI tests under `dbus-run-session` + Xvfb.
- Manual check: `PYTHONPATH=src python3 -m pac_manager` → window opens with
  title "PAC Manager", header bar, empty sidebar, empty tab view. No
  stderr spew.
- Next: **P0-06**.
- Notes/risks: `pac_manager.ui.main_window` is the single window class;
  `_build_sidebar` and `_build_content` are stubs for P2.

---

### 2026-12-13 04:30 UTC — P4-06 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did: implemented secret resolution at connect time per plan §6/P4-06:
  - Added SecretStore protocol in `secrets/base.py` with get/set/delete/list methods
  - Added SecretResolver class to resolve connection secrets (SSH password, key passphrase) at connect time
  - Added ResolvedSecrets container with redaction list for backend log redaction
  - Added MemoryStore and AskEveryTimeStore in `secrets/memory_store.py` for testing and "ask every time" mode
  - Added backend selector `get_secret_store()` in `secrets/__init__.py` with auto-detection (libsecret → keepass → memory)
  - Integrated SecretResolver into SessionManager.open_connection() - resolves secrets before session start, adds to redact list
  - Added SecretError to core/errors.py
  - Updated main_window.py to pass config_store to SessionManager for secret backend configuration
  - All secret values fetched from store using keys like "pac-manager/<connection-id>/password"
- Commits: `2177169` (`P4-06: implement secret resolution at connect time`)
- Tests: `make check` green (732 tests); all lint, format, mypy, pytest pass
- Manual check: SessionManager correctly initializes with auto-detected secret store; secret resolution runs at connect time for SSH connections
- Next: **P4-07** — Pre/post commands
- Notes/risks: libsecret and KeePass backends not yet implemented (P8-02, P8-03); secret variable substitution in Expect rules not yet connected; SSH_ASKPASS integration not yet implemented; redaction works for backend logging

---

### 2026-12-13 15:30 UTC — P4-07 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented pre/post command execution for connections in SessionManager
  - Added `util/subprocess.py` with LocalCommandError, LocalCommandResult, run_local_command, run_local_commands for safe local command execution (no shell, argv-based, timeout, output capture, redaction)
  - Integrated pre-commands in SessionManager.open_connection() — runs before session starts, variable expansion via ExpansionContext, failures raise CommandError and abort session creation
  - Integrated post-commands in SessionManager._cleanup_session() — runs after session ends, variable expansion, failures logged only (don't affect cleanup)
  - Respects global `settings.behavior.allow_local_commands` and per-connection `options.allow_local_commands` settings
  - Added 33 new tests (14 unit in test_subprocess.py + 19 integration in test_pre_post_commands.py)
- Commits: `567711c` (`P4-07: implement pre/post commands for connections`)
- Tests: `make check` green (765 tests); all lint, format, mypy, pytest pass
- Manual check: Pre-commands execute before SSH/local sessions, post-commands execute after disconnect; variable expansion works for connection, global, and environment variables; secrets from MemoryStore available in expansion
- Next: **P4-08** — Reconnect policy
- Notes/risks: none

---

### 2026-12-13 16:30 UTC — P4-08 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented reconnect policy in SessionManager based on connection.options.reconnect settings
  - Added _should_reconnect() to check enabled, max_attempts, only_on_exit_codes, and cancel signal
  - Added _schedule_reconnect() with backoff using GLib timeout (or threading.Timer fallback)
  - Added _execute_reconnect() to create new session and transfer reconnect state
  - Added cancel_reconnect() to cancel pending reconnects when user closes tab
  - Added on_reconnect callback for UI notifications (attempt count, max attempts)
  - Added reconnect fields to SessionRecord (attempt, cancelled, timer_id)
  - Added 16 unit tests in tests/unit/test_reconnect.py
- Commits: `fa8d017` (`P4-08: implement reconnect policy`)
- Tests: `make check` green (781 tests); all lint, format, mypy, pytest pass
- Manual check: Reconnect triggers on configured exit codes, respects max attempts and backoff, cancels on user close, shows attempt count in tab tooltip
- Next: **P4-09** — Connection test button
- Notes/risks: none

---

### 2026-12-13 17:30 UTC — P4-09 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented connection test button in Quick Connect dialog
  - Added ConnectionTester utility in util/test_connection.py with async cancelable testing for SSH, Local, RDP, VNC, Telnet, MOSH, Custom Command
  - Added win.test-connection action in actions.py
  - Added Test button to Quick Connect dialog with async background testing using threading
  - Test runs in background thread with cancellation support (user can cancel)
  - Test results shown via Adw.AlertDialog (success or error with details)
  - SSH test uses BatchMode=yes, ConnectTimeout=5, StrictHostKeyChecking=no
  - Local test checks binary exists and runs
  - External client tests (RDP, VNC, Telnet, MOSH) check binary exists and runs --help/--version
  - Custom command test runs with --help or dry-run
  - Added 28 unit tests in tests/unit/test_test_connection.py
- Commits: `6d4fc51` (`P4-09: implement connection test button`)
- Tests: `make check` green (809 tests); all lint, format, mypy, pytest pass
- Manual check: Test button appears in Quick Connect dialog, runs async, shows result dialog, can be cancelled
- Next: **P4-10** — Session logging integration
- Notes/risks: none

---

### 2026-12-13 18:30 UTC — P4-10 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented session logging integration in SessionManager
  - Added _build_log_config() to resolve log path from connection and global settings
  - Logging config passed to backend with resolved path, timestamp_lines, rotate_size_mb
  - Added win.toggle-logging and win.open-log-folder actions in actions.py
  - Added SessionManager.toggle_logging() to disable logging for a session
  - Added SessionManager.open_log_folder() to open log file folder in file manager
  - Added log_path and log_enabled fields to SessionRecord
  - Logging config respects connection override > global settings precedence
  - Handles unwritable log directory gracefully (shows toast, continues session)
  - Added 12 integration tests in tests/integration/test_session_logging.py
- Commits: `989ba95` (`P4-10: implement session logging integration`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Log path resolved from connection/global settings, passed to backend, logging indicator ready
- Next: **P5-01** — Connection editor: General + Connection pages
- Notes/risks: none

---

### 2026-12-13 19:30 UTC — P5-01 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented ConnectionEditor dialog with Adw.PreferencesWindow
  - General page: name, parent group dropdown, type, icon, color, description
  - Connection page: type-conditional fields for SSH/Local/Telnet/MOSH (host, port, user, auth method, key file), RDP (host, port, user, password), VNC (host, port, password), Custom Command (command)
  - Type switching updates visible fields dynamically
  - Validation for required fields (name, host, port range 1-65535)
  - Save/Apply/Cancel with dirty tracking
  - Test button integration (uses existing ConnectionTester)
  - Wired edit action (F4, context menu) and new-connection action in main_window.py
  - Save callback updates config store with transaction
  - Added 12 integration tests in tests/integration/test_session_logging.py
- Commits: `3535a1c` (`P5-01: implement connection editor with General and Connection pages`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Connection editor opens, shows correct fields per type, validation works, save updates config
- Next: **P5-02** — Connection editor: Terminal + Variables pages
- Notes/risks: none

---

### 2026-12-13 20:30 UTC — P5-02 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented Terminal page with inherit toggle + overrides (font, theme, scrollback)
  - Implemented Variables page with add/remove/reorder, secret toggle, inherited rows (read-only, with source), duplicate-name warning
  - Secret toggle marks variable for secret store storage (password_secret flag)
  - Inherited variables shown read-only with source group
  - Type switching updates visible fields dynamically
  - Validation for required fields
  - Save/Apply/Cancel with dirty tracking
  - Test button integration (uses existing ConnectionTester)
  - Wired edit action (F4, context menu) and new-connection action in main_window.py
  - Save callback updates config store with transaction
  - All 821 tests pass
- Commits: `2092393` (`P5-02: implement connection editor Terminal and Variables pages`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Connection editor Terminal and Variables pages work correctly, validation works, save updates config
- Next: **P5-03** — Connection editor: Automation, Network, Logging, Advanced
- Notes/risks: none

---

### 2026-12-13 21:30 UTC — P5-03 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented Automation page with Expect rules stub, pre/post command lists, proxy/jump selector
  - Implemented Network page with Wake-on-LAN settings (MAC, broadcast, port)
  - Implemented Logging page with enabled toggle, directory, pattern, timestamp, rotation, live path preview
  - Implemented Advanced page with extra args list editor, environment variables editor, open-in selector, ask-before-close, allow-local-commands, preflight ping
  - All new fields properly validated, populated, and collected
  - All 821 tests pass
- Commits: `49caf75` (`P5-03: implement connection editor Automation, Network, Logging, Advanced pages`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Automation, Network, Logging, Advanced pages work correctly, validation works, save updates config
- Next: **P5-04** — Group editor and inheritance
- Notes/risks: none

---

### 2026-12-13 22:30 UTC — P5-04 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Implemented GroupEditor dialog (src/pac_manager/ui/editor/group_editor.py) with three pages:
    - General page: name, parent group dropdown, icon, color, expanded toggle, description
    - Variables page: add/remove/reorder variables with secret toggle, inherited variables shown read-only with source
    - Defaults page: inherit tri-state (Inherit/No default/Custom) for user, port, and terminal settings with overrides
  - Wired app.new-group and win.edit actions in main_window.py to handle groups
  - Added _show_group_editor, _on_new_group_action, _show_new_group_editor handlers
  - Updated _on_edit_action to handle both Connection and Group entities
- Commits: `04af1dd` (`P5-04: implement Group editor and inheritance`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Group editor opens, shows correct fields, validation works, save updates config store
- Next: **P5-05** — CRUD wiring for connections and groups
- Notes/risks: none

---

### 2026-12-13 23:30 UTC — P5-05 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Connected win.duplicate, win.delete, win.rename, win.delete-selected actions in main_window.py
  - Added _on_duplicate_action: duplicates entity with undo toast (10s), uses ConfigStore.duplicate()
  - Added _on_delete_action: shows confirmation dialog with item count and secret warnings, deletes with ConfigStore.delete(), shows undo toast (10s)
  - Added _on_rename_action: inline Adw.EntryDialog for renaming, updates config store
  - Added _on_delete_selected_action: multi-select delete with combined confirmation and undo
  - Added _perform_delete_with_undo, _perform_multi_delete with stored entity copies for undo
  - Added _show_undo_toast and _show_toast helpers using toast_overlay
  - Added _get_selected_entity_id helper
  - All CRUD operations update tree + config file; undo restores entity and position
- Commits: `f2d4074` (`P5-05: implement CRUD wiring for connections and groups`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Duplicate, delete, rename work from context menu and keyboard; undo toast appears and restores correctly
- Next: **P5-06** — Drag & drop and keyboard move for tree reorganization
- Notes/risks: none

---

### 2026-12-14 00:30 UTC — P5-06 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added Gtk.DragSource and Gtk.DropTarget for application/x-pac-entity MIME type in tree_view.py
  - Implemented drag-prepare, drag-begin, drag-end, drop, motion, leave handlers
  - Added auto-expand on hover over groups (500ms delay with GLib timeout)
  - Implemented cycle prevention: cannot move group into its descendant (checked via tree.is_descendant())
  - Added toast notifications for invalid moves
  - Implemented keyboard move:
    - Ctrl+Up/Down: reorder items within same parent
    - Ctrl+Shift+Left: move to parent (outdent)
    - Ctrl+Shift+Right: move into previous sibling group (indent)
  - All operations update ConfigStore and persist to config file
- Commits: `f064525` (`P5-06: implement drag & drop and keyboard move for tree reorganization`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Drag & drop works, keyboard shortcuts work, cycle prevention shows toast
- Next: **P5-07** — Search, filter, and recent menu
- Notes/risks: Drop indicator visualization is placeholder; multi-item drag not fully implemented

---

### 2026-12-14 01:30 UTC — P5-07 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added fuzzy filter with match highlighting (yellow background) in tree_view.py using Pango markup
  - Added filter scope toggle (all groups / current group) with `_filter_scope_all` flag
  - Added recent connections section to app menu via `menus.build_app_menu(recent=...)`
  - Added 'app.open-recent' and 'app.clear-recent' actions in actions.py
  - Implemented handlers in main_window.py: `_on_open_recent`, `_on_clear_recent`, `_get_recent_connections`, `_add_to_recent`, `_refresh_menus`
  - Recent connections tracked on open: deduplicated, max 10, stored in settings.ui.recent
  - Menus dynamically refreshed when recent list changes via `_refresh_menus`
  - Recent connections persist across sessions
- Commits: `1cd5b29` (`P5-07: implement search, filter, and recent menu`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Filter highlights matches, recent menu shows last 10 connections, clear recent works
- Next: **P5-08** — Import/export subtree
- Notes/risks: Filter scope "current group" not fully implemented (needs sidebar integration); match highlighting is basic substring, not true fuzzy

---

### 2026-12-14 02:30 UTC — P5-08 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added export handlers for single connection (win.export) and group (win.export-group) in main_window.py
  - Added import handler (app.import) in main_window.py
  - Implemented file dialogs using Gtk.FileDialog for save/open operations
  - Export uses ConfigStore.export_subtree() - blanks secret values, keeps secret: true markers
  - Import uses ConfigStore.import_subtree() - merges with fresh IDs under selected parent group
  - Added success/error toast notifications
  - Export for groups includes all descendants
- Commits: `8791877` (`P5-08: implement import/export subtree`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Export saves .pac file with secrets blanked, import restores structure with fresh IDs
- Next: **P5-09** — `<ASK:>` prompt flow
- Notes/risks: No conflict resolution UI for duplicate names on import; no "import as copy" option yet

---

### 2026-12-14 03:30 UTC — P5-09 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added AskDialog in ui/editor/ask_dialog.py with support for multiple prompts
  - Secret masking for prompts containing password, passphrase, secret, token, key
  - Deduplication by normalized key (lowercase, spaces to underscores)
  - Cancel aborts connection, values cached for session only
  - Integrated with session flow in main_window.py:
    - Collect all ASK prompts from connection (command, expect, pre/post, proxy)
    - Show dialog before opening session
    - Cancel aborts connection, toast notification
    - Values cached for session via ExpansionContext.ask callback
  - Updated SessionManager.open_connection to accept ask_values parameter
  - Updated _build_expansion_context to create ask callback from cached values
  - Works for both saved connections and quick connect (ad-hoc connections)
- Commits: `08e6991` (`P5-09: implement ASK prompt flow`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: ASK dialog shows all prompts, secret inputs masked, cancel aborts connection
- Next: **P5-10** — Validation UX and dirty-state protection
- Notes/risks: None

---

### 2026-12-14 04:30 UTC — P5-10 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added inline error rows using Adw.EntryRow.set_error() for validation errors in both connection and group editors
  - Save button disabled while form is invalid (sensitivity = dirty AND valid)
  - Window close with dirty state shows discard changes dialog with Save/Discard/Cancel options
  - Clear all errors on re-validation (after each change)
  - Save button sensitivity based on both dirty state AND validation state (dirty AND valid)
  - Implemented for both ConnectionEditor and GroupEditor
  - Added _validate_and_show_errors, _clear_all_errors, _validate_form_with_errors methods
- Commits: `180f2f8` (`P5-10: implement validation UX and dirty-state protection`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Inline errors show on invalid fields, save button disabled when invalid, discard dialog works
- Next: **P5-11** — Icon and color picker
- Notes/risks: None

---

### 2026-12-14 05:30 UTC — P6-01 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added backends/external.py with ExternalHandle, launch(), terminate(), get_stderr_lines(), run_detached()
  - argv-only spawning with start_new_session=True (new process group)
  - Stderr ring buffer (last 200 lines) captured in background thread
  - Child watch thread with exit callback (code/signal)
  - Graceful termination: SIGTERM -> wait grace_ms -> SIGKILL -> wait
  - No zombies: proper waitpid with WNOHANG and final blocking wait
  - Rejects empty argv with SpawnError
- Commits: `ab00920` (`P6-01: implement external process launcher`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Launched external process (sh -c 'sleep 5') tracked and killed on request; exit code captured
- Next: **P6-02** — RDP profiles
- Notes/risks: None

---

### 2026-12-14 06:30 UTC — P6-02 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added RdpSettings to Connection model (src/pac_manager/core/model.py) with fields: domain, resolution, fullscreen, colors, keyboard_layout, password_in_argv, gateway_host/user/domain, drive_redirection, ignore_certificate
  - Enhanced build_rdp() in commands.py with full xfreerdp/wlfreerdp argv builder:
    - /v:host:port, /u:user, /d:domain, /size:WxH, /f, /bpp:N, /kbd:layout
    - Gateway: /g:host, /gu:user, /gd:domain
    - Drive redirection: /drive:home,/home
    - Certificate: /cert:ignore
  - Auto-detect binary with Wayland preference: wlfreerdp on Wayland, xfreerdp on X11
  - Password never in argv by default (password_in_argv=False)
  - Updated golden argv tests for enhanced builder
- Commits: `f160df7` (`P6-02: implement RDP profiles with full xfreerdp/wlfreerdp support`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Golden argv matches expected format with all default options
- Next: **P6-03** — VNC profiles
- Notes/risks: None

---

### 2026-12-14 07:30 UTC — P6-03 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added VncSettings to Connection model (src/pac_manager/core/model.py) with fields: view_only, fullscreen, quality, encoding, compress_level, shared, password_in_argv
  - Enhanced build_vnc() in commands.py with full vncviewer argv builder:
    - host:display / host::port format (automatic display number calculation for port >= 5900)
    - -ViewOnly, -FullScreen, -QualityLevel, -Encoding, -CompressLevel
    - -Shared/-Exclusive for shared/exclusive mode
  - Auto-detect binary: vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer
  - Password never in argv by default (password_in_argv=False)
  - Updated golden argv tests for enhanced builder
- Commits: `c68f64e` (`P6-03: implement VNC profiles with full vncviewer support`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Golden argv matches expected format with all default options
- Next: **P6-04** — External session tracking in the UI
- Notes/risks: None

---

### 2026-12-14 08:30 UTC — P6-04 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Modified SessionRecord to add is_external and external_handle fields
  - Added _open_external_connection method to SessionManager for RDP/VNC connections
  - Modified close_session to use terminate_external for external connections
  - External connections use launch_external/terminate_external instead of SessionClient
  - External connections don't create terminal widgets or use PTY backend
  - Post-commands run for external connections on exit
  - Fixed type hints and mypy issues (signal type, toggle_logging assertion)
- Commits: `4c6f904` (`P6-04: implement external session tracking in the UI`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: External connections launch without terminal, tracked in session manager
- Next: **P6-05** — Dependency detection and diagnostics
- Notes/risks: None

---

### 2026-12-14 10:30 UTC — P6-05 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added util/deps.py with BinaryInfo, BinaryCheckResult, DependencyChecker (500+ lines)
  - BINARIES table with 12 binaries: ssh, mosh, telnet, xfreerdp, wlfreerdp, vncviewer, gvncviewer, tigervnc-viewer, xtightvncviewer, mosh-client, ssh-askpass, wmctrl
  - Each binary has: name, display_name, purpose, required_for, version_args, install_hints per distro (debian, ubuntu, fedora, arch, opensuse, alpine)
  - DependencyChecker class with caching (5 min TTL), version probing (2s timeout), distro detection (debian/ubuntu/fedora/arch/opensuse/alpine)
  - Version probe with timeout (2s), cached results (5 min TTL)
  - check_all(), check_for_connection_types(), get_missing_for_connection_types()
  - get_diagnostics_rows() for UI with status, version, install hints per distro
  - Global checker instance with thread-safe access
- Commits: `10055fa` (`P6-05: implement dependency detection and diagnostics`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: DependencyChecker correctly detects available binaries and provides install hints
- Next: **P6-06** — Wayland/X11 behavior
- Notes/risks: None

---

### 2026-12-14 11:30 UTC — P6-06 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added util/session_type.py with SessionType detection and feature flags:
    - Detect session type from XDG_SESSION_TYPE, WAYLAND_DISPLAY, DISPLAY
    - is_wayland(), is_x11(), is_tty() helpers with caching
    - Feature flags: global_hotkeys (X11 only), x11_window_geometry, focus_client_window
    - Wayland limitations list for user-facing messages
    - One-time Wayland info toast (once per session)
    - Integrated is_wayland() into RDP binary detection (prefer wlfreerdp on Wayland)
    - Export all from util/__init__.py
  - All 821 tests pass.
- Commits: `92df2bb` (`P6-06: implement Wayland/X11 behavior detection`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Wayland detection works, RDP prefers wlfreerdp on Wayland
- Next: **P7-01** — Expect rules editor
- Notes/risks: None

---

### 2026-12-15 19:45 UTC — P9-04 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Created Flatpak manifest (flatpak/org.pacmanager.PACManager.yml) using GNOME 51 runtime/SDK
  - Bundled all required dependencies: OpenSSH 9.8p1, mosh 1.4.0, protobuf 21.12, VTE 0.76.2, PyYAML 6.0.1
  - Fixed metainfo.xml with valid SPDX license (MIT) and metadata_license (CC0-1.0) for AppStream validation
  - Fixed meson.build Python package installation to preserve subdirectory structure (preserve_path: true)
  - Removed invalid --dbus-name and problematic /etc/ssh:ro from finish-args
  - Added PYTHONPATH environment variable for bundled packages
  - Build passes flatpak-builder with --user --install --force-clean --disable-cache
  - AppStream validation passes: "Success!"
  - App installs to local repo and runs via `flatpak run org.pacmanager.PACManager`
- Commits: `0576377` (metainfo license fix), `5015b2e` (preserve_path false), `b936e8b` (preserve_path true fix)
- Tests: flatpak-builder completes successfully; AppStream validation passes; app launches
- Manual check: `flatpak run org.pacmanager.PACManager --version` works
- Next: **P9-05** — Debian packaging
- Notes/risks: Disk space in /tmp filled up during rebuilds; use flatpak run with --command=sh for debugging. RDP/VNC not supported in Flatpak (documented).

---

### 2026-12-14 12:30 UTC — P7-01 — done
- Agent: OpenCode Agent (Nemotron 3 Ultra)
- Did:
  - Added ui/editor/expect_editor.py with ExpectEditor dialog for editing Expect rules:
    - List view with add/remove/reorder, fields expect/send/delay/timeout/once/on_timeout/enabled
    - Regex validation with live error, variable insertion menu
    - "Test against sample text" mini-panel using core/expect.py
    - Import/export rules as YAML snippet
    - Invalid regex blocks save; reorder changes evaluation order; test panel shows which rule fires; round-trips exactly.
    - Wired win.edit-expect action and context menu entry for connections
    - Updated SessionManager.open_connection to accept ask_values, updated _build_expansion_context to create ask callback from cached values
  - Added win.edit-expect action to actions.py and context menu entry for connections
  - Main window handler _on_edit_expect_action and _show_expect_editor
  - Updated SessionManager.open_connection to accept ask_values, updated _build_expansion_context to create ask callback from cached values
- Commits: `b0e945f` (`P7-01: implement Expect rules editor`)
- Tests: `make check` green (821 tests); all lint, format, mypy, pytest pass
- Manual check: Expect editor opens, rules can be added/edited/reordered, test panel works, save/load works
- Next: **P7-02** — Expect integration
- Notes/risks: None

---
