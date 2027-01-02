"""The public Slack channels a Bot's connection is in: ``/api/members/{slug}/channels/slack/joined``.

``GET ?member=<name>``, gated as the Bots page's connection read is
(``bot_channels._gate``): the owner gate, which an admitted Shared Crew teammate
passes too, and no app token. The Bot is resolved to its own Slack connection here,
from the saved entries; the request never names a server. The entry must be the one
the running host runs, and the ``channels`` policy must permit Slack now. The channel
server answers (``kirocrew_channel_slack.channel_list``), through the running host's
UI key (``channel_host.boot.ui_call``), since the server, not this process, holds the
Slack token; it leaves out a channel the policy's ``allowed_channel_ids`` refuses. Each
answer given once the gate and the Bot check passed writes one SEL row (the Bot, its
server and the outcome, never a channel); the gate audits its own refusals.

Answer::

    200 {"channels": [{"id": "C…", "name": "general"}], "complete": true,
         "private_listed": false}
    4xx/5xx {"error": "<plain sentence>", "code": "<reason>"}

``channels`` is sorted by name. ``complete`` is false when the list stopped with more
to read: at the server's page cap or its time limit. ``private_listed`` is always false: the app has no
``groups:read``, so private channels are never listed. A failure always carries a
``code`` (:data:`ERRORS`), never Slack's own text, and never an empty list.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import bot_channels
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.bot_channels import _gate, _refuse, _resolve_bot

logger = logging.getLogger(__name__)

#: The SEL operation each read is recorded under.
OPERATION = "members.channels.slack_joined"
#: The channel server's tool (``kirocrew_channel_slack.channel_list.TOOL``).
TOOL = "list_joined_channels"
#: Each reason code: (HTTP status, the sentence the answer carries).
ERRORS: dict[str, tuple[int, str]] = {
    "no_slack_connection": (404, "this Bot has no Slack connection"),
    "host_not_running": (409, "restart Kiro Crew once to start its channel connections"),
    "denied": (409, "the channels policy turns this connection off"),
    "restart_needed": (409, "this connection changed since it started; restart it first"),
    "server_stopped": (409, "this Bot's Slack connection is not running or did not answer"),
    "relay_mode": (409, "the channel list is not available over the Kiro relay"),
    "missing_permission": (502, "the Slack app lacks the permission to list channels"),
    "signed_out": (502, "Slack no longer accepts this connection's token"),
    "rate_limited": (502, "Slack asked to wait; try again in a minute"),
    "slack_error": (502, "Slack did not list the channels"),
    "slack_unreachable": (502, "Slack could not be reached"),
    "timed_out": (502, "listing the channels took too long; try again"),
    "server_error": (502, "the Slack connection did not answer"),
}


def _fail(code: str) -> web.Response:
    status, error = ERRORS[code]
    return _refuse(code, error, status)


def _slack_server(cfg: KiroCrewConfig, slug: str, bot: str) -> tuple[str, str]:
    """``(server, "")`` for Bot *bot*'s Slack connection, or ``(entry, reason)``. Blocking."""
    from kiro_crew.channel_host.boot import (
        STATE_DIRNAME,
        config_applied,
        config_denied,
        config_held,
        config_shared,
        server_listening,
    )
    from kiro_crew.channel_host.settings import entry_fingerprint
    from kiro_crew.config.paths import data_home

    servers = getattr(getattr(cfg, "channel_servers", None), "servers", {}) or {}
    rows = [
        row
        for row in bot_channels.connections_for(
            servers,
            bot,
            slug,
            data_home() / STATE_DIRNAME,
            config_applied(),
            config_denied(),
            config_shared(),
            server_listening,
            config_held(),
        )
        if row["channel_type"] == "slack" and row["valid"]
    ]
    if not rows:
        return "", "no_slack_connection"
    # The one the Bots page wrote first, else a hand-written one.
    row = next((r for r in rows if r["managed"]), rows[0])
    entry = str(row["entry"])
    applied = config_applied()
    if not applied:
        # No host runs (it records what it runs when it starts).
        return entry, "host_not_running"
    if row["denied"]:
        return entry, "denied"
    # A saved change the host does not run yet may name another workspace: the
    # running server would answer with the old one's channels.
    if applied.get(entry) != entry_fingerprint(servers[entry]):
        return entry, "restart_needed"
    return str(row["server"]), ""


def _slack_permitted() -> bool:
    """Whether the ``channels`` policy permits Slack now, as the host's own start gate
    asks it (host surface, fail closed), but with no transport-start audit row: this
    read writes its own (:func:`_audit`). Blocking."""
    from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY, governance_permits

    try:
        decision = governance_permits(
            "channels", "slack", session_key=HOST_SESSION_KEY, fail_closed=True
        )
    except Exception:  # noqa: BLE001 - an error refuses, as the start gate's does
        logger.warning("slack channel list: channels policy unreadable", exc_info=True)
        return False
    return getattr(decision, "permitted", False) is True


def _audit(request: web.Request, resources: str, outcome: str, error: str = "") -> None:
    """One SEL row for one read; blocking. Never the channels themselves."""
    from kiro_crew.sel import sel

    try:
        sel().log_api_access(
            caller=str(request.get("user") or "unknown"),
            operation=OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - an unwritable audit log must not fail the read
        logger.warning("slack channel list: SEL write failed", exc_info=True)


async def _answer(request: web.Request, resources: str, code: str = "", **ok: Any) -> web.Response:
    await asyncio.to_thread(_audit, request, resources, "failed" if code else "success", code)
    return _fail(code) if code else web.json_response(ok)


async def api_bot_channel_list(request: web.Request) -> web.Response:
    """GET /api/members/{slug}/channels/slack/joined?member=<name>."""
    from kiro_crew.channel_host.boot import ui_call
    from kiro_crew.channel_host.mcp_http import ChannelServerError, ChannelServerUnreachable

    denied = await _gate(request, "members.channels.read", write=False)
    if denied is not None:
        return denied
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    slug = request.match_info["slug"]
    bot, refused = _resolve_bot(cfg, slug, request.query.get("member", ""))
    if refused is not None:
        return refused
    server, code = await asyncio.to_thread(_slack_server, cfg, slug, bot)
    where = f"{bot}/{server}"
    if code:
        return await _answer(request, where, code)
    # Asked now: the host's own answer is from its last check, up to a minute old.
    if not await asyncio.to_thread(_slack_permitted):
        return await _answer(request, where, "denied")
    try:
        answer: dict[str, Any] = await ui_call(server, TOOL, {})
    except RuntimeError:
        return await _answer(request, where, "host_not_running")
    except (OSError, ChannelServerUnreachable):
        # Not ready, or its process died and the host has not noticed yet: no answer.
        return await _answer(request, where, "server_stopped")
    except ChannelServerError as exc:
        # The text is the server's own, not Slack's; kept out of the answer anyway.
        logger.info("slack channel list of %s failed: %s", server, exc)
        return await _answer(request, where, "server_error")
    reason = answer.get("reason")
    if reason is not None:
        return await _answer(request, where, reason if reason in ERRORS else "server_error")
    channels = answer.get("channels")
    # A row it cannot read fails the answer: dropping it would make "not known" read
    # as "not in that channel".
    if not isinstance(channels, list) or not all(
        isinstance(c, dict) and c.get("id") for c in channels
    ):
        return await _answer(request, where, "server_error")
    return await _answer(
        request,
        where,
        channels=[{"id": str(c["id"]), "name": str(c.get("name") or "")} for c in channels],
        complete=bool(answer.get("complete")),
        private_listed=False,
    )


def register(app: web.Application) -> None:
    app.router.add_get("/api/members/{slug}/channels/slack/joined", api_bot_channel_list)
