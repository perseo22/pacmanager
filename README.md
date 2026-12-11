# PAC Manager 5.0.0

PAC Manager is a Linux desktop connection manager. It keeps a tree of saved
connection profiles (SSH, local shell, RDP, VNC, Telnet, MOSH, custom
commands), groups them, and opens terminals in tabs and recursive split panes.
SSH, MOSH, Telnet, and local shells run inside the application under VTE;
RDP and VNC are launched as external client windows.

This repository is a full rewrite of PAC Manager / Ásbrú Connection Manager
for GTK4, libadwaita, and VTE, written in Python 3.11+.

## Status

Early foundation work. The repository currently contains the project skeleton
only (P0-01). The application window, domain model, terminal plumbing, and
packaging land in later milestone tasks.

The authoritative implementation plan and live status ledger live outside this
repository:

- `../PAC-Manager-5.0.0-PLAN.md` — scope, architecture, and task breakdown
- `../PAC-Manager-5.0.0-PROGRESS.md` — current task, handoff, and work log

## Requirements

- Linux (X11 or Wayland)
- Python 3.11 or newer
- GTK 4.10+, libadwaita 1.4+, VTE 4
- PyGObject and PyYAML (distribution packages; no runtime `pip install`)

Development quick-start instructions (virtualenv, `make check`, running the
app) are added in P0-02 and P0-08.

## License

PAC Manager is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License, version 3 or (at your option) any
later version. See [`LICENSE`](LICENSE).

The installed binary is `pac` (with `pac-manager` kept as a compatibility
alias).
