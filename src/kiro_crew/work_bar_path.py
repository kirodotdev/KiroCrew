"""A dispatched item's report file must be one its worker can write.

Each session's sandbox makes only its own scratch folder writable, and a conductor
cannot read a worker's. So a ``file`` bar in any scratch folder never passes: the
worker's write is refused, or the evaluator finds no file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: The refusal's ``code`` on the record route.
CODE_BAR_IN_SCRATCH = "acceptance_path_in_scratch"


def scratch_refusal(acceptance: Any) -> str:
    """Why *acceptance* names a path no worker can write, or ``""``. Blocking: resolves paths."""
    from kiro_crew.agent_scratch import scratch_root
    from kiro_crew.config.loader_locations import workspace_root

    path = acceptance.get("path") if isinstance(acceptance, dict) else None
    if not isinstance(path, str) or not Path(path).is_absolute():
        return ""
    if not Path(path).resolve().is_relative_to(scratch_root().resolve()):
        return ""
    return (
        f"acceptance path {path} is in a scratch folder, which only the session that owns it "
        "can write or read. Name a path in the project folder, or under "
        f"{workspace_root(create=False)} when no new file may go there, in the seed too, then "
        "dispatch again. Nothing was created."
    )
