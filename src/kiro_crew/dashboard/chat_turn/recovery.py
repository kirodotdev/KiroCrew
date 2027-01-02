"""Recovery policy for a dashboard turn: empty-turn continuation, error cards, retry delays and
stop gates, the refusal card text and the compact-after-turn notice."""

from __future__ import annotations

import asyncio
import inspect
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_utils import (
    _COMPACTION_CONTINUE_MSG,
    _PROMISE_ONLY_CONTINUE_MSG,
    _SYNTHETIC_RECOVERY_MSGS,
    APP_AGENT_REFUSED_KIND,
    AUTH_REQUIRED_KIND,
    CONTEXT_OVERFLOW_KIND,
    FALSE_TOOL_BLOCKER_REPLAY_KIND,
    IMAGE_REPAIR_KIND,
    KIRO_CLI_MISSING_KIND,
    MODEL_UNAVAILABLE_KIND,
    MODEL_UNENTITLED_KIND,
    SESSION_START_FAILED_KIND,
    TRANSIENT_RETRY_KIND,
    USAGE_LIMIT_KIND,
    RecoveryProvenance,
    ResetCause,
    _remove_queued_by_id,
    build_recovery_requeue,
    has_recovery_provenance,
    is_synthetic_payload_item,
    payload_for_replay,
)
from kiro_crew.dashboard.poisoned_escalation import PoisonedConversationEscalation
from kiro_crew.dashboard.state import SUBAGENT_SYNTHESIS_PROMPT
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.llm_helpers import acp_error_is_throttle, acp_error_needs_sign_in
from kiro_crew.session_compaction_methods import ROTATION_NOTICE_META_KEY

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        SUBAGENT_COMPLETION_KIND,
        SYNTHETIC_RECOVERY_KIND,
        DashboardState,
        KiroCrewConfig,
        RefusalInfo,
        _ChatSlot,
        _has_user_queued_followup,
        append_and_surface,
        effective_session_key,
        logger,
        model_is_unusable,
        runtime_death,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.dashboard.chat_turn.turn_stats import _emit_recovery_outcome
    from kiro_crew.dashboard.recovery_replays import ConsumePhase, LiveSlot, ReplayFamily


def _empty_auto_continue_enabled() -> bool:
    """Config gate for the empty-response auto-continue rung (default ON —
    the recovery is bounded by :func:`_empty_max_auto_continues` nudges per
    user message and always transcript-visible). Fail-open to the default: a
    config-load hiccup must not disable self-healing mid-incident."""
    try:
        return bool(KiroCrewConfig.load().session.empty_response_auto_continue)
    except Exception:  # pragma: no cover — config load must not break recovery
        return True


def _empty_max_auto_continues() -> int:
    """How many synthetic continue nudges the ladder may queue for one user
    message before the give-up rung (``session.empty_response_max_continues``).

    Default 1 — exactly the pre-knob behavior. Raising it helps during a
    provider-instability window where each continuation makes real forward
    progress before dying the same way: one continuation abandons a
    task that three finish. The loader clamps the persisted value to a sane
    range; fail-open to the default here for the same reason as the gate
    above — a config-load hiccup must not disable self-healing mid-incident.
    """
    try:
        return int(KiroCrewConfig.load().session.empty_response_max_continues)
    except Exception:  # pragma: no cover — config load must not break recovery
        return 1


def _answer_text_only(segment_text: str, notice_chunks: list[str]) -> str:
    """*segment_text* with the turn's recorded backend control notices removed.

    A control notice (the claude adapter's "Compacting...") arrives as ordinary
    assistant text and is deliberately left in the text path: it streams,
    flushes and persists like any other chunk, so the user still sees what the
    backend said. Two earlier shapes tried to keep it out of the accumulator
    instead, and each was defeated by a different layer -- the rolling redactor
    withholds a trailing run until the next feed, and the one terminal flush is
    itself guarded on this same accumulator being non-empty, so a notice-only
    turn emitted nothing at all.

    The post-compaction gate and the record of a cron run a Continue finished
    (``turn_stats._turn_context_usage``) need to tell a notice from the turn's
    own ANSWER, so the subtraction happens here, for those two callers, and
    nowhere else. Each recorded chunk is removed ONCE: they are the exact
    strings that were appended, so this reconstructs what the turn contributed
    of its own rather than pattern-matching prose.
    """
    answer = segment_text
    for chunk in notice_chunks:
        if chunk:
            answer = answer.replace(chunk, "", 1)
    return answer


def _model_unentitled_meta(exc: BaseException) -> dict[str, object] | None:
    """Row ``meta`` for a terminal error caused by a model the account cannot use.

    ``_raise_acp_error`` tags a prompt-time model rejection with the rejected id
    and the session's advertised list. The rejection is an ENTITLEMENT failure
    (rather than a transient capacity blip on an advertised model) exactly when
    the id is missing from that list — the same test ``_model_is_unentitled``
    applies when it words the message, so the tag and the prose cannot disagree.
    Returns None for every other error, so callers can pass the result straight
    to ``slot.append(meta=...)``.

    Only the ``kind`` is persisted — the same shape every ``TRANSIENT_RETRY_KIND``
    append uses. The frontend reads nothing else: the rejected id and the served
    list are already in the row's prose, and the picker shows the live list.
    """
    rejected = getattr(exc, "rejected_model", None)
    if not isinstance(rejected, str) or not rejected.strip():
        return None
    # ``_raise_acp_error`` stamps the verdict its formatter used (``unentitled``):
    # the backend's own entitlement token decides with no served list at all.
    # Without the stamp, ONE shared predicate (see its docstring): an empty/None
    # advertised list is "unknowable" and answers False, which is the None this
    # path wants — the formatter treats that case as transient wording too.
    if getattr(exc, "unentitled", False) is True:
        return {"kind": MODEL_UNENTITLED_KIND}
    if not model_is_unusable(rejected, getattr(exc, "advertised", None)):
        return None
    return {"kind": MODEL_UNENTITLED_KIND}


def _is_start_failure(exc: BaseException) -> bool:
    """A start that failed (timeout, oversize reply) or that a runtime death cut short."""
    return (
        getattr(exc, "session_start_failed", False) is True
        or getattr(exc, "session_start_died", False) is True
    )


#: The row codes of a fault before dispatch: the turn never reached a session, so it is no
#: failed cycle (``_note_cycle_failure``) and no failed wake turn.
PRE_DISPATCH_CODES = ("memory_unavailable", "materialization_changed")


def cycle_failure_kind(exc: BaseException, err_meta: object = None) -> str:
    """What a turn that raised *exc* is to a monitoring loop's failure streaks, asked by the
    loop (:func:`_note_cycle_failure`) and by a pull request watch's wake turn
    (``mcp_watch_turns``) alike, so the two cannot count differently. *err_meta* is the
    error row's meta the terminal arm resolved.

    * ``start_failure``: it never got a model session; its own streak
      (``notify_cycle_start_failed``).
    * ``structural_terminal``: the backend refused the payload's shape; the loop stops at
      once, with this as its stop reason.
    * ``""``: a fault before dispatch (:data:`PRE_DISPATCH_CODES`); it counts neither way.
    * ``usage_limit``: a spent plan allowance; the whole streak is charged.
    * ``failed``: it reached a session and then died; one failed cycle.
    """
    from kiro_crew.autonudge_service.model import STRUCTURAL_TERMINAL_REASON

    if _is_start_failure(exc):
        return "start_failure"
    if getattr(exc, "structural_terminal", False):
        return STRUCTURAL_TERMINAL_REASON
    if isinstance(err_meta, dict) and err_meta.get("code") in PRE_DISPATCH_CODES:
        return ""
    if getattr(exc, "usage_limit", False) is True:
        return "usage_limit"
    return "failed"


def _note_cycle_start_failure(slot_key: str, exc: BaseException, *, self_wake: bool) -> None:
    """Report a cycle that never obtained a model session to its nudge loop.

    ``self_wake`` marks the loop's OWN cycle, a recovery it queued for itself
    and a turn that carries its steered wake included (``_ChatTurn._wake_cycle``):
    only that may spend its stand-down budget, or a human turn that happened to be
    starved on a slot that also carries a loop would stop one the human never drove.

    A start that TIMED OUT or whose reply was dropped as oversize carries
    ``session_start_failed``. A shared-runtime death wakes every pending request
    with one untagged ``AcpRuntimeDead``; ``session/new`` alone raises a
    request-local copy tagged ``session_start_died``, which every caller of
    ``create_session`` re-raises untranslated into the generic terminal arm. So
    the loop whose own start was interrupted is charged, and a loop behind a
    non-start sibling request on that process is not. ``session_start_died`` is
    read only here and in ``_note_cycle_failure``: the row meta and the Continue
    endpoint do not see it, so a human chat's card and Resume stay as on main. A
    death during ``session/load`` stays untagged on purpose.

    The tags are read with ``getattr`` because the two ACP exception families
    carry them independently and share no base -- which is also why this is a
    helper rather than one inline block: a session start on the shared runtime
    raises an ``AcpRuntimeError`` subclass and lands in a different terminal
    branch from an ``AcpError``, and a report present in only one of them misses
    whichever population the other serves.

    Best-effort: a monitoring convenience never changes how this turn's failure is
    reported.
    """
    if not self_wake or not _is_start_failure(exc):
        return
    try:
        from kiro_crew.autonudge import (
            get_instance as _autonudge_start_fail_get,  # circular: autonudge -> dashboard.chat -> chat_runner
        )

        svc = _autonudge_start_fail_get()
        if svc is not None:
            svc.notify_cycle_start_failed(slot_key)
    except Exception:
        logger.debug("autonudge.notify_cycle_start_failed failed", exc_info=True)


async def _note_cycle_failure(
    slot_key: str,
    exc: BaseException,
    *,
    self_wake: bool,
    loop_id: str,
    expected_generation: int,
    err_meta: object = None,
) -> None:
    """Report a cycle that reached a model session and then DIED to its loop.

    The generic superset the three narrow bounds miss: a self-wake cycle that
    dispatched and then died terminally -- a backend error after retries were
    spent, a persistent tool error, a prompt timeout -- rather than one of the
    specific deterministic rejections, approval stalls or never-got-a-session
    streaks that already have their own stand-down. Called from BOTH terminal
    arms (an ``AcpError`` and the generic ``except Exception`` that catches the
    ``AcpRuntimeError`` timeout family and plain errors), which is why this is a
    helper and not an inline block: a report in only one arm would miss whichever
    death the other serves, and the gate below -- the part with the regression
    risk -- is then tested once instead of twice.

    The gate, in the one place it is defined:

    * ``self_wake`` -- only the loop's OWN cycle counts, a recovery it queued
      for itself and a turn that carries its steered wake included; any other
      human turn that happened to error on a slot that also carries a loop must
      not spend the loop's stand-down budget. Same marker
      ``_note_cycle_start_failure`` relies on.
    * NOT a session-start failure -- that has its own streak
      (``notify_cycle_start_failed``); the ``session_start_failed`` and
      ``session_start_died`` tags are read with ``getattr`` because the two ACP
      families carry them independently.
    * NOT a structural rejection -- that is one deterministic turn with its own
      terminal stop (``structural_terminal`` tag); counting it here would
      double-charge the same fault.
    * NOT a pre-dispatch fault -- a memory store that would not open
      (``memory_unavailable``) or a member agent file changed out of band
      (``materialization_changed``) never reached a session at all, so the
      "reached a session and then died" stand-down (and the operator notice that
      names a backend/tool/timeout cause) must not fire for them. Identified by
      the already-resolved row meta, so no new classification is needed. A plain
      internal bug is NOT excluded: a self-wake cycle that dispatches and raises
      the same bug every interval is exactly the no-progress waste this bound
      ends.

    A spent usage limit (the ``usage_limit`` tag, read with ``getattr`` like the
    others) is charged as ``spent_limit``: no cycle can pass it before it resets,
    so the service charges the whole streak and the loop stands down before its
    next cycle rather than after five failed ones.

    Scoped to the fired loop by BOTH its id (``loop_id``) AND its config
    generation (``expected_generation``), captured at fire time, so neither a
    stale completion of a since-revised loop (A->B->A) nor a stale completion of
    a loop since REPLACED by a fresh one on the same slot and generation can
    charge the loop live on the slot now -- the same ``(id, generation)`` fence
    the structural verdict uses. The service matches both under its lock.

    Awaited, not fire-and-forget: the service records the charge and awaits its
    durable write before this returns, so the stand-down never reads a count the
    store has not accepted. This is possible because the terminal arm is async;
    the sync turn-lifecycle hooks that reassign a deadline cannot await and keep
    their detached write. Best-effort: a monitoring convenience never changes how
    this turn is reported, so any failure here is swallowed.
    """
    if not self_wake:
        return
    kind = cycle_failure_kind(exc, err_meta)
    if kind not in ("failed", "usage_limit"):
        return  # A start failure, a structural rejection or a fault before dispatch.
    if not loop_id:
        # No fired loop identity (not a real self-wake fire): nothing to scope
        # the charge to, so there is nothing to record.
        return
    try:
        from kiro_crew.autonudge import (
            get_instance as _autonudge_failed_get,  # circular: autonudge -> dashboard.chat -> chat_runner
        )

        svc = _autonudge_failed_get()
        if svc is not None:
            await svc.notify_cycle_failed(
                slot_key,
                loop_id=loop_id,
                expected_generation=expected_generation,
                spent_limit=kind == "usage_limit",
            )
    except Exception:
        logger.debug("autonudge.notify_cycle_failed failed", exc_info=True)


def _terminal_error_meta(exc: BaseException) -> dict[str, object] | None:
    """Row-level kind for a terminal ACP error, or None for a plain error row.

    Fifteen structural tags, read here without looking at the prose. Five are set
    by ``_raise_acp_error`` from the raw frame: a model-entitlement rejection
    (``rejected_model`` / ``advertised``), a sign-in failure (``auth_required``),
    a spent plan allowance (``usage_limit``), a context overflow
    (``context_overflow``, whose fix is a fresh conversation, not a retry on
    any model) and a request the model service could not parse
    (``malformed_request``, which shares the overflow's row kind for the same
    fix). The entitlement verdict wins
    when it is set, because its fix (pick a served model) is the one the prose
    describes; the other two are exclusive at raise time. A sixth,
    ``image_dimension_wedge``, is set from the raw frame when an image already in
    native history exceeds the provider's 2000px many-image cap; it ranks ABOVE
    ``context_overflow`` because its fix is more specific and loses no turns
    (downscale the oversized images in place rather than reset), and the two are
    mutually exclusive at raise time. The seventh,
    ``session_start_failed``, is set at the ACP session-start timeout raise
    sites on BOTH exception families (``AcpError`` on the dedicated client,
    ``AcpRequestTimeout`` on the shared runtime, which share no base -- hence
    ``getattr``) and ranks below them: a start that failed because the process is
    signed out has a fix, and that fix is what the card should show. The eighth,
    ``agent_unavailable``, is set by the session start that finds no definition
    for its agent (``AcpAgentUnavailable``); its row is the app-agent refusal,
    because a retry finds the same missing definition and the prose names the fix.
    The ninth, ``kiro_cli_missing``, is set where the kiro-cli binary is not
    found at spawn (``AcpKiroCliMissing`` on the runtime path, ``AcpError`` on the
    dedicated client); its row lets a feature-request chat offer the form. The
    tenth, ``windows_spawn_blocked``, is set where Windows policy refused the
    agent binary at spawn (``AcpSpawnBlocked``); its row carries a notice token
    naming the file. The eleventh, ``install_removed``, is set where an update removed
    the folder this gateway runs from (``AcpInstallRemoved``); its row carries a
    notice token and whether a restart from this gateway can run. The twelfth,
    ``mcp_readiness_timeout``, is set where Crew's managed MCP servers missed the
    KAS readiness deadline; its row carries a notice token so the card reads
    plainly. The thirteenth, ``signed_in_refused``, is set where Kiro refused a prompt
    under a valid sign-in (``acp.kas_refused_sign_in``); its row carries a notice token
    and offers no sign-in. The fourteenth, ``mcp_settings_unread``, is set where Kiro
    turned a chat's tools off because it could not read the organization's MCP settings
    (``KasGovernanceOffError``); its row carries a notice token. The fifteenth,
    ``model_unavailable``,
    ranks last: it is a capacity or rollout refusal of a served model, so every
    more specific verdict wins over it.

    A sign-in failure on a harness that is neither KAS nor kiro-cli
    (``llm_helpers.acp_error_needs_sign_in``: ``AcpAuthRequired``, a
    ``sign_in_needed`` frame or an expired-token code) carries
    ``sign_in_required`` right after the two sign-in kinds above, so every
    signed-out row says what it is; its prose keeps the harness's own remedy.
    When the harness sent the provider's refusal as text first
    (``harness_failure_text``), the row also carries the ``credentials_refused``
    notice token with that text as its detail.

    Ahead of all but the entitlement verdict, a start the declared-name resolver
    refused over contested specs (an ``AmbiguousAgentSpecError`` anywhere in the
    cause chain) carries ``agent_spec_ambiguous`` with the agent and its files
    (:func:`kiro_crew.agent_spec_pin_ops.ambiguity_meta`), for the chooser card.
    """
    unentitled = _model_unentitled_meta(exc)
    if unentitled is not None:
        return unentitled
    # A start refused because several specs declare the agent's name and no pin
    # chooses one (or the pin is broken): the row carries the files, and the card
    # offers to pin one and start again. A retry without a pin repeats the refusal.
    from kiro_crew.agent_spec_pin_ops import ambiguity_meta

    contested = ambiguity_meta(exc)
    if contested is not None:
        return contested
    if getattr(exc, "sign_in_not_renewed", False) is True:
        from kiro_crew.dashboard import gateway_notice as gn

        return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SIGN_IN_NOT_RENEWED)
    if getattr(exc, "kiro_cli_sign_in", False) is True:
        from kiro_crew.dashboard.chat_utils_injected_rows import KIRO_CLI_SIGN_IN_KIND

        return {"kind": KIRO_CLI_SIGN_IN_KIND}
    # The route is the one this error's own sign-in sentence names, so another
    # chat's later spawn cannot pick the row kind.
    relay_crew = (
        _relay_takes_crew_sign_in(str(exc)) if getattr(exc, "auth_required", False) else None
    )
    if relay_crew is not None:
        from kiro_crew.dashboard.chat_utils_injected_rows import KIRO_CLI_SIGN_IN_KIND

        # kiro-cli's sign-in starts the relay; Crew's starts it too unless it is
        # pinned to kiro-cli's launcher with no vault answer, so only then is the
        # Sign in button left out.
        meta: dict[str, object] = {"kind": KIRO_CLI_SIGN_IN_KIND}
        if relay_crew:
            meta["crew_sign_in"] = True
        return {**meta, **_kas_signed_out_notice(str(exc))}
    if getattr(exc, "auth_required", False):
        return {"kind": AUTH_REQUIRED_KIND, **_kas_signed_out_notice(str(exc))}
    # Any other harness that says it is signed out, read from typed data only:
    # the row keeps its own remedy, and the kind says what the row is.
    if acp_error_needs_sign_in(exc):
        from kiro_crew.dashboard.chat_utils_injected_rows import SIGN_IN_REQUIRED_KIND

        refused = getattr(exc, "harness_failure_text", "")
        if isinstance(refused, str) and refused:
            # The provider refused the harness's own credentials, and the harness
            # said so first (``acp.failure_text_hold``): the token words the card
            # in the reader's language, with that text as its detail.
            from kiro_crew.dashboard import gateway_notice as gn

            return {
                "kind": SIGN_IN_REQUIRED_KIND,
                **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_CREDENTIALS_REFUSED, detail=refused),
            }
        return {"kind": SIGN_IN_REQUIRED_KIND}
    if getattr(exc, "signed_in_refused", False) is True:
        # No kind: a sign-in fixes nothing here, so no card offers one.
        from kiro_crew.dashboard import gateway_notice as gn

        if getattr(exc, "kiro_profile_gone", False) is True:
            return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_KIRO_PROFILE_GONE)
        return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SIGNED_IN_REFUSED)
    if getattr(exc, "usage_limit", False):
        # The turn ends on its limit row; background passes wait for the reset too
        # (the usage_limit_pause rule, a no-op while the reset is unknown).
        from kiro_crew.usage_limit_pause import limit_reset_at, note_hold, reset_from_usage

        reset_at = limit_reset_at(exc)
        if reset_at is not None:
            note_hold(reset_at, from_usage=reset_from_usage(exc))
        return {"kind": USAGE_LIMIT_KIND, **_limit_reset_meta(exc, reset_at)}
    if getattr(exc, "image_dimension_wedge", False) is True:
        return {"kind": IMAGE_REPAIR_KIND}
    # A request the model service could not parse takes the overflow's card: the
    # same history is refused on every retry and by ``/compact``, and the card's
    # fresh session, seeded from the transcript's text, is the way past it.
    if (
        getattr(exc, "context_overflow", False) is True
        or getattr(exc, "malformed_request", False) is True
    ):
        return {"kind": CONTEXT_OVERFLOW_KIND}
    if getattr(exc, "session_start_failed", False) is True:
        waited = getattr(exc, "no_answer_secs", 0)
        if type(waited) is int and waited > 0:
            # The token words the card in the reader's language, and as its button says.
            from kiro_crew.dashboard import gateway_notice as gn

            no_answer = gn.gateway_notice_meta(gn.GATEWAY_NOTICE_KIRO_NO_ANSWER, seconds=waited)
            return {"kind": SESSION_START_FAILED_KIND, **no_answer}
        return {"kind": SESSION_START_FAILED_KIND}
    if getattr(exc, "agent_unavailable", False) is True:
        return {"kind": APP_AGENT_REFUSED_KIND}
    if getattr(exc, "kiro_cli_missing", False) is True:
        return {"kind": KIRO_CLI_MISSING_KIND}
    if getattr(exc, "windows_spawn_blocked", False) is True:
        # A host policy refused the agent binary (``AcpSpawnBlocked``): the token
        # lets the dashboard word the card, naming the file, in the reader's language.
        from kiro_crew.dashboard import gateway_notice as gn

        binary = getattr(exc, "binary", "")
        return gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_WINDOWS_SPAWN_BLOCKED,
            binary=binary if isinstance(binary, str) else "",
        )
    if getattr(exc, "install_removed", False) is True:
        # An update removed the folder this gateway runs from (``AcpInstallRemoved``):
        # the token words the card in the reader's language, and ``restart``
        # says whether a restart from this process can run, so the card offers
        # its restart button only then.
        from kiro_crew.dashboard import gateway_notice as gn

        return gn.gateway_notice_meta(
            gn.GATEWAY_NOTICE_INSTALL_REMOVED,
            restart=1 if getattr(exc, "restart_available", False) is True else 0,
        )
    if getattr(exc, "organization_blocked", False) is True:
        # No kind: a sign-in does not fix it.
        from kiro_crew.dashboard import gateway_notice as gn

        return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_ORGANIZATION_BLOCKED)
    if getattr(exc, "mcp_settings_unread", False) is True:
        # Below the two reasons a read can fail for that have a fix of their own.
        from kiro_crew.dashboard import gateway_notice as gn

        return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_MCP_SETTINGS_UNREAD)
    if getattr(exc, "mcp_readiness_timeout", False) is True:
        from kiro_crew.dashboard import gateway_notice as gn

        return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_TOOLS_NOT_READY)
    # Last, and only on a frame the raise-time classifier tagged: a capacity or
    # rollout refusal of the selected model that reached the terminal card. The
    # ladder already re-sent the turn to that model and the fallback chain had
    # nothing that served it, so the card offers the picker instead of a Resume
    # that would repeat the refusal. ``is True`` like its siblings, so
    # a stub's truthy attribute never stamps the kind.
    if getattr(exc, "model_unavailable", False) is True:
        return {"kind": MODEL_UNAVAILABLE_KIND}
    return None


def _limit_reset_meta(exc: BaseException, resolved: float | None = None) -> dict[str, object]:
    """``reset_at``, the ISO instant a usage limit opens again, for the card to show.

    *resolved* is the pause rule's reset (``usage_limit_pause.limit_reset_at``): for
    a Kiro 402, which names none, the newest reading's spent window. Else the
    error's own clause (``AcpError.usage_limit_reset_at``). Empty when neither is
    known, so such a limit row keeps exactly ``{"kind": ...}``.
    """
    at = resolved if resolved is not None else getattr(exc, "usage_limit_reset_at", None)
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return {}
    try:
        return {"reset_at": datetime.fromtimestamp(at, tz=timezone.utc).isoformat()}
    except (OverflowError, OSError, ValueError):
        return {}


def _relay_takes_crew_sign_in(text: str) -> bool | None:
    """Whether the route *text* was written for is kiro-cli's relay, and if so
    whether Crew's sign-in can start it (``agent_sdk.kas_bundle.relay_takes_crew_sign_in``).

    The route is the one a KAS signed-out sentence names
    (``host_auth.kas_sentence_route``): the failing runtime's own. Text that is no
    such sentence reads the last KAS spawn in the process, as before.

    ``None`` with no route and on the bundle route, where only Crew's sign-in
    fixes it and the row keeps ``auth_required``.
    """
    from kiro_crew.agent_sdk import host_auth
    from kiro_crew.agent_sdk.kas_bundle import (
        last_relay_takes_crew_sign_in,
        relay_takes_crew_sign_in,
    )

    route = host_auth.kas_sentence_route(text)
    if route is host_auth.NOT_A_KAS_SENTENCE:
        return last_relay_takes_crew_sign_in()
    return relay_takes_crew_sign_in(route)


def _kas_signed_out_notice(text: str) -> dict[str, object]:
    """The notice token for a KAS signed-out sentence, so the dashboard translates it.

    Empty for any other sentence: that row keeps its English.
    """
    from kiro_crew.agent_sdk.host_auth import kas_config_unread_note, kas_signed_out_route
    from kiro_crew.dashboard import gateway_notice as gn

    if kas_config_unread_note(quoted=True) in text:
        # The translated copy drops the text after the sentence, and here that text
        # is the cause: signing in is not what fixes the row.
        return {}
    route = kas_signed_out_route(text)
    if route is None:
        return {}
    # The route rides along so the translated row text names it where the row is
    # shown as text (a crew window, the CLI); the sign-in prompts name no route
    # (the recorded decision on signed-out sign-in prompts).
    if not route:
        return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_KAS_SIGNED_OUT)
    return gn.gateway_notice_meta(gn.GATEWAY_NOTICE_KAS_SIGNED_OUT, route=route)


async def _recovery_delay(secs: float) -> None:
    """Sleep before a recovery re-queue; a module seam so tests replace the wait.

    Every caller's delay is a multi-second floor (the L1 ladder hint, the
    transient backoff curve), so a pin that must deliver an interrupt DURING the
    wait needs a seam here rather than a process-wide ``asyncio.sleep`` patch.
    """
    if secs > 0:
        await asyncio.sleep(secs)


def _shared_dependency_delay(exc: BaseException, local_delay: float, *, slot_key: str) -> float:
    """The delay a transient provider error should wait: the LOCAL backoff, floored
    by the dependency coordinator's shared schedule for the error's scope.

    The main chat holds no task row, so it never joins the coordinator's
    schedule (that would persist wait events for a row that does not exist);
    it reads the scope's ``retry_at`` so five sessions throttled by one
    provider wait out ONE cooldown instead of five. A typed throttle is also
    reported to the adaptive controller (``record_provider_throttle``): a
    provider 429 is a per-provider signal there, never a host signal.
    """
    from kiro_crew.taskq.dependency import (
        KIND_CONCURRENCY_EXCEEDED,
        KIND_RATE_LIMITED,
        classify_exception,
        shared_retry_at,
    )

    try:
        signal = classify_exception(exc)
    except Exception:
        return local_delay
    if signal is None or signal.terminal:
        return local_delay
    if signal.kind in (KIND_RATE_LIMITED, KIND_CONCURRENCY_EXCEEDED):
        try:
            from kiro_crew.adaptive.controller import current as _current_controller

            controller = _current_controller()
            if controller is not None:
                controller.record_provider_throttle(signal.dependency_scope)
        except Exception:
            logger.debug("provider throttle report failed for slot %s", slot_key, exc_info=True)
    delay = float(local_delay)
    if signal.retry_at is not None:
        delay = max(delay, float(signal.retry_at) - time.time())
    shared = shared_retry_at(signal.dependency_scope)
    if shared is not None:
        delay = max(delay, shared - time.time())
    return max(0.0, delay)


async def _discard_unanswered_attempt(turn: _ChatTurn) -> None:
    """Drop a failed attempt's prompt from the backend's history before re-sending it.

    Without it KAS keeps the failed copy and the model reads every attempt as
    another queued request. Fail-soft: when the backend cannot or will not, the
    retry still goes out and the failed copy stays. A dropped prompt that sent the
    session's agentSpawn output took the model's copy with it, so the session owes
    the kept copy to its next prompt, the re-send, while it still runs this turn's
    provider (a successor under the key owes nothing for it). Any other answer
    leaves the session's marks as they are: a rewind the backend declines may be of
    an attempt it never stored.
    """
    slot_key = turn.slot.key
    try:
        discarded = await turn.client.discard_unanswered_prompt() is True
    except Exception:
        logger.info("Could not drop the failed prompt in slot %s", slot_key, exc_info=True)
        return
    if discarded:
        logger.info("Dropped the failed prompt from slot %s before re-sending it", slot_key)
        key = turn.session_key
        if turn._agent_spawn_context_sent and turn.state.sessions.get_provider(key) is turn.client:
            turn.state.sessions.mark_agent_spawn_context_owed(key)


def _count_turn_retry(slot: _ChatSlot, exc: BaseException) -> None:
    """Count one re-send of the current user turn under its mechanism."""
    mechanism = "throttle" if acp_error_is_throttle(exc) else "transient_5xx"
    retries = getattr(slot, "_turn_retries", None)
    if not isinstance(retries, dict):
        retries = {}
    retries[mechanism] = retries.get(mechanism, 0) + 1
    slot._turn_retries = retries


def _turn_retry_outcomes(slot: _ChatSlot, outcome: str) -> None:
    """Emit one recovery-outcome point per retry mechanism the turn used, then forget them."""
    retries = getattr(slot, "_turn_retries", None)
    if isinstance(retries, dict):
        for mechanism, attempts in retries.items():
            _emit_recovery_outcome(mechanism, outcome, attempts)
    slot._turn_retries = {}


def _should_suppress_requeue(slot) -> bool:
    """Return True if a stop is active and re-queue should be suppressed."""
    if slot._stop_state != "idle":
        logger.info("Suppressing re-queue — stop in progress (state=%s)", slot._stop_state)
        return True
    return False


def _current_turn_carries_image_ref(message: str) -> bool:
    """Whether *message* itself names a local image the builder would inline.

    The unsupported-image recovery must only fire for an image retained in
    NATIVE history, because it clears a healthy conversation's resume SID and
    replays the text verbatim. Empty dashboard attachment lists are not that
    proof: a channel turn (``slack/events.py`` appends its attachment paths to
    the text) and a dashboard turn that simply types a path both carry the image
    as a bare path INSIDE the message, and ``build_prompt_blocks`` inlines it as
    a real image block for the CURRENT turn. So read the builder's own scanner on
    the builder's own haystack -- ``_PATH_RE`` over the message with each user
    segment's literal text masked (``mask_user_literal_text``), skipping a match
    that touches a masked span -- rather than re-deriving the grammar here. A
    path written in code is text the builder attaches nothing from, so it is not
    proof here either; a match means the rejection may be of the image the user
    just sent, and the recovery declines.

    Imported inside the function on purpose: ``kiro_crew.image_refs`` documents a
    load-bearing import rule, and this is the shape its other consumers use.
    """
    from kiro_crew.image_refs import _MASKED, _PATH_RE, mask_user_literal_text

    text = message or ""
    try:
        scan = mask_user_literal_text(text)
    except Exception:  # pragma: no cover - same fallback as the builder's scan
        scan = text
    return any(_MASKED not in match.group(1) for match in _PATH_RE.finditer(scan))


async def _item_hears_error(turn) -> bool:
    """Whether a bound worker's item hears *turn*'s error (``worker_recovery``, on only)."""
    if not runtime_fabric_on():
        return False
    from kiro_crew.dashboard import worker_recovery  # noqa: PLC0415 -- on only

    return await worker_recovery.item_hears_error(turn)


def _session_stop_generation_for(sessions: Any, session_key: str) -> int:
    """The session manager's Stop count for *session_key*, read defensively.

    ``SessionManager.stop_turn`` bumps it before the provider cancel is
    awaited, on every surface that can stop the session: the dashboard's own
    Stop handler, a linked channel's stop command, a transport's stop verb.
    Test doubles for ``state.sessions`` may lack the method or answer with a
    non-int; both read as 0 so the slot's own Stop signal still decides.
    """
    reader = getattr(sessions, "stop_generation", None)
    if not callable(reader):
        return 0
    try:
        value = reader(session_key)
    except Exception:  # pragma: no cover - a broken double, not a stop
        return 0
    if inspect.iscoroutine(value):
        value.close()
        return 0
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _replay_live(state: DashboardState, slot: _ChatSlot) -> LiveSlot:
    """The slot as a replay re-check reads it now: binding, Stop state and user input."""
    # The ledger is its own module, imported where it is used: a composed owner's
    # functions read the runner's globals, never this module's.
    from kiro_crew.dashboard.recovery_replays import LiveSlot
    from kiro_crew.dashboard.steer_wire_origin import person_pending_steers

    sessions = getattr(state, "sessions", None)
    return LiveSlot(
        session_key=effective_session_key(slot),
        stop_generation=getattr(slot, "_stop_generation", 0),
        stopping=slot._stopping,
        user_input=bool(person_pending_steers(slot)) or _has_user_queued_followup(slot),
        session_stop_generation=lambda key: _session_stop_generation_for(sessions, key),
        soft=getattr(slot, "_stop_state", "") == "soft_pending",
    )


def _rearm_allowances(
    slot: _ChatSlot, refunds: tuple[tuple[str, Any], ...], *, discard_one_shot: bool = False
) -> None:
    """Re-arm the one-shot allowances a cancelled replay had spent.

    The poisoned-conversation discard one-shot is refunded by its owner, never by
    attribute name.
    """
    for attr, value in refunds:
        setattr(slot, attr, value)
    if discard_one_shot:
        PoisonedConversationEscalation(slot).refund_one_shot()


def _hand_back_charge(slot: _ChatSlot, queue_id: str) -> None:
    """Give back the one attempt a cancelled engine retry spent, and no other."""
    from kiro_crew.dashboard.recovery_replays import DISCARD_ONE_SHOT, SHARED_DEATH, replays_of

    charged = replays_of(slot).take_charge(queue_id)
    if charged == DISCARD_ONE_SHOT:
        _rearm_allowances(slot, (), discard_one_shot=True)
    elif charged == SHARED_DEATH:
        runtime_death.take_back_shared_death(slot.key)
    elif charged:
        setattr(slot, charged, max(0, getattr(slot, charged) - 1))


def _drop_queued_replay(
    state: DashboardState, slot: _ChatSlot, queue_id: str, *, rebound: bool = False
) -> None:
    """Remove a revoked recovery replay's queue entry and its placeholder row, and hand
    back the attempt it was charged. *rebound*: the chat moved to another session, so
    nobody chose the drop and the turn that queued it may ring (``_notify_turn_tail``)."""
    from kiro_crew.dashboard import decision_cards_busy
    from kiro_crew.dashboard.slot_queue_repository import ADMISSION_DROPPED_KEY

    entry = next((q for q in slot._queue if q.get("id") == queue_id), None)
    if slot.queue_remove_by_id(queue_id) is not None and entry is not None:
        decision_cards_busy.reopen_discarded(state, [entry.get("meta")])
        entry[ADMISSION_DROPPED_KEY] = rebound
    _hand_back_charge(slot, queue_id)
    if _remove_queued_by_id(slot.messages, queue_id):
        state.broadcast_ws("queue_pop", {"slot": slot.key, "content": "", "queue_id": queue_id})


def _forget_swept_replays(slot: _ChatSlot, running: frozenset[ReplayFamily] = frozenset()) -> None:
    """Forget, at the head of the drain, the replays whose entry already left the queue.

    The admission sweep, a merge or any other removal can take a replay's entry
    without touching the ledger: a containment change is not a stop, a rebind or
    user input, so no revocation names it, and an empty queue would return before
    the drain's re-checks run. Done before the queue is read, so a later entry
    cannot inherit the record or its spent allowance. *running* are the families
    whose replay the starting turn is: their entry left the queue to run.
    """
    from kiro_crew.dashboard.recovery_replays import ENTRY_FAMILIES, POLICIES, replays_of

    head = tuple(f for f in ENTRY_FAMILIES if POLICIES[f].swept_at == "head" and f not in running)
    for family, entry_id in replays_of(slot).sweep((q.get("id") for q in slot._queue), head):
        _rearm_allowances(slot, POLICIES[family].sweep_refunds)
        logger.info(POLICIES[family].sweep_log, slot.key, entry_id)


async def _drop_revoked_replays(state: DashboardState, slot: _ChatSlot) -> bool:
    """Drop each queued replay a Stop, a rebind or user input revoked; True if the queue emptied.

    The drain's re-check, family by family in registry order. A record whose entry
    is gone is forgotten; a revoked one loses its entry and placeholder row, re-arms
    the allowances its family's policy names, and explains itself in the transcript.
    A standing model swap is never unwound here: the next genuine turn's restore
    probe owns that. Nothing suspends -- this coroutine never awaits -- so each
    decision and its dequeue are atomic on the event loop, and a True answer is the
    drain's "nothing left to start".
    """
    from kiro_crew.dashboard.recovery_replays import (
        ENTRY_FAMILIES,
        POLICIES,
        cancel_notice,
        cancel_notice_meta,
        log_args,
        replays_of,
    )

    replays = replays_of(slot)
    for family in ENTRY_FAMILIES:
        policy = POLICIES[family]
        if policy.swept_at == "step" and replays.sweep(
            (q.get("id") for q in slot._queue), (family,)
        ):
            _rearm_allowances(slot, policy.sweep_refunds)
        for entry_id in replays.entry_ids(family):
            revocation = replays.revalidate(family, _replay_live(state, slot), entry_id)
            if not revocation.revoked:
                continue
            _drop_queued_replay(state, slot, entry_id, rebound=revocation.only_rebound)
            replays.disarm(family, entry_id)
            _rearm_allowances(
                slot, policy.drain_refunds, discard_one_shot=policy.refunds_discard_one_shot
            )
            notice = cancel_notice(family, revocation)
            if notice:
                slot.append(
                    "notice", notice, "msg msg-info", meta=cancel_notice_meta(family, revocation)
                )
            logger.info(policy.drain_log, slot.key, *log_args(family, revocation))
            if not slot._queue:
                return True
    return False


async def _replay_vetoed_at_consume(
    state: DashboardState,
    slot: _ChatSlot,
    claimed: frozenset[ReplayFamily],
    phase: ConsumePhase,
) -> bool:
    """Whether a claimed replay the consume seam checks in *phase* must not run after all.

    The drain checked it before spawning the task; this re-checks the same record at
    the consume seam, family by family in registry order. True means the replay was
    cancelled -- explained in the transcript -- and the turn returns above its main
    ``try``, so the exit guard runs its tail. A family's record is consumed here, so
    it runs once per dispatch, unless its policy keeps an accepted replay's record
    for the turn's episode settlement.
    """
    from kiro_crew.dashboard.recovery_replays import (
        POLICIES,
        cancel_notice,
        cancel_notice_meta,
        consumed_in,
        log_args,
        replays_of,
    )

    replays = replays_of(slot)
    for family in consumed_in(phase):
        if family not in claimed:
            continue
        policy = POLICIES[family]
        entry_id = replays.entry_id(family)
        revocation = replays.revalidate(family, _replay_live(state, slot), entry_id)
        if revocation.revoked:
            _hand_back_charge(slot, entry_id)
        if revocation.revoked or not policy.consume_keeps_record:
            replays.disarm(family, entry_id)
        if revocation.revoked:
            _rearm_allowances(
                slot, policy.consume_refunds, discard_one_shot=policy.refunds_discard_one_shot
            )
            notice = cancel_notice(family, revocation)
            if notice:
                slot.append(
                    "notice", notice, "msg msg-info", meta=cancel_notice_meta(family, revocation)
                )
            logger.info(policy.consume_log, slot.key, *log_args(family, revocation))
            return True
    return False


async def _refresh_genuine_turn_allowances(
    slot: _ChatSlot, message: str, *, _model_access_replay: bool
) -> None:
    """Re-arm the per-turn recovery one-shots for a GENUINE turn.

    A synthetic recovery turn inherits the allowances its recovery already spent.
    The model-access swap's own replay is told apart by ``_model_access_replay``:
    the queue drain claims the model-access family only when the drained entry's id
    matches the replay id the swap recorded.
    """
    if message not in _SYNTHETIC_RECOVERY_MSGS:
        slot._posttoken_retry_used = False
        # Clear the last turn's structural-terminal verdict at the START of a
        # GENUINE new turn. The auto-nudge fire path reads this to refuse
        # re-firing an identical context the backend rejected for its shape;
        # a real new turn (a human /clear then a fresh message, or any turn
        # whose context differs) is exactly the event that should let the loop
        # re-arm, so the flag must not outlive it. A SYNTHETIC recovery turn
        # re-runs the SAME message on a reset session, so it deliberately does
        # NOT clear the flag -- the context that tripped the parser is unchanged.
        slot._last_turn_structural_terminal = False
        slot._last_turn_structural_terminal_loop_id = ""
        slot._last_turn_structural_terminal_loop_gen = 0
        # The refused-cycle verdict follows the same rule: a genuine new turn is
        # a different context, so the loop it named may fire again.
        slot._last_turn_model_refused_loop_id = ""
        slot._last_turn_model_refused_loop_gen = 0
        # Same one-shot discipline for the reactive model-access swap. Its
        # recovery replays the user's ORIGINAL message (their words, so it is
        # NOT a synthetic marker and would reset the flag here like any fresh
        # turn), which would re-open the swap on a still-unentitled candidate.
        # Preserve the True flag for exactly that replay, so a genuine later
        # user turn can still earn one swap.
        if not _model_access_replay:
            slot._model_access_fallback_used = False


async def _rearm_turn_episode(
    slot: _ChatSlot,
    message: str,
    *,
    _is_refusal_retry_turn: bool,
    _synthetic_recovery_turn: bool,
    _synthetic_payload: bool,
    _replay: frozenset[ReplayFamily] = frozenset(),
) -> None:
    """Settle the refusal-retry record and the empty-response episode for this dispatch."""
    from kiro_crew.dashboard.recovery_replays import ReplayFamily, replays_of

    # Not every turn starts from the drain: a rewind runs the edited message itself.
    _forget_swept_replays(slot, _replay)
    if _is_refusal_retry_turn:
        replays_of(slot).disarm(ReplayFamily.CONTENT_FILTER)
    elif message not in _SYNTHETIC_RECOVERY_MSGS and not _synthetic_recovery_turn:
        # Re-arm the one-retry allowance only for GENUINE user-origin
        # dispatches. A runner requeue of the user's own words (kind-tagged
        # synthetic recovery after a pre-output failure) is the SAME turn
        # retried -- re-arming on it would let a crashing fallback replay
        # re-arm and cycle indefinitely.
        replays_of(slot).disarm(ReplayFamily.CONTENT_FILTER)
        slot._refusal_fallback_attempted = False
    # The episode ends on a dispatch the drain did not re-queue as recovery.
    # `_synthetic_payload` is true for a CONTINUATION-tagged entry and for an untagged
    # one (`is_synthetic_payload_item` falls through to the kind). It is false for an
    # ORIGINAL-tagged verbatim replay of the person's words (rung 1, the
    # poisoned-conversation and sign-in requeues among them), and each is queued by a
    # turn that ran those words: rung 1 needs the counter below 1 while the flag is
    # only set with it at 2 or more, and the others' own dispatch already cleared it.
    # Keyed here, not on the continuation bodies: those are fixed strings a person can
    # paste. A continuation discarded before it ran is the ledger's
    # (``ReplayFamily.NO_REPLY``), which hands its budget back too.
    if not _synthetic_payload:
        slot._empty_episode_productive = False
        slot._empty_episode_refused = False


async def _purge_superseded_continuations(state: DashboardState, slot: _ChatSlot) -> bool:
    """Purge auto-continuations a stop, a rebind or user input superseded; True if the queue emptied.

    Every continuation-shaped entry shares the continuation record, so all of them
    go together. Nothing between the decision and the dequeue suspends -- this
    coroutine never awaits -- so the decision is atomic on the event loop. A True
    answer is the drain's "nothing left to start".
    """
    from kiro_crew.dashboard.recovery_replays import (
        POLICIES,
        ReplayFamily,
        cancel_notice,
        cancel_notice_meta,
        replays_of,
    )

    live = _replay_live(state, slot)
    replays = replays_of(slot)
    # A cron injection may rebind an idle slot while a queued continuation waits.
    # It belongs to the session that admitted it, never the new binding; the
    # record's empty binding (nothing queued since the slot was built) is never a
    # rebind signal.
    revocation = replays.revalidate(ReplayFamily.CONTINUATION, live)
    if _should_suppress_requeue(slot) or revocation.revoked:
        # Every head-inserted auto-continuation carries the same hazard and the
        # same fix: the resume would re-drive a request the user has since
        # stopped or replaced. Purge whichever one is queued, and reset whichever
        # one-shot budget was spent (the resets are idempotent, so no need to
        # tell them apart per item). The provider-budget banner recovery shares
        # its text with the post-token transient retry, so it is identified by
        # its host-minted provenance tag, never by content.
        _purgeable = (_PROMISE_ONLY_CONTINUE_MSG, _COMPACTION_CONTINUE_MSG)
        superseded = [
            q
            for q in slot._queue
            if q.get("kind") == FALSE_TOOL_BLOCKER_REPLAY_KIND
            or (
                is_synthetic_payload_item(q)
                and (
                    q.get("content") in _purgeable
                    or has_recovery_provenance(q, RecoveryProvenance.PROVIDER_BUDGET_ARTIFACT)
                )
            )
        ]
        if superseded:
            if any(
                has_recovery_provenance(q, RecoveryProvenance.PROVIDER_BUDGET_ARTIFACT)
                for q in superseded
            ):
                # The banner recovery spent the post-token one-shot at enqueue; a
                # later unrelated turn must not inherit the spent allowance.
                slot._posttoken_retry_used = False
            for q in superseded:
                _drop_queued_replay(state, slot, q["id"], rebound=revocation.only_rebound)
            # The one-shot budget was spent at enqueue but never dispatched — the
            # episode was aborted; reset it so the user's own next turn keeps its
            # first legitimate recovery. Re-arm the record at the live counters and
            # binding too, so a stale snapshot cannot re-trigger this on a later drain.
            _rearm_allowances(slot, POLICIES[ReplayFamily.CONTINUATION].drain_refunds)
            replays.arm(
                ReplayFamily.CONTINUATION,
                entry_id="",
                session_key=live.session_key,
                stop_gen=live.stop_generation,
                session_stop_gen=live.stop_count_for(live.session_key),
            )
            # The earlier "auto-continuing once" notice and the card's "continuing
            # automatically" detail now stand uncorrected; append a one-line
            # correction so the transcript matches what actually ran.
            slot.append(
                "notice",
                cancel_notice(ReplayFamily.CONTINUATION, revocation),
                "msg msg-info",
                meta=cancel_notice_meta(ReplayFamily.CONTINUATION, revocation),
            )
            logger.info(
                "Purged %d superseded promise-only continuation(s) before dispatch "
                "for slot %s (user_input=%s stop_since_enqueue=%s rebound=%s)",
                len(superseded),
                slot.key,
                revocation.superseded,
                revocation.stop_moved,
                revocation.rebound,
            )
        # A model-access-denial swap re-queues the user's ORIGINAL message, which
        # is not one of the two continuation constants purged above, so a soft
        # Stop (first press, which does NOT clear the queue) or a user follow-up
        # landing after the swap enqueued would otherwise let the cancelled prompt
        # replay from the queue head. ``_drop_revoked_replays``, the next gate,
        # drops it, and runs on the rebind signal too (not just this block's
        # stop/user-input triggers).
        if not slot._queue:
            return True
    return False


def _put_back_person_input(
    slot: _ChatSlot,
    entries: "tuple[dict, ...]",
    *,
    incoming: str,
    row: dict | None,
    typed_send: bool,
    prompt_depth: int,
    user_origin: bool,
    prompt_on_channel: bool,
    attachment_meta: "dict[str, list[str]] | None",
    queue_recovery: Callable[..., str],
) -> None:
    """Put a signed-out turn's person input back as one group under its row, to drain once."""
    import uuid

    from kiro_crew.dashboard import responsive_chat
    from kiro_crew.dashboard import slot_queue_repository as sqr
    from kiro_crew.dashboard.channel_prompt import PROMPT_ON_CHANNEL_META_KEY
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

    people = [item for item in entries if not item.get("kind")]
    if people:
        for item in people:
            meta = item.get("meta")
            if isinstance(meta, dict) and QUEUED_WORK_META_KEY in meta:
                item["meta"] = {k: v for k, v in meta.items() if k != QUEUED_WORK_META_KEY}
            if prompt_on_channel:
                item["meta"] = {**(item.get("meta") or {}), PROMPT_ON_CHANNEL_META_KEY: True}
            if item.get(sqr.RESTORED_QUEUE_KEY):
                item[sqr.RESTORED_SEND_CHOSEN_KEY] = True
        slot.queue_restore(people)
    elif entries or not (user_origin and typed_send and incoming and isinstance(row, dict)):
        return
    else:
        meta = {key: list(paths) for key, paths in (attachment_meta or {}).items() if paths}
        row_meta = row.get("meta")
        author = row_meta.get(MESSAGE_AUTHOR_META_KEY) if isinstance(row_meta, dict) else None
        if author:
            meta[MESSAGE_AUTHOR_META_KEY] = author
        if prompt_on_channel:
            meta[PROMPT_ON_CHANNEL_META_KEY] = True
        typed = row.get("content")
        text = typed if prompt_depth and isinstance(typed, str) else incoming
        qid = queue_recovery(0, text, kind="", extra_meta=meta or None)
        people = [item for item in slot._queue if item.get("id") == qid]
    own_rows = all(
        responsive_chat.priority_entry(item) and responsive_chat._present_row(slot, item)
        for item in people
    )
    group = uuid.uuid4().hex
    for item in people:
        item[responsive_chat.PUT_BACK_KEY] = group
        if row is not None and not own_rows:
            responsive_chat.remember_row(slot, item, row)
            item[responsive_chat.SHARED_ROW_KEY] = len(people)


async def _requeue_auth_retry(
    slot: _ChatSlot,
    message: str,
    *,
    _synthetic_recovery_turn: bool,
    _synthetic_payload: bool,
    _turn_actor: str,
    _consumed_reported: bool,
    _current_message: dict | None,
    _provenance: RecoveryProvenance | None,
    _queue_recovery: Callable[..., str],
    _queued_entries: "tuple[dict, ...]" = (),
    _put_back_row: dict | None = None,
    _incoming_message: str = "",
    _directive_user_origin: bool = False,
    _prompt_on_channel: bool = False,
    _attachment_meta: "dict[str, list[str]] | None" = None,
    _prompt_depth: int = 0,
    _message_is_typed: bool = True,
) -> None:
    """Put the input that hit a signed-out CLI back at the queue head.

    The queue is held intact for after sign-in. A synthetic-recovery, synthesis or
    sub-agent input this turn already popped is restored once, at the queue head,
    with its delivery provenance. So is a person's: the queue entries the turn was drained from go
    back as the same entries, and a send that ran straight from the composer gets one. Nothing goes
    back once the model reported the input used, since running it again would answer it twice.
    """
    if not _consumed_reported:
        _put_back_person_input(
            slot,
            _queued_entries,
            incoming=_incoming_message,
            row=_put_back_row,
            typed_send=_message_is_typed,
            prompt_depth=_prompt_depth,
            user_origin=_directive_user_origin and not _turn_actor,
            prompt_on_channel=_prompt_on_channel,
            attachment_meta=_attachment_meta,
            queue_recovery=_queue_recovery,
        )
    _auth_retry_kind = ""
    _auth_retry_payload = ""
    if _synthetic_recovery_turn or (_synthetic_payload and message == SUBAGENT_SYNTHESIS_PROMPT):
        # A synthesis turn is runner-authored even though its ledger actor is
        # ``subagent``. Preserve inject provenance across login; classifying
        # from the broad actor would drain the internal prompt as user text.
        _auth_retry_kind = SYNTHETIC_RECOVERY_KIND
        # Verbatim replay, tagged like its siblings: a recovery turn's re-send of
        # the person's words stays theirs, a continuation or synthesis stays the runner's.
        _auth_retry_payload = payload_for_replay(_synthetic_payload)
    elif _turn_actor == "subagent":
        _auth_retry_kind = SUBAGENT_COMPLETION_KIND
    if (
        _auth_retry_kind
        and not _consumed_reported
        and not any(
            entry.get("kind") == _auth_retry_kind and entry.get("content") == message
            for entry in slot._queue
        )
    ):
        _current_meta = (
            _current_message.get("meta")
            if _current_message is not None and isinstance(_current_message.get("meta"), dict)
            else None
        )
        _queue_recovery(
            0,
            message,
            kind=_auth_retry_kind,
            payload=_auth_retry_payload,
            extra_meta=_current_meta,
            provenance=_provenance,
        )


async def _requeue_after_prompt_busy(
    slot: _ChatSlot,
    message: str,
    *,
    _prompt_depth: int,
    _turn_emitted: bool,
    _is_synthetic: bool,
    _provenance: RecoveryProvenance | None,
    _queue_recovery: Callable[..., str],
    _stop_pressed: Callable[[], bool],
    turn: Any = None,
) -> None:
    """Re-queue a turn whose provider was reset after prompt-busy retries ran out.

    Within the busy budget a top-level turn is re-queued on the fresh provider;
    past it, or nested, the transcript says so instead.

    *_stop_pressed* is ``_on_prompt_busy``'s live Stop read: a Stop that already
    resolved to idle is invisible to ``_should_suppress_requeue`` and the record
    ``_queue_recovery`` arms sees only a later one, so this gate is the
    only place it can veto the replay (the same pairing as the other arms).
    """
    from kiro_crew.dashboard import gateway_notice as gn

    if _should_suppress_requeue(slot) or _stop_pressed():
        pass
    elif (
        _prompt_depth == 0
        and slot._prompt_busy_retries <= 3
        and not turn_credit_cap.ends_on_error(turn)
    ):
        # Single emit: slot.append persists + broadcasts one chat_message
        # via _on_message (see the note in ``_on_process_died``); no explicit
        # broadcast_ws or the UI shows a duplicate card.
        slot.append(
            "error",
            gn.GATEWAY_SESSION_BUSY_RETRYING_TEXT,
            "msg msg-err",
            meta={
                "kind": TRANSIENT_RETRY_KIND,
                **gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_BUSY_RETRYING),
            },
        )
        _requeue_text, _requeue_payload = build_recovery_requeue(
            message,
            _turn_emitted,
            cause=ResetCause.SESSION_BUSY,
            message_is_synthetic=_is_synthetic,
        )
        _queue_recovery(
            0,
            _requeue_text,
            kind=SYNTHETIC_RECOVERY_KIND,
            payload=_requeue_payload,
            provenance=_provenance if not _turn_emitted else None,
            charged="_prompt_busy_retries",
        )
    elif slot._prompt_busy_retries > 3:
        slot.append(
            "error",
            gn.GATEWAY_SESSION_STUCK_TEXT,
            "msg msg-err",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_STUCK),
        )
        # Terminal give-up the operator must act on: ring the dead-turn bell via
        # the finally choke point. Past the Stop guard above, so
        # a user cancel never reaches here.
        if turn is not None:
            turn.died_notice = "chat_stopped_busy"
    else:
        # depth>0 with budget remaining: no re-queue (mirrors AcpProcessDied),
        # but still surface feedback so the nested turn doesn't fail silently.
        slot.append(
            "error",
            gn.GATEWAY_SESSION_BUSY_GIVE_UP_TEXT,
            "msg msg-err",
            meta=gn.gateway_notice_meta(gn.GATEWAY_NOTICE_SESSION_BUSY_GIVE_UP),
        )
        if turn is not None:
            turn._gave_up = True


_REFUSAL_CARD_LEAD = "Response declined by the model."


def refusal_card_text(
    refusal: "RefusalInfo | None",
    *,
    streamed_text: str = "",
    fallback_off: bool = False,
) -> str:
    """The one refusal card, rendered from whatever the harness reported.

    Every harness lands on the same ``RefusalInfo``; this renders one line per
    field that carries a value and NOTHING for a field the provider left
    empty -- an absent category is silence, not "category: unknown". The Kiro
    service fills category + explanation (+ sometimes a model that would take
    the request); Anthropic's adapter fills nothing, so its card is the bare
    lead plus the rephrase hint. Retry is never offered: a refusal is
    deterministic.

    *streamed_text* is what the turn already showed as assistant text. The Kiro
    service streams its canned explanation before the terminal, so when that
    text already carries the explanation the card does not repeat it -- the
    user reads it once, and the card adds only what the text could not say
    (the category, the hint).

    *fallback_off* is ``True`` when ``agent.refusal_fallback_model`` is not
    configured. The card then appends one sentence naming the setting so the
    user can discover the automatic-recovery feature at the moment they need it.

    The same-model case (a fallback configured but equal to the refusing
    model, the swap-skip case) is NOT handled here: it is a separate ``notice``
    row carrying the ``refusal_fallback_same_model`` gateway-notice token, so
    that sentence is localized without tokenizing the rest of this card.
    """
    lines = [_REFUSAL_CARD_LEAD]
    if refusal is not None and refusal.category:
        lines.append(f"Content filter: {refusal.category.lower()}.")
    if refusal is not None and refusal.explanation and refusal.explanation not in streamed_text:
        lines.append(refusal.explanation)
    if refusal is not None and refusal.recommended_model:
        lines.append(f"The provider suggests model '{refusal.recommended_model}' for this request.")
    else:
        lines.append(
            "Try rephrasing your request, or start a new conversation without the "
            "content that tripped the filter."
        )
    if fallback_off:
        lines.append(
            "Automatic retry on another model is available but switched off"
            " (`agent.refusal_fallback_model`)."
        )
    return " ".join(lines)


#: The chat row shown once per turn when the context crosses the compaction
#: threshold mid-turn. The frontend's CompactionCard matches this exact shape and
#: renders it from the catalog, so the English here is the stored form only.
COMPACT_AFTER_TURN_NOTICE = (
    "🔄 Context at {pct:.0f}% (limit {limit:.0f}%) — will compact after this turn."
)


#: ``meta["notice"]`` on that row. A notice marker keeps ``is_turn_interrupted``
#: from reading the row as a ``/compact`` result: nothing has been compacted yet.
COMPACT_AFTER_TURN_NOTICE_KIND = "compact_after_turn"
#: ``meta`` key on that row naming the rotation method (``session.compaction_method``)
#: the turn read. A rotation keeps recent turns instead of summarizing, so the
#: CompactionCard words the notice for it from this key. The row also carries
#: :data:`ROTATION_NOTICE_META_KEY`, which leaves this display status out of
#: replay. With ``native`` the row carries neither method key.
COMPACT_AFTER_TURN_METHOD_KEY = "compaction_method"


def _tool_rows_settled(slot: Any) -> bool:
    """True when no tool row of the trailing tool run is still waiting for its result.

    A notice row appended between a running tool's row and its result would stop the
    turn's backward scans (the post-tool "mark tools done" walk and
    ``_flush_segment``'s cleanup) before they reach that tool, so the notice waits
    for a boundary where every tool above it has finished.
    """
    for m in reversed(slot.messages):
        role = m.get("role")
        if role == "tool":
            if not (m.get("meta") or {}).get("done"):
                return False
        elif role not in ("permission", "card"):
            return True
    return True


async def _notice_compaction_after_turn(
    state: DashboardState,
    slot: Any,
    client: Any,
    session_key: str,
    *,
    rotation_method: str = "",
) -> bool:
    """Tell the person "will compact after this turn", once, while the turn still runs.

    Called at a tool-result boundary of a running turn. Does nothing and returns
    False unless the end-of-turn check would compact this session right now
    (:meth:`SessionManager.compaction_due_after_turn`) and the transcript is at a
    clean boundary. Otherwise appends the notice row and returns True, so the caller
    can make it once per turn. A display row only: the model is not told anything
    and the turn runs on unchanged. Never compacts: compaction stays where it was,
    after the turn. Never raises.

    *rotation_method* is the rotation method the turn read from
    ``session.compaction_method`` (empty with ``native``). The row records it
    under :data:`COMPACT_AFTER_TURN_METHOD_KEY` for the card and
    :data:`ROTATION_NOTICE_META_KEY` for replay filtering.
    """
    try:
        # `is not True`: only the manager's own verdict counts, never a truthy stand-in.
        if state.sessions.compaction_due_after_turn(session_key, client) is not True:
            return False
        pct = float(client.context_usage_pct())
        limit = float(state.sessions.effective_autocompact_pct(session_key))
    except Exception:
        logger.debug("compact-after-turn: no context reading", exc_info=True)
        return False
    if not _tool_rows_settled(slot):
        return False
    meta = {"kind": "compaction", "notice": COMPACT_AFTER_TURN_NOTICE_KIND}
    if rotation_method:
        meta[COMPACT_AFTER_TURN_METHOD_KEY] = rotation_method
        meta[ROTATION_NOTICE_META_KEY] = rotation_method
    try:
        # Finalize the clients' streaming message first. Pre-tool narration was
        # persisted without a broadcast, so an open client still holds it as the
        # streaming row, and an assistant frame arriving now would replace it.
        state.broadcast_ws("chat_segment", {"slot": slot.key})
        append_and_surface(
            state,
            slot,
            "assistant",
            COMPACT_AFTER_TURN_NOTICE.format(pct=pct, limit=limit),
            "msg msg-a",
            meta=meta,
        )
    except Exception:
        logger.debug("compact-after-turn: notice row failed", exc_info=True)
    logger.info(
        "Session %s context at %.0f%% (threshold %.0f%%) mid-turn -- noticed; "
        "compaction runs after the turn",
        session_key,
        pct,
        limit,
    )
    return True


# Retries granted to a turn abandoned after a TRANSIENT compaction failure
# (a throttled or 5xx'd summarization call). Its own budget rather than a share
# of _acp_pipe_death_retries: charging an unrelated fault to another recovery's
# budget is what let one false positive burn a whole session's allowance. Two,
# not three — a throttle still firing after two session resets is not clearing
# inside this turn, and every attempt costs the summarization call again.
_COMPACTION_FAILED_RETRIES = 2


# Cap the backend-echoed reason interpolated into the "Compaction failed"
# notice. The notice is a one-line receipt in the transcript, so an unbounded
# provider string (a stack trace, an echoed payload) would scroll the
# conversation away instead of explaining it.
_COMPACT_FAIL_REASON_MAX_CHARS = 300


# The answer to a /compact that reached a fresh provider session still owing the
# Kiro Crew conversation replay. The replay rides the next context-bearing
# prompt, so that session holds nothing yet and the backend reports no
# compaction status to wait for.
COMPACT_REPLAY_PENDING_NOTICE = (
    "Nothing to compact yet: the restored history is delivered with your next message."
)

# The answer to a /compact that reached a fresh provider session no ordinary
# prompt has reached yet (a brand-new chat, or a session restarted under an
# existing one): the session holds no conversation, so the backend reports no
# compaction status to wait for. The chat's own history, if any, rides the next
# prompt, so the notice speaks of the agent's session, not the chat.
COMPACT_FRESH_SESSION_NOTICE = (
    "Nothing to compact yet: the agent's session starts with your next message."
)
