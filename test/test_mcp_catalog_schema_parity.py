"""Every argument a ``kirocrew-core`` tool advertises is one its validation schema accepts.

``validate_tool_args`` refuses a field the tool's ``ToolSchema`` does not name, so an
argument in the catalog's ``inputSchema`` that the schema lacks is refused on every
call before the handler runs. Compared in the runtime fabric switch state the test runs
in: ``fabric_fields.narrowed`` is the schema itself with the switch off, and with it on
the schema with the fabric's per-call fields, which its tool list also serves.
"""

from __future__ import annotations

import importlib
import pkgutil

from kiro_crew.fabric_fields import narrowed
from kiro_crew.mcp_tools import catalog
from kiro_crew.validation_parts.server_registries import MCP_CORE_SCHEMAS


def _advertised() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for info in pkgutil.iter_modules(catalog.__path__):
        module = importlib.import_module(f"{catalog.__name__}.{info.name}")
        schemas = getattr(module, "schemas", None)
        if not callable(schemas):
            continue
        for tool in schemas():
            properties = (tool.get("inputSchema") or {}).get("properties") or {}
            out.setdefault(tool["name"], set()).update(properties)
    return out


def test_each_advertised_argument_is_a_schema_field() -> None:
    advertised = _advertised()
    assert "pinned_memory" in advertised
    missing = {
        name: sorted(props - {field.name for field in narrowed(MCP_CORE_SCHEMAS[name]).fields})
        for name, props in advertised.items()
        if name in MCP_CORE_SCHEMAS
    }
    assert {name: gone for name, gone in missing.items() if gone} == {}
