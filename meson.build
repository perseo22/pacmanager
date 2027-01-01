# PAC Manager - Meson build definition
# Copyright (C) 2026 David
# SPDX-License-Identifier: GPL-3.0-or-later

project(
    'pac-manager',
    version: '5.0.0',
    license: 'GPL-3.0-or-later',
    default_options: [
        'warning_level=2',
        'werror=false',
        'python.install_env=prefix',
    ],
    meson_version: '>= 1.0.0',
)

# Python interpreter
python = find_program('python3', required: true)

# Python module for installing Python packages
python_module = import('python')
python_installation = python_module.find_installation('python3', required: true)

# Python version for site-packages path (e.g., "3.11")
python_version_str = run_command(python_installation, '-c', 'import sys; print(".".join(sys.version.split(".")[:2]))', check: true).stdout().strip()

# Python dependencies
pyyaml_dep = dependency('python3', modules: 'yaml', required: true)
pygobject_dep = dependency('pygobject-3.0', required: true)
# Check for GTK4, libadwaita, VTE via pkg-config
gtk_dep = dependency('gtk4', required: true, version: '>= 4.10')
adw_dep = dependency('libadwaita-1', required: true, version: '>= 1.4')
vte_dep = dependency('vte-2.91', required: true)

# Version
version = meson.project_version()

# Installation directories (built-in options)
# prefix, libdir, datadir, localedir, mandir are built-in
# Use meson.get_option() for user options, or access built-in directly

# Source directory
src_dir = 'src'

# Python package installation
# Python modules are installed via python.install_sources() to the correct site-packages

# Install all Python modules
python_sources = [
    '__main__.py',
    '__init__.py',
    'app.py',
    'cli.py',
    'constants.py',
    'logging_setup.py',
    'i18n.py',
    'sessions.py',
    'core/__init__.py',
    'core/model.py',
    'core/tree.py',
    'core/config.py',
    'core/schema.py',
    'core/variables.py',
    'core/profiles.py',
    'core/commands.py',
    'core/expect.py',
    'core/log_rules.py',
    'core/wol.py',
    'core/errors.py',
    'core/broadcast.py',
    'core/migrations.py',
    'secrets/__init__.py',
    'secrets/base.py',
    'secrets/libsecret_store.py',
    'secrets/keepass_store.py',
    'secrets/memory_store.py',
    'secrets/migrate_blowfish.py',
    'secrets/service.py',
    'backends/__init__.py',
    'backends/protocol.py',
    'backends/session_backend.py',
    'backends/client.py',
    'backends/pty.py',
    'backends/external.py',
    'importers/__init__.py',
    'importers/asbru.py',
    'ui/__init__.py',
    'ui/main_window.py',
    'ui/tree_view.py',
    'ui/tab_view.py',
    'ui/pane.py',
    'ui/terminal.py',
    'ui/terminal_themes.py',
    'ui/menus.py',
    'ui/actions.py',
    'ui/feedback.py',
    'ui/dialogs.py',
    'ui/quick_connect.py',
    'ui/pipe_view.py',
    'ui/pcc.py',
    'ui/import_dialog.py',
    'ui/preferences.py',
    'ui/editor/__init__.py',
    'ui/editor/connection_editor.py',
    'ui/editor/group_editor.py',
    'ui/editor/cluster_editor.py',
    'ui/editor/macro_editor.py',
    'ui/editor/expect_editor.py',
    'ui/editor/ask_dialog.py',
    'ui/editor/keybindings_editor.py',
    'ui/widgets/__init__.py',
    'util/__init__.py',
    'util/paths.py',
    'util/deps.py',
    'util/session_type.py',
    'util/test_connection.py',
    'util/subprocess.py',
]

# Install the Python package as ``site-packages/pac_manager``.
# ``install_subdir`` keeps the package directory itself at the root of the
# installation directory (``install_sources`` would preserve the leading
# ``src/`` component and install ``site-packages/src/pac_manager`` instead).
install_subdir(
    join_paths(src_dir, 'pac_manager'),
    install_dir: python_installation.get_install_dir(),
    exclude_directories: ['__pycache__'],
)

# Install data files
# Desktop file
install_data(
    'data/org.pacmanager.PACManager.desktop',
    install_dir: join_paths(get_option('datadir'), 'applications'),
    rename: 'org.pacmanager.PACManager.desktop',
)

# AppStream metainfo
install_data(
    'data/org.pacmanager.PACManager.metainfo.xml',
    install_dir: join_paths(get_option('datadir'), 'metainfo'),
    rename: 'org.pacmanager.PACManager.metainfo.xml',
)

# CSS
install_data(
    'data/styles/pac-manager.css',
    install_dir: join_paths(get_option('datadir'), 'pac-manager', 'styles'),
    rename: 'pac-manager.css',
)

# Icons - scalable
install_data(
    'data/icons/hicolor/scalable/apps/org.pacmanager.PACManager.svg',
    install_dir: join_paths(get_option('datadir'), 'icons', 'hicolor', 'scalable', 'apps'),
)

# Icons - symbolic
install_data(
    'data/icons/hicolor/symbolic/apps/org.pacmanager.PACManager-symbolic.svg',
    install_dir: join_paths(get_option('datadir'), 'icons', 'hicolor', 'symbolic', 'apps'),
)

# Icons - PNG variants
icon_sizes = ['16x16', '32x32', '48x48', '64x64', '128x128', '256x256']
foreach size : icon_sizes
    install_data(
        'data/icons/hicolor/' + size + '/apps/org.pacmanager.PACManager.png',
        install_dir: join_paths(get_option('datadir'), 'icons', 'hicolor', size, 'apps'),
    )
    install_data(
        'data/icons/hicolor/' + size + '/apps/org.pacmanager.PACManager-symbolic.png',
        install_dir: join_paths(get_option('datadir'), 'icons', 'hicolor', size, 'apps'),
    )
endforeach

# Translations
languages = ['es', 'fr', 'it', 'de', 'zh_CN', 'ja']
foreach lang : languages
    install_data(
        'po/@0@/LC_MESSAGES/pac-manager.mo'.format(lang),
        install_dir: join_paths(get_option('localedir'), lang, 'LC_MESSAGES'),
        rename: 'pac-manager.mo',
    )
endforeach

# Man page
if get_option('man_page')
    build_date = run_command(python_installation, '-c', 'import datetime; print(datetime.date.today().strftime("%Y-%m-%d"))', check: true).stdout().strip()
    man_page = configure_file(
        input: 'man/pac.1.in',
        output: 'pac.1',
        configuration: {
            'VERSION': version,
            'BUILD_DATE': build_date,
        },
    )
    install_man(man_page)
endif

# Scripts
install_data(
    'scripts/fake-ssh.py',
    install_dir: join_paths(get_option('datadir'), 'pac-manager', 'scripts'),
)

# Unit tests
if get_option('enable_tests')
    test_py = find_program('python3', required: true)
    test_args = ['-m', 'pytest', 'tests', '-v', '--tb=short']

    if not get_option('enable_gui_tests')
        test_args += ['-m', 'not gui']
    endif

    test('unit-tests', test_py, args: test_args, env: {'PYTHONPATH': join_paths(meson.current_source_dir(), 'src')})
endif

# Custom targets for development
run_pac = custom_target(
    'run-pac',
    input: join_paths(src_dir, 'pac_manager', '__main__.py'),
    output: 'run-pac.stamp',
    command: [python, '-m', 'pac_manager'],
    build_by_default: false,
)

# Entry point scripts
pac_script = configure_file(
    input: 'scripts/pac.in',
    output: 'pac',
    configuration: {'PYTHON': python_installation.path()},
    install: true,
    install_dir: get_option('bindir'),
    install_mode: 'rwxr-xr-x',
)

pac_manager_script = configure_file(
    input: 'scripts/pac-manager.in',
    output: 'pac-manager',
    configuration: {'PYTHON': python_installation.path()},
    install: true,
    install_dir: get_option('bindir'),
    install_mode: 'rwxr-xr-x',
)

# Package metadata for distribution
pkg = import('pkgconfig')
pkg.generate(
    name: 'PAC Manager',
    description: 'Modern Linux connection manager',
    version: version,
    requires: ['gi-4.0', 'python3'],
)

# Summary (printed via meson's built-in summary)
# meson.summary() is deprecated, using built-in summary instead