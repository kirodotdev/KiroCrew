"""Tool declarations of the ``control`` domain of ``kirocrew-core``.

The builder lives in :mod:`kiro_crew.mcp_tools.control_parts.schemas`, an owner module of
:mod:`kiro_crew.mcp_tools.control` that imports none of that domain's handlers (see the
package docstring).
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_tools.control_parts.schemas import schemas

__all__ = ["advertised", "schemas"]


def advertised() -> list[dict[str, Any]]:
    from kiro_crew.slack.features import conductor_mode_offered

    tools = schemas()
    if conductor_mode_offered():
        return tools
    return [tool for tool in tools if tool["name"] != "suggest_crew_mode"]
