"""A dispatched item's report file must be one its worker can write.

With the sandbox on, a session can write only its own scratch folder, and a conductor
cannot read a worker's. So there a ``file`` bar in any scratch folder never passes: the
worker's write is refused, or the evaluator finds no file.
"""

from __future__ import annotations

import os
from typing import Any

#: The refusal's ``code`` on the record route.
CODE_BAR_IN_SCRATCH = "acceptance_path_in_scratch"


def _folded(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def scratch_refusal(acceptance: Any) -> str:
    """Why *acceptance* names a report file in a scratch folder, or ``""``.

    The conductor's path is compared as text and never looked up: a lookup of an
    unscreened path can reach a network share. A symlink into a scratch folder is
    therefore not seen. Blocking: resolves the scratch root.
    """
    from kiro_crew.agent_scratch import scratch_root
    from kiro_crew.config.loader_locations import workspace_root

    if not isinstance(acceptance, dict) or acceptance.get("kind") != "file":
        return ""
    path = acceptance.get("path")
    if acceptance.get("exists") is False or not isinstance(path, str):
        return ""
    named = os.path.expanduser(path)
    if not os.path.isabs(named):
        return ""
    root = scratch_root()
    roots = {_folded(str(root)), _folded(os.path.realpath(root))}
    if not any(_folded(named).startswith(r + os.sep) for r in roots):
        return ""
    return (
        f"acceptance path {path} is in a scratch folder, which belongs to one session: with "
        "the sandbox on, no other session can write or read it. Name a path in the "
        f"project folder, or under {workspace_root(create=False)} when no new file may go "
        "there, in the seed too, then dispatch again. Nothing was created."
    )
