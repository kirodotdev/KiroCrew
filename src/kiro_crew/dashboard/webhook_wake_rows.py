"""Webhook connections as rows of the ``list`` tool (``handlers.automation``).

A connection is a webhook token with a target (``webhooks.webhook_target``). The rows are
read from the token store at each call and kept nowhere else, so the store stays the one
record. A chat sees the connections whose target is this chat, and, in a Bot's own thread,
those whose target is that Bot: the addresses ``list`` already answers for. A ``new``
target makes a chat per message and belongs to none, so no chat lists it. A connection an
app made is listed only where delivery would still take it (``webhook_delivery``): its
grant holds, its Bot is still its own, and a chat target is still the app's chat.

A row carries no token, no signing secret, no part of either and no URL: it is built from
``public_entries``, field by field, and its label and instruction are cleaned as delivery
cleans them, with any minted webhook token or signing secret in them masked too. A row
this session made names the ``webhook_connection`` tool's remove, the one agent path that
ends a connection; ``cancel`` does not take a connection's id. Delivery is not touched here.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from kiro_crew import webhook_connections as connections
from kiro_crew import webhooks

logger = logging.getLogger(__name__)

_UNREADABLE = "The webhook connections could not be read now."
#: Rows one answer shows. ``webhooks.MAX_CONNECTIONS`` (100) connections may target one
#: chat or Bot; the rest are counted, and Settings > Webhooks lists them all.
ROWS_SHOWN = 20
_MINTED = re.compile(
    "(?:"
    + re.escape(webhooks.TOKEN_PREFIX)
    + "|"
    + re.escape(webhooks.SIGNING_SECRET_PREFIX)
    + r")[A-Za-z0-9_-]+"
)


def rows_for(
    state: Any, tab: str, bot: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """The connections that send to the chat *tab*, those that send to the Bot *bot* (None:
    this chat is no Bot's own thread), and whether the switch of all webhooks is on.
    Blocking: reads the store and app grants."""
    from kiro_crew.dashboard.webhook_delivery import _app_refusal

    mine: list[dict[str, Any]] = []
    bots: list[dict[str, Any]] = []
    store = webhooks.token_store()
    for entry in store.public_entries():
        target = entry.get("target") or {}
        kind = target.get("kind")
        if kind == connections.TARGET_CHAT and target.get("id") == tab:
            into = mine
        elif bot is not None and kind == connections.TARGET_BOT and target.get("id") == bot:
            into = bots
        else:
            continue
        app = connections.app_of(entry.get("created_by") or "")
        if app and _app_refusal(app, target):
            continue
        if app and kind == connections.TARGET_CHAT:
            slot = state.get_slot(tab)
            if slot is None or getattr(slot, "_app", "") != app:
                continue
        into.append(entry)
    return mine, bots, (store.is_switch_on() if mine or bots else True)


def _made_by(entry: dict[str, Any], session_key: str) -> str:
    made = entry.get("created_by") or ""
    if not made:
        return "made by the owner"
    if made == session_key:
        return "made by this chat, end it with webhook_connection action remove"
    if connections.app_of(made):
        return "made by an app"
    return "made by another chat"


def _said(text: object) -> str:
    """*text* as a row shows it: cleaned as delivery cleans it, a minted secret masked."""
    from kiro_crew.dashboard.webhook_delivery import _clean

    return " ".join(_MINTED.sub("[REDACTED]", _clean(str(text or ""))).split())


def _line(entry: dict[str, Any], session_key: str, now: float) -> str:
    from kiro_crew.channel_host.deliver import _framed
    from kiro_crew.scheduling.chat_wakes import utc

    ends = entry.get("expires_at")
    if ends is not None and now >= ends:
        state = "expired"
    elif entry.get("enabled") is False:
        state = "paused"
    else:
        state = "on"
    if ends is not None:
        state += f", ends {utc(ends)}"
    label, said = _said(entry.get("label")), _said(entry.get("instruction"))
    head = f"- {entry.get('id')} (webhook, {state}, {_made_by(entry, session_key)})"
    words = f"{label}: {said}" if said else label
    return f"{head}: {_framed(words[:200])}"


def _parts(groups: list[tuple[list[dict[str, Any]], str]], session_key: str, off: str) -> list[str]:
    """Each group's header and rows, built in one pass off the loop. The :data:`ROWS_SHOWN`
    places go first to the rows this session made, in any group: those it can end."""
    now = time.time()
    flat = [(n, e) for n, (rows, _) in enumerate(groups) for e in rows]
    ranked = sorted(
        range(len(flat)), key=lambda i: (flat[i][1].get("created_by") != session_key, i)
    )
    kept = set(ranked[:ROWS_SHOWN])
    parts, at = [], 0
    for rows, whom in groups:
        mine = [(i, e) for i, e in enumerate(rows, start=at) if i in kept]
        mine.sort(key=lambda pair: (pair[1].get("created_by") != session_key, pair[0]))
        at += len(rows)
        lines = [_line(e, session_key, now) for _, e in mine]
        if len(rows) > len(mine):
            lines.append(
                f"- {len(rows) - len(mine)} more not shown; Settings > Webhooks lists them all."
            )
        # Said once, on the first header: the switch is one for all connections.
        parts.append(f"Webhook connections that send to {whom}{off}:\n" + "\n".join(lines))
        off = ""
    return parts


async def listing(state: Any, tab: str, session_key: str) -> str:
    """The lines ``list`` adds for the calling tab *tab*, or ``""`` when no connection sends
    here. *tab* is the tab the route proved runs the caller's turn, never an argument."""
    try:
        return await _listing(state, tab, session_key)
    except Exception as exc:  # noqa: BLE001 - the schedules answer must not be lost to this part
        logger.warning("automation: the webhook connections were not read: %s", type(exc).__name__)
        return _UNREADABLE


async def _listing(state: Any, tab: str, session_key: str) -> str:
    from kiro_crew.channel_host.bot_inbox import own_address, slug_in

    address = await own_address(state, tab)
    bot = slug_in(address) if address is not None else None
    mine, bots, switch_on = await asyncio.to_thread(rows_for, state, tab, bot)
    off = "" if switch_on else " (all webhooks are off on this Kiro Crew, so none sends now)"
    groups = [(rows, whom) for rows, whom in ((mine, "this chat"), (bots, "this Bot")) if rows]
    return "\n".join(await asyncio.to_thread(_parts, groups, session_key, off))
