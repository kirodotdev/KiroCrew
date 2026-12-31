"""The Workers tab's Stop button: stop ONE worker's turn from the code channel.

The Workers tab (:mod:`.tabs`) is a ``block_kit`` view; a click on one of its
buttons reaches the app as a ``block_actions`` payload whose ``container`` names
the view (`agents.conversations.setView`_). Nothing in the payload is trusted to
pick what is stopped:

1. **The gates every channel button passes** -- the feature on, one clicking
   user, the workspace admitted, the ``channels`` policy, a bound code channel --
   are :func:`.actions.admit`'s, shared with the context bar's own Stop.
2. **The view is ours.** The container's view id must equal the Workers tab this
   gateway recorded for THAT channel (:mod:`.views`); a click from any other view
   -- another channel's tab, an agent's own block_kit view, a forged payload -- is
   refused.
3. **The person may stop here**, by exactly the rule the channel's Stop applies
   (``session_events.handle_stopped`` then ``routing.stop_from_channel``, which the
   context bar's Stop goes through too; :func:`.actions._may_stop`: the bot's user
   check, an allowed user, and the channel's origin still admitting the bot). No
   new rule.
4. **The target is resolved server-side.** The button's value is the row's
   ledger item id, an opaque handle. It is looked up on THIS channel's board, read
   fresh through the board's one scope-checked path (``board.source.read_board``:
   the channel conductor's own ledger, each worker binding back to that conductor
   and item). The worker session stopped is the one that row names; a session key
   in the payload is never read. The conductor's own session is never a target.
5. **The final gate.** That board read awaits, so everything above is decided
   again by :func:`_final_gate` -- synchronous, from in-memory state, with nothing
   between it and the stop -- and the session the cancel will address (the
   worker slot's running turn, ``chat_handlers._cancel_target``) must resolve back to
   that worker's own slot, never the conductor's. That key is passed to the stop.

Then ``stop_slot_turn`` -- the dashboard Stop's own cancel, as ``session_stop``
uses it -- on that worker's slot only, without escalation, so a double click (or
a redelivery) never turns a cooperative stop into a kill and the conductor keeps
going. A stop the session declines (compacting, no active turn) is said as such.
Every decision is SEL-audited like the channel's own Stop
(``slack.code_channel.stop``); every refusal is told to the person privately.

.. _agents.conversations.setView: https://docs.slack.dev/reference/methods/agents.conversations.setView
"""

from __future__ import annotations

import logging
import time
from typing import Any

from kiro_crew.slack.code_channels import actions, surface, views
from kiro_crew.slack.code_channels.binding import code_channels_on, live_config
from kiro_crew.slack.code_channels.board.render import WORKER_STOP_ACTION, _escape

logger = logging.getLogger(__name__)

OPERATION = "slack.code_channel.stop"
#: The final gate's verdict when the per-channel ceiling refuses the channel.
_CHANNEL_REFUSED = "channel not allowed by policy"

NOT_THIS_TAB_TEXT = "That button isn't from this channel's Workers tab."
NOT_ON_BOARD_TEXT = "That worker isn't on this channel's board any more."
FAILED_TEXT = "That Stop could not be completed. Nothing was stopped by it; try again."
_HEX = frozenset("0123456789abcdef")


def _is_item_id(value: str) -> bool:
    """A ledger item id (``it_`` and 8 to 32 lower-case hex digits), checked
    character by character (nothing trailing, not even a newline): anything else
    is not one of ours."""
    digits = value[3:]
    return value[:3] == "it_" and 8 <= len(digits) <= 32 and all(c in _HEX for c in digits)


#: A second Stop for the same worker TURN this soon is answered without stopping
#: again; a Stop aimed at its next (queued) turn is a new stop.
_REPEAT_SECS = 5.0
#: ``(channel, item id) -> (monotonic time, stopped turn generation, the slot)``:
#: a repeat is the same turn of the SAME slot object (a resumed worker's new
#: slot counts its turns from 1 again).
_recent: dict[tuple[str, str], tuple[float, int, Any]] = {}
_MAX_TRACKED = 4096
#: This button's scope in the channel buttons' shared de-duplication cache.
_DEDUPE_SCOPE = "workers-tab-stop"
_id = actions._id


def parse(payload: dict[str, Any]) -> tuple[actions.Click, str, str]:
    """``(click, container view id, button value)`` from a ``block_actions`` payload."""
    raw_container = payload.get("container")
    container: dict[str, Any] = raw_container if isinstance(raw_container, dict) else {}
    actions._log_shape(container, "workers tab container")
    action = (payload.get("actions") or [{}])[0]
    action = action if isinstance(action, dict) else {}
    channel = (
        _id(payload.get("channel"))
        or _id(container.get("channel_id"))
        or _id(container.get("channel"))
    )
    raw_user = payload.get("user")
    user: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
    team = _id(payload.get("team")) or _id(user.get("team_id"))
    # The container's own view id, nothing else: a payload without one is not a
    # click on a view of ours.
    view_id = _id(container.get("view_id"))
    dedupe = _id(action.get("action_ts")) or _id(payload.get("trigger_id"))
    click = actions.Click(
        channel=channel, user=_id(user), key="worker-stop", team=team, dedupe=dedupe
    )
    return click, view_id, _id(action.get("value"))


async def handle_stop_click(orch: Any, payload: dict[str, Any]) -> bool:
    """Answer one Workers-tab Stop click; False when code channels are off (not ours).

    Never raises: an error is audited against the presser and told to them.
    """
    if not code_channels_on(live_config(orch)):
        return False
    # Filled by _handle once the click is admitted, so even the error reply below
    # is asked the admitted channel's activation and the board's scope.
    admitted: dict[str, Any] = {}
    try:
        await _handle(orch, payload, admitted)
    except Exception:
        logger.exception("code channel workers-tab stop failed")
        click, _view, value = parse(payload)
        surface.audit(
            click.user,
            OPERATION,
            "error",
            f"channel={click.channel} action=worker-stop item={value[:40] or '-'}",
            "internal error",
        )
        await _responder(click, admitted)(FAILED_TEXT)
    return True


async def _handle(
    orch: Any, payload: dict[str, Any], admitted: dict[str, Any] | None = None
) -> str:
    click, view_id, value = parse(payload)
    resources = f"channel={click.channel} action=worker-stop item={value[:40] or '-'}"
    if not actions._first_delivery(click, _DEDUPE_SCOPE):
        return "duplicate"
    admitted = {} if admitted is None else admitted
    respond = _responder(click, admitted)

    async def deny(why: str, text: str, outcome: str = "denied") -> str:
        surface.audit(click.user, OPERATION, outcome, resources, why)
        await respond(text)
        return "denied"

    # Resolved once, before any await: the gateway's one config object, which a
    # reload updates in place, so the final gate re-reads it live without
    # resolving (or loading) it on the way to the stop.
    cfg = live_config(orch)
    binding = await actions.admit(click, respond, resources, operation=OPERATION)
    if binding is None:
        return "denied"
    admitted["binding"] = binding  # every reply from here is gated on its channel
    # Asked first only to answer a refused person early; the final gate below asks
    # every one of these again with nothing in between it and the stop. The
    # surface store is loaded OFF the loop here, so both checks read memory only.
    from kiro_crew.slack.code_channels.surface_store import get_async

    await get_async(click.channel)
    if _workers_view(click.channel) != view_id or not view_id:
        return await deny("not this channel's Workers tab", NOT_THIS_TAB_TEXT)
    if not actions._may_stop(orch, binding, click.user):
        return await deny("unauthorized sender", actions.NOT_AUTHORIZED_TEXT)
    if not _is_item_id(value):
        return await deny("not a work item", NOT_ON_BOARD_TEXT)
    from kiro_crew.slack.code_channels.board import source

    state = surface.dashboard_state()
    if state is None:
        return await deny("no dashboard", NOT_ON_BOARD_TEXT)
    snapshot = await source.read_board(state, binding)
    row = next((r for r in (snapshot.rows if snapshot else ()) if r.item_id == value), None)
    worker = str(getattr(row, "session_key", "") or "")
    if row is None or not worker:
        return await deny("not a worker on this board", NOT_ON_BOARD_TEXT)
    title = _escape(str(getattr(row, "title", "") or "that worker"))
    mark = (click.channel, value)
    from kiro_crew.messaging.identity import channel_inbound_permitted
    from kiro_crew.slack.channel_policy import channel_refusal

    channel = click.channel
    # The ``channels`` policy walks the profile store off the loop, so it is
    # asked again here, after the board read and as the last await before the
    # stop, paired with the per-channel ceiling (allowed_channel_ids) as every
    # inbound gate is; the final gate re-asks the in-memory gates of
    # ``actions.admit``, that ceiling included.
    if not (
        await channel_inbound_permitted("slack")
        and not channel_refusal(channel, operation=OPERATION, caller=click.user)
    ):
        # No reply goes out either: the responder asks the same ceiling.
        return await deny("channels governance policy", actions.NOT_AUTHORIZED_TEXT)
    # ── The final gate: SYNCHRONOUS, and nothing may suspend between it and the
    # stop (the rule session_control.stop_target follows). The board read above
    # awaited, so the binding, the Workers view, the presser's right to stop and
    # the target are all decided again here, from in-memory state.
    verdict = _final_gate(orch, state, binding, click, view_id, worker, cfg=cfg)
    if isinstance(verdict, str):
        if verdict == "idle":
            # Its turn has ended, but agents it started may still run: they are
            # swept as the channel's Stop sweeps an idle session's.
            from kiro_crew import crew_pause
            from kiro_crew.slack.code_channels import stop_helpers
            from kiro_crew.undelivered_call_watch import person_stops_idle

            idle = source.find_slot(state, worker)
            swept: int | None = 0
            if idle is not None:
                kept = person_stops_idle(idle)
                async with crew_pause.saving_stops([idle]):
                    crew_pause.note_idle_stop(idle)
                    swept = await stop_helpers._cancel_subagents(state, idle)
                if kept is not None:
                    await kept.wait()
            shown = "error" if swept is None else swept
            surface.audit(
                click.user, OPERATION, "allowed", f"{resources} result=idle subagents={shown}"
            )
            if swept is None:
                await respond(
                    f"*{title}* isn't running. Some of the agents it started could not be stopped."
                )
            elif swept:
                await respond(f"*{title}* isn't running. Stopped {_agents(swept)} it started.")
            else:
                await respond(f"*{title}* isn't running.")
            return "idle"
        if verdict in {"unauthorized sender", _CHANNEL_REFUSED}:
            text = actions.NOT_AUTHORIZED_TEXT
        elif verdict == "not this channel's Workers tab":
            text = NOT_THIS_TAB_TEXT
        else:
            text = NOT_ON_BOARD_TEXT
        return await deny(verdict, text)
    slot, cancel_key, generation = verdict
    now = time.monotonic()
    seen = _recent.get(mark)
    if (
        seen is not None
        and seen[2] is slot
        and seen[1] == generation
        and now - seen[0] < _REPEAT_SECS
    ):
        # The same turn, pressed again: answered, never re-sent.
        surface.audit(click.user, OPERATION, "allowed", f"{resources} result=repeat")
        await respond(f"Already stopping *{title}*.")
        return "repeat"
    # Expired marks go first: each holds its slot, and is only of use for
    # _REPEAT_SECS, so a closed worker's slot is not kept alive by its last Stop.
    for old in [k for k, v in _recent.items() if now - v[0] >= _REPEAT_SECS]:
        _recent.pop(old, None)
    if len(_recent) > _MAX_TRACKED:
        _recent.clear()
    entry = (now, generation, slot)
    _recent[mark] = entry
    try:
        result = await stop_one_worker(state, slot, cancel_key)
    except BaseException:
        # Nothing was stopped by this press: a retry is a fresh stop.
        if _recent.get(mark) is entry:
            _recent.pop(mark, None)
        raise
    info = str(result.get("info") or "stopping")
    swept = result.get("subagents")
    surface.audit(
        click.user,
        OPERATION,
        "allowed",
        f"{resources} slot={slot.key} result={info} subagents={'error' if swept is None else swept}",
    )
    # The stop awaited: the title is the ledger's, so it is said only while the
    # channel is still in the board's scope; otherwise the worker goes unnamed and
    # no "Stopped by" line is noted for a board the channel may not see.
    in_scope = not surface.write_refusal_now(
        click.channel,
        binding,
        activation=True,
        scope=lambda: source.scope_admits(state, binding),
    )
    if not in_scope:
        title = "that worker"
        # Refused: nothing of this press is kept (its reply is not sent either);
        # a press while the channel is refused is turned away by the final gate.
        if _recent.get(mark) is entry:
            _recent.pop(mark, None)
    if result.get("compacting"):
        _recent.pop(mark, None)
        await respond(f"*{title}* is compacting its context and can't stop yet. Try again shortly.")
        return "stop:compacting"
    if result.get("already_stopping"):
        # The stop in flight belongs to whoever pressed it first: this press
        # credits nobody.
        await respond(f"Already stopping *{title}*.")
        return "stop:already"
    if info in {"no active turn", "not running"}:
        _recent.pop(mark, None)
        if swept:
            await respond(f"*{title}* isn't running. Stopped {_agents(swept)} it started.")
            return "stop:idle"
        await respond(f"*{title}* isn't running.")
        return "stop:idle"
    from kiro_crew.slack.code_channels import board
    from kiro_crew.slack.code_channels.board import stops

    # The board and the Workers tab say who stopped it, from the next refresh
    # until the worker's next turn starts. Noted for the generation the final
    # gate read, so a queued turn that already started is never marked.
    if in_scope:
        stops.note(slot, click.user, generation=generation)
        board.note_session_turn(str(slot.key))
    started = f" and the {_agents(swept)} it started" if swept else ""
    unswept = " Some of the agents it started could not be stopped." if swept is None else ""
    await respond(f"Stopping *{title}*{started}. The conductor keeps going.{unswept}")
    return f"stop:{info}"


def _agents(n: int) -> str:
    return "1 agent" if n == 1 else f"{n} agents"


async def stop_one_worker(state: Any, slot: Any, cancel_key: str) -> dict[str, Any]:
    """Stop *slot*'s running turn, pinned to *cancel_key*, and the sub-agents it
    started; returns the stop's answer plus ``subagents`` (how many were stopped,
    ``None`` when the sweep failed).

    Through the channel Stop's own path for one helper
    (:func:`..stop_helpers.stop_one_helper`), so a helper stopped from the Workers
    tab ends as the channel's Stop leaves it. The turn's stop starts first, with no
    await after the caller's synchronous final gate, so it stops the turn that gate
    admitted; never escalated, so a second click is answered rather than turned
    into a kill. It authorizes nothing and records nothing: the caller has already
    decided that this slot may be stopped and that *cancel_key* is its running
    turn, and keeps its own audit, repeat mark and "Stopped by" note. It holds
    nothing either: a queued wake can start the helper again.

    shortcut: ``cancel_for_parent`` takes the session's sub-agents, not one turn's,
    so a queued turn starting while the sweep is still selecting can lose one it
    started, as with the channel's Stop; fence it by turn once the sub-agent
    manager can cancel one turn's children.
    """
    from kiro_crew.slack.code_channels import stop_helpers

    tally, answer = await stop_helpers.stop_one_helper(
        state, slot, escalate=False, cancel_key=cancel_key
    )
    if not answer and str(slot.key) in tally.refused:
        raise RuntimeError("the stop raised")  # logged by stop_helpers; told as a failure
    result = dict(answer)
    result["subagents"] = None if tally.unswept else tally.subagents
    return result


def _responder(click: actions.Click, admitted: dict[str, Any]) -> Any:
    """The private reply to the presser, asked the package's write gate right
    before it is sent: before admission the channel's own gate (policy, archive,
    Stop); once the binding is admitted also its activation (Off or Review) and
    the board's scope, since replies can name a worker from the ledger. A
    refused reply is simply not sent."""

    async def _respond(text: str) -> None:
        slack = surface.slack()
        if slack is None or not (click.channel and click.user):
            return
        binding = admitted.get("binding")
        if binding is None:
            refused = await surface.write_refusal(click.channel)
        else:
            from kiro_crew.slack.code_channels.board import source

            refused = await surface.write_refusal(
                click.channel,
                binding,
                activation=True,
                scope=lambda: source.scope_admits(surface.dashboard_state(), binding),
            )
        # After the gate's one await, synchronously: a channel the per-channel
        # ceiling refuses gets no reply (dropped, as every inbound gate drops).
        if refused or not _channel_still_admitted(click.channel):
            return
        try:
            await slack.post_ephemeral(click.channel, click.user, text)
        except Exception:
            logger.debug("code channel workers-tab reply failed", exc_info=True)

    return _respond


def _workers_view(channel: str) -> str:
    """The Workers tab's view id recorded for *channel*, from the LOADED snapshot.

    Never loads or locks (``SurfaceStore.loaded_get``): it runs on the event
    loop, inside the final gate. :func:`_handle` loads the store off the loop
    first (``get_async``); an unloaded store answers ``""``, which refuses.
    """
    from kiro_crew.slack.code_channels.surface_store import store as surface_store

    ours = views.recorded(surface_store().loaded_get(channel), views.WORKERS_KEY)
    return str(ours.get("view_id") or "") if ours else ""


def _final_gate(
    orch: Any,
    state: Any,
    admitted: Any,
    click: actions.Click,
    view_id: str,
    worker: str,
    *,
    cfg: Any,
) -> tuple[Any, str, int] | str:
    """``(worker slot, cancel key, stopped turn generation)`` the stop may land on,
    or why it may not.

    Synchronous and disk-free, so it sits directly before the stop: the channel's
    binding is still the one admitted (same session and anchor, not archived),
    the click's view is still its recorded Workers tab, the presser still passes
    the channel Stop's rule, and the session the cancel will address -- the
    worker slot's running turn, as ``stop_slot_turn`` would resolve it -- belongs
    to that worker's own slot and is not the conductor.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.chat_handlers import _cancel_target
    from kiro_crew.slack.code_channels.board import source
    from kiro_crew.slack.code_channels.store import StoreUnavailable, store

    channel = admitted.channel_id
    # ``actions.admit``'s in-memory gates, asked again: code channels still on
    # (the caller's resolved config) and the click's workspace still admitted
    # (the INSTALLED context only, so nothing is composed or loaded here; no
    # context refuses). The ``channels`` policy, which reads disk, is the
    # caller's last await.
    if not code_channels_on(cfg) or not _workspace_still_admitted(click.team):
        return "unauthorized sender"
    if not _channel_still_admitted(channel):
        return _CHANNEL_REFUSED
    loaded = store().loaded_bindings()
    current = next((b for b in loaded or () if b.channel_id == channel), None)
    if (
        current is None
        or current.archived_at
        or channel in surface._archived_here
        or (current.session_key, current.anchor_ts) != (admitted.session_key, admitted.anchor_ts)
    ):
        return "the channel's binding changed"
    if not view_id or _workers_view(channel) != view_id:
        return "not this channel's Workers tab"
    if not actions._may_stop(orch, current, click.user, cfg=cfg):
        return "unauthorized sender"
    if not source.scope_admits(state, current):
        # The board read admitted the channel; it may have turned shared (or its
        # slot been relinked) since. Its worker is not one this channel may see.
        return "not a worker on this board"
    conductor = session_ledger.ledger_key(current.session_key)
    slot = source.find_slot(state, worker)
    if slot is None or session_ledger.ledger_key(str(slot.key)) == conductor:
        return "not a worker on this board"
    try:
        born_of = store().worker_conductor(str(slot.key).removeprefix("dashboard_"))
    except StoreUnavailable:
        return "not a worker on this board"  # its lineage cannot be read: fail closed
    if born_of and session_ledger.ledger_key(born_of) != conductor:
        return "not a worker on this board"
    # The session whose sub-agents the sweep cancels, running or idle
    # (``effective_session_key``, which follows ``linked_session_key``), must be
    # that worker's own: a slot linked onto another session sweeps nothing.
    from kiro_crew.dashboard.chat_utils import effective_session_key

    swept = session_ledger.ledger_key(effective_session_key(slot))
    if swept != session_ledger.ledger_key(str(slot.key)) or swept == conductor:
        return "the cancel target is not that worker"
    if not getattr(slot, "running", False):
        return "idle"
    cancel_key = _cancel_target(slot)
    owner = surface.caller_slot_key(state, cancel_key)
    if not cancel_key or owner != slot.key or session_ledger.ledger_key(owner) == conductor:
        return "the cancel target is not that worker"
    from kiro_crew.slack.code_channels.board.stops import generation_of

    # The turn this stop is aimed at, read here, before the stop awaits: a queued
    # turn that starts meanwhile is a new generation nobody stopped.
    return slot, cancel_key, generation_of(slot)


def _workspace_still_admitted(team_id: str) -> bool:
    """``surface.workspace_admitted``'s gate, read from the installed context only.

    ``actions.admit`` already passed it through ``current_context()``, so a
    context is installed (or memoized) by now; one that is not refuses.
    """
    from kiro_crew.platform.context import installed_context

    ctx = installed_context()
    if ctx is None or not team_id:
        return False
    try:
        return bool(ctx.slack_gate.check_message_origin(team_id))
    except Exception:
        logger.debug("workspace origin re-check failed", exc_info=True)
        return False


def _channel_still_admitted(channel: str) -> bool:
    """The per-channel ceiling (``allowed_channel_ids``), asked again in the final gate.

    Synchronous: ``channel_refusal`` reads the ceiling of the context the click's
    entry gate already installed, and with none installed this refuses rather than
    compose one on the way to a stop. Not audited (the entry gate wrote the row
    for this decision); a ceiling that cannot be read refuses.
    """
    from kiro_crew.platform.context import installed_context
    from kiro_crew.slack.channel_policy import channel_refusal

    if installed_context() is None:
        return False
    try:
        return not channel_refusal(channel, operation=OPERATION, audit=False)
    except Exception:
        logger.debug("code channel %s: channel policy re-check failed", channel, exc_info=True)
        return False


def is_stop_action(action_id: str) -> bool:
    return action_id == WORKER_STOP_ACTION


def reset_for_tests() -> None:
    actions._seen = None
    _recent.clear()
