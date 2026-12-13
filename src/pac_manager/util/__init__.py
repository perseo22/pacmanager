"""Small shared utilities (XDG paths, async I/O, subprocesses, text, session type)."""

from pac_manager.util.paths import (
    ensure_dir,
    env_path,
    xdg_cache_home,
    xdg_config_home,
    xdg_data_home,
    xdg_state_home,
)
from pac_manager.util.session_type import (
    SessionType,
    SessionTypeInfo,
    detect_session_type,
    get_feature_flags,
    get_wayland_limitations,
    is_tty,
    is_wayland,
    is_x11,
    should_show_wayland_toast,
)
from pac_manager.util.subprocess import (
    LocalCommandError,
    LocalCommandResult,
    run_local_command,
    run_local_commands,
)
from pac_manager.util.test_connection import (
    ConnectionTester,
    TestCancelled,
    TestError,
    TestResult,
    run_connection_test,
)

__all__ = [
    "ConnectionTester",
    "LocalCommandError",
    "LocalCommandResult",
    "SessionType",
    "SessionTypeInfo",
    "TestCancelled",
    "TestError",
    "TestResult",
    "detect_session_type",
    "ensure_dir",
    "env_path",
    "get_feature_flags",
    "get_wayland_limitations",
    "is_tty",
    "is_wayland",
    "is_x11",
    "run_connection_test",
    "run_local_command",
    "run_local_commands",
    "should_show_wayland_toast",
    "xdg_cache_home",
    "xdg_config_home",
    "xdg_data_home",
    "xdg_state_home",
]
