"""A Bot's ``bot_id``: the one id that owns the MCP event subscriptions it makes.

A Bot's address (``bot:<slug>``) follows its ``member_id``, and a Bot that adopts a deleted
Bot's kept memory takes that ``member_id`` on purpose. So a row owned by the address, or by
the session that subscribed, would pass to the adopting Bot. The owner of a new
``to="bot"`` row is the Bot's ``bot_id`` instead (``agents.<name>.bot_id``): ``bot_`` and
a UUID v4 in its 32-character hex form, which every create (an adopt too) writes into the new
entry (``persist_member_config``), and
that a Bot made before ``bot_id`` gets at the next gateway start (:func:`give_each_bot_one`)
or at its first subscribe, whichever comes first. It holds no slug, no
``member_id`` and no person, so it stays the same through a rename or a change of owner,
and nothing reuses one: a deleted Bot's ``bot_id`` goes with its config entry.

This is the Crew config field. It is not Slack's or WeCom's bot id, nor the Bot name the
Crew API's ``{bot_id}`` path segment carries.

``docs/system-specs/modules/bot-subscription-parity.md`` states what this keeps.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import threading
import uuid
from collections.abc import Callable
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: The config field of a Bot's entry that holds its ``bot_id``.
FIELD = "bot_id"
#: The one form of a ``bot_id``: ``bot_`` and a UUID v4 as 32 lower-case hex characters
#: (``uuid.UUID.hex``), so the part after the prefix fits a UUID column. The prefix sets
#: it apart from Slack's and WeCom's own bot ids.
_BOT_ID = re.compile(r"bot_[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}")


def new_bot_id() -> str:
    """A new ``bot_id``: ``bot_`` and a fresh UUID v4, never one in use."""
    return "bot_" + uuid.uuid4().hex


#: The fault last logged for each Bot slug. A standing fault is logged once, when it
#: starts; a Bot whose ``bot_id`` reads right again is forgotten, so a fault that comes
#: back is logged again. Logging only: no answer here reads it.
_FAULTS: dict[str, str] = {}
_FAULTS_LOCK = threading.Lock()


def _fault(slug: str, fault: str, message: str, *args: Any, exc_info: bool = False) -> None:
    """Log *message* for the Bot *slug* once while *fault* lasts."""
    with _FAULTS_LOCK:
        if _FAULTS.get(slug) == fault:
            return
        _FAULTS[slug] = fault
    logger.warning(message, *args, exc_info=exc_info)


def _cleared(slug: str) -> None:
    """The Bot *slug* has no standing fault now."""
    with _FAULTS_LOCK:
        _FAULTS.pop(slug, None)


def _bot_named(cfg: Any, slug: str) -> Optional[tuple[str, Any]]:
    from kiro_crew import members

    for name, agent in cfg.agents.items():
        if not members.is_dispatchable_member_name(name):
            continue
        try:
            if members.member_slug(name, cfg) == slug:
                return name, agent
        except members.MemberSlugError:
            continue
    return None


def _whole_config() -> Any:
    """The loaded config, or None when it was not read whole: then nobody is judged."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
    from kiro_crew.config.unparsed import read_as_defaults

    try:
        cfg = KiroCrewConfig.load()
    except Exception:  # noqa: BLE001 - an unreadable config answers nothing
        return None
    degraded = set(getattr(cfg, "degraded_sections", ()) or ())
    if read_as_defaults(cfg) or degraded & {"agents", DEGRADED_WHOLE_CONFIG}:
        return None
    return cfg


def _valid(bot_id: object) -> bool:
    return isinstance(bot_id, str) and _BOT_ID.fullmatch(bot_id) is not None


def _shared(cfg: Any, bot_id: str) -> bool:
    """Whether more than one config entry holds *bot_id* (an entry copied by hand): then
    none of them is its owner."""
    return sum(getattr(agent, FIELD, "") == bot_id for agent in cfg.agents.values()) > 1


def current_owner(slug: str) -> Optional[str]:
    """The ``bot_id`` of the Bot at address slug *slug* now; ``""`` when no Bot has that
    slug. None when that cannot be told: the config is not read whole, or the Bot's
    ``bot_id`` is missing, not one this build wrote (a hand edit, a whole-file save from an
    older read), or held by another entry too. Then a row it may own is kept and sends
    nothing until its ``bot_id`` is right again. Blocking."""
    cfg = _whole_config()
    if cfg is None:
        return None
    found = _bot_named(cfg, slug)
    if found is None:
        _cleared(slug)
        return ""
    bot_id = getattr(found[1], FIELD, "")
    if _valid(bot_id):
        if not _shared(cfg, bot_id):
            _cleared(slug)
            return bot_id
        _fault(slug, "shared", "events: Bot %r shares its bot_id with another entry", slug)
    elif bot_id:
        _fault(slug, "foreign", "events: Bot %r has a bot_id this build did not write", slug)
    return None


def stale(address: str, owner: str) -> Optional[bool]:
    """Whether *owner* (a ``bot_id``) is not the Bot at *address* (``bot:<slug>``) now:
    True, so what it owns wakes nobody; None when that cannot be told. Blocking."""
    from kiro_crew.channel_host.bot_inbox import slug_in

    slug = slug_in(address)
    if slug is None:
        return True  # No Bot's address: no Bot owns what it holds.
    now = current_owner(slug)
    return None if now is None else now != owner


def _entry_of(slug: str) -> Optional[tuple[Any, str, str, str]]:
    """``(config, name, member_id, bot_id)`` of the live Bot *slug*, None when there is none
    or the config is not read whole. An absent ``bot_id`` and the empty one a whole-record
    save writes both read as ``""``."""
    cfg = _whole_config()
    found = _bot_named(cfg, slug) if cfg is not None else None
    if found is None:
        return None
    name, agent = found
    return (cfg, name, getattr(agent, "member_id", ""), getattr(agent, FIELD, ""))


def owner_to_subscribe(slug: str, *, owns_rows: Callable[[], bool]) -> Optional[str]:
    """The ``bot_id`` of the Bot *slug*, written first when its entry has none (a Bot made
    before ``bot_id``); None when the Bot or its entry cannot be read or written, holds
    something there this build did not write (never written over), or shares it with
    another entry. Nor is one written while *owns_rows* says live rows at the Bot's
    address have an owner: then its ``bot_id`` was lost, and a new one would end them.
    Blocking."""
    found = _entry_of(slug)
    if found is None:
        return None
    cfg, name, member_id, bot_id = found
    if _valid(bot_id):
        if not _shared(cfg, bot_id):
            _cleared(slug)
            return bot_id
        _fault(slug, "shared", "events: Bot %r shares its bot_id with another entry", slug)
        return None
    if bot_id:
        _fault(slug, "foreign", "events: Bot %r has a bot_id this build did not write", slug)
        return None
    if owns_rows():
        _lost(slug, name)
        return None
    try:
        stored = _write_missing({name: member_id})
    except Exception:  # noqa: BLE001 - said to the caller as unavailable
        _unsaved(slug, exc_info=True)
        return None
    if name in stored:
        _cleared(slug)
    return stored.get(name)


def _lost(slug: str, name: str) -> None:
    _fault(
        slug,
        "missing",
        "events: Bot %r has no bot_id but owns subscriptions; restore agents.%s.%s",
        slug,
        name,
        FIELD,
    )


def _unsaved(slug: str, *, exc_info: bool) -> None:
    _fault(
        slug, "unsaved", "events: the bot_id of Bot %r could not be saved", slug, exc_info=exc_info
    )


def _write_missing(missing: dict[str, str]) -> dict[str, str]:
    """Write a new ``bot_id`` into each entry of *missing* (config name -> the
    ``member_id`` it was read with, and no ``bot_id``), in one write, and nothing when none
    is still missing: the ``bot_id`` written, by name. The one writer of a ``bot_id`` after
    create: the first subscribe and the start (:func:`give_each_bot_one`). What the write
    raises propagates. Blocking."""
    from kiro_crew.config.loader import _invalidate_config_cache, update_config_locked

    stored: dict[str, str] = {}

    def mutate(data: dict) -> Optional[dict]:
        stored.clear()  # update_config_locked may run the mutation again
        agents = data.get("agents") or {}
        for name, member_id in missing.items():
            entry = agents.get(name)
            # Written only where it was read missing: a bot_id there since (another call's,
            # or a Bot re-made under the name since the read) is never taken as this one's.
            if (
                not isinstance(entry, dict)
                or (entry.get("member_id") or "") != member_id
                or entry.get(FIELD, "") != ""
            ):
                continue
            entry[FIELD] = new_bot_id()
            stored[name] = entry[FIELD]
        return data if stored else None

    update_config_locked(mutate=mutate)
    _invalidate_config_cache()
    return dict(stored)


def give_each_bot_one(owned: Callable[[], set[str]]) -> dict[str, str]:
    """Write a ``bot_id`` for every Bot whose entry has none, in one write, so none waits
    for its first subscribe; the gateway start runs it (``start_around_tabs``). The
    ``bot_id`` written, by slug. Nothing is written while the config is not read whole, and
    no write is made when no Bot is missing one. An entry that holds a ``bot_id`` (one
    shared with another entry, or one this build did not write) is left as it is. A Bot
    whose address has a live owned row (*owned*: every such address) gets none, as at its
    first subscribe: its ``bot_id`` was lost, and a new one would end those rows. A failed
    write, or subscriptions that cannot be read, is logged once and tried again at the
    next start or subscribe. Blocking."""
    from kiro_crew import members
    from kiro_crew.channel_host.bot_inbox import address_of

    cfg = _whole_config()
    if cfg is None:
        return {}
    missing: dict[str, tuple[str, str]] = {}  # name -> (slug, member_id)
    for name, agent in cfg.agents.items():
        stored_id: str = getattr(agent, FIELD, "")
        if stored_id or not members.is_dispatchable_member_name(name):
            continue
        try:
            missing[name] = (members.member_slug(name, cfg), getattr(agent, "member_id", ""))
        except members.MemberSlugError:
            continue
    if not missing:
        return {}
    try:
        held = owned()
    except Exception:  # noqa: BLE001 - nothing is written until they can be read
        logger.warning("events: the subscriptions could not be read; no bot_id written now")
        return {}
    for name, (slug, _) in list(missing.items()):
        if address_of(slug) in held:
            _lost(slug, name)
            del missing[name]
    if not missing:
        return {}
    try:
        stored = _write_missing({name: member_id for name, (_, member_id) in missing.items()})
    except Exception:  # noqa: BLE001 - the Bots work as before and wait for the next try
        for index, (slug, _) in enumerate(missing.values()):
            _unsaved(slug, exc_info=index == 0)
        return {}
    for name in stored:
        _cleared(missing[name][0])
    return {missing[name][0]: bot_id for name, bot_id in stored.items()}


def owned_addresses() -> set[str]:
    """Every address with a live row that has an owner (``bot_rows``), read from the
    events store whether or not a source runs. Raises when the store cannot be read."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.dashboard.resource_event_sink import store_path
    from kiro_crew.events import bot_rows
    from kiro_crew.events.local import rows_in
    from kiro_crew.events.mcp_source import _terminal

    return {
        row["to"]
        for row in rows_in(store_path(data_home()))
        if bot_rows.owner_of(row) and not _terminal(row)
    }


async def owner_at(address: str) -> Optional[str]:
    """:func:`current_owner` of the Bot *address* names; ``""`` for any other address.
    The ``owner_now`` of ``McpSource``."""
    from kiro_crew.channel_host.bot_inbox import slug_in

    slug = slug_in(address)
    if slug is None:
        return ""
    return await asyncio.to_thread(current_owner, slug)


async def caller_owner(
    address: str,
    *,
    subscribing: bool = False,
    owns_rows: Optional[Callable[[], bool]] = None,
) -> str:
    """The ``bot_id`` a call from the Bot's own thread acts as, for its Bot's *address*;
    ``""`` for a chat's address, or while it cannot be read (then the caller acts as its
    session alone). A subscribe writes the ``bot_id`` first (:func:`owner_to_subscribe`,
    with *owns_rows*), and is refused while it cannot."""
    from kiro_crew.channel_host.bot_inbox import slug_in
    from kiro_crew.events.api import Refused

    slug = slug_in(address)
    if slug is None:
        return ""
    if not subscribing:
        found = await asyncio.to_thread(current_owner, slug)
        return found or ""
    owner = await asyncio.to_thread(
        functools.partial(owner_to_subscribe, slug, owns_rows=owns_rows or (lambda: False))
    )
    if owner is None:
        raise Refused("unavailable", "this Bot's bot_id could not be read or saved; try again")
    return owner
