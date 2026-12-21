"""GET /api/small-model: the shared small model on the active harness, for Settings.

Answers what the Small model row shows: which harness is active, the config key its
pick is saved under, the pick, what the pick (or Auto) resolves to now and why, the
pick it fell back from, and each feature that runs on the small model with the model
it resolves to now. Reads config and the in-memory model lists; writes nothing.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import small_role
from kiro_crew.config.sections_agent_fields import normalize_agent_model
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.small_model import active_harness, feature_models, resolve_small_model

_READ_OPERATION = "small_model_read"


def small_model_payload(cfg: Any) -> dict[str, Any]:
    """The route's answer for *cfg*."""
    harness = active_harness(cfg)
    role = small_role(harness)
    choice = resolve_small_model("settings", cfg=cfg, harness=harness)
    return {
        "harness": harness,
        "config_key": f"agent.role_models.{role}",
        "pick": normalize_agent_model(cfg.agent.role_models.get(role, "")),
        "model": choice.model,
        "source": choice.source,
        "fell_back_from": choice.fell_back_from,
        "features": feature_models(cfg),
    }


async def api_small_model(request: web.Request) -> web.Response:
    """GET /api/small-model (owner dashboard only)."""
    denial = await require_owner_dashboard_request(request, _READ_OPERATION)
    if denial is not None:
        return denial
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    return web.json_response(await asyncio.to_thread(small_model_payload, cfg))
