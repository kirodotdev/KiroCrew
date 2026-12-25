"""The spec a worker session would run, read for a before-dispatch capability lookup.

``worker_capabilities`` (``dashboard/handlers/worker_capabilities.py``) answers which
MCP servers a conductor's next worker can call. That needs the spec the worker's
session reads and each backend's spawn projection, both below the agent-SDK boundary,
so the lookup reaches them here, as ``kirocrew doctor`` reaches the same reads
through ``agent_sdk.drivers.acp.agent_spec_mcp_refs``.

Read-only and blocking; nothing here records or caches anything.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def worker_session_spec(
    agent: str, backend: str, work_dir: str | Path | None = None
) -> dict[str, Any] | None:
    """*agent*'s spec as a session on *backend*, started in *work_dir*, reads it.

    A backend whose session gets its servers from a mirrored ``session/new`` array
    reads exactly what that array is built from
    (``acp.session_mcp._session_spec_and_snapshot_for``: a checkout's own spec keeps
    only its switch-off keys, approved template servers are merged, and Crew's
    default servers are added to a user-level spec only, on the backends in
    ``ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY``). Every other backend reads the
    checkout spec first, then the user's (``acp.session_mcp.agent_spec_snapshot``),
    then that spawn's own additions (``acp.default_crew_servers.session_spec_on``).
    With the Runtime Fabric on, KAS in a checkout that declares the name reads in its
    own order (:func:`_kas_session_spec`).
    ``None`` when no spec resolves.
    """
    from kiro_crew.acp.default_crew_servers import session_spec_on
    from kiro_crew.acp.session_mcp import _session_spec_and_snapshot_for, agent_spec_snapshot
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.providers.mirrors import has_mirror

    if runtime_fabric_on():
        from kiro_crew.acp.session_mcp import project_agent_spec
        from kiro_crew.agent_files import LITE_AGENT_FILENAME
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

        if backend == ACP_BACKEND_KAS and (
            agent == Path(LITE_AGENT_FILENAME).stem
            or (work_dir and project_agent_spec(agent, work_dir)[0])
        ):
            # A checkout spec of the same name makes KAS's order differ from the
            # checkout-first read below, and KAS never reads a file for the lite agent.
            return _kas_session_spec(agent, work_dir)
    if has_mirror(backend):
        spec, _snapshot = _session_spec_and_snapshot_for(
            agent,
            work_dir,
            default_crew_servers=backend in ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY,
        )
        return spec if isinstance(spec, dict) else None
    spec = agent_spec_snapshot(agent, work_dir=work_dir)
    return session_spec_on(backend, agent, spec) if isinstance(spec, dict) else None


def _kas_session_spec(agent: str, work_dir: str | Path | None) -> dict[str, Any] | None:
    """*agent*'s spec in the order KAS runs it (``kas_spec_projection._resolve_projected_spec``).

    A name the user level declares reads the user-level spec with the spawn's own
    additions (``session_spec_on``, which records nothing), then only the checkout's
    switch-off keys, so a checkout spec of the same name neither adds nor removes a
    server. Any other name (a Bot's file, a checkout-only agent, Crew's own service
    agents, the lite agent's template) reads what the projection hands KAS. ``None`` when no spec resolves.
    """
    from kiro_crew.acp import kas_agents
    from kiro_crew.acp.default_crew_servers import session_spec_on
    from kiro_crew.acp.harness.kas_spec_projection import (
        _with_project_switch_offs,
        resolve_projected_spec,
    )
    from kiro_crew.acp.session_mcp import project_agent_spec
    from kiro_crew.agent import require_fresh_derived_spec
    from kiro_crew.agent_files import LITE_AGENT_FILENAME, is_mate_service_agent
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config.paths import kiro_agents_dir, mate_agents_dir

    # KAS startup refuses a derived agent this gate refuses, so the lookup raises
    # ``DerivedSpecStale`` too, outside the handler below.
    require_fresh_derived_spec(agent, work_dir)
    agents_dir = kiro_agents_dir()
    try:
        service = is_mate_service_agent(agent)
        if service and not kas_agents.agent_spec_absent(mate_agents_dir(), agent):
            return resolve_projected_spec(agents_dir, agent, work_dir)[0]
        lite = agent == Path(LITE_AGENT_FILENAME).stem
        if lite or kas_agents.agent_spec_absent(agents_dir, agent):
            return resolve_projected_spec(agents_dir, agent, work_dir)[0]
        spec = session_spec_on(
            ACP_BACKEND_KAS, agent, kas_agents.load_agent_spec(agents_dir, agent)
        )
        project = project_agent_spec(agent, work_dir)[1] if work_dir else None
        return _with_project_switch_offs(spec, project) if isinstance(project, dict) else spec
    except Exception:  # noqa: BLE001 - a spec KAS cannot resolve answers no spec
        logger.debug("worker session spec: KAS spec unreadable for %s", agent, exc_info=True)
        return None


def spec_on_backend(agent: str, backend: str, spec: dict[str, Any]) -> dict[str, Any]:
    """*spec*, the user-level one read for *agent*, with what a spawn on *backend* adds to it.

    ``acp.default_crew_servers.session_spec_on`` for a caller that holds the parse
    already. :func:`worker_session_spec` reads for itself, and that read writes a
    missing default spec, which a prompt build must not do.
    """
    from kiro_crew.acp.default_crew_servers import session_spec_on

    return session_spec_on(backend, agent, spec)
