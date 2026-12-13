"""Small, dependency-free check of MCP inputSchema before remote dispatch.

Checks the common JSON Schema constraints used by MCP tools. Unknown schema
keywords are intentionally not interpreted as permissions or extra guarantees.
"""
from __future__ import annotations

from typing import Any

# Shared by MCP discovery, ACP dispatch and subagent tool filtering.
DEFERRED_TOOL_SEARCH_NAME = "mcp__kiro_byo__tool_search"
DEFERRED_TOOL_ACTIVE_LIMIT = 12
NATIVE_TOOL_CATALOGUE = "kiro-byo-native"


def _matches_type(value: Any, kind: str) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "null":
        return value is None
    return True  # Forward-compatible with schema types we do not understand.


def _validate(value: Any, schema: dict[str, Any], path: str, depth: int) -> str | None:
    if depth > 12:  # Bound validation work on untrusted remote schemas.
        return None
    declared = schema.get("type")
    kinds = [declared] if isinstance(declared, str) else declared
    if isinstance(kinds, list) and kinds and all(isinstance(k, str) for k in kinds):
        if not any(_matches_type(value, kind) for kind in kinds):
            return f"{path}: expected {' or '.join(kinds)}"
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        return f"{path}: value is not one of the permitted enum values"
    if "const" in schema and value != schema["const"]:
        return f"{path}: value does not match const"
    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    return f"{path}.{key}: required property missing"
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key, item in value.items():
                child_schema = properties.get(key)
                if isinstance(child_schema, dict):
                    error = _validate(item, child_schema, f"{path}.{key}", depth + 1)
                    if error:
                        return error
                elif key not in properties and schema.get("additionalProperties") is False:
                    return f"{path}.{key}: additional property not allowed"
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            error = _validate(item, schema["items"], f"{path}[{index}]", depth + 1)
            if error:
                return error
    return None


def validate_mcp_arguments(arguments: dict[str, Any], input_schema: Any) -> str | None:
    """Return a safe validation error, or None if no supported rule fails."""
    if not isinstance(input_schema, dict) or not input_schema:
        return None  # Older MCP servers may not advertise a schema.
    return _validate(arguments, input_schema, "$", 0)


def validate_mcp_result(result: dict[str, Any], output_schema: Any) -> bool:
    """Validate presence and the supported local schema subset, no URI access.

    This does not certify full JSON Schema 2020-12 conformance. Unknown schema
    keywords remain peer-owned constraints; the result is still untrusted.
    """
    if "structuredContent" not in result:
        return False
    if isinstance(output_schema, bool):
        return output_schema
    if not isinstance(output_schema, dict):
        return False
    return _validate(result["structuredContent"], output_schema, "$", 0) is None
