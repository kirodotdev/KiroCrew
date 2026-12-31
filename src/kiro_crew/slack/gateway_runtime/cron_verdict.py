"""What a cron run's tool-gate outcomes and its result add up to.

The per-run tally of approved, refused and unresolved tool calls and the refusal
summary it names, the banner put in front of a partially blocked result, the
reason a turn the engine stopped early is a failed run, and the
volatile-stripped hash and reminder windows that result dedup compares against.

Recording the verdict on the job (``_apply_gate_verdict``, and
``_record_delivered_success`` for a success after the delivery returns) is in
``runtime_charge``, beside the shared-death streak the verdict clears and the
runtime-death attribution that counts it: the runtime-death audit reads them together.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.slack.gateway import (
        STEP_LIMIT_WHAT,
        STOP_CLASS_CANCELLED,
        STOP_CLASS_STALLED,
        STOP_REASON_MAX_TOKENS,
        STOP_REASON_MAX_TURN_REQUESTS,
        STOP_REASON_REFUSAL,
        _bare_tool_name,
        classify_stop_reason,
        display_safe,
        hashlib,
        time,
    )


# Volatile patterns stripped before hashing cron results for dedup.
_VOLATILE_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"  # ISO timestamps
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",  # UUIDs
    re.IGNORECASE,
)
_EPOCH_RE = re.compile(r"\b\d{10,13}\b")
_EPOCH_WINDOW_SECS = 300  # strip epoch values within ±5 min of now
_SUCCESS_REMINDER_SECS = 86400  # post "still succeeding w/ same result" reminder every 24h
_FAILURE_REMINDER_SECS = 3600  # re-alert still-failing cron every 1h (louder than success dedup)
# Cap on the failure reason carried into a user-facing alert. Matches the cap
# _apply_gate_verdict already puts on job.last_error, so the bell and the cron
# row cannot disagree about how much of a long traceback the user is shown.
_CRON_FAILURE_DETAIL_CAP = 500


_NO_RESPONSE = "_No response._"


class _GateTally:
    """Tool-gate outcomes accumulated over one cron run.

    A cron whose every tool call was refused still gets prose back from the
    model, so the reply text alone cannot separate "did the work" from "was
    blocked at every step". Counting both arms is what makes that verdict
    available once the turn ends. A multi-agent run tallies across the whole
    sequence, because status and history are per-run, not per-agent.

    Only an unconditional security block counts as a refusal here. A governance
    denial, a spec hook's refusal and a rejected or timed-out approval also
    arrive unapproved, but they describe the policy state or an absent approver
    rather than a defect in the job — and a job's failure counter drives
    auto-pause, which is durable. Such calls are counted in ``unresolved`` and
    the first few kept with their reasons in ``unresolved_calls``, so a run in
    which none of them ran can name them. A call blocked because a policy
    refused to run a spec hook is one of them, and is also counted in
    ``hook_refused`` and kept in ``hook_refused_calls``: that hook never ran,
    so it blocks the same calls on every run however the model adapts.

    A refusal is reported whether or not other calls got through. The prose
    a run returns is the model's account of what it did, and a model whose
    final write was refused still reports the write as done: the refused
    call's work simply never happened, and the only record of it was the SEL
    audit row. ``all_blocked`` decides the FAILURE budget; ``partially_blocked``,
    ``none_approved`` and ``hook_refused_some`` decide whether the run's status
    and its delivery name the refusal. A ``clean`` run keeps its status and
    names its unresolved calls in its delivery only, batch-guard deferrals
    aside (``lost_calls``).
    """

    # How many calls of each kind (refused, unresolved, refused hook, lost) are kept
    # by name: the number ``refusal_summary`` names. The counts stay exact past it.
    _NAMED_CALLS = 3
    # How much of a long title ``refusal_summary`` keeps beside a long rule.
    _TITLE_FLOOR = 40

    def __init__(self) -> None:
        # How many calls the security gate blocked.
        self.refused = 0
        # (title, rule) of the first refused calls ("" when the gate gave no
        # reason), so the summary can say WHY, not only what.
        self.refused_calls: list[tuple[str, str]] = []
        self.approved = 0
        self.unresolved = 0
        # (title, first reason line) of the first unresolved calls.
        self.unresolved_calls: list[tuple[str, str]] = []
        # Unresolved calls blocked because a policy refused to run a spec hook.
        self.hook_refused = 0
        self.hook_refused_calls: list[tuple[str, str]] = []
        # Unresolved calls the batch guard did not defer: what a clean run names.
        self.lost = 0
        self.lost_calls: list[tuple[str, str]] = []
        # A lost call asked for approval and got none: only such a call has no
        # reason, or the one of a card still open when the turn ended.
        self.asked_in_vain = False
        # An approved call whose bare tool name is ``send_message``. Titles
        # arrive as ``Running: @server/send_message`` (kiro-cli) or
        # ``mcp__server__send_message`` (ACP); ``_bare_tool_name`` strips
        # either wrapper so the comparison is on the name alone.
        self.delivered = False
        # (title, reason, waivable) of the first refused call per deny rule, so
        # the owner can be told which rule refused the run and whether allowing
        # it for the job would reach the call.
        self.deny_hits: list[tuple[str, str, bool]] = []
        # Called with each entry :meth:`note_deny_hit` adds or upgrades, so the
        # owner is told while the run goes on, not only once it ends.
        self.on_deny_hit_noted: Callable[[tuple[str, str, bool]], None] | None = None

    def note(
        self,
        title: str,
        approved: bool,
        security_blocked: bool,
        reason: str = "",
        hook_refused: bool = False,
        *,
        deferred: bool = False,
    ) -> None:
        if approved:
            self.approved += 1
            if _bare_tool_name(title) == "send_message":
                self.delivered = True
        elif security_blocked:
            self.refused += 1
            self._keep(self.refused_calls, title, reason)
        else:
            self.unresolved += 1
            self._keep(self.unresolved_calls, title, reason)
            if hook_refused:
                self.hook_refused += 1
                self._keep(self.hook_refused_calls, title, reason)
            if not deferred:
                # Imported here: this module's functions run on the gateway's globals.
                from kiro_crew.llm_helpers import WAITING_FOR_APPROVAL

                self.lost += 1
                self._keep(self.lost_calls, title, reason)
                if reason in ("", WAITING_FOR_APPROVAL):
                    self.asked_in_vain = True

    def note_deny_hit(self, title: str, reason: str, waivable: bool) -> None:
        """Keep the first refused call of each deny rule. One entry per rule, so the
        list is bounded by the rules the owner has on, and every one is told.

        *waivable* says a waiver could reach the call (``stream_and_collect``'s
        ``on_deny_hit``); a rule refused only where none could is still told, with
        no allow offered.
        """
        from kiro_crew.security.deny_waiver import deny_reason_key

        key = deny_reason_key(reason or "")
        if key is None:
            return
        for i, (_t, r, w) in enumerate(self.deny_hits):
            if deny_reason_key(r) == key:
                if waivable and not w:
                    self.deny_hits[i] = (title, reason, True)
                    self._tell(self.deny_hits[i])
                return
        self.deny_hits.append((title, reason, waivable))
        self._tell(self.deny_hits[-1])

    def _tell(self, hit: tuple[str, str, bool]) -> None:
        if self.on_deny_hit_noted is not None:
            try:
                self.on_deny_hit_noted(hit)
            except Exception:
                logging.getLogger(__name__).warning(
                    "could not start telling the owner about a refusal", exc_info=True
                )

    def _keep(self, calls: list[tuple[str, str]], title: str, reason: str) -> None:
        """Keep one refused call by name, within the bounds the summary reads.

        Titles are LLM-authored and a run can note any number of calls, so
        only the first ``_NAMED_CALLS`` are kept, each field cut to the one
        line it can appear in. The cut comes after :func:`display_safe`, so it
        cannot split a credential the redactor would have matched whole. First
        reason line only: it is the rule; later lines are operator notes and
        diagnostics. A zero-width break in each ``![`` keeps a field literal
        text, so a channel's upload extraction never takes it for an image.
        """
        from kiro_crew.cron_history import keep_ends

        def _literal(text: str) -> str:
            return display_safe(text).replace("![", "!\u200b[")

        if len(calls) < self._NAMED_CALLS:
            rule = (reason or "").strip().split("\n", 1)[0].strip()
            cap = _CRON_FAILURE_DETAIL_CAP
            calls.append((keep_ends(_literal(title), cap), _literal(rule)[:cap]))

    def _empty_reply_text(self, count: str) -> str:
        """The empty-reply shape this tally names, with *count* in the count slot.

        One template for the displayed placeholder and its dedup twin, so the
        two cannot drift apart: the twin differs from the display in the
        count slot and nowhere else.
        """
        if self.delivered:
            return f"_Silent run completed -- delivery attempted via send_message ({count})._"
        if self.approved:
            return f"_Completed with no reply text -- {count}._"
        return _NO_RESPONSE

    def empty_reply_placeholder(self) -> str:
        """Row text for a turn that returned no prose.

        A silent cron is told to reply with nothing and deliver through
        ``send_message``, so an empty reply is its normal shape -- but it is
        also the shape of a turn that died before its first tool call. The
        tally tells them apart: approved tool calls mean work happened, and a
        ``send_message`` among them means a delivery was attempted. Attempted,
        not confirmed: ``on_tool_gate`` fires at the permission decision and
        never sees the tool's result, so the text does not claim the message
        arrived.

        The approved-call count is a per-run diagnostic and belongs in what
        the user reads, not in what dedup compares: hash the text through
        :func:`_dedup_text`, not directly.
        """
        n = self.approved
        return self._empty_reply_text(f"{n} tool call{'s' if n != 1 else ''} ran")

    def empty_reply_dedup_text(self) -> str:
        """The placeholder with its count slot held constant: the dedup key.

        Duplicate suppression hashes the delivered text, and the count moves
        from run to run even when the job did the same thing (one more read,
        one fewer), so a key taken over the displayed placeholder re-posts a
        job that keeps returning no prose every time the count moves. The
        SHAPE is kept: a delivery attempt, work without one, and a turn that
        approved no tool are different outcomes and still hash apart.
        """
        return self._empty_reply_text("N tool calls ran")

    @property
    def all_blocked(self) -> bool:
        """Every tool the turn attempted was security-blocked, and none ran.

        ``unresolved`` must be zero, not merely uncounted: a governance denial
        or an approval timeout alongside a security block leaves the run's real
        capability unknown — that tool might have succeeded with a looser policy
        or a present approver — so the run does not evidence a job that cannot
        work. Treating it as evidence would auto-pause a healthy job.
        """
        return bool(self.refused) and self.approved == 0 and self.unresolved == 0

    @property
    def partially_blocked(self) -> bool:
        """At least one tool was security-blocked while the run was not a
        total block: another call ran, or another refusal left the run's
        capability unknown. The refused call's work did not happen either
        way, so the run is reported, but it is not evidence of a job that
        cannot work and spends nothing from the failure budget."""
        return bool(self.refused) and not self.all_blocked

    @property
    def none_approved(self) -> bool:
        """No call was approved and none was security-blocked, but at least
        one was refused another way (a governance denial, a spec hook's
        refusal, a rejected or timed-out approval). Nothing ran, so the run is
        reported, but a policy state or an absent approver is not evidence of
        a job that cannot work, so it spends nothing from the failure budget."""
        return bool(self.unresolved) and self.approved == 0 and not self.refused

    @property
    def hook_refused_some(self) -> bool:
        """At least one call was blocked because a policy refused to run a spec
        hook, another call was approved, and none was security-blocked. That
        hook gave no verdict, so the same calls are lost on every run: the run
        is reported, but a policy state is not evidence of a job that cannot
        work, so it spends nothing from the failure budget."""
        return bool(self.hook_refused) and self.approved > 0 and not self.refused

    @property
    def clean(self) -> bool:
        """None of the four outcomes above: no security block, no call blocked
        because a policy refused to run a hook, and at least one approved call or
        no tool call at all. Only a run with such a tally can be a success."""
        return not (
            self.all_blocked
            or self.partially_blocked
            or self.none_approved
            or self.hook_refused_some
        )

    def refusal_summary(self) -> str:
        """One redacted, capped line naming what the gate refused.

        Shared by the job's ``last_error`` and the banner on the delivered
        result, so the cron row and the notification cannot disagree about
        which call was lost. Only the calls the tally kept are named, and the
        list ends with "and N more" when it names fewer than it counts, so a
        run that tripped the gate many times still reads as one line. That
        clause is kept clear of the length cap, which would otherwise cut it.

        Titles are LLM-authored, and the banner lands in the result BODY,
        which the Slack leg posts as parsed mrkdwn without a mention defang
        (:func:`render_for_slack` redacts; it does not touch ``<!channel>``).
        So every kept title and rule went through :func:`display_safe`, the
        shared outbound display sink, when ``_keep`` stored it: display-form
        credential redaction plus the zero-width break in ``<!`` and ``@``
        that stops a refused call titled ``<!channel>`` from paging a whole
        channel the moment the run reports it. The break is invisible on the
        dashboard cron row, so one spelling serves both surfaces.

        Each named call carries the rule that refused it, in parentheses, when
        the gate reported one: a bare "blocked" leaves the reader unable to
        tell which rule fired or whether it was the right one. A run in which
        no call was approved (``none_approved``) names its unresolved calls
        the same way, with "not approved" for a rejected or timed-out approval,
        which records no reason. A ``clean`` run names its unresolved calls
        other than batch-guard deferrals (``lost_calls``) the same way, under
        ``N of M tool call(s) did not run``; only the delivered result reads
        that line, never ``last_error``. A run that lost calls to a hook a policy
        refused to run while another call ran (``hook_refused_some``) names
        those calls alone, each with the hook and the refusal. A partially
        blocked run that also lost such calls names them after its
        security-gate part, under the hook head without its "of M". The two
        parts share the line so that neither head is cut.

        Each named call gets an equal share of the cap. A title too long for
        its share keeps its start and its end around a cut, and gives way
        before its rule does: a long chained command would otherwise push the
        rule past the cap, and the refused segment of a chain is often its
        last one.
        """
        from kiro_crew.cron_history import keep_ends

        def _named(title: str, rule: str, width: int) -> str:
            name = title or "<untitled tool>"
            if not rule:
                return keep_ends(name, width)
            kept_rule = keep_ends(rule, width - len(" ()") - min(len(name), self._TITLE_FLOOR))
            return f"{keep_ends(name, width - len(' ()') - len(kept_rule))} ({kept_rule})"

        def _summary(
            head: str, calls: list[tuple[str, str]], count: int, cap: int = _CRON_FAILURE_DETAIL_CAP
        ) -> str:
            more = f", and {count - len(calls)} more" if count > len(calls) else ""
            room = cap - len(head) - len(more)
            share = (room - len(", ") * (len(calls) - 1)) // max(len(calls), 1)
            named = ", ".join(_named(t, r, share) for t, r in calls)
            return (head + named)[: cap - len(more)] + more

        hook_head = "tool call(s) blocked because policy refused to run a hook: "
        if self.none_approved:
            head = f"none of {self.unresolved} tool call(s) ran, all refused or not approved: "
            calls = [(t, r or "not approved") for t, r in self.unresolved_calls]
            return _summary(head, calls, self.unresolved)
        if self.clean:
            n, total = self.lost, self.approved + self.lost
            head = f"{n} of {total} tool call(s) did not run, refused or not approved: "
            calls = [(t, r or "not approved") for t, r in self.lost_calls]
            return _summary(head, calls, n)
        if self.hook_refused_some:
            head = f"{self.hook_refused} of {self.approved + self.unresolved} {hook_head}"
            return _summary(head, self.hook_refused_calls, self.hook_refused)
        if self.all_blocked:
            head = f"all {self.refused} tool call(s) blocked by the security gate: "
        else:
            total = self.approved + self.unresolved + self.refused
            head = f"{self.refused} of {total} tool call(s) blocked by the security gate: "
        if not self.hook_refused:
            return _summary(head, self.refused_calls, self.refused)

        def _hooks(cap: int) -> str:
            hooks = f"{self.hook_refused} {hook_head}"
            return _summary(hooks, self.hook_refused_calls, self.hook_refused, cap)

        # Each part keeps at least half the line when both are long; a short
        # one leaves the rest to the other. The room leaves out the ". " between.
        # The hook part is redrawn only when it does not fit: a smaller cap
        # re-divides its shares and would cut a call that fitted.
        room = _CRON_FAILURE_DETAIL_CAP - len(". ")
        hooks = _hooks(room)
        gate = _summary(head, self.refused_calls, self.refused, max(room // 2, room - len(hooks)))
        if len(gate) + len(hooks) > room:
            hooks = _hooks(room - len(gate))
        return f"{gate}. {hooks}"


def _annotate_partial_block(result_text: str, tally: _GateTally) -> str:
    """Prefix a partially-blocked run's result with the refusal it carries.

    The result is what every delivery leg (dashboard bell and slot, channel,
    Slack) shows and what the dedup hash is taken over, so one prefix here is
    what puts the refused call in front of the user beside the prose that may
    claim the work was done. A run in which no call was approved and none was
    security-blocked (``none_approved``) is prefixed the same way, naming its
    unresolved calls, and so is a run that lost calls to a hook a policy refused
    to run while another call ran (``hook_refused_some``), naming those calls.
    The first also names the job's Approval field when one of its calls asked
    and nobody approved it (``asked_in_vain``).
    A clean run that lost a call to a rejected or unanswered approval or a
    governance denial, beside a call that ran, is prefixed too, without the
    ``Blocked:`` head and without naming a batch-guard deferral: it stays
    ``ok``, but its prose may still report the lost step as done. A fully
    blocked run is not annotated: its verdict is a failure alert in its own
    right, and a tool-free or fully approved run has nothing to name.
    """
    if tally.partially_blocked or tally.none_approved or tally.hook_refused_some:
        line = f"Blocked: {tally.refusal_summary()} — that work did not happen."
        if tally.none_approved and tally.asked_in_vain:
            # Says where the setting is, not that a change there lets this call run.
            # So it stands too while Trust is off (Reads may still help) and over a
            # call that a policy or a Bot's limit holds for a person in every mode.
            line += " This job's Approval field on the Schedule page sets which calls ask."
        return f"{line}\n\n{result_text}"
    if tally.clean and tally.lost:
        # Only the named calls are known not to have run: a later approved retry
        # may have done the same work, so this line claims nothing about it.
        return f"{tally.refusal_summary()}.\n\n{result_text}"
    return result_text


def _cron_stopped_early(stop_reason: str | None, *, teardown: str = "", jobs_note: str = "") -> str:
    """Why a cron agent turn did not finish, or ``""`` when it did.

    ``stream_and_collect`` returns the text of a turn the engine ended at its
    request cap (``max_turn_requests``), its output cap (``max_tokens``), on a
    ``refusal``, or because the tool-stall watchdog cancelled a call that hung
    (``error: tool stall``), as it does for a finished one. The classifier every
    completion consumer shares classes the first three ``failed`` and the stall
    ``stalled``. A cron turn has no continue-nudge of its own, so a stall that
    reaches it is as final as a failed stop: the reason is the failed run's
    ``last_error``, its alert and the line put in front of its result. Only
    ``succeeded`` and ``cancelled`` stay clean runs here.

    *teardown* is ``CronService.run_teardown`` for the job. A run a cancel or
    the reaper already took is theirs to record: its completion (an
    ``error: cancel unacked`` answering the teardown's own cancel) is not read
    as a failure, and the run ends as it does today.

    *jobs_note* is what the run's wait for its background jobs ended with
    (``background_settle.read_wakes``). A run that ended before its jobs did carries
    ``WAKE_UNFINISHED``, which is Kiro Crew's own mark and not the engine's, so its
    reason is that note.
    """
    stop = classify_stop_reason(stop_reason)
    if teardown in ("cancelled", "reaped") or stop.is_success or stop.name == STOP_CLASS_CANCELLED:
        return ""
    from kiro_crew.agent_sdk.background_settle import WAKE_UNFINISHED

    if stop.stop_reason == WAKE_UNFINISHED:
        return f"Stopped early: {jobs_note or 'a turn of its background jobs was not read.'}"
    if stop.stop_reason == STOP_REASON_MAX_TURN_REQUESTS:
        why = f"it hit {STEP_LIMIT_WHAT}"
    elif stop.stop_reason == STOP_REASON_MAX_TOKENS:
        why = "the reply hit the model's output length limit"
    elif stop.stop_reason == STOP_REASON_REFUSAL:
        why = "the model refused to go on"
    elif stop.name == STOP_CLASS_STALLED:
        why = "a tool call hung and the tool-stall watchdog ended it"
    else:
        why = "the engine ended it"
    return (
        f"Stopped early: this run's turn did not finish because {why} "
        f"(stop reason: {stop.stop_reason})."
    )


def _dedup_text(result_text: str, tally: _GateTally, *, empty_reply: bool) -> str:
    """What duplicate suppression hashes for this run.

    The delivered text, except that an empty reply's placeholder is swapped
    for its count-free twin (:meth:`_GateTally.empty_reply_dedup_text`), so
    the hash does not move with the approved-call count. *empty_reply* is
    recorded at the substitution site -- the text alone cannot say whether the
    placeholder was substituted or the model wrote those words -- and when it
    is false the text is hashed as delivered: model prose keeps every number it
    carries, so "3 failures" and "5 failures" stay different results.

    The swap is a substring replacement rather than a rebuild because the
    annotations (model downgrade, model fallback, partial block) only wrap the
    placeholder, and each of them must stay in the key: a run that lost a call
    never hashes equal to one that did not.
    """
    if not empty_reply:
        return result_text
    return result_text.replace(tally.empty_reply_placeholder(), tally.empty_reply_dedup_text(), 1)


def _cron_quiet_end(
    *,
    empty_reply: bool,
    directives: set[str],
    tally: _GateTally,
    stopped_early: str,
    directive_refusals: list[str],
) -> bool:
    """Whether this run ended quietly: ``nothing_to_do`` and no reply text.

    A worker turn's quiet end (``mate_thread_wakes.note_turn_end``), for a cron
    run: the reply was empty (*empty_reply*, recorded where the placeholder is
    substituted) and the turn completed a ``nothing_to_do`` call (*directives*,
    named by the call's identity, never by its text). A run with something
    else to say is not quiet even then: one stopped early, one whose
    person-only directive was refused, and one with a call the gate refused or
    left unresolved, because the result names each of those.
    """
    return (
        empty_reply
        and "nothing_to_do" in directives
        and not stopped_early
        and not directive_refusals
        and not tally.refused
        and not tally.unresolved
    )


def _result_hash(text: str) -> str:
    """Normalize volatile data and return a 16-hex-char SHA-256 prefix.

    Strips ISO timestamps, UUIDs, and any 10–13 digit number that looks
    like an epoch timestamp (within ±5 minutes of now).  Non-epoch numeric
    IDs (account IDs, build IDs) are likely preserved because they would
    likely fall outside the time window.

    Truncated to 64 bits — sufficient for 1:1 comparison against a single
    previous hash (collision probability ~1/2^64 per comparison).
    """
    now = time.time()
    lo = now - _EPOCH_WINDOW_SECS
    hi = now + _EPOCH_WINDOW_SECS

    def _strip_epoch(m: re.Match) -> str:
        v = int(m.group())
        # 13 digits → millis, convert to seconds for comparison
        ts = v / 1000 if v > 9_999_999_999 else v
        return "" if lo <= ts <= hi else m.group()

    text = _VOLATILE_RE.sub("", text)
    text = _EPOCH_RE.sub(_strip_epoch, text)
    return hashlib.sha256(text.encode()).hexdigest()[:16]
