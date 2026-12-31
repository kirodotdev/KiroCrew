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
same rights and all their reasons fit (:func:`_joins`). Any other pause, and a `schedule` the
conductor sets itself, stays a wake-up of its own: its text says to look back first, so the
second one ends with a line. A person's Stop calls the kept pauses off (:func:`hold`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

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
#: The longest a person's Stop waits for its kept pauses to leave the disk.
_REMOVE_SECS = 1.0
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
    "result. Do each one that is still open now, once, and tell the user the result. If a "
    "`schedule` of yours is still to come, `cancel` it only if it wakes once and asks only for a "
    "step listed above: leave every other one. If no step was open, end this turn with one short "
    "line. If another step still has to wait for its time, call `wait` for the rest of that time: "
    "nothing else brings it back."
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
    """Take the called off pauses *ids* off the disk, in a task of its own."""

    async def remove() -> None:
        try:
            await wakes.remove_called_off(ids)
        except Exception:  # noqa: BLE001 - called off all the same until a restart
            logger.warning("kept pause: not removed for %s", tab, exc_info=True)

    if not ids:
        return None
    logger.info("kept pause: %d of %s called off", len(ids), tab)
    return _spawn(remove())


def hold(state: Any, slot: Any) -> list[str]:
    """A person asks to stop *slot*'s chat: none of its kept pauses starts a turn from here on,
    with no await. Their ids, for :func:`drop` once the Stop took and :func:`undo` when it did
    not."""
    from kiro_crew.scheduling.chat_wakes import conversation_of

    wakes = getattr(state, "_wakes", None)
    if wakes is None:
        return []
    chat = conversation_of(slot)
    ids: list[str] = wakes.call_off(chat) if chat is not None else []
    return ids


def undo(state: Any, held: list[str]) -> None:
    if held:
        state._wakes.call_back(held)


def drop(state: Any, slot: Any, held: list[str]) -> asyncio.Task[Any] | None:
    return _remove(state._wakes, held, slot.key) if held else None


async def dropped(state: Any, slot: Any, held: list[str]) -> None:
    """:func:`drop`, and wait for the disk, so that a restart right after the Stop does not
    bring the pauses back. Not for long: the person waits for the Stop."""
    task = drop(state, slot, held)
    if task is not None and not (await asyncio.wait({task}, timeout=_REMOVE_SECS))[0]:
        logger.warning("kept pause: still on the disk after the stop of %s", slot.key)


def is_conductor(state: Any, session_key: str, provider: Any) -> bool:
    """Whether the chat of *session_key* runs a conductor. Only a Kiro Agent session records
    the agent it runs on the provider (``session_agent``); on any other harness the session's
    own record names it."""
    from kiro_crew.agent_sdk.background_tasks import CHAT_CONDUCTOR, chat_kind
    from kiro_crew.agent_sdk.spec_hooks import session_agent

    agent = session_agent(provider, "") or state.sessions.get_agent(session_key)
    return bool(chat_kind(session_key, agent) == CHAT_CONDUCTOR)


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
    if not is_conductor(state, request.headers.get("X-Session-Key", "").strip(), provider):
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
    for _ in range(_CALL_LOOKS):
        if slot.task is not turn:
            return None
        call = take_only_open_call(provider, "wait", seconds=seconds)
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
    from kiro_crew.scheduling.chat_wakes import PAUSE_PREFIX

    # Read before anything is awaited, as the ``schedule`` tool's route does: the turn that
    # waited and its rights.
    session_key = request.headers.get("X-Session-Key", "").strip()
    if _calling_slot(state, session_key) is not slot or crew_pause.stopping(slot):
        return False  # The turn a person's Stop is ending still pings until it is over.
    turn, stops, follows = slot.task, slot._stop_generation, wake_rights.setter_follows(slot)
    now = time.time()
    due = now + max(0, min(1800, int(body.get("remaining") or 0)))

    def same_turn() -> bool:
        return slot.task is turn and slot._stop_generation == stops

    call = await _own_call(request, slot, provider, body)
    chat = await _conversation(state, slot, "schedule") if call is not None else None
    if call is None or chat is None or not same_turn():
        return False
    pid = call.get("until_pid")
    if pid is not None and str(pid) not in ("0", "1"):
        return False  # It also ends with that process, which no wake-up watches.
    reasons = {" ".join(str(call.get("reason") or "a set time").split())[:_REASON_MAX]: None}
    joined = []
    for job in wakes.kept_pauses(chat):
        both = {**reasons, **dict.fromkeys(_reasons(job))}
        if (
            _joins(job, now, due)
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
        lends=lambda: same_turn() and wake_rights.setter_follows(slot) == follows,
        name_prefix=PAUSE_PREFIX,
    )
    if slot._stop_generation != stops or crew_pause.stopping(slot):
        # A person's Stop came while it was stored, and did not find it.
        drop(state, slot, wakes.call_off(chat, [made["id"]]))
        return False
    wakes.call_off(chat, joined)
    _remove(wakes, joined, chat.tab)
    logger.info("kept pause: %s of %s", made["id"], slot.key)
    return True
