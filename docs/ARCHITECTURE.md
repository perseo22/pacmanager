# Architecture

A summary of the architecture in plan §4. The plan is authoritative; this
document is a map for people reading the code.

## Layering

```
Presentation   pac_manager/ui/*          GTK4/libadwaita widgets, no business logic
     ▲ Gio.SimpleAction, signals, property bindings
Application    app.py, ui controllers    actions, windows, tabs, view models
     ▲ method calls (async for I/O)
Domain         pac_manager/core/*        config, tree, variables, profiles, commands
     ▲ interfaces
Infrastructure secrets/*, backends/*, logging, importers, packaging
```

The hard rule is **`pac_manager/core` must never import `gi`**. The domain is
pure Python so it can be tested without a display, and the boundary is
enforced mechanically:

- `core`, `secrets`, and `backends/protocol.py` are GTK-free.
- `ui` must not import `backends.session_backend` (the process entry point);
  it talks to `backends.client`.
- Every module in plan §4.3 exists.

`tests/test_architecture.py` parses imports as ASTs, so conditional and
function-local imports are caught too.

## Module map (plan §4.3)

| Module | Owns |
|---|---|
| `core/model.py` | entity dataclasses and validation |
| `core/config.py` | load/save/migrate, atomic writes, backups |
| `core/tree.py` | tree invariants and operations (no cycles, valid parents) |
| `core/variables.py` | substitution grammar and resolution |
| `core/commands.py` | argv construction per connection type |
| `core/expect.py` | pure Expect rule engine |
| `backends/protocol.py` | JSON-lines message codec and version |
| `backends/session_backend.py` | PTY lifecycle, expect loop, session logs |
| `backends/client.py` | spawn the backend, parse lines, deliver events |
| `ui/pane.py` | build/rebuild the `Gtk.Paned` tree from `PaneNode` |
| `ui/terminal.py` | VTE configuration, clipboard, search |
| `app.py` | lifecycle, action registration, window factory |

Planned but not yet implemented modules (catalogued in plan §4.2):
`core/schema.py`, `core/profiles.py`, `core/clusters.py`,
`core/logging_rules.py`, `core/wol.py`, `core/errors.py`, the secret stores,
`backends/pty.py`, `backends/external.py`, the importers, the remaining UI
(editors, menus, tree/tab views, dialogs), and `util/*`.

## Runtime object graph (plan §4.4)

```
PacManagerApplication
├─ ConfigStore              one instance, owns PACConfig
├─ SecretService            selected by config
├─ SessionManager           tracks running sessions
│   └─ SessionClient*       one per running VTE session
├─ ExternalProcessTracker   RDP/VNC children
├─ ClusterCoordinator
└─ PacManagerWindow*        usually one
    ├─ ConnectionTreeView
    ├─ Adw.TabView
    │   └─ TabPage*
    │       └─ PaneController (root PaneNode)
    │           └─ TerminalView* (VTE + SessionClient)
    └─ HeaderBar
```

## Opening a connection (plan §4.5)

1. `win.open-connection(uuid)` → `SessionManager.open(uuid)`.
2. `profiles.resolve()` merges global → group chain → connection → cluster
   variables.
3. `variables.expand()` substitutes command, environment, and pre-commands.
4. `secrets.get()` fetches a password or key passphrase when needed (async).
5. `commands.build()` produces an argv list plus environment.
6. `SessionClient.start()` spawns `python -m pac_manager.backends.session_backend`
   with a JSON `start` command.
7. The backend forks a PTY child and streams `output` events; the UI writes the
   bytes into VTE.
8. On child exit the backend emits `exit`; the tab closes or waits for Enter.
9. Post-commands run and the session log is finalized.

Typing goes VTE `commit` → `SessionClient.write()` → backend → PTY. Cluster
input mirrors to members with a loop guard. Resize is debounced into
`TIOCSWINSZ` plus `SIGWINCH`.

## Concurrency (plan §4.6)

- All GTK calls happen on the GLib main context.
- Backend stdout is read with a non-blocking reader attached to the main loop;
  never call blocking `readline()` in a callback.
- Wait for children with `GLib.child_watch_add` or asyncio; never blocking
  `os.waitpid`.
- Long work (large imports, migrations) runs in a thread pool or
  `asyncio.to_thread` and marshals back with `GLib.idle_add`.
- No `time.sleep` on the UI thread, no synchronous DNS or
  `keepassxc-cli`.

## Single instance and config locking (plan §4.7)

`Adw.Application` handles command lines. A second launch forwards its arguments
(`--start-uuid`, `--open-file`) to the primary instance and exits. Config writes
are guarded by an advisory `fcntl.flock` on `pac.yml.lock`; a conflicting
instance gets a clear error instead of a corrupted file. The store records
mtime and size after loading and detects external modification before saving.

## Errors (plan §4.8)

Domain code raises typed exceptions (`ConfigError`, `SecretError`,
`BackendError`, `ImportError`). The UI catches them at action boundaries and
shows an `Adw.AlertDialog` with a short message and expandable details. Raw
tracebacks are logged, never shown. A backend emits `error` before `exit`;
spawn failures log the resolved argv and `$PATH`.

## Logging (plan §4.9)

`logging_setup.configure(debug)` sets the root `pac_manager` logger. Defaults:
WARNING to stderr. With `--debug` or `PAC_MANAGER_DEBUG=1`: DEBUG to stderr and
a rotating file (5 × 2 MB) under the XDG state directory. Session logs are
separate user-facing files. All handlers redact known secrets and
`password|passwd|passphrase = value` patterns.

## Security baseline (plan §4.10)

- Argv lists only, never shell strings; never `shell=True`.
- Config files `0600`, directories `0700`; warn on world-readable files
  containing secrets.
- `<CMD:>` local commands require a one-time confirmation per connection,
  recorded as `allow_local_commands`.
- Secrets never travel as argv; they go through environment or askpass and are
  masked in logs.
- Imported YAML is parsed with `safe_load` and strict type validation.
- Flatpak sandboxing limits filesystem and network access; permissions are
  documented with the package.
