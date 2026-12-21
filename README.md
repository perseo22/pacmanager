# PAC Manager 5.0.0

PAC Manager is a Linux desktop connection manager. It keeps a tree of saved
connection profiles (SSH, local shell, RDP, VNC, Telnet, MOSH, custom
commands), groups them, and opens sessions in tabs and recursive split panes.
SSH, MOSH, Telnet, and local shells run inside the application under VTE; RDP
and VNC are launched as external client windows.

This repository is a full rewrite of PAC Manager / Ásbrú Connection Manager
for GTK4, libadwaita, and VTE, written in Python 3.11+.

> **Status: early foundation.** The P0 milestone provides the command line,
> XDG paths and logging, an empty application window, CI, architecture
> guards, and these docs. Connection profiles, import, secrets, and terminals
> arrive in later milestones. Do not rely on it for daily work yet.

The authoritative implementation plan and live status ledger are maintained
next to this repository:

- [Implementation plan](../PAC-Manager-5.0.0-PLAN.md)
- [Progress ledger](../PAC-Manager-5.0.0-PROGRESS.md)

## Requirements

- Linux with X11 or Wayland
- Python 3.11 or newer
- GTK 4.10+, libadwaita 1.4+, and VTE 4 (VTE is used from P3 onward)
- GtkSourceView 5 (optional): rich syntax highlighting in the cluster script
  editor; without it the editor falls back to a plain monospaced text view
- PyGObject and PyYAML from distribution packages; PyGObject is intentionally
  not a `pip` dependency
- For a from-source development run: `git`, `make`, and the Python `venv`
  module

Package names differ by distribution. On Arch/Manjaro:

```sh
sudo pacman -S python-gobject gtk4 libadwaita vte4 gtksourceview5 python-yaml
```

On Debian/Ubuntu (24.04):

```sh
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-vte-3.91 gir1.2-gtksource-5 libgtksourceview-5-0 python3-yaml python3-venv
```

## Quick start (from a fresh shell)

```sh
git clone <repository-url> pac-manager
cd pac-manager
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
make check
make run
```

`--system-site-packages` is required so the virtualenv can see the
distribution's PyGObject and GTK/libadwaita typelibs. PyYAML and the
development tools are installed into `.venv`.

`make run` opens the application window. Closing the last window quits the
application; there is no tray icon.

## Command line

After the editable install, both `pac` and the compatibility alias
`pac-manager` are available:

```sh
pac --version                     # PAC Manager 5.0.0
pac --no-ui --config FILE         # validate a config; exit 0 valid, 3 invalid
pac --list --config FILE          # uuid<TAB>name<TAB>type
pac --help                        # all options (plan §10.1)
```

The full option set is defined in the plan (§10). `--version`, `--help`,
`--list`, `--list-json`, `--dump-config`, and `--no-ui` work without a
display. `--import` reports that the importer is not available yet; it lands
in a later milestone.

## Testing and quality gates

```sh
make check        # ruff check + ruff format --check + mypy + pytest
make test         # pytest only
make test-cov     # pytest with coverage
make fmt          # reformat and auto-fix
```

GUI smoke tests live in `tests/gui` and need a display:

```sh
pytest tests/gui
xvfb-run -a pytest tests/gui      # headless, as CI does
```

If neither `DISPLAY` nor `WAYLAND_DISPLAY` is set, GUI tests skip.

## Packaging

```sh
make dist         # builds dist/pac_manager-5.0.0-py3-none-any.whl
```

Native `.deb`/`.rpm`/Arch packages, Meson install, and Flatpak arrive in the
P9 milestone. The wheel is a development artifact, not the release format.

## Project layout

```text
src/pac_manager/     application: cli, app, constants, logging, core, ui, ...
tests/unit/          GTK-free unit tests
tests/gui/           window smoke tests (skipped without a display)
tests/test_architecture.py   layering/import guards
data/styles/         application CSS
.github/workflows/   CI: lint, unit matrix, Xvfb GUI smoke
docs/ARCHITECTURE.md architecture summary
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow, commit
conventions, and quality gates. Agents should read [AGENTS.md](AGENTS.md)
first.

## License

PAC Manager is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License, version 3 or (at your option) any
later version. See [LICENSE](LICENSE).

The installed binary is `pac`; `pac-manager` is kept as a compatibility
alias.
