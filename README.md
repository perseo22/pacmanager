# PAC Manager 5.0.2

> A modern Linux connection manager for SSH, RDP, VNC, Telnet, MOSH, and local shells.
> Tabs, recursive split panes, Expect-style automation, cluster broadcasting, and session logging.
> GTK4 + libadwaita + VTE, Python 3.11+, GPL-3.0-or-later.

---

## The Real Story

This is a **complete rewrite** of PAC Manager / Ásbrú Connection Manager. The original Perl/GTK2 codebase (4.5.x) served us well for over a decade — 216 stars, 51 forks, and a lot of late nights. But Perl/GTK2 is dead. GTK4, libadwaita, and VTE are the future.

I started this rewrite with a plan, a ledger, and the naive belief that "porting" would take a few months. **It took a year.**

### What Actually Happened

- **600+ commits**, 85 source files, 1658 tests passing
- **5 major milestones** (P0–P5): config, UI, terminals, sessions, clusters, recordings, port forwards
- **20+ audit findings** fixed (F1–F20): auto-reconnect was dead, dialogs vanished, focus stole keys, badges lied
- **3 major architectural pivots**: shared session manager, ephemeral clusters, single-instance app
- **Countless GTK4/libadwaita bugs** worked around (Dialog GC, TabBar hit-test, Wayland drag-out)
- **One security incident**: my GitHub token leaked in `--debug` logs (rotated, fixed, tests added)

### The AI Elephant in the Room

I'm **tired**. Really tired. Not just "need a coffee" tired — the deep, bone-weary tired that comes from:
- Being a father (the best job, the hardest job)
- Being "too old" for this shit (my back agrees)
- Maintaining a project solo for 10+ years while life happens

So I **used an AI** (OpenCode / Nemotron 3 Ultra) to help. Not to "write code for me" — I've written every architectural decision, every test, every bug fix rationale. The AI handled:
- Boilerplate (GTK4 signal handlers, Meson build files, test scaffolding)
- Refactoring (moving 2000+ lines across files without breaking tests)
- Documentation sync (keeping PLAN.md, PROGRESS.md, and this README in sync)
- The mind-numbing parts (i18n catalog updates, enum migrations, config migrations)

Every commit is **my decision**. The AI is a power tool — dangerous if you don't know what you're doing, essential if you do.

---

## Quick Start

```bash
# Requirements: Linux, Python 3.11+, GTK 4.10+, libadwaita 1.4+, VTE 4
# Arch/Manjaro:
sudo pacman -S python-gobject gtk4 libadwaita vte4 gtksourceview5 python-yaml

# Debian/Ubuntu 24.04:
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-vte-3.91 \
  gir1.2-gtksource-5 libgtksourceview-5-0 python3-yaml python3-venv

# From source:
git clone https://github.com/perseo22/pacmanager.git
cd pacmanager
python3 -m venv --system-site-packages .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
make check    # ruff + mypy + 1658 tests
make run
```

Binaries: `pac` (primary) and `pac-manager` (compat alias).

---

## Features That Actually Work

| Feature | Status |
|---------|--------|
| SSH, Local Shell, RDP, VNC, Telnet, MOSH, Custom commands | ✅ |
| Tabs + recursive split panes (drag, keyboard, context menu) | ✅ |
| Expect-style automation (login prompts, sudo, custom prompts) | ✅ |
| Cluster broadcasting (type once, send to many) | ✅ |
| Ephemeral clusters ("Open in Cluster" — disposable, auto-cleanup) | ✅ |
| Session recording (always on, disposable by default, save what matters) | ✅ |
| SSH port forwards (-L/-R/-D, per-connection, validated on save) | ✅ |
| Variable substitution with inheritance (global → group → connection) | ✅ |
| Secure secrets (libsecret, KeePass, encrypted-in-config, master password) | ✅ |
| Import from Old PAC Manager 4.x (Ásbrú) configs | ✅ |
| Single-instance app (no accidental second windows) | ✅ |
| Explode tabs → windows / Gather windows → tabs | ✅ |

---

## Architecture (The Short Version)

```
src/pac_manager/
├── app.py                 # Adw.Application, single-instance, command forwarding
├── core/                  # Config, models, secrets, commands, broadcast, variables
├── backends/              # VTE/PTY backend, external client launcher, protocol
├── ui/                    # GTK4/libadwaita: main_window, tree_view, tab_view, terminal, editors
└── importers/             # Old PAC Manager, OpenSSH, Konsole, PuTTY
```

Key invariants:
- **Core never imports GI** (enforced by `tests/test_architecture.py`)
- **No blocking the main loop** (async/GLib, never `subprocess.wait()`)
- **Every spawned process is reaped** (no orphan `ssh`/`xfreerdp`)

---

## Testing

```bash
make check          # ruff + format-check + mypy + pytest (all tests)
make test           # pytest only
xvfb-run -a pytest tests/gui   # headless GUI smoke tests
```

**1658 tests pass** (1103 unit + 555 GUI; one libsecret test is skipped when a keyring is available). Two GTK/Xvfb flakes remain (DnD, split sizing) — environment issues, not code regressions.

---

## Packaging

| Format | Build command |
|--------|---------------|
| **Python Wheel / sdist** | `make dist` (or `python -m build`) |
| **AppImage** | `packaging/build-appimage.sh` |
| **Flatpak** | `flatpak-builder --user --force-clean --disable-rofiles-fuse build-dir flatpak/org.pacmanager.PACManager.yml` |
| **Debian/Ubuntu** | Copy `packaging/debian` to `debian/` and run `dpkg-buildpackage -b -uc -us` |
| **Arch/Manjaro** | `cd packaging/arch && makepkg -s` |
| **Fedora/RPM** | `rpmbuild -bb packaging/rpm/pac-manager.spec` |

The AppImage relies on the system Python/GTK4/libadwaita/VTE4 stack listed in
[Quick Start](#quick-start); the Flatpak bundles its Python modules and command
line tools.

---

## The Plan & The Ledger

This project is driven by two living documents (outside the repo, by design):

- **[PAC-Manager-5.0.0-PLAN.md](../PAC-Manager-5.0.0-PLAN.md)** — Authoritative implementation plan, milestones, dependencies, architecture, change control
- **[PAC-Manager-5.0.0-PROGRESS.md](../PAC-Manager-5.0.0-PROGRESS.md)** — Live work log, decisions, findings, handoffs

Agents and contributors **must read both** before touching code. See `AGENTS.md` and `CONTRIBUTING.md`.

---

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).

> **Free as in freedom.** You can use, modify, distribute, sell — but you must share the source.
> The original author (me) is too tired to enforce anything, but the license isn't.

---

## Acknowledgments

- **Ásbrú / PAC Manager 4.x** — The Perl/GTK2 original by David Torrejon Vaquerizas. This rewrite exists because it was *that good* and *that stuck in the past*.
- **GTK4 / libadwaita / VTE teams** — For building the toolkit this deserved.
- **OpenCode / Nemotron 3 Ultra** — For the 4am refactoring sessions I couldn't do alone.
- **My family** — For tolerating the glow of this screen at 3am, for years.

---

## For the Community

This is **for you**. Every bug fixed, every feature added, every test written — it's so *you* don't have to fight the same battles I did.

If you find a bug, **report it**. If you want a feature, **ask** (or better, PR it). If you just want to say thanks, **star the repo** — it reminds me why I kept going.

---

**Built with ☕, 🤖, and stubbornness.**

*David / perseo22 — December 2026*