"""kirocrew-client: Python clients for a Kiro Crew gateway.

The Crew API client (PREVIEW)::

    from kirocrew_client import Crew, api

    with Crew("http://127.0.0.1:5476", token=my_token) as crew:
        for model in api.list_models(crew).data:
            print(model.id)

    from kirocrew_client import AsyncCrew, aio

    async with AsyncCrew(token=my_token) as crew:
        models = await aio.list_models(crew)

``api`` holds one generated function per operation of the Crew API spec, ``aio``
the same functions for asyncio, and ``models`` the generated types. ``Crew`` and
``AsyncCrew`` are the hand-written part: the address, the credential and the
declared API version. Preview: names and shapes may change between releases
without notice.

The App Kit client, for apps installed in the dashboard, calls the gateway's own
``/api`` routes and is imported as before::

    from kirocrew_client import KiroCrewClient

    async with KiroCrewClient(app_name="my-app") as mc:
        ok = await mc.ping()

``host_local`` holds the host-local helpers an app's own process runs without a gateway
call (platform flags, link-safe opens, tree kills, pid liveness, fixed-folder tool
lookup, an enqueue-only thread pool, git config-hook and temp-pack upkeep), standard
library only::

    from kirocrew_client.host_local import kill_and_reap, trusted_git_bin
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

__version__ = "1.0.0a1"

if TYPE_CHECKING:
    from . import host_local
    from ._crew import AsyncCrew, Crew
    from ._errors import CrewApiError, CrewError, CrewResponseError, StreamClosedError
    from ._generated import async_operations as aio
    from ._generated import models
    from ._generated import operations as api
    from ._transport import API_VERSION, DEFAULT_BASE_URL
    from .client import GATEWAY_CONFIG_KEYS, KiroCrewClient
    from .errors import ErrorCode, KiroCrewError
    from .streaming import (
        aresume_response,
        astream_chat,
        astream_events,
        astream_response,
        resume_response,
        stream_chat,
        stream_events,
        stream_response,
    )
    from .ws_client import WsClient, WsEvent

# Every exported name loads its module on first use. The two clients share the
# package but not their dependencies at import time: an App Kit app never loads
# httpx or the pydantic models, and a Crew API app never loads aiohttp.
# Value: (module, attribute), attribute None for the module itself.
_LAZY: dict[str, tuple[str, str | None]] = {
    # The App Kit client (client.py, errors.py, ws_client.py): the gateway's /api routes.
    # The modules too, which the eager imports here used to bind as attributes.
    "client": ("client", None),
    "errors": ("errors", None),
    "ws_client": ("ws_client", None),
    "GATEWAY_CONFIG_KEYS": ("client", "GATEWAY_CONFIG_KEYS"),
    "KiroCrewClient": ("client", "KiroCrewClient"),
    "KiroCrewError": ("errors", "KiroCrewError"),
    "ErrorCode": ("errors", "ErrorCode"),
    "WsClient": ("ws_client", "WsClient"),
    "WsEvent": ("ws_client", "WsEvent"),
    # The Crew API client.
    "API_VERSION": ("_transport", "API_VERSION"),
    "DEFAULT_BASE_URL": ("_transport", "DEFAULT_BASE_URL"),
    "AsyncCrew": ("_crew", "AsyncCrew"),
    "Crew": ("_crew", "Crew"),
    "CrewApiError": ("_errors", "CrewApiError"),
    "CrewError": ("_errors", "CrewError"),
    "CrewResponseError": ("_errors", "CrewResponseError"),
    "StreamClosedError": ("_errors", "StreamClosedError"),
    "aio": ("_generated.async_operations", None),
    "api": ("_generated.operations", None),
    "models": ("_generated.models", None),
    # Host-local helpers (host_local/): standard library only, no gateway call.
    "host_local": ("host_local", None),
    "aresume_response": ("streaming", "aresume_response"),
    "astream_chat": ("streaming", "astream_chat"),
    "astream_events": ("streaming", "astream_events"),
    "astream_response": ("streaming", "astream_response"),
    "resume_response": ("streaming", "resume_response"),
    "stream_chat": ("streaming", "stream_chat"),
    "stream_events": ("streaming", "stream_events"),
    "stream_response": ("streaming", "stream_response"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(f"{__name__}.{target[0]}")
    value = module if target[1] is None else getattr(module, target[1])
    globals()[name] = value
    return value


__all__ = [
    "GATEWAY_CONFIG_KEYS",
    "KiroCrewClient",
    "KiroCrewError",
    "ErrorCode",
    "WsClient",
    "WsEvent",
    "API_VERSION",
    "DEFAULT_BASE_URL",
    "AsyncCrew",
    "Crew",
    "CrewApiError",
    "CrewError",
    "CrewResponseError",
    "StreamClosedError",
    "aio",
    "api",
    "aresume_response",
    "astream_chat",
    "astream_events",
    "astream_response",
    "host_local",
    "models",
    "resume_response",
    "stream_chat",
    "stream_events",
    "stream_response",
]
