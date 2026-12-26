"""A Bot's Pause: the conductor mode pause (:mod:`kiro_crew.crew_pause`) on a Bot's thread.

A Bot's thread is a root like a conductor mode chat, so a Bot's pause is that
same record with the thread's slot key as its root: no store of its own. This
module holds the few Bot-specific readings around it:

* which words a refusal uses (:func:`paused_text`): a Bot is resumed from its
  profile, a crew from the Board;
* the run result every Bot-owned wake records while it is held
  (:data:`PAUSED_SKIP`);
* which schedule runs as one Bot alone (:func:`runs_as_bot_alone`) and whether
  that Bot is paused (:func:`paused_bot_for_job`).
"""

from __future__ import annotations

from typing import Any

from kiro_crew import crew_pause
from kiro_crew.cron_service.identity import agent_sequence_dispatches

# Defined beside the run fold that leaves these rows out, which the cron chat
# helper loads without this module; the Bot-side writers keep reading it here.
from kiro_crew.cron_service.repeat_runs import PAUSED_SKIP  # noqa: F401


def is_bot_thread_key(slot_key: str) -> bool:
    """Whether *slot_key* is a Bot's own thread key (``member-<slug>``), by its shape alone."""
    from kiro_crew import members as members_mod

    return bool(slot_key) and members_mod.slug_from_dm_slot_key(slot_key) is not None


def held_by_bot(slot: Any) -> bool:
    """Whether the pause holding *slot* is a Bot's: *slot* is a Bot's thread or its worker."""
    from kiro_crew import crew_mode

    if crew_mode.slot_is_mate_thread(slot):
        return True
    return any(is_bot_thread_key(root) for root in crew_pause.roots_naming(slot.key))


#: Each ``crew_paused`` refusal's ``(crew, bot)`` wording, by the surface raising it:
#: a crew is resumed from the Board, a Bot from its profile.
PAUSED_TEXTS: dict[str, tuple[str, str]] = {
    "send": (
        "This crew is paused. Resume it from the Board.",
        "This bot is paused. Resume it from its profile.",
    ),
    "turn": (
        "this crew is paused; resume it from the Board",
        "this bot is paused; resume it from its profile",
    ),
    "create": (
        "the person paused this crew; nothing new starts until they resume it",
        "the person paused this bot; nothing new starts until they resume it from its profile",
    ),
}


def paused_text(slot: Any, surface: str) -> str:
    """*surface*'s refusal text for *slot*: the Bot's wording when the pause is a Bot's."""
    crew, bot = PAUSED_TEXTS[surface]
    return bot if held_by_bot(slot) else crew


def runs_as_bot_alone(job: Any, member: str, member_id: str) -> bool:
    """Whether stored cron *job* runs as *member* and no one else.

    A message job whose ``agent_sequence`` dispatches runs others too; otherwise
    its ``member_id`` is the Bot's, or it has none and its single ``agent_id``
    is the Bot's name.
    """
    if not (job.command or job.script) and agent_sequence_dispatches(job.agent_sequence or []):
        return False
    if job.member_id:
        return bool(member_id) and job.member_id == member_id
    return (job.agent_id or "").strip() == member


def paused_bot_for_job(job: Any, cfg: Any) -> str:
    """The paused Bot *job* runs as alone, ``""`` when none. BLOCKING: reads bindings.

    Only the roots a pause stands on are read, each through its Bot's own
    binding, so a conductor mode pause never names a Bot.
    """
    from kiro_crew import members as members_mod

    agents = getattr(cfg, "agents", None) or {}
    for root in crew_pause.paused_roots():
        slug = members_mod.slug_from_dm_slot_key(root)
        if not slug:
            continue
        try:
            binding = members_mod.read_dm_binding(slug)
        except (OSError, members_mod.MemberSlugError):
            continue
        if not binding or binding.get("slot_key") != root:
            continue
        member = binding.get("member")
        if not isinstance(member, str) or not member:
            continue
        record = agents.get(member)
        if record is None:
            continue
        if runs_as_bot_alone(job, member, getattr(record, "member_id", "") or ""):
            return member
    return ""
