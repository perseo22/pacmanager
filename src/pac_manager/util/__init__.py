"""Small shared utilities (XDG paths, async I/O, subprocesses, text)."""

from pac_manager.util.paths import (
    ensure_dir,
    env_path,
    xdg_cache_home,
    xdg_config_home,
    xdg_data_home,
    xdg_state_home,
)
from pac_manager.util.subprocess import (
    LocalCommandError,
    LocalCommandResult,
    run_local_command,
    run_local_commands,
)

__all__ = [
    "LocalCommandError",
    "LocalCommandResult",
    "ensure_dir",
    "env_path",
    "run_local_command",
    "run_local_commands",
    "xdg_cache_home",
    "xdg_config_home",
    "xdg_data_home",
    "xdg_state_home",
]
