"""Which workflow engine serves a backend, asked of its capabilities.

Every branch between Crew's own ``ctx``-script engine and a harness's native
engine reads :func:`engine_for`, never the backend id, so a harness that later
brings its own engine joins by capability membership alone.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.edition_locks import local_enable_locked

#: Crew's own engine (:mod:`kiro_crew.workflows`). Serves every harness.
ENGINE_CREW = "crew"

#: The harness's native engine, driven over ``_kiro/workflow/*``.
ENGINE_KAS = "kas"

#: The one gateway setting that opts into Kiro Agent's native workflows.
KAS_WORKFLOWS_CONFIG_KEY = "agent.kas_workflows"


def engine_for(backend: str) -> str:
    """The engine that owns workflow definitions and runs for *backend*.

    Pure capability membership: this is what a backend COULD serve, not what is
    turned on. Whether the KAS surfaces actually run is :func:`kas_workflows_enabled`,
    which also reads the operator's opt-in.
    """
    return ENGINE_KAS if capabilities_for(backend).native_workflows else ENGINE_CREW


def backend_brings_kas_workflows(backend: str) -> bool:
    """Whether *backend* is a Kiro Agent backend that brings its own workflows.

    The capability half of the gate, independent of the opt-in — the settings UI
    reads it to explain whether the switch has any effect on this backend.
    """
    return engine_for(backend) == ENGINE_KAS


def kas_workflows_enabled(config: Any) -> bool:
    """THE single gate for every KAS-native workflow surface.

    True only when both halves hold: the agent backend is Kiro Agent (so there
    is a native engine to drive) AND the operator turned on ``agent.kas_workflows``.
    One gateway setting replaced the old per-device preview flag and the separate
    chat-workflows toggle, so every surface — the Workflows tab, the
    Task Runner, chat workflow tools, plan/question holds and boot recovery — asks
    this one question. Off on any doubt, and in an LTS build, which ships no
    Feature Preview.
    """
    agent = getattr(config, "agent", None)
    if agent is None:
        return False
    if not getattr(agent, "kas_workflows", False):
        return False
    return backend_brings_kas_workflows(
        getattr(agent, "acp_backend", "")
    ) and not local_enable_locked("feature_previews")


def unfinished_run_held_while_off(config: Any) -> bool:
    """Whether the opt-in is off while the router still holds a run that has not ended.

    A run keeps going when the operator turns ``agent.kas_workflows`` off, and on
    a Kiro Agent backend its reads and its Stop stay served
    (``dashboard.handlers.kas_workflows._refusal``). This tells the dashboard to
    keep asking for it, so a gateway nobody ran a workflow on gets no such
    request. Builds no router: one nothing built holds no run.
    """
    agent = getattr(config, "agent", None)
    if kas_workflows_enabled(config) or not backend_brings_kas_workflows(
        getattr(agent, "acp_backend", "")
    ):
        return False
    from kiro_crew.agent_sdk.kas_workflows_driver import existing_router

    router = existing_router()
    if router is None:
        return False
    from kiro_crew.kas_workflows.wire import TERMINAL_RUN_STATUSES

    return any(row.get("status") not in TERMINAL_RUN_STATUSES for row in router.rows())
