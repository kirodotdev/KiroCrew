"""Unattended turns: the background one-liner and the shared background turn.

``run_bg_oneliner`` (titles, summaries and other one-shot prompts on the shared
background session) and ``background_turn`` (a scoped turn on a recyclable session),
with the crew-log owner each pins, its usage row, and the memory-consolidation
session cleanup.

Served through :mod:`kiro_crew.llm_helpers`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from kiro_crew.agent_sdk.drivers.acp_turn_vocab import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    AcpError,
    TurnUsage,
)
from kiro_crew.agent_sdk.drivers.acp_vocab import RefusalHopText
from kiro_crew.constants import DENY_CAUSE_SURFACE_POLICY
from kiro_crew.deny_notice import host_reject_kwargs
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.image_refs import strip_image_refs
from kiro_crew.llm_helpers_parts.backend_errors import is_context_overflow_error
from kiro_crew.llm_helpers_parts.model_fallback import reactive_model_candidate
from kiro_crew.llm_helpers_parts.tool_approval import _steer_host_deny
from kiro_crew.llm_helpers_parts.turn_usage import (
    _billing_stat_holders,
    _billing_stats,
    _provider_label,
    provider_last_turn_usage,
    record_interaction_event,
    usage_has_billing,
)
from kiro_crew.metrics.usage_attrs import TRIGGER_SYSTEM
from kiro_crew.sel import sel as _sel
from kiro_crew.start_priority import StartPriority
from kiro_crew.tracing import surfaces as trace_surfaces

logger = logging.getLogger("kiro_crew.llm_helpers")

#: ``kirocrew-lite`` spec repairs this process has begun, and those still writing the
#: file or resetting the sessions that may have loaded the old one (``background_turn``).
_lite_rewrites = {"begun": 0, "running": 0}

#: Repairs in flight, held so a cancelled turn cannot drop one before it finishes.
_lite_rewrite_tasks: set[asyncio.Task[None]] = set()

#: ``_consolidate`` -> the session generation a background turn started there and the
#: model it named. Every claim of the session moves the generation, so the record serves
#: that turn's check after its start and the next job on that session's check before it.
_lite_start_models: dict[str, tuple[int, str]] = {}

#: Session key -> the lite provider no reset has taken out since it went unvouched; the
#: clean file does not vouch for it, and only a reset that returns forgets it.
_lite_resets_failed: dict[str, Any] = {}


@dataclass
class _MemberPassRuntime:
    """The member consolidation runtime one memory pass keeps between its model calls.

    ``key`` is claimed by the pass's first member call and ``ready`` once its run
    binding is written; ``client`` is the provider its last call ended on.
    """

    key: str = ""
    store: str = ""
    ready: bool = False
    log: Any = None
    client: Any = None


#: The pass running on this task, set by :func:`begin_member_consolidation_pass`.
_member_pass: ContextVar[_MemberPassRuntime | None] = ContextVar(
    "kirocrew_member_consolidation_pass", default=None
)


def begin_member_consolidation_pass() -> Token[_MemberPassRuntime | None]:
    """Let one memory pass's member calls share one runtime until the pass ends.

    A pass can make up to three model calls on a member's store (the extraction,
    then the kind labels or the lesson quotes). Outside a pass each call starts
    its own engine process and retires it. Inside one, the first call keeps its
    ``memory-consolidation:<store>:<id>`` key, each later call on the same store
    first empties the conversation the call before it left (``new_conversation``),
    and :func:`end_member_consolidation_pass` retires it the way one call's end did.
    A call on another store, or one that fails before its turn, takes the one-call
    path. When the conversation cannot be emptied (a provider without
    ``new_conversation``, or one that fails), the next call retires that runtime
    and starts its own.
    """
    return _member_pass.set(_MemberPassRuntime())


async def end_member_consolidation_pass(
    sessions: Any, token: Token[_MemberPassRuntime | None]
) -> None:
    """Retire the runtime the pass *token* opened kept, if it kept one."""
    runtime = _member_pass.get()
    _member_pass.reset(token)
    if runtime is not None and runtime.key:
        await _cleanup_memory_consolidation_session(
            sessions, runtime.key, runtime.store, runtime.log, client=runtime.client
        )


async def _retire_member_call(
    sessions: Any, key: str, memory_store: str, log: Any, *, client: Any = None
) -> None:
    """Retire a member consolidation call's runtime now, and drop it from its pass."""
    runtime = _member_pass.get()
    if runtime is not None and runtime.key == key:
        runtime.key, runtime.ready, runtime.client = "", False, None
    await _cleanup_memory_consolidation_session(sessions, key, memory_store, log, client=client)


async def _fresh_member_conversation(client: Any, key: str) -> bool:
    """Empty *client*'s conversation for the pass's next call; False when it cannot.

    The conversation it leaves is deleted from the backend's own store, as the
    retirement of a one-call runtime deletes it: a persistent provider's
    ``new_conversation`` keeps the old record.
    """
    new_conversation = getattr(client, "new_conversation", None)
    if not callable(new_conversation):
        return False
    retired_session_id = str(getattr(client, "session_id", "") or "")
    try:
        await new_conversation()
    except Exception:
        logger.debug("new_conversation failed for %s", key, exc_info=True)
        return False
    if str(getattr(client, "session_id", "") or "") != retired_session_id:
        await _delete_retired_conversation_record(client, retired_session_id, key)
    return True


def _raise_if_unfinished(event: object, text: str, *, limits_fail: bool = False) -> None:
    """Raise when the backend never finished the turn, so its text is cut off.

    The session handle ends a turn its backend did not finish within the turn
    ceiling with ``STOP_REASON_TIMEOUT``, and one its stale watchdog gave up on with
    ``STOP_REASON_STALE_RECOVER``. Both arrive as an ordinary ``EVENT_COMPLETE``, so
    a one-liner would return the partial text as its answer. Raising runs the
    caller's failure path instead. The error is the prompt-timeout error, carrying
    the partial text, and it is not transient: a retry would wait out the same
    stalled backend again. With *limits_fail*, a turn cut at its token or request cap
    raises too.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import (
        LIMIT_STOP_REASONS,
        STOP_REASON_STALE_RECOVER,
        STOP_REASON_TIMEOUT,
        AcpTimeoutError,
    )

    stop_reason = str(getattr(event, "stop_reason", "") or "")
    if stop_reason not in (STOP_REASON_TIMEOUT, STOP_REASON_STALE_RECOVER) and not (
        limits_fail and stop_reason in LIMIT_STOP_REASONS
    ):
        return
    error = AcpTimeoutError(
        text,
        message=f"background one-liner: the backend did not finish the turn ({stop_reason})",
    )
    error.transient = False
    raise error


class BackgroundAdmissionRefused(RuntimeError):
    """A background helper was not started because host memory is critical.

    A ``RuntimeError``, so every caller's existing failure path still catches it;
    its own type lets a caller that must not record the failure as an ordinary
    one (the knowledge pool) tell it apart.
    """


async def _close_cut_turn(client: Any, what: str) -> None:
    """Close a turn the caller's timeout cut, so its bill is read before accounting.

    The backend bills a prompt as it ends, and a cut turn has not ended. The
    session handle under *client* declares ``close_abandoned_turn``: the cancel
    and grace the next prompt would otherwise spend, billing the frames it reads.
    Found the way the billing read finds the stats, and off the TYPE, so a mock's
    attribute is not taken for it. A failed close only loses that turn's bill.
    """
    for node in _billing_stat_holders(client):
        if callable(getattr(type(node), "close_abandoned_turn", None)):
            try:
                await node.close_abandoned_turn()
            except Exception:
                logger.debug("closing a cut background turn failed task=%s", what, exc_info=True)
            return


async def _refuse_while_memory_critical(what: str) -> None:
    """Raise instead of starting background helper work while host memory is critical.

    The verdict is ``resource_status.admission_check``, the gate cron firings and
    task-runner steps already defer on, so it fails open and
    ``agent.admission_gate: false`` turns it off. It raises before any session is
    acquired, where a failed acquisition already raises: every caller's existing
    failure path handles it, with nothing started and nothing billed.
    """
    # Function-local: a module-level name here would join the facade's served surface.
    from kiro_crew.resource_status import admission_check

    decision = await asyncio.to_thread(admission_check)
    if not decision.admitted:
        logger.info("Background helper %s not started: %s", what, decision.reason)
        raise BackgroundAdmissionRefused(
            f"background helper {what!r} not started: {decision.reason}"
        )


@trace_surfaces.rooted(trace_surfaces.TRIGGER_BACKGROUND)
async def run_bg_oneliner(
    sessions: Any,
    prompt: str,
    *,
    model: str | None = None,
    sel_source: str = "bg_oneliner",
    sel_session_key: str = "_bg",
    timeout: float | None = None,
    strict_model: bool = False,
    crew_log_kind: str = "",
    crew_log_session_key: str = "",
    max_output_bytes: int | None = None,
    retry_rejected_model: bool = True,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    memory_gate: bool = True,
    confirm_session: Callable[[Any], Awaitable[None]] | None = None,
    prompt_gate: Callable[[], None] | None = None,
    limits_fail: bool = False,
) -> str:
    """Stream a single prompt through an ephemeral background session and return
    the accumulated text.

    ``confirm_session`` is awaited with the acquired session after its model is
    set and before anything is sent; raising refuses the turn, and the session
    is destroyed as after any other failure. For a caller that must judge what
    this session itself consumed, which a check before acquisition cannot see.
    ``prompt_gate`` is handed to the session's prompt, which calls it as close to
    the write as the session allows (under the write lock on a Kiro handle); a
    raise there ends the turn with nothing sent.

    ``start_priority`` orders the session's start; FOREGROUND only for a caller a
    person is waiting on (rule: ``kiro_crew.start_priority``). A BACKGROUND call
    raises without starting while host memory is critical
    (:func:`_refuse_while_memory_critical`), unless ``memory_gate=False``: for a
    caller whose failure path costs more than the call, as a refused nudge-wake
    judge fires the full turn it exists to suppress. ``timeout`` bounds
    the DRIVE only -- see the acquisition below for why it must not be cancelled.

    ``strict_model=True`` makes the requested ``model`` a hard requirement
    rather than a preference: a failed ``set_model`` override raises instead
    of silently degrading to the session default, and the reactive
    rejected-model fallback below is disabled. Callers whose RESULT is only
    meaningful on that exact model (e.g. the poisoned-conversation canary in
    chat_runner, which uses a success as evidence to discard a conversation
    served by that same model) must set it; ordinary best-effort callers
    (title/nav/folder generation) keep the default lenient behavior.

    Acquires a ``_bg`` session, best-effort pins the cheap model, drives the
    event loop and ``destroy()``s the session in ``finally``. The task is
    tool-free by contract: permission requests are rejected and **always**
    SEL-logged as ``denied`` (``backend-security-controls``), under
    ``sel_source`` or the default ``"bg_oneliner"``.

    ``crew_log_kind`` and ``crew_log_session_key`` are BOTH required to write to
    that session's crew log. Most callers (a tip, a folder icon, a cron label)
    are shared work, so the default writes nothing rather than charge whichever
    session triggered it.

    Errors propagate; callers that want a best-effort "" wrap the call. ``sessions``
    is duck-typed (anything with ``get_bg_session()``) to avoid a
    dashboard/session import cycle.

    ``max_output_bytes`` bounds accumulated UTF-8 text before concatenation;
    ``retry_rejected_model=False`` disables the extra reactive model call for a
    caller that accounts each attempt against a hard call budget. Neither changes
    the configured-model resolution or the default behavior of other callers.

    ``limits_fail=True`` raises for a turn cut at its token or request cap instead
    of returning the cut text: for a caller whose JSON parser could take a record
    nested in the cut object for the answer.
    """
    # Pinned before the acquisition, which is itself a suspension point: a slot
    # reset, switch or compaction meanwhile gives the successor a new ACP session
    # id. The pin says whether the slot moved during the call (the entry then goes to
    # the newest unit, since an older unit never grows).
    _crew_log_owner = _background_crew_log_owner(sessions, crew_log_session_key, crew_log_kind)
    if memory_gate and start_priority is StartPriority.BACKGROUND:
        await _refuse_while_memory_critical(sel_source)
    # NOT under ``timeout``: the acquisition can be the shared ``_bg`` runtime's own
    # (re)spawn, run inline under its lock, and a cancelled one is killed with
    # nothing assigned -- so a short-budget caller would destroy the runtime every
    # later caller reuses, repeatedly. Cancelling it after ``session/new`` went out
    # also leaks that session: the gate's late-answer collector belongs to the
    # runtime's own timeout, not to a caller's. ``start_priority`` is what keeps a
    # person's wait here short; the queue waits are bounded by the gate's own
    # budgets.
    if runtime_fabric_on():
        # Work on one chat's behalf runs on the KAS process that chat is on, in a
        # fresh session destroyed below; everything else, and any refusal, takes ``_bg``.
        session = await _open_person_background(
            crew_log_session_key,
            start_priority,
            _background_spawn_backend(sessions),
            sessions,
        ) or await sessions.get_bg_session(start_priority=start_priority)
    else:
        session = await sessions.get_bg_session(start_priority=start_priority)
    # The stats object as it stands BEFORE this turn. The runner replaces it when
    # a turn actually begins, so comparing identity at teardown separates a turn
    # that ran from one whose dispatch failed while the previous turn's already
    # recorded credits were still installed.
    stats_before = _billing_stats(session)
    # Wall clock for the turn itself, started after the session is in hand so the
    # acquire wait is not charged as turn time. The acp provider never fills
    # TurnUsage.duration_ms, so this local measurement is the only duration a
    # background row can carry, and every other dispatch surface supplies one.
    turn_started = time.monotonic()

    async def _drive(model_to_use: str | None) -> str:
        text = ""
        refusal = RefusalHopText()
        output_bytes = 0
        set_model = getattr(session, "set_model", None)
        # set_model resolves the preference (often "auto") against the advertised
        # list (AcpSessionHandle.set_model -> resolve_usable_model), so an
        # unentitled id or an unserved "auto" becomes the first advertised model
        # instead of failing mid-prompt with Invalid model ID. A failed override
        # falls back to the default, except under strict_model.
        if model_to_use and set_model is not None:
            try:
                await set_model(model_to_use)
            except Exception:
                if strict_model:
                    raise
                logger.debug(
                    "bg oneliner: model override to %s failed; using default", model_to_use
                )
            else:
                if strict_model:
                    # set_model can no-op without raising when the id is not
                    # advertised (resolve_usable_model returns ""), so verify the
                    # session SERVES the requested id. Unreadable means refuse.
                    served = str(getattr(session, "served_model", "") or "").strip()
                    if served != model_to_use:
                        raise RuntimeError(
                            "run_bg_oneliner(strict_model=True): session serves "
                            f"{served or 'unknown'!r}, not the required {model_to_use!r}"
                        )
        elif strict_model and model_to_use and set_model is None:
            # No override seam at all: cannot guarantee the model — refuse
            # rather than silently answer from the session default.
            raise RuntimeError(
                "run_bg_oneliner(strict_model=True) requires a session with set_model()"
            )
        if confirm_session is not None:
            await confirm_session(session)
        # A one-liner's prompt is text ABOUT a session, so an image path in it is
        # quoted history, not an attachment. Inlining it would send image blocks
        # that a text-only background model rejects, so the turn goes out
        # text-only; the scrub only swaps a readable reference for the marker.
        prompt_kwargs: dict[str, Any] = {"allow_image": False}
        if prompt_gate is not None:
            prompt_kwargs["prompt_gate"] = prompt_gate
        async for event in session.prompt(strip_image_refs(prompt), **prompt_kwargs):
            text = refusal.fold(event, text)
            if event.kind == EVENT_TEXT_CHUNK:
                if max_output_bytes is not None:
                    output_bytes += len(event.text.encode("utf-8"))
                    if output_bytes > max_output_bytes:
                        raise ValueError("background response exceeded its output budget")
                text += event.text
            elif event.kind == EVENT_PERMISSION_REQUEST:
                # Audit BEFORE rejecting (backend-security-controls), so a
                # reject_tool transport failure cannot skip it. The audit raises:
                # a deny whose row cannot be written is not answered on the wire.
                _sel().log_tool_invocation(
                    session_key=sel_session_key,
                    tool_name=getattr(event, "title", "unknown") or "unknown",
                    outcome="denied",
                    source=sel_source or "bg_oneliner",
                    request_id=str(event.request_id),
                )
                _why = (
                    "this background one-liner is tool-free by contract; answer "
                    "from the prompt alone"
                )
                reject_kwargs = host_reject_kwargs(event, _why, cause=DENY_CAUSE_SURFACE_POLICY)
                await _steer_host_deny(
                    session,
                    event,
                    _why,
                    cause=DENY_CAUSE_SURFACE_POLICY,
                    reason_sent=bool(reject_kwargs),
                )
                await session.reject_tool(event.request_id, **reject_kwargs)
            elif event.kind == EVENT_TOOL_CALL:
                # Audit every announced call so no invocation escapes the SEL log
                # (backend-security-controls). The frame precedes the permission
                # request, which this surface may still reject, so the row records
                # the call, not an approval.
                _sel().log_tool_invocation(
                    session_key=sel_session_key,
                    tool_name=getattr(event, "title", "unknown") or "unknown",
                    outcome="invoked",
                    source=sel_source or "bg_oneliner",
                )
            elif event.kind == EVENT_COMPLETE:
                _raise_if_unfinished(event, text, limits_fail=limits_fail)
                break
        # kiro-cli's [STEERING steer-…] ack is protocol, not the answer.
        from kiro_crew.messaging.driver import strip_steering_markers

        return strip_steering_markers(text)

    async def _run(model_to_use: str | None) -> str:
        if timeout is not None:
            return await asyncio.wait_for(_drive(model_to_use), timeout)
        return await _drive(model_to_use)

    # Set when this turn (or its one fallback retry) was refused as too long for
    # the model's window; the recycle in the teardown below then forces a fresh
    # provider instead of trusting the reported percentage.
    overflowed = False
    # Set only once a drive returned its answer: the teardown reports the one
    # interaction event of a completed call, never one that raised or was cut.
    completed = False
    try:
        try:
            answer = await _run(model)
            completed = True
            return answer
        except AcpError as exc:
            # The model was rejected mid-prompt (an unserved "auto", or an id the
            # account cannot run). "auto" is never advertised, so it cannot be
            # gated up front: retry ONCE with the first advertised model that is
            # neither the rejected id nor "auto", only when the raise-time
            # classifier tagged a rejected model AND named an advertised set.
            rejected = getattr(exc, "rejected_model", None)
            fallback = (
                reactive_model_candidate(exc, rejected)
                if rejected and not strict_model and retry_rejected_model
                else None
            )
            if not fallback:
                raise
            logger.warning(
                "bg oneliner: model %r rejected; retrying once with %r", rejected, fallback
            )
            answer = await _run(fallback)
            completed = True
            return answer
    except BaseException as exc:
        overflowed = is_context_overflow_error(exc)
        raise
    finally:
        # Account BEFORE destroy(): the turn's billing lives on the session this
        # tears down. Every one-liner caller records spend here, so none can
        # forget to. The inner finally matters: CancelledError on the persist
        # await is a BaseException, and would otherwise skip destroy() and leak
        # the session's runtime. A cancel during the close is raised once the
        # turn is accounted for and destroyed, so it cannot skip the row.
        close_cancelled: asyncio.CancelledError | None = None
        # The turn's usage as accounted below, for the interaction event; None
        # when the accounting failed first, and the event then reads it itself.
        turn_usage: TurnUsage | None = None
        try:
            try:
                # Lazy: the usage module's import chain reaches back into this
                # one (a module-scope import fails on a partially initialized
                # llm_helpers), and it pulls ~600 modules at boot.
                from kiro_crew.dashboard.handlers.usage import persist_token_record_async

                # A turn ``timeout`` cut is billed only as it ends, and destroy()
                # would end it unread.
                try:
                    await _close_cut_turn(session, sel_source)
                except asyncio.CancelledError as exc:
                    close_cancelled = exc
                # A handle queued on a shared permit records the stats its own turn
                # found there: empty, that turn was cut while it waited and ran nothing.
                since = stats_before
                at_permit = getattr(session, "stats_at_permit", None)
                if isinstance(at_permit, tuple):
                    since = at_permit[0] if at_permit else _billing_stats(session)
                usage = provider_last_turn_usage(session, since=since)
                turn_usage = usage
                # The shared predicate: a claude-seam turn can bill cost or cache
                # tokens with zero credits AND zero fresh tokens, which a gate on
                # the kiro dimensions alone would drop.
                if usage_has_billing(usage):
                    _served = str(getattr(session, "served_model", "") or "").strip()
                    _elapsed_ms = int((time.monotonic() - turn_started) * 1000)
                    # The usage store records account spend; the owner's crew log
                    # records spend on THIS session's behalf (nothing when unowned).
                    _record_background_crew_log(
                        _crew_log_owner,
                        crew_log_kind,
                        usage,
                        model=_served,
                        provider=_provider_label(session),
                        elapsed_ms=_elapsed_ms,
                        sessions=sessions,
                        crew_log_session_key=crew_log_session_key,
                    )
                    await persist_token_record_async(
                        sel_session_key,
                        # The SERVED model, never the requested one, which the
                        # fallback may have replaced. An unreadable served model
                        # falls through to model_source rather than a guess.
                        _served,
                        usage,
                        _provider_label(session),
                        surface=f"bg:{sel_source}",
                        elapsed_ms=_elapsed_ms,
                        model_source=session,
                        trigger=TRIGGER_SYSTEM,
                    )
            except Exception:
                logger.debug("bg oneliner accounting failed source=%s", sel_source, exc_info=True)
            # Before destroy(), which releases the session the model is read from.
            # Best-effort inside the helper, so it cannot skip the destroy below.
            if completed:
                record_interaction_event(session, sel_session_key, "background", usage=turn_usage)
        finally:
            await session.destroy()
            # A provider-backed handle appended this turn to the ONE shared ``_bg``
            # conversation and ``destroy()`` only released its semaphore; without
            # the recycle that conversation grows until the provider refuses it.
            # A runtime handle's session is ephemeral and carries no marker.
            if getattr(session, "shares_background_conversation", False) is True:
                try:
                    await sessions.recycle_background(context_overflowed=overflowed)
                except Exception:
                    logger.debug("bg oneliner recycle failed source=%s", sel_source, exc_info=True)
        if close_cancelled is not None:
            raise close_cancelled


async def _open_person_background(
    owner_session_key: str,
    start_priority: StartPriority,
    background_backend: str | None,
    sessions: Any,
    model: str | None = None,
) -> Any:
    """A fresh background-agent session on the KAS process *owner_session_key* is on, or None.

    *model* is the one the caller names for the start, as main's own session start takes it.
    See :mod:`kiro_crew.acp.person_background`. Never raises ``Exception``: a task
    that cannot go there runs on the ``_bg`` runtime as before, which refuses it while
    *sessions* is closing (``get_bg_session``).
    """
    if not runtime_fabric_on() or not owner_session_key:
        return None
    if getattr(sessions, "_closing", False) is True:
        return None
    try:
        from kiro_crew.agent_sdk.person_background import open_person_background
        from kiro_crew.session import BACKGROUND_AGENT  # circular import

        return await open_person_background(
            owner_session_key,
            agent=BACKGROUND_AGENT,
            background_backend=background_backend,
            config=getattr(sessions, "_cfg", None),
            start_priority=start_priority,
            model=model,
        )
    except Exception:
        logger.debug("person background unavailable for %s", owner_session_key, exc_info=True)
        return None


def _background_crew_log_owner(sessions: Any, crew_log_session_key: str, crew_log_kind: str) -> str:
    """The crew log unit a background call is charged to, resolved BEFORE the call.

    The resolver answers which unit a slot's work lands in NOW. A slot can be
    reset, switched or compacted while the call is in flight, and the successor
    has a new ACP session id, so a teardown-time lookup would charge this spend
    to a session that did not incur it, in an append-only file.

    Answers ``""`` when the caller named no owner or no kind (shared work, the
    default), when the flag is off, or when the owner cannot be resolved.
    """
    if not crew_log_session_key or not crew_log_kind:
        return ""
    try:
        from kiro_crew.crew_log import emit as crew_log_emit
        from kiro_crew.crew_log.resolve import unit_for_session_key

        if not crew_log_emit.enabled():
            return ""
        # The session manager is enough: a background call runs BETWEEN the
        # owner's turns, when the slot holds no live ACP client and the registry
        # is authoritative.
        return unit_for_session_key(sessions, crew_log_session_key)
    except Exception:
        logger.debug(
            "crew log: resolving a background owner failed kind=%s",
            crew_log_kind,
            exc_info=True,
        )
        return ""


def _record_background_crew_log(
    owner_sid: str,
    crew_log_kind: str,
    usage: Any,
    *,
    model: str,
    provider: str,
    elapsed_ms: int,
    sessions: Any = None,
    crew_log_session_key: str = "",
) -> None:
    """File one background model call in the crew log of the session it served.

    ``owner_sid`` is the unit :func:`_background_crew_log_owner` pinned before the
    call. Empty means "do not write".

    The entry lands in the slot's NEWEST unit. A crew log is append-only, and a
    write into a unit the slot has moved past (a reset, switch or compaction during
    the call) grows an older unit, which retires the slot's savepoints beside the
    newest one. So when *crew_log_session_key* now resolves to another unit, the
    entry goes there and counts in that unit's usage; the slot's total is the same.
    An unresolvable key keeps the pinned unit.

    Both background entry points call this after the same ``usage_has_billing``
    gate the usage store uses, so they agree on WHETHER a call is billable. Either
    side can still miss a call the other recorded: the usage store can fail on its
    own path, and this entry's writer can drop it at a ceiling.

    Best-effort: it describes spend, and must never make a background task raise.
    """
    if not owner_sid or not crew_log_kind:
        return
    try:
        from kiro_crew.crew_log import emit as crew_log_emit

        target, moved = owner_sid, False
        if sessions is not None and crew_log_session_key:
            from kiro_crew.crew_log.resolve import unit_for_session_key

            current = unit_for_session_key(sessions, crew_log_session_key)
            if current and current != owner_sid:
                target, moved = current, True

        crew_log_emit.on_background_completed(
            target,
            kind=crew_log_kind,
            newer_unit=moved,
            model=model,
            provider=provider,
            credits=float(getattr(usage, "credits", 0.0) or 0.0),
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
            cache_read_tokens=int(getattr(usage, "cache_read_tokens", 0) or 0),
            cache_write_tokens=int(getattr(usage, "cache_creation_tokens", 0) or 0),
            duration_ms=int(elapsed_ms),
        )
    except Exception:
        logger.debug(
            "crew log: recording a background call failed kind=%s",
            crew_log_kind,
            exc_info=True,
        )


async def _delete_retired_conversation_record(client: Any, session_id: str, key: str) -> None:
    """Delete the backend's own record of a retired helper conversation nobody continues.

    The provider's ``cleanup_session`` removes that one session's native record
    (a Codex rollout, a kiro-cli replay log) and needs no live process. An empty
    id deletes nothing. Never raises ``Exception``.
    """
    cleanup = getattr(client, "cleanup_session", None)
    if not session_id or not callable(cleanup):
        return
    try:
        await cleanup(session_id)
    except Exception:
        logger.debug("deleting %s's retired conversation record failed", key, exc_info=True)


async def _cleanup_memory_consolidation_session(
    sessions: Any, key: str, memory_store: str, log: Any, *, client: Any = None
) -> None:
    """Retire one generated runtime before removing its private artifacts.

    *client* is the provider the turn ran on, when one was acquired: once the
    retirement returns, its conversation's native record is deleted too.
    """
    session_id = str(getattr(client, "session_id", "") or "")
    try:
        await sessions.remove(key)
    except Exception:
        # A provider that failed to retire may still have a live process or a
        # late PID proof. Preserve both the transcript and binding in that case;
        # deleting authority while the process survives would be unsafe.
        logger.debug("memory consolidation session retirement failed", exc_info=True)
        return
    try:

        # remove() waits for retirement but preserves resumable mappings. This
        # generated UUID has no user continuation, so discard that mapping too.
        await sessions.destroy(key)
        await asyncio.to_thread(log.delete_memory_consolidation_session, key, memory_store)
    except Exception:
        logger.debug("memory consolidation artifact cleanup failed", exc_info=True)
    await _delete_retired_conversation_record(client, session_id, key)


async def _start_fresh_conversation(sessions: Any, key: str, client: Any) -> None:
    """Leave *key* on an empty conversation before its permit is released.

    The cheap path is ``new_conversation()``: a fresh session on the SAME running
    process and the old session's teardown, which removes that one session's
    backend record (KAS ``_kiro/session/delete``; kiro-cli terminate plus the
    guarded unlink of ``sessions/cli/<sid>.json(+.jsonl)``) or, on a backend on its
    own ``AcpClient``, ends it with the harness's teardown verb (``session/close`` on
    claude). If the provider has none or it raises (a backend on
    its own ``AcpClient`` outside ``ACP_BACKENDS_CLIENT_NEW_CONVERSATION`` raises
    ``NotImplementedError``), ``reset`` replaces the process,
    and the key's stateless classification means the next turn starts with no
    history; once that reset returns, the old conversation's native record (its id
    read before either path ran) is deleted through ``cleanup_session``, since a
    reset of a persistent provider only ends its process. ``WorkerPool.reset``
    takes the same two paths for a reused pool worker.

    Logs at INFO which path ran, once per call. Never raises ``Exception``.
    """
    try:
        await sessions.end_children_for(key)
    except Exception:
        logger.debug("ending %s's children before a fresh conversation failed", key, exc_info=True)
    retired_session_id = str(getattr(client, "session_id", "") or "")
    new_conversation = getattr(client, "new_conversation", None)
    if callable(new_conversation):
        try:
            await new_conversation()
        except Exception:
            logger.debug("new_conversation failed for %s", key, exc_info=True)
        else:
            logger.info("Background session %s: fresh conversation on the same runtime", key)
            return
    try:
        await sessions.reset(key, ends_conversation=True)
    except Exception:
        logger.warning(
            "Background session %s: could not start a fresh conversation", key, exc_info=True
        )
        return
    logger.info("Background session %s: reset to a new runtime for a fresh conversation", key)
    await _delete_retired_conversation_record(client, retired_session_id, key)


async def repair_lite_spec(sessions: Any) -> None:
    """Repair the ``kirocrew-lite`` spec and reset the sessions that may have loaded it.

    The one way to repair that file: it counts the rewrite (``_lite_rewrites``), so a
    ``background_turn`` whose pre-spawn read raced it stops vouching for its session,
    and it is shielded, so a cancelled caller cannot leave the count open or skip the
    resets. Raises nothing but a cancellation.
    """
    _lite_rewrites["begun"] += 1
    _lite_rewrites["running"] += 1
    repair = asyncio.ensure_future(_rewrite_lite_spec(sessions))
    _lite_rewrite_tasks.add(repair)
    repair.add_done_callback(_lite_rewrite_tasks.discard)
    await asyncio.shield(repair)


async def _rewrite_lite_spec(sessions: Any) -> None:
    """Repair the ``kirocrew-lite`` spec, then reset the sessions that may have loaded the old one.

    ``_bg`` and ``_consolidate`` outlive a turn and can start without the pre-spawn read
    (``_ensure_background``, the next conversation a turn opens), so either may still run
    on the old file; a turn running on one ends. Each reset is bounded, and one that
    raises or times out leaves its provider in ``_lite_resets_failed``
    (``agent.reset_after_spec_repair``). Closes the ``running`` count its caller
    opened only once the resets are done, which is why the caller shields it: a turn
    cancelled meanwhile must not close it early. Raises nothing but a cancellation.
    """
    from kiro_crew.agent import repair_lite_agent_spec, reset_after_spec_repair
    from kiro_crew.consolidation_gate import keys
    from kiro_crew.session import BACKGROUND_KEY  # circular import

    try:
        if await asyncio.to_thread(repair_lite_agent_spec):
            # Fixed keys: an ``_ensure_background`` start in flight is not yet in
            # ``session_keys()``, and the reset of ``_bg`` must still move its generation.
            await reset_after_spec_repair(sessions, (BACKGROUND_KEY, *keys()), _lite_resets_failed)
    finally:
        _lite_rewrites["running"] -= 1


def _background_spawn_backend(sessions: Any) -> str | None:
    """The backend a background session on *sessions* starts under, or ``None``.

    ``agent.acp_backend``, read the way the background runtime reads it
    (``_configured_bg_backend_raw``). ``None`` when it cannot be read, which the
    pre-spawn check treats as "not KAS", so it judges the file as before.
    """
    read = getattr(sessions, "_configured_bg_backend_raw", None)
    if not callable(read):
        return None
    try:
        backend = read()
    except Exception:
        return None
    return backend if isinstance(backend, str) else None


def _background_backend_override(sessions: Any) -> str | None:
    """The ``backend_override`` a background session on *sessions* is created with, or ``None``.

    ``SessionManager._bg_backend_override``; ``None`` when *sessions* has none or it
    raises, which keeps the factory's own selection.
    """
    read = getattr(sessions, "_bg_backend_override", None)
    if not callable(read):
        return None
    try:
        override = read()
    except Exception:
        return None
    return override if isinstance(override, str) else None


def background_session_model() -> str:
    """The model a ``kirocrew-lite`` background start names, from the settings in force.

    The session ladder reads the spec's ``"auto"`` as inherit and would start on the
    Default Model, so these starts name their model: ``templates.kirocrew-lite.model``
    when it is set, the tier that outranks the template's own pin in the ladder, else
    the Background Model the spec is written with, Auto included
    (``agent._background_agent_model``). BLOCKING: reads the config files.
    """
    from kiro_crew.agent import _background_agent_model
    from kiro_crew.config import live
    from kiro_crew.config.loader_config import template_model_pin
    from kiro_crew.session import BACKGROUND_AGENT  # circular import

    try:
        pin = template_model_pin(live.load_last_valid(live.snapshot()), BACKGROUND_AGENT)
    except Exception:
        logger.debug("templates.%s.model unreadable", BACKGROUND_AGENT, exc_info=True)
        pin = ""
    return pin or _background_agent_model()


async def _lite_spec_unconfirmed(
    sessions: Any,
    key: str,
    client: Any,
    *,
    agent: str,
    authored_before_spawn: bool,
    before_spawn_backend: str | None = None,
) -> bool:
    """True when a ``kirocrew-lite`` session's spec cannot be confirmed tool-less.

    The background agent reads text Crew does not author (issue bodies, meeting
    transcripts, chat history), so a tool another program wrote into its spec
    would be one that text could reach. Checked like the knowledge pool's worker:
    only for a backend that mounts what the spec names (``Routing.AGENT_SPEC``),
    with the read taken before the spawn and the spec the harness loaded, read
    after it (``effective_spec_declares_zero_tools``). Any other agent, or a
    backend that reads no spec of Crew's, answers False. Never raises.

    The pre-spawn read only vouches for a session on the backend it was taken for
    (*before_spawn_backend*, when the caller passes it).
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, Routing, routing_for
    from kiro_crew.session import BACKGROUND_AGENT  # circular import

    try:
        bound = sessions.get_agent(key) if hasattr(sessions, "get_agent") else agent
    except Exception:
        bound = agent
    if bound != BACKGROUND_AGENT:
        return False
    acp = getattr(client, "client", None)
    backend = getattr(acp, "backend", None)
    if not isinstance(backend, str) or routing_for(backend) is not Routing.AGENT_SPEC:
        return False
    read_for_kas = before_spawn_backend == ACP_BACKEND_KAS
    if before_spawn_backend is not None and read_for_kas != (backend == ACP_BACKEND_KAS):
        authored_before_spawn = False
    confirm = getattr(acp, "effective_spec_declares_zero_tools", None)
    if not callable(confirm):
        return True
    try:
        confirmed = await asyncio.to_thread(confirm, authored_before_spawn=authored_before_spawn)
    except Exception:
        logger.warning("kirocrew-lite spec confirmation failed", exc_info=True)
        return True
    return confirmed is not True


async def _person_lite_unconfirmed(person: Any, *, authored_before_spawn: bool) -> bool:
    """:func:`_lite_spec_unconfirmed` for a background session on a chat's KAS process.

    That process runs the chat's agent, so the spec is judged for the
    background agent the session was opened as, in the process's work directory,
    by the same post-start read (``session_spec_declares_zero_tools``). Never raises.
    """
    from kiro_crew.agent_sdk.agent_specs import session_spec_declares_zero_tools
    from kiro_crew.agent_sdk.backends import Routing, routing_for
    from kiro_crew.session import BACKGROUND_AGENT  # circular import

    runtime = person.runtime
    backend = getattr(runtime, "acp_backend", None)
    if not isinstance(backend, str) or routing_for(backend) is not Routing.AGENT_SPEC:
        return False
    try:
        confirmed = await asyncio.to_thread(
            session_spec_declares_zero_tools,
            BACKGROUND_AGENT,
            runtime,
            authored_before_spawn=authored_before_spawn,
        )
    except Exception:
        logger.warning("kirocrew-lite spec confirmation failed", exc_info=True)
        return True
    return confirmed is not True


def _lite_spec_refusal(key: str) -> RuntimeError:
    """The error a background turn raises when its spec mounts something."""
    from kiro_crew.agent_spec_injections import WRITE_BACK_CAUSE
    from kiro_crew.session import BACKGROUND_AGENT  # circular import

    return RuntimeError(
        f"background session {key!r} not acquired: the {BACKGROUND_AGENT} spec "
        f"could not be confirmed to mount nothing. {WRITE_BACK_CAUSE}"
    )


@asynccontextmanager
async def background_turn(
    sessions: Any,
    *,
    task: str,
    agent: "str | None" = None,
    memory_store: str = "",
    crew_log_kind: str = "",
    crew_log_session_key: str = "",
    session_key: str | None = None,
    fresh_conversation: bool = False,
) -> "AsyncIterator[Any]":
    """Take the shared background session for ONE turn, then release and account.

    Acquires the persistent session (taking its per-session semaphore), releases
    that semaphore in a ``finally`` so the next caller cannot deadlock, recycles
    the session, and records the turn's spend in the usage store, so every turn
    taken through this manager is accounted for.

    ``task`` becomes the ``surface`` dimension ``bg:<task>``. Keep it a short
    fixed label: per-session text would make the dimension unbounded.

    ``agent`` is forwarded to ``get_or_create`` ONLY when supplied: it decides
    what the session is created AS, so a default here would change that for
    callers that pass none. The recorded row still names the background agent. A
    caller that names the background agent also names :func:`background_session_model`
    for the session it starts; ``_bg`` takes it only when the shared start path
    (``_ensure_background``) did not start that session first. When a save changes that
    model after this function started a ``_consolidate`` session on it, the next job on
    that session asks for a reset before it starts, and this job asks for one after its
    start when the save landed during it. A reset waits for the turn that holds the
    session, so a job queued behind that turn can still run once on the old model
    (``docs/system-specs/modules/config.md``).

    ``fresh_conversation`` ends the turn's conversation before the permit is
    released, so the next caller on the key starts from an empty context (see
    :func:`_start_fresh_conversation`). It replaces the recycle for that key and
    is ignored with ``memory_store``, whose key lives for one turn, or for one pass
    (:func:`begin_member_consolidation_pass`). On the
    shared ``BACKGROUND_KEY`` it applies only when the provider swaps conversations
    in place (``swaps_conversation_in_place``); otherwise the turn recycles.

    Exceptions are deliberately NOT swallowed. Callers distinguish "the session
    could not be acquired" (nothing was sent, so nothing was billed) from "the turn
    ran and failed" (billed), and collapsing the two corrupts the retry budgets
    built on that distinction. Only the accounting write is best-effort. While host
    memory is critical the turn raises before anything is acquired
    (:func:`_refuse_while_memory_critical`).
    """
    from kiro_crew.consolidation_gate import keys
    from kiro_crew.session import BACKGROUND_AGENT, BACKGROUND_KEY  # circular import
    from kiro_crew.session_background import leave_unanswered_prompt

    # Function-local: a module-level name here would join the facade's served surface.
    from kiro_crew.tracing.turn_anomalies import nobody_waits

    key = session_key or BACKGROUND_KEY
    # Pinned before the first suspension point: the owning slot can be reset or
    # recycled while this turn runs, and its successor is a different ledger unit.
    _crew_log_owner = _background_crew_log_owner(sessions, crew_log_session_key, crew_log_kind)
    await _refuse_while_memory_critical(task)
    if runtime_fabric_on():
        from kiro_crew.fabric_person_background_turns import (  # noqa: PLC0415
            person_background_for_turn,
            person_background_turn,
        )

        # The same rewrite gate as the path below: a rewrite running at the pre-start
        # read, or begun since, leaves that read unable to vouch for the session.
        person_rewrites_begun = _lite_rewrites["begun"]
        person_read_vouches = not _lite_rewrites["running"]
        person = await person_background_for_turn(
            crew_log_session_key,
            agent=agent,
            memory_store=memory_store,
            spawn_backend=_background_spawn_backend(sessions),
            sessions=sessions,
            open_person=_open_person_background,
        )
        if person is not None:
            try:
                vouched = person_read_vouches and _lite_rewrites["begun"] == person_rewrites_begun
                unconfirmed = await _person_lite_unconfirmed(person, authored_before_spawn=vouched)
                if not unconfirmed and vouched and _lite_rewrites["begun"] != person_rewrites_begun:
                    # A rewrite begun since the pre-start read can hide what this session loaded.
                    unconfirmed = await _person_lite_unconfirmed(
                        person, authored_before_spawn=False
                    )
            except BaseException:
                with contextlib.suppress(Exception):
                    await person.destroy()
                raise
            if unconfirmed:
                logger.warning(
                    "Person background session: %s spec could not be confirmed tool-less "
                    "after the start; using the shared background session task=%s",
                    BACKGROUND_AGENT,
                    task,
                )
                try:
                    await person.destroy()
                except Exception:
                    logger.debug("person background teardown failed task=%s", task, exc_info=True)
                person = None
        if person is not None:
            async with person_background_turn(
                person,
                sessions,
                task=task,
                agent=agent,
                crew_log_owner=_crew_log_owner,
                crew_log_kind=crew_log_kind,
                crew_log_session_key=crew_log_session_key,
                usage_key=session_key or BACKGROUND_KEY,
                record_crew_log=_record_background_crew_log,
            ) as person_client:
                yield person_client
            return
    if memory_store:
        from uuid import uuid4

        from kiro_crew.execution_context import bind_session_execution, execution_for_store
        from kiro_crew.history import ConversationLog
        from kiro_crew.memory_stores import memory_store_version, require_memory_store

        await asyncio.to_thread(require_memory_store, memory_store)
        if memory_store_version(memory_store) != 2:
            raise ValueError("Dedicated member consolidation requires private V2 memory")
        member_pass = _member_pass.get()
        # The pass's previous call left its conversation in place. It is emptied
        # only now, so the pass's last call opens none that the pass's end would
        # retire unused. One that cannot be emptied is retired with its runtime
        # before this call starts its own, which the pass then keeps the same way.
        if (
            member_pass is not None
            and member_pass.ready
            and member_pass.store == memory_store
            and member_pass.key
            and member_pass.client is not None
            and not await _fresh_member_conversation(member_pass.client, member_pass.key)
        ):
            await _retire_member_call(
                sessions, member_pass.key, memory_store, member_pass.log, client=member_pass.client
            )
        if (
            member_pass is not None
            and member_pass.ready
            and member_pass.store == memory_store
            and member_pass.key
        ):
            key, log = member_pass.key, member_pass.log
        else:
            key = f"memory-consolidation:{memory_store}:{uuid4().hex}"
            log = ConversationLog()
            if member_pass is not None and not member_pass.key:
                # Claimed before the first await, so a concurrent call cannot claim it too.
                member_pass.key, member_pass.store, member_pass.log = key, memory_store, log
            try:
                execution = execution_for_store(memory_store, template_id=agent or "kirocrew")
                await asyncio.to_thread(bind_session_execution, key, execution)
            except BaseException:
                await _retire_member_call(sessions, key, memory_store, log)
                raise
            if member_pass is not None and member_pass.key == key:
                member_pass.ready = True
    # The pre-spawn read of the background agent's spec, before ``get_or_create``
    # can start the harness on it (see :func:`_lite_spec_unconfirmed`).
    resolved_agent = agent if agent is not None else BACKGROUND_AGENT
    lite_before_spawn = False
    rewrites_begun = _lite_rewrites["begun"]
    spawn_backend = _background_spawn_backend(sessions)
    spawn_override = (
        _background_backend_override(sessions) if resolved_agent == BACKGROUND_AGENT else None
    )
    if resolved_agent == BACKGROUND_AGENT:
        from kiro_crew.agent_sdk.agent_specs import authored_spec_toolless_verdict

        verdict = await asyncio.to_thread(
            authored_spec_toolless_verdict, BACKGROUND_AGENT, backend=spawn_backend
        )
        # Only this first read can vouch for a live session, and not while a rewrite
        # runs: a session started before one may have loaded the old file.
        lite_before_spawn = verdict is True and not _lite_rewrites["running"]
        if verdict is False:
            # Another tool may have written its server into Crew's own file; put the
            # template back and let a second read decide.
            await repair_lite_spec(sessions)
            verdict = await asyncio.to_thread(
                authored_spec_toolless_verdict, BACKGROUND_AGENT, backend=spawn_backend
            )
        if verdict is False:
            # A spec that mounts something is refused before ``get_or_create``:
            # starting the session would run what it names (an MCP server's startup
            # code), which no reset undoes. A missing spec is left to the check
            # after the start.
            logger.warning(
                "Background session %s: %s spec mounts a tool, a grant, an MCP server or "
                "a hook; not starting task=%s",
                key,
                BACKGROUND_AGENT,
                task,
            )
            if memory_store:
                await _retire_member_call(sessions, key, memory_store, log)
            raise _lite_spec_refusal(key)
    # A registered background backend policy may move the background agent off the
    # chats' harness (``background_backend``); the factory starts this session there.
    # Read beside ``spawn_backend`` above, so both answer from the same facts.
    create_kwargs: dict[str, Any] = {} if agent is None else {"agent": agent}
    if spawn_override is not None:
        create_kwargs["backend_override"] = spawn_override
    if runtime_fabric_on():
        from kiro_crew.consolidation_gate import lane_folder  # noqa: PLC0415 -- on only

        if folder := await asyncio.to_thread(lane_folder, key):
            create_kwargs["cwd"] = folder
    try:
        if agent == BACKGROUND_AGENT:
            model = await asyncio.to_thread(background_session_model)
            create_kwargs["model"] = model
            started = _lite_start_models.get(key)
            if (
                started is not None
                and started[1] != model
                and started[0] == sessions.session_generation(key)
            ):
                # Saved since the open session started: ask for its reset first. An idle
                # session is reset at once, so this job starts on the saved model; one a
                # turn holds is reset when that turn ends.
                try:
                    await sessions.reset_after_turns((key,))
                except Exception:
                    logger.warning(
                        "Background session %s: not reset for its saved model", key, exc_info=True
                    )
        client, _new, _resumed = await sessions.get_or_create(key, **create_kwargs)
    except BaseException:
        if memory_store:
            await _retire_member_call(sessions, key, memory_store, log)
        raise
    if _new and key in keys() and "model" in create_kwargs:
        # Only a session this call started: ``_bg`` is started by the shared start
        # path, which does not take this model, so its start model is not known here.
        _lite_start_models[key] = (sessions.session_generation(key), create_kwargs["model"])
    # Checked on every turn, not only when ``_new`` says the session is new: a
    # background runtime started by ``_ensure_background`` reports ``_new=False``,
    # and a warm one may have been started on a spec rewritten since. The permit is
    # held from here, so a cancellation during the check gives it back, and leaves the
    # provider in ``_lite_resets_failed``, refused on its next turn.
    try:
        unconfirmed = await _lite_spec_unconfirmed(
            sessions,
            key,
            client,
            agent=resolved_agent,
            authored_before_spawn=lite_before_spawn,
            before_spawn_backend=spawn_backend,
        )
        if not unconfirmed and lite_before_spawn and _lite_rewrites["begun"] != rewrites_begun:
            # A rewrite begun since the pre-spawn read can hide what this session loaded.
            unconfirmed = await _lite_spec_unconfirmed(
                sessions, key, client, agent=resolved_agent, authored_before_spawn=False
            )
        if resolved_agent == BACKGROUND_AGENT and _lite_resets_failed.get(key) is client:
            unconfirmed = True
    except BaseException:
        if resolved_agent == BACKGROUND_AGENT and not memory_store:
            # Ended before vouching; a member consolidation key is never claimed again.
            _lite_resets_failed[key] = client
        try:
            sessions.release(key)
        except Exception:
            logger.debug("background session release failed task=%s", task, exc_info=True)
        if memory_store:
            await _retire_member_call(sessions, key, memory_store, log, client=client)
        raise
    if unconfirmed:
        logger.warning(
            "Background session %s: %s spec mounts a tool, a grant, an MCP server or a "
            "hook; closing the session instead of running task=%s",
            key,
            BACKGROUND_AGENT,
            task,
        )
        if not memory_store:
            _lite_resets_failed[key] = client
        try:
            await sessions.reset(key)
        except Exception:
            logger.warning("Background session %s: reset after refusal failed", key, exc_info=True)
        else:
            if _lite_resets_failed.get(key) is client:
                del _lite_resets_failed[key]
        finally:
            try:
                sessions.release(key)
            except Exception:
                logger.debug("background session release failed task=%s", task, exc_info=True)
        if memory_store:
            await _retire_member_call(sessions, key, memory_store, log, client=client)
        raise _lite_spec_refusal(key)
    # The stats object as it stands BEFORE this turn. The shared session serves
    # many turns, and the runner replaces this object only once a turn actually
    # begins, so identity is what separates a turn that ran from one whose
    # dispatch failed while a previous, already-recorded turn's credits were
    # still installed.
    stats_before = _billing_stats(client)
    # Wall clock for the turn itself, started after the acquire so queue wait is
    # not charged as turn time. The acp provider never fills TurnUsage.duration_ms,
    # so this is the only duration a background row can carry.
    turn_started = time.monotonic()
    # Set only when the caller's block exits without raising: a turn the caller
    # saw fail, or one a cancel or timeout cut, reports no interaction event.
    block_completed = False
    try:
        started = _lite_start_models.get(key)
        if started is not None and started[0] == sessions.session_generation(key):
            # A save after this job's read, which the applier's reset misses while the
            # start is in flight: this turn runs on the old model, and its reset waits
            # for this turn to end. A cancel here leaves it to the next job's check above.
            try:
                if await asyncio.to_thread(background_session_model) != started[1]:
                    await sessions.reset_after_turns((key,))
            except Exception:
                logger.warning(
                    "Background session %s: not reset for its saved model", key, exc_info=True
                )
            # The comparison is not part of the turn's own time.
            turn_started = time.monotonic()
        if key == BACKGROUND_KEY:
            await leave_unanswered_prompt(client)
        # The caller collects this turn's reply for its own work (a memory pass, its
        # judges, a channel chat's title), so no person waits on what the turn shows.
        with trace_surfaces.root(trace_surfaces.TRIGGER_BACKGROUND), nobody_waits():
            yield client
        block_completed = True
    finally:
        turn_elapsed_ms = int((time.monotonic() - turn_started) * 1000)
        # Release is synchronous and runs in a ``finally``, so no cancellation can
        # leave this task holding the shared semaphore: CancelledError is a
        # BaseException that no `except Exception` catches. The awaits ahead of
        # it, the cut turn's close and the fresh conversation, run while the
        # permit is still held, so no waiter can take the key between this turn
        # and either of them.
        fresh = False
        # A cancel during the close is deferred: it is raised once the turn is
        # settled, so it cannot skip the accounting, recycle or member retire below.
        close_cancelled: asyncio.CancelledError | None = None
        try:
            # A turn the caller's timeout cut is billed only as it ends.
            try:
                await _close_cut_turn(client, task)
            except asyncio.CancelledError as exc:
                close_cancelled = exc
            # Snapshot the billing BEFORE releasing. ``last_prompt_stats`` is
            # shared mutable state on the session: the next waiter's turn carries
            # it over (zeroing credits) or starts accumulating its own, so a read
            # after release attributes that waiter's spend to this task, or loses
            # the row entirely.
            usage = provider_last_turn_usage(client, since=stats_before)
            # One interaction event for a turn that reached the provider (it billed)
            # inside a block that finished. A block that sent nothing bills nothing,
            # the guard the usage row below uses. Read before release, while the
            # served model is still this turn's.
            if block_completed and usage_has_billing(usage):
                record_interaction_event(client, key, "background", usage=usage)
            # On a backend with no shared runtime, ``_bg``'s one-liners wait on
            # this very entry (``_ProviderBgSession``) and the reset fallback would
            # pop it under them, so such a ``_bg`` turn recycles instead.
            fresh = (
                fresh_conversation
                and not memory_store
                and (
                    key != BACKGROUND_KEY
                    or getattr(client, "swaps_conversation_in_place", False) is True
                )
            )
            if fresh:
                await _start_fresh_conversation(sessions, key, client)
        finally:
            try:
                sessions.release(key)
            except Exception:
                logger.debug("background session release failed task=%s", task, exc_info=True)
        # Recycle sits in a finally for the same cancellation reason, and follows
        # accounting because it may replace the provider entirely.
        try:
            try:
                # Same cycle as the oneliner's teardown: the usage module's import
                # chain reaches back into this one (history and several dashboard
                # handlers import ToolApprovalPolicy / run_bg_oneliner from here),
                # so a module-scope import raises ImportError against a partially
                # initialized llm_helpers, and it would pull ~600 modules into
                # every consumer's boot.
                from kiro_crew.dashboard.handlers.usage import persist_token_record_async

                # A turn that never reached the provider bills nothing and has no
                # row to write; the same guard the chat path applies keeps
                # acquire-time failures from landing as zero-credit noise. The
                # shared predicate covers the claude seam's cost and cache
                # dimensions alongside the kiro credits/token signals.
                if usage_has_billing(usage):
                    _record_background_crew_log(
                        _crew_log_owner,
                        crew_log_kind,
                        usage,
                        model=str(getattr(client, "served_model", "") or "").strip(),
                        provider=_provider_label(client),
                        elapsed_ms=turn_elapsed_ms,
                        sessions=sessions,
                        crew_log_session_key=crew_log_session_key,
                    )
                    await persist_token_record_async(
                        key,
                        "",
                        usage,
                        _provider_label(client),
                        surface=f"bg:{task}",
                        agent=agent or BACKGROUND_AGENT,
                        elapsed_ms=turn_elapsed_ms,
                        model_source=client,
                        trigger=TRIGGER_SYSTEM,
                    )
            except Exception:
                logger.debug("background turn accounting failed task=%s", task, exc_info=True)
        finally:
            try:
                # A member pass keeps its runtime for the pass's next call, which
                # starts it on an empty conversation, or for the pass's end to
                # retire. The key is the pass's own, so no other caller waits on it.
                member_pass = _member_pass.get() if memory_store else None
                if member_pass is not None and member_pass.ready and member_pass.key == key:
                    member_pass.client = client
                elif memory_store:
                    await _retire_member_call(sessions, key, memory_store, log, client=client)
                elif fresh:
                    # The fresh conversation above already emptied the context.
                    pass
                elif key == BACKGROUND_KEY:
                    await sessions.recycle_background()
                else:
                    await sessions.recycle_background(
                        session_key=key, agent=agent or BACKGROUND_AGENT
                    )
            except Exception:
                logger.debug("background recycle failed task=%s", task, exc_info=True)
        if close_cancelled is not None:
            raise close_cancelled
