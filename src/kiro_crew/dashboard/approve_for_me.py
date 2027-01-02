"""Which dashboard sessions may keep KAS "approve for me" on, and which calls it may answer.

With the option on, KAS sends each call it would approve itself as a permission
request carrying its verdict (``AcpEvent.kas_auto_approval``). That request takes
Crew's usual permission path, deny floor first; at the end of it, where Trust or
YOLO would approve, the call is approved without a card only while
:func:`owner_allows` holds for its session. The same answer, asked through
:func:`kiro_crew.acp.kas_approve_for_me.register_owner_check` when a session opens
and before each turn, decides whether the option stays on at all. It is yes only
while all of these hold:

* a person turned approve-for-me on for that session from this dashboard (the
  key is in :func:`approve_for_me_keys`; a gateway restart forgets it, so a
  resumed session starts off again);
* the ``approval_modes`` policy permits it (:func:`approve_for_me_permitted`);
* every slot on that session is one a person drives from the dashboard
  (:func:`kiro_crew.dashboard.deny_override.slot_is_owners`: not app-owned,
  unattended, cron, channel-born, channel-linked or mirrored to Slack), and a
  running turn on it is one the owner sent with no channel text in it
  (:func:`kiro_crew.dashboard.deny_override.turn_is_owners`): the same lines the
  deny-floor override draws;
* no governance profile could bind the session's calls (its surface's, or the
  task bind of a slot's agent: :func:`profile_binds`);
* no slot on that session holds Trust, Reads or a reaching YOLO grant, under
  which Crew answers the calls itself;
* no Dashboard card's turn runs on it: a card turn keeps its human-approval
  floor, so its calls take Crew's permission path.

A sub-agent has no slot. It follows its chat's approve-for-me while the chat holds it, when
a turn (or a sub-agent) the mode answers asked for the run (:func:`_run_allows`).
"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import kas_approve_for_me
from kiro_crew.approval_mode_policy import APPROVE_FOR_ME_MODE, session_mode_permitted
from kiro_crew.dashboard import answering_mode, card_send
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.deny_override import live_run_on, slot_is_owners, turn_is_owners

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

_KEYS_ATTR = "_approve_for_me_keys"


def approve_for_me_keys(state: DashboardState) -> set[str]:
    """The session keys a person turned approve-for-me on for, on *state*."""
    keys = getattr(state, _KEYS_ATTR, None)
    if not isinstance(keys, set):
        keys = set()
        setattr(state, _KEYS_ATTR, keys)
    return keys


def approve_for_me_permitted() -> bool:
    """Whether the ``approval_modes`` policy lets a session hold approve-for-me."""
    return session_mode_permitted(APPROVE_FOR_ME_MODE)


def offered_on(slot: object) -> bool:
    """Whether approve-for-me may be offered on *slot* at all: a slot the owner drives."""
    return slot_is_owners(slot) and not getattr(slot, "_slack_channel", "")


def profile_binds(session_key: str, agent: str = "") -> bool:
    """Whether a governance profile could judge *session_key*'s calls (fail closed).

    The surface's bind, and the task bind of *agent* (the slot's agent) when given.
    A profile bound there may narrow or deny the mode, so approve-for-me stays off.
    """
    try:
        from kiro_crew.platform.governance_profiles import resolve_active_scope

        return resolve_active_scope(session_key, agent=agent) is not None
    except Exception:
        logger.warning("could not resolve the session's governance profile", exc_info=True)
        return True


def _slot_asks_nobody(slot: Any) -> bool:
    """A Bot's running turn that asks nobody (``background_tasks.running_asks_nobody``)."""
    from kiro_crew.dashboard.background_tasks import running_asks_nobody

    return running_asks_nobody(slot)


def _picked_slots(state: DashboardState, session_key: str) -> list[Any]:
    """The slots on *session_key* while the owner's pick stands on every one, else none.

    What holds between turns too: who sent the turn that runs now is not read here.
    """
    keys = approve_for_me_keys(state)
    if not keys or not approve_for_me_permitted():
        return []
    sessions = state.sessions
    fold = sessions._fold_key if sessions is not None else (lambda key: key)
    target = fold(session_key)
    if session_key not in keys and target not in keys:
        return []
    if profile_binds(session_key):
        return []
    yolo = state.is_yolo_active()
    slots = []
    for slot in list(state._slots.values()):
        if fold(effective_session_key(slot)) != target:
            continue
        if not offered_on(slot):
            return []
        agent = getattr(slot, "agent", "")
        if isinstance(agent, str) and agent and profile_binds(session_key, agent):
            return []
        if slot._trust or slot._trust_reads or slot._trust_scope:
            return []
        if yolo and state.yolo_reaches(slot):
            return []
        slots.append(slot)
    return slots


def owner_allows(state: DashboardState, session_key: str) -> bool:
    """Whether *session_key*'s approve-for-me may stay on. Memory reads only: the profiles
    are the ones last loaded, or the pin in force where a call is judged
    (``tool_approval._approve_for_me_allows``)."""
    from kiro_crew.platform.governance_profiles import loaded_profile_pin, pinned_profile_snapshot

    with pinned_profile_snapshot(loaded_profile_pin()):
        return _allows(state, session_key)


def starts_on(state: DashboardState, session_key: str) -> bool:
    """Whether *session_key*'s engine starts with the switch on: while the owner's pick
    stands, whoever sent the turn that starts it.

    The engine reads the switch once. Started without it by a turn that asks as Normal (one
    for a stopped job, a sub-agent's report), it would offer the owner's own turns no
    approve-for-me for as long as it lives. :func:`owner_allows` still answers for the option
    and for each call, so that turn asks as it would on an engine the owner's turn started.
    """
    if session_key.startswith("subagent:"):
        return owner_allows(state, session_key)
    from kiro_crew.platform.governance_profiles import loaded_profile_pin, pinned_profile_snapshot

    with pinned_profile_snapshot(loaded_profile_pin()):
        return bool(_picked_slots(state, session_key))


def _allows(state: DashboardState, session_key: str) -> bool:
    if session_key.startswith("subagent:"):
        return _run_allows(state, session_key)
    slots = _picked_slots(state, session_key)
    if not slots:
        return False
    sessions = state.sessions
    target = sessions._fold_key(session_key) if sessions is not None else session_key
    if card_send.card_turn_running(session_key) or card_send.card_turn_running(target):
        return False
    for slot in slots:
        if getattr(slot, "running", False) and not turn_is_owners(slot):
            return False
        if _slot_asks_nobody(slot):
            # Only while the turn runs: between turns the owner's own choice holds.
            return False
    return True


def _run_allows(state: DashboardState, run_key: str) -> bool:
    """Whether the sub-agent run live on *run_key* follows its chat's approve-for-me now.

    Only a run that a turn the mode answers asked for (``SubagentInfo._approve_for_me``),
    under a chat whose Trust would reach it too (``answering_mode``), while the mode is on
    there. The turn that runs in the chat now says nothing of it.
    """
    info = live_run_on(state, run_key)
    return getattr(info, "_approve_for_me", False) is True and _reaches(state, run_key, info)


def reaches_start(state: DashboardState, run_key: str) -> bool:
    """Whether a workflow the sub-agent run live on *run_key* starts asks nobody, as one its
    chat starts: the mode is on there now, also when it came on after the run was asked for,
    and nothing that keeps the run's own calls off it applies."""
    from kiro_crew.platform.governance_profiles import loaded_profile_pin, pinned_profile_snapshot

    info = live_run_on(state, run_key)
    if info is None or not kas_approve_for_me.engine_supported():
        return False
    with pinned_profile_snapshot(loaded_profile_pin()):
        return _reaches(state, run_key, info)


def _reaches(state: DashboardState, run_key: str, info: Any) -> bool:
    """Whether the approve-for-me on in the chat of run *info* may reach it."""
    root = info.root_session_key or info.parent_session_key
    if answering_mode.owners_chat(root, state)[1] is None:
        return False
    if not answering_mode.run_takes_mode(info, root):
        return False
    from kiro_crew.subagent_manager.turn_session import start_agent

    askers = info._approve_for_me_askers
    if askers is None or not _picked_slots(state, root):
        return False
    # A run that names no agent starts its template's, whose profile binds it. One bound to a
    # run that asked for this one, also after it asked, ends the mode here as it does there.
    return not any(profile_binds(run_key, agent) for agent in (start_agent(info), *askers))


def asking_turn_holds(request: Any, state: DashboardState) -> bool:
    """Whether approve-for-me answers the calls of the turn, or the sub-agent, that sent
    *request*, so a run it asks for follows the mode too.

    Only for an internal caller, by the session it presents. A route reads it when the
    request arrives, as ``deny_override.asking_turn_follows``."""
    return request.get("internal_auth") is True and owner_allows(
        state, request.headers.get("X-Session-Key", "")
    )


def asking_agents(request: Any, state: DashboardState) -> tuple[str, ...] | None:
    """The agents of the sub-agent run that sent *request* and of the runs above it, the
    nearest first: ``()`` for a chat's turn, ``None`` when a run there is not known.

    Read with :func:`asking_turn_holds`, while the run that asks is the one on its key: a
    run it asks for may start later, when another agent goes on with that conversation."""
    key = request.headers.get("X-Session-Key", "")
    if not key.startswith("subagent:"):
        return ()
    run = live_run_on(state, key)
    above = getattr(run, "_approve_for_me_askers", None)
    if run is None or above is None:
        return None
    from kiro_crew.subagent_manager.turn_session import start_agent

    return (start_agent(run), *above)


def with_askers(
    askers: tuple[str, ...] | None, more: tuple[str, ...] | None
) -> tuple[str, ...] | None:
    """*askers* and those of a later request to the same run (a steer, a follow-up, a retry):
    each counts from then on. ``None`` when one of the two is not known."""
    if askers is None or more is None:
        return None
    return tuple(dict.fromkeys((*askers, *more)))


def reads_on(state: DashboardState, session_key: str) -> bool:
    """Whether the mode answers calls now: on only on an engine that checks
    auto-approvals with Crew and while the owner allows it; never on otherwise."""
    return kas_approve_for_me.engine_supported() and owner_allows(state, session_key)


def picker_shows(state: DashboardState, session_key: str) -> bool:
    """What the mode picker shows: the person's own pick, on an engine that supports it.

    A turn that is not the owner's (a background job's end, a card's reply) follows
    Normal while it runs (:func:`reads_on`) and changes nothing the person picked, so
    the picker goes on showing the pick. For display only: no approval reads it.
    """
    return kas_approve_for_me.engine_supported() and bool(_picked_slots(state, session_key))


def install(state: DashboardState) -> None:
    """Answer KAS's owner check from *state* for this gateway's life."""
    kas_approve_for_me.register_owner_check(
        functools.partial(owner_allows, state), functools.partial(starts_on, state)
    )
    # Whether the engine sends its verdict to Crew, read off the loop.
    kas_approve_for_me.refresh_engine_support_soon()
