"""How many seconds an agent-channel approval card was configured to wait, as written.

Read by :func:`kiro_crew.channel._channel_approval_window_secs`, which decides the
card's wait from it.
"""

from __future__ import annotations

import json

from kiro_crew.config.fields import _safe_int
from kiro_crew.config.loader import config_local_path, config_path, read_endorsed_config_text
from kiro_crew.config.resolution import _deep_merge
from kiro_crew.constants import TOOL_APPROVAL_TIMEOUT


def written_approval_window() -> int:
    """``agent.tool_approval_timeout_secs`` as ``config.json`` and ``config.local.json`` state it.

    The two documents merge the way the load merges them, the overlay winning key by
    key. The number is read the way the load reads an integer (a numeric string or an
    integral float counts, anything else reads as the default) and BEFORE the load's
    clamps, so a number the loader pulls under the turn ceiling is still the number
    that was written. The field default when neither document states a usable one.
    """
    default = int(TOOL_APPROVAL_TIMEOUT)
    merged: dict = {}
    for path in (config_path(), config_local_path()):
        try:
            document = json.loads(read_endorsed_config_text(path))
        except (OSError, ValueError):
            continue
        if isinstance(document, dict):
            merged = _deep_merge(merged, document)
    agent = merged.get("agent")
    written = agent.get("tool_approval_timeout_secs") if isinstance(agent, dict) else None
    return _safe_int(written, default)
