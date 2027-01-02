"""The monitoring-loop tools: arming, inspecting, updating and stopping a session's loop.

``monitor_start`` arms the prompt loop and ``monitor_watch`` the structured monitor;
``monitor_inspect`` reads the monitor bound to the caller's session, ``monitor_update``
changes it, and ``monitor_stop`` and ``autonudge_stop`` end it. The tools that change a
loop resolve a strict session identity and emit a session directive through
:func:`~kiro_crew.mcp_tools.control_parts.directive._emit_directive`; the context refusal
and the arming preflight refusal that some of them run first are defined here.

This module is an owner of :mod:`kiro_crew.mcp_tools.control`, which serves every name
here and stays the import path and the patch seam: a patch through it reaches this module
too (:mod:`kiro_crew._facade_mirror`). It never imports the facade.
"""

from __future__ import annotations

import json
import time
from typing import Any

from kiro_crew import autonudge, mcp_core
from kiro_crew.autonudge_judge import screen_phrase
from kiro_crew.autonudge_judge_phrases import ungated_cost_phrase
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_tools._limits import _MONITOR_DEFAULT_MAX_CYCLES
from kiro_crew.mcp_tools.control_parts.directive import _emit_directive
from kiro_crew.monitoring.also_wake import ALSO_WAKE_KIND_REFUSAL, ALSO_WAKE_KINDS
from kiro_crew.monitoring.limits import runtime_ceiling_secs
from kiro_crew.monitoring.models import (
    DEFAULT_MONITOR_AGENT_TURNS,
    DEFAULT_MONITOR_CADENCE_SECS,
    DEFAULT_MONITOR_PROVIDER_ERRORS,
    DEFAULT_MONITOR_RUNTIME_SECS,
    DEFAULT_MONITOR_TOKENS,
    MAX_MONITOR_CHECK_NAMES,
    PULL_REQUEST_SUPERSEDED_INCOMPLETE_IDENTITY,
    agent_stop_admits_rearm,
    retained_outcome_blocks_rearm,
)
from kiro_crew.monitoring.targets import normalize_pull_request_target
from kiro_crew.security import (
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.validation import (
    AUTONUDGE_STOP_SCHEMA,
    MONITOR_INSPECT_SCHEMA,
    MONITOR_START_SCHEMA,
    MONITOR_STOP_SCHEMA,
    MONITOR_UPDATE_SCHEMA,
    MONITOR_WATCH_SCHEMA,
    ValidationError,
    validate_judge_spec,
    validate_tool_args,
)


def autonudge_stop(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, AUTONUDGE_STOP_SCHEMA)

    # Resolve the current session's binding key and stop any loop on it.
    # STRICT resolution via the shared gate (env-var only, no PID walk): this
    # tool mutates another process's persistent loop state, and a subagent
    # lives under the parent slot's process tree — a PID-walk would let it
    # silently stop the PARENT session's loop (matches set_project's rule).
    # Resolve-half only: an empty key deliberately does NOT refuse here — it
    # falls through to the directive, whose consumer resolves its own session.
    sk, _ = mcp_core.require_strict_session_key("autonudge_stop")
    # Stateless: emit a directive; the session-aware consumer
    # (chat_runner) resolves the loop by ITS OWN session and stops it. The
    # tool carries no session identity — sk is used only to short-circuit a
    # context where a directive can never be applied (cron/hook/subagent).
    if mcp_core._autonudge_binding_key(sk) is None and sk:
        return (
            "No auto-nudge loop to stop: this tool only works from within "
            "a dashboard, Slack, Discord, or Webex session "
            f"(current session_key={sk!r})."
        )
    return _emit_directive(
        "autonudge_stop",
        {"reason": str(args.get("reason") or "").strip()},
        # NOT a confirmation, and worded so a model cannot read it as one: this
        # tool resolves no session, so it cannot know whether a loop is bound
        # here. The consumer applies the stop and records the real outcome —
        # including "nothing was stopped" when the binding resolves no loop —
        # onto the transcript, so a caller that reads this as success would be
        # acting on an unverified claim.
        "Stop REQUESTED for this session's auto-nudge loop. This is not "
        "confirmation that a loop was found or stopped; the applied outcome is "
        "recorded separately and may report that nothing was stopped. In a Bot's "
        "chat or a Bot's worker session that outcome arrives as an [Automation "
        "notice] message that starts a new turn.",
    )


def monitor_start(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, MONITOR_START_SCHEMA)
    # STRICT resolution via the shared gate (env-var only, no PID walk):
    # monitor_start creates a persistent unattended loop that repeatedly runs
    # tools in the bound session. A subagent under the parent's process tree
    # must NOT be able to PID-walk into the parent's identity and mint a loop
    # the parent user never asked for (crosses the session authorization
    # boundary). Resolve-half only: the short-circuit below is on context,
    # not identity, so an empty key falls through to the directive.
    sk, _ = mcp_core.require_strict_session_key("monitor_start")
    # Stateless: only short-circuit contexts where a directive can
    # never be applied (cron/hook/subagent). The session-aware consumer
    # (chat_runner) supplies the binding key and arms the loop.
    if mcp_core._autonudge_binding_key(sk) is None and sk:
        return (
            "monitor_start only works from within a dashboard, Slack, Discord, "
            f"or Webex session (current session_key={sk!r}). For other "
            "contexts use cron_add or a HEARTBEAT.md task."
        )
    message = args["message"].strip()
    if not message:
        return "monitor_start: message must not be empty."
    interval_secs = int(args.get("interval_secs") or 300)
    # The cycle cap is set once the gate is known, below. The runtime defaults to
    # the operator's ceiling (``monitoring.max_runtime_secs``, 7 days as shipped):
    # the one runaway backstop for a loop whose caller chose no budget.
    raw_max = args.get("max_cycles")
    max_runtime_secs = int(args.get("max_runtime_secs") or runtime_ceiling_secs())
    # The one escape from gating, and deliberately an opt-OUT: ``gate`` defaults
    # to on, and ``gate: false`` is for the minority of loops whose duty is to act
    # WHILE the subject is quiet (refresh a heartbeat, chase a silent reviewer,
    # rebase onto a moving base), which otherwise have no control but the wording
    # of their own instruction, a fragile thing to key a cadence on. An opt-in
    # would leave ungated every loop whose caller never asked, and callers leave
    # a default in place.
    gate = args.get("gate")
    gate = True if gate is None else bool(gate)
    # Infer from the message AS IT WILL BE STORED. The authorizer redacts
    # exfiltration URLs and credentials at its own chokepoint before persisting,
    # so a subject named by a URL the redactor rewrites survives here but not
    # there -- and the ack would then promise gating for a loop that is armed
    # ungated. Applying the same transform first makes the disclosure describe
    # the loop that will actually exist.
    stored_message, _ = redact_exfiltration_urls(message)
    stored_message, _ = redact_credentials(stored_message)
    # ``banner`` is CONDITIONAL, unlike the fields above: a caller that sets no
    # banner must see the payload shape it saw before, because the tool's
    # contract test asserts this dict by EXACT equality. The applier reads it
    # with ``.get``, so absent and empty mean the same thing there.
    banner = str(args.get("banner") or "").strip()
    # The SUBJECT, when the caller names one. Validated by the schema's allowed set, so
    # anything here is already the one supported kind.
    watch = str(args.get("watch") or "").strip()
    # The judge brief, bounded HERE rather than at the applier: this is the surface
    # the owner typed it at, so a refusal names the field they can fix. The schema
    # only says the value is an object; these are the bounds on what it may hold.
    try:
        judge_spec = validate_judge_spec(args.get("judge"))
    except ValidationError as exc:
        return f"monitor_start: {exc.field}: {exc.message}"
    # After the brief is validated, because the brief's own ``targets`` list is the
    # FIRST place the subject is looked for -- a loop naming its pull request there
    # and not in the message is gated, and an ack derived from the message alone
    # would tell its caller the opposite. Scrubbed for the same reason the message
    # above is: the disclosure has to describe the loop that will actually exist.
    #
    # ``gate or watch`` mirrors the service's own fold: an explicit watch gates on its
    # own, so an ack derived from ``gate`` alone would promise a plain re-injection for a
    # loop that is about to be armed gated. ``slot_key`` is what makes a work-ledger
    # subject resolvable at all -- a session's key is not in its own prose -- and it is
    # the BINDING key, the same one the applier passes, so the ack names the subject the
    # loop will actually carry rather than a second derivation of it.
    #
    # ``session_texts`` is the session log a bare ``PR <number>`` resolves against. The
    # MCP server's run of this handler is off the gateway's loop, so it reads it there.
    # The gateway's directive replay runs this handler ON its event loop and discards
    # the ack, so that run skips the read: the applier reads the log off-loop itself.
    binding_key = str(mcp_core._autonudge_binding_key(sk) or "")
    session_texts = (
        None
        if mcp_core.directive_capture_active()
        else autonudge.read_session_texts(stored_message, binding_key, watch)
    )
    gated = (
        autonudge.infer_monitor(
            stored_message,
            time.time(),
            judge=autonudge.scrubbed_judge_spec(judge_spec) if judge_spec else None,
            watch=watch,
            slot_key=binding_key,
            session_texts=session_texts,
        )
        if (gate or watch)
        else None
    )
    # No cap by default on a GATED loop: a quiet tick costs no turn, the gate's own
    # quiet floor bounds silence, and the model ends the loop itself by checking live
    # state, sending one final report, then stopping it. A loop that re-injects every
    # interval (``gate=false``, or no subject to observe) keeps the default cap.
    if raw_max is not None:
        max_cycles = int(raw_max)
    else:
        max_cycles = 0 if gated is not None else _MONITOR_DEFAULT_MAX_CYCLES
    # A work-ledger patrol takes no bound or cadence from the model at all: the one
    # patrol interval, no cycle cap, and the runtime ceiling as its one backstop
    # (rfc-permanent-patrol.md), so a self-armed patrol matches the default one.
    if watch == "work-ledger":
        from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS

        interval_secs = PATROL_INTERVAL_SECS
        max_cycles, max_runtime_secs = 0, runtime_ceiling_secs()
    # Before the payload is built, so the emitted dict is byte-identical to what
    # it was (its shape is asserted by exact equality in the contract test) and a
    # certain refusal is reported instead of acknowledged.
    preflight_refusal = _arming_preflight_refusal("monitor_start", sk)
    if preflight_refusal:
        return preflight_refusal
    payload: dict[str, Any] = {
        "message": message,
        "idle_secs": interval_secs,
        "max_cycles": max_cycles,
        "max_runtime_secs": max_runtime_secs,
        "gate": gate,
    }
    if banner:
        payload["banner"] = banner
    # CONDITIONAL for the reason ``banner`` and ``judge`` are: a caller that names no
    # watch must produce the payload shape it produced before this field existed, which
    # the contract test asserts by exact equality. The applier reads it with ``.get``, so
    # absent and empty agree there.
    if watch:
        payload["watch"] = watch
    # CONDITIONAL, like ``watch``: set only when the default cap was chosen because
    # this run saw no subject. The gateway's replay of this handler skips the session
    # log, so a bare ``PR <n>`` it cannot resolve lands here; the applier re-reads the
    # log off-loop and drops the cap if the loop is gated after all.
    if raw_max is None and gate and gated is None:
        payload["max_cycles_default"] = True
    # CONDITIONAL for the reason ``banner`` is: a caller that arms no judge must see
    # the payload shape it saw before, which the contract test asserts by exact
    # equality. The applier reads it with ``.get``, so absent and empty agree there.
    if judge_spec:
        payload["judge"] = judge_spec
    if "deliver" in args:
        # The gateway's replay reads no session log, so a bare ``PR <n>`` it cannot
        # resolve is resolved by the applier, which reads the log off-loop and refuses
        # there, with its notice, when the log names no single pull request.
        deferred = gated is None and session_texts is None and mcp_core.directive_capture_active()
        return _events_start(payload, gated, watch=watch, deferred=deferred)
    # Say whether this loop will be GATED, in the ack, at the surface that armed
    # it. This calls the SCHEDULER'S OWN decision function rather than
    # re-deriving the answer from the target: a subject can infer cleanly and
    # still fail to form a valid monitor, so a second evaluation could claim a
    # gate the loop never got -- and a disclosure that can be wrong is worse than
    # none. Without any disclosure the ack promises a plain re-injection "every
    # {interval}s", which for a gated loop is untrue.
    return _emit_directive(
        "monitor_start",
        payload,
        (
            "Monitor loop requested on this session: "
            + (
                f"observing {gated.target} every {interval_secs}s and "
                "re-injecting the message only when the tick needs you -- "
                f"{screen_phrase()}, and a raised wake lands up to about "
                "one interval after the tick that saw it"
                + (f" and the {max_cycles} cap counts delivered turns" if max_cycles else "")
                if gated is not None
                else f"the message will re-inject every {interval_secs}s"
            )
            + " (user messages defer a due "
            "fire to their turn's end without restarting the countdown)"
            + (f", stopping after {max_cycles} cycles" if max_cycles else ", with NO cycle cap")
            + (
                f", runtime budget {max_runtime_secs}s (awake time while the gateway "
                "runs; a restart counts the time since created_ts on the wall clock)"
                if max_runtime_secs
                else ""
            )
            + "."
            + ("" if gated is not None else " " + ungated_cost_phrase())
            + " Do not check it yourself meanwhile. Go on with other work; with none left, reply "
            "with one line and end your turn. Arming happens when this turn's result is "
            "processed, so this ack cannot confirm it; the outcome is "
            'a transcript notice on this session — "Automation loop armed: '
            'loop <id> … next wake …" or "Automation loop NOT armed: <reason> '
            "[status N]\" — and the applier's own result replaces this text. If it "
            "says NOT armed, read the reason before trying again. Only a live "
            "dashboard/Slack/Discord/Webex session can host a loop. Once live state meets the exit condition, send "
            "ONE final report, then monitor_stop (or autonudge_stop) in a later "
            "step; a spent bound is "
            "a backstop, "
            "not a finish. From dashboard, Slack, or Discord, use monitor_update "
            "if the instruction goes stale; on Webex, stop this loop and create "
            "a new finite one instead."
        ),
    )


def _monitor_context_refusal(
    tool_name: str,
    session_key: str,
    message: str,
    *,
    error: str = "unsupported_session_binding",
) -> str:
    """Return a failed tool result and retain the security-relevant refusal."""
    mcp_core.sel().log_tool_invocation(
        session_key=session_key or "mcp_core",
        source="mcp",
        tool_name=tool_name,
        outcome="denied",
        error=error,
    )
    return f"Error: {message}"


def _arming_preflight_refusal(
    tool_name: str, session_key: str, *, also_wake_on: bool = False
) -> str:
    """Refuse IN BAND when the turn boundary is certain to refuse this call.

    Two causes are certain from one reading: the session cannot host a loop at
    all (its memory mode, reported as ``hosting_refusal`` by the authorizer's own
    :func:`kiro_crew.autonudge_authz.loop_hosting_refusal`, so the text here is
    the text the authorizer denies with), or a retained stop holds the binding.
    The memory-mode half skips ``monitor_update`` on a legacy timer loop, whose
    authorizer has no memory-mode rule.

    An arming tool answers the model over its own pipe DURING the turn, while
    ``apply_session_directive`` runs after the turn's result is processed. A
    refusal decided there cannot reach the model in the arming turn, so without a
    preflight the model ends its turn holding a "requested" ack for a monitor that
    does not exist. This is the only place that can say otherwise in time.

    Reads the endpoint ``monitor_inspect`` already reads, so it grants no new
    capability, and NEVER writes: clearing retained evidence stays owner-only.

    SKIPPED ENTIRELY during gateway-side directive replay
    (:func:`mcp_core.directive_capture_active`). That run discards this text, and
    the read would be a blocking loopback request to the very gateway whose event
    loop is synchronously waiting on this call -- it could not be answered, and
    every co-hosted session would stall until the timeout. Nothing is lost: the
    preflight exists to reach the MODEL in the arming turn, which only the MCP-side
    run can do, and the turn boundary still refuses the arm on its own.

    Fails OPEN -- an unreadable gateway returns ``""`` and the caller emits as
    before, because failing closed would let one bad read block all arming. The
    turn boundary remains the enforcement point, so both TOCTOU directions are
    benign: a record cleared just after the read costs one retryable refusal, and
    one written just after it is still caught authoritatively.

    The retained-stop half covers the STRUCTURED record, the only one the endpoint
    reports an outcome for. A paused legacy timer loop reads as ``autonudge_loop`` with no outcome
    and is left to the existing create-only refusal, except one the gateway loaded held
    (``unverified_row``), which an arm is certain to be refused on.

    *also_wake_on* marks a ``monitor_update`` carrying that field, which the same
    reading refuses on a plain loop or on a watch of another kind.

    A stop this session's own agent made (``agent_stop_admits_rearm``) blocks no
    arm, as at the turn boundary; only ``monitor_update`` is told the watch ended.
    """
    if mcp_core.directive_capture_active():
        return ""
    try:
        reading = mcp_core._get("/api/autonudge/session-monitor", session_key=session_key)
    except Exception:
        return ""
    if not isinstance(reading, dict) or reading.get("error"):
        return ""
    hosting_refusal = reading.get("hosting_refusal")
    # A legacy timer loop is updated through ``authorize_and_update_nudge``,
    # which applies no memory-mode rule (it also carries pause), so an update to
    # one is not refused at the turn boundary and must not be refused here. A
    # slot tightened to temporary after the loop was armed can still shrink or
    # pause it.
    legacy_update = tool_name == "monitor_update" and isinstance(
        reading.get("autonudge_loop"), dict
    )
    if isinstance(hosting_refusal, str) and hosting_refusal.strip() and not legacy_update:
        not_done = (
            "no monitor was changed" if tool_name == "monitor_update" else "no loop was armed"
        )
        return (
            f"{tool_name}: NOT applied — {hosting_refusal.strip()}. This session's "
            "memory mode cannot be relaxed, so the same call will be refused every "
            f"time. Tell the user in this turn that {not_done}, and do NOT report "
            "monitoring as started or changed. A persistent session can host the loop."
        )
    if reading.get("on_events") and tool_name != "monitor_update":
        # The chat's watch on MCP events holds no place, so it neither blocks nor is
        # replaced by an arm; the turn boundary judges the arm without it.
        return ""
    if also_wake_on:
        monitor_kind = (reading.get("monitor") or {}).get("kind")
        if isinstance(reading.get("autonudge_loop"), dict):
            return (
                "monitor_update: NOT applied — also_wake_on is available only on a "
                "structured watch (monitor_watch), and this session runs a plain "
                "monitor_start loop; nothing was changed."
            )
        if isinstance(monitor_kind, str) and monitor_kind not in ALSO_WAKE_KINDS:
            return f"monitor_update: NOT applied — {ALSO_WAKE_KIND_REFUSAL}."
    if reading.get("active"):
        return ""
    loop = reading.get("autonudge_loop")
    gate_state = (loop.get("watch") if isinstance(loop, dict) else None) or {}
    gate_outcome = gate_state.get("outcome") if isinstance(gate_state, dict) else None
    if (
        tool_name != "monitor_update"
        and reading.get("monitor") is None
        and isinstance(loop, dict)
        and not loop.get("active")
        and loop.get("stopped_reason") == autonudge.UNVERIFIED_ROW_REASON
        and (
            not gate_outcome
            or retained_outcome_blocks_rearm(gate_outcome, gate_state.get("stopped_reason"))
        )
    ):
        # The turn boundary refuses to replace this held loop (``_stopped_row_is_replaceable``)
        # unless its gate recorded a re-armable outcome, which it judges the row by instead.
        return (
            f"{tool_name}: NOT applied — this session's loop is held stopped "
            f"({autonudge.UNVERIFIED_ROW_REASON}): {autonudge.UNVERIFIED_ROW_HOLD_DETAIL}. "
            "Only the session's "
            "owner can do that, so tell the user that is the one step needed, and do NOT "
            "report monitoring as started."
        )
    if tool_name == "monitor_update":
        finished = _finished_watch(reading)
        if finished:
            return (
                f"monitor_update: NOT applied — this session's loop already ended: "
                f"{finished}. An ended loop cannot be updated or retargeted, so no "
                "loop is watching anything now. To watch a new subject, call "
                "monitor_start in this turn; do NOT report monitoring as changed."
            )
    monitor = reading.get("monitor")
    if not isinstance(monitor, dict):
        return ""
    outcome = monitor.get("outcome")
    if not retained_outcome_blocks_rearm(outcome, monitor.get("stopped_reason")):
        return ""
    target = str(monitor.get("target") or "").strip()
    on_target = f" on {target}" if target else ""
    if agent_stop_admits_rearm(outcome, monitor.get("stopped_reason")):
        if tool_name != "monitor_update":
            return ""
        return (
            f"monitor_update: NOT applied — this session stopped its own monitor"
            f"{on_target}, so it has ended and cannot be updated or retargeted. To "
            "watch a pull request, call monitor_watch in this turn; do NOT report "
            "monitoring as changed."
        )
    return (
        f"{tool_name}: NOT applied — this session's automation binding still holds a "
        f"STOPPED monitor{on_target} whose outcome ({outcome}) is retained as "
        "evidence, so a re-arm here is refused and nothing would be watched. Only the session's owner can clear it, from the "
        "dashboard's goal/automation popover (Clear), after which this call will "
        "succeed. Tell the user that is the one step needed, and do NOT report "
        "monitoring as started. Use monitor_inspect to read the retained record."
    )


def _finished_watch(reading: dict[str, Any]) -> str:
    """Why the loop in a session-monitor *reading* ended on its subject, or ``""``.

    The turn boundary refuses ``monitor_update`` on such a loop whatever the patch
    (a finished subject is not a bound to raise), so the refusal is certain here.
    """
    loop = reading.get("autonudge_loop")
    if isinstance(loop, dict):
        if (
            not loop.get("active")
            and loop.get("stopped_reason") == autonudge.MONITOR_TERMINAL_REASON
        ):
            return "its pull request merged or closed"
        return ""
    monitor = reading.get("monitor")
    if not isinstance(monitor, dict):
        return ""
    outcome = monitor.get("outcome")
    # A retained stop (a user's, say) is not "ended on its subject": its remedy is the
    # owner's Clear, which the retained-stop refusal below names.
    if outcome and not retained_outcome_blocks_rearm(outcome, monitor.get("stopped_reason")):
        target = str(monitor.get("target") or "").strip()
        return f"its watch{f' on {target}' if target else ''} finished ({monitor.get('outcome')})"
    return ""


def _parsed_pull_request_target(kind: Any, raw: Any) -> tuple[str, str]:
    """Return ``(url, "")`` for a valid PR target, or ``("", "Error: …")``.

    Guard normalization before emitting a new monitor. Target normalization
    raises, and a raise from a directive tool escapes this server's own return path: the
    JSON-RPC layer turns it into the same ``"Error: …"`` text, but past the point
    that tags a decline as a refusal, so the consumer reads it as a LOST directive
    marker and fires the WARNING reserved for a transport regression. Guarding the
    two sites separately would let a second site go unguarded; a
    single seam makes the next caller correct by construction.
    """
    try:
        return (
            normalize_pull_request_target(
                str(kind),
                str(raw),
                gitlab_hosts=KiroCrewConfig.load().dashboard.gitlab_hosts,
            ),
            "",
        )
    except ValueError as exc:
        return "", f"Error: {exc}"


def _parsed_also_wake_on(
    args: dict[str, Any], kind: Any, target: str
) -> tuple[list[str] | None, str]:
    """Return the normalized ``also_wake_on`` list (``None`` when absent), or an error.

    Entries are parsed by the GitHub rules, the one kind that takes the field; an
    entry equal to *target* (empty on an update) or a repeat collapses.
    """
    raw = args.get("also_wake_on")
    if raw is None:
        return None, ""
    if kind not in ALSO_WAKE_KINDS:
        return None, f"Error: {ALSO_WAKE_KIND_REFUSAL}."
    extras: list[str] = []
    for entry in raw:
        extra, error = _parsed_pull_request_target("github_pull_request", entry)
        if error:
            return None, f"{error} (also_wake_on)"
        if extra != target and extra not in extras:
            extras.append(extra)
    return extras, ""


#: The ``monitor_watch`` arguments a watch on MCP events does not take yet. An extra that
#: cannot be read fails the server's whole poll, so it would count against the watch,
#: which the recorded decision on extras rules out (docs/decisions/, also_wake_on).
EVENTS_UNUSED_ARGS = ("also_wake_on",)


def _events_watch(args: dict[str, Any], payload: dict[str, Any]) -> str:
    """The ``monitor_watch`` directive with ``deliver: "events"``: the same watch, with
    the same arguments and defaults, run by the Event service on the gateway's
    ``kirocrew-watch`` (applied by ``session_directive_apply_monitor._monitor_watch_events``)
    instead of a monitor loop."""
    unused = [field for field in EVENTS_UNUSED_ARGS if field in args]
    if unused:
        return (
            f'Error: monitor_watch with deliver: "events" does not take {", ".join(unused)} '
            "yet. Leave it out, or call monitor_watch without deliver to wait on other "
            "pull requests too."
        )
    if args["kind"] != "github_pull_request":
        # Only gh is handed to the server the gateway owns (``owned_targets.owned_env``).
        return f'Error: deliver: "events" watches GitHub pull requests only, not {args["kind"]}.'
    # The applier asks the switch again; in the gateway's own replay of this call a read
    # here would block its event loop (``_arming_preflight_refusal`` says why).
    if (
        not mcp_core.directive_capture_active()
        and not KiroCrewConfig.load().mcp_gateway.event_subscriptions.enabled
    ):
        return (
            'Error: monitor_watch with deliver: "events" needs MCP event subscriptions, '
            "which are off on this Kiro Crew (mcp_gateway.event_subscriptions.enabled). "
            "Call it without deliver to arm a monitor instead."
        )
    return _emit_directive(
        "monitor_watch",
        {**payload, "deliver": "events"},
        "Watch on MCP events requested for this session; it is set up when this turn's "
        "result is processed. Do not check the pull request yourself meanwhile. Go on with "
        "other work the request still needs; with none left, reply with one line saying the "
        "watch was requested and end your turn. "
        'The outcome is a transcript notice: "Automation loop armed: …" or '
        '"Automation loop NOT armed: <reason> [status N]". It wakes this chat as a '
        "structured monitor does, with a [Monitor wake] turn, and stops itself as one does. "
        'list(kind: "subscriptions") shows it, and cancel with its evs_ id ends it; '
        "monitor_stop does not.",
    )


def _events_start(
    payload: dict[str, Any], gated: Any, *, watch: Any, deferred: bool = False
) -> str:
    """The ``monitor_start`` directive with ``deliver: "events"``: the same gated watch of
    one GitHub pull request, run by the Event service on the gateway's ``kirocrew-watch``
    (applied by ``session_directive_apply_monitor._gated_initial``). *deferred*: this run
    read no session log, so a bare ``PR <number>`` is left to the applier."""
    if not payload["gate"] or watch:
        return (
            'Error: monitor_start with deliver: "events" runs a gated pull-request watch, '
            "so it takes neither gate: false nor watch. Call it without deliver instead."
        )
    if payload.get("banner"):
        return (
            'Error: monitor_start with deliver: "events" takes no banner: the chat shows '
            "the watch's wake, not a banner. Call it without banner, or without deliver."
        )
    from kiro_crew import probes
    from kiro_crew.events import pr_watch_gated
    from kiro_crew.monitoring import gated_rules

    stored, _ = redact_exfiltration_urls(str(payload["message"]))
    stored, _ = redact_credentials(stored)
    if len(stored.strip()) > pr_watch_gated.MESSAGE_CHARS_MAX:
        return 'Error: monitor_start with deliver: "events" is refused: ' + (
            pr_watch_gated.message_too_long(pr_watch_gated.MESSAGE_CHARS_MAX)
        )

    if gated_rules.names_a_session(str(payload["message"]), payload.get("judge")):
        return (
            'Error: monitor_start with deliver: "events" is refused: '
            + gated_rules.SESSION_TARGET_REFUSAL
        )
    bare = deferred and autonudge.targets.bare_pull_request_number(payload["message"]) is not None
    if not bare and (gated is None or gated.kind != probes.GH_PR):
        return (
            'Error: monitor_start with deliver: "events" watches ONE GitHub pull request: '
            "name it by its full URL in the message, or call it without deliver."
        )
    if (
        not mcp_core.directive_capture_active()
        and not KiroCrewConfig.load().mcp_gateway.event_subscriptions.enabled
    ):
        return (
            'Error: monitor_start with deliver: "events" needs MCP event subscriptions, '
            "which are off on this Kiro Crew (mcp_gateway.event_subscriptions.enabled). "
            "Call it without deliver to start a monitor loop instead."
        )
    return _emit_directive(
        "monitor_start",
        {**payload, "deliver": "events"},
        f"Watch on MCP events requested for this session, observing "
        f"{gated.target if gated is not None else 'the pull request'}; it is "
        "set up when this turn's result is processed. Reply with one line saying the watch "
        'was requested, then end your turn. The outcome is a transcript notice: "Automation '
        'loop armed: …" or "Automation loop NOT armed: <reason> [status N]". It wakes this '
        "chat with your message as this loop would, only when a tick needs you. "
        'list(kind: "subscriptions") shows it, and cancel with its evs_ id ends it; '
        "monitor_stop does not.",
    )


def monitor_watch(name: str, args: dict[str, Any]) -> str:
    """Validate and emit a session-bound structured monitor directive."""
    args = validate_tool_args(args, MONITOR_WATCH_SCHEMA)
    sk, strict_err = mcp_core.require_strict_session_key(
        "monitor_watch requires an authenticated strict session binding. "
        "No process-ancestor fallback is used."
    )
    if not sk:
        return _monitor_context_refusal("monitor_watch", sk, strict_err)
    if mcp_core._structured_monitor_binding_key(sk) is None:
        return _monitor_context_refusal(
            "monitor_watch",
            sk,
            "monitor_watch only works from within a dashboard, Slack, or "
            f"Discord session (current session_key={sk!r}).",
        )
    target, target_error = _parsed_pull_request_target(args["kind"], args["target"])
    if target_error:
        return target_error
    also_wake_on, also_wake_error = _parsed_also_wake_on(args, args["kind"], target)
    if also_wake_error:
        return also_wake_error
    # AFTER target validation so a malformed target keeps its own specific error,
    # and before the directive is emitted so the model is never handed a
    # success-shaped ack for an arm a retained stop guarantees will be refused.
    preflight_refusal = _arming_preflight_refusal("monitor_watch", sk)
    if preflight_refusal:
        return preflight_refusal
    payload = {
        "kind": args["kind"],
        "target": target,
        "objective": args["objective"],
        "cadence_secs": int(args.get("interval_secs") or DEFAULT_MONITOR_CADENCE_SECS),
        # Omitted: the default capped to the operator ceiling, as for monitor_start.
        "max_runtime_secs": int(
            args.get("max_runtime_secs")
            or min(DEFAULT_MONITOR_RUNTIME_SECS, runtime_ceiling_secs())
        ),
        # Tested for None rather than truthiness: 0 is the unlimited sentinel here
        # and is falsy, so `or` would silently replace an explicit "no ceiling"
        # with the default. The siblings keep `or` because 0 is invalid for them.
        "max_agent_turns": (
            DEFAULT_MONITOR_AGENT_TURNS
            if args.get("max_agent_turns") is None
            else int(args["max_agent_turns"])
        ),
        "max_tokens": int(args.get("max_tokens") or DEFAULT_MONITOR_TOKENS),
        "max_provider_errors": int(
            args.get("max_provider_errors") or DEFAULT_MONITOR_PROVIDER_ERRORS
        ),
        "wake_instructions": str(args.get("wake_instructions") or "").strip(),
        "wake_on_terminal": bool(args.get("wake_on_terminal")),
    }
    if "deliver" in args:
        return _events_watch(args, payload)
    if also_wake_on:
        payload["also_wake_on"] = also_wake_on
    return _emit_directive(
        "monitor_watch",
        payload,
        # Non-committal by construction: arming happens when this turn's result is
        # processed, so no text produced here can confirm it. It must therefore name
        # the NOT-armed notice, or a refused arm reads as monitoring started.
        "Structured monitor requested for this session; application is still pending. "
        "Do not check the pull request yourself meanwhile. Go on with other work the request "
        "still needs; with none left, reply with one line saying the watch was requested and "
        "end your turn. "
        "Arming happens when this turn's result is processed, so "
        "this ack cannot confirm it; the outcome is reported as a transcript notice "
        'on this session — "Automation loop armed: …" or "Automation loop NOT armed: '
        "<reason> [status N]\". In a Bot's chat or a Bot's worker session a NOT armed "
        "outcome also arrives as an [Automation notice] message that starts a new "
        "turn. If the notice says NOT armed, read the reason before "
        "trying again — a monitor the user stopped is retained as evidence and only "
        "its owner can clear it. Do NOT report monitoring as started on the strength "
        "of this ack; verify with monitor_inspect at the start of a later turn or in "
        "response to a later wake, and treat active=true with a matching target as "
        "the only confirmation.",
    )


def monitor_inspect(name: str, args: dict[str, Any]) -> str:
    """Read the monitor bound to a verified strict session identity.

    Reports whichever shape the session's loop holds: a structured monitor's
    full record, or a legacy timer loop's presence and cadence reading. The
    session-monitor endpoint returns the legacy reading under ``autonudge_loop``,
    so a widened gate here lets a caller verify a timer loop is armed and firing
    rather than being told inspection is unavailable for its session type.
    """
    validate_tool_args(args, MONITOR_INSPECT_SCHEMA)
    sk, strict_err = mcp_core.require_strict_session_key(
        "Monitor inspection unavailable without an authenticated strict session binding. "
        "No process-ancestor fallback is used."
    )
    if not sk:
        return _monitor_context_refusal("monitor_inspect", sk, strict_err)
    # The GENERAL binding, so a legacy timer loop resolves here too (this also
    # admits a Webex session, which hosts a legacy loop but no structured
    # monitor). The endpoint distinguishes the shapes.
    if mcp_core._autonudge_binding_key(sk) is None:
        return _monitor_context_refusal(
            "monitor_inspect",
            sk,
            f"monitor_inspect is unavailable for this session type ({sk!r}).",
        )
    result = mcp_core._get("/api/autonudge/session-monitor", session_key=sk)
    if result.get("error"):
        return f"Error: Monitor inspection failed: {result['error']}"
    return json.dumps(
        _compact_monitor_inspection(result),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _compact_monitor_inspection(result: dict[str, Any]) -> dict[str, Any]:
    """Project the browser record into a bounded, agent-oriented status."""
    compact = {key: result.get(key) for key in ("enabled", "active", "monitor_id") if key in result}
    # Surface the auto-nudge loop reading so a caller can tell an armed
    # auto-nudge loop from nothing armed. It is already a bounded, fixed-key dict
    # from the handler, so it passes through as-is; absent on responses that
    # predate the field, and None when no loop is armed.
    if "autonudge_loop" in result:
        compact["autonudge_loop"] = result.get("autonudge_loop")
    # A watch on MCP events beside the loop read, and watches not read yet: fixed-key
    # values from the handler, present only when they say something.
    for key in ("event_watch", "event_watches_loading", "event_watches_unavailable", "on_events"):
        if key in result:
            compact[key] = result[key]
    raw = result.get("monitor")
    if not isinstance(raw, dict):
        compact["monitor"] = None
        return compact
    fields = (
        "kind",
        "target",
        "objective",
        "budgets",
        "cadence_secs",
        "wake_instructions",
        "wake_on_terminal",
        "also_wake_on",
        "also_wake_state",
        "also_wake_claim",
        "last_observation_status",
        "last_observation_reason_code",
        "last_fingerprint",
        "last_wake_fingerprint",
        "wake_in_flight",
        "wake_count",
        "token_usage_known",
        "agent_turns",
        "input_tokens",
        "output_tokens",
        "probe_count",
        "provider_error_count",
        "consecutive_provider_errors",
        "last_probe_at",
        "created_ts",
        "last_decision",
        "last_wake_reason_code",
        "last_provider_error",
        "next_probe_at",
        "outcome",
        "stopped_reason",
        "user_stop_reason",
        "stopped_at",
    )
    monitor = {key: raw.get(key) for key in fields}
    observation = raw.get("last_observation")
    if isinstance(observation, dict):
        observation_fields = (
            "state",
            "draft",
            "head_revision",
            "mergeability",
            "review_decision",
            "blocking_review",
            "unresolved_review_threads",
            "review_threads_complete",
        )
        summary = {key: observation.get(key) for key in observation_fields}
        checks = observation.get("checks")
        if isinstance(checks, dict):
            check_summary: dict[str, Any] = {}
            for status in ("failed", "pending", "unknown"):
                values = checks.get(status)
                if isinstance(values, list):
                    check_summary[status] = values[:MAX_MONITOR_CHECK_NAMES]
                    check_summary[f"{status}_count"] = len(values)
            passed = checks.get("passed")
            if isinstance(passed, list):
                check_summary["passed_count"] = len(passed)
            # Displaced rows are counted, not listed: the count is what tells a reader
            # that rows were declassified, and the identities are in the full
            # observation for whoever needs them. A cut bucket spends its last slot on
            # a sentinel the compact reader never sees, so the count is taken off the
            # sentinel and the cut is said out loud beside it -- a bare length would
            # read as an exact total at exactly the bound, which is where a cut is
            # likeliest. The live buckets need neither, because they are listed and
            # their own sentinel travels with them.
            superseded = checks.get("superseded")
            if isinstance(superseded, list):
                cut = PULL_REQUEST_SUPERSEDED_INCOMPLETE_IDENTITY in superseded
                check_summary["superseded_count"] = len(superseded) - (1 if cut else 0)
                if cut:
                    check_summary["superseded_incomplete"] = True
            summary["checks"] = check_summary
        monitor["observation"] = summary
    compact["monitor"] = monitor
    return compact


def monitor_stop(name: str, args: dict[str, Any]) -> str:
    """Emit a durable stop directive for this session's monitor, without caller identity."""
    args = validate_tool_args(args, MONITOR_STOP_SCHEMA)
    sk, strict_err = mcp_core.require_strict_session_key(
        "monitor_stop requires an authenticated strict session binding. "
        "No process-ancestor fallback is used."
    )
    if not sk:
        return _monitor_context_refusal("monitor_stop", sk, strict_err)
    # The GENERAL binding, so a legacy timer loop resolves here too (and a Webex
    # session, which hosts a legacy loop but no structured monitor). A stop that
    # answered only for a structured monitor is a silent no-op on the loop shape
    # most sessions run: the caller believes the loop ended while it keeps
    # firing. The applier routes by the resolved loop's shape.
    if mcp_core._autonudge_binding_key(sk) is None:
        return _monitor_context_refusal(
            "monitor_stop",
            sk,
            "monitor_stop only works from within a dashboard, Slack, Discord, "
            f"or Webex session (current session_key={sk!r}).",
        )
    return _emit_directive(
        "monitor_stop",
        {"reason": str(args.get("reason") or "").strip()},
        "Monitor stop requested for this session. In a Bot's chat or a Bot's "
        "worker session the applied outcome, stopped or nothing to stop, arrives "
        "as an [Automation notice] message that starts a new turn.",
    )


def monitor_update(name: str, args: dict[str, Any]) -> str:
    args = validate_tool_args(args, MONITOR_UPDATE_SCHEMA)
    # STRICT resolution via the shared gate, same rationale as
    # monitor_start/autonudge_stop: this mutates persistent loop state that
    # drives unattended turns, so a subagent must not PID-walk into the
    # parent's identity and rewrite the parent session's instruction.
    sk, strict_err = mcp_core.require_strict_session_key(
        "monitor_update requires an authenticated strict session binding. "
        "No process-ancestor fallback is used."
    )
    # Stateless: short-circuit only un-appliable contexts; the
    # consumer resolves the loop by its own session and patches it.
    if not sk:
        return _monitor_context_refusal("monitor_update", sk, strict_err)
    if mcp_core._structured_monitor_binding_key(sk) is None:
        return _monitor_context_refusal(
            "monitor_update",
            sk,
            "monitor_update only works from within a dashboard, Slack, or "
            f"Discord session (current session_key={sk!r}).",
        )
    patch: dict[str, Any] = {}
    if args.get("message") is not None:
        new_message = str(args["message"]).strip()
        if not new_message:
            return "monitor_update: message must not be empty (omit it to leave unchanged)."
        patch["message"] = new_message
    if args.get("interval_secs") is not None:
        patch["idle_secs"] = int(args["interval_secs"])
    if args.get("max_cycles") is not None:
        patch["max_cycles"] = int(args["max_cycles"])
    if args.get("max_runtime_secs") is not None:
        patch["max_runtime_secs"] = int(args["max_runtime_secs"])
    if args.get("target") is not None:
        # The authoritative applier validates the target against the retained kind.
        patch["target"] = str(args["target"])
    if args.get("objective") is not None:
        patch["objective"] = str(args["objective"])
    for field in ("max_agent_turns", "max_tokens", "max_provider_errors"):
        if args.get(field) is not None:
            patch[field] = int(args[field])
    if args.get("wake_instructions") is not None:
        patch["wake_instructions"] = str(args["wake_instructions"]).strip()
    # Blank is KEPT here, unlike ``message`` above which rejects it: a loop with
    # no instruction cannot fire, but a loop with no banner is the default state,
    # so "" has to round-trip as a request to CLEAR. Dropping it as "unchanged"
    # would make a banner set once impossible to remove without tearing the loop
    # down and losing its cycle count.
    if args.get("banner") is not None:
        patch["banner"] = str(args["banner"]).strip()
    # An empty object is KEPT, for the reason a blank banner is: ``{}`` is how an
    # owner's own CRITERIA come off a live loop, which returns it to the shipped
    # default brief rather than taking the judge off -- ``false`` is the bypass, and
    # it normalises to a reserved marker instead of to this shape. Dropping ``{}`` as
    # "unchanged" would make a brief set once impossible to clear without tearing the
    # loop down. Validated here as well as on the arm path, because this is the other
    # door into the same stored field and an unvalidated one would be the way around
    # the bound.
    if args.get("judge") is not None:
        try:
            patch["judge"] = validate_judge_spec(args["judge"])
        except ValidationError as exc:
            return f"monitor_update: {exc}"
    # Blank is DROPPED here, unlike ``banner`` and ``judge`` above: there is no "clear the
    # watch" request to express. Disarming a subject is what ``gate: false`` on a fresh arm
    # is for, and a loop silently losing its watch through a metadata edit is the "looks
    # armed, observes nothing" state the service's own fold exists to prevent.
    if str(args.get("watch") or "").strip():
        patch["watch"] = str(args["watch"]).strip()
    # Parsed by the GitHub rules here; the applier re-checks against the watch's kind.
    also_wake_on, also_wake_error = _parsed_also_wake_on(args, "github_pull_request", "")
    if also_wake_error:
        return f"monitor_update: {also_wake_error.removeprefix('Error: ')}"
    if also_wake_on is not None:
        patch["also_wake_on"] = also_wake_on
    if not patch:
        mcp_core.sel().log_tool_invocation(
            session_key=sk, source="mcp", tool_name="monitor_update", outcome="noop"
        )
        return (
            "monitor_update: nothing to change — pass at least one of "
            "message, interval_secs, max_cycles, max_runtime_secs, target, "
            "objective, max_agent_turns, max_tokens, max_provider_errors, "
            "wake_instructions, banner, judge, watch, also_wake_on."
        )
    # AFTER the empty-patch no-op so that more specific answer still wins. A
    # retained stop cannot be updated either: ``update_monitor`` answers "not found
    # or already terminal" at the turn boundary, and unlike the two arming
    # directives a refused monitor_update gets no transcript notice at all — so
    # without this the retarget failure is invisible to both the model and the user.
    preflight_refusal = _arming_preflight_refusal(
        "monitor_update", sk, also_wake_on="also_wake_on" in patch
    )
    if preflight_refusal:
        return preflight_refusal
    return _emit_directive(
        "monitor_update",
        {"patch": patch},
        f"Monitor-loop update requested for this session "
        f"({', '.join(sorted(patch))}); it applies only if a loop is active "
        "here, so do not assume the change landed.",
    )
