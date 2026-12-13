"""Core composition root for process-local Cardinal runtime services.

Composition accepts only explicit ports/resources; protocol handling and Crew
permissions stay with the caller. No optional package or strategy is loaded here.
"""
from __future__ import annotations

from typing import Any, Callable

from .module_manager import ModuleManager, ServiceRegistration
from ..runtime.agent_loop import run_agent_loop
from ..runtime.tool_dispatch_ports import ToolDispatchPorts


def compose_runtime_services(*, session_state: Any,
                             tool_dispatch: ToolDispatchPorts,
                             provider_dispatch: Callable[..., Any],
                             route_dispatch: Callable[..., Any],
                             runtime_health: Callable[[], bool] | None = None) -> ModuleManager:
    manager = ModuleManager()
    manager.register('session.state', ServiceRegistration(session_state, health=session_state.local_health))
    manager.register('provider.transport', ServiceRegistration(provider_dispatch))
    # Core native/MCP dispatch is available independently of optional tool_layer.
    # An active port does not imply installed optional specialists or permission.
    manager.register('tool.execution', ServiceRegistration(tool_dispatch))
    manager.register('decision.route', ServiceRegistration(route_dispatch))
    manager.register('runtime.agent_loop', ServiceRegistration(
        run_agent_loop, health=runtime_health,
        requires=('session.state', 'provider.transport',
                  'decision.route', 'tool.execution'),
    ))
    manager.start()
    return manager
