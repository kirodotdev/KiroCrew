"""Whether a Claude Code session may miss one of the user's own memory files.

The seam application code reads this through: it may not import ``kiro_crew.acp``.
"""

from __future__ import annotations

from kiro_crew.acp.claude_settings_sources import (
    a_source_withholds_user_memory,
    next_launch_loads_user_memory,
)

__all__ = [
    "a_source_withholds_user_memory",
    "next_launch_loads_user_memory",
]
