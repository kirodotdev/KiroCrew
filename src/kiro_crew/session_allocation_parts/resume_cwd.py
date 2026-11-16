"""Whether loading a saved session would restore it outside its own folder.

``get_or_create`` reads it on every start that reloads a saved session and
re-exports it for the callers that import it from there.
"""

from __future__ import annotations

import os
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CWD_BOUND_SESSIONS


def _resume_would_move_the_session(provider: Any, stored_cwd: str) -> bool:
    """Whether loading *provider*'s saved session would restore it outside its own folder.

    Only for a harness in ``ACP_BACKENDS_CWD_BOUND_SESSIONS``, which serves a session
    only in the directory it was created in. A saved session with no recorded folder
    (its project was cleared) counts as moved: a fresh session with the conversation
    replayed is always correct there, and a load in the wrong folder is not.
    """
    backend = getattr(getattr(provider, "client", None), "backend", None)
    if not (isinstance(backend, str) and backend in ACP_BACKENDS_CWD_BOUND_SESSIONS):
        return False
    cwd = getattr(provider, "cwd", "")
    if not stored_cwd or not isinstance(cwd, str) or not cwd:
        return True
    return os.path.normpath(stored_cwd) != os.path.normpath(cwd)
