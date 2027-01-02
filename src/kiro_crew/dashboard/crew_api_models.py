"""``GET /v1/models``: the agents and Bots the caller's grant allows.

The owner gets the full catalog. An app credential gets the Bots its grant may run a
turn with (``crew_api_grant_turn.bots_of``): none without ``bots:chat``.
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from aiohttp import web

from kiro_crew import members as members_mod
from kiro_crew.agent_discovery import list_agents
from kiro_crew.config import load_memo
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.handlers.agent_templates import _masked_row
from kiro_crew.dashboard.handlers.agents import _roster_mask
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.executors import discovery_executor
from kiro_crew.platform import context

#: The rows of the last :func:`usable_models`, after all they were made of. Judging the texts
#: of 200 agents takes 80 ms, and every change in the sidebar asks for this list.
_LAST: tuple[tuple[object, ...], tuple[tuple[str, str, str], ...]] | None = None


def _row(model_id: str, kind: str, description: str) -> dict[str, Any]:
    crew = {"kind": kind, "name": model_id}
    if description:
        crew["description"] = description
    return {"id": model_id, "object": "model", "owned_by": "crew", "crew": crew}


def usable_models() -> list[dict[str, Any]]:
    """Every ``model`` id the owner can run a turn on. Reads disk: call off the loop.

    A Bot is listed by its name and an agent template by its spec name, the two
    spellings a turn already accepts. A Bot shadows a template of the same name, as
    it does when a turn resolves the name.

    Agents and packages write these strings, so they leave through the roster
    mask: a Bot name the mask would alter fails ``is_dispatchable_member_name``
    (the same detector), and a template row is ``agent_templates._masked_row``,
    which leaves out a row whose name or filename it would mask and masks the
    description.

    The texts are read on each call and judged again only when one of them, or a rule
    they are judged by, has changed (``platform.context.judging_state``).
    """
    global _LAST
    bots = load_memo.memoized(
        "crew_api.bot_names", KiroCrewConfig.load, lambda config: tuple(config.agents)
    )
    agents = list_agents()
    rules = context.judging_state()
    made_of = (
        bots,
        tuple((info.name, info.filename, info.description) for info in agents),
        rules,
    )
    last = _LAST
    if last is None or last[0] != made_of:
        rows = {name: ("bot", "") for name in bots if members_mod.is_dispatchable_member_name(name)}
        for info in agents:
            masked = _masked_row(info, _roster_mask)
            if masked is not None:
                rows.setdefault(info.name, ("agent", masked["description"]))
        last = (made_of, tuple((name, *row) for name, row in rows.items()))
        if context.judging_state() == rules:
            _LAST = last
    return [_row(*row) for row in last[1]]


async def usable_models_off_loop() -> list[dict[str, Any]]:
    return await asyncio.get_running_loop().run_in_executor(discovery_executor(), usable_models)


def models_for_grant(credential: LocalCredential) -> list[dict[str, Any]]:
    """List only what the verified grant allows, without reading the owner catalog.
    Reads disk: call off the loop.

    The Bots ``POST /v1/responses`` runs for this grant, by the same read. An agent
    an app may run is added here when a route runs one.
    """
    return [_row(name, "bot", "") for name in crew_api_grant_turn.bots_of(credential)]


async def _list_models(request: web.Request) -> web.Response:
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        rows = await usable_models_off_loop()
    else:
        try:
            rows = await asyncio.to_thread(models_for_grant, credential)
        except Exception:  # noqa: BLE001 - neither the roster's nor the record's text is kept
            return contract_error(
                503,
                "instance_unavailable",
                "the Bot roster is unavailable",
                request_id_for(request),
            )
    return web.json_response({"object": "list", "data": rows})


ROUTE_KEY: Final = ("GET", "/v1/models")

#: GET /v1/models serves a verified app credential with no required scope. Its
#: list is the Bots its grant may run a turn with; the owner catalog is never
#: read for it. Every other caller passes the owner gate before the catalog is read.
api_models = owner_route(_list_models, OWNER_ONLY_PUBLIC_ROUTES[ROUTE_KEY[1]], app_route=ROUTE_KEY)
