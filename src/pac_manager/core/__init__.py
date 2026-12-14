"""Pure domain logic (config, tree, variables, profiles, commands, Expect).

This package must never import ``gi``; see plan §4.1 and the architecture guard
test added in P0-07.
"""

from pac_manager.core.broadcast import ClusterCoordinator  # noqa: F401
