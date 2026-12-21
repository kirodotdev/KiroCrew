"""Same-crew Bot-to-Bot messages: one Bot's own chat ``session_send``-ing another's.

A Bot's chat is creator-fenced and lives in its own workspace, so
:func:`authorize_target` refuses another Bot's chat as a target
(``workspace_mismatch``, ``not_creator``). This module is the one admission past
both walls, and it is narrow on every axis:

* ``agent.session_control`` is on;
* the verb is a direct ``session_send`` only: never a broadcast's per-target
  send, a read, stop, close or any other verb;
* the caller is a Bot's OWN pinned chat (:func:`is_member_thread`), never one of
  its workers or any other session;
* the target is ANOTHER Bot's own pinned chat;
* the receiving Bot's ``agents.<name>.dm_from`` names the sending Bot. That list is
  written by the owner and is empty by default, so no Bot is reachable until the
  owner names a sender. It is one-way.

Delivery, the steer into a running turn, the ``[sent by session ...]`` envelope,
the incoming-message card and the steer receipts are the existing ``session_send``
path, unchanged.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: The only verb the admission covers.
BOT_DM_OPERATION = "send"


def _thread_slug(slot: Any) -> str:
    """The Bot id a pinned Bot chat's key names, or ``""`` for any other slot."""
    from kiro_crew.dashboard.slot_ownership import is_member_thread
    from kiro_crew.members import slug_from_dm_slot_key

    if not is_member_thread(slot):
        return ""
    return slug_from_dm_slot_key(str(getattr(slot, "key", "") or "")) or ""


def _slugs_by_alias(cfg: Any) -> dict[str, str]:
    """``{roster key: Bot id}`` for every Bot whose id can be derived; no IO."""
    from kiro_crew.members import member_slug

    out: dict[str, str] = {}
    for alias in getattr(cfg, "agents", None) or {}:
        try:
            out[alias] = member_slug(alias, cfg)
        except Exception:  # noqa: BLE001 - a name with no valid id names no Bot
            continue
    return out


def _entry_names(cfg: Any, entry: str, slugs: dict[str, str]) -> set[str]:
    """The roster keys one ``dm_from`` entry can name: by roster key or by Bot id."""
    from kiro_crew.members import canonical_member_key

    named = {alias for alias, slug in slugs.items() if slug == entry}
    try:
        key = canonical_member_key(entry, cfg)
    except Exception:  # noqa: BLE001 - an entry that cannot be resolved names no Bot
        key = ""
    if key in slugs:
        named.add(key)
    return named


def allowed_pair(cfg: Any, sender: str, receiver: str) -> bool:
    """Whether the Bot *receiver*'s ``dm_from`` names the Bot *sender* (both Bot ids).

    An entry names a Bot by its roster name (case-folded) or by its id. It admits
    only when it names exactly one Bot and that Bot is the sender, so an entry that
    is one Bot's name and another Bot's id admits neither. Each id must name exactly
    one Bot on the roster now, so a deleted Bot's id left in a list admits nothing
    and an id two roster Bots share admits neither of them.
    """
    if not sender or not receiver or sender == receiver:
        return False
    slugs = _slugs_by_alias(cfg)
    receivers = [alias for alias, slug in slugs.items() if slug == receiver]
    senders = [alias for alias, slug in slugs.items() if slug == sender]
    if len(receivers) != 1 or len(senders) != 1:
        return False
    for entry in getattr(cfg.agents[receivers[0]], "dm_from", None) or []:
        named = _entry_names(cfg, entry, slugs)
        if len(named) == 1 and slugs[next(iter(named))] == sender:
            return True
    return False


def bot_dm_pair(caller_slot: Any, target_slot: Any) -> tuple[str, str] | None:
    """``(sender id, receiver id)`` when both slots are two different Bots' own chats."""
    sender, receiver = _thread_slug(caller_slot), _thread_slug(target_slot)
    if not sender or not receiver or sender == receiver:
        return None
    return sender, receiver


async def read_bot_dm_config() -> Any | None:
    """The config a direct ``session_send``'s Bot DM gate judges, read off the loop.

    ``None`` when the read raises, which :func:`bot_dm_admits` answers as no
    admission.
    """
    try:
        return await asyncio.to_thread(KiroCrewConfig.load)
    except Exception:  # noqa: BLE001 - no config, no admission
        logger.warning("bot DM: config read failed; the send is not admitted", exc_info=True)
        return None


def bot_dm_admits(
    *, cfg: Any, caller_key: str, caller_slot: Any, target_slot: Any, operation: str
) -> tuple[str, str] | None:
    """The ``(sender, receiver)`` pair this send is admitted for, else ``None``.

    Read at :func:`authorize_target`'s synchronous gate after every containment
    refusal has run, on the *cfg* :func:`read_bot_dm_config` read before it; this
    function does no IO. Admits nothing unless *cfg* has ``agent.session_control``
    on: the ``agent.member_dispatch`` exception that lets a Bot's chat past the
    switch covers only workers it created. Fails closed: no config, a read that
    lost the rows naming the Bots (:func:`bot_rows_unreadable`), or a read that skipped a config layer
    it could not open (``_config_layer_unread``) admits nothing, since the entry
    the owner removed may be the part that was lost.
    """
    from kiro_crew.dashboard.slot_ownership import bot_rows_unreadable

    if cfg is None or operation != BOT_DM_OPERATION or caller_slot is None:
        return None
    if not bool(getattr(getattr(cfg, "agent", None), "session_control", False)):
        return None
    if str(getattr(caller_slot, "key", "") or "") != caller_key:
        return None
    pair = bot_dm_pair(caller_slot, target_slot)
    if pair is None:
        return None
    if bot_rows_unreadable(cfg) or getattr(cfg, "_config_layer_unread", False) is True:
        logger.warning("bot DM: the config read was partial; the send is not admitted")
        return None
    return pair if allowed_pair(cfg, *pair) else None


def resolve_bot_thread(state: Any, target: str) -> Any | None:
    """The one open Bot chat a bare ``member-<id>`` names, else ``None``.

    A Bot's chat key carries its memory generation (``member-<id>.memory-<store>``),
    which another Bot cannot know, so the bare id is accepted as a name for it.
    Two open chats of one Bot answer ``None`` rather than a guess.
    """
    from kiro_crew.members import DM_SLOT_KEY_PREFIX

    if not target.startswith(DM_SLOT_KEY_PREFIX):
        return None
    wanted = target[len(DM_SLOT_KEY_PREFIX) :]
    hits = [s for s in list(state._slots.values()) if wanted and _thread_slug(s) == wanted]
    return hits[0] if len(hits) == 1 else None
