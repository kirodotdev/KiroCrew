"""The dashboard's model list and agent roster, answered for an app's own route.

An app whose page offers a model picker or an agent picker shows what the dashboard's
own pickers show: ``GET /api/models`` (the configured harness's models, narrowed to what
the signed-in account is served, ``auto`` first) and ``GET /api/agents/catalog`` (the
Bots and the agent templates, in separate namespaces). Former built-ins answered their
own ``/models`` and ``/agents`` routes by calling those handlers by private name with
the request they were answering.

:func:`host_list_response` is that call, by reference: the gateway's handler, looked up
when it runs, given the app's request unchanged, and its response handed back as is
(the list, or the coded 503 a signed-out or cold harness answers with). No model id is
named here: the list is the one the model selection path builds
(``docs/system-specs/common/model-selection.md``). The handler's own rules apply to the
request as they do to a request on the core path: an app token is held to its own slots
when a session key names one, and a project path is screened by the file path gate.

``AppContext.model_list`` and ``AppContext.agent_roster`` are the callers. Not gated by a
permission: an in-process app's route already holds the request, and the lists are the
ones every dashboard page's pickers show.

Owning spec: ``docs/system-specs/modules/app-kit-platform.md`` § 40.
"""

from __future__ import annotations

from typing import Any

#: The surfaces an app may ask for, each a read the dashboard's pickers make.
SURFACES: tuple[str, ...] = ("models", "agents")


def _handler(surface: str) -> Any:
    """The gateway's own handler for *surface*, looked up at call time."""
    if surface == "models":
        from kiro_crew.dashboard import handlers

        return handlers.api_models
    if surface == "agents":
        from kiro_crew.dashboard.handlers import agent_catalog

        return agent_catalog.api_agent_catalog
    raise ValueError(f"no host list {surface!r}; one of {', '.join(SURFACES)}")


async def host_list_response(surface: str, request: Any) -> Any:
    """The gateway's ``GET`` answer for *surface* (``"models"`` or ``"agents"``) to *request*.

    *request* is the aiohttp request the app's own route is answering; anything else
    is :class:`TypeError`, before any handler runs. Returns the handler's
    ``web.Response`` unchanged, so a route hands it straight back.
    """
    # Call-time import: the context that calls this stays aiohttp-free to import.
    from aiohttp import web

    handler = _handler(surface)
    if not isinstance(request, web.Request):
        raise TypeError("a host list is answered for the aiohttp request the app's route holds")
    return await handler(request)


__all__ = ["SURFACES", "host_list_response"]
