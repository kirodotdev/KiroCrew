"""Whether a KAS chat's own process may host its ``spawn_run`` sub-agents as sessions.

KAS is in ``ACP_BACKENDS_SESSION_SHARING``: a template sub-agent of a KAS chat
opens a session on the chat's own process (``subagent_manager/run_start.py``),
where the engine dedupes MCP servers across sessions by server config and
resolved cwd. So a sub-agent in the pool cwd joins the chat's user servers
instead of starting its own fleet, and only its own per-session Crew servers start.
With the runtime fabric on each user server's declaration carries its chat's scope,
and the sub-agent takes its chat's (``kas_mcp_session_scope.share_parent_scope``), so
the dedupe still joins them.

Membership says the harness can; this says the one process in hand can. A KAS
process may take sub-agents only when all hold, and otherwise every sub-agent
gets a dedicated process, as before:

- its handshake advertised ``sessionCapabilities.close``
  (``AcpRuntime.can_release``): the sub-agent's teardown closes its session and
  keeps the record that ``spawn_continue`` loads, instead of deleting it;
- the engine that process runs, as recorded at its spawn, is at or above
  ``KAS_CHAT_SHARING_MIN_ENGINE``: it runs turns of different sessions in
  parallel and names the session on every ``session/update``;
- it was not spawned in KAS machine mode, whose token and cell a sub-agent's own
  start would choose afresh;
- it was not spawned under a looser ``agent.sandbox`` tier than a dedicated
  start would get now (``sandbox_tier_tightened``);
- it does not serve other chats (``chat_runtime_sharing``), so a sub-agent never
  lands on a process another chat holds the lease to. With the runtime fabric on
  this one check is not asked (``AcpProvider.is_session_sharing_eligible``): chats
  of one trust scope share a process by default, and their sub-agents join it;
- this gateway does not serve the MCP registry loopback site
  (``kas_registry_loopback.host_is_registry_governed``), which tells a session
  by its engine process and so needs one session per process.

Each answer reads fields set at spawn and the cached config, so it is safe on the
event loop. Any doubt answers no, which is the dedicated process.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def runtime_hosts_subagents(runtime: Any, *, chat_shared: bool = False) -> bool:
    """Whether *runtime*, a KAS chat's own process, may host its sub-agents' sessions.

    *chat_shared* is True when the parent's provider holds a lease on a process
    that serves several chats. Never raises; :func:`subagent_host_refusal` says
    why not.
    """
    return subagent_host_refusal(runtime, chat_shared=chat_shared, log=True) == ""


def subagent_host_refusal(runtime: Any, *, chat_shared: bool = False, log: bool = False) -> str:
    """Why *runtime* may not host its sub-agents' sessions, or ``""`` when it may.

    The phrase names the first check that fails, for a sub-agent's placement log
    line. Only the yes/no answer (*log* True) logs. Never raises.
    """
    try:
        from kiro_crew.acp.chat_runtime_sharing import engine_shares_chats
        from kiro_crew.acp_backends import ACP_BACKEND_KAS

        is_kas = runtime is not None and getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS
        if not is_kas:
            return "the parent runs no KAS process"
        if chat_shared:
            return "the parent's KAS process serves other chats"
        if getattr(runtime, "defers_mcp_tools", False) is True:
            return "the parent's KAS process defers MCP tools for its own agent only"
        if runtime.can_release() is not True:
            return "the parent's KAS engine cannot close a session"
        from kiro_crew.kas_registry_loopback import host_is_registry_governed

        if host_is_registry_governed():
            return "this gateway serves the MCP registry loopback site"
        harness = runtime._harness
        if getattr(harness, "spawn_machine_auth", None) is not None:
            return "the parent's KAS process runs in machine mode"
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened

        if sandbox_tier_tightened(runtime.sandbox_mode, KiroCrewConfig.load().agent.sandbox):
            return "agent.sandbox is tighter than the parent's KAS process"
        engine = getattr(harness, "bundle_engine_version", "")
        if not engine_shares_chats(engine if isinstance(engine, str) else None):
            if log:
                logger.info(
                    "kas-subagent-sharing: parent engine %s is below the sharing floor; "
                    "sub-agents keep their own process",
                    engine or "unknown",
                )
            if not engine:
                return "the parent's KAS engine version is unknown"
            return "the parent's KAS engine is below the sharing floor"
        return ""
    except Exception:  # noqa: BLE001 - any doubt keeps the dedicated process
        if log:
            logger.debug("kas-subagent-sharing: host check failed", exc_info=True)
        return "the parent's KAS process could not be checked"


def parent_places_capped() -> bool:
    """Whether main's bound of 8 sub-agents on a KAS chat's own process applies.

    The one read of ``limits_off.PARENT_PLACES``, for the sub-agent bound
    (``run_start.KAS_SHARED_CHILDREN_PER_PARENT``) alone. Deliberate difference from
    main: lifted by default where chats share processes, because there the ninth
    sub-agent has no shared process to go to. Workflow steps keep main's bound
    (``shared_nodes.KAS_SHARED_NODES_PER_PARENT``): a ninth step takes the dedicated
    path, which on this line is pooled and may place it on any process of the
    pool, the chat's own included.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return True  # main's bound of 8
    from kiro_crew import limits_off  # noqa: PLC0415 -- on only

    return not limits_off.lifted(limits_off.PARENT_PLACES)
