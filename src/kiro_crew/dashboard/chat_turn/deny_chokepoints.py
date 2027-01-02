"""Answering a dashboard turn's permission request with a rejection: redacted deny rows, the
security-event audit before the wire, and the bounded in-band steer of the reason."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.constants import STEER_NOTICE_BOUND_SECS
from kiro_crew.dashboard.state import (
    DENY_CAUSE_HOOK_ERROR,
    DENY_CAUSE_INVALID_NAME,
    DENY_CAUSE_POLICY,
    REFUSAL_INBAND_RECOVERY_PREFIX,
    build_refusal_steer_notice,
)
from kiro_crew.deny_guidance import (
    DENY_CLASS_AWS_CREDENTIAL,
    DENY_CLASS_SSO_CREDENTIAL,
    classify_deny,
    resolve_credential_tool_hint,
)
from kiro_crew.deny_notice import (
    DENY_CAUSE_CHECK_FAILED,
    DENY_CAUSE_HOOK_BLOCK,
    DENY_CAUSE_TURN_ENDED,
    HostSaid,
    host_reject_kwargs,
    told_cause,
)
from kiro_crew.messaging.dispatch import is_shared_session_key
from kiro_crew.slack.turn_requester import end_goal_checkin
from kiro_crew.tool_row_prefix import tool_row

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        logger,
        redact_credentials,
        redact_exfiltration_urls,
        sel,
    )
    from kiro_crew.dashboard.chat_turn.cron_fork_offer import _cron_hook_fork_offer_meta
    from kiro_crew.dashboard.chat_turn.tool_approval import _pre_tool_block_reason
    from kiro_crew.dashboard.chat_turn.tool_rows import _tool_meta
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _redact_display_text(text: str) -> str:
    """Redact model-authored display text for an external surface.

    ``event.title`` prefers the model's own ``description`` field
    (``_select_tool_title``), so any surface it reaches — a transcript row that
    is broadcast to the dashboard AND persisted to the ConversationLog, or a
    SEL audit ``tool_name`` — must see it only through this helper. Both
    redactors return their input unchanged when nothing matches, so clean
    titles pass through byte-identical.
    """
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return text


def _redacted_hook_block(event: Any, pre_hook_results: Any) -> tuple[str, str]:
    """Build a redacted ``(tool title, hook reason)`` recovery entry."""
    return (
        _redact_display_text(event.title),
        _redact_display_text(_pre_tool_block_reason(pre_hook_results)),
    )


def _pre_tool_block_hook_name(pre_hook_results: Any) -> str:
    """The name of the hook whose reason :func:`_pre_tool_block_reason` returns, or ``""``.

    The ``BLOCKED:<hook name>:<reason>`` marker's middle field. ``system`` is the
    gateway's own marker (a hook set that could not be read), not a hook anyone
    named, so it answers ``""``. A hook that a deny rule or governance refused to
    RUN is marked ``system`` too (``turn_spec_hooks``): there the policy is the
    cause, and its notice keeps the rule id and remediation. Owner text: the
    caller redacts and caps it.
    """
    if isinstance(pre_hook_results, list):
        for result in pre_hook_results:
            if isinstance(result, str) and result.startswith("BLOCKED:"):
                parts = result.split(":", 2)
                if len(parts) == 3 and parts[2].strip():
                    name = parts[1].strip()
                    return "" if name == "system" else name
    return ""


def _marker_cause(marker: str) -> str:
    """Why one ``BLOCKED:`` marker refused: a hook that crashed or timed out (a ``HostSaid``)
    and hooks that could not be read gave no verdict."""
    _, name, words = marker.split(":", 2)
    own = isinstance(marker, HostSaid) or name.strip() != "system"
    return told_cause(marker if own else words.strip())


def _deciding_marker(pre_hook_results: Any) -> str:
    """The one marker a refusal is told from, or ``""``: every hook runs, so a verdict goes
    before a check that gave none. Name, words and cause all come from it."""
    marks = [
        m
        for m in (pre_hook_results if isinstance(pre_hook_results, list) else [])
        if isinstance(m, str) and m.startswith("BLOCKED:") and "".join(m.split(":", 2)[2:]).strip()
    ]
    judged = (m for m in marks if _marker_cause(m) == DENY_CAUSE_POLICY)
    return next(judged, marks[0] if marks else "")


#: Longest hook name a notice quotes. The name is owner text on its way into a
#: sentence written in Kiro Crew's voice, so it is kept to one short line.
_HOOK_NAME_MAX = 80


def _redacted_hook_name(pre_hook_results: Any) -> str:
    """The blocking hook's name for the notice: redacted, one line, at most 80 characters."""
    name = _redact_display_text(_pre_tool_block_hook_name(pre_hook_results))
    name = " ".join("".join(ch if ch.isprintable() else " " for ch in name).split())
    return name if len(name) <= _HOOK_NAME_MAX else name[: _HOOK_NAME_MAX - 1] + "…"


#: What the model is told of a PreToolUse hook's refusal in a session others read, in place of
#: the hook's name and words: a later reply could repeat those to them.
_WITHHELD_HOOK_NAME = "name withheld"
#: One text per cause: the recovery looks a refusal's cause up by its title and reason.
_WITHHELD_HOOK_REASON = {
    cause: f"{what} kept out of this chat, because other people read it. The owner "
    "finds it in the dashboard's activity feed or the gateway log"
    for cause, what in (
        (DENY_CAUSE_HOOK_BLOCK, "the hook's reason is"),
        (DENY_CAUSE_HOOK_ERROR, "the hook's error is"),
        (DENY_CAUSE_CHECK_FAILED, "what failed is"),
        (DENY_CAUSE_POLICY, "the rule is"),
    )
}


#: Upper bound on any in-band steer-notice write. The notice is best-effort,
#: but the AWAIT must not be: every deny path runs reject_tool + a SEL audit
#: write after :func:`_steer_policy_notice`, and unbounded, a backpressured ACP
#: stdin could hold the await until the turn deadline cancelled the coroutine —
#: skipping both. Sized to a pipe write with margin, far below the 60s approval
#: reporting margin, and applied inside the helper so every caller inherits it.
_STEER_NOTICE_BOUND_SECS = STEER_NOTICE_BOUND_SECS


async def _steer_repeat_loop_notice(client: Any, notice: str, slot: Any = None) -> bool:
    """Steer a host notice (a repeat-loop notice, pinned memory) into the running turn.

    Best-effort and bounded. Same capability gate and bound as
    :func:`_steer_policy_notice`, but the notice is advice, not a deny correction:
    it never joins the turn's refusal ledger, so an unconfirmed one cannot schedule
    a recovery continuation. Crew writes the text, so it goes as automation.
    A notice that names the call (the repeat-loop warning, the shell parse hint)
    passes *slot*: that turn stops being a Bot's own check-in before it goes. Lessons and pinned memory are
    content the turn's own prompt carried, so they pass none.
    """
    if not notice or not getattr(client, "supports_refusal_steer", False):
        return False
    end_goal_checkin(slot)
    try:
        sent = await asyncio.wait_for(
            client.steer(notice, origin=STEER_ORIGIN_AUTOMATION), timeout=_STEER_NOTICE_BOUND_SECS
        )
    except Exception:
        logger.debug("repeat-loop steer failed", exc_info=True)
        return False
    return sent is not False


#: Deny classes a credential-vending MCP server can actually resolve. Only these
#: justify the capability-manager lookup: the hint is appended for them alone, so
#: probing on any other refusal would spend a subprocess to produce a string
#: nothing reads.
_CREDENTIAL_HINT_CLASSES = frozenset({DENY_CLASS_AWS_CREDENTIAL, DENY_CLASS_SSO_CREDENTIAL})


async def _credential_tool_hint_for(reason: str, cause: str, subject: str = "") -> str:
    """The host's credential-vendor hint, when *reason* is a refusal it can answer.

    Gated on the class rather than resolved unconditionally because the lookup
    shells out to the edition's package manager. A refusal is already a bad moment
    to add latency to, and for every non-credential class the result would be
    discarded by :func:`build_refusal_steer_notice` anyway.
    """
    if cause != DENY_CAUSE_POLICY:
        return ""
    if classify_deny(reason, subject) not in _CREDENTIAL_HINT_CLASSES:
        return ""
    return await resolve_credential_tool_hint()


async def _steer_policy_notice(
    client: Any,
    title: str,
    reason: str,
    notices: list[str],
    slot: Any = None,
    state: Any = None,
    *,
    cause: str = DENY_CAUSE_POLICY,
    hook_name: str = "",
    reason_sent: bool = False,
    checkin_slot: Any = None,
) -> bool:
    """Hand a deny reason to the model IN-BAND, before the rejection is answered.

    Must be called while the ``session/request_permission`` is still unanswered.
    That ordering is the whole mechanism: the turn is provably in flight (the
    backend is blocked on our response), so ``_session/steer`` is queued instead
    of dropped, and the backend folds it in at the next model-inference boundary
    — the one right after the rejected tool resolves. The model reads the real
    reason inside the SAME turn, so the fallback recovery continuation (a second
    billed turn) is not needed.

    Opt-in by positive capability, never by harness identity: a backend outside
    ``ACP_BACKENDS_STEER`` has no ``_session/steer``, reports
    ``supports_refusal_steer`` False, and keeps the recovery-continuation
    behaviour unchanged. That includes codex, whose user steer travels on
    ``_session/steering`` but whose approval answer discards it with the turn.
    ``getattr`` guards the attribute because the reject paths also run
    against minimal test doubles.

    Appends the notice to *notices* (the turn's pending list, settled later by the
    ``steering_consumed`` echo) and returns whether it was written. Best-effort:
    steering is an optimisation on top of a fallback that still works, so a
    failure here must never turn a clean policy block into a turn error.

    *cause* picks the notice's cause-specific wording; see
    :func:`build_refusal_steer_notice`. Every deny path that reaches a model runs
    through here, so a new one states its cause rather than inheriting "policy".
    *hook_name* names the PreToolUse hook that blocked the call (already redacted):
    the notice then names that hook instead of a Kiro Crew safety policy, and no
    remediation or credential hint is guessed from the hook's own words.
    *reason_sent* is True when the reject that follows carries
    :func:`~kiro_crew.deny_notice.host_reject_kwargs`'s reason (KAS), so the
    notice does not call that tool result generic.
    The notice names the call (its title, the tool's own arguments), so the turn on
    *slot*, or on *checkin_slot* for a caller that withholds *slot* from the display
    row, stops being a Bot's own check-in before it goes.
    """
    if not getattr(client, "supports_refusal_steer", False):
        return False
    if not hook_name:
        cause = told_cause(reason, cause)  # the card's summary line reads it too
    notice = build_refusal_steer_notice(
        title,
        reason,
        cause=cause,
        credential_tool_hint=(
            "" if hook_name else await _credential_tool_hint_for(reason, cause, title)
        ),
        hook_name=hook_name,
        reason_sent=reason_sent,
    )
    if not notice:
        return False
    end_goal_checkin(slot if slot is not None else checkin_slot)
    try:
        # BOUNDED: every deny path runs reject_tool + a SEL audit write after
        # this helper, and an unbounded await on a backpressured ACP stdin
        # could ride until the turn deadline cancelled the coroutine — skipping
        # both, so the UI would read rejected while the wire and the audit
        # trail never heard about it. Bounding HERE makes every caller inherit
        # the guard instead of each deny site re-discovering it.
        # asyncio.TimeoutError is an Exception, so the handler below already
        # treats expiry as the ordinary best-effort failure it is.
        sent = await asyncio.wait_for(
            client.steer(notice, origin=STEER_ORIGIN_AUTOMATION), timeout=_STEER_NOTICE_BOUND_SECS
        )
    except Exception:
        logger.debug("policy-notice steer failed; falling back to recovery turn", exc_info=True)
        return False
    if not sent:
        return False
    notices.append(notice)
    # Display-only row, appended ONLY once the steer is actually on the wire: it
    # tells the person a policy blocked the call and why, rendered by the shared
    # blocked-tool card. Nothing is
    # queued and no turn is dispatched (the agent already has the reason), which
    # is why the marker's own copy does not claim a recovery. Appending it when
    # the steer had NOT been written would assert an explanation the model never
    # received. Best-effort for the same reason as the steer itself.
    if slot is not None:
        try:
            # The cause rides the MARKER line, following the
            # HOOK_HALTED_RECOVERY_PREFIX precedent (`… #<depth>`): the card's
            # always-visible summary has to name the right cause. Rendering one
            # "safety policy blocked the call" line for every cause would tell the
            # person to go audit a security rule that does not exist — the same
            # cause-blind wording the model is spared, left in place for the human.
            shown = DENY_CAUSE_HOOK_BLOCK if hook_name else cause
            slot.append(
                "inject",
                f"{REFUSAL_INBAND_RECOVERY_PREFIX} {shown}\n{notice}",
                "msg msg-inject",
            )
            if state is not None:
                state.push_slots_update()
        except Exception:
            logger.debug("policy-notice display row failed", exc_info=True)
    return True


async def _reject_attributed(
    client: Any, request_id: Any, *, attribution: str, reason: str = ""
) -> None:
    """Answer a permission request with a rejection whose attribution is stated.

    kiro-cli tells the model "User denied tool execution" for EVERY rejection,
    which is false for a host deny. Outside the ``_reject_*`` helpers above,
    every answer site in this module goes through here and must say how the
    model learns the real cause: ``"steered"`` when a ``_steer_policy_notice``
    precedes this answer on every path, or ``"exempt: <why>"`` when the generic
    message is TRUE on the path left unsteered (a provenance-gated steer names
    the branch it leaves alone). Keyword-only and required, so a new site that
    omits it is a mypy error; test_refusal_inband_notice.py checks the value.

    *reason* is what the person typed with an interactive rejection, or Crew's
    own :func:`~kiro_crew.deny_notice.host_reject_reason` for a host
    auto-decline, passed on only when given, and only by a caller whose event
    takes one (``AcpEvent.takes_rejection_reason``): no other provider accepts it.
    """
    await client.reject_tool(request_id, **({"reason": reason} if reason else {}))


async def _reject_after_cancel(turn: _ChatTurn, event: Any) -> None:
    """Mirror ACP's late permission answer for a provider that still yields the request."""
    sel().log_tool_invocation(
        session_key=turn.session_key,
        agent=turn.slot.agent or "kirocrew",
        source="dashboard",
        tool_name="approval_cancel",
        tool_kind="permission",
        outcome="rejected_on_cancel",
        request_id=event.request_id,
    )
    await _reject_attributed(
        turn.client,
        event.request_id,
        attribution="exempt: prompt already cancelled",
        reason=host_reject_kwargs(
            event, "the turn was already cancelled", cause=DENY_CAUSE_TURN_ENDED
        ).get("reason", ""),
    )


async def _reject_hook_blocked(
    client: Any,
    slot: Any,
    event: Any,
    *,
    session_key: str,
    pre_hook_results: Any,
    refusal_reasons: list[tuple[str, str]],
    refusal_notices: list[str] | None,
    metadata: dict | None = None,
    refusal_causes: dict[tuple[str, str], str] | None = None,
    turn: Any = None,
) -> None:
    """Deny a tool a PreToolUse hook blocked, and record WHY for the model.

    Five things have to happen together: reject the call, show the user a blocked
    row, audit the denial, tell the model the reason in-band, and append that
    reason to ``refusal_reasons`` so the fallback recovery nudge can carry it when
    the in-band notice could not be delivered. Doing the first three without the
    last two is the defect this fixes — the turn dies silently and the model
    stalls with no reason to adapt to, while every other signal looks correct.
    They live here rather than at each permission path so a path added later
    cannot deny by omission.

    ``refusal_notices`` is the turn's pending in-band notice list; omitted (None)
    means the caller wants the fallback-only behaviour, which is what the direct
    unit tests of this helper exercise.

    *turn*, the chat turn the call belongs to, lets the blocked row carry a cron
    tab's Fork offer (``cron_fork_offer._cron_hook_fork_offer_meta``); omitted, the
    row carries none.
    """
    # event.title prefers the model's own `description` field (_select_tool_title),
    # so it is LLM-controlled display text. Redact once up front and use that
    # everywhere: the row is broadcast to the dashboard AND persisted to the
    # ConversationLog, and the sibling reject path (_safe_reject_title) redacts for
    # both that row and the audit.
    marker = _deciding_marker(pre_hook_results)
    title, reason = _redacted_hook_block(event, [marker])
    hook_name = _redacted_hook_name([marker])
    cause = _marker_cause(marker) if marker else DENY_CAUSE_POLICY
    if hook_name and cause != DENY_CAUSE_POLICY:
        reason, hook_name = f"{hook_name}: {reason}", ""
    # The recovery continuation, the only channel on a harness without a refusal
    # steer, names the hook too (``build_refusal_recovery_prompt``).
    told = DENY_CAUSE_HOOK_BLOCK if hook_name else cause
    if is_shared_session_key(session_key):
        # A cause with no text of its own still gets the call answered.
        unknown = _WITHHELD_HOOK_REASON[DENY_CAUSE_CHECK_FAILED]
        reason = _WITHHELD_HOOK_REASON.get(told, unknown)
        hook_name = _WITHHELD_HOOK_NAME if hook_name else ""
    # Audit FIRST, before any wire I/O for this decision: the steer and the
    # rejection both await the ACP pipe, and a backend that stops reading stdin
    # blocks those awaits until the turn deadline cancels this coroutine — an
    # SEL write sequenced after them never runs. Record the decision, then
    # attempt delivery.
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=title,
        tool_kind=event.tool_kind,
        outcome="hook_blocked",
        request_id=event.request_id,
        metadata=metadata,
    )
    # BEFORE reject_tool: the unanswered permission request is what proves the
    # turn is still in flight, so the steer is queued rather than dropped.
    reject_kwargs = host_reject_kwargs(event, reason, cause=cause, hook_name=hook_name)
    if refusal_notices is not None:
        await _steer_policy_notice(
            client,
            title,
            reason,
            refusal_notices,
            slot,
            cause=cause,
            hook_name=hook_name,
            reason_sent=bool(reject_kwargs),
        )
    await client.reject_tool(event.request_id, **reject_kwargs)
    slot.append(
        "tool",
        tool_row("refused", f"{title} (hook blocked)"),
        "msg msg-tool",
        meta=(
            _tool_meta(event, refusal=True)
            if turn is None
            else _cron_hook_fork_offer_meta(turn, pre_hook_results, _tool_meta(event, refusal=True))
        ),
    )
    refusal_reasons.append((title, reason))
    if told != DENY_CAUSE_POLICY and refusal_causes is not None:
        refusal_causes[(title, reason)] = told


async def _reject_invalid_tool(
    client: Any,
    slot: Any,
    event: Any,
    *,
    session_key: str,
    error: Exception,
    refusal_reasons: list[tuple[str, str]],
    refusal_notices: list[str] | None,
    state: Any = None,
    metadata: dict | None = None,
) -> None:
    """Deny a tool whose display name failed validation, on redacted surfaces.

    Reject, blocked row, audit, the in-band notice, and the fallback entry live
    together so a permission path added later cannot deny by omission: the title
    is redacted once here and used for the transcript row (broadcast to the
    dashboard AND persisted to the ConversationLog), the audit ``tool_name``, and
    the notice. The validation *error* needs no redaction —
    ``_validate_tool_name`` raises only fixed messages that never echo the
    offending name.

    This is the deny the model can actually FIX: the rejected name is its own
    output, so being told which validation failed lets it reissue the call inside
    the same turn. Without that it reads kiro-cli's "User denied tool execution",
    concludes the person refused the action, and abandons a call nobody objected
    to.

    ``refusal_notices`` is REQUIRED and may be ``None`` for fallback-only callers.
    Required rather than defaulted because an omitted notice list is invisible at
    the call site and silently restores the pre-notice behaviour — which is
    exactly the by-omission gap this change set out to close, and which a default
    would let a future call site re-open while compiling and passing tests.
    """
    title = _redact_display_text(event.title)
    _reason = str(error)
    # Audit FIRST, before any wire I/O for this decision (see
    # _reject_hook_blocked): a stalled ACP reader cancels this coroutine at the
    # turn deadline, and an SEL write sequenced after the awaits never runs.
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=title,
        tool_kind=event.tool_kind,
        outcome="denied",
        request_id=event.request_id,
        error=f"validation_failed: {error}",
        metadata=metadata,
    )
    # BEFORE reject_tool: the unanswered permission request is what proves the
    # turn is still in flight, so the steer is queued rather than dropped.
    reject_kwargs = host_reject_kwargs(event, _reason, cause=DENY_CAUSE_INVALID_NAME)
    if refusal_notices is not None:
        await _steer_policy_notice(
            client,
            title,
            _reason,
            refusal_notices,
            slot,
            state,
            cause=DENY_CAUSE_INVALID_NAME,
            reason_sent=bool(reject_kwargs),
        )
    await client.reject_tool(event.request_id, **reject_kwargs)
    slot.append(
        "tool",
        tool_row("refused", f"{title} (invalid: {error})"),
        "msg msg-tool",
        meta=_tool_meta(event, refusal=True),
    )
    # The fallback's input. Without this entry a harness with no steer — or a
    # steer that was never folded in — leaves this deny with NO channel to the
    # model at all, while the policy path still gets its continuation. The
    # in-band notice is the primary path, never the only one.
    refusal_reasons.append((title, HostSaid(_reason, DENY_CAUSE_INVALID_NAME)))


async def _reject_hook_error(
    client: Any,
    slot: Any,
    event: Any,
    *,
    session_key: str,
    error: str,
    refusal_reasons: list[tuple[str, str]],
    refusal_notices: list[str] | None,
    state: Any = None,
    metadata: dict | None = None,
) -> None:
    """Deny a tool whose PreToolUse hook fire raised, on redacted surfaces.

    Same chokepoint shape as :func:`_reject_invalid_tool`, including the same
    REQUIRED ``refusal_notices`` for the same reason: the model-authored title is
    redacted once and reaches the blocked row, the audit, the in-band notice and
    the fallback entry only in that form. *error* is the hook exception text;
    hooks are fired with the tool name and parsed input, so an exception that
    wraps its inputs can carry model-authored text — redact it before the audit
    AND before it reaches the model.

    The notice matters most here because nothing judged the call: a hook faulted
    while deciding it. Left with kiro-cli's "User denied tool execution" the model
    infers a refusal that never happened and routes around an action that was
    never actually denied.
    """
    title = _redact_display_text(event.title)
    _safe_error = _redact_display_text(error)
    # Audit FIRST, before any wire I/O for this decision (see
    # _reject_hook_blocked): a stalled ACP reader cancels this coroutine at the
    # turn deadline, and an SEL write sequenced after the awaits never runs.
    sel().log_tool_invocation(
        session_key=session_key,
        agent=slot.agent or "kirocrew",
        source="dashboard",
        tool_name=title,
        tool_kind=event.tool_kind,
        outcome="hook_error",
        request_id=event.request_id,
        error=_safe_error,
        metadata=metadata,
    )
    if is_shared_session_key(session_key):
        _safe_error = _WITHHELD_HOOK_REASON[DENY_CAUSE_HOOK_ERROR]
    # BEFORE reject_tool, for the same in-flight-turn reason as the sibling paths.
    reject_kwargs = host_reject_kwargs(event, _safe_error, cause=DENY_CAUSE_HOOK_ERROR)
    if refusal_notices is not None:
        await _steer_policy_notice(
            client,
            title,
            _safe_error,
            refusal_notices,
            slot,
            state,
            cause=DENY_CAUSE_HOOK_ERROR,
            reason_sent=bool(reject_kwargs),
        )
    await client.reject_tool(event.request_id, **reject_kwargs)
    slot.append(
        "tool",
        tool_row("refused", f"{title} (hook error)"),
        "msg msg-tool",
        meta=_tool_meta(event, refusal=True),
    )
    # See _reject_invalid_tool: the fallback needs an entry or this deny reaches
    # the model through no channel at all when the steer could not be delivered.
    refusal_reasons.append((title, HostSaid(_safe_error, DENY_CAUSE_HOOK_ERROR)))
