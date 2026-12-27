"""Decision-seam REST API -- the operator's switch for Jev egress, and the strip.

``GET  /api/decisions/consent``   the keystone plus the endpoint config names now
``PUT  /api/decisions/consent``   ``{"enabled": bool}`` -> writes it, bound to that endpoint
                                 plus the ``tool_args`` / ``compaction`` /
                                 ``memory_text`` egress scopes,
                                 each preserved when its field is omitted
``POST /api/decisions/feedback``  a person's verdict on one turn -> one appended log row

Consent is bound to a destination: enabling records the provider endpoint the
config names at that moment, and the gate sends only while the two still agree.
The GET returns both so the card can show the owner WHERE consent would send, and
say so when a later config edit moved the destination out from under it.

Above the owner's switch sits the FLEET's: ``capabilities.decisions``
(``decisions/capability.py``). The two answer different questions -- may my messages
be sent, versus may this machine run the seam at all -- so a managed install can
have an owner who consented in good faith to an endpoint the fleet never approved.
A denial refuses an ENABLING PUT with ``403 decisions_capability_denied``, and both
verbs fold it into ``permits`` so no caller reads "a decision would be sent" under a
pin. A DISABLING PUT still succeeds under a denial: the gate already treats the seam
as off, and refusing the write would trap an owner with a stale ``"enabled": true``
keystone they cannot clear.

This handler is the ONLY writer of ``decisions_consent.json``, and that is what
makes "the agent cannot switch on the egress of its own conversation" true: the
keystone leaf is on ``security._CREW_SECRET_LEAVES`` and mounted read-only in
every sandbox, and this handler opens the path directly rather than through the
agent tool gate. The same shape as ``handlers/aws_consent.py``, for the same
class of decision: consent to send the operator's data to a paid external
service.

**The dashboard owner or an admitted Shared Crew teammate only** (the owner gate,
``is_owner_dashboard_request``), on the read as well as the write, and on all four
routes. An app token would otherwise let an agent that can author an app manifest
mint a token and flip the switch it cannot write as a file; a Slack allow-listed
non-owner authenticates with ``app == ""`` and would otherwise consent on the
owner's behalf. Reads are refused too so a non-owner cannot learn whether the
owner's messages are being sent off the machine.

The same gate covers the strip's two routes, for reasons of their own. The
feedback route is a WRITER of the decision log, so an app token that could reach
it could grow that file and pollute the record the operator reads; and the summary
route reports how the operator's own conversations were decided, which is the same
class of fact as whether they are being sent at all.

Blocking work is offloaded: the read and the atomic write touch the filesystem,
and the SEL audit can too when the boot-time warm failed, so none of them runs on
the event loop. Every outcome is audited, the successful read included.

The ``kiro_crew.decisions`` package is imported inside the handlers, not at module
top: this module is imported on the gateway boot path (``handlers/__init__``), and
the seam is an optional subsystem that is off until the owner consents, so its
import is paid on the first request that needs it (``no-new-work-on-gateway-boot-path``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import _owner_denial_response
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

#: Machine-readable error codes, per the dashboard error-code contract
#: (``test/test_error_code_contract.py``).
_CODE_OWNER_REQUIRED = "dashboard_owner_required"
_CODE_INVALID_JSON = "invalid_json"
_CODE_INVALID_BODY = "decisions_consent_invalid_body"
_CODE_CORRUPT = "decisions_consent_corrupt"
_CODE_ENDPOINT_CHANGED = "decisions_consent_endpoint_changed"
_CODE_NO_MODEL = "decisions_consent_no_model"
_CODE_DISCLOSURE_CHANGED = "decisions_consent_disclosure_changed"
_CODE_FEEDBACK_INVALID_BODY = "decisions_feedback_invalid_body"
#: The append did not land -- a full day-file, a read-only home, a directory
#: someone chmod-ed. 503 rather than 500: the request was valid and the caller may
#: retry once the operator has made room, which is exactly what the WARNING the
#: writer logs tells them to do.
_CODE_FEEDBACK_NOT_RECORDED = "decisions_feedback_not_recorded"
_CODE_CAPABILITY_DENIED = "decisions_capability_denied"

OP_CONSENT_GET = "decisions_consent_get"
OP_CONSENT_PUT = "decisions_consent_put"
OP_FEEDBACK = "decisions_feedback_post"


def _sel():
    """Late-binding ``sel()``: the package import is the circular-import exception
    every sibling handler uses, and resolving per call lets tests monkeypatch it."""
    import kiro_crew.dashboard.handlers as _pkg  # noqa: F811 -- circular import

    return _pkg.sel()


def _tell_dashboards(request: web.Request) -> None:
    """Have every open dashboard read the Decisions answers again.

    The keystone is no part of ``config.json``, so no config frame announces a change to
    it, and another window would go on saying what the switch did before.
    """
    push = getattr(request.app.get("state"), "push_refresh", None)
    if push is not None:
        push("decisions")


def _follow_failures(request: web.Request) -> None:
    """From this read on, have every open dashboard read the points again when the reason that
    their rows show comes, changes or goes. Only those: the provider read asks each edition
    model whether it is available, and a signed-out one would then be withheld for a while. Bound by the read, so no gateway that nobody asks loads
    the seam."""
    from kiro_crew.decisions import pause

    push = getattr(request.app.get("state"), "push_refresh", None)
    if push is not None:
        pause.on_change(lambda: push("decisions_failure"))


async def _audit(
    request: web.Request,
    *,
    operation: str,
    outcome: str,
    error: str = "",
    resources: str = "decisions_consent.json",
) -> None:
    """Best-effort SEL audit; a logging failure never breaks the request.

    Off the event loop when it could block: ``sel()`` is a plain attribute read
    once the boot-time warm succeeded, but a FAILED warm makes the next call retry
    ``_init_locked`` -- key load, a tail read of the log -- on the caller's thread.
    Same gate and hop as ``server._audit_middleware_denial``: two attribute reads
    on the healthy path, a worker thread on the degraded one
    (``no-blocking-call-on-event-loop``).
    """
    from kiro_crew.sel import sel_is_warm

    def _write() -> None:
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )

    try:
        if sel_is_warm():
            _write()
        else:
            await asyncio.to_thread(_write)
    except Exception:
        logger.warning("SEL logging failed for %s", operation, exc_info=True)


async def _deny_non_owner(request: web.Request, operation: str) -> web.Response | None:
    """Refuse anyone but the dashboard OWNER; see the module docstring for why."""
    if is_owner_dashboard_request(request):
        return None
    logger.warning(
        "refused %s: decision-seam consent is a dashboard owner action (app=%s)",
        operation,
        request.get("app"),
    )
    await _audit(request, operation=operation, outcome="denied", error="non-owner caller refused")
    return _owner_denial_response(request, "dashboard owner required", _CODE_OWNER_REQUIRED)


#: Status a point row carries, as the EFFECTIVE answer rather than a switch
#: position. ``off`` covers every reason nothing is sent -- no consent, a moved
#: endpoint, a governance pin -- because a reader acting on the row cares that it is
#: not running, and the card states the reason once above the list rather than
#: per row.
_POINT_ACTIVE = "active"
#: Consent is given and the endpoint holds, but this point sends a category the
#: owner has not agreed to (``compaction.keep`` and the keystone's ``compaction``).
#: Its own value rather than ``off``, because the fix is a switch on the point's own
#: panel and ``off`` would send the reader to the main switch that is already on.
_POINT_NEEDS_SCOPE = "needs_scope"
#: Everything is granted, but the selected provider answers slower than the point's
#: realtime wait, so the point never asks it (``addressed.qualifies``). Its own value
#: rather than ``active``, which would name a point that answers none every time.
_POINT_TOO_SLOW = "too_slow"
_POINT_OFF = "off"
#: The administrator's policy refuses every request of this point, whatever is granted.
_POINT_REFUSED = "refused"


def _sampling_admits_anybody(config: Any | None = None) -> bool:
    """Whether ``decisions.bucket`` admits ANY session. Never raises.

    A share of 0 admits nobody, so no point is ever asked and the seam does nothing
    however the keystone reads. Anything unreadable is treated as admitting nobody,
    the same fail-closed direction the gate's own bucket parse takes: reporting a
    point as running on a config this handler could not parse is the one answer a
    reader has no way to check.

    Without *config* it reads ``config.json`` synchronously, so it belongs on a worker
    thread: its only caller is ``_points``, which both routes reach through
    ``asyncio.to_thread``.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        decisions = getattr(config or KiroCrewConfig.load(), "decisions", None)
        return int(getattr(decisions, "bucket", 0)) > 0
    except Exception:
        logger.debug("decisions: sampled share unreadable; reporting no point as running")
        return False


def _judge_lane(jev_armed: bool, config: Any | None = None) -> str:
    """Which lane :data:`gate.JUDGE_POINT` would use, per the gate. Never raises.

    Its own helper beside :func:`_sampling_admits_anybody` and for the same reason:
    one synchronous ``config.json`` read, on the worker thread both routes already
    reach ``_points`` through.

    The RULE is not restated here. ``gate.judge_lane`` owns it -- including that
    ``auto`` resolves against Jev being ARMED rather than merely consented, and that an
    unknown provider name reads as ``auto`` -- so the lane this row names is the lane
    the oracle is built from. *jev_armed* is that arming, already resolved by the
    caller against the keystone and this point's own scope.

    Anything unreadable resolves to the Jev lane, which the normal keystone rule then
    judges: a config this handler could not parse must not be what reports a
    key-free judge nobody configured.
    """
    from kiro_crew.decisions import gate as _gate

    try:
        return str(_gate.judge_lane(config, endpoint_consented=jev_armed) or _gate.LANE_JEV)
    except Exception:
        logger.debug("decisions: judge lane unreadable; judging the row on the keystone")
        return _gate.LANE_JEV


def _llm_lane_available() -> bool:
    """Whether the judge's small-model lane could answer at all. Never raises.

    ``auto`` resolves to that lane whenever Jev is not armed, so the row's answer for
    ``auto`` depends on whether the lane has a model call to make. A build whose
    runner was never registered has no judge on that lane -- every ask raises and the
    tick fires -- and a row calling that ``active`` would be the same error this
    function exists to prevent, in the other direction.
    """
    try:
        from kiro_crew.decisions import impl_llm

        return bool(impl_llm.has_runner())
    except Exception:
        logger.debug("decisions: LLM lane availability unreadable; reporting unavailable")
        return False


def _points(
    state: dict,
    *,
    permits: bool,
    denied: bool = False,
    judge_denied: bool | None = None,
    answers: bool | None = None,
    config: Any | None = None,
) -> list[dict]:
    """One row per decision point this build ships, for the card's overview list.

    Projected from the seam's own registry (``gate.DECISION_POINT_NAMES``,
    ``gate.POINT_SCOPE_KEYS``) rather than
    authored here or in the frontend: a build that ships another point lists it with
    no edit on either side, and the set the card draws cannot disagree with the set
    the gate will answer for. The card holds a LABEL per id, the same arrangement
    ``agent_sdk/backend_cards.py`` and the Agent Harness tab use.

    ``status`` is the SERVER's verdict for the same reason ``permits`` is: it is
    derived from the keystone and the governance probe the caller already resolved,
    so the row and the gate cannot report different answers for one point. It is
    never a switch position -- ``off`` is every reason nothing would be sent.

    *permits* is the effective "anything is sent at all" answer, governance denial
    already folded in, so this function performs no probe of its own.

    The SAMPLED SHARE is folded in on the same terms. ``decisions.bucket`` at 0 means
    no session's key falls inside the sample, so every point is asked for nobody and
    does nothing -- and a row reporting ``active`` there would tell a reader the seam
    is working while no turn can reach it. That is the one status word a reader cannot
    check for themselves, so it has to be the effective answer rather than the
    consent-shaped one. ``off`` is already every reason nothing is sent, and a share of
    zero is one of them; the share itself is on screen in the shared block, so a reader
    who sees every row off has the reason one glance away.

    ONE point is not read off the keystone: the judge has two providers, and its row
    has to name the lane that would actually run. ``llm`` reaches the model provider
    the owner's sessions already use, so that row needs neither the endpoint consent
    nor this point's scope -- only a lane that can answer, which means a registered
    runner. ``auto`` resolves to that same lane whenever Jev is not armed, so it is
    ``active`` on either lane being able to answer. An explicitly pinned ``jev`` is
    judged on the keystone AND this point's own scope, fail-closed the way the gate
    reads it: a point with no registered scope has no grant to run that lane on. The
    sampled share binds all three.

    *judge_denied* is the ceiling the judge's LLM lane obeys: the row alone, never the
    configured model's ``providers`` entry, because that lane sends to the provider the
    owner's sessions use, not to the configured decision model
    (``gate._judge_authority``). ``None`` reads it as *denied*.
    """
    from kiro_crew.computer_use.desktop_agent import addressed as _addressed
    from kiro_crew.computer_use.desktop_agent import decide as _desktop_run
    from kiro_crew.decisions import consent
    from kiro_crew.decisions import gate as _gate

    llm_lane_denied = denied if judge_denied is None else judge_denied

    # Read per SCOPE rather than per point, and only for the scopes this build
    # actually has: a point's row says whether ITS OWN consent is recorded, so a
    # hardcoded reader would report the tool-argument answer for a point that needs
    # the transcript scope. One read per distinct scope, reused across its points.
    granted = {
        key: bool(getattr(consent, f"consented_{key}")(state))
        for key in set(_gate.POINT_SCOPE_KEYS.values())
    }
    # Read once for the whole projection rather than per row: it is one config read
    # and every row resolves against the same answer, which is also what keeps the five
    # rows from disagreeing about whether sampling admits anybody.
    sampled = _sampling_admits_anybody(config)
    # A local model whose server is still starting, or failed to, is sent nothing. The gate
    # gives a loop to the small model meanwhile, on Automatic.
    if answers is None:
        answers = _gate.preset_answers(config)
    rows: list[dict] = []
    for name in _gate.DECISION_POINT_NAMES:
        # From the gate's own scope map, so a point that gains a scope is listed with
        # it and needs no edit here or in the card.
        scope = _gate.POINT_SCOPE_KEYS.get(name)
        # The judge is the one point with TWO providers, so its row cannot be read off
        # the keystone alone: it has to name the lane that would actually run. Its LLM
        # lane sends to the model provider the owner's sessions already use, which is
        # why it needs neither the endpoint consent nor this point's scope -- only a
        # runner to call -- so a row reporting ``off`` while that lane is answering is
        # a row describing a state that is not happening. ``auto`` is the case that
        # makes this more than one branch: ``_judge_authority`` sends it to the small
        # model whenever Jev is not armed, so it is active on EITHER lane being able to
        # answer. The sampled share still binds all three, exactly as it binds every
        # other row: at a share of zero no session is asked, whatever the provider says.
        if name == _gate.JUDGE_POINT:
            # NOT the generic rule one branch down, and the difference is the whole
            # point: there, no registered scope means none is NEEDED, which is right
            # for a point that sends nothing beyond what the keystone records. The
            # judge's Jev lane sends this point's own evidence, so the absence of a
            # registered scope means the opposite -- nothing authorized that egress,
            # so there is no grant to run on. ``gate._point_scope_granted`` fail-closes
            # exactly here and ``decide`` refuses, so a row reading the absence as
            # armed would report a judge the gate will not run.
            agreed = permits and scope is not None and granted.get(scope, False)
            jev_armed = agreed and answers
            # Which lane the GATE would pick, from the gate's own resolver rather than a
            # second reading of the same config here: ``auto`` is the default and it
            # resolves against Jev being ARMED, so a row deriving the lane on its own
            # could name one the gate does not use. The lane travels to the card on this
            # row, so the word on screen and the oracle that answers come from one read.
            lane = _judge_lane(jev_armed, config)
            # The FLEET ceiling binds both lanes, which is why it is read here and not
            # folded into ``permits``: a managed install that pinned
            # ``capabilities.decisions`` off withdrew the seam rather than one
            # provider's endpoint, so the gate refuses every lane of it -- and a row
            # calling the judge active under that pin would describe a judge that
            # cannot answer. ``permits`` already carries the denial, but only together
            # with consent, and this lane needs the denial WITHOUT the consent.
            # Which refusal binds depends on the lane: the LLM lane obeys the row
            # alone, the Jev lane the configured model's entry too (folded into
            # ``permits``, and so into ``jev_armed``).
            if not sampled or (llm_lane_denied if lane == _gate.LANE_LLM else denied):
                status = _POINT_OFF
            elif lane == _gate.LANE_LLM:
                # Judged on its own terms like the Jev lane below: whether this lane can
                # answer is whether it has a model call to make. A build with no
                # registered runner raises on every ask, so ``active`` there would name
                # a judge that cannot run.
                status = _POINT_ACTIVE if _llm_lane_available() else _POINT_OFF
            else:
                # The Jev lane, either pinned or resolved to because it is armed. An
                # unarmed pinned lane is the owner naming one that cannot run: the gate
                # refuses rather than answering from the other, so the row says which
                # grant is missing instead of calling it active.
                if jev_armed:
                    status = _gate.last_failure(config) or _POINT_ACTIVE
                elif permits and not agreed:
                    status = _POINT_NEEDS_SCOPE
                else:
                    status = _POINT_OFF
        elif not permits or not sampled or not answers:
            status = _POINT_OFF
        elif scope is not None and not granted.get(scope, False):
            status = _POINT_NEEDS_SCOPE
        elif name in (_addressed.POINT, _desktop_run.POINT) and not _addressed.qualifies(
            _gate.capabilities(config)
        ):
            # The rule both points ask by, so the row and the point cannot
            # disagree about a provider slower than the realtime wait.
            status = _POINT_TOO_SLOW
        else:
            # Why the model gives no answer, until it gives one again.
            status = _gate.last_failure(config) or _POINT_ACTIVE
        # The administrator's lists can refuse one point, or the configured model or host,
        # while the seam stays on: ``decide`` then refuses each request, whatever is
        # granted, so no other status is true. Read with Decisions off too, since the card
        # says then what turning it on starts. A refusal of the model itself (*denied*) is
        # said once, above the list.
        own_lane = lane if name == _gate.JUDGE_POINT else _gate.LANE_ENDPOINT
        lane_denied = llm_lane_denied if own_lane == _gate.LANE_LLM else denied
        if not lane_denied and _gate.point_refused(name, lane=own_lane, config=config):
            status = _POINT_REFUSED
        rows.append(
            {
                "id": name,
                # Named as the keystone spells it, so the panel's switch and the
                # scope it writes are one string. ``None`` where a point needs no
                # scope beyond consent itself.
                "needs_scope": scope,
                "status": status,
                # Paths the card prints as a pointer rather than offering a control
            }
        )
        # On the ONE row that has two of them, so the card's status word can name the
        # lane that would answer instead of re-deriving it from the switch: the card
        # holds no scope reader for a point whose scope this build does not register,
        # so a frontend deriving this would report the Jev lane for an ``auto`` judge
        # the gate sends to the small model. A field on the single row that has one,
        # like the pointer sentence below it, rather than a registry a second case
        # would earn.
        if name == _gate.JUDGE_POINT:
            rows[-1]["lane"] = lane
            # Whether the small model also judges loops that name no condition, so their
            # text goes too. A build that locks the decision model off keeps doing so under
            # a yes that stands, while a policy that refuses it does not, and the rest of
            # this answer reads the same in both.
            rows[-1]["every_loop"] = (
                lane == _gate.LANE_LLM
                and status == _POINT_ACTIVE
                and _gate.judge_evidence_scope_granted(config=config)
            )
    return rows


def _payload(
    state: dict,
    *,
    denied: bool,
    judge_denied: bool | None = None,
    config: Any | None = None,
) -> dict:
    """What both verbs return: the keystone and the endpoint config names now.

    *denied* subtracts from ``permits``, the effective answer a caller acts on, and is
    reported beside it as ``withdrawn`` so the card can tell a refusal from a moved
    address. It is passed in rather than probed here because the probe is filesystem
    IO and both callers already have a worker thread to spend it on.

    *config* is the one snapshot the whole answer is about, the one *denied* was probed
    with: a provider change that lands in between must not pair one model's address with
    another's abilities.

    SYNCHRONOUS ON PURPOSE, and both callers reach it through ``asyncio.to_thread``.
    It reads the configured endpoint and the sampled share from ``config.json``, so
    on slow storage a direct call would hold the event loop for the length of a stat
    and a parse, and the gateway's other requests and its heartbeat wait behind it
    (``no-blocking-call-on-event-loop``). One hop covers every read in here rather
    than one hop per read.
    """
    from kiro_crew import decision_models
    from kiro_crew.decisions import consent
    from kiro_crew.decisions import gate as _gate
    from kiro_crew.decisions import local_models

    configured = _gate.configured_endpoint(config)
    # An edition's entry the gate does not send to is not sent to here either.
    blocked = decision_models.blocks(configured)
    answers = _gate.preset_answers(config)
    permits = consent.permits(configured, state) and not denied and not blocked
    return {
        "enabled": consent.is_enabled(state),
        "endpoint": consent.consented_endpoint(state),
        "configured_endpoint": configured,
        # Beside the address it is about, in one read: the card says "on this machine" or
        # "over the internet" of the very address its switch then authorizes.
        "loopback": local_models.is_loopback_endpoint(configured),
        # The gate's own answer to whether the configured model can answer now: false only
        # for a local preset whose server the runtime does not attest on that port.
        "serving": answers,
        # Whether a decision would actually be sent right now: consent given, and
        # for THIS address. False with enabled=true is the redirected-config state.
        # A governance denial makes the gate read the keystone as off, so it lands
        # here too: ``permits`` is the EFFECTIVE answer, and folding the denial into
        # it is what keeps the card from claiming a decision would be sent under a
        # pin.
        "permits": permits,
        # Whether that denial is why: the administrator's policy refuses the model the
        # config names. The card reads it so a refusal is not mistaken for consent
        # given to another address, whose advice (switch off and on again) the 403
        # on an enabling write would defeat. An edition's entry that is stopped
        # reads the same way: the address did not move, and that advice would fail.
        "withdrawn": denied or blocked,
        # The prior-conversation CEILING the owner reviewed. Reported so the card can
        # say what was consented to rather than what config.json currently asks for
        # -- those differ exactly when an agent has raised the config value, which is
        # the case this ceiling exists to make harmless.
        "history_budget_chars": consent.consented_history_budget(state),
        # Whether the owner consented to sending TOOL-CALL ARGUMENTS. Reported so the
        # card can show the second switch in the state actually recorded, rather than
        # guessing from ``enabled``: a record written before this scope existed reads
        # false here, which is what the card must draw for it.
        "tool_args": consent.consented_tool_args(state),
        # Whether the owner consented to sending a WHOLE SLOT TRANSCRIPT, the scope
        # ``compaction.keep`` needs. Reported for the reason ``tool_args`` is: the
        # card draws the switch in the state actually recorded, and a record written
        # before this scope existed reads false here rather than inheriting either of
        # the narrower yeses.
        "compaction": consent.consented_compaction(state),
        # Whether the owner consented to sending the TEXT OF RECALLED MEMORIES, on
        # the same terms and reported for the same reason: a record written before
        # this scope existed reads false here, which is what the card must draw for
        # it rather than inferring the scope from ``enabled``.
        "memory_text": consent.consented_memory_text(state),
        "nudge_evidence": consent.consented_nudge_evidence(state),
        # What ``voice.addressed`` needs: strict, so absent reads false.
        "desktop_text": consent.consented_desktop_text(state),
        # What ``computer.task`` needs, on the same terms.
        "desktop_app_text": consent.consented_desktop_app_text(state),
        # The two ``browser.step`` scopes. Both read TRUE when absent: they are the
        # two scopes on by default once consent stands. ``browser_images`` reads
        # FALSE when absent under a ``sagemaker://`` consent, and the card draws that.
        "browser": consent.consented_browser(state),
        "browser_images": consent.consented_browser_images(state),
        # What the browser's steps send this address once consent stands for it, so the
        # note beside the main switch can say what turning it on lets go. A policy that
        # refuses the browser here is said by its row: another surface can still send.
        "browser_sends": consent.browser_sends(
            state,
            configured,
            takes_images=_gate.provider_supports(frozenset({"image"}), config),
        ),
        # The scopes whose earlier grant lapsed because their description left out texts
        # that were already sent, until the owner answers each. Read-only: the card says why the switch is
        # off, and nothing reads a grant from it.
        "lapsed_scopes": list(consent.lapsed_scopes(state)),
        # The points this build ships, with the effective status of each. Here
        # rather than on a route of its own because the card reads this payload
        # already and a point's status is a function of the same keystone: a second
        # endpoint would be a second read that could answer differently.
        "points": _points(
            state,
            permits=permits,
            denied=denied,
            judge_denied=judge_denied,
            answers=answers,
            config=config,
        ),
    }


def _seam_withdrawn(config: Any | None = None) -> bool:
    """Whether governance withdraws the seam for the provider configured now. Filesystem IO.

    A local preset adds ``capabilities.decisions_local`` on top of
    ``capabilities.decisions``; any other provider reads the hosted row, and every one
    reads its own ``providers`` entry. Derived from the config, never from the
    request, so a caller cannot pick the more permissive row or entry.
    """
    from kiro_crew.decisions import gate as _gate
    from kiro_crew.decisions.capability import (
        is_decisions_denied,
        is_local_preset,
        names_local_preset,
        provider_id,
    )

    endpoint = _gate.configured_endpoint(config)
    model = _gate.configured_provider_model(config)
    # Preparing counts: the switch is offered while the chosen preset downloads. An
    # unattested preset shape answers under both rows too, as on the send path, and
    # the local evaluation already holds the hosted row's deny. The configured model's
    # own ``providers`` entry is asked with them, as the send path asks it.
    local = is_local_preset(endpoint, model, serving=False) or names_local_preset(endpoint, model)
    return is_decisions_denied(local=local, provider=provider_id(endpoint, model))


def _judge_withdrawn() -> bool:
    """Whether governance withdraws the judge's LLM lane. Filesystem IO.

    The row alone, as ``gate._judge_authority`` asks it: that lane sends to the provider
    the owner's sessions use, so the configured model's ``providers`` entry does not
    bind it, and a refusal of that model must not report the judge as off.
    """
    from kiro_crew.decisions.capability import is_decisions_denied

    return is_decisions_denied()


def _withdrawal_message(config: Any | None = None) -> str:
    """Why :func:`_seam_withdrawn` said yes, in the words a 403 carries. Filesystem IO.

    The rows withdrawing the seam (the administrator turned decision models off) and
    the ``providers`` list refusing only the configured model are different facts, and
    the second leaves every other model available, so each has its own sentence. Asked
    only on the refusal path, so a permitted write pays nothing for it.
    """
    from kiro_crew.decisions import capability as _cap
    from kiro_crew.decisions import gate as _gate

    endpoint = _gate.configured_endpoint(config)
    model = _gate.configured_provider_model(config)
    if _cap.edition_refuses(_cap.provider_id(endpoint, model)):
        return "this decision model is turned off in the LTS edition"
    local = _cap.is_local_preset(endpoint, model, serving=False) or _cap.names_local_preset(
        endpoint, model
    )
    if _cap.is_decisions_denied(local=local):
        return "decision models are turned off by your administrator"
    return "this decision model is not allowed by your administrator"


async def api_decisions_consent_get(request: web.Request) -> web.Response:
    """GET /api/decisions/consent -- whether, and for which endpoint, the owner consented."""
    denied = await _deny_non_owner(request, OP_CONSENT_GET)
    if denied is not None:
        return denied
    from kiro_crew.config import live
    from kiro_crew.decisions import consent

    _follow_failures(request)
    state = await asyncio.to_thread(consent.load_state)
    config = live.snapshot()
    # Off the loop for the same reason as the keystone read: profile resolution may
    # read from disk. Audited by the probe itself. Named ``withdrawn`` because
    # ``denied`` above is the owner gate's refusal, a different decision.
    withdrawn = await asyncio.to_thread(_seam_withdrawn, config)
    judge_withdrawn = await asyncio.to_thread(_judge_withdrawn)
    payload = await asyncio.to_thread(
        _payload, state, denied=withdrawn, judge_denied=judge_withdrawn, config=config
    )
    # Read audited too: WHO learned whether the owner's messages leave the machine
    # is itself a fact an auditor needs, and it pairs with the denied-read row so
    # the log shows every read of the switch, not only the refused ones.
    await _audit(
        request,
        operation=OP_CONSENT_GET,
        outcome="allowed",
        resources=f"decisions_consent.json endpoint={payload['configured_endpoint']}",
    )
    return web.json_response(payload)


def _consent_write_verb(*asserted: object) -> str:
    """The audit verb for a consent write, from the values it actually carried.

    ``granted`` when any carried value is ``True``, ``revoked`` when every carried value
    is ``False``, and ``allowed`` when the body carried none of them -- a PUT that
    asserts nothing changes nothing, so calling it either would be a claim about egress
    that nobody made.

    A non-boolean is a KEEP sentinel, meaning the field is absent from the body, so it
    is not counted: that is the whole point of taking the verb from the request rather
    than from the recorded state, where a scope revocation beside a still-enabled switch
    reads as a grant.

    Callers pass BOOLEANS, so a field that is not one -- the history ceiling is a number
    -- arrives already reduced to the question this answers: does this value widen egress.
    Keeping that reduction at the call site is what lets one rule cover a switch, a scope
    and a ceiling without this function learning what any of them mean.
    """
    values = [value for value in asserted if isinstance(value, bool)]
    if not values:
        return "allowed"
    return "granted" if any(values) else "revoked"


async def api_decisions_consent_put(request: web.Request) -> web.Response:
    """PUT /api/decisions/consent -- record ``{"enabled": bool}`` on the keystone.

    Enabling must ECHO the endpoint the owner reviewed (``endpoint`` in the body,
    the ``configured_endpoint`` the GET showed). The config is agent-writable, so
    between the owner's read and their click an agent could point
    ``provider.endpoint`` elsewhere; binding to what the server reads at PUT time
    would then consent to an address the owner never saw. A mismatch is ``409``
    and nothing is written; the card re-reads and shows the new address.

    ``enabled`` may be OMITTED, and then the body must name at least one of the fields
    that may move on their own -- either scope, or the history ceiling. Such a
    write moves only that scope: the switch and the endpoint are read from the keystone
    inside the writer's lock and written back unchanged, so it can neither grant nor
    revoke consent. That is the only safe shape for a scope write, because a body
    carrying ``enabled`` can only carry what its sender last read -- and a view read
    before a revoke would turn egress back on. A body naming neither the switch nor a
    scope is a ``400``.

    A scope-only write against a REVOKED keystone leaves it revoked and stores no scope:
    a scope is only meaningful while the seam is on, which is the same rule that clears
    the scopes on a disabling write.

    A scope-only write against a keystone that IS enabled is additionally REFUSED
    unless consent already stands for the endpoint config names -- ``403`` under a
    governance pin, otherwise ``409`` with the address in force. The revoked case
    above is not one of these: it answers ``200`` and records nothing, because there
    is no address to disagree about. ``permits`` is the predicate, the same one the
    GET reports and the gate enforces, so omitting ``enabled`` can only move a
    scope under a consent that already stands and can never record one for an
    address nobody reviewed.

    ``tool_args`` records whether the owner consented to sending TOOL-CALL
    ARGUMENTS, the category a sub-agent start's ``model.route`` question carries.
    Absent PRESERVES the recorded scope and disabling clears it, exactly as the
    ceiling below behaves, so an ordinary switch flip cannot grant or erase it by
    omission. Absent on a keystone that never had it reads as false, which is what
    keeps a consent given before this scope existed meaning only what its owner
    reviewed.

    ``compaction`` records the same thing for a WHOLE SLOT TRANSCRIPT -- the
    conversation text and every tool-call input in it -- which is what
    ``compaction.keep`` sends and neither of the other two scopes covers. It behaves
    identically: absent preserves, disabling clears, a non-boolean is a ``400``, and
    absent on a keystone that never had it reads as false. It is a field of its own
    rather than a wider reading of ``tool_args`` because the owner reviewed that one
    as one tool-call argument.

    ``memory_text`` records the same answer for the TEXT OF RECALLED MEMORIES, the
    category ``memory.recall`` needs, on identical terms. Independent fields because
    they are independent decisions: an owner may want sub-agent starts routed without
    the contents of their memory store leaving the machine, and any order of those
    answers has to be recordable.

    A yes to ``memory_text`` or ``nudge_evidence`` is taken only in the field named after
    its stored key (``consent.GRANT_FIELDS``), which moves when the switch's description
    starts to name more. A page opened before that still shows the earlier description and
    sends the scope's own name: ``false`` there revokes, and ``true`` is a ``409``
    (``decisions_consent_disclosure_changed``) that writes nothing of the body, so no yes
    is recorded for a text its owner did not see. Both names in one body are a ``400``.

    A yes on its own, or a ceiling above 0, also carries ``endpoint``, the address its
    switch was shown for. Another one than config names, or than the record holds, or none
    at all, is the ``409`` below. A no, or a ceiling of 0, never needs it.

    ``history_budget_chars`` records the prior-conversation CEILING the owner
    reviewed, and it is here for the same reason ``endpoint`` is: the value in force
    lives in agent-writable ``config.json``, so a budget recorded only there could be
    raised by the agent whose conversation would then be sent. The gate takes the
    smaller of the two.

    It is optional, and an omitted field PRESERVES the recorded ceiling rather than
    clearing it. The consent card sends ``enabled`` and ``endpoint`` only, so a
    default of 0 would make an ordinary switch flip erase a ceiling recorded through
    this same route. The two facts stay independent: the switch says whether the seam
    may send, the ceiling says how much prior conversation it may carry, and each
    moves only when its own field is present. Disabling still clears the ceiling,
    because a later enable must not inherit a budget nobody re-reviewed.

    Outcomes: ``200`` with the new state; ``400`` for a body that is not a JSON
    object, or whose ``enabled`` is present and not a boolean (plus a string
    ``endpoint`` when enabling, and a non-negative whole ``history_budget_chars``
    when present); ``403`` for a non-owner, for an ENABLING or SCOPE-ONLY write
    the ceiling withdrew, and for an ENABLING write whose configured hosted or
    SageMaker host the ceiling's ``endpoints`` list refuses
    (``decisions_capability_denied``); ``409`` when the echoed
    endpoint is not the one config names now, and for a scope-only write against a
    keystone ENABLED for a different address than config names, and for a yes under a
    re-keyed scope's own name. A scope-only write
    against a REVOKED keystone is not a ``409``: it answers ``200`` and records no
    scope, because a scope is only meaningful while the seam is on and there is no
    address to disagree about; ``500`` for a corrupt keystone, which is left
    byte-identical rather than clobbered (the ``StateCorruptError`` precedent in
    ``handlers/computer_use.py``).
    """
    denied = await _deny_non_owner(request, OP_CONSENT_PUT)
    if denied is not None:
        return denied
    from kiro_crew.config import live
    from kiro_crew.decisions import consent
    from kiro_crew.decisions import gate as _gate

    try:
        body = await request.json()
    except Exception:
        await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="invalid_json")
        return web.json_response({"error": "invalid JSON", "code": _CODE_INVALID_JSON}, status=400)
    # A strict bool, for the same reason the keystone read is a strict identity
    # test: ``"true"`` and ``1`` are not consent.
    #
    # OMITTED is a scope-only write, and it is the only safe shape for one. A body that
    # carries ``enabled`` can only carry what its sender last read, so a view read
    # before a revoke re-grants egress the owner just withdrew -- and no client-side
    # guard can make such a body safe, because the staleness is in the value itself.
    # Omitting it hands ``KEEP_ENABLED`` to the writer, which resolves the switch and the
    # endpoint from the keystone inside its own lock.
    #
    # It is only a standalone write when the body actually names one of the fields it
    # may move on its own: a body naming neither the switch nor any of them asks for
    # nothing and stays a 400, so an empty or misspelled body is refused rather than
    # silently rewriting the record as itself.
    #
    # The history CEILING counts among them. It is not a scope, but it moves on exactly
    # the same terms -- it is a number on the keystone that the card offers on its own,
    # and raising it is not a review of an address -- so a body carrying only
    # ``history_budget_chars`` is a write this route has to accept. Leaving it out made
    # every ceiling save a 400, which is the whole control dead on the one path an owner
    # uses for it.
    _STANDALONE_FIELDS = (
        "tool_args",
        "compaction",
        "memory_text",
        "nudge_evidence",
        "desktop_text",
        "desktop_app_text",
        "browser",
        "browser_images",
        "history_budget_chars",
        *consent.GRANT_FIELDS.values(),
    )
    scope_named = isinstance(body, dict) and any(f in body for f in _STANDALONE_FIELDS)
    enabled = body.get("enabled", consent.KEEP_ENABLED) if isinstance(body, dict) else None
    if enabled is consent.KEEP_ENABLED and not scope_named:
        await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="invalid_body")
        return web.json_response(
            {
                "error": 'body must carry "enabled", or a scope to change on its own',
                "code": _CODE_INVALID_BODY,
            },
            status=400,
        )
    scope_only = enabled is consent.KEEP_ENABLED
    if not scope_only and not isinstance(enabled, bool):
        await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="invalid_body")
        return web.json_response(
            {"error": 'body must be {"enabled": true|false}', "code": _CODE_INVALID_BODY},
            status=400,
        )

    # A whole non-negative number, or absent. Validated rather than coerced for the
    # reason every value on this route is: it is written into a security record, so
    # a value nobody can read back as what the owner reviewed is refused, not
    # rounded. A bool is not a budget.
    #
    # Absent is handed on as ``KEEP_HISTORY_BUDGET`` rather than resolved here: the
    # writer resolves it inside its own read-modify-write, so the ceiling written comes
    # from the same read the write is based on. Reading it on this side instead would
    # hold a number read before a concurrent PUT lowered it, and write that number back
    # -- restoring an egress limit somebody just reduced.
    budget = (
        body.get("history_budget_chars", consent.KEEP_HISTORY_BUDGET)
        if isinstance(body, dict)
        else 0
    )
    if budget is not consent.KEEP_HISTORY_BUDGET and (
        isinstance(budget, bool) or not isinstance(budget, int) or budget < 0
    ):
        await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="invalid_body")
        return web.json_response(
            {
                "error": '"history_budget_chars" must be a whole number of 0 or more',
                "code": _CODE_INVALID_BODY,
            },
            status=400,
        )

    # Every scope is a bool, or absent. Absent is handed on as the writer's KEEP
    # sentinel rather than resolved here, for the same reason the budget is: the writer
    # resolves it inside its own read-modify-write, so the scope written comes from the
    # same read the write is based on. Reading it on this side would hold a value read
    # before a concurrent PUT cleared it, and write that back -- restoring an egress
    # scope somebody just revoked.
    #
    # Validated rather than coerced, and a truthy stand-in is refused: each value
    # decides whether a category of content leaves the machine, so ``"true"`` and
    # ``1`` are 400s rather than silent yeses. ``nudge_evidence`` is also the wake
    # judge's ON switch, which is one more reason none of them is a preference.
    scopes: dict[str, object] = {}
    for field, keep in (
        ("tool_args", consent.KEEP_TOOL_ARGS),
        ("compaction", consent.KEEP_COMPACTION),
        ("memory_text", consent.KEEP_MEMORY_TEXT),
        ("nudge_evidence", consent.KEEP_NUDGE_EVIDENCE),
        ("desktop_text", consent.KEEP_DESKTOP_TEXT),
        ("desktop_app_text", consent.KEEP_DESKTOP_APP_TEXT),
        ("browser", consent.KEEP_BROWSER),
        ("browser_images", consent.KEEP_BROWSER_IMAGES),
    ):
        grant_field = consent.GRANT_FIELDS.get(field, field)
        named = [name for name in dict.fromkeys((field, grant_field)) if name in body]
        if len(named) > 1 or any(not isinstance(body[name], bool) for name in named):
            await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="invalid_body")
            once = ", under one name" if len(named) > 1 else ""
            return web.json_response(
                {"error": f'"{field}" must be true or false{once}', "code": _CODE_INVALID_BODY},
                status=400,
            )
        value = body[named[0]] if named else keep
        # A yes from a page that shows the description this scope had before it was
        # re-keyed. Refused whole and out loud: storing it would record a consent to a
        # text its owner did not see, and dropping it would leave them a switch that
        # looks answered.
        if value is True and named[0] != grant_field:
            await _audit(
                request, operation=OP_CONSENT_PUT, outcome="denied", error="disclosure_changed"
            )
            return web.json_response(
                {
                    "error": "the description of this switch changed; reload the page, "
                    "read it and turn the switch on there",
                    "code": _CODE_DISCLOSURE_CHANGED,
                },
                status=409,
            )
        scopes[field] = value

    # Bound to the endpoint the owner REVIEWED, checked against the one the
    # config names now. Equal: consent is for the address on screen, and the one
    # the gate will hold the config to afterwards. Different: the config moved
    # under the owner's review, so refuse and let the card show the new address.
    config = live.snapshot()
    endpoint = _gate.configured_endpoint(config)
    # ONE probe for this request, resolved before the branch so the refusal below
    # and the ``permits`` value in the response cannot disagree. Off the loop:
    # profile resolution may read from disk.
    withdrawn = await asyncio.to_thread(_seam_withdrawn, config)
    # What the fleet ceiling is held against is whether this write GRANTS something:
    # consent itself, or an egress scope. Only a grant is gated -- a disabling or
    # revoking PUT stays available so an owner can clear a record written before the pin
    # (the gate already reads it as off, so the write changes no authority, it only
    # tidies the record), and trapping them with a stale `"enabled": true` they cannot
    # clear would be worse than the record.
    #
    # A scope-only write is in scope for this: it carries ``KEEP_ENABLED`` and therefore
    # asserts nothing about consent, but turning a scope ON under a pin would still
    # record an egress permission the fleet has withdrawn.
    #
    # A NON-ZERO history ceiling grants too, on exactly that reading: the number bounds
    # how much prior conversation the seam may carry, so recording one under a pin books
    # an egress allowance for the moment the pin lifts -- and the pin is when it is
    # cheapest to record, because nothing sends while it holds. Tested by VALUE and not
    # against the recorded ceiling: reading the old number here would be the stale read
    # this route refuses to take (the writer resolves the sentinel under its own lock),
    # and no read is needed, because ``0`` is the only budget write that cannot widen
    # anything. So ``0`` stays available under a pin for the reason a revoke does -- it
    # is how prior turns are taken back -- and any other number waits for the pin to
    # lift. ``enabled is False`` is excluded because the writer forces the ceiling to 0
    # on a disabling write, so such a PUT records no allowance and must not be trapped.
    budget_grants = (
        budget is not consent.KEEP_HISTORY_BUDGET and budget > 0 and enabled is not False
    )
    grants = enabled is True or any(value is True for value in scopes.values()) or budget_grants
    # The same answer, carried to the audit verb below with the ABSENT case kept apart
    # from the false one: `budget_grants` is False both for a ceiling that widens nothing
    # and for a body that mentioned no ceiling at all, and those two must not audit alike
    # -- a PUT asserting nothing is `allowed`, not `revoked`.
    budget_asserts: object = (
        budget_grants if budget is not consent.KEEP_HISTORY_BUDGET else consent.KEEP_HISTORY_BUDGET
    )
    if grants and withdrawn:
        await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="capability_denied")
        return web.json_response(
            {
                "error": await asyncio.to_thread(_withdrawal_message, config),
                "code": _CODE_CAPABILITY_DENIED,
            },
            status=403,
        )
    # ``is True``, not truthiness: ``enabled`` may be the ``KEEP_ENABLED`` sentinel,
    # which is an object and therefore truthy. Only a write that actually turns consent
    # on has to echo the reviewed address -- a scope-only write is not consenting to an
    # address, it is leaving the recorded one exactly as it is.
    if enabled is True:
        from kiro_crew import decision_models
        from kiro_crew.decisions.local_models import ENDPOINT_NONE

        # Nothing would be sent with no model chosen, so turning consent on would
        # record a yes for an address that is not one. The same holds for an address
        # ``decision_models.blocks`` stops that is not a registered entry's; a
        # registered entry is asked through its own check below, after the policy.
        entry = decision_models.for_endpoint(endpoint)
        if endpoint == ENDPOINT_NONE or (entry is None and decision_models.blocks(endpoint)):
            await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="no_model")
            return web.json_response(
                {"error": "choose a decision model first", "code": _CODE_NO_MODEL},
                status=409,
            )
        from kiro_crew.dashboard.handlers.decisions_sagemaker import consent_endpoint_refused

        # The send path refuses a host the ceiling's ``endpoints`` list names off, so
        # a yes recorded for it would be consent to a destination nothing can reach.
        # A local preset is not asked.
        if await asyncio.to_thread(consent_endpoint_refused, endpoint):
            await _audit(
                request, operation=OP_CONSENT_PUT, outcome="denied", error="capability_denied"
            )
            return web.json_response(
                {
                    "error": "this decision model is turned off by policy",
                    "code": _CODE_CAPABILITY_DENIED,
                },
                status=403,
            )
        reviewed = consent.normalize_endpoint(body.get("endpoint"))
        if not reviewed:
            await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="invalid_body")
            return web.json_response(
                {
                    "error": 'enabling needs the reviewed "endpoint" echoed back',
                    "code": _CODE_INVALID_BODY,
                },
                status=400,
            )
        if reviewed != endpoint:
            await _audit(
                request, operation=OP_CONSENT_PUT, outcome="denied", error="endpoint_changed"
            )
            return web.json_response(
                {
                    "error": "the provider endpoint changed since it was reviewed; read it again",
                    "code": _CODE_ENDPOINT_CHANGED,
                    "configured_endpoint": endpoint,
                },
                status=409,
            )
        if entry is not None:
            from kiro_crew.dashboard.handlers.decisions_entries import unavailable_reason

            # An edition's entry is asked NOW, last of all (the policy allowed it and
            # the body is valid): a yes is recorded only for an entry whose check says
            # it is offered, never from an answer left in memory or from none.
            reason = await unavailable_reason(endpoint)
            if reason is not None:
                await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="entry")
                return web.json_response({"error": reason, "code": _CODE_NO_MODEL}, status=409)
    elif scope_only and grants:
        # The address the switch or the number was shown for, on every yes. The writer then
        # holds the RECORDED one to the same address under its lock, so nothing is granted
        # for an address its owner did not have in front of them. None given is a page from
        # before this rule, which may show another model: refused too, and a reload brings
        # the page that sends it. A no, or a ceiling of 0, needs none.
        if consent.normalize_endpoint(body.get("endpoint")) != endpoint:
            await _audit(
                request, operation=OP_CONSENT_PUT, outcome="denied", error="endpoint_changed"
            )
            return web.json_response(
                {
                    "error": "the provider endpoint is not the one this switch was shown for; "
                    "read it again",
                    "code": _CODE_ENDPOINT_CHANGED,
                    "configured_endpoint": endpoint,
                },
                status=409,
            )
    try:
        state = await asyncio.to_thread(
            consent.save_enabled,
            enabled,
            endpoint=endpoint,
            history_budget_chars=budget,
            **scopes,
        )
        from kiro_crew.decisions import pause

        pause.clear()
    except consent.ConsentCorruptError as exc:
        await _audit(request, operation=OP_CONSENT_PUT, outcome="error", error="corrupt")
        return web.json_response(
            {"error": f"decisions_consent.json is unreadable: {exc}", "code": _CODE_CORRUPT},
            status=500,
        )
    except consent.ConsentEndpointMovedError:
        # The scope branch above checked that consent stands for the address config
        # names, then the writer found the keystone bound to a different one: a
        # re-bind landed between the two. Same 409 and the same code the pre-lock
        # checks answer with, because it is the same refusal -- the card re-reads and
        # shows the address in force -- and nothing was written.
        await _audit(request, operation=OP_CONSENT_PUT, outcome="denied", error="endpoint_changed")
        return web.json_response(
            {
                "error": "a scope needs consent in force for the endpoint config names",
                "code": _CODE_ENDPOINT_CHANGED,
                "configured_endpoint": endpoint,
            },
            status=409,
        )
    # Written and audited as the security decision it is: which way the switch
    # went is the one fact an auditor reconstructing "when did egress start" needs.
    # The endpoint travels in the row: "when did egress start, and to where" is
    # the pair an auditor needs.
    await _audit(
        request,
        operation=OP_CONSENT_PUT,
        # The verb names what THIS write ASSERTS, not the state it leaves behind. A
        # scope-only PUT that turns a scope off is a revocation even while consent stays
        # on, so a verb read off the recorded flag names it "granted" -- the opposite of
        # what the request asked for, in the one record an auditor reconstructs egress
        # from. Only fields the body actually carries count: a sentinel means the field is
        # absent, so it asserts nothing. A body that asserts nothing at all changes
        # nothing and is neither, so it audits as a plain allowed read-modify-write. A
        # mixed write that grants one thing and revokes another reads as "granted",
        # naming the widest thing it does; `resources` below carries every recorded value,
        # so the row says exactly what the file holds afterwards either way.
        #
        # The CEILING is judged on the same terms the governance check above judges it
        # on, and by reusing that same value rather than a second test of it: a bigger
        # number widens egress, so it is a grant, and `0` takes prior turns back, so it
        # is a revocation. One expression decides both what a pin refuses and what the
        # row says happened, which is the only way the two cannot drift into a refused
        # write the log calls something else.
        # A scope-only write is judged by the same rule rather than given a word of
        # its own: one word for every scope write collapses a GRANT and a REVOCATION
        # into the same row, and which way a scope moved is the fact an auditor
        # reconstructing when egress started actually needs.
        outcome=_consent_write_verb(enabled, *scopes.values(), budget_asserts),
        resources=(
            f"decisions_consent.json endpoint={endpoint} "
            f"history_budget_chars={consent.consented_history_budget(state)} "
            f"tool_args={consent.consented_tool_args(state)} "
            f"compaction={consent.consented_compaction(state)} "
            f"memory_text={consent.consented_memory_text(state)} "
            f"nudge_evidence={consent.consented_nudge_evidence(state)} "
            f"desktop_text={consent.consented_desktop_text(state)} "
            f"desktop_app_text={consent.consented_desktop_app_text(state)} "
            f"browser={consent.consented_browser(state)} "
            f"browser_images={consent.consented_browser_images(state)}"
        ),
    )
    _tell_dashboards(request)
    judge_withdrawn = await asyncio.to_thread(_judge_withdrawn)
    return web.json_response(
        await asyncio.to_thread(
            _payload, state, denied=withdrawn, judge_denied=judge_withdrawn, config=config
        )
    )


async def api_decisions_feedback(request: web.Request) -> web.Response:
    """POST /api/decisions/feedback -- record one verdict about one turn.

    Body: ``{"turn_id": str, "verdict": "right"|"wrong"|null, "side": "jev"|"baseline"}``.
    ``verdict: null`` is a real value and means the person TOOK BACK an earlier
    verdict, which the log has to be able to say; ``side`` names which of the two
    answers the verdict is about and is required for every verdict, including a
    cleared one, because a row that names no side names no decision.

    Writes exactly one APPENDED row and never touches an existing one. A verdict
    is a second event about the turn, not a correction of the row that recorded
    it, so a changed mind reads as two rows with two timestamps -- which is what
    makes "when did they change their mind" answerable at all. The append goes
    through the log's own writer, off the event loop, so it inherits the pinned
    destination, the per-file size ceiling and the day-file retention sweep rather
    than re-implementing any of them
    (:mod:`kiro_crew.decisions.log`, ``no-blocking-call-on-event-loop``).

    Outcomes: ``200 {"ok": true}``; ``400`` for a body that is not a JSON object
    with a non-empty ``turn_id``, a PRESENT ``verdict`` key in the allowed set (or
    ``null``) and a side in the allowed set; ``403`` for a non-owner; ``503
    decisions_feedback_not_recorded`` when the append did not land. An omitted
    ``verdict`` is a ``400`` and not a retract: ``null`` is the retract, so a body
    that dropped the field would otherwise record one.

    That last one is the difference between this caller and every other writer of
    the decision log. Elsewhere a dropped row is an observation nobody promised,
    so ``log.append`` swallows it. Here the row IS the person's answer, and the
    day-file has a size ceiling that the turn's own rows share: on a busy sampled
    day the ceiling is reached by round traffic, and a ``200`` would tell the
    owner their verdict was recorded while nothing was written. So the append's
    verdict is read and reported, and the SEL row says ``denied`` for it -- a
    refusal that audits as success is the same lie one layer down.
    """
    denied = await _deny_non_owner(request, OP_FEEDBACK)
    if denied is not None:
        return denied
    from kiro_crew.decisions import log as _log

    try:
        body = await request.json()
    except Exception:
        await _audit(
            request,
            operation=OP_FEEDBACK,
            outcome="denied",
            error="invalid_json",
            resources="decisions log",
        )
        return web.json_response({"error": "invalid JSON", "code": _CODE_INVALID_JSON}, status=400)
    if not isinstance(body, dict):
        body = {}
    turn_id = body.get("turn_id")
    verdict = body.get("verdict")
    side = body.get("side")
    # Validated, not coerced. A row filed under a turn nobody can name, or
    # carrying a verdict outside the pair the reader folds, is a row that makes the
    # summary wrong rather than one that makes it incomplete -- so it is refused
    # here instead of being written and skipped later.
    #
    # ``verdict`` must be PRESENT, and that is a separate clause from its value
    # because ``null`` is a real verdict here: it is how somebody takes an earlier
    # one back. Reading an absent key as that same retract would append an event
    # nobody sent, off a body that just lost the field -- so absence is a refusal
    # and only a written ``null`` clears. The keystone writer draws the same line
    # with ``consent.KEEP_HISTORY_BUDGET``, for the same reason: no in-band value
    # can also mean "not asked".
    valid = (
        isinstance(turn_id, str)
        and turn_id.strip() != ""
        and "verdict" in body
        and (verdict is None or verdict in _log.FEEDBACK_VERDICTS)
        and side in _log.FEEDBACK_SIDES
    )
    if not valid:
        await _audit(
            request,
            operation=OP_FEEDBACK,
            outcome="denied",
            error="invalid_body",
            resources="decisions log",
        )
        return web.json_response(
            {
                "error": (
                    'body must be {"turn_id": str, "verdict": "right"|"wrong"|null, '
                    '"side": "jev"|"baseline"}'
                ),
                "code": _CODE_FEEDBACK_INVALID_BODY,
            },
            status=400,
        )
    row = _log.build_feedback_row(turn_id=turn_id, verdict=verdict, side=side)
    written = await asyncio.to_thread(_log.append, row)
    if not written:
        await _audit(
            request,
            operation=OP_FEEDBACK,
            outcome="denied",
            error="not_recorded",
            resources=f"decisions log verdict={row['verdict']} side={row['side']}",
        )
        return web.json_response(
            {
                "error": "the verdict could not be written to the decision log",
                "code": _CODE_FEEDBACK_NOT_RECORDED,
            },
            status=503,
        )
    await _audit(
        request,
        operation=OP_FEEDBACK,
        outcome="allowed",
        resources=f"decisions log verdict={row['verdict']} side={row['side']}",
    )
    return web.json_response({"ok": True})


# ── Local models ─────────────────────────────────────────────────────────────
#
# ``GET /api/decisions/provider`` lists the local presets and which one the config
# names; ``PUT`` switches the provider to a preset. The PUT is the ONE dashboard
# writer of ``decisions.provider.*``: the generic config PATCH excludes that section
# so a dashboard caller cannot choose where decision state is sent, and this route
# keeps that true by taking a preset id and a port, never a URL. The endpoint it
# writes is either the shipped Jev default or ``http://127.0.0.1:<port>/v1/systemone``,
# built here. Owner-only on both verbs, for the reasons the module docstring gives.
#
# Consent is bound to the endpoint, so a switch leaves an existing consent pointing
# at the old address. Switching TO a local preset carries a standing consent across
# to the new address, because the owner is choosing it in this request and nothing
# it sends leaves the machine. Switching back to hosted Jev never does: that is the
# direction that starts egress, and it waits for the consent switch like any other
# change of address.

_CODE_PROVIDER_INVALID_BODY = "decisions_provider_invalid_body"
_CODE_PROVIDER_WRITE_FAILED = "decisions_provider_write_failed"

OP_PROVIDER_GET = "decisions_provider_get"
OP_PROVIDER_PUT = "decisions_provider_put"


def _provider_payload() -> dict:
    """The presets and the preset the config names now. Filesystem IO."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.handlers.decisions_entries import entries_payload
    from kiro_crew.dashboard.handlers.decisions_offers import provider_offers, still_sending
    from kiro_crew.dashboard.handlers.decisions_sagemaker import (
        PRESET_SAGEMAKER,
        configured_sagemaker,
        endpoint_refused,
    )
    from kiro_crew.decisions import gate as _gate
    from kiro_crew.decisions import impl_sagemaker, local_models
    from kiro_crew.decisions.capability import PROVIDER_SAGEMAKER, denied_sides
    from kiro_crew.decisions.local_runtime import get_runtime, host_glibc_too_old, presets_payload

    cfg = live.snapshot() or KiroCrewConfig.load()
    provider = getattr(getattr(cfg, "decisions", None), "provider", None)
    endpoint = _gate.configured_endpoint(cfg)
    model = getattr(provider, "model", "")
    runtime = get_runtime()
    status = runtime.status()
    active = local_models.active_id(endpoint, model)
    sagemaker = configured_sagemaker(endpoint)
    if sagemaker is not None:
        active = PRESET_SAGEMAKER
    hosted_denied, local_denied = denied_sides()
    offers = provider_offers(
        hosted_denied=hosted_denied,
        local_denied=local_denied,
        sagemaker_region=(sagemaker or {}).get("region", ""),
    )
    hosted_permitted = offers["hosted_permitted"]
    sagemaker_permitted = offers["sagemaker_permitted"]
    # The hosted default (or an unset endpoint, which falls back to it) that the
    # ceiling's ``endpoints`` or ``providers`` list refuses is a provider the send path
    # never reaches: report "No model" so the card asks for a choice instead of naming
    # a destination. The config is not rewritten. A row-level denial keeps its own reading.
    if active == local_models.PRESET_JEV and not hosted_denied and not hosted_permitted:
        active = local_models.PRESET_NONE
    # The same holds for a configured SageMaker address whose own regional runtime host
    # the ceiling refuses, whatever other regions it permits, or that the ``providers``
    # list does not allow: the send path and the consent PUT refuse it, so it reads "No
    # model". Whether the SageMaker OPTION is offered is a separate answer.
    configured_refused = False
    if (
        active == PRESET_SAGEMAKER
        and not hosted_denied
        and (
            not offers["listed"].get(PROVIDER_SAGEMAKER, False)
            or endpoint_refused(endpoint, audit=False)
        )
    ):
        active = local_models.PRESET_NONE
        configured_refused = True
    payload = {
        "presets": presets_payload(runtime),
        # This host's glibc and the presets' floor when it is older, so the card draws
        # every preset not available with that floor; null otherwise.
        "host_glibc": host_glibc_too_old(),
        # The server the gateway runs for the chosen preset: downloading, installing,
        # starting, running or error. ``idle`` when no local preset is wanted.
        "runtime": status,
        "active": active,
        "configured_endpoint": endpoint,
        # The card needs to say when a hand-written address gets no key; the one
        # predicate the oracle uses decides it, so the two surfaces cannot disagree.
        "loopback": local_models.is_loopback_endpoint(endpoint),
        # Which options the fleet allows. Hosted Jev: ``capabilities.decisions`` AND
        # the ceiling's ``endpoints`` list for its host. A local preset: both rows.
        # A refused option is not offered, so the picker hides hosted Jev and SageMaker.
        "hosted_permitted": hosted_permitted,
        "local_permitted": not local_denied,
        # The parts of a valid configured ``sagemaker://`` address, else null. An
        # address that does not parse stays ``custom``: the picker cannot name it.
        "sagemaker": sagemaker,
        # Whether the SageMaker option can work here; the card names the install.
        "sagemaker_available": impl_sagemaker.boto3_installed(),
        # The hosted row permits and the ceiling's ``endpoints`` list permits a
        # SageMaker runtime host in at least one region.
        "sagemaker_permitted": sagemaker_permitted,
        # The configured SageMaker address itself is refused by the ceiling's
        # ``endpoints`` list (its own regional host) or its ``providers`` list, so
        # ``active`` reads "none".
        "configured_refused": configured_refused,
        # Per decision model, by allow-list id: whether the ceiling allows it, every
        # part that governs it ANDed (``decisions_offers``). The picker draws a refused
        # model greyed with the administrator's wording; the PUT refuses it.
        "provider_permitted": offers["provider_permitted"],
        "still_sending": still_sending(cfg),
    }
    # The entries an edition registered, when there are any; else ``payload`` as it is.
    return entries_payload(payload, endpoint, offers, hosted_denied)


async def api_decisions_provider_get(request: web.Request) -> web.Response:
    """GET /api/decisions/provider -- the local presets and which one is configured."""
    denied = await _deny_non_owner(request, OP_PROVIDER_GET)
    if denied is not None:
        return denied
    from kiro_crew.dashboard.handlers.decisions_entries import refresh_offers

    # Whether each entry an edition registered is offered now: asked where the owner
    # opens the list, never for a decision, and only of entries the policy allows.
    await refresh_offers()
    payload = await asyncio.to_thread(_provider_payload)
    await _audit(
        request,
        operation=OP_PROVIDER_GET,
        outcome="allowed",
        resources=f"decisions.provider active={payload['active']}",
    )
    return web.json_response(payload)


def _write_provider(endpoint: str, model: str, timeout_ms: int) -> None:
    """Set ``decisions.provider`` endpoint, model and timeout; keep every other key."""
    from kiro_crew.config.loader import config_path, update_config_locked

    def _mutate(data: dict) -> dict:
        section = data.setdefault("decisions", {})
        if not isinstance(section, dict):
            raise ValueError("config section 'decisions' is not an object")
        provider = section.setdefault("provider", {})
        if not isinstance(provider, dict):
            raise ValueError("config section 'decisions.provider' is not an object")
        provider.update({"endpoint": endpoint, "model": model, "timeout_ms": timeout_ms})
        return data

    update_config_locked(config_path(), mutate=_mutate)


#: Serialises provider switches: the config write and the consent carry land as
#: one change. The startup resume takes it too, so a switch made just after boot
#: cannot be overtaken by a resume that read the config before it.
_PROVIDER_SWITCH_LOCK = LoopBoundLock()


async def resume_local_decision_model(on_serving_change: Callable[[], None]) -> str:
    """Start the preset the provider names, under the provider-switch lock; its id or ""."""
    from kiro_crew.decisions.local_runtime import resume_configured

    async with _PROVIDER_SWITCH_LOCK:
        return await asyncio.to_thread(resume_configured, on_serving_change)


def _carry_consent(endpoint: str, model: str) -> bool:
    """Re-bind a standing consent to local *endpoint*; whether it did. Filesystem IO."""
    from kiro_crew.decisions import consent
    from kiro_crew.decisions.capability import is_decisions_denied, provider_id
    from kiro_crew.decisions.local_models import is_loopback_endpoint

    # Only route-built preset addresses reach here, so both rows govern, and the
    # preset's own ``providers`` entry: a standing consent is never carried to a
    # model the ceiling does not allow.
    if not is_loopback_endpoint(endpoint) or is_decisions_denied(
        local=True, provider=provider_id(endpoint, model)
    ):
        return False
    # One locked check-and-write: a consent revoked while this PUT ran stays revoked.
    return consent.rebind_if_enabled(endpoint)


async def api_decisions_provider_put(request: web.Request) -> web.Response:
    """PUT /api/decisions/provider -- ``{"preset": id}`` switches the provider.

    ``preset`` is ``"jev"``, ``"none"`` or a local preset id, or ``"sagemaker"`` with
    ``endpoint_name``, ``region`` and an optional ``profile``, from which the route
    builds the ``sagemaker://`` address. Anything else is a 400: no field
    of the body is written verbatim, which is what keeps a URL out of this route.
    A SageMaker address is not a loopback one, so no standing consent is carried to it.
    Choosing a local preset also starts it -- download, install and serve, in the
    background -- and choosing hosted Jev or ``"none"`` stops it; the GET reports progress.
    """
    denied = await _deny_non_owner(request, OP_PROVIDER_PUT)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        await _audit(
            request,
            operation=OP_PROVIDER_PUT,
            outcome="denied",
            error="invalid_json",
            resources="decisions.provider",
        )
        return web.json_response({"error": "invalid JSON", "code": _CODE_INVALID_JSON}, status=400)
    from kiro_crew.dashboard.handlers.decisions_provider_target import (
        _drive_runtime,
        overlay_refusal,
        provider_target,
    )
    from kiro_crew.dashboard.handlers.decisions_sagemaker import ProviderRefused

    try:
        target = await asyncio.to_thread(provider_target, body)
    except ProviderRefused as refused:
        await _audit(
            request,
            operation=OP_PROVIDER_PUT,
            outcome="denied",
            error=refused.code,
            resources="decisions.provider",
        )
        return refused.response()
    if target is None:
        await _audit(
            request,
            operation=OP_PROVIDER_PUT,
            outcome="denied",
            error="invalid_body",
            resources="decisions.provider",
        )
        return web.json_response(
            {
                "error": 'body must be {"preset": "jev"}, {"preset": "none"}, {"preset": <local id>}'
                ' or {"preset": "sagemaker", "endpoint_name", "region"[, "profile"]}',
                "code": _CODE_PROVIDER_INVALID_BODY,
            },
            status=400,
        )
    endpoint, model, timeout_ms = target
    from kiro_crew.dashboard.handlers.decisions_sagemaker import switch_refused
    from kiro_crew.decisions.capability import names_local_preset

    # A switch to a side the fleet withdrew would leave a provider nothing may use;
    # refuse it where the owner is looking rather than letting decisions stop quietly.
    # The endpoint was built here from a preset id, so its shape is the answer.
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    target_local = names_local_preset(endpoint, model)
    # "No model" sends nothing and runs nothing, so no row has anything to withhold:
    # it is the way out on a fleet that denies both, and it is never refused.
    if endpoint != ENDPOINT_NONE and await asyncio.to_thread(
        switch_refused, endpoint, model, local=target_local
    ):
        await _audit(
            request,
            operation=OP_PROVIDER_PUT,
            outcome="denied",
            error=_CODE_CAPABILITY_DENIED,
            resources=f"decisions.provider endpoint={endpoint}",
        )
        return web.json_response(
            {
                "error": "this decision model is not allowed by your administrator",
                "code": _CODE_CAPABILITY_DENIED,
            },
            status=403,
        )
    from kiro_crew.dashboard.handlers.decisions_entries import require_offered

    # An entry an edition registered is picked only while its own check says it is
    # offered, asked now: a pick that is refused writes nothing, so the model in
    # use stays. Asked after the ceiling, so a refused model's check is never run.
    try:
        await require_offered(endpoint)
    except ProviderRefused as refused:
        await _audit(
            request,
            operation=OP_PROVIDER_PUT,
            outcome="denied",
            error=refused.code,
            resources=f"decisions.provider endpoint={endpoint}",
        )
        return refused.response()
    from kiro_crew.config.loader import PendingEditBlocksSave
    from kiro_crew.dashboard.handlers.agents import _get_config_lock
    from kiro_crew.dashboard.handlers.core import _hot_apply_after_write

    # A pick config.local.json would override is refused before anything is written.
    overlay_refused = await overlay_refusal(request, endpoint)
    if overlay_refused is not None:
        return overlay_refused

    # One switch at a time, end to end: the config write and the consent carry that
    # follows it are one change, and two PUTs interleaving them would leave the
    # config naming one address and the keystone the other.
    from kiro_crew.decisions import pause

    async with _PROVIDER_SWITCH_LOCK:
        before = pause.generation()
        try:
            async with _get_config_lock():
                await asyncio.to_thread(_write_provider, endpoint, model, timeout_ms)
            await _hot_apply_after_write()
            if pause.generation() == before:
                # The config watcher clears on a change. This is the model in use, picked again.
                pause.clear()
        except Exception as exc:
            # Class only: a config error can carry a path, and the row names what was
            # being written rather than why the disk refused it.
            await _audit(
                request,
                operation=OP_PROVIDER_PUT,
                outcome="error",
                error=type(exc).__name__,
                resources=f"decisions.provider endpoint={endpoint}",
            )
            if isinstance(exc, PendingEditBlocksSave):
                # A pending config.json change: the dashboard chain answers it 409.
                raise
            return web.json_response(
                {"error": "the provider could not be saved", "code": _CODE_PROVIDER_WRITE_FAILED},
                status=500,
            )
        # The provider is written and applied from here on, so a failure to carry
        # consent must not read as "nothing changed": it is reported as not carried,
        # which is also the state the keystone is in -- nothing is sent until the
        # owner turns the switch off and on again.
        try:
            carried = await asyncio.to_thread(_carry_consent, endpoint, model)
        except Exception as exc:
            carried = False
            await _audit(
                request,
                operation=OP_PROVIDER_PUT,
                outcome="error",
                error=f"consent_carry:{type(exc).__name__}",
                resources=f"decisions_consent.json endpoint={endpoint}",
            )
        await asyncio.to_thread(_drive_runtime, endpoint, model)
    await _audit(
        request,
        operation=OP_PROVIDER_PUT,
        outcome="allowed",
        resources=f"decisions.provider endpoint={endpoint} model={model} consent_carried={carried}",
    )
    # Again after the config frame: the consent carried to the new address came later.
    _tell_dashboards(request)
    return web.json_response(await asyncio.to_thread(_provider_payload))


OP_LOCAL_MODEL_STATUS = "decisions_local_model_status"


async def api_decisions_local_model_status(request: web.Request) -> web.Response:
    """GET /api/decisions/local-models/status -- what the runtime is doing, for polling.

    The card polls this every two seconds while a model downloads. It reads one
    in-memory status and the installed flags, and writes no audit row: the provider
    GET audits every read and evaluates governance twice, which at that rate would
    bury the trail an auditor reads in thousands of identical rows.
    """
    denied = await _deny_non_owner(request, OP_LOCAL_MODEL_STATUS)
    if denied is not None:
        return denied
    from kiro_crew.decisions.local_runtime import get_runtime

    runtime = get_runtime()
    # One hop for both: status() takes the runtime's lock, which a worker holds
    # briefly, and the event loop never waits on a thread's lock.
    payload = await asyncio.to_thread(
        lambda: {"runtime": runtime.status(), "installed": runtime.installed_ids()}
    )
    return web.json_response(payload)


_CODE_LOCAL_MODEL_UNKNOWN = "decisions_local_model_unknown"
_CODE_LOCAL_MODEL_IN_USE = "decisions_local_model_in_use"
_CODE_LOCAL_MODEL_DELETE_FAILED = "decisions_local_model_delete_failed"
OP_LOCAL_MODEL_DELETE = "decisions_local_model_delete"


async def api_decisions_local_model_delete(request: web.Request) -> web.Response:
    """DELETE /api/decisions/local-models/{id} -- remove a downloaded preset.

    Refused for the preset the provider names: deleting the files under a running
    server would break it, and the owner switches away first.
    """
    denied = await _deny_non_owner(request, OP_LOCAL_MODEL_DELETE)
    if denied is not None:
        return denied
    from kiro_crew.decisions import local_models
    from kiro_crew.decisions.local_runtime import get_runtime

    preset = local_models.get(request.match_info.get("id"))
    if preset is None:
        return web.json_response(
            {"error": "unknown local model", "code": _CODE_LOCAL_MODEL_UNKNOWN}, status=404
        )
    # Under the switch lock: a provider PUT activating this preset and this delete
    # are one or the other, never interleaved, so a fresh download is not removed
    # from under the runtime that just started on it.
    async with _PROVIDER_SWITCH_LOCK:
        payload = await asyncio.to_thread(_provider_payload)
        in_use = payload["active"] == preset.id or payload["runtime"]["preset"] == preset.id
        if not in_use:
            # The runtime refuses while a stopped worker is still finishing a step on
            # these files; the status above does not report that worker.
            try:
                in_use = not await asyncio.to_thread(get_runtime().remove, preset)
            except OSError as exc:
                # Class only, for the reason the provider write gives: an OS error
                # carries a path.
                await _audit(
                    request,
                    operation=OP_LOCAL_MODEL_DELETE,
                    outcome="error",
                    error=type(exc).__name__,
                    resources=f"decisions.local_model {preset.id}",
                )
                return web.json_response(
                    {
                        "error": "some of this model's files could not be removed",
                        "code": _CODE_LOCAL_MODEL_DELETE_FAILED,
                    },
                    status=500,
                )
    if in_use:
        await _audit(
            request,
            operation=OP_LOCAL_MODEL_DELETE,
            outcome="denied",
            error=_CODE_LOCAL_MODEL_IN_USE,
            resources=f"decisions.local_model {preset.id}",
        )
        return web.json_response(
            {
                "error": "this model is in use; choose another first",
                "code": _CODE_LOCAL_MODEL_IN_USE,
            },
            status=409,
        )
    await _audit(
        request,
        operation=OP_LOCAL_MODEL_DELETE,
        outcome="allowed",
        resources=f"decisions.local_model {preset.id}",
    )
    return web.json_response(await asyncio.to_thread(_provider_payload))
