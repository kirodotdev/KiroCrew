"""Tool dispatch boundary; existing native/MCP adapters still enforce Crew permissions."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable

@dataclass(frozen=True)
class ToolDispatchPorts:
    native: Callable[..., Any]
    mcp: Callable[..., Any]
    search: Callable[..., Any]

    @classmethod
    def bind(cls, host: Any) -> ToolDispatchPorts:
        return cls(
            native=lambda *a, **kw: host._execute_native_tool(*a, **kw),
            mcp=lambda *a, **kw: host._execute_mcp_tool(*a, **kw),
            search=lambda *a, **kw: host._deferred_tool_search_result(*a, **kw),
        )

def tool_dispatch_ports(host: Any) -> ToolDispatchPorts:
    manager = getattr(host, "cardinal_modules", None)
    return manager.service("tool.execution") if manager is not None else ToolDispatchPorts.bind(host)
