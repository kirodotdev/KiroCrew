"""A member's own desktop client as a runner for their own work.

A desktop Kiro Crew client connected to this server runs, by default, the work
its person sends to their desktop: a chat (``workspace`` lease) or a step an
agent borrows a runner for (``aux`` lease) that asked for the desktops' pool
(:mod:`.desktop_pool`). The client turns it off per server in its own settings.
These routes are how it registers and leaves, with the member's own API token:

* ``POST /api/v1/me/desktops`` ``{name, capacity?, facts?, info?}``: register
  this desktop (a name it already holds replaces that registration). Answers
  the runner token once; the client then polls ``/runner/v1/poll`` like any
  runner. At most :data:`MAX_DESKTOPS` per member.
* ``GET /api/v1/me/desktops``: the member's desktops and whether each is online.
* ``DELETE /api/v1/me/desktops/{runner_id}``: stop running work there. Its
  leases end at the next sweep (``runner_lost``).

A desktop runner takes only its own member's leases (placement sees no one
else's desktop, and ``LeaseService._place`` refuses one as a backstop), and its
token stops working when its member is disabled (``RunnerApi._runner``). A
shared folder never lives on a desktop (``api_folders``): its other members'
turns would run on its owner's computer.
"""

from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    member_of,
    no_content,
    not_found,
    read_body,
)
from kiro_crew.kirocrew_server.api_openapi import list_of, ref
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import model
from kiro_crew.kirocrew_server.pools.api import leases_of
from kiro_crew.kirocrew_server.pools.leases import ONLINE_SECONDS
from kiro_crew.kirocrew_server.store import Runner

#: Desktops one member may run work on at once.
MAX_DESKTOPS = 4
#: Leases one desktop holds at once unless it asks for fewer or more.
DEFAULT_CAPACITY = 2
MAX_CAPACITY = 8
MAX_INFO_KEYS = 16
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")

REGISTER_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["name"],
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string", "maxLength": 63},
        "capacity": {"type": "integer", "minimum": 1, "maximum": MAX_CAPACITY},
        "facts": {"type": "object", "additionalProperties": True},
        "info": {"type": "object", "additionalProperties": True},
    },
}


def view(ctx: ServerContext, runner: Runner) -> dict[str, Any]:
    return {
        "id": runner.id,
        "name": runner.name,
        "capacity": runner.capacity,
        "online": runner.status == "active" and ctx.clock() - runner.last_seen_at <= ONLINE_SECONDS,
        "facts": runner.facts,
        "created_at": runner.created_at,
        "last_seen_at": runner.last_seen_at or None,
    }


def _info(raw: object) -> dict[str, Any]:
    """What the client says it runs, kept to short plain values."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in list(raw.items())[:MAX_INFO_KEYS]:
        if not isinstance(key, str) or len(key) > 32:
            continue
        if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = value[:128]
        elif isinstance(value, list):
            out[key] = [str(v)[:32] for v in value[:8] if isinstance(v, str)]
    return out


async def register_desktop(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    body = await read_body(request, REGISTER_BODY)
    name = body["name"]
    if not NAME_RE.fullmatch(name):
        raise ApiError(400, "invalid_name", "A desktop's name is letters, digits, '.', '_' or '-'.")
    runner, secret = await call(
        ctx,
        ctx.store.register_desktop_runner,
        member.id,
        name=name,
        capacity=int(body.get("capacity") or DEFAULT_CAPACITY),
        facts=model.runner_facts(body.get("facts")),
        info={"agent": _info(body.get("info")), "desktop": True},
        limit=MAX_DESKTOPS,
    )
    await call(ctx, ctx.audit, member, "runner.desktop_register", runner.id, name=runner.name)
    # A lease waiting for this person's desktop can start now.
    leases_of(ctx).wake()
    return json_ok(
        {
            "desktop": view(ctx, runner),
            "runner_token": secret,
            "pool_id": runner.pool_id,
        },
        created=True,
    )


async def list_desktops(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    found = await call(ctx, ctx.store.desktop_runners, member.id)
    return json_ok({"desktops": [view(ctx, r) for r in found if r.status == "active"]})


async def remove_desktop(request: web.Request) -> web.Response:
    ctx = ctx_of(request)
    member = member_of(request)
    runner_id = request.match_info["runner_id"]
    runner = (
        await call(ctx, ctx.store.runner, runner_id)
        if ids.RUNNER_ID_RE.fullmatch(runner_id)
        else None
    )
    if runner is None or runner.owner_id != member.id:
        raise not_found("desktop")
    await call(ctx, ctx.store.delete_runner, runner.id)
    await call(ctx, ctx.audit, member, "runner.desktop_remove", runner.id, name=runner.name)
    # Its leases end now rather than after the runner-lost wait.
    leases_of(ctx).wake()
    return no_content()


_PATH = "/me/desktops"
ROUTES: list[Route] = [
    Route(
        "GET",
        _PATH,
        list_desktops,
        "listDesktops",
        "Your desktops that run your work from this server",
        tag="pools",
        response=list_of("desktops", "Desktop"),
    ),
    Route(
        "POST",
        _PATH,
        register_desktop,
        "registerDesktop",
        "Run your own work on this desktop: answers its runner token once",
        tag="pools",
        body=REGISTER_BODY,
        status=201,
        response={
            "type": "object",
            "properties": {
                "desktop": ref("Desktop"),
                "runner_token": {"type": "string"},
                "pool_id": {"type": "string"},
            },
        },
    ),
    Route(
        "DELETE",
        _PATH + "/{runner_id}",
        remove_desktop,
        "removeDesktop",
        "Stop running your work on this desktop; its leases end",
        tag="pools",
        status=204,
    ),
]

__all__ = ["MAX_DESKTOPS", "ROUTES", "view"]
