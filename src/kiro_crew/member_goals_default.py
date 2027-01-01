"""A new Bot's Heartbeat default: stamped at creation, spent by its first goal.

The create paths (the dashboard route, ``kirocrew agent create``, app members, the first
Bot) call :func:`owe_heartbeat_default_for` before they publish the Bot's binding;
``member_goals.set_goal`` spends the stamp (``heartbeat_default``). Kept out of
``member_goals``, which the Bot MCP servers load at start, because only a create runs it.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew import member_goals

logger = logging.getLogger(__name__)


def owe_heartbeat_default(slug: str, member: str) -> None:
    """Stamp a Bot just made as one whose first goal turns its Heartbeat on.

    Only a record with no goal and no stamp yet is stamped, so a kept record (an adopted
    memory store) or a second call changes nothing.
    """

    def fn(rec: dict[str, Any]) -> None:
        if not rec["goals"] and rec.get("heartbeat_default") is None:
            rec["heartbeat_default"] = member_goals.HEARTBEAT_DEFAULT_OWED

    member_goals._mutate(slug, member, fn)


def owe_heartbeat_default_for(cfg: Any, name: str, *, adopted: bool = False) -> None:
    """Settle the Heartbeat default of the Bot *name* the create route is making in *cfg*.

    Called before the binding is published, so no goal save reaches the Bot first. A new
    Bot is stamped owed (:func:`owe_heartbeat_default`); one that *adopted* a kept store
    spends the deleted Bot's unused stamp (:func:`spend_heartbeat_default`). The write
    names the slug as the stable member id it is. For a new Bot it is best-effort: a
    failure is logged, and the Bot is then as one made before this field. For an adopter
    a failure raises :class:`OSError`, which refuses the create. shortcut: a create that fails after
    this leaves the empty stamped record under the unpublished member id; it holds no
    goal and matters only if that id is made again, as a new Bot.
    """
    agent = getattr(cfg, "agents", {}).get(name)
    member_id = getattr(agent, "member_id", "") or ""
    if not member_id:
        return
    token = member_goals.STABLE_ID.set(True)
    try:
        (spend_heartbeat_default if adopted else owe_heartbeat_default)(member_id, name)
    except Exception as exc:
        if adopted:
            # A kept stamp left owed would turn the adopter's Heartbeat on unasked, so
            # the create stops here, before the binding is published.
            raise OSError(f"the kept goal record of {name!r} could not be read") from exc
        logger.warning("new Bot %s: could not settle the Heartbeat default", name, exc_info=True)
    finally:
        member_goals.STABLE_ID.reset(token)


def spend_heartbeat_default(slug: str, member: str) -> None:
    """Spend an owed Heartbeat default unused, so the next first goal leaves the switch off.

    For a kept record a new Bot adopts (:func:`owe_heartbeat_default_for`): the stamp was
    the deleted Bot's, not this one's. A record with no owed stamp is not written.
    """
    if (
        member_goals.read_goals(slug, member).get("heartbeat_default")
        != member_goals.HEARTBEAT_DEFAULT_OWED
    ):
        return

    def fn(rec: dict[str, Any]) -> None:
        if rec.get("heartbeat_default") == member_goals.HEARTBEAT_DEFAULT_OWED:
            rec["heartbeat_default"] = member_goals.HEARTBEAT_DEFAULT_SPENT

    member_goals._mutate(slug, member, fn)
