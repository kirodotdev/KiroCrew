"""Own decision-card row helpers."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import web

logger = logging.getLogger(__name__)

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


def _bg_shared_backend(request: web.Request) -> str | None:
    """The shared background runtime's backend, as a chat slot reports it. Never raises.

    Blocking: the backend is read from config. An unknown backend or a backend with
    no shared runtime reports ``None`` so a chat cannot be offered a lane the runner
    will refuse.
    """
    try:
        from kiro_crew.acp_backends import backend_to_stored
        from kiro_crew.decisions import impl_llm
        from kiro_crew.llm_helpers import _background_spawn_backend

        sessions = request.app["state"].sessions
        backend = _background_spawn_backend(sessions)
        if not isinstance(backend, str) or not impl_llm.has_shared_runtime(sessions):
            return None
        return backend_to_stored(backend)
    except Exception:
        logger.debug("decisions: background runtime backend unreadable; reporting none")
        return None


def _route_row_denied(name: str, lane: str, config: Any | None = None) -> bool:
    """Whether governance denies the route row's resolved targets."""
    from kiro_crew.decisions import gate as _gate

    return _gate._targets_denied(
        config,
        None,
        name,
        _gate.lane_model(config, lane=lane, point=name),
        lane,
        audit=False,
    )


def _route_lane_sends(
    name: str,
    lane: str,
    state: dict,
    *,
    denied: bool,
    llm_denied: bool,
    config: Any | None = None,
) -> bool:
    """Whether the gate's config-derived refusals let *name* send on *lane* now.

    No SEL row; never raises. A new governance or lane refusal outside
    ``_keystone_holds`` and ``_targets_denied`` needs a line here.
    """
    from kiro_crew.decisions import gate as _gate

    try:
        ok = (
            not llm_denied and _gate.owner_switch_on(config, state)
            if lane == _gate.LANE_LLM
            else not denied and _gate._keystone_holds(config, state, name)[0]
        )
        return ok and not _route_row_denied(name, lane, config)
    except Exception:
        return False


def _points(
    state: dict,
    *,
    permits: bool,
    denied: bool = False,
    judge_denied: bool | None = None,
    answers: bool | None = None,
    config: Any | None = None,
    background_backend: str | None = None,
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

    ``model.route`` has two providers too. Its endpoint lane repeats the keystone
    terms the send path checks before governance, including that a local preset is
    serving; its small-model lane runs only when the owner pinned it AND the keystone
    is switched on AND *background_backend* names a shared runtime. Both lanes
    require the fleet ``points`` list to admit the point; this presentation read
    asks without an audit row. The row carries that backend as a chat slot reports
    it, so a chat can apply the runner's same-backend rule before it offers routing.
    ``auto`` without consent runs neither, so that row is ``off`` and names no lane.

    *judge_denied* is the ceiling every LLM lane obeys: the row alone, never the
    configured model's ``providers`` entry, because that lane sends to the provider the
    owner's sessions use, not to the configured decision model
    (``gate._lane_authority``). ``None`` reads it as *denied*.
    """
    # ``_h`` is the handler module, read at call time: tests patch its helpers there.
    from kiro_crew.computer_use.desktop_agent import addressed as _addressed
    from kiro_crew.dashboard.handlers import decisions as _h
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
    sampled = _h._sampling_admits_anybody(config)
    # A local model whose server is still starting, or failed to, is sent nothing. The gate
    # gives a loop to the small model meanwhile, on Automatic.
    if answers is None:
        answers = _gate.preset_answers(config)
    rows: list[dict] = []
    for name in _gate.DECISION_POINT_NAMES:
        # From the gate's own scope map, so a point that gains a scope is listed with
        # it and needs no edit here or in the card.
        scope = _gate.POINT_SCOPE_KEYS.get(name)
        lane_point = _gate.LANE_POINTS.get(name)
        owner_gated = lane_point is not None and lane_point.llm_owner_gated
        # A two-lane point's row names the lane that would actually run (see the
        # docstring); the sampled share binds every lane of it, as it binds every row.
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
            lane = _h._point_lane(name, jev_armed, config)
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
                status = _POINT_ACTIVE if _h._llm_lane_available() else _POINT_OFF
            else:
                # The Jev lane, either pinned or resolved to because it is armed. An
                # unarmed pinned lane is the owner naming one that cannot run: the gate
                # refuses rather than answering from the other, so the row says which
                # grant is missing instead of calling it active.
                if jev_armed:
                    status = _POINT_ACTIVE
                elif permits and not agreed:
                    status = _POINT_NEEDS_SCOPE
                else:
                    status = _POINT_OFF
        elif owner_gated:
            lane = _h._point_lane(name, permits, config)
            sends = _route_lane_sends(
                name,
                lane,
                state,
                denied=denied,
                llm_denied=llm_lane_denied,
                config=config,
            )
            if lane == _gate.LANE_LLM:
                # The background backend is the gateway-wide condition the runner
                # compares against each asking session before it acquires anything.
                armed = _h._llm_lane_available() and background_backend is not None
                status = _POINT_ACTIVE if sampled and armed and sends else _POINT_OFF
            else:
                status = _POINT_ACTIVE if sampled and sends else _POINT_OFF
        elif not permits or not sampled or not answers:
            status = _POINT_OFF
        elif scope is not None and not granted.get(scope, False):
            status = _POINT_NEEDS_SCOPE
        elif name == _addressed.POINT and not _addressed.qualifies(_gate.capabilities(config)):
            # The rule the point itself asks by, so the row and the point cannot
            # disagree about a provider slower than the realtime wait.
            status = _POINT_TOO_SLOW
        else:
            status = _POINT_ACTIVE
        # The administrator's lists can refuse one point, or the configured model or host,
        # while the seam stays on: ``decide`` then refuses each request, whatever is
        # granted, so no other status is true. Read with Decisions off too, since the card
        # says then what turning it on starts. A refusal of the model itself (*denied*) is
        # said once, above the list.
        own_lane = lane if name == _gate.JUDGE_POINT or owner_gated else _gate.LANE_ENDPOINT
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
        # On the two-lane rows, so the card's status word names the lane that would
        # answer instead of re-deriving it: the card holds no scope reader for a point
        # whose scope this build does not register.
        if name == _gate.JUDGE_POINT or (owner_gated and (lane == _gate.LANE_LLM or permits)):
            rows[-1]["lane"] = lane
            if name == _gate.JUDGE_POINT:
                # Whether the small model also judges loops that name no condition, so their
                # text goes too. A build that locks the decision model off keeps doing so under
                # a yes that stands, while a policy that refuses it does not, and the rest of
                # this answer reads the same in both.
                rows[-1]["every_loop"] = (
                    lane == _gate.LANE_LLM
                    and status == _POINT_ACTIVE
                    and _gate.judge_evidence_scope_granted(config=config)
                )
        if owner_gated and lane == _gate.LANE_LLM and background_backend is not None:
            rows[-1]["backend"] = background_backend
    return rows
