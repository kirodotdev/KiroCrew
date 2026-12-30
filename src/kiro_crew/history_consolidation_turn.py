"""The model turn one history consolidation pass sends.

``_call_llm`` owns dedicated background-session acquisition, usage-pause admission,
billing classification, provider refusal mapping and JSON reply validation. The pass owner
keeps ``_facade_stream_and_collect_json`` as its direct patch path; this owner reads that
binding at call time so existing callers and tests keep the old import and patch surface.

Part of the ``kiro_crew.history_consolidation`` mirror family. This owner imports only the
span owner, which precedes it in the family's owner order.
"""

from __future__ import annotations

import contextlib
import sys as _sys
import time as _time
from typing import TYPE_CHECKING, Any

from kiro_crew.history_consolidation_span import (
    _ConsolidationNotDispatched,
    _ConsolidationReplyUnusable,
    _ConsolidationUsagePauseDeferred,
)
from kiro_crew.llm_helpers import ToolApprovalPolicy, background_turn

if TYPE_CHECKING:
    from kiro_crew.history_consolidation import HistoryConsolidator


def _pass_stream_and_collect_json(*args: Any, **kwargs: Any) -> Any:
    """Read the pass owner's historic patch seam at call time."""
    owner = _sys.modules["kiro_crew.history_consolidation_pass"]
    return owner._facade_stream_and_collect_json(*args, **kwargs)  # type: ignore[attr-defined]


async def _call_llm(
    self: HistoryConsolidator, prompt: str, *, memory_store: str = "", session_key: str = ""
) -> dict | None:
    """Call LLM for extraction via a dedicated, idle-expirable session.

    Returns the parsed JSON dict, or ``None`` when the turn raised after the
    prompt was sent.

    Raises :class:`_ConsolidationUsagePauseDeferred` when the configured threshold
    hold starts before this call dispatches. The caller keeps the work pending and
    records no environment failure.

    Raises :class:`_ConsolidationNotDispatched` when the turn spent nothing: the
    prompt never reached the provider at all — no session manager, or the
    background session could not be acquired because kiro-cli is missing, not
    logged in, or failing to start — or the provider sent back no text and
    billed nothing, as a throttled provider does once its own retries run out,
    or the turn failed with ``AcpAuthRequired`` because the login lapsed, or
    the provider refused it for a spent allowance or a rate limit (the error's
    ``usage_limit`` or ``throttle`` tag) before any text streamed.
    Billing that reads zero counts as nothing only on a provider whose
    ``reports_turn_usage`` is True; elsewhere an empty reply is charged.
    That case is signalled separately rather than folded into ``None``
    because the two cost different things: a spent turn costs money and must
    consume the caller's retry budget, while a turn that spent nothing must
    not, or a broken host or a throttled provider would abandon spans no model
    read. An exception (rather than a flag beside the result) is used so a
    caller cannot silently drop the distinction.

    Raises :class:`_ConsolidationReplyUnusable` when the provider answered
    without a usable JSON object; the caller charges it like ``None``.

    Once ``stream_and_collect_json`` is entered the prompt counts as sent: a
    failure inside it may still have been billed, so it returns ``None`` and is
    charged rather than risk an unbounded retry loop over real spend. The
    exceptions are ``AcpAuthRequired`` and an error tagged ``connection_failure``
    raised before any text streamed, on a backend that reports usage and shows
    none billed: a signed-out kiro-cli, or a host with no network path to the
    provider, ran no model.
    """
    if not self._sessions:
        self._logger.warning("LLM consolidation skipped — no session manager")
        raise _ConsolidationNotDispatched("no session manager")
    from kiro_crew import usage_limit_pause as _ulp  # lazy: not a facade name

    _ulp.refuse_while_held(_ConsolidationNotDispatched)
    if _ulp.threshold_hold_until() is not None:
        raise _ConsolidationUsagePauseDeferred("usage pause is in force")

    # Timing instrumentation measures both dedicated-session acquisition and
    # the LLM turn. Logged at DEBUG:
    # silent in normal operation, surfaced only when log_level is raised
    # to investigate a consolidation stall.
    # A refused start of the shared session is host-wide, so it starts one wait for
    # the whole process instead of one attempt per waiting session. A member
    # store's pass runs on its own session: it neither starts the wait nor waits.
    shared = not memory_store
    gate: Any = contextlib.nullcontext()
    if shared:
        gate = getattr(self, "_shared_session_lock", None) or contextlib.nullcontext()
    t_start = _time.monotonic()
    async with contextlib.AsyncExitStack() as stack:
        async with gate:
            if shared and _time.monotonic() < getattr(self, "_shared_session_wait_until", 0.0):
                self._logger.debug(
                    "Consolidation skipped its dedicated session: a start was refused "
                    "less than one backoff window ago"
                )
                raise _ConsolidationNotDispatched("background session unavailable")
            try:
                from kiro_crew.session import CONSOLIDATE_KEY

                client = await stack.enter_async_context(
                    background_turn(
                        self._sessions,
                        task="consolidation",
                        agent="kirocrew-lite",
                        session_key=CONSOLIDATE_KEY,
                        # Every job starts on an empty conversation of the same warm
                        # runtime, so no job's request carries an earlier job's text.
                        fresh_conversation=True,
                        # This turn is spent on ONE session's transcript, so its
                        # cost belongs in that session's log even though the user
                        # never asked for it. Callers that pass no key -- skill
                        # detection, the dedupe and merge judges -- are not charged
                        # to a single session and record nothing.
                        crew_log_kind="memory_consolidation",
                        crew_log_session_key=session_key,
                        **({"memory_store": memory_store} if memory_store else {}),
                    )
                )
            except Exception as exc:
                if shared:
                    self._shared_session_wait_until = _time.monotonic() + getattr(
                        self, "_shared_session_wait_secs", 0.0
                    )
                self._logger.warning(
                    "Consolidation could not acquire its dedicated session "
                    "after %.1fs — nothing was sent",
                    _time.monotonic() - t_start,
                    exc_info=True,
                )
                raise _ConsolidationNotDispatched("background session unavailable") from exc
        t_acquired = _time.monotonic()
        wait_s = t_acquired - t_start
        # Function-local: a module-level name here would join the facade's served surface.
        from kiro_crew.llm_helpers import (
            _billing_stats,
            provider_last_turn_usage,
            usage_has_billing,
        )

        stats_before = _billing_stats(client)
        reply: list[str] = []
        # Reject all tools: this is a text/JSON-only generation turn. kiro
        # scopes the kirocrew-lite session to tools:[] via set_mode, but the
        # Claude Code backend skips set_mode and injects the full
        # kirocrew-core/cron toolset — without REJECT_ALL a background
        # consolidation turn could fire side-effecting tools (send_message,
        # learn_add, spawn_run). REJECT_ALL keeps both providers tool-free.
        try:
            result = await _pass_stream_and_collect_json(
                client,
                prompt,
                approval_policy=ToolApprovalPolicy.REJECT_ALL,
                on_chunk=reply.append,
                model_fallback=True,
                # History ABOUT a session: a path in it is quoted, never an
                # attachment, so no readable file may become an image block.
                allow_image=False,
            )
        except Exception as exc:
            # A signed-out kiro-cli runs no model and clears on the next login, so
            # an overnight lapse must not spend the attempt cap. Only when nothing
            # streamed and a usage-reporting backend shows no billing on any
            # attempt: absent metering proves nothing, so that turn is charged.
            # Matched by class name: the ACP exception type lives behind the
            # agent-SDK import boundary, which application code may not cross
            # (the same handle as ``_is_auth_required`` in dashboard/chat_threads.py).
            # A dropped network path is the same: a Mac's DarkWake runs the timers
            # with no usable network, so a night of sleep would otherwise spend
            # every attempt on turns that never reached the provider. Only the
            # ``connection_failure`` tag counts, set from the raw frame; a 5xx
            # the provider answered with is still charged.
            signed_out = type(exc).__name__ == "AcpAuthRequired"
            unreachable = getattr(exc, "connection_failure", None) is True
            # A spent allowance (an overage or usage limit) or a rate limit is the
            # provider refusing the request, not the span failing: the same span
            # succeeds once the limit lifts. Backed off without charging the
            # attempt cap, so a long quota outage abandons no span. Read from the
            # tags ``acp.transport_errors._raise_acp_error`` sets from the frame.
            refused_for_quota = (
                getattr(exc, "usage_limit", None) is True or getattr(exc, "throttle", None) is True
            )
            if refused_for_quota and not reply:
                await _ulp.record_hold(exc)
                self._logger.warning(
                    "LLM consolidation turn refused by the provider's quota or rate "
                    "limit after %.1fs",
                    _time.monotonic() - t_start,
                )
                raise _ConsolidationNotDispatched("provider quota or rate limit") from exc
            if (
                (signed_out or unreachable)
                and not reply
                and getattr(client, "reports_turn_usage", False) is True
                and not usage_has_billing(
                    provider_last_turn_usage(client, since=stats_before, consume=False)
                )
            ):
                if signed_out:
                    self._logger.warning(
                        "LLM consolidation turn needs a kiro-cli login after %.1fs",
                        _time.monotonic() - t_start,
                    )
                    raise _ConsolidationNotDispatched("kiro-cli not logged in") from exc
                self._logger.warning(
                    "LLM consolidation turn could not reach the model backend after %.1fs",
                    _time.monotonic() - t_start,
                )
                raise _ConsolidationNotDispatched("model backend unreachable") from exc
            # The model and the prompt size are the two facts a context-window
            # overflow or a 429 is diagnosed from.
            self._logger.warning(
                "LLM consolidation turn failed after %.1fs (model=%s prompt_chars=%d)",
                _time.monotonic() - t_start,
                str(getattr(client, "served_model", "") or "") or "unknown",
                len(prompt),
                exc_info=True,
            )
            return None
        if shared:
            # The shared session ran a turn to its end, so it can start: end its wait.
            # A member's turn proves nothing about it and leaves the wait alone.
            self._shared_session_wait_until = 0.0
        turn_s = _time.monotonic() - t_acquired
        self._logger.debug(
            "Consolidation LLM turn: wait=%.1fs turn=%.1fs total=%.1fs ok=%s",
            wait_s,
            turn_s,
            _time.monotonic() - t_start,
            result is not None,
        )
        # A parsed ``{}`` is an answer, not a missing one: the prefs-only prompt
        # tells the model to omit every unchanged key, so the caller decides it.
        if result is not None:
            return result
        text = "".join(reply)
        if not text.strip():
            # background_turn records this total after the turn, so it is read uncleared.
            turn_usage = provider_last_turn_usage(client, since=stats_before, consume=False)
            # Zero usage proves nothing billed only on a backend that reports usage at all.
            reports_usage = getattr(client, "reports_turn_usage", False) is True
            if reports_usage and not usage_has_billing(turn_usage):
                raise _ConsolidationNotDispatched("provider returned no output")
            raise _ConsolidationReplyUnusable("empty reply")
        closing = "" if text.rstrip().endswith("}") else ", no closing brace"
        reason = f"unparsable reply ({len(text)} chars{closing})"
        # The reply may quote the user's chat, credentials included, so none of it is logged.
        self._logger.warning(
            "LLM consolidation reply held no usable JSON object (model=%s prompt_chars=%d): %s",
            str(getattr(client, "served_model", "") or "") or "unknown",
            len(prompt),
            reason,
        )
        raise _ConsolidationReplyUnusable(reason)
    # Reached only if the exit stack suppresses an exception. The prompt was
    # already sent by then, so the turn may have been billed: report it as a
    # spent-but-unusable result rather than a non-dispatch, which would hand
    # the caller a free retry it has not earned.
    return None
