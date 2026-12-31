"""The in-band deny notice: what the model is told when a tool call is refused
by the HOST rather than by the person.

A rejected permission reaches the model as kiro-cli's generic "User denied tool
execution", with no channel for the host to say more. This module builds the
correcting notice (:func:`build_refusal_steer_notice`) and steers it into the
running turn before the rejection goes back on the wire
(:func:`steer_refusal_notice`), which is what makes it race-free: while the
``session/request_permission`` is unanswered the turn is provably in flight.

A leaf on purpose. The dashboard chat runner, the native Slack handler and the
channel-neutral ``messaging.TurnDriver`` all steer the same notice, and the
messaging package may not import the dashboard (``test_messaging_import_purity``),
so the builder lives here and ``dashboard.state`` re-exports it. Imports only the
constants leaf, ``deny_guidance`` and ``security``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.constants import (
    DENY_CAUSE_APPROVAL_NO_BUDGET,
    DENY_CAUSE_APPROVAL_OVERSIZE,
    DENY_CAUSE_APPROVAL_TIMEOUT,
    DENY_CAUSE_APPROVAL_UNDELIVERABLE,
    DENY_CAUSE_AUDIT_UNAVAILABLE,
    DENY_CAUSE_BATCH_CASCADE,
    DENY_CAUSE_BATCH_READ_WRITE,
    DENY_CAUSE_BATCH_WRITE_RUN,
    DENY_CAUSE_HOOK_ERROR,
    DENY_CAUSE_INVALID_NAME,
    DENY_CAUSE_POLICY,
    DENY_CAUSE_PROVENANCE_UNRETAINED,
    DENY_CAUSE_REUSED_CALL_ID,
    DENY_CAUSE_SURFACE_POLICY,
    DENY_CAUSE_UNREADABLE_IDENTITY,
    STEER_NOTICE_BOUND_SECS,
)
from kiro_crew.deny_guidance import remediation_for, rule_id_for
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

#: A PreToolUse hook set up for the chat blocked the call (exit 2). Carried in a turn's
#: refusal causes so the recovery continuation names the hook, not a safety policy; the
#: in-band notice and the rejection reason name the hook from ``hook_name`` instead.
#: Kept here rather than beside the other DENY_CAUSE_* in ``constants`` (at its line cap).
DENY_CAUSE_HOOK_BLOCK = "hook_block"

#: A desktop agent request's approval, declined because the desktop request it belongs
#: to had ended (``computer_use.desktop_agent.approval_declined_as_ended``).
#: Kept here for the same reason as ``DENY_CAUSE_HOOK_BLOCK``.
DENY_CAUSE_DESKTOP_RUN_ENDED = "desktop_run_ended"

#: A card in a turn a background job's end started in a Bot's chat or a native Slack
#: thread, declined unasked: nobody typed that turn, so nobody may approve it
#: (``dashboard.background_tasks.wake_asks_nobody``, ``slack.wake_turns``). Kept here as the two above are.
DENY_CAUSE_BOT_WAKE_NO_ASKER = "bot_wake_no_asker"

#: A card in a background session a cron job opened, declined unasked: no person can
#: see such a session (``dashboard.background_slots``). Kept here as the ones above are.
DENY_CAUSE_BACKGROUND_NO_ASKER = "background_no_asker"

#: A call whose approval card is still open: the turn went on without the answer
#: (``dashboard.deferred_approvals``). Kept here as the three above are.
DENY_CAUSE_APPROVAL_DEFERRED = "approval_deferred"

#: A call a person approved late whose agent never heard that a file was made meanwhile
#: where the call makes one: it is told so instead of a run, once.
DENY_CAUSE_NEW_FILE_THERE = "new_file_there"

#: A call answered while the turn or run it belongs to was ending, or after it had
#: ended: a run at a limit, a stopped, held or cancelled turn.
#: No notice is steered for it (no turn goes on to read one); the reason on the
#: reject stays in the session for the next turn.
DENY_CAUSE_TURN_ENDED = "turn_ended"

#: An approved call the backend's own request gave no one-call allow for.
DENY_CAUSE_NO_ALLOW_OFFERED = "no_allow_offered"

#: A request Kiro Crew had no open place to show: no session or turn was reading it.
#: The turn that asked may still run. No notice is steered, for want of a reader.
DENY_CAUSE_UNROUTABLE = "unroutable"

#: A call a person approved that failed inside Kiro Crew before the yes was sent.
DENY_CAUSE_ANSWER_FAILED = "answer_failed"

#: A check of Crew's own that could not run, so nothing judged the call.
DENY_CAUSE_CHECK_FAILED = "check_failed"

#: A call whose tool, built in or served, no frame of the backend's proved.
DENY_CAUSE_UNPROVEN_TOOL = "unproven_tool"


class HostSaid(str):
    """An outcome word or a reason that is the host's, never a person's; *cause* says which."""

    cause: str

    def __new__(cls, text: str, cause: str) -> HostSaid:
        said = super().__new__(cls, text)
        said.cause = cause
        return said

    def __reduce__(self) -> tuple[Any, ...]:
        # The audit writer deep-copies a row's metadata; without this the copy raises.
        return HostSaid, (str(self), self.cause)


#: How a reason opens when one of Kiro Crew's own checks gave no verdict. The gates answer
#: such a call with a plain deny, and its words pass a redactor that drops a ``HostSaid``'s
#: cause, so the words are what tells it from a rule's. Matched at the start only: a rule's
#: refusal can quote the agent's own text further in, and a hook's own words follow its
#: name. A caller that puts a label in front asks :func:`told_cause` before it does.
#: ``test_every_check_that_gives_no_verdict_is_known_by_its_words`` pins each source.
_NO_VERDICT = re.compile(
    r"Blocked: the tool security gate could not be consulted"
    r"|Blocked: the security gate was busy "
    r"|Blocked by (?:governance|spawn) policy: it could not be evaluated"
    r"|the agent spec's hooks could not be read"
    r"|no agent is known for this call, so its PreToolUse hooks cannot be read"
    r"|saved PreToolUse hooks could not be read"
    r"|PreToolUse hook could not run"
    r"|hook store not initialized"
    r"|(?:the project's|Kiro Crew's) [^:\n]+ could not be read"
)


def told_cause(reason: str, cause: str = DENY_CAUSE_POLICY) -> str:
    """*cause*, but for the policy one the cause *reason* carries, or the failed check its
    words name: a call no check judged is never told as a rule's."""
    if cause != DENY_CAUSE_POLICY:
        return cause
    if isinstance(reason, HostSaid):
        return reason.cause
    return DENY_CAUSE_CHECK_FAILED if _NO_VERDICT.match(reason or "") else cause


#: The reason of a decline an approver made alone, with no card shown.
HOST_DECLINED_REASON = (
    "nobody was asked: this run has no one to approve a call Kiro Crew cannot check by itself"
)

_HOST_DECLINE_WHY = {
    DENY_CAUSE_SURFACE_POLICY: HOST_DECLINED_REASON,
    DENY_CAUSE_ANSWER_FAILED: "carrying out the approval failed",
    DENY_CAUSE_APPROVAL_UNDELIVERABLE: "asking for approval failed",
    DENY_CAUSE_AUDIT_UNAVAILABLE: "the audit record of the approval could not be written",
    DENY_CAUSE_TURN_ENDED: "the wait for an answer was cancelled",
}


def host_decline_why(cause: str) -> str:
    """The reason line of a no an approver gave for the host, by its ``DENY_CAUSE_*``.

    "" for a cause whose own clause says it all."""
    return _HOST_DECLINE_WHY.get(cause, "")


#: Why a tool call was denied, for the in-band notice's cause-specific wording.
#: The DENY_CAUSE_* names themselves live in ``kiro_crew.constants`` (imported
#: above and re-exported here) so the messaging core can name a cause without
#: importing this module. The notice's INVARIANT half — that this was not a user
#: action, the generic string it is correcting, and the instruction to decide
#: inside this turn — is identical for every cause; only the clause naming the
#: cause and the guidance about what to do next differ. Kept as data rather than
#: a near-copy of the notice per cause so the invariant half cannot drift between
#: them, which is the half doing the actual work of overwriting the model's wrong
#: conclusion.

#: What to do after a safety-policy block, shared with the dashboard's refusal
#: recovery prompt (``dashboard.state_parts.injected_turns``): reroute to a path
#: that does not reach the same effect, else hand over the exact step and go on.
POLICY_REROUTE_TEXT = (
    "use an allowed alternative that does not reach the same effect (for a shell "
    "command, a read-only variant; for a publish, a branch and a pull request), or "
    "— if none is left — say what you tried, give the exact step a person would "
    "run, and continue with what you can do without it."
)

#: cause → (clause completing "The tool call you just made …", what to do next).
_DENY_CAUSE_TEXT: dict[str, tuple[str, str]] = {
    DENY_CAUSE_POLICY: (
        "was blocked by a Kiro Crew safety policy before any of it ran: if it "
        "chained several shell commands, none of them ran, the earlier ones included",
        POLICY_REROUTE_TEXT,
    ),
    DENY_CAUSE_SURFACE_POLICY: (
        "was refused by the tool policy of the surface this turn runs on, not by a "
        "safety rule about the call itself",
        "the reason above says what this surface permits -- nothing at all, or only "
        "calls provably read-only. Nothing about the action was judged, so do not "
        "look for a sanctioned form of it here: continue with what you can do "
        "without the tool, and if you genuinely cannot, say so and stop with the "
        "reason.",
    ),
    DENY_CAUSE_HOOK_BLOCK: (
        "was blocked by a PreToolUse hook set up for this chat before any of it ran: if "
        "it chained several shell commands, none of them ran, the earlier ones included",
        POLICY_REROUTE_TEXT,
    ),
    DENY_CAUSE_DESKTOP_RUN_ENDED: (
        "was auto-declined because the desktop request it belongs to had already "
        "ended, so no approval was asked for",
        "nobody judged the action and nobody refused it. Do not reissue it: every "
        "call of this chat that needs an approval is declined until the person asks "
        "again. Say that the request ended before this step and stop; the person can "
        "ask again from the Ask Kiro Crew panel.",
    ),
    DENY_CAUSE_BOT_WAKE_NO_ASKER: (
        "was auto-declined because it needed an approval in a turn a background job "
        "started, which no person's message opened, so no approval was asked for",
        "nobody judged the action and nobody refused it. Do not reissue it in this "
        "turn: every call here that needs an approval is declined. Report what you "
        "know of the job, name the step that needs an approval, and stop; a new "
        "message in the chat runs that step under its normal approval.",
    ),
    DENY_CAUSE_BACKGROUND_NO_ASKER: (
        "was auto-declined: no one can approve it in a background session a scheduled "
        "job opened",
        "nobody judged the action and nobody refused it. Do not reissue it in this "
        "turn: every call here that needs an approval is declined. Finish what you can "
        "without it, name the step that needs an approval in your reply, and stop.",
    ),
    DENY_CAUSE_INVALID_NAME: (
        "was refused because its tool name failed validation",
        "reissue the call with a name that passes validation. The action itself was "
        "never judged, so do not abandon it or look for a different approach on this "
        "evidence — and do not repeat the same malformed name.",
    ),
    DENY_CAUSE_HOOK_ERROR: (
        "could not be authorized because a PreToolUse hook raised while deciding it",
        "treat this as a host fault, not a verdict on the action: nothing judged the "
        "call itself. Retrying the identical call is reasonable once; if it faults "
        "again, say what happened rather than working around it silently.",
    ),
    DENY_CAUSE_BATCH_CASCADE: (
        "was auto-declined along with every remaining call in its batch, because "
        "the host declined an earlier tool of the same batch",
        "nothing judged these calls themselves — the group was cut short as a "
        "whole. Address what declined that earlier tool (the reason above), then "
        "re-issue the calls you still need; if you genuinely cannot proceed "
        "without them, say so and stop with the reason.",
    ),
    DENY_CAUSE_BATCH_READ_WRITE: (
        "was declined by the Kiro Crew batch guard, because it is a write sent in "
        "the same parallel batch as a read whose result it may depend on",
        "the action itself was not judged and nothing ran. Wait for the reads in "
        "that batch to return and check their output, then re-issue this call by "
        "itself in your next step, with values copied from that output. Do not "
        "send it again in a batch that also holds a read.",
    ),
    DENY_CAUSE_BATCH_WRITE_RUN: (
        "was declined by the Kiro Crew batch guard, because the file write in this "
        "same step has not finished, and the backend runs the calls of one step in "
        "no fixed order",
        "the command itself was not judged and nothing ran. Run this command again "
        "in your next step, once the write has returned.",
    ),
    DENY_CAUSE_APPROVAL_TIMEOUT: (
        "was auto-declined because its approval prompt expired unanswered",
        "nobody answered within the window, so the action itself was never judged — "
        "do not abandon it or route around it on this evidence. State the "
        "permission you need and why, then continue with what you can do without "
        "it. Do not immediately reissue the same call: the person who did not "
        "answer is still away, and re-prompting re-arms the same wait for the "
        "same silence.",
    ),
    DENY_CAUSE_APPROVAL_DEFERRED: (
        "has not run yet: it needs a person's approval, and its approval card is still open",
        "nobody refused the call, and no part of it ran. Go on with the work that does not "
        "depend on it. If the call held several steps, do not let them all wait: do the "
        "others now, in calls of their own. That is allowed, as each new call is checked "
        "again. Only the step that needs the approval waits; if you cannot tell which one it "
        "is, it is the one that deletes something or cannot be undone. While the card is "
        "open, do not make the same call again, do not put the step that waits in any other "
        "call, and do not look for another way to do it: you are told when the person "
        "answers. When nothing else is left to do, name the step that waits for approval and "
        "end your turn.",
    ),
    DENY_CAUSE_NEW_FILE_THERE: (
        "has not run yet: the person approved it, but you have to know something first",
        "do what is said above after the name of the call. Here asking the person is right: "
        "tell them and end your turn. Their yes is kept, so the same call runs without a new "
        "card when they still want it.",
    ),
    DENY_CAUSE_TURN_ENDED: (
        "was declined because the turn or run it belongs to had ended or was being ended",
        "nothing judged the action itself. Issue the call again if the work still needs it.",
    ),
    DENY_CAUSE_UNROUTABLE: (
        "was declined because Kiro Crew had no open place to ask anyone about it",
        "nothing judged the action itself. Go on with what you can do without it; if you "
        "cannot, say that the request could reach nobody and stop with the reason.",
    ),
    DENY_CAUSE_ANSWER_FAILED: (
        "was refused because Kiro Crew failed while it carried out the person's approval",
        "treat this as a host fault, not a verdict on the action: the person said yes. "
        "Retrying the identical call is reasonable once; if it is refused again, say what "
        "happened.",
    ),
    DENY_CAUSE_UNPROVEN_TOOL: (
        "was refused because Kiro Crew could not verify which tool the request is for, so it "
        "could not check the rules that tool is under",
        "nothing judged the action itself. Reach the same result with a different tool, or if "
        "none fits, say so and stop with the reason.",
    ),
    DENY_CAUSE_CHECK_FAILED: (
        "could not be authorized because one of Kiro Crew's own checks of it failed to run",
        "treat this as a host fault, not a verdict on the action: nothing judged the call "
        "itself. Retrying the identical call is reasonable once; if it is refused again, say "
        "what happened.",
    ),
    DENY_CAUSE_NO_ALLOW_OFFERED: (
        "was refused because the backend's request offered no way to allow this one call",
        "nothing judged against the action itself, and it did not run. Reach the same result "
        "with a different tool, or if none fits, say so and stop with the reason.",
    ),
    DENY_CAUSE_APPROVAL_NO_BUDGET: (
        "was auto-declined because the turn had no budget left to host its approval prompt",
        "the prompt was never shown, so the action itself was never judged — do "
        "not abandon it or route around it on this evidence. State the "
        "permission you need and why, then continue with what you can do "
        "without it. Do not immediately reissue the same call: this turn cannot "
        "host an approval wait, so the identical call would be declined the "
        "same way.",
    ),
    DENY_CAUSE_APPROVAL_UNDELIVERABLE: (
        "was auto-declined because its approval prompt could not be delivered "
        "to the operator's channel",
        "delivery failed, so the action itself was never judged — do not "
        "abandon it or route around it on this evidence. State the permission "
        "you need and why, then continue with what you can do without it.",
    ),
    DENY_CAUSE_APPROVAL_OVERSIZE: (
        "was auto-declined because its approval card was too long for this "
        "channel to show in full",
        "a reader who cannot see the whole request cannot approve it, so the "
        "action itself was never judged — do not abandon it or route around it "
        "on this evidence. The reason above gives the limit: split the request "
        "into shorter steps that each fit it and reissue them one at a time; if "
        "it cannot be split, say so and stop with the reason.",
    ),
    DENY_CAUSE_AUDIT_UNAVAILABLE: (
        "was refused because the host could not write the audit record its approval requires",
        "treat this as a host fault, not a verdict against the action: it was "
        "approved, and the surface refused to run it unrecorded. Retrying the "
        "identical call is reasonable once; if it is refused again, say what "
        "happened rather than working around it silently.",
    ),
    DENY_CAUSE_UNREADABLE_IDENTITY: (
        "was refused by the Kiro Crew gateway because the MCP tool identity the "
        "backend reported for it could not be read, so the per-tool rules it is "
        "under could not be checked",
        "nothing judged the action itself, and the identity is the backend's "
        "report, not part of the call you wrote, so the identical call would be "
        "refused the same way. Do not retry it unchanged: reach the same result "
        "with a different tool, or if none fits, say so and stop with the reason.",
    ),
    DENY_CAUSE_PROVENANCE_UNRETAINED: (
        "was refused by the Kiro Crew gateway because it could not keep the details "
        "it needs to check the call",
        "nothing judged the action itself. Let the calls already running finish, "
        "then reissue this one on its own; if its input is very large, split the "
        "work into smaller calls. If it is refused again, say so and stop with the "
        "reason.",
    ),
    DENY_CAUSE_REUSED_CALL_ID: (
        "was refused by the Kiro Crew gateway because its call id was already used "
        "by an earlier call with different arguments, so which call would run could "
        "not be told",
        "nothing judged the action itself. Reissue it as a new call; if it is "
        "refused again, say so and stop with the reason.",
    ),
}

#: Each check that marks a permission event's MCP identity unreadable
#: (``AcpEvent.mcp_identity_unreadable_reason``) -> the clause naming it, which
#: the refusal puts in its log line and in the notice the model is sent. Kept
#: apart because they need different fixes: an over-long name is the server's
#: spelling, a server mismatch is two harness frames disagreeing about one call.
UNREADABLE_IDENTITY_REASONS: dict[str, str] = {
    "tool_call_identity": (
        "its tool_call frame named an MCP server or tool that is longer than the "
        "tool surface admits or is not a string"
    ),
    "request_identity_over_bound": (
        "the permission request's MCP identity names a server or tool longer than "
        "the tool surface admits"
    ),
    "request_identity_not_string": (
        "the permission request's MCP identity gives a server or tool name that is not a string"
    ),
    "server_mismatch": (
        "the permission request's MCP identity names a server its tool_call frame did not name"
    ),
    "strands_identity_unclassified": (
        "the Strands permission request is not Kiro Crew's gate envelope, or names "
        "a tool owner Kiro Crew cannot classify"
    ),
    "workspace_arguments_unreadable": (
        "the remote workspace call's arguments carry a tool_id for a different call"
    ),
}


def cause_guidance(cause: str) -> str:
    """What the model should do next after a refusal of *cause*, as a sentence.

    The same guidance the in-band notice gives (:data:`_DENY_CAUSE_TEXT`), for the
    recovery continuation that delivers a reason when no notice could. An unknown
    cause gets the policy guidance, as the notice does.
    """
    _clause, guidance = _DENY_CAUSE_TEXT.get(cause, _DENY_CAUSE_TEXT[DENY_CAUSE_POLICY])
    return guidance[:1].upper() + guidance[1:]


def unreadable_identity_clause(reason: str) -> str:
    """The clause naming the check in ``UNREADABLE_IDENTITY_REASONS`` that fired.

    For every refusal of an unreadable MCP identity: the session handle's, the
    hook gate's and ``_resolve_permission``'s. A reason none of them knows (an
    event built by hand) gets a clause that names no particular check.
    """
    return UNREADABLE_IDENTITY_REASONS.get(
        reason, "the frame named an MCP server or tool the tool surface cannot read"
    )


#: The clause for a call a PreToolUse hook blocked, completing "The tool call you
#: just made ...". The hook is named because it is what the person set up and can
#: change; calling it a Kiro Crew safety policy sends the model and the person
#: looking for a rule that is not there.
HOOK_BLOCK_CLAUSE = (
    'was blocked by a PreToolUse hook set up for this chat ("{name}") before any of it '
    "ran: if it chained several shell commands, none of them ran, the earlier ones included"
)


#: What the notice says of the tool result when the rejection carried Crew's own
#: reason (KAS): the engine still puts its fixed "The user rejected this tool
#: call:" first, and the reason after it is the true one.
RESULT_CARRIES_REASON_NOTE = (
    "The tool result you were handed for it opens with the engine's fixed "
    '"The user rejected this tool call:", and the Kiro Crew reason after those '
    "words names the real cause."
)


def build_refusal_steer_notice(
    title: str,
    reason: str,
    *,
    cause: str = DENY_CAUSE_POLICY,
    credential_tool_hint: str = "",
    hook_name: str = "",
    reason_sent: bool = False,
) -> str:
    """Body of the in-band deny notice steered into the RUNNING turn.

    Sent BEFORE the permission rejection goes back on the wire, which is what
    makes it race-free: while the ``session/request_permission`` is still
    unanswered the turn is provably in flight, so the steer is queued rather than
    dropped, and kiro-cli folds it in at the next model-inference boundary — the
    one immediately after the rejected tool resolves. The model therefore learns
    why inside the SAME turn and no recovery continuation is needed.

    The notice must correct an attribution the model has already been handed:
    a rejected permission is reported to the model as a generic tool failure with
    no channel for the host to say more (ACP's permission response carries only
    ``outcome``/``optionId``). Naming kiro-cli's exact wording — measured against
    kiro-cli 2.19.1 — is what lets the model overwrite the wrong conclusion rather
    than hold both, and attributing the quote to that backend keeps the sentence
    true on another steer-capable harness whose wording has not been measured.
    ``title``/``reason`` must already be redacted by the caller.

    *cause* selects the wording. The distinction is not cosmetic: a policy block
    is a verdict the model must route around, an invalid tool name is the model's
    own malformed output and is the one case it can simply fix, a hook fault
    judged nothing at all, a batch cascade cut the group short without judging
    its members, and an expired approval prompt means nobody answered. Telling
    the model "safety policy" for any non-policy cause would send it looking for
    an allowed alternative to an action nobody refused.
    An unknown cause degrades to the policy wording rather than raising: a wrong
    noun is recoverable, and losing the notice would hand the model back
    kiro-cli's "user denied" with nothing to correct it.

    *hook_name* (already redacted) says a PreToolUse hook blocked the call: the
    clause names that hook (:data:`HOOK_BLOCK_CLAUSE`), and no rule id, class
    remediation or credential hint is derived, because the reason is the hook
    author's own words and the class guessed from them does not fit the call.

    *reason_sent* says the rejection goes out with Crew's own reason
    (:func:`host_reject_kwargs` returned one, KAS only): that tool result is not
    generic, so the notice says it already names the cause instead of calling it
    wrong. Pass ``bool(host_reject_kwargs(...))`` for the reject the caller sends.

    Returns "" when there is nothing to say, so a caller can treat the empty
    string as "no notice was sent" and fall back to the recovery continuation.
    """
    if not (title or "").strip() and not (reason or "").strip():
        return ""
    if not hook_name:
        cause = told_cause(reason, cause)
    clause, guidance = _DENY_CAUSE_TEXT.get(cause, _DENY_CAUSE_TEXT[DENY_CAUSE_POLICY])
    hook_block = bool(hook_name) and cause == DENY_CAUSE_POLICY
    if hook_block:
        clause = HOOK_BLOCK_CLAUSE.format(name=hook_name)
    what = f"{title}: {reason}" if reason else title
    # A catalog rule is named by its id first: the pattern alone is a regex the
    # model has to decode, beside a tool result that says the user refused. The
    # reason follows unchanged as the detail.
    rule_id = rule_id_for(reason) if cause == DENY_CAUSE_POLICY and not hook_block else None
    if rule_id:
        what = f"{title}: blocked by rule {rule_id}. Detail: {reason}"
    # Class-specific remediation, for the policy cause only. The non-policy
    # causes judged nothing about the action — an invalid tool name is the
    # model's own malformed output, a hook fault is a host fault, a cascaded
    # batch member was never reached, an expired approval prompt was simply
    # never answered, and a surface-policy refusal says only what the surface
    # permits — so naming a sanctioned alternative there would answer a
    # question nobody asked and imply the action itself had been refused.
    remediation = (
        remediation_for(reason, title, credential_tool_hint=credential_tool_hint)
        if cause == DENY_CAUSE_POLICY and not hook_block
        else ""
    )
    tail = f"\n\nHow to do this properly: {remediation}" if remediation else ""
    # "host notice", not "policy notice": the tag has to be true for every
    # cause, and only one of them IS a policy. Naming the ACTOR is also what the
    # notice exists to do — the model has just been told the user denied this, and
    # every sentence after this one is spent correcting that.
    result_note = (
        RESULT_CARRIES_REASON_NOTE
        if reason_sent
        else "The tool result you were handed for it is generic and wrong about who "
        'denied it — on kiro-cli it reads "User denied tool execution".'
    )
    return (
        f"[Kiro Crew host notice] The tool call you just made {clause}. "
        "This was NOT a user action — the user did not "
        f"cancel, reject, or interrupt anything. {result_note}\n\n"
        f"Blocked: {what}\n\n"
        "Do not apologise for a cancellation and do not ask the user whether to "
        f"retry. Decide and continue in this same turn: {guidance}{tail}"
    )


#: The first words of the reason Crew sends with a rejection it made itself. KAS
#: puts a one-time Deny's ``_meta.kiro.rejectionReason`` after its own fixed
#: "The user rejected this tool call:", so the reason has to overrule that prefix
#: before it says anything else.
HOST_REJECT_REASON_OPENER = "Not the user:"


def host_reject_reason(reason: str, *, cause: str = DENY_CAUSE_POLICY, hook_name: str = "") -> str:
    """The reason that rides Crew's OWN rejection of a call, for the tool result itself.

    A fixed sentence naming the cause (the clause the steered notice opens with)
    plus the first line of *reason* -- the rule line -- redacted again here, since
    the text reaches the model and the engine's own logs. Kept within
    :data:`~kiro_crew.rejection_reason.REJECTION_REASON_MAX_CHARS`, which the
    sender refuses rather than cuts.

    The steered notice is unchanged and still carries the whole reason and the
    guidance; this only puts "not the user" in the same message as the engine's
    wrong words, so a model that acts before the notice is folded in still knows.
    """
    from kiro_crew.rejection_reason import REJECTION_REASON_MAX_CHARS

    if not hook_name:
        cause = told_cause(reason, cause)
    clause, _ = _DENY_CAUSE_TEXT.get(cause, _DENY_CAUSE_TEXT[DENY_CAUSE_POLICY])
    # A hook's block names the hook, as the steered notice does (HOOK_BLOCK_CLAUSE).
    if hook_name and cause == DENY_CAUSE_POLICY:
        clause = HOOK_BLOCK_CLAUSE.format(name=hook_name)
    head = f"{HOST_REJECT_REASON_OPENER} Kiro Crew refused this call itself; it {clause}."
    line = next((part.strip() for part in (reason or "").splitlines() if part.strip()), "")
    line, _ = redact_exfiltration_urls(line)
    line, _ = redact_credentials(line)
    if not line:
        return head[:REJECTION_REASON_MAX_CHARS]
    label = " Reason: "
    room = REJECTION_REASON_MAX_CHARS - len(head) - len(label)
    # shortcut: a rule line longer than the engine's one reason is cut here; the
    # steered notice sent beside it carries the line whole.
    if len(line) > room:
        line = line[: max(room - 1, 0)] + "…"
    return f"{head}{label}{line}"


def host_reject_kwargs(
    event: Any, reason: str, *, cause: str = DENY_CAUSE_POLICY, hook_name: str = ""
) -> dict[str, str]:
    """``reject_tool`` keyword arguments for a rejection the HOST made: ``{}`` or ``{"reason": ...}``.

    Only a request that takes a reason gets one: ``AcpEvent.takes_rejection_reason``
    is True exactly when KAS offered its one-time Deny, the only answer KAS reads
    a reason on. Every other harness keeps the bare reject (the transports also
    send the key on KAS alone), and so does any caller whose event is not a real
    ``AcpEvent`` (``is True``, so a mock's truthy attribute is not taken for it).

    Separate from the person's own typed reason on purpose: a caller passes this
    straight to ``reject_tool`` and never through the paths that treat a sent
    reason as someone's words.
    """
    if getattr(event, "takes_rejection_reason", False) is not True:
        return {}
    return {"reason": host_reject_reason(reason, cause=cause, hook_name=hook_name)}


def person_reject_kwargs(event: Any, reason: str) -> dict[str, str]:
    """``reject_tool`` keyword arguments for a PERSON's own rejection: ``{}`` or a reason.

    *reason* is what the person typed with their Reject, already cleaned and
    refused over the cap (:func:`~kiro_crew.rejection_reason.rejection_reason_text`)
    where it arrived, and passed on as they wrote it: KAS puts it after its own
    "The user rejected this tool call:", which is true here. It goes only to a
    request that takes one, as :func:`host_reject_kwargs` checks; ``""`` keeps
    the bare reject.
    """
    if not reason or getattr(event, "takes_rejection_reason", False) is not True:
        return {}
    return {"reason": reason}


def decider_reject_kwargs(event: Any, decider: Any) -> dict[str, str]:
    """:func:`person_reject_kwargs` for a reason a channel *decider* was handed with a Deny.

    A decider answers with a bool, so a reason typed with the press that denied
    cannot ride the answer: a decider that can take one offers
    ``take_person_reason(request_id)``, which hands it over once. Any other
    decider, or none, gives the bare reject.
    """
    take = getattr(decider, "take_person_reason", None)
    reason = take(getattr(event, "request_id", "")) if callable(take) else ""
    return person_reject_kwargs(event, reason if isinstance(reason, str) else "")


async def steer_refusal_notice(
    provider: Any,
    title: str,
    reason: str,
    *,
    cause: str,
    bound_secs: float = STEER_NOTICE_BOUND_SECS,
    reason_sent: bool = False,
) -> str:
    """Steer a deny notice into the RUNNING turn, best-effort and bounded.

    The one spelling of "probe the capability, redact, build, send within a
    bound" shared by the deny sites that have no dashboard slot to render into:
    the native Slack handler's approval-timeout arm and the messaging
    ``TurnDriver``'s. (``chat_runner._steer_policy_notice`` adds the dashboard's
    display row and credential hint on top of the same steps.)

    Must be awaited while the ``session/request_permission`` is still
    unanswered — see :func:`build_refusal_steer_notice` for why that ordering is
    what makes the notice race-free. Opt-in by positive capability
    (``provider.supports_refusal_steer``), never by harness identity; ``getattr`` because
    the reject paths also run against minimal test doubles. *title* is redacted
    here (it is provider-authored text); *reason* is the caller's own wording.
    *reason_sent* is :func:`build_refusal_steer_notice`'s.

    Returns the notice that was written, or ``""`` when nothing was sent: no
    capability, nothing to say, a steer failure, or the bound expiring. Every
    ``Exception`` is swallowed at debug — the caller's reject must still run —
    while ``CancelledError`` propagates, because the caller is the one that
    knows how to answer the wire while it unwinds.
    """
    # The capability probe lives in ``steer_notice_into_refused_turn`` alone,
    # so the gate has one spelling; building first only costs a redaction pass.
    try:
        title_safe, _ = redact_exfiltration_urls(title or "")
        title_safe, _ = redact_credentials(title_safe)
        notice = build_refusal_steer_notice(
            title_safe, reason, cause=cause, reason_sent=reason_sent
        )
    except Exception:
        logger.debug("deny-cause steer notice failed; the reject still runs", exc_info=True)
        return ""
    if not notice:
        return ""
    sent = await steer_notice_into_refused_turn(provider, notice, bound_secs=bound_secs)
    return notice if sent else ""


async def steer_notice_into_refused_turn(
    provider: Any,
    notice: str,
    *,
    bound_secs: float = STEER_NOTICE_BOUND_SECS,
    origin: str = STEER_ORIGIN_AUTOMATION,
) -> bool:
    """Send an already-built *notice* into the turn of a call being refused.

    The probe-and-bounded-send half of :func:`steer_refusal_notice`, shared
    with callers that author their own text: ``kirocrew chat``'s ``o`` answer
    steers the person's typed reply this way, and a sub-agent run steers its
    turn-limit warning (``subagent_manager.limit_bail``) ahead of approving the
    call it goes with. Same ordering contract -- await it
    while the ``session/request_permission`` is still unanswered -- and the same
    capability gate, ``supports_refusal_steer``. The caller owns redaction of
    whatever it put in *notice*. *origin* says who wrote it: Crew's own notice
    by default, ``STEER_ORIGIN_USER`` for text the person typed.

    True only when the provider accepted the write. No capability, an empty
    notice, a steer failure, or the bound expiring is False and swallowed at
    debug -- the caller's reject must still run -- while ``CancelledError``
    propagates to the caller, which knows how to answer the wire as it unwinds.

    A refusal notice names the call (its title, the tool's own arguments), so the
    running turn stops being a Bot's own check-in before it goes
    (``slack.turn_requester.end_bound_goal_checkin``).
    """
    if not notice or not getattr(provider, "supports_refusal_steer", False):
        return False
    from kiro_crew.slack.turn_requester import end_bound_goal_checkin

    end_bound_goal_checkin()
    try:
        sent = await asyncio.wait_for(provider.steer(notice, origin=origin), timeout=bound_secs)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("refused-turn steer failed; the reject still runs", exc_info=True)
        return False
    # A provider that answers False did not write the notice; report that
    # honestly rather than claim a message the model never received.
    return sent is not False


#: How many times one sub-agent run resumes a turn its backend ended because the
#: host refused a call. Each resume is a fresh model turn that may hit the gate
#: again, so the count is bounded; past it the backend's ending stands.
REFUSED_TURN_RESUME_MAX = 3


def build_refused_turn_resume_prompt(title: str, reason: str, *, cause: str) -> str:
    """The prompt that resumes a turn the backend ended on a host refusal.

    Codex answers its only reject option for a shell command (``cancel``,
    ``ReviewDecision::Abort``) by aborting the WHOLE turn, so the steered notice
    never reaches a model inference and the model is left with ``aborted by
    user``. opencode answers a reject by closing the call with its stock "user
    rejected permission" text and ending the turn ``end_turn``, so the model
    never reads the reason either. The sub-agent run sends this as the next
    prompt on the same session instead: the same notice, plus the fact that the
    turn was stopped. *title*
    and *reason* are redacted here, as :func:`steer_refusal_notice` does.
    Returns ``""`` when there is nothing to say.
    """
    cause = told_cause(reason, cause)  # the redactor below drops a HostSaid's
    title_safe, _ = redact_exfiltration_urls(title or "")
    title_safe, _ = redact_credentials(title_safe)
    reason_safe, _ = redact_exfiltration_urls(reason or "")
    reason_safe, _ = redact_credentials(reason_safe)
    notice = build_refusal_steer_notice(title_safe, reason_safe, cause=cause)
    if not notice:
        return ""
    return (
        f"{notice}\n\nThe backend ended your previous turn when this call was "
        "refused, so the refused call did not run. Continue the task from where "
        "you stopped, in a way the host allows."
    )
