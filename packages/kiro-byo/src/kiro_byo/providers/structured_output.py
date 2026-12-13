"""Opt-in, request-scoped JSON Schema output contract for installed wire codecs.

This is deliberately *not* a model/deployment certification. It accepts a
small, explicit portable Schema subset, refuses lossy coercion, and validates
the returned object locally. The normal ACP chat/tool path is unchanged.
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from typing import Any

from .base import ProviderError, UsageInfo

# Only implemented request bodies with documented native fields. A generic
# OpenAI-compatible relay can serialize these bytes, but may reject them; never
# confuse that with API entitlement or conformance.
_SCHEMA_WIRES: dict[str, tuple[str, str]] = {
    "openai-compatible": ("response_format", "chat_json_schema"),
    "openai-chat-completions": ("response_format", "chat_json_schema"),
    "openai-responses": ("text.format", "responses_json_schema"),
    "anthropic-messages": ("output_config.format", "messages_json_schema"),
    "gemini-interactions": ("response_format", "interactions_json_schema"),
    "gemini-generate-content": ("generationConfig.responseJsonSchema", "generate_content_json_schema"),
    "cohere-v2": ("response_format", "cohere_json_schema"),
}
_ALLOWED_KEYS = frozenset({"type", "description", "properties", "required", "additionalProperties", "items", "enum"})
_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})
_MAX_SCHEMA_BYTES = 16384
_MAX_RESULT_BYTES = 1024 * 1024
_MAX_DEPTH = 8
_MAX_NODES = 128


class StructuredOutputError(ProviderError):
    """Fail closed on malformed schemas, unsupported codecs and bad results."""

    def __init__(self, message: str):
        super().__init__(message, failover_allowed=False)


@dataclass(frozen=True)
class StructuredResult:
    value: dict[str, Any]
    served_model: str
    usage: UsageInfo
    # No raw output, original schema, user content or credentials in traces.
    transport: str
    source: str = "response_validated_locally_not_deployment_certified"


def schema_wire_contract(transport: str) -> tuple[str, str, str]:
    row = _SCHEMA_WIRES.get(str(transport or "").strip().lower())
    if row is None:
        return "unmapped", "", "no_reviewed_structured_output_wire"
    return "encodable", row[0], "request_scoped_schema_wire_unverified_endpoint"


def _is_json_primitive(value: Any) -> bool:
    return value is None or type(value) in (str, bool, int) or (type(value) is float and math.isfinite(value))


def validate_schema(schema: Any) -> dict[str, Any]:
    """Accept a bounded strict subset, never rewrite unknown JSON Schema.

    Every object requires all declared keys and forbids additional properties.
    This avoids pretending unsupported constraints were enforced remotely.
    """
    if not isinstance(schema, dict):
        raise StructuredOutputError("JSON Schema must be an object")
    try:
        size = 0
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for chunk in encoder.iterencode(schema):
            size += len(chunk.encode("utf-8"))
            if size > _MAX_SCHEMA_BYTES:
                raise StructuredOutputError("JSON Schema exceeds the request size limit")
    except (TypeError, ValueError, RecursionError) as exc:
        raise StructuredOutputError("JSON Schema must contain only finite JSON values") from exc
    count = 0

    def walk(node: Any, depth: int) -> None:
        nonlocal count
        count += 1
        if count > _MAX_NODES or depth > _MAX_DEPTH:
            raise StructuredOutputError("JSON Schema exceeds complexity limit")
        if not isinstance(node, dict):
            raise StructuredOutputError("JSON Schema node must be an object")
        unknown = node.keys() - _ALLOWED_KEYS
        if unknown:
            raise StructuredOutputError("unsupported JSON Schema keyword: " + str(sorted(unknown, key=str)[0]))
        kind = node.get("type")
        if not isinstance(kind, str) or kind not in _TYPES:
            raise StructuredOutputError("JSON Schema requires one supported type per node")
        description = node.get("description", "")
        if not isinstance(description, str) or len(description) > 1024:
            raise StructuredOutputError("invalid JSON Schema description")
        enum = node.get("enum")
        if enum is not None:
            if (not isinstance(enum, list) or not (1 <= len(enum) <= 64)
                    or not all(_is_json_primitive(v) for v in enum)):
                raise StructuredOutputError("unsupported JSON Schema enum")
            if any(not _value_matches_type(v, kind) for v in enum):
                raise StructuredOutputError("JSON Schema enum contradicts type")
        if kind == "object":
            props = node.get("properties")
            if not isinstance(props, dict) or len(props) > 64:
                raise StructuredOutputError("object schema requires properties")
            if (not all(isinstance(k, str) and 0 < len(k) <= 128 for k in props)
                    or node.get("additionalProperties") is not False):
                raise StructuredOutputError("object schema requires named properties and additionalProperties=false")
            required = node.get("required")
            if (not isinstance(required, list) or any(not isinstance(k, str) for k in required)
                    or len(required) != len(set(required)) or set(required) != set(props)):
                raise StructuredOutputError("strict schema requires every object property")
            if "items" in node:
                raise StructuredOutputError("object schema cannot define items")
            for child in props.values():
                walk(child, depth + 1)
        elif kind == "array":
            if any(k in node for k in ("properties", "required", "additionalProperties")):
                raise StructuredOutputError("array schema cannot declare object properties")
            if "items" not in node:
                raise StructuredOutputError("array schema requires items")
            walk(node["items"], depth + 1)
        elif any(k in node for k in ("properties", "required", "additionalProperties", "items")):
            raise StructuredOutputError("scalar schema cannot declare child properties")

    walk(schema, 0)
    if schema.get("type") != "object":
        raise StructuredOutputError("structured response root must be an object")
    return copy.deepcopy(schema)


def _value_matches_type(value: Any, kind: str) -> bool:
    if kind == "object": return isinstance(value, dict)
    if kind == "array": return isinstance(value, list)
    if kind == "string": return isinstance(value, str)
    if kind == "integer": return type(value) is int
    if kind == "number": return type(value) is int or (type(value) is float and math.isfinite(value))
    if kind == "boolean": return type(value) is bool
    if kind == "null": return value is None
    return False


def project_schema_body(transport: str, name: str, schema: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return the native request fragment; no ProviderSpec mutation/network."""
    tid = str(transport or "").strip().lower()
    if tid not in _SCHEMA_WIRES:
        raise StructuredOutputError("no reviewed structured-output encoder for this transport")
    if not isinstance(name, str) or not (1 <= len(name) <= 64) or not (name[0].isalpha() or name[0] == "_") or not all(ch.isalnum() or ch == "_" for ch in name):
        raise StructuredOutputError("invalid schema name")
    clean = validate_schema(schema)
    if tid in {"openai-compatible", "openai-chat-completions"}:
        return "response_format", {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": clean}}
    if tid == "openai-responses":
        return "text", {"format": {"type": "json_schema", "name": name, "strict": True, "schema": clean}}
    if tid == "anthropic-messages":
        return "output_config", {"format": {"type": "json_schema", "schema": clean}}
    if tid == "gemini-interactions":
        return "response_format", {"type": "text", "mime_type": "application/json", "schema": clean}
    if tid == "gemini-generate-content":
        return "generationConfig", {"responseMimeType": "application/json", "responseJsonSchema": clean}
    # Cohere V2 schema mode; its strict_tools flag is a separate tool contract.
    return "response_format", {"type": "json_object", "schema": clean}


def _validate_value(value: Any, node: dict[str, Any]) -> bool:
    kind = node["type"]
    if not _value_matches_type(value, kind):
        return False
    if "enum" in node and not any(type(value) is type(item) and value == item for item in node["enum"]):
        return False
    if kind == "object":
        props = node["properties"]
        return set(value) == set(props) and all(_validate_value(value[k], child) for k, child in props.items())
    if kind == "array":
        return all(_validate_value(item, node["items"]) for item in value)
    return True


def validate_result(text: str, schema: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(text, str) or len(text) > _MAX_RESULT_BYTES or len(text.encode("utf-8")) > _MAX_RESULT_BYTES:
        raise StructuredOutputError("structured result exceeds size limit")
    clean = validate_schema(schema)
    try:
        def pairs_no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            row: dict[str, Any] = {}
            for key, item in pairs:
                if key in row:
                    raise ValueError("duplicate JSON object key")
                row[key] = item
            return row
        value = json.loads(text, object_pairs_hook=pairs_no_duplicates,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))
    except (ValueError, TypeError, RecursionError) as exc:
        raise StructuredOutputError("provider did not return a valid JSON object") from exc
    if not _validate_value(value, clean):
        raise StructuredOutputError("provider JSON result does not match requested schema")
    return value
