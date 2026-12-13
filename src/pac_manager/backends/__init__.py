"""Session backend, PTY helpers, protocol codec, and external launchers."""

from pac_manager.backends.external import (  # noqa: F401
    ExternalHandle,
    get_stderr_lines,
    launch,
    run_detached,
    terminate,
)
