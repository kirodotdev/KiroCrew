"""``knowledge.extraction_backend``: the extraction pool's own harness pick.

Only the gateway's extraction pool reads it: it builds its ``LLMPool`` with
``backend_key=KEY``, and a pool built without one keeps reading
``agent.acp_backend``. An absent key, a blank string and a non-string are
"no choice" (:func:`stored_pick`): the pool then runs exactly the ``agent.acp_backend`` path it ran
before the key existed. An installed harness profile id is no choice too: the pool takes
no profile env. A pick is stored in that key's vocabulary (Kiro CLI is
``"kiro"``) and meets the same gate and zero-tool questions
(``llm_pool._get_acp_backend``). ``llm_pool`` imports this module, so the functions
here import ``llm_pool`` when they run.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_KAS,
    backend_from_stored,
    backend_to_stored,
    selectable_stored_backend_values,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.agent_sdk.drivers.acp import advertised_model_ids, pick_served_default
from kiro_crew.agent_sdk.harness_profiles import profile
from kiro_crew.agent_sdk.tool_gate import configured_harness_sandbox_mode, sandbox_floor_refusal

logger = logging.getLogger(__name__)

#: The key under ``knowledge`` the extraction pool is bound to.
KEY = "extraction_backend"


def stored_pick(data: dict, key: Optional[str]) -> Optional[str]:
    """The value stored under ``knowledge.<key>``, or ``None`` for no choice.

    Read as the config view loads it: a string stripped, so a pool bound to no
    key, an absent key, a blank string and a non-string are all no choice.
    """
    section = data.get("knowledge") if key else None
    value = section.get(key) if isinstance(section, dict) else None
    return (value.strip() or None) if isinstance(value, str) else None


def selection(pick: object, data: dict, sessions: Any) -> object:
    """The selection gate's input for a stored *pick*.

    A stored ``"kiro"`` reads as KAS, as the config loader reads it
    (``backend_from_stored``, harness-parity H1). *data* and *sessions* are kept for
    the callers that pass them.
    """
    del data, sessions
    return backend_from_stored(pick)


def own_runtime_runs(pick: object, resolved: str, sessions: Any, *, gateway: bool = False) -> bool:
    """Whether the pool runs *resolved* on a KAS process of its own (``llm_pool_runtime``).

    For any selection that resolved to KAS (an explicit ``"kas"`` or ``"kiro"``
    pick, or none, which follows ``agent.acp_backend``), in the gateway (*sessions*
    is its session manager): there the background runtime may run another harness.
    This is where the pool once fell back to the removed Kiro CLI harness. A pool
    without a session manager answers False, unless *gateway* says the question is
    asked for the gateway's pool. *pick* is kept for the callers.
    """
    del pick
    return (gateway or sessions is not None) and resolved == ACP_BACKEND_KAS


def runs_on(pick: str) -> str | None:
    """The harness the gateway's extraction pool runs a stored *pick* on, or ``None``.

    ``llm_pool._get_acp_backend``'s answer for a pick in the gateway, through the
    same decision (``llm_pool.pool_landing``) and without its refusal warnings, where
    KAS runs on a process of the pool's own (:func:`own_runtime_runs`). ``None`` where
    the pool refuses the pick, or reads it as no choice (a harness profile). For the readers of which roles run what
    (``crewmate_harness.configured_harness_choices``).
    """
    from kiro_crew.knowledge.llm_pool import pool_landing

    if profile(pick) is not None:
        return None
    resolved, refused = pool_landing(selection(pick, {}, None), pick, None, gateway=True)
    return resolved if refused is None else None


def worker_model(key: Optional[str]) -> str | None:
    """The model pin an extraction worker asks for, or ``None`` for none. Blocking.

    No pick (a harness profile reads as none): the knowledge spec's pin, as before
    (``llm_pool._knowledge_spec_model``).
    With a pick, ``knowledge.extraction_model`` alone, never ``agent.model``,
    which names the chat harness's catalogue; empty or ``"auto"`` is no pin, so
    the picked harness runs its own default.
    """
    from kiro_crew.knowledge import llm_pool

    if not key:
        return llm_pool._knowledge_spec_model()
    data = llm_pool._read_config()
    pick = stored_pick(data, key)
    if pick is None or profile(pick) is not None:
        return llm_pool._knowledge_spec_model()
    model = llm_pool._section(data, "knowledge").get("extraction_model")
    model = model.strip() if isinstance(model, str) else ""
    return model if model and model != "auto" else None


async def align_spec_model(client: Any, key: Optional[str]) -> None:
    """Switch a Kiro CLI worker's session to the model a pick asks for.

    Kiro CLI reads its model from the one ``kirocrew-knowledge`` spec, which the
    installer writes from ``knowledge_agent_model()`` (``agent.model`` when the
    extraction model is empty) and which the no-pick path keeps reading. So the
    spec stays as it is and the session is switched: to the extraction model, or
    to ``"auto"``, Kiro CLI's own default, or the first served model where the
    session does not advertise ``"auto"`` (``pick_served_default``). Sends nothing
    when the target and the spec's model agree. A switch the session refuses (a
    model it does not serve) keeps the spec's model, with a warning, rather than
    failing a worker that is already running.
    """
    from kiro_crew.knowledge import llm_pool

    pin = await asyncio.to_thread(worker_model, key)
    spec_model = await asyncio.to_thread(llm_pool._knowledge_spec_model)
    if pin == spec_model:
        return
    served = advertised_model_ids(client.available_models())
    target = pin or pick_served_default("auto", served) or "auto"
    if target == spec_model:
        return
    try:
        await client.set_model(target)
    except Exception as exc:
        logger.warning(
            "Knowledge pool: Kiro CLI refused the extraction model switch (%s); "
            "the worker keeps the spec's model",
            type(exc).__name__,
        )


def choices(sessions: Any) -> list[str]:
    """The stored ids a pick can run on in the extraction pool now, sorted.

    Asked of each selectable harness, never listed (harness-parity H4): it
    honours the zero-tool ban, the pool spawns a client for it, the gateway's
    background runtime runs it, or the pool runs it on a process of its own (KAS
    in the gateway, :func:`own_runtime_runs`), and the launch's sandbox floor does
    not refuse it on this host (``sandbox_floor_refusal``, as the Agent Harness
    rows ask). Blocking: that verdict can probe for a sandbox.
    """
    from kiro_crew.knowledge.llm_pool import _session_path_serves

    out = []
    for stored in selectable_stored_backend_values():
        backend = str(backend_from_stored(stored))
        runs_in_pool = (
            capabilities_for(backend).acp_client_spawnable
            or _session_path_serves(backend, sessions)
            or own_runtime_runs(stored, backend, sessions)
        )
        if (
            capabilities_for(backend).honors_zero_tool_ban
            and runs_in_pool
            and not sandbox_floor_refusal(backend, configured_harness_sandbox_mode(backend))
        ):
            out.append(stored)
    return out


def default_choice(sessions: Any) -> str | None:
    """The stored id the extraction pool runs with no pick, or ``None`` where it refuses.

    The ``agent.acp_backend`` path ``llm_pool._get_acp_backend`` takes for an empty
    key, fallback included, so Settings can name what Default runs. ``None`` is the
    LTS named refusal (``KnowledgeHarnessUnavailable``). Blocking: it reads the config.
    """
    from kiro_crew.knowledge import llm_pool

    try:
        return backend_to_stored(llm_pool._get_acp_backend(sessions=sessions))
    except llm_pool.KnowledgeHarnessUnavailable:
        return None
