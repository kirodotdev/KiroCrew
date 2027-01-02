"""One run of a Crew API schedule: a ``POST /v1/responses`` turn that no request waits on.

A schedule (``crew_api_schedules``) is a job in the gateway's cron store whose
``created_by`` is :func:`owner_tag` of its caller. The cron service fires it like any
job, and the gateway's cron callback hands it to :func:`fire` (``cron_fire``), after
the fire-time governance gate and the paused-Bot skip every job passes. No second
scheduler: the cron store keeps when it runs, its pause, its history and its timeout.

What a run is:

* **Judged again.** The caller is the one the schedule was made for, read from
  ``created_by``. For an app its grant must still work, hold ``schedules:manage`` and
  ``schedules.manage``, and the model must still be a Bot the grant may run a turn with
  (``LocalAuthorization.bots_a_turn_may_run``). A paused grant skips the run, as a
  paused Bot's job does: no failure is counted and the last run stands. Any other
  refusal fails the run as a policy denial, which the auto-pause count does not see.
  The owner's model must still be one ``GET /v1/models`` lists.
* **A Crew API turn.** It runs as ``POST /v1/responses`` runs a turn for the same
  caller (``crew_api_responses._run``): a session of its own, a grant's session for an
  app (every tool call waits for the owner, the Bot's memory as the grant's setting
  says), the reply read by ``_answer``, the ``Response`` kept under its caller, and the
  turn listed in its conversation: the schedule's own, or a new one for each run. While
  it runs it is in ``ResponseStore.live``, so ``POST /v1/responses/{id}/cancel`` stops it
  and a pause or revoke of the grant stops it as it stops the grant's other turns.
* **Its id.** ``POST /v1/crew/schedules/{id}/run`` names the ``resp_`` id before the run
  starts (:meth:`ScheduleRuns.expect`), and only that manual run takes it; a scheduled
  run draws its own. Once :func:`fire` takes the id, it is the schedule's
  ``last_run.response`` (``CronJob.crew_api_response``). A run refused before its turn
  starts keeps a ``failed`` ``Response`` under that id, so the id reads why. When a gate
  refuses a manual run, or the run stops or fails before :func:`fire` takes the id,
  ``last_run`` has no ``response``: only the id the ``202`` answered reads the ``failed``
  ``Response``. A run that is stopped (Cancel run, a reap, the cron deadline, a gateway
  stop) keeps its ``failed`` ``Response`` under its id, and ``last_run`` names it.

shortcut: no ``X-Crew-Quota-*`` and no ``skipped_quota``: per-grant quota is not built.
Add the quota check before the turn starts once it is.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, TypeVar

from kiro_crew.chat_names import ClearedName
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.cron_service.model import CREW_API_TAG_PREFIX
from kiro_crew.dashboard import local_authorization
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY, _sync_dashboard_slots
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.crew_api_app_turn import GRANT_SLOT_PREFIX, session_memory_mode
from kiro_crew.dashboard.crew_api_bots import _bot_identities
from kiro_crew.dashboard.crew_api_conversations import (
    OWNER,
    WORKSPACE_FIELD,
    Caller,
    ConversationStore,
    whole,
)
from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn
from kiro_crew.dashboard.crew_api_models import usable_models_off_loop
from kiro_crew.dashboard.crew_api_response_records import (
    MAX_REQUEST_BYTES,
    SCHEDULE_FIELD,
    ResponseStore,
    request_bytes,
)
from kiro_crew.dashboard.crew_api_responses import (
    _GRANT_ROW_MARKS,
    ParsedRequest,
    Refusal,
    _answer,
    _Answering,
    _continued,
    _continued_prompt,
    _input_items,
    _note_turn,
    _record,
    _TurnStream,
    _unkeep,
    parse_request,
)
from kiro_crew.dashboard.crew_api_stream_pool import stream_write
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS, live_slot_cap
from kiro_crew.dashboard.turn_dispatch import spawn_guarded_turn
from kiro_crew.shared_crew import admission_gate
from kiro_crew.shared_crew.admission import OperationKind
from kiro_crew.shared_crew.admission_entry import cron_run_budget
from kiro_crew.shared_crew.turn_gate import admitted_work, initiated_by

if TYPE_CHECKING:
    from kiro_crew.cron import CronService

logger = logging.getLogger(__name__)

#: ``CronJob.created_by`` of a schedule made through the Crew API.
TAG_PREFIX: Final = CREW_API_TAG_PREFIX
OWNER_TAG: Final = TAG_PREFIX + "owner"
SCOPE: Final = "schedules:manage"
ENTITLEMENT: Final = "schedules.manage"
OPERATION: Final = "crew_api.schedules.fire"

#: What a run's summary says when the run was skipped for a paused grant.
GRANT_PAUSED_SKIP: Final = "Skipped: the app's access is paused."
#: Why a manual run's Response failed when a gate refused the run before its turn.
NOT_STARTED: Final = "the run was not started"
#: The refusal code of a run whose grant changed after its judgement: a policy denial.
GRANT_CHANGED: Final = "grant_paused"
#: The refusal code of a run whose grant was paused after its judgement: a skip.
GRANT_PAUSED_LATE: Final = "grant_paused_late"
#: The refusal code of a run whose grant is stopped in memory, not in its record: retried.
GRANT_CHANGING: Final = "grant_changing"
#: A policy that changed while the run waited for admission refused it (fire time).
POLICY_DENIED: Final = "policy_denied"
#: Why a run's Response failed when the cron service ended the run mid-turn.
STOPPED: Final = "the run was stopped before its turn ended"
#: Why a run's Response failed when the run raised an error it did not expect.
RUN_FAILED: Final = "the run failed before its turn ended"
#: How long the removal of an ended grant's schedule waits for its run to end.
REMOVE_WAIT_SECS: Final = 120.0


def owner_tag(grant_id: str | None) -> str:
    """``CronJob.created_by`` of a schedule of *grant_id* (``None``: the owner)."""
    return OWNER_TAG if grant_id is None else TAG_PREFIX + grant_id


def grant_of_tag(tag: str) -> str | None:
    """The grant a schedule's ``created_by`` names; ``None`` for the owner's."""
    return None if tag == OWNER_TAG else tag[len(TAG_PREFIX) :]


def is_schedule_job(job: Any) -> bool:
    """Whether *job* is a schedule of this API: an agent message, never a script or a
    command (the contract opens neither)."""
    tag = getattr(job, "created_by", "")
    return (
        isinstance(tag, str)
        and tag.startswith(TAG_PREFIX)
        and len(tag) > len(TAG_PREFIX)
        and not getattr(job, "script", "")
        and not getattr(job, "command", "")
    )


def new_response_id() -> str:
    """A fresh id for the ``Response`` of one run."""
    return "resp_" + uuid.uuid4().hex


@dataclass
class ScheduleRuns:
    """The gateway's stores for schedule runs, and the ids a manual run was promised."""

    store: ResponseStore
    conversations: ConversationStore
    #: The ``resp_`` id ``POST .../run`` answered, by cron job id, until its run takes it.
    promised: dict[str, str] = field(default_factory=dict)
    #: The ids of the manual runs in flight, from :meth:`expect` until the run ended and
    #: its Response was kept: a retried ``Idempotency-Key`` reads them. Memory only.
    accepted: set[str] = field(default_factory=set)
    #: Held from a grant's count of its schedules to the write of its new one, so two
    #: creates at once cannot both take the last place.
    create_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: The refusal each queued one-shot's last automatic attempt ended on, by cron job
    #: id, whether its Response was kept, the cron claim of the run that was to write the
    #: streak's history row, and that attempt's run generation: the next run ending the
    #: same way writes no row once that claim's row is written, and no Response once one
    #: was kept. Memory only: after a restart the first refusal writes its row again.
    refused: dict[str, tuple[str, bool, Any, int | None]] = field(default_factory=dict)
    #: The cron claim of the run that was to write the history row of each queued
    #: one-shot's paused-grant wait, by cron job id, until the wait ends: a later skip
    #: of the same wait writes no row once that claim's row is written. Memory only:
    #: after a restart the wait stays quiet behind the row the last process wrote.
    paused: dict[str, Any] = field(default_factory=dict)
    _tasks: set[asyncio.Task[Any]] = field(default_factory=set)

    def expect(self, job_id: str, response_id: str | None = None) -> str | None:
        """Keep *response_id*, or an id drawn here, for the next run of *job_id*;
        ``None`` while an earlier promise for *job_id* is not yet taken."""
        if job_id in self.promised:
            return None
        response_id = response_id or new_response_id()
        self.promised[job_id] = response_id
        self.accepted.add(response_id)
        return response_id

    def forget(self, job_id: str, response_id: str) -> None:
        """Drop the promise of *response_id* when no run of *job_id* took it."""
        self.accepted.discard(response_id)
        if self.promised.get(job_id) == response_id:
            del self.promised[job_id]

    def settle(
        self,
        job_id: str,
        response_id: str,
        caller: Caller,
        model: str,
        message: str,
        readable: bool = True,
    ) -> None:
        """A manual run of *job_id* ended. When it never took *response_id* (a gate
        refused it before :func:`fire`), keep a ``failed`` Response under that id, so the
        id the caller was answered reads why nothing ran. Loop only."""
        if self.promised.get(job_id) != response_id:
            self.accepted.discard(response_id)
            return
        del self.promised[job_id]
        task = asyncio.get_running_loop().create_task(
            self._keep_unstarted(response_id, caller, model, message, readable=readable)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(lambda _task: self.accepted.discard(response_id))

    async def _keep_unstarted(
        self,
        response_id: str,
        caller: Caller,
        model: str,
        message: str,
        reason: str = NOT_STARTED,
        *,
        readable: bool = True,
    ) -> None:
        try:
            parsed = parse_request({"model": model, "input": message})
        except Refusal:
            parsed = ParsedRequest(model=model, prompt="")
        answering = _Answering(response_id, int(time.time()), parsed)
        items = await asyncio.to_thread(_input_items, parsed) if parsed.items else []
        await _keep_refused(self, answering, items, caller, reason, readable=readable)


RUNS_ATTR: Final = "_crew_api_schedule_runs"


def runs_of(state: Any) -> ScheduleRuns | None:
    """The :class:`ScheduleRuns` the Crew API routes put on *state*, else ``None``."""
    runs = getattr(state, RUNS_ATTR, None)
    return runs if isinstance(runs, ScheduleRuns) else None


def set_outcome(job: Any, response_id: str, ok: bool) -> None:
    """Set the schedule's ``last_run`` (``crew_api_schedules.served``): this run's
    ``resp_`` id (``""`` when none is kept), now, and whether its turn completed. The
    three are only ever written together, so they always name the same run."""
    job.crew_api_response = response_id
    job.crew_api_run_at = time.time()
    job.crew_api_status = "ok" if ok else "error"


class _Skip(Exception):
    """The run is skipped, as a paused Bot's job is: its grant or its Bot is paused."""


class _Denied(Exception):
    """The run is refused: why, in words the owner reads on the Schedule page."""


class _Ended(_Denied):
    """The grant has ended: its schedule is removed."""


def _judge_grant(grant_id: str, model: str) -> GrantTurn:
    """What *grant_id*'s run with *model* runs under now. Blocks: it reads the grant
    record and the Bot roster. Raises :class:`_Skip` or :class:`_Denied`."""
    store = local_authorization.gateway_local_authorization()
    grant = store.grant(grant_id)
    if grant is None:
        raise _Ended("the app's access has ended")
    if grant.get("status") != local_authorization.ACTIVE:
        raise _Skip
    if SCOPE not in grant.get("scopes", ()) or ENTITLEMENT not in grant.get("entitlements", ()):
        raise _Denied("the app may no longer manage schedules")
    now_is = _bot_identities(KiroCrewConfig.load())
    bots = store.bots_unless_paused(grant_id, now_is)
    if bots is None:
        # Paused since the read above, as the Bots' first read of the record found it.
        raise _Skip
    if model not in bots:
        raise _Denied("the app may no longer run this Bot")
    member_id = now_is.get(model) or ""
    return GrantTurn(grant_id, member_id, store.memory_setting(grant_id))


async def _judge(job: Any) -> GrantTurn | None:
    """The grant turn of *job*'s run, ``None`` for the owner's. Raises :class:`_Skip`
    or :class:`_Denied`."""
    grant_id = grant_of_tag(job.created_by)
    model = job.agent_id
    if grant_id is None:
        if model not in {row["id"] for row in await usable_models_off_loop()}:
            raise _Denied("the model is no longer available")
        return None
    try:
        return await asyncio.to_thread(_judge_grant, grant_id, model)
    except (_Skip, _Denied):  # _Ended is a _Denied
        raise
    except Exception as exc:  # noqa: BLE001 - a record that cannot be read runs nothing
        logger.warning("Crew API schedule %s not judged: %s", job.id, type(exc).__name__)
        raise _Denied("the app's access could not be read") from None


async def may_run(job: Any) -> bool:
    """Whether a run of *job* would pass the judgement each run starts with."""
    try:
        await _judge(job)
    except (_Skip, _Denied):
        return False
    return True


async def _audit(
    job: Any, response_id: str, slot_key: str, grant: GrantTurn | None, error: str = ""
) -> None:
    """The row that says a scheduled turn was let in, or with *error* why it was
    refused. Never the message."""
    from kiro_crew.sel import sel

    resources = f"schedule=sch_{job.id} response={response_id} slot={slot_key} model={job.agent_id}"
    if grant is not None:
        resources += f" grant={grant.grant_id} member={grant.member_id}"

    def write() -> None:
        sel().log_api_access(
            caller=job.created_by,
            operation=OPERATION,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s %s", OPERATION, response_id)


async def _keep_refused(
    runs: ScheduleRuns,
    answering: _Answering,
    items: list[dict[str, Any]],
    caller: Caller,
    reason: str,
    *,
    readable: bool,
) -> bool:
    """Keep a run refused before its turn started as a ``failed`` ``Response``;
    *readable* is whether ``schedules:manage`` alone reads it (:func:`readable_run`)."""
    return await _record(
        runs.store,
        answering.response("failed", error=reason),
        items,
        None,
        caller,
        scheduled=readable,
    )


def readable_run(job: Any) -> bool:
    """Whether ``schedules:manage`` alone reads the runs of *job*: not when the schedule
    names a conversation, whose earlier turns a run is given."""
    return not job.crew_api_conversation


_T = TypeVar("_T")


async def _admitted(job: Any, make_turn: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """Run the turn *make_turn* builds through fair admission as one cron dispatch, as every other message
    job is (``admission_entry.admitted_cron_dispatch``); the chat turn it starts then
    runs as that admitted work. A refused or expired admission started nothing, so
    it is a ``Refusal`` the run reads as never started: the job stays enabled and is
    retried, and no failure is counted. With fair admission off this awaits the turn.
    The turn is built only once it runs, so a refusal leaves no coroutine unawaited."""
    if admitted_work():
        return await make_turn()

    async def vetted() -> _T | _Skip | Refusal:
        # The fire-time gate ran before the wait for admission: a policy changed
        # meanwhile (capabilities.cron turned off) refuses the run here, before its
        # turn starts, as a fire-time denial, and a Bot paused meanwhile skips it.
        from kiro_crew import bot_pause, crew_pause, executors, mcp_cron
        from kiro_crew.config import live
        from kiro_crew.cron_service.execution import effective_wake_budget

        try:
            # On the pool the fire-time gate itself uses, with the same bound.
            denied = await executors.run_in_cron_gate_pool(
                mcp_cron.vet_job_at_fire_time,
                job,
                timeout=executors.cron_gate_budget(effective_wake_budget(job)),
            )
        except executors.CronQueueTimeout as exc:
            raise Refusal(429, "admission_refused", f"fire-time gate {exc}") from None
        except asyncio.CancelledError:
            raise
        except BaseException:
            # A check that raised is a failed run, not one left waiting.
            job.run_never_started = False
            raise
        if denied:
            job.run_never_started = False
            raise Refusal(403, POLICY_DENIED, denied)
        await crew_pause.ensure_loaded()
        if crew_pause.paused_roots():
            cfg = live.snapshot() or await asyncio.to_thread(KiroCrewConfig.load)
            if await asyncio.to_thread(bot_pause.paused_bot_for_job, job, cfg):
                # Returned, not raised: admission settles a raised exception as failed.
                return _Skip()
        try:
            return await make_turn()
        except Refusal as refusal:
            if refusal.code != GRANT_PAUSED_LATE:
                raise
            # A grant paused after the judgement skips the run: returned, as above.
            return refusal

    try:
        ran = await admission_gate.admit_and_run(
            vetted(),
            budget_key=cron_run_budget(job),
            session_key=f"cron:{job.id}",
            operation=OperationKind.CRON,
        )
    except admission_gate.AdmissionRefused as refused:
        reason = refused.admission.reason
        raise Refusal(
            429,
            "admission_refused",
            f"fair admission refused this run ({reason.value if reason else 'refused'})",
        ) from None
    except admission_gate.AdmissionEnded as ended:
        raise Refusal(
            429,
            "admission_refused",
            f"fair admission ended this run before it started ({ended.work.state.value})",
        ) from None
    if isinstance(ran, (_Skip, Refusal)):
        raise ran
    return ran


async def _turn(
    state: Any,
    runs: ScheduleRuns,
    job: Any,
    answering: _Answering,
    parsed: ParsedRequest,
    items: list[dict[str, Any]],
    grant: GrantTurn | None,
    caller: Caller,
    cron_svc: CronService | None,
) -> tuple[dict[str, Any], bool, bool]:
    """Run the schedule's turn and keep it; its ``Response``, whether a read finds it,
    and whether its dispatch ended without starting the turn.

    The same steps as ``crew_api_responses._run`` with no request: the session, the
    audit row, the conversation, the running entry, the turn, its record."""
    store, conversations = runs.store, runs.conversations
    response_id = answering.response_id
    named = job.crew_api_conversation or None
    conversation_id: str | None = None
    #: The conversation this run makes, from before its record is written.
    made: str | None = None
    if named is not None:
        if not conversations.claim(named):
            raise Refusal(409, "response_in_progress", "the conversation has a turn running")
        conversation_id = named
    slot = None
    session_key: str | None = None
    task: asyncio.Task[Any] | None = None
    stream_of_turn: _TurnStream | None = None
    try:
        prompt = parsed.prompt
        if conversation_id is not None:
            try:
                record = await stream_write(conversations.load, conversation_id, caller)
                if record is not None and WORKSPACE_FIELD in record:
                    # A run here binds no working directory, so it never continues
                    # one that was made with crew.
                    raise Refusal(
                        400,
                        "invalid_request",
                        "a conversation made with crew cannot run on a schedule",
                    )
                messages = await stream_write(
                    _continued, parsed, conversation_id, conversations, store, caller
                )
                prompt = await asyncio.to_thread(_continued_prompt, parsed, messages)
            except OSError:
                raise Refusal(503, "instance_unavailable", "the records cannot be read") from None
        if state.live_slot_count() >= live_slot_cap(MAX_LIVE_SLOTS):
            raise Refusal(429, "concurrency_limit", "too many sessions are live")
        suffix = response_id.removeprefix("resp_")
        if grant is None:
            slot = state.get_or_create_slot(ClearedName("resp-" + suffix), workspace=None)
        else:
            slot = state.get_or_create_slot(
                ClearedName(GRANT_SLOT_PREFIX + suffix),
                app=grant.claim,
                memory_mode=session_memory_mode(grant.memory),
            )
        # One run's session, removed when it ends: nobody views its card.
        slot._dashboard_card_exempt = True
        slot.agent = parsed.model
        # The run was admitted under the cron key, and its turn runs on this session:
        # bind it to the admitted root and budget, so work the turn starts (a
        # subagent) is charged to that root and holds it until it settles.
        admitted = admitted_work()
        service = admission_gate.installed_service()
        if admitted and service is not None:
            service.bind_session(effective_session_key(slot), cron_run_budget(job), admitted)
        if cron_svc is not None:
            session_key = effective_session_key(slot)
            cron_svc.register_active_session_key(job.id, session_key)
        await _audit(job, response_id, slot.key, grant)
        # Built once, off the loop (it reads the gateway's signing key), so no await
        # separates either check below from its in-memory read.
        authority = (
            None
            if grant is None
            else await asyncio.to_thread(local_authorization.gateway_local_authorization)
        )
        # The same checks before the run writes anything: a run they refuse (a profile
        # that governs it apart refuses every firing) makes no conversation and
        # publishes no event. They run again just before dispatch.
        refused = await _grant_refusal_now(slot, job, grant, parsed, authority)
        if refused is not None:
            await _audit(job, response_id, slot.key, grant, refused.message)
            raise refused
        if conversation_id is None:
            new_id = "conv_" + uuid.uuid4().hex
            if conversations.claim(new_id):
                conversation_id = new_id
                made = new_id
                try:
                    await conversations.create_whole(new_id, caller)
                except Exception as exc:  # the record must never change the turn
                    conversations.release(new_id)
                    conversation_id = made = None
                    logger.warning(
                        "Crew API schedule run in no conversation: %s", type(exc).__name__
                    )
        # Every Response of the run names the conversation it ran in.
        answering = _Answering(
            response_id, answering.created_at, parsed, conversation_id, slot=slot
        )
        if state._slots.get(slot.key) is not slot or slot.is_closing:
            raise Refusal(500, "internal_error", "the turn could not be run")
        # The gateway wrote the prompt and no person typed it. A grant's row is a
        # card's too (no auto-approval), with commands and mentions off.
        meta = (
            dict.fromkeys(_GRANT_ROW_MARKS, True)
            if grant is not None
            else {TEXT_INJECTED_META_KEY: True}
        )
        slot.append("user", prompt, "msg msg-u", meta=meta)
        if conversation_id is not None:
            stream_of_turn = _TurnStream(conversations.events, conversation_id, response_id)
            await whole(stream_of_turn.started())
        # The governance and grant checks read together, in one hop off the loop.
        refused = await _grant_refusal_now(slot, job, grant, parsed, authority)
        if refused is not None:
            await _audit(job, response_id, slot.key, grant, refused.message)
            raise refused
        if state._slots.get(slot.key) is not slot or slot.is_closing:
            raise Refusal(500, "internal_error", "the turn could not be run")
        # From the in-memory read above to the running entry nothing awaits, so a pause
        # or revoke this process writes is seen by that read or finds this turn to stop.
        with slot.pending_consumer():
            # Dispatched: from here a deadline ends a run that started.
            job.run_never_started = False
            with initiated_by(cron_run_budget(job)):
                task = spawn_guarded_turn(
                    state,
                    slot,
                    _run_chat(
                        state,
                        slot,
                        prompt,
                        _directive_user_origin=False,
                        _message_is_typed=False,
                        _sound_automation=True,
                        # Nobody typed it: the Crew Log names the schedule (or the
                        # app), and a refused prompt ends the run, not a retry.
                        _turn_actor="cron" if grant is None else "app",
                    ),
                )
            slot.task = task
            store.live[response_id] = {
                "response": answering.response("in_progress"),
                "input": items,
                "slot": slot,
                "ended": asyncio.get_running_loop().create_future(),
                "stream": stream_of_turn,
                SCHEDULE_FIELD: readable_run(job),
            }
            # An unstarted dispatch's queue hand-off publishes a later generation.
            generation = getattr(slot, "_turn_generation", None)
            with state.suspend_slots_push():
                state.push_slots_update()
            try:
                final = await _answer(None, state, slot, task, answering, None, stream_of_turn)
            except Refusal as refusal:
                final = answering.response("failed", error=refusal.message)

        async def keep_and_list() -> bool:
            # Readable with schedules:manage only when no conversation's earlier turns
            # were in the run's context.
            kept = await _record(store, final, items, None, caller, scheduled=readable_run(job))
            if conversation_id is not None:
                noted = await _note_turn(conversations, store, conversation_id, final, kept, caller)
                if kept and not noted:
                    await _unkeep(store, response_id)
                    kept = False
                listed = [*items, *final["output"]] if kept and noted else []
                if stream_of_turn is not None:
                    await stream_of_turn.ended_with(
                        [item["id"] for item in listed], final["status"]
                    )
            return kept

        keeping = asyncio.create_task(keep_and_list())
        try:
            kept = await asyncio.shield(keeping)
        except asyncio.CancelledError:
            await asyncio.wait({keeping})
            raise
        never_started = (
            isinstance(generation, int)
            and getattr(slot, "_unstarted_generation", None) == generation
        )
        return final, kept, never_started
    finally:
        cancelled: asyncio.CancelledError | None = None
        if made is not None and task is None:
            # Refused before its turn began: the conversation it made holds nothing.
            gone, cancelled = await conversations.discard_unused(made, caller, store)
            if gone:
                stream_of_turn = None  # gone with it: no end is written to it
        if conversation_id is not None:
            conversations.release(conversation_id)
        running = store.live.pop(response_id, None)
        if running is not None and not running["ended"].done():
            running["ended"].set_result(None)
        if stream_of_turn is not None and not stream_of_turn.ended:
            try:
                stream_of_turn.ended_with([], "failed")
            except RuntimeError as exc:
                logger.warning(
                    "Crew API schedule run %s ended unwritten: %s", response_id, type(exc).__name__
                )
        if slot is not None:
            task = slot.task or task
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if cron_svc is not None and session_key is not None:
                cron_svc.finish_session_key(job.id, session_key)
                cron_svc.clear_active_session_key(job.id, session_key)
            # As ``crew_api_responses._run`` ends its turn: the session is not reset.
            if state._slots.pop(slot.key, None) is not None:
                _sync_dashboard_slots(state)
        if cancelled is not None:
            raise cancelled


def _still_runs(grant_id: str, model: str) -> bool:
    """Whether *grant_id* may still run *model*; raises :class:`_Skip` while the grant
    is paused. Blocks; any other failure runs nothing."""
    try:
        _judge_grant(grant_id, model)
    except _Skip:
        raise
    except Exception:  # noqa: BLE001 - _Denied and an unreadable record alike
        return False
    return True


_GOVERNED_APART: Final = (
    "a governance profile for scheduled runs differs from the one this run's tools use"
)


def _governed_alike(job_id: str, session_key: str, agent: str, app: str) -> bool:
    """Whether the run's tool calls, judged on its *session_key* (a ``resp-`` session,
    so the dashboard surface), get the same governance limits a ``cron:`` session of
    *job_id* would. Blocks; any failure runs nothing.

    shortcut: a profile bound to the cron surface does not reach the turn's tool
    gate, so a run it would govern differently is refused instead; upgrade when the
    tool gate takes the governing session key apart from the slot's."""
    from kiro_crew.platform.governance_profiles import resolve_active_scope

    def limits(key: str) -> object:
        profile = resolve_active_scope(key, agent=agent, app=app)
        return None if profile is None else profile.controls

    try:
        return limits(f"cron:{job_id}") == limits(session_key)
    except Exception:  # noqa: BLE001 - an unreadable profile runs nothing
        return False


async def _refusal_now(
    slot: Any, job: Any, grant: GrantTurn | None, parsed: ParsedRequest
) -> Refusal | None:
    """:func:`_last_checks` for the run's session, off the event loop."""
    return await asyncio.to_thread(
        _last_checks,
        job.id,
        effective_session_key(slot),
        slot.agent or "",
        slot._app or "",
        grant.grant_id if grant is not None else None,
        parsed.model,
    )


async def _grant_refusal_now(
    slot: Any,
    job: Any,
    grant: GrantTurn | None,
    parsed: ParsedRequest,
    authority: local_authorization.LocalAuthorization | None,
) -> Refusal | None:
    """:func:`_refusal_now`, or a refusal for a stop *authority* holds in memory; after
    that in-memory read nothing awaits unless the answer is a refusal."""
    refused = await _refusal_now(slot, job, grant, parsed)
    stop = (
        authority.in_memory_stop(grant.grant_id)
        if refused is None and grant is not None and authority is not None
        else ""
    )
    if stop == local_authorization.STOP_WRITTEN:
        # A pause or revoke was written or read since that check: the record tells which.
        refused = await _refusal_now(slot, job, grant, parsed)
    if stop and refused is None:
        # A stop still being written, or a written one the record reads active again:
        # not yet known, so the run does not start and the next pass retries it.
        refused = Refusal(409, GRANT_CHANGING, "the app's access is changing")
    return refused


def _last_checks(
    job_id: str, session_key: str, agent: str, app: str, grant_id: str | None, model: str
) -> Refusal | None:
    """Why the run may not dispatch now, or ``None``. Blocks."""
    if not _governed_alike(job_id, session_key, agent, app):
        return Refusal(403, POLICY_DENIED, _GOVERNED_APART)
    if grant_id is None:
        return None
    try:
        still = _still_runs(grant_id, model)
    except _Skip:
        # Paused after the judgement: skipped, as a pause the judgement sees is.
        return Refusal(403, GRANT_PAUSED_LATE, GRANT_PAUSED_SKIP)
    if not still:
        # A revoke, a lost scope or Bot, or an unreadable record after the judgement
        # found no turn to stop: run none.
        return Refusal(403, GRANT_CHANGED, "the app's access changed before the run")
    return None


def _drop_removed(state: Any, entries: dict[str, Any]) -> None:
    """Drop the entries of *entries* whose cron job is gone, so a memory keyed by job id
    is bounded by the live jobs: a schedule removed another way (the Schedule page, the
    CLI, the removal after an ended grant) never fires again to clear its own."""
    get_job = getattr(getattr(state, "crons", None), "get_job", None)
    if callable(get_job):
        for gone in [key for key in entries if get_job(key) is None]:
            del entries[gone]


def _summary(final: dict[str, Any]) -> str:
    """The run's line on the Schedule page: the reply, or why there is none."""
    if final["status"] == "completed":
        texts = [part["text"] for item in final["output"] for part in item["content"]]
        return "\n".join(texts) or "(no reply)"
    error = final.get("error") or {}
    return f"{final['status']}: {error.get('message') or final['status']}"


async def fire(state: Any, job: Any, cron_svc: CronService | None = None) -> str | None:
    """Run *job*, a schedule of this API, once; its summary. Sets the job's outcome.

    A run whose turn did not complete is ``last_status`` ``error`` and counts one
    failure (``CronJob.record_failure``) unless a person stopped it or it was refused
    before its turn was dispatched (``run_never_started``), though a recurring
    schedule's refusal other than a busy 409 or 429 or a 500 or 503, which a retry may
    clear, still counts one, as for a deleted conversation, so its auto-pause limit
    stops it; a run refused for its grant is a policy denial (``fire_time_denied``) and
    counts none, and one whose access is still changing never started and is retried; a
    skipped one leaves the last run's outcome as it was (``run_skipped``). A run the
    cron service cancels keeps a ``failed`` Response under its id, is the schedule's
    last run with status ``error``, and re-raises the cancel."""
    claim = cron_svc._claims.get(job.id) if cron_svc is not None else None
    runs = runs_of(state)
    # Only the manual run that ``POST .../run`` claimed takes its promise: a scheduled
    # run never takes the id of a manual run that its own ``settle()`` keeps.
    promised = (
        runs.promised.pop(job.id, None)
        if runs is not None and claim is not None and claim.trigger == "manual"
        else None
    )
    if runs is None:
        set_outcome(job, "", ok=False)
        job.last_status = "error"
        job.last_error = "the Crew API is not running on this gateway"
        job.fire_time_denied = True
        return None
    grant_id = grant_of_tag(job.created_by)
    caller = OWNER if grant_id is None else Caller(grant_id)
    response_id = promised or new_response_id()

    async def run() -> str | None:
        # Retained until the turn is dispatched (``_turn``), as the fire-time gate
        # does around its wait: a wake deadline in any await before that must not
        # consume a one-shot that never started.
        job.run_never_started = True
        try:
            parsed = parse_request({"model": job.agent_id, "input": job.message})
        except Refusal as refusal:
            job.run_never_started = False
            remove_if_ended(state, job)
            # Changed elsewhere into a message no turn takes: the id still reads why.
            unparsed = ParsedRequest(model=job.agent_id, prompt="")
            kept = await _keep_refused(
                runs,
                _Answering(response_id, int(time.time()), unparsed),
                [],
                caller,
                refusal.message,
                readable=readable_run(job),
            )
            set_outcome(job, response_id if kept else "", ok=False)
            job.last_status = "error"
            job.last_error = refusal.message
            job.fire_time_denied = True
            return None
        answering = _Answering(response_id, int(time.time()), parsed)
        items: list[dict[str, Any]] = []
        sent = [text for _role, text in parsed.items]
        if request_bytes(sent, parsed.ignored) <= MAX_REQUEST_BYTES:
            items = await asyncio.to_thread(_input_items, parsed)
        # Taken off now: any run but another skip of the wait ends the wait.
        wait_row = runs.paused.pop(job.id, None)

        async def skipped(*, late: bool = False) -> str:
            # The grant is paused, at the judgement or (*late*) at a check after it.
            job.run_never_started = True
            job.run_skipped = True
            # A one-shot stays queued and is retried on every timer pass while its
            # grant is paused, so only the pass that opened the wait writes a row to
            # the history index every job shares (as the host sign-in wait does), and
            # a pass after one whose row was not written writes it instead. A person's
            # own Run keeps its row, and a later pass stays quiet behind it.
            one_shot = job.schedule.kind == "at"
            job.quiet_run = (
                one_shot
                and (claim is None or claim.trigger != "manual")
                and job.last_result == GRANT_PAUSED_SKIP
                and (wait_row is None or wait_row.history_written)
            )
            if one_shot:
                _drop_removed(state, runs.paused)
                runs.paused[job.id] = wait_row if job.quiet_run else claim
            job.set_run_result(GRANT_PAUSED_SKIP)
            if promised is not None or late:
                # The promised id, or the one a later check's run may have announced in
                # its conversation, explains the skip without replacing the last outcome.
                await _keep_refused(
                    runs, answering, items, caller, GRANT_PAUSED_SKIP, readable=readable_run(job)
                )
            return GRANT_PAUSED_SKIP

        try:
            grant = await _judge(job)
        except _Skip:
            return await skipped()
        except _Denied as denied:
            job.run_never_started = False
            if isinstance(denied, _Ended):
                # A grant ended by any path (revoke, the app's own revoke, expiry, an
                # uninstall) leaves its schedules here: each is removed at its next run.
                # Before the saves below, which a deadline can cut.
                _remove_after_run(state, runs, job.id)
            reason = str(denied)
            await _audit(job, response_id, "-", None, reason)
            kept = await _keep_refused(
                runs, answering, items, caller, reason, readable=readable_run(job)
            )
            set_outcome(job, response_id if kept else "", ok=False)
            job.last_status = "error"
            job.last_error = reason
            job.fire_time_denied = True
            return None
        denied_late = never_started = False
        refusal_message: str | None = None
        try:
            try:
                final, kept, never_started = await _admitted(
                    job,
                    lambda: _turn(
                        state, runs, job, answering, parsed, items, grant, caller, cron_svc
                    ),
                )
            except BaseException:
                # Every stop before the turn answers leaves here, before any save a
                # deadline could cut: an ended grant's schedule still goes.
                remove_if_ended(state, job)
                raise
        except _Skip:
            # Its Bot was paused while the run waited for admission: the fire-time skip.
            from kiro_crew import bot_pause

            job.fire_time_denied = job.run_skipped = True
            job.set_run_result(bot_pause.PAUSED_SKIP)
            if promised is not None:
                await _keep_refused(
                    runs,
                    answering,
                    items,
                    caller,
                    bot_pause.PAUSED_SKIP,
                    readable=readable_run(job),
                )
            # Cleared only now: a deadline in the save above must not count a failure.
            job.run_never_started = False
            return bot_pause.PAUSED_SKIP
        except Refusal as refusal:
            if refusal.code == GRANT_PAUSED_LATE:
                return await skipped(late=True)
            denied_late = refusal.code in (GRANT_CHANGED, POLICY_DENIED)
            # Refused while ``run_never_started`` is still set, so before ``_turn``
            # dispatched the turn: nothing ran, and it counts no failure, bar a recurring
            # schedule's refusal other than a busy 409 or 429 (a turn still running in the
            # conversation, the app's access still changing, no free session, or fair
            # admission) or a 500 or 503, which a retry may clear. That one counts as a
            # failed run, as for a deleted conversation, so its auto-pause limit stops it.
            before_dispatch = job.run_never_started and not denied_late
            never_started = before_dispatch and (
                job.schedule.kind == "at" or refusal.status in (409, 429, 500, 503)
            )
            job.run_never_started = never_started
            # A busy one-shot stays due and is retried. Any other refusal that counted no
            # failure parks a one-shot rather than retry it on every timer pass, and tells
            # its owner (``cron_fire``): most never clear (a deleted conversation, a prompt
            # too large), and a 500 or 503 is parked as well, though it may be transient.
            job.refusal_cannot_clear = never_started and refusal.status not in (409, 429)
            refusal_message = refusal.message
            final = answering.response("failed", error=refusal_message)
            kept = False
        summary = _summary(final)
        # A one-shot is retried on every timer pass while it cannot start. Quiet
        # repeats write no history row; a refusal raised before dispatch also
        # leaves the first refusal's Response in place.
        refused_before = runs.refused.pop(job.id, None)
        automatic_refusal = (
            final["status"] != "completed"
            and never_started
            and not denied_late
            and not job.refusal_cannot_clear
            and job.schedule.kind == "at"
            and (claim is None or claim.trigger != "manual")
        )
        # A repeat is the same refusal on this run's own predecessor: any other run
        # between (a skip or a denial, before this function included) drew a generation.
        # The streak writes its Response until one is kept and its history row until the
        # cron service wrote one, so a failed write of either is tried again.
        generation = claim.generation if claim is not None else None
        repeat = (
            automatic_refusal
            and refused_before is not None
            and refused_before[0] == summary
            and generation is not None
            and refused_before[3] == generation - 1
        )
        streak_row = refused_before[2] if repeat and refused_before is not None else None
        quiet = streak_row is not None and streak_row.history_written
        saved_before = repeat and refused_before is not None and refused_before[1]
        if refusal_message is None or not saved_before:
            if refusal_message is not None:
                kept = await _keep_refused(
                    runs, answering, items, caller, refusal_message, readable=readable_run(job)
                )
            # Never the previous run's id beside this run's outcome.
            set_outcome(job, response_id if kept else "", ok=final["status"] == "completed")
        if final["status"] != "completed":
            job.last_status = "error"
            job.last_error = summary
            if denied_late:
                job.fire_time_denied = True
            elif never_started:
                job.run_never_started = True
                job.quiet_run = quiet
                if automatic_refusal:
                    _drop_removed(state, runs.refused)
                    # A quiet repeat keeps the claim whose row the streak has; any
                    # other run's row is its own, which the cron service tries to
                    # write once this returns.
                    row_run = streak_row if quiet else claim
                    saved = bool(saved_before or kept)
                    runs.refused[job.id] = (summary, saved, row_run, generation)
                return None
            elif final["status"] != "cancelled":
                # The turn ran and failed: one failure toward auto-pause and backoff. A
                # stop a person asked for is not the schedule's failure.
                job.record_failure()
            return None
        job.set_run_result(summary)
        return summary

    try:
        return await run()
    except BaseException as ended:
        # This run's end, stamped before the keep below awaits.
        ended_at = time.time()
        # The promise is already taken, so the route's settle() keeps nothing: the id
        # the caller was answered must still read why the run ended.
        stopped = isinstance(ended, asyncio.CancelledError)
        if not stopped:
            # A run that raised is a failed run, not one left waiting: a deadline's
            # cancel keeps the mark, as the fire-time gate does.
            job.run_never_started = False

        async def keep() -> bool:
            def kept_turn() -> bool:
                return runs.conversations.kept_turn(runs.store, response_id, caller) is not None

            if await stream_write(kept_turn):
                return True
            reason = STOPPED if stopped else RUN_FAILED
            await runs._keep_unstarted(
                response_id, caller, job.agent_id, job.message, reason, readable=readable_run(job)
            )
            return await stream_write(kept_turn)

        kept = False
        try:
            kept = await asyncio.shield(keep())
        except Exception as exc:  # noqa: BLE001 - the run's own end propagates
            logger.warning("Crew API schedule run %s not kept: %s", response_id, type(exc).__name__)
        kept_id = response_id if kept else ""
        if cron_svc is not None and claim is not None and claim.taken:
            # Cancel run and the reaper file the run's terminal record themselves, so
            # the run's own merge never lands this outcome: the store gets it here.
            try:
                await asyncio.shield(
                    cron_svc.record_crew_api_stop_async(job.id, kept_id, ended_at, claim.claimed_at)
                )
            except Exception as exc:  # noqa: BLE001 - the run's own end propagates
                logger.warning(
                    "Crew API schedule %s outcome not saved: %s", job.id, type(exc).__name__
                )
        else:
            set_outcome(job, kept_id, ok=False)
        raise


def _remove_after_run(state: Any, runs: ScheduleRuns, job_id: str) -> None:
    """Remove the schedule *job_id* once its run has ended. Loop only."""
    crons = getattr(state, "crons", None)
    if crons is None:
        return

    async def remove() -> None:
        deadline = time.monotonic() + REMOVE_WAIT_SECS
        # shortcut: polls the claim once a second; hook the run's end if this shows up.
        while crons.is_running(job_id) and time.monotonic() < deadline:
            await asyncio.sleep(1.0)
        try:
            await crons.remove_job_async(job_id, actor=OPERATION, source="crew_api")
        except Exception as exc:  # noqa: BLE001 - the next run tries again
            logger.warning("Crew API schedule %s not removed: %s", job_id, type(exc).__name__)

    task = asyncio.get_running_loop().create_task(remove())
    runs._tasks.add(task)
    task.add_done_callback(runs._tasks.discard)


def remove_if_ended(state: Any, job: Any) -> None:
    """Remove *job* once its run ends when its grant has ended (:class:`_Ended`), as its
    grant judgement in :func:`fire` does, after any other stop: any exit of the cron
    callback's Crew API branch before ``fire`` (a stop's return, an error, a deadline),
    a message no turn takes, and anything that stops the run after that judgement before
    its turn answers. A stopped one-shot would park or retry instead. The grant is read
    in a task of its own, which the run's deadline cannot cancel. Loop only."""
    runs = runs_of(state)
    grant_id = grant_of_tag(job.created_by)
    if runs is None or grant_id is None:
        return
    model, job_id = job.agent_id, job.id

    async def judge() -> None:
        try:
            await asyncio.to_thread(_judge_grant, grant_id, model)
        except _Ended:
            _remove_after_run(state, runs, job_id)
        except Exception:  # noqa: BLE001 - _Skip, _Denied and an unreadable record alike
            return

    task = asyncio.get_running_loop().create_task(judge())
    runs._tasks.add(task)
    task.add_done_callback(runs._tasks.discard)
