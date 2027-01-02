"""The locked last step of a dashboard Slack link: final checks and the write.

Split out of :mod:`kiro_crew.dashboard.chat_slack` (file-size cap). The caller,
``link_slot_to_slack``, has already posted or chosen the thread; this step holds
``slot._lock`` and the session switch lock across the late Conductor check, the
channel-pin recheck and ``state.link_slack``, and reports what it found so the
caller can answer, audit and post any courtesy note outside the locks.

Helpers that tests patch on ``chat_slack`` are looked up there at call time, so
those seams keep working.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.conductor_audience import _ConductorAudienceRefused
from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock


async def commit_slack_link(
    state: Any,  # DashboardState
    slot: Any,  # _ChatSlot
    session_key: str,
    *,
    requested: tuple[bool, str, str],
    target_channel: str,
    thread_ts: str,
    link_selection: tuple[str, str],
    link_record: Any,
    fresh_owner_dm_anchor: bool,
    owner_id: str,
) -> tuple[bool, str, bool, tuple[tuple[str, str], ...]]:
    """Return ``(closed, refusal, pin_denied, prior_controls)``.

    At most one of the first three is set; when none is, the link was written
    and ``prior_controls`` names the previous owner's controls to spend once it
    is saved. ``_ConductorAudienceRefused`` from the write propagates.
    """
    from kiro_crew.dashboard import chat_slack as cs
    from kiro_crew.slack.handler import channel_pinned_agent, link_agent_mismatch

    refusal = ""
    closed = False
    pin_denied = False
    _prior_controls: tuple[tuple[str, str], ...] = ()
    async with slot._lock, slot_switch_session_lock(session_key):
        if not cs.slot_is_live(state, slot):
            closed = True
        else:
            # The chat may have turned Crew Mode on while the reads and
            # posts above awaited. Offloaded for the same reason as the
            # early check: the owner-DM probe may wait on the store lock.
            refusal = await asyncio.to_thread(cs._conductor_link_refusal, state, slot, requested)
            # The hop ran off the loop: teardown does not take
            # slot._lock, so a close can have begun or popped the slot
            # while it waited. Re-check before the write; link_slack
            # silently skips a slot that is not live, and this path must
            # report the close instead of an audited success.
            if not cs.slot_is_live(state, slot):
                closed = True
                refusal = ""
        if not closed and not refusal:
            # The previous owner's control is struck through once the link
            # is saved (below), so the thread does not visibly carry a
            # question that now belongs to another conversation. Best
            # effort: the control's own token names the conversation that
            # asked, so a click on it is refused when it arrives whether or
            # not this edit succeeded. Our OWN key is skipped -- re-linking
            # a thread to the slot that already holds it must not strike
            # that slot's live control. Read BEFORE the reassign:
            # ``link_slack`` moves the thread -> slot index onto THIS slot,
            # so resolving afterwards would name the new owner.
            _prior_owner_keys = cs.slack_options_owner_keys_snapshot(state, thread_ts)
            _own_keys = {effective_session_key(slot), slot.key}
            _prior_keys = [k for k in _prior_owner_keys if k not in _own_keys]
            # Exact controls to spend after the link is saved, captured now:
            # a concurrent relink can record a fresh control during the
            # await below, and a session-wide drain would strike it too.
            _prior_controls = tuple(
                (key, posted.ts) for key in _prior_keys for posted in cs.options_records(state, key)
            )
            # The channel's agent, read again with no await before the link
            # is published: the slot's agent may have changed while the
            # posts above awaited.
            if (
                channel_pinned_agent(target_channel) is not None
                and (
                    getattr(slot, "agent", "") or "",
                    getattr(slot, "agent_kind", "") or "",
                )
                != link_selection
            ) or (link_agent_mismatch(target_channel, slot, link_record) is not None):
                pin_denied = True
            else:

                def _refuse_a_second_audience() -> None:
                    if cs.conductor_second_audience(state, slot, session_key, adding_slack=True):
                        raise _ConductorAudienceRefused

                # `link_slack` runs this check inside its own map-lock
                # batch, before any mutation, and writes on the way out.
                # The mirror path takes the same lock, so whichever surface
                # commits first, the other refuses. The one place the
                # owner-DM mark is minted: a NEW anchor this gateway posted
                # to ``open_dm(owner_id)``; it is stored in the same write.
                mark = ""
                if fresh_owner_dm_anchor:
                    from kiro_crew.owner_dm_mark import sign_owner_dm_mark

                    mark = sign_owner_dm_mark(session_key, target_channel, thread_ts, owner_id)
                # The session key is re-read at the write: a binder that
                # rebound the slot during the posts above is refused.
                cs._require_linked_session(slot, session_key)
                if mark:
                    state.link_slack(
                        slot.key,
                        thread_ts,
                        target_channel,
                        owner_dm_mark=mark,
                        before_write=_refuse_a_second_audience,
                    )
                else:
                    state.link_slack(
                        slot.key,
                        thread_ts,
                        target_channel,
                        before_write=_refuse_a_second_audience,
                    )
    return closed, refusal, pin_denied, _prior_controls
