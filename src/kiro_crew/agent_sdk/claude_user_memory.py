"""Where Claude Code's user memory files are, and whether a session may miss one.

The seam application code reads these through: it may not import ``kiro_crew.acp``.
"""

from __future__ import annotations

from kiro_crew.acp.claude_settings_sources import (
    a_source_withholds_user_memory,
    claude_config_dir,
    next_launch_loads_user_memory,
)

__all__ = [
    "a_source_withholds_user_memory",
    "claude_config_dir",
    "next_launch_loads_user_memory",
]
