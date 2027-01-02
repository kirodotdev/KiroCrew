"""The rest of a conductor's `wait` that a queued message ended early.

A sleeping turn cannot read a queued message, so the message ends the sleep, and the step
the conductor had put off is then in nobody's hands: the turn that waited is over, and the
one the message starts answers the message. The gateway keeps the rest of the pause as a
one-shot wake-up of the same chat (:class:`kiro_crew.scheduling.chat_wakes.ChatWakes`), as
the ``schedule`` tool sets one: due when the sleep would have ended, once, after the
running turn, over a restart, and with no more rights than the turn that waited
(``channel_host.wake_rights``). With no wake-ups on this gateway nothing is kept, and the
tool's text sends the conductor back to `wait`.

One pause has one wake-up, however often it is interrupted: a later `wait` that would end at
about the same time and is interrupted too takes the kept pause into its own, when both have the
same creators and rights and all their reasons fit (:func:`_joins`). Any other pause, and a `schedule` the
conductor sets itself, stays a wake-up of its own: its text says to look back first, so the
second one ends with a line. A person's Stop calls the kept pauses off (:func:`hold`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.cron_creator_agents import creating_agents

if TYPE_CHECKING:
    from aiohttp import web

logger = logging.getLogger(__name__)

#: Most of one wait's own reason that the wake-up repeats, and most reasons in one.
_REASON_MAX = 500
_REASONS_MAX = 8
#: The tool's ping gives up after 5 s, and a sleep whose ending it missed sleeps on.
_KEEP_SECS = 3.5
#: A kept pause that ends this much before to this much after an interrupted `wait` would is one
#: pause with it: the model rounds, and it took a moment to answer the message.
_SAME_BEFORE_SECS = 60
_SAME_AFTER_SECS = 15
#: The longest a person's Stop waits until it is on the disk that it called the kept pauses off.
_SAVE_SECS = 1.0
#: How often, and how long apart, the sleep's own call is looked for: its frame may be read a
#: moment after its first ping is here.
_CALL_LOOKS = 20
_CALL_LOOK_SECS = 0.05
#: The reasons come first: a closed chat's bell note shows only how the text begins.
_HEAD = "You waited for this. The gateway kept the time, and all of it has passed:"
_TAIL = (
    "A message had ended that `wait` early. First look back at what came after it, then take each "
    "step listed above by itself. One that was done since, even too early or with a result you "
    "doubt, or that the user called off, is settled: do not do it again and do not repeat its "
    "result. Do each one that is still open now, once, and tell the user the result. A `schedule` "
    "of yours that wakes once, asks only for a step listed above and is due within about a minute "
    "of the time this wake-up was due stands for this same pause: `cancel` it. Leave every other "
    "one, also one that asks for such a step at another time. If no step was open, end this turn with one short line. If "
    "another step still has to wait for its time, call `wait` for the rest of that time: nothing "
    "else brings it back."
)
_tasks: set[asyncio.Task[Any]] = set()


def _text(reasons: list[str]) -> str:
    return "\n".join([_HEAD, *(f"- {reason}" for reason in reasons), "", _TAIL])


def _reasons(job: Any) -> list[str]:
    """What the kept pause *job* waits for: the lines :func:`_text` wrote."""
    return [line[2:] for line in job.message.splitlines() if line.startswith("- ")]


def _spawn(work: Any) -> asyncio.Task[Any]:
    task = asyncio.ensure_future(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def _remove(wakes: Any, ids: list[str], tab: str) -> asyncio.Task[Any] | None:
    """Take the pauses *ids* off the schedules' store, in a task of its own."""

    async def remove() -> None:
        try:
            await wakes.remove_pauses(ids)
        except Exception:  # noqa: BLE001 - its own time ends it: called off, or a second look back
            logger.warning("kept pause: not removed for %s", tab, exc_info=True)

    return _spawn(remove()) if ids else None


def hold(state: Any, slot: Any) -> str | None:
    """A person asks to stop *slot*'s chat: none of its kept pauses starts a turn from here on,
    with no await. What :func:`drop` takes once the Stop took and :func:`undo` when it did not."""
    from kiro_crew.scheduling.chat_wakes import conversation_of

    wakes = getattr(state, "_wakes", None)
    if wakes is None:
        return None
    chat = conversation_of(slot)
    if chat is None:
        return None
    wakes.stops.hold(chat.inbox)
    return chat.inbox


def undo(state: Any, held: str | None) -> None:
    from kiro_crew.scheduling.chat_wakes import conversation_in

    if held is None:
        return
    state._wakes.stops.release(held, took=False)
    chat = conversation_in(held)
    news = state._wakes.news_for(chat) if chat is not None else None
    if news is not None:
        news.set()  # One that came due meanwhile waits in the inbox.


def drop(state: Any, slot: Any, held: str | None) -> asyncio.Task[Any] | None:
    """The Stop took: what the chat put off until now never runs, over a restart too."""
    from kiro_crew.scheduling.chat_wakes import conversation_in

    if held is None:
        return None
    wakes = state._wakes
    chat = conversation_in(held)
    ids = [job.id for job in wakes.kept_pauses(chat, off=True)] if chat is not None else []
    if ids:
        wakes.stops.expect(held)  # Also when the file that says so could not be read.
    if not wakes.stops.release(held, took=True):
        return None  # The chat never had one.
    logger.info("kept pause: those of %s called off", slot.key)

    async def save() -> None:
        try:
            await wakes.save_stops()
        except OSError as exc:
            logger.warning("kept pause: the stop of %s is not saved (%s)", slot.key, exc.strerror)
        # Not needed for the Stop to hold, and that store can be busy: nobody waits for it.
        _remove(wakes, ids, slot.key)

    return _spawn(save())


async def dropped(state: Any, slot: Any, held: str | None) -> None:
    """:func:`drop`, and wait for the disk, so that a restart right after the Stop does not
    bring the pauses back. Not for long: the person waits for the Stop."""
    task = drop(state, slot, held)
    if task is not None and not (await asyncio.wait({task}, timeout=_SAVE_SECS))[0]:
        logger.warning("kept pause: the stop of %s is still being saved", slot.key)


def is_conductor(session_key: str, slot: Any) -> bool:
    """Whether *slot*'s chat, asked for by *session_key*, runs Conductor mode."""
    from kiro_crew import crew_mode
    from kiro_crew.agent_sdk.background_tasks import CHAT_CONDUCTOR, CHAT_PLAIN, chat_kind

    agent = getattr(slot, "agent", "")
    # A chat whose conductor the settings do not name reads as plain there; its stamp says it.
    return chat_kind(session_key, agent) in (
        CHAT_CONDUCTOR,
        CHAT_PLAIN,
    ) and crew_mode.runs_crew_mode(
        agent,
        getattr(slot, "agent_kind", ""),
        getattr(slot, "mode", ""),
        getattr(slot, crew_mode.STAMP_FIELD, ""),
    )


async def after_ping(
    request: web.Request,
    state: Any,
    slot: Any,
    provider: Any,
    body: dict[str, Any],
    reply: dict[str, Any],
) -> None:
    """After one ping of a `wait` on *slot*: keep the rest of a conductor's sleep that ends
    for a queued message, and say so (``reply["end_wait_kept"]``)."""
    wakes = getattr(state, "_wakes", None)
    if wakes is None or reply.get("end_wait_reason") != "queued":
        return
    if not is_conductor(request.headers.get("X-Session-Key", "").strip(), slot):
        return

    async def run() -> bool:
        try:
            return await _keep(request, state, wakes, slot, provider, body)
        except Exception:  # noqa: BLE001 - the sleep ends as it did, and the tool says so
            logger.warning("kept pause: failed for %s", slot.key, exc_info=True)
            return False

    task = _spawn(run())
    # Not cancelled when it takes longer: a pause stored late still comes, and the wait the
    # tool's text then asks for takes it over.
    await asyncio.wait({task}, timeout=_KEEP_SECS)
    if task.done() and not task.cancelled() and task.result():
        reply["end_wait_kept"] = True


async def _own_call(
    request: web.Request, slot: Any, provider: Any, body: dict[str, Any]
) -> dict[str, Any] | None:
    """The arguments of the running turn's own `wait` this ping comes from, or None: a
    sub-agent's `wait` can come with its parent's session key, and a late ping of the turn
    before this one comes with the same."""
    from kiro_crew.agent_sdk.open_calls import take_only_open_call
    from kiro_crew.member_memory_auth import session_key_is_attested

    turn, call, seconds = slot.task, None, body.get("seconds")
    request_id = body.get("tool_call_id")
    request_id = request_id if isinstance(request_id, str) else ""
    for _ in range(_CALL_LOOKS):
        if slot.task is not turn:
            return None
        call = take_only_open_call(provider, "wait", request_id=request_id, seconds=seconds)
        if call is not None:
            break
        await asyncio.sleep(_CALL_LOOK_SECS)
    if call is None:
        logger.info("kept pause: no open call of the running turn is this wait's")
        return None
    session_key = request.headers.get("X-Session-Key", "").strip()
    attested = request.get("internal_auth") is True and await asyncio.to_thread(
        session_key_is_attested, request, session_key
    )
    return call if attested else None


def _joins(job: Any, now: float, ends: float) -> bool:
    """Whether the kept pause *job* and a `wait` that would end at *ends* are one pause. One
    that is due already waits for the running turn and comes right after it."""
    at = float(job.schedule.at_ts or 0)
    return at > now and ends - _SAME_BEFORE_SECS <= at <= ends + _SAME_AFTER_SECS


async def _keep(
    request: web.Request, state: Any, wakes: Any, slot: Any, provider: Any, body: dict[str, Any]
) -> bool:
    """Whether the rest of this sleep is kept now."""
    from kiro_crew import crew_pause
    from kiro_crew.channel_host import wake_rights
    from kiro_crew.dashboard.handlers.automation import _calling_slot, _conversation
    from kiro_crew.scheduling.chat_wakes import conversation_of

    # Read before anything is awaited, as the ``schedule`` tool's route does: the turn that
    # waited and its rights.
    session_key = request.headers.get("X-Session-Key", "").strip()
    if _calling_slot(state, session_key) is not slot or crew_pause.stopping(slot):
        return False  # The turn a person's Stop is ending still pings until it is over.
    turn, follows = slot.task, wake_rights.setter_follows(slot)
    now, began = time.time(), wakes.stops.now()
    own = conversation_of(slot)
    if own is not None:
        wakes.stops.expect(own.inbox)  # Before anything is awaited: a Stop from here on counts.
    due = now + max(0, min(1800, int(body.get("remaining") or 0)))

    call = await _own_call(request, slot, provider, body)
    chat = await _conversation(state, slot, "schedule") if call is not None else None
    if call is None or chat is None or slot.task is not turn:
        return False
    pid = call.get("until_pid")
    if pid is not None and str(pid) not in ("0", "1"):
        return False  # It also ends with that process, which no wake-up watches.
    reasons = {" ".join(str(call.get("reason") or "a set time").split())[:_REASON_MAX]: None}
    agents = creating_agents(state, session_key)
    joined = []
    for job in wakes.kept_pauses(chat):
        both = {**reasons, **dict.fromkeys(_reasons(job))}
        if (
            _joins(job, now, due)
            and set(job.creator_agents) == set(agents)
            and len(both) <= _REASONS_MAX
            and await wakes.rights_of(chat, job) == follows
        ):
            reasons = both
            joined.append(job.id)
    made = await wakes.schedule(
        chat,
        _text(list(reasons)),
        {"at_ts": due},
        follows=follows,
        lends=lambda: slot.task is turn and wake_rights.setter_follows(slot) == follows,
        pause_began=began,
        agents_of=lambda _: agents,
    )
    if wakes.stops.state(chat.inbox, began, made["id"]) == "off":
        # A person's Stop took while it was stored. Pause all is none: Resume all brings it.
        _remove(wakes, [made["id"]], chat.tab)
        return False
    if joined:
        # At once and on the disk: the store can be busy, one can come due, or Kiro Crew restart.
        wakes.stops.supersede(chat.inbox, joined)
        try:
            await wakes.save_stops()
        except OSError as exc:
            logger.warning("kept pause: replaced ones not saved (%s)", exc.strerror)
        _remove(wakes, joined, chat.tab)
    logger.info("kept pause: %s of %s", made["id"], slot.key)
    return True
