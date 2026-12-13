"""Where a ``memory.send`` card sends from: the calling chat's own memory, set by the gateway.

``propose_change`` hands the agent's ``to`` and ``items`` here before the card is
built (``handlers.change_cards.api_cards_agent_propose``). The gateway adds
``source`` (the store this chat runs on), ``sender`` (the bot whose chat it is, or
``""`` for an ordinary chat) and a fresh ``nonce``; a caller that names any of them
is refused. Only two callers may send:

* a bot's own chat, from that bot's memory, while it is the store the bot's
  configuration binds;
* an ordinary chat on Global memory, from Global.

A worker session, an incognito or temporary chat, and a chat on any other store are
refused. ``cards.propose`` already admits only a turn the person sent.
"""

from __future__ import annotations

import asyncio
import secrets
from typing import Any

from aiohttp import web

from kiro_crew import change_card_memory_send as send_kind
from kiro_crew.dashboard.change_cards import CardError


async def memory_send_params(
    request: web.Request, slot_key: str, sk: str, params: Any
) -> dict[str, Any]:
    """*params* with the gateway's fields added, or raise ``CardError``."""
    from kiro_crew import members as members_mod
    from kiro_crew.change_card_catalog_kinds import CardCatalogError
    from kiro_crew.dashboard.member_memory_records import own_store
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    if not isinstance(params, dict):
        raise CardError(400, "invalid_params", "params must be an object")
    named = sorted(set(params) & set(send_kind.GATEWAY_FIELDS))
    if named:
        raise CardError(400, "invalid_param", f"'{named[0]}' is set by the gateway, not the caller")
    if members_mod.is_crewmate_worker_session(slot_key) or members_mod.is_crewmate_worker_session(
        sk
    ):
        raise CardError(403, "not_a_chat", "send memories from the bot's own chat, not a worker")
    slot = request.app["state"].get_slot(slot_key)
    if slot is None:
        raise CardError(403, "not_a_chat", "only a chat the user is in can send memories")
    if getattr(slot, "memory_mode", "persistent") != "persistent":
        raise CardError(403, "memory_off", "this chat does not use memory")
    thread_store = str(getattr(slot, "memory_store", "") or DEFAULT_MEMORY_STORE)
    member = getattr(slot, "agent", "")
    if getattr(slot, "mode", "") == members_mod.DM_SLOT_MODE and isinstance(member, str) and member:
        try:
            store = await asyncio.to_thread(own_store, member)
        except CardCatalogError as exc:
            raise CardError(403, exc.code, exc.message) from None
        if store != thread_store:
            raise CardError(403, "not_own_store", "this chat is not the bot's own thread")
        sender = member
    elif thread_store == DEFAULT_MEMORY_STORE:
        store, sender = DEFAULT_MEMORY_STORE, ""
    else:
        raise CardError(403, "not_own_store", "this chat's memory cannot send to a bot")
    to = params.get("to")
    if isinstance(to, str):
        to = await asyncio.to_thread(resolve_bot, to)
    return {
        **params,
        "to": to,
        "items": _scrubbed_reasons(params.get("items")),
        "source": store,
        "sender": sender,
        "nonce": secrets.token_hex(16),
    }


#: How many bots an unknown-name refusal lists.
_NAMED_BOTS_MAX = 20


def resolve_bot(name: str) -> str:
    """The configuration key of the bot *name* means, or raise ``CardError``. Blocking.

    An agent may name the receiver by its key (``headless-crew``) or by the name the
    person sees (``Headless Crew``), in any case. An exact key wins; otherwise the
    one bot whose key or shown name matches without case. No match, or two, is
    refused with the bots there are, so the agent can propose again.
    """
    from kiro_crew.agent_files import member_label
    from kiro_crew.config.loader import KiroCrewConfig

    agents = KiroCrewConfig.load().agents
    bots = {key: member_label(key, entry) for key, entry in agents.items() if entry.member_id}
    if name in bots:
        return name
    want = " ".join(name.split()).casefold()
    found = [key for key, label in bots.items() if want in (key.casefold(), label.casefold())]
    if len(found) == 1:
        return found[0]
    shown = sorted(f"{bots[key]} ({key})" for key in (found or bots))
    listed = ", ".join(shown[:_NAMED_BOTS_MAX])
    if len(shown) > _NAMED_BOTS_MAX:
        listed += f", and {len(shown) - _NAMED_BOTS_MAX} more"
    if found:
        raise CardError(
            400, "ambiguous_bot", f"more than one bot is called '{name}'; name it by key: {listed}"
        )
    raise CardError(
        404, "unknown_bot", f"no bot is called '{name}'; the bots are: {listed or 'none'}"
    )


def _scrubbed_reasons(items: Any) -> Any:
    """Each row's reason through the memory scrubber, as the rows' own text is."""
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    if not isinstance(items, list):
        return items
    return [
        (
            {**item, "reason": str(_redact_memory_field(item["reason"]))}
            if isinstance(item, dict) and isinstance(item.get("reason"), str)
            else item
        )
        for item in items
    ]
