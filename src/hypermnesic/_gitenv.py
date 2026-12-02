"""LS-4451 — run git against the repo it is given, never the caller's git env.

Git exports ``GIT_DIR`` (plus, in some paths, ``GIT_WORK_TREE`` or
``GIT_INDEX_FILE``) to hooks run from a linked worktree. Inheriting those makes
``git -C <canonical repo>`` read the WORKTREE's HEAD and index, so a lane merge
advanced the canonical index checkpoint to a commit nobody indexed
(``VAULT_RECALL_GRAPH_INVALID``). Strip exactly those three variables at every
git spawn.
"""

from __future__ import annotations

import os

_GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")


def clean_env() -> dict[str, str]:
    """``os.environ`` minus the variables that redirect git at another checkout."""
    env = os.environ.copy()
    for name in _GIT_LOCATION_VARS:
        env.pop(name, None)
    return env
