"""Shared, vendor-neutral projection of Crew function tools and native token counts.

Only wire-format differences are parameters. No Provider identity, network I/O,
extra runtime dependency, policy selection, or automatic capability inference.
"""
from __future__ import annotations

from typing import Any, Literal


ToolShape = Literal["flat", "schema", "wrapped"]


def project_function_tools(
    tools: list[dict[str, Any]] | None, *, shape: ToolShape, strict: bool = False
) -> list[dict[str, Any]]:
    projected: list[dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            continue
        fn = tool.get("function")
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str):
            continue
        schema = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {"type": "object", "properties": {}}
        if shape == "schema":
            row: dict[str, Any] = {"name": fn["name"], "input_schema": schema}
        else:
            row = {"name": fn["name"], "parameters": schema}
        description = fn.get("description")
        if isinstance(description, str) and (description or shape == "wrapped"):
            row["description"] = description
        if shape == "wrapped":
            projected.append({"type": "function", "function": row})
        else:
            if shape == "flat":
                row = {"type": "function", **row}
                if strict and isinstance(fn.get("strict"), bool):
                    row["strict"] = fn["strict"]
            projected.append(row)
    return projected


def native_token_count(value: Any) -> int:
    """Preserve the four native adapters' nonnegative finite number rule."""
    return max(0, int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and value not in (float("inf"), float("-inf")) else 0
