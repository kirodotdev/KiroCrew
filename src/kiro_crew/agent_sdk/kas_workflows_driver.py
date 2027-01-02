"""The ACP-layer pieces native KAS workflows need, behind the agent SDK boundary.

``kiro_crew.kas_workflows`` is application code: it reaches the backend through
``kiro_crew.agent_sdk`` and never imports ``kiro_crew.acp`` itself
(``scripts/check_agent_sdk_boundary.py``). The things it needs from the
driver live here, each imported lazily so loading this module starts nothing:

- :func:`user_input_method` -- the JSON-RPC method of KAS's structured question
  (``_kiro/userInput``), which picks the "no answer" result a question gets;
- :func:`user_input_no_answer` -- that "no answer" result, from the driver's own
  ``_kiro/userInput`` reply builder;
- :func:`reject_option_id` -- the least-destructive reject option a permission
  request advertises, for refusing a step ask;
- :func:`step_permission_event` -- the event a chat turn builds from a permission
  request, which a step's tool-input screen reads;
- :func:`spawn_query_runtime` -- a session-less KAS process for catalog and
  history reads;
- :func:`bind_waiting_sinks` and :func:`existing_router` -- the router's hold on
  the Kiro Agent runtimes started before it, and a read of the router that
  builds none;
- the ``session/update`` names a step's transcript and a turn's end are read
  with, re-exported from the ACP layer (:data:`_OWNED`): ``kas_wire``'s
  ``turn_boundary``, ``KIND_TURN_END``, ``KIND_USER_MESSAGE_ID_ASSIGNED`` and
  ``kiro_meta``, and the seven
  ``UPDATE_*`` kinds of ``acp.types``;
- what the ``agent.kas_workflows`` switch reads of a chat's engine and process:
  ``kas_engine_features``' ``KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION``,
  ``engine_switches_workflows`` and ``engine_version_text``,
  ``workflow_sink.routes_runs``, and ``transport_errors.AcpTimeoutError``, the
  error of a set whose answer never came.

The re-exported names are read through :func:`__getattr__` (:pep:`562`) from
the module that owns them, on every read, as :mod:`kiro_crew.agent_sdk.kas_bundle`
does, so this module still imports no ACP code when it loads.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    # The lazy names, typed for the checker only; nothing here runs. Keep this
    # list equal to ``_OWNED``.
    from kiro_crew.acp.kas_engine_features import (  # noqa: F401 - typed re-exports
        KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION,
        engine_switches_workflows,
        engine_version_text,
    )
    from kiro_crew.acp.kas_wire import (  # noqa: F401 - typed re-exports
        KIND_TURN_END,
        KIND_USER_MESSAGE_ID_ASSIGNED,
        kiro_meta,
        turn_boundary,
    )
    from kiro_crew.acp.transport_errors import AcpTimeoutError  # noqa: F401 - typed re-export
    from kiro_crew.acp.types import (  # noqa: F401 - typed re-exports
        UPDATE_AGENT_MESSAGE_CHUNK,
        UPDATE_AGENT_THOUGHT_CHUNK,
        UPDATE_CONFIG_OPTION,
        UPDATE_SESSION_INFO,
        UPDATE_TOOL_CALL,
        UPDATE_TOOL_CALL_UPDATE,
        UPDATE_USER_MESSAGE_CHUNK,
    )
    from kiro_crew.acp.workflow_sink import routes_runs  # noqa: F401 - typed re-export

#: Re-exported name -> the dotted name of the ACP module that owns it.
_OWNED: dict[str, str] = {
    **{
        name: "kiro_crew.acp.kas_wire"
        for name in ("KIND_TURN_END", "KIND_USER_MESSAGE_ID_ASSIGNED", "kiro_meta", "turn_boundary")
    },
    **{
        name: "kiro_crew.acp.types"
        for name in (
            "UPDATE_AGENT_MESSAGE_CHUNK",
            "UPDATE_AGENT_THOUGHT_CHUNK",
            "UPDATE_CONFIG_OPTION",
            "UPDATE_SESSION_INFO",
            "UPDATE_TOOL_CALL",
            "UPDATE_TOOL_CALL_UPDATE",
            "UPDATE_USER_MESSAGE_CHUNK",
        )
    },
    **{
        name: "kiro_crew.acp.kas_engine_features"
        for name in (
            "KAS_WORKFLOWS_SWITCH_MIN_ENGINE_VERSION",
            "engine_switches_workflows",
            "engine_version_text",
        )
    },
    "AcpTimeoutError": "kiro_crew.acp.transport_errors",
    "routes_runs": "kiro_crew.acp.workflow_sink",
}


def __getattr__(name: str) -> Any:
    """Read a re-exported name from the ACP module that owns it (:pep:`562`)."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)


def user_input_method() -> str:
    """The JSON-RPC method KAS sends a structured ``user_input`` question on."""
    from kiro_crew.acp.kas_wire import METHOD_USER_INPUT

    return METHOD_USER_INPUT


def user_input_no_answer(*, person: bool) -> dict[str, Any]:
    """The ``_kiro/userInput`` reply for a question nobody answered.

    The driver's own builder (``acp.elicitation.user_input_response``): always
    ``answered``, with text saying a person declined (*person*) or that no person
    saw it, so KAS never hands the model a reply it reads as yes.
    """
    from kiro_crew.acp.elicitation import (
        ELICITATION_CANCEL,
        ELICITATION_DECLINE,
        user_input_response,
    )

    return user_input_response(ELICITATION_DECLINE if person else ELICITATION_CANCEL, person=person)


def reject_option_id(params: dict) -> str | None:
    """The least-destructive reject optionId *params* advertises, or None."""
    from kiro_crew.acp._dispatch import reject_option_id as _reject_option_id

    return _reject_option_id(params)


def host_reject_meta(
    params: dict, option_id: str, reason: str, cause: str
) -> dict[str, Any] | None:
    """The response ``_meta`` telling KAS's model why Crew itself refused a step's call.

    None unless *option_id* is the request's one-time Deny.
    """
    from kiro_crew.acp._dispatch import rejects_once
    from kiro_crew.acp.types import rejection_reason_meta
    from kiro_crew.deny_notice import host_reject_reason

    if not rejects_once(params, option_id):
        return None
    return rejection_reason_meta(host_reject_reason(reason, cause=cause))


def step_permission_event(params: dict) -> Any | None:
    """The permission event a chat turn builds from this request, or None when unreadable.

    ``build_permission_event`` with KAS's consent read, and no tool-call caches:
    a step's ``tool_call`` frames never reach Crew.
    """
    from kiro_crew.acp._dispatch import build_permission_event
    from kiro_crew.acp.types import METHOD_REQUEST_PERMISSION, JsonRpcMessage

    event, _options = build_permission_event(
        JsonRpcMessage(id=0, method=METHOD_REQUEST_PERMISSION, params=params),
        kas_consent_meta=True,
    )
    return event


async def spawn_query_runtime(sandbox_mode: str) -> Any:
    """Spawn and return a session-less KAS runtime (no MCP reports expected)."""
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    runtime = AcpRuntime(
        sandbox_mode=sandbox_mode,
        acp_backend=ACP_BACKEND_KAS,
        expect_mcp_reports=False,
    )
    await runtime.spawn()
    return runtime


def bind_waiting_sinks(router: Any) -> None:
    """Bind every Kiro Agent runtime's waiting sink to *router*, the one router just built.

    ``acp.workflow_sink.bind_waiting_sinks``: a runtime its sink cannot be given for
    is logged and keeps waiting.
    """
    from kiro_crew.acp.workflow_sink import bind_waiting_sinks as _bind

    _bind(router)


def existing_router() -> Any | None:
    """The gateway's workflow router if something already built it, else None.

    ``acp.workflow_sink.existing_router``: builds nothing and imports no router module.
    """
    from kiro_crew.acp.workflow_sink import existing_router as _existing

    return _existing()
