"""``decide`` -- the one function a point calls, and every refusal in front of it.

Four refusals, cheapest first, each returning ``None``: the keystone
``decisions_consent.json`` does not consent for the configured provider endpoint
(``decisions.consent.permits``); *point* is not in :data:`DECISION_POINT_NAMES`;
the session hashes outside ``decisions.bucket``; the state or a question carries a
credential or an exfiltration-shaped URL. Then the call itself, which returns
``None`` on a timeout, a provider failure, or an answer outside the declared domain.

The first three write nothing at all, which is what makes "no consent leaves the
log directory empty" checkable. The scrub and the call failures write one row,
because a silent scrub is the worst outcome available: the operator would read a
missing row as "not firing" when the seam fires and refuses every time.

Two properties the order is chosen for. Consent is the first thing checked and the
keystone read is the only await before the refusal, so a seam without consent is
provably inert rather than merely fast (pinned by
``test_decisions_gate.TestDisabledPerformsNoAwait``). And the scrub sits BEFORE
the network, so no transport can exist above it.

Config comes from the live watcher's snapshot, read ONCE per call, never from
disk; consent comes from the keystone, never from ``config.json`` (that file is
agent-writable, so it carries no ``enabled`` at all). Anything unreadable -- no
snapshot, no section, a keystone that is absent, corrupt or not a literal
``true`` for this endpoint, a bucket that is not a number, an attribute read that
raises -- resolves to OFF: fail-closed is the only safe direction for a gate whose
open state sends conversation text to a third party.

Two budgets, both named here so a caller can size its own outer wait: the provider
call is bounded by :func:`timeout_secs`, and the row write by
:data:`_LOG_BUDGET_SECS` plus, only after an overrun, the bounded
:data:`_LOG_COMMIT_GRACE_SECS`. Nothing this module logs carries a provider message
or a traceback -- a row's ``error`` is one of the identifiers below and the application
log gets the exception CLASS only, because both artifacts are readable and a provider
can quote the request back.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import threading
import time
from dataclasses import replace
from hashlib import sha256
from typing import Any, Awaitable, Callable, Mapping, NamedTuple, Sequence

from kiro_crew.config.sections import (
    DECISION_HISTORY_BUDGET_DEFAULT,
    DECISION_PROVIDER_ENDPOINT_DEFAULT,
    DECISION_PROVIDER_MODEL_DEFAULT,
)
from kiro_crew.decisions import consent as _consent
from kiro_crew.decisions import log as _log
from kiro_crew.decisions import provider as _provider
from kiro_crew.decisions.pool import off_loop
from kiro_crew.decisions.scan_text import (  # noqa: F401 - clip is for the browser's decide.py
    MAX_UNCLIPPED_SCAN_CHARS,
    UnreadDepthError,
    clip,
    scan_texts,
    sendable,
)
from kiro_crew.decisions.scopes import (  # noqa: F401 -- re-exported facade surface
    _POINT_SCOPES,
    IMAGE_SCOPES,
    POINT_SCOPE_KEYS,
    POINTS_NEEDING_BROWSER,
    POINTS_NEEDING_COMPACTION,
    POINTS_NEEDING_DESKTOP_TEXT,
    POINTS_NEEDING_MEMORY_TEXT,
    POINTS_NEEDING_NUDGE_EVIDENCE,
    REQUEST_SCOPES,
    _point_scope_granted,
    _request_scopes_consented,
    _scope_consented,
    _unscoped_warned,
)
from kiro_crew.decisions.scrub import (  # noqa: F401 -- re-exported facade surface
    _CREDENTIAL_RE,
    ERROR_SCRUBBED_CREDENTIAL,
    ERROR_SCRUBBED_MODEL,
    ERROR_SCRUBBED_SCAN_BOUND,
    ERROR_SCRUBBED_SCAN_FAILED,
    ERROR_SCRUBBED_URL,
    SCRUB_ERRORS,
    _encodable,
    _readable,
    _text_scrub_reason,
    scrub_reason,
)
from kiro_crew.decisions.types import Answers, Box, ImageAsset, Question, _answers_are_valid
from kiro_crew.decisions.types import is_model_id as is_model_id  # noqa: F401
from kiro_crew.decisions.types import question_texts as question_texts  # noqa: F401
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger(__name__)

#: Decision points this build ships; an absent name is refused. Lives here, not in
#: ``config.sections``: nothing in the config is keyed by point name, and this keeps
#: the config loader off a hot path's import graph.
DECISION_POINT_NAMES = (
    "skills.select",
    "message.steer",
    "model.route",
    "compaction.keep",
    "memory.recall",
    "nudge.wake",
    "browser.step",
    "voice.addressed",
)

#: The two points that have two lanes, so their authority is not simply "the
#: keystone consents" (:data:`LANE_POINTS`). Each point's module in
#: ``decisions/points/`` owns its questions and its mapping and does not know
#: which lane answered.
JUDGE_POINT = "nudge.wake"
ROUTE_POINT = "model.route"

#: The two lanes, owned by the provider registry (``decisions.provider``).
#: :data:`LANE_ENDPOINT` is the configured System One endpoint, hosted or an
#: attested local preset; :data:`LANE_SESSION_LLM` (``LANE_LLM``) is one tool-less
#: model call on the session's own provider. ``decisions.nudge_wake.provider`` also
#: accepts ``auto``, which resolves to one of the two. The endpoint lane's VALUE is
#: ``"jev"`` because it is persisted in config, the dashboard's judge rows and the
#: log; ``LANE_JEV`` is an alias of it.
LANE_ENDPOINT = _provider.LANE_ENDPOINT
LANE_SESSION_LLM = _provider.LANE_SESSION_LLM
LANE_LLM = LANE_SESSION_LLM
LANE_JEV = LANE_ENDPOINT


class _LanePoint(NamedTuple):
    """How one two-lane point reads its lane knob and authorizes each lane."""

    #: The ``decisions.<section>`` carrying the point's ``provider`` (and ``llm_model``
    #: where the section has one).
    section: str
    #: Whether the endpoint lane is armed only with the point's OWN scope on top of
    #: the endpoint consent: true for a point whose request carries a category the
    #: main switch was not reviewed for.
    endpoint_needs_scope: bool
    #: Whether the LLM lane needs the keystone switch ON as the owner's act, and
    #: runs only on the asking session's backend. False for the judge, whose lane
    #: can only omit a wake. True for ``model.route``: a routed turn can run on a
    #: dearer model and the lane knob is agent-writable, so the pin alone is no act;
    #: ``auto`` then never falls to the small model.
    llm_owner_gated: bool
    #: False for the wake judge: a refusal fires the full wake turn it exists to
    #: suppress. True for ``model.route``: a refusal keeps the inherited model.
    llm_memory_gate: bool
    #: The SEL source and usage label (``bg:<label>``) the LLM lane's calls carry.
    sel_source: str


#: Every point with a lane knob. The resolver, the model reader and the authority
#: walk all read this table; a point absent from it has exactly one lane (the
#: endpoint) and exactly one authority (the keystone).
LANE_POINTS: dict[str, _LanePoint] = {
    JUDGE_POINT: _LanePoint("nudge_wake", True, False, False, "wake_judge"),
    ROUTE_POINT: _LanePoint("model_route_judge", False, True, True, "model_route_judge"),
}

#: The LLM lane's budget floor and ceiling, in seconds, from the registry entry
#: that owns them (``provider.SESSION_LLM_TIMEOUT_WINDOW``). ``provider.timeout_ms``
#: is sized for a System One call (1 s default, ~100 ms in practice), too short for
#: a text model, so the configured value is CLAMPED into this window: a raised
#: ``timeout_ms`` is honoured up to a ceiling that keeps one tick from holding its
#: loop for a minute.
_LLM_TIMEOUT_MIN_SECS, _LLM_TIMEOUT_MAX_SECS = _provider.SESSION_LLM_TIMEOUT_WINDOW

#: The model id sent when the config leaves ``provider.model`` empty -- the same
#: fallback ``impl_systemone`` applies, so the id the scrub clears is the id sent.
_DEFAULT_MODEL = DECISION_PROVIDER_MODEL_DEFAULT

#: Bucket modulus and upper clamp, matching the config's declared 0..100 bounds.
_BUCKET_MOD = 100

#: Provider budget used when the config carries no usable ``timeout_ms``.
_DEFAULT_TIMEOUT_MS = 1000.0
_MIN_TIMEOUT_SECS = 0.001

#: How long the row write may hold the caller before the receipt gets a short grace
#: period to observe a definitive commit or refusal. The write is one ``O_APPEND`` of
#: a few hundred bytes, so the first bound exists only so a stalled filesystem cannot
#: make an observation cost the turn.
_LOG_BUDGET_SECS = 0.05

#: Extra time for an append that crossed the write budget to publish its commit signal
#: or finish with a refusal. If neither happens, the receipt remains unknown rather
#: than reporting a false refusal while the worker may still commit.
_LOG_COMMIT_GRACE_SECS = 0.10

#: A row's ``error`` is one of these -- an identifier an operator can act on, never
#: a provider message, which is unbounded and can quote the request back.
ERROR_TIMEOUT = "timeout"
ERROR_PROVIDER = "provider"
#: What starts the ``error`` of a decision an edition entry's provider refused
#: (``DecisionRefused``): ``refused:<reason word>``. Nothing was sent. Apart from
#: :data:`ERROR_PROVIDER`, so a refusal and a real failure can be counted apart.
ERROR_REFUSED_PREFIX = "refused:"
ERROR_INVALID_RESULT = "invalid-result"


def _snapshot() -> Any:
    """The live config snapshot, or ``None``.

    The ``config.live`` import is function-local because it pulls the whole loader
    in, and this package is imported lazily from a hot path precisely to avoid that.
    """
    from kiro_crew.config import live

    return live.snapshot()


def _authority_token() -> tuple[int, int, Any]:
    """One token for every input the live authority check reads.

    The consent revision covers the keystone, the config snapshot identity covers
    config, and the governance answer generation covers the fleet ceiling and profiles.
    A new authority input adds its token here.
    """
    from kiro_crew.platform.governance_profiles import governance_answer_generation

    return (_consent.revision(), governance_answer_generation(), _snapshot())


def _authority_unchanged(token: tuple[int, int, Any]) -> bool:
    """Whether the keystone, governance answer and config snapshot still match *token*."""
    from kiro_crew.platform.governance_profiles import governance_answer_generation

    return (
        token[0] % 2 == 0
        and _consent.revision() == token[0]
        and governance_answer_generation() == token[1]
        and _snapshot() is token[2]
    )


def _decisions_config(config: Any | None) -> Any | None:
    """The ``decisions`` section of *config*, or of the live snapshot.

    *config* is an injection seam for tests and for a caller that already holds a
    config; ``None`` means "read the snapshot".
    """
    cfg = config if config is not None else _snapshot()
    return None if cfg is None else getattr(cfg, "decisions", None)


def configured_endpoint(config: Any | None = None) -> str:
    """The endpoint a decision would be sent to under *config* (default when unset).

    The same fallback ``impl_systemone`` applies, spelled here so the consent check and
    the send cannot disagree about where "" points.
    """
    decisions = _decisions_config(config)
    provider = getattr(decisions, "provider", None)
    raw = _consent.normalize_endpoint(getattr(provider, "endpoint", ""))
    return raw or DECISION_PROVIDER_ENDPOINT_DEFAULT


def configured_provider_model(config: Any | None) -> str:
    """The configured ``provider.model`` as written, for telling a local preset apart."""
    provider = getattr(_decisions_config(config), "provider", None)
    return str(getattr(provider, "model", "") or "")


#: Endpoints already warned about, so a mismatch is said once, not once per message.
_unconsented_warned: set[str] = set()

#: Whether the governance denial has been said out loud yet, so a pinned-off fleet
#: gets one line rather than one per message.
_capability_denied_warned = False


def _capability_denied(
    session_key: str | None, *, local: bool = False, provider: str | None = None
) -> bool:
    """Whether the governance ceiling withdraws the seam. Filesystem IO.

    *local* adds ``capabilities.decisions_local`` to ``capabilities.decisions``:
    true when the configured provider is a local preset, so a fleet that permits
    the hosted endpoint can still withdraw a model on this machine. A hosted deny covers it.

    *provider* is the configured decision model's allow-list id
    (``capability.provider_id``), asked as ``providers:<id>`` with the rows, so a
    model the list refuses sends nothing even though consent stands for it. A
    hand-written endpoint has none, and only the rows are asked for it. The
    recorded consent is left in place: it starts counting again if a later policy
    allows the model, and never covers a model it was not given for.

    *session_key* is the turn's own identity (runtime state, not caller input like the
    ``X-Session-Key`` header), so a profile bound to THIS surface is consulted. With no
    session the probe's own default surface applies.

    Imported here, not at module scope: the probe pulls in
    ``platform.governance_profiles``, which only an install past consent should pay for.
    """
    global _capability_denied_warned
    from kiro_crew.decisions import audit_batch
    from kiro_crew.decisions.capability import DASHBOARD_SURFACE_KEY, is_decisions_denied

    # The send path: an all-permitted check is one SEL row (``audit_batch``).
    with audit_batch.coalescing():
        denied = is_decisions_denied(
            session_key or DASHBOARD_SURFACE_KEY, local=local, provider=provider
        )
    if not denied:
        return False
    if not _capability_denied_warned:
        _capability_denied_warned = True
        logger.warning(
            "decisions: the seam is withdrawn by governance (%s); nothing is sent "
            "even though consent is on",
            (
                "capabilities.decisions, capabilities.decisions_local or its providers list"
                if local
                else "capabilities.decisions or its providers list"
            ),
        )
    return True


def _targets_denied(
    config: Any | None,
    session_key: str | None,
    point: str,
    model: str,
    lane: str,
    *,
    audit: bool = True,
) -> bool:
    """Whether the ceiling's ``points`` / ``models`` / ``endpoints`` lists refuse this
    request. Filesystem IO; never raises (an error denies).

    The ``models`` and ``endpoints`` lists bind the decision PROVIDER, which only
    the Jev lane uses. The judge's LLM lane sends to the session's own model
    provider through the session runner, which picks the served model itself, so
    it is asked about its point only.
    """
    from kiro_crew.decisions.capability import DASHBOARD_SURFACE_KEY, targets_denied

    try:
        jev = lane == LANE_JEV
        endpoint = configured_endpoint(config) if jev else None
        if endpoint is not None:
            from kiro_crew import decision_models
            from kiro_crew.decisions.impl_sagemaker import is_sagemaker_endpoint, policy_endpoint

            # The ceiling is asked about the host the request reaches, not the
            # endpoint name; an address that names no host raises and denies below.
            if decision_models.is_entry_endpoint(endpoint):
                endpoint = decision_models.policy_endpoint(endpoint)
            elif is_sagemaker_endpoint(endpoint):
                endpoint = policy_endpoint(endpoint)
        from kiro_crew.decisions import audit_batch

        # The send path: an all-permitted check is one SEL row (``audit_batch``).
        with audit_batch.coalescing():
            return targets_denied(
                session_key or DASHBOARD_SURFACE_KEY,
                point=point,
                model=model if jev else None,
                endpoint=endpoint,
                **({} if audit else {"audit": False}),
            )
    except Exception as exc:
        logger.debug("decisions: %s target check failed (%s)", point, type(exc).__name__)
        return True


def point_refused(point: str, *, lane: str, config: Any | None = None) -> bool:
    """Whether the administrator's lists refuse every request of *point*, for a display read.

    :func:`_targets_denied`'s own answer for the dashboard surface, without an audit row:
    the card asks it so no line says that a point sends what :func:`decide` then refuses.
    With no model chosen there is no model or host to ask about, only the point.
    Filesystem IO; never raises (an error reads as refused, as on the send path).
    """
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    config = config if config is not None else _snapshot()
    if lane == LANE_ENDPOINT and configured_endpoint(config) == ENDPOINT_NONE:
        lane = LANE_LLM
    model = lane_model(config, lane=lane, point=point)
    return _targets_denied(config, None, point, model, lane, audit=False)


def preset_answers(config: Any | None = None) -> bool:
    """Whether the configured model can answer now: ``False`` only for a local preset whose
    server the runtime does not attest yet, which :func:`_consented_for` sends nothing to."""
    from kiro_crew.decisions.capability import is_local_preset, names_local_preset

    config = config if config is not None else _snapshot()
    endpoint, model = configured_endpoint(config), configured_provider_model(config)
    return is_local_preset(endpoint, model) or not names_local_preset(endpoint, model)


def owner_switch_on(config: Any | None, state: dict) -> bool:
    """The Decisions switch as the owner sees it, on and a decision model chosen."""
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    return _consent.is_enabled(state) and configured_endpoint(config) != ENDPOINT_NONE


def _keystone_holds(
    config: Any | None,
    state: dict,
    point: str | None = None,
    scopes: Sequence[str] = (),
) -> tuple[bool, bool]:
    """Return ``(holds, local)`` before the governance probe in ``_consented_for``.

    Reads memory only and writes no audit row.
    """
    endpoint = configured_endpoint(config)
    model = configured_provider_model(config)
    from kiro_crew import decision_models
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    if (
        endpoint == ENDPOINT_NONE
        or decision_models.blocks(endpoint)
        or not _consent.permits(endpoint, state)
    ):
        return False, False
    if not _scope_consented(point, state) or not _request_scopes_consented(scopes, state):
        return False, False
    from kiro_crew.decisions.capability import is_local_preset, names_local_preset

    local = is_local_preset(endpoint, model)
    # A preset's address is sent to only while the runtime attests the server on
    # it. Until then, whatever listens there is not known to be ours.
    return local or not names_local_preset(endpoint, model), local


def _consented_for(
    config: Any | None,
    session_key: str | None = None,
    point: str | None = None,
    scopes: Sequence[str] = (),
) -> bool:
    """Read the keystone and hold it against the configured endpoint. Filesystem IO.

    A mismatch -- consent recorded for one address, config now naming another --
    is a refusal, and it is said out loud once per address: this is the state a
    redirected ``provider.endpoint`` produces, and an operator must be able to tell
    it apart from "off".

    Every ``decide`` and ``is_enabled`` path funnels its one keystone read through
    here, so this is where the GOVERNANCE ceiling (``capabilities.decisions``) makes
    a consented keystone inert. It is checked AFTER the keystone on purpose: an
    install without consent must cost nothing, and the governed probe writes an
    audited SEL row on every evaluation.

    *point* lets a scoped point (:data:`POINTS_NEEDING_COMPACTION` and the like) be
    refused on a keystone that consents to sending but not to THAT category. It is
    checked here, not in the IO-free :func:`_sampled`, to reuse this keystone read.
    ``None`` asks for no scope.

    *scopes* names further keystone scopes one request needs (:data:`REQUEST_SCOPES`),
    held against the same read so scope and endpoint come from one snapshot.
    """
    endpoint = configured_endpoint(config)
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    # "No decision model" chosen: nothing to send to, whatever the keystone says --
    # so the keystone is not even read.
    if endpoint == ENDPOINT_NONE:
        return False
    from kiro_crew import decision_models

    # An edition entry's address that names no registered entry, or an entry whose
    # last check in this process said it is not available: nothing is sent, and the
    # keystone is not read. A memory read; the entry's check is never run here.
    if decision_models.blocks(endpoint):
        return False
    state = _consent.load_state()
    if _consent.permits(endpoint, state):
        holds, local = _keystone_holds(config, state, point, scopes)
        if not holds:
            return False
        from kiro_crew.decisions.capability import provider_id

        model = configured_provider_model(config)
        # The configured model's own allow-list entry is asked with the rows, so a
        # model the ceiling's ``providers`` list refuses is inert on every path that
        # funnels through here, whichever writer named it in config.json.
        return not _capability_denied(
            session_key, local=local, provider=provider_id(endpoint, model)
        )
    if _consent.is_enabled(state) and endpoint not in _unconsented_warned:
        _unconsented_warned.add(endpoint)
        logger.warning(
            "decisions: consent was given for a different provider endpoint; "
            "nothing is sent until the owner consents again in Settings"
        )
    return False


#: (point, exception class) pairs whose provider failure was already logged at
#: WARNING, so the cause shows on the shipped WARNING level once per pair rather
#: than once per decision. Bounded: points are a fixed set and so, in practice,
#: are the classes a provider raises.
_provider_error_warned: set[tuple[str, str]] = set()


def in_bucket(session_key: str | None, bucket: object) -> bool:
    """Whether *session_key* falls inside a *bucket*-percent sample.

    The digest is the SAME one the log's ``session`` field carries, so a row is
    enough to re-derive why it was sampled without keeping the key.

    ``0`` admits nothing and ``100`` admits everything, both as closed forms. An
    out-of-range or unreadable value is clamped rather than rejected: consent
    is the switch, and a typo'd bucket must not become a second, undocumented way
    to disable the seam.
    """
    try:
        wanted = int(bucket)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        wanted = _BUCKET_MOD
    wanted = max(0, min(_BUCKET_MOD, wanted))
    digest = sha256((session_key or "").encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % _BUCKET_MOD < wanted


def timeout_secs(config: Any | None = None, *, lane: str = LANE_ENDPOINT) -> float:
    """The budget one ``decide`` call is bounded by, in seconds. Never raises.

    Public so a caller that schedules ``decide`` as a task uses the SAME number for
    its outer wait. Always finite and positive, so a bad ``timeout_ms`` cannot become
    a value ``wait_for`` rejects or a deadline that never expires.

    A *lane* whose registry entry carries a ``timeout_window`` is clamped into it
    (the LLM lane, ``_LLM_TIMEOUT_MIN_SECS.._LLM_TIMEOUT_MAX_SECS``): one model call
    cannot finish inside a budget sized for a ~100 ms System One call.
    """
    try:
        provider = getattr(_decisions_config(config), "provider", None)
        ms = float(getattr(provider, "timeout_ms", _DEFAULT_TIMEOUT_MS))
    except Exception:
        ms = _DEFAULT_TIMEOUT_MS
    if not math.isfinite(ms):
        ms = _DEFAULT_TIMEOUT_MS
    secs = max(_MIN_TIMEOUT_SECS, ms / 1000.0)
    window = _provider.timeout_window(lane)
    if window is not None:
        low, high = window
        return min(high, max(low, secs))
    return secs


def _lane_config(config: Any | None, point: str) -> Any | None:
    """The section carrying *point*'s lane knob (:data:`LANE_POINTS`), or ``None``.

    Read through ``getattr`` so a config object that predates the section -- an
    older snapshot, a test double, a hand-trimmed file -- reads as absent instead
    of raising. Absent resolves to every default.
    """
    entry = LANE_POINTS.get(point)
    if entry is None:
        return None
    return getattr(_decisions_config(config), entry.section, None)


def point_lane(point: str, config: Any | None = None, *, endpoint_consented: bool) -> str:
    """Which lane *point* would use: :data:`LANE_ENDPOINT` or :data:`LANE_LLM`.

    The point's own ``provider`` decides. A pinned ``jev`` (the endpoint lane's
    stored value) or ``llm`` is honoured even when it cannot be authorized, and the
    caller then refuses: answering from a model other than the one the owner named
    would be worse than doing nothing.

    ``auto`` (the default) is the endpoint when *endpoint_consented* -- the arming
    the caller resolved: consent for the configured endpoint plus, where the point
    needs it, its own scope. Otherwise the judge falls to the small model, and an
    owner-gated point (``model.route``) stays on the endpoint lane, which refuses.

    A point outside :data:`LANE_POINTS` is always the endpoint lane. Never raises:
    an unreadable section resolves the same way an absent one does.
    """
    entry = LANE_POINTS.get(point)
    if entry is None:
        return LANE_ENDPOINT
    try:
        provider = str(getattr(_lane_config(config, point), "provider", "") or "").strip().lower()
    except Exception:
        provider = ""
    if provider == LANE_ENDPOINT:
        return LANE_ENDPOINT
    if provider == LANE_LLM:
        return LANE_LLM
    return LANE_ENDPOINT if endpoint_consented or entry.llm_owner_gated else LANE_LLM


def judge_lane(config: Any | None = None, *, endpoint_consented: bool) -> str:
    """:func:`point_lane` for :data:`JUDGE_POINT`."""
    return point_lane(JUDGE_POINT, config, endpoint_consented=endpoint_consented)


def lane_model(config: Any | None = None, *, lane: str, point: str = JUDGE_POINT) -> str:
    """The model id *lane* would name, for the scrub to bound before anything is sent.

    Both lanes put an agent-writable id somewhere it must not reach unbounded (the
    wire, or the session layer's model selection), so both go through the
    ``ERROR_SCRUBBED_MODEL`` refusal in :func:`scrub_reason`.

    :data:`LANE_ENDPOINT` gives ``provider.model`` with the shipped fallback.
    :data:`LANE_LLM` resolves an empty or absent ``llm_model`` in *point*'s own section
    to ``impl_llm.JUDGE_MODEL_DEFAULT`` ("inherit": the runner passes no model), the
    same word the picker shows.
    """
    if lane == LANE_LLM:
        from kiro_crew.decisions.impl_llm import JUDGE_MODEL_DEFAULT

        try:
            configured = str(getattr(_lane_config(config, point), "llm_model", "") or "").strip()
        except Exception:
            configured = ""
        return configured or JUDGE_MODEL_DEFAULT
    provider = getattr(_decisions_config(config), "provider", None)
    from kiro_crew import decision_models

    # An edition's registered entry answers with its own model, whatever
    # ``provider.model`` says: the provider route writes the entry's model, but
    # config.json has other writers, and the id named here is the one the ceiling's
    # ``models`` list is asked about and the one the entry's provider is built with.
    entry = decision_models.for_endpoint(getattr(provider, "endpoint", ""))
    if entry is not None:
        return str(entry.model)
    return str(getattr(provider, "model", "") or _DEFAULT_MODEL)


def _oracle(
    lane: str,
    provider: Any,
    model: str = "",
    point: str = JUDGE_POINT,
    backend: str | None = None,
    work_dir: str | None = None,
    *,
    spec: Any = None,
    confirm_authority: Callable[[], Awaitable[None]] | None = None,
    prompt_gate: Callable[[], None] | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
) -> _provider.DecisionProvider:
    """A fresh provider for one decision on *lane*, chosen by the registry.

    ``decisions.provider.select`` picks the registered spec; its factory imports the
    implementation at call time so neither ``httpx`` nor the session layer lands on
    the hot paths' import graph.

    *model* is the id :func:`lane_model` resolved (the one the scrub bounded and the
    log records); the LLM lane asks for exactly it, billed under *point*'s label.
    For an owner-gated point the LLM lane carries *backend*, the asking session's,
    and refuses when it is unreadable (``None``). It also carries *work_dir* so a
    project layer that can move the model provider is refused before acquisition.
    Its *confirm_authority* runs after session acquisition and before dispatch.
    Its *prompt_gate* runs at the prompt write. *spec* is a spec
    :func:`_select_spec` already chose for this decision,
    so one decision selects once; without it the spec is selected here.
    """
    if spec is None:
        spec = _select_spec(lane, provider)
    entry = LANE_POINTS.get(point)
    if lane != LANE_LLM or entry is None:
        return spec.build(provider, model)
    from kiro_crew.decisions.impl_llm import (
        REFUSED_BACKEND_UNKNOWN,
        JudgeSource,
        LlmBackendMismatch,
    )

    if entry.llm_owner_gated and backend is None:
        raise LlmBackendMismatch(REFUSED_BACKEND_UNKNOWN)
    source = JudgeSource(
        entry.sel_source,
        f"decisions.{entry.section}.llm_model",
        backend=backend if entry.llm_owner_gated else None,
        work_dir=work_dir if entry.llm_owner_gated else None,
        confirm_authority=confirm_authority if entry.llm_owner_gated else None,
        prompt_gate=prompt_gate if entry.llm_owner_gated else None,
        start_priority=start_priority,
        memory_gate=entry.llm_memory_gate,
    )
    return spec.build(provider, model, source)


def _select_spec(lane: str, provider: Any) -> Any:
    """The registered spec that answers *lane* for *provider*. May raise."""
    endpoint = _consent.normalize_endpoint(getattr(provider, "endpoint", ""))
    return _provider.select(
        lane, endpoint=endpoint, model=str(getattr(provider, "model", "") or "")
    )


def _metric_provider_kind(spec: Any) -> str:
    """The usage metrics' ``provider_kind`` for *spec*. Never raises.

    *spec* is the spec that answers, so the kind counted is the kind that answers.
    ``None`` or unreadable reads as ``other``: a metric label must not change which
    decisions run.
    """
    try:
        from kiro_crew.metrics import decision_calls

        return decision_calls.provider_kind_for(spec) if spec is not None else "other"
    except Exception:
        return "other"


def _takes_call(lane: str, provider: Any) -> bool:
    """Whether the provider that answers declares :data:`provider.CAPABILITY_CALL`.

    Only such a provider gets the ``call=`` keyword (the decision point and the
    time left), so every other one keeps the call it has always had. Unreadable
    reads as no.
    """
    if lane != LANE_ENDPOINT:
        return False
    try:
        from kiro_crew import decision_models

        # Only an edition's registered entry can declare it, so the entry is looked
        # up directly: the registry is not asked to select a second time.
        entry = decision_models.for_endpoint(getattr(provider, "endpoint", ""))
        return (
            entry is not None and _provider.CAPABILITY_CALL in _provider.entry_spec(entry).supports
        )
    except Exception:
        return False


#: A refusal's reason word: a lowercase slug, so it is one countable token on the
#: row and can carry no decision text.
_REFUSAL_REASON_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")


def _refusal_error(exc: BaseException) -> str | None:
    """The row's ``error`` for a provider's :class:`DecisionRefused`, else ``None``.

    ``refused:<reason>`` for a reason that is a slug, ``refused:unspecified`` for
    any other, so the row carries one word the provider chose and no other text.
    The word written is the text the pattern matched, not the reason object: a
    ``str`` subclass can format as something else.
    """
    from kiro_crew.platform.interfaces import DecisionRefused

    if not isinstance(exc, DecisionRefused):
        return None
    reason = getattr(exc, "reason", None)
    matched = _REFUSAL_REASON_RE.fullmatch(reason) if isinstance(reason, str) else None
    if matched is not None:
        return ERROR_REFUSED_PREFIX + matched.group(0)
    return f"{ERROR_REFUSED_PREFIX}unspecified"


def _lane_authority(
    point: str,
    config: Any | None,
    session_key: str | None,
    *,
    endpoint_consented: bool,
    scopes: Sequence[str] = (),
) -> tuple[str, bool]:
    """``(lane, authorized)`` for a point in :data:`LANE_POINTS`. Filesystem IO on this thread.

    The two lanes are authorized by different things, because they send to different
    places:

    * The endpoint lane sends conversation state to a third party, so it needs the
      keystone: consent for the endpoint (``endpoint_consented``, read by the caller
      off the event loop, fleet ceiling and request scopes included) AND, for a
      point whose request carries a category of its own (the judge's
      ``nudge_evidence``), that scope, read here fail-closed.
    * The LLM lane adds no destination: it sends to the provider the owner's
      sessions already send to. For the judge, which only chooses QUIET against
      firing and fails open, ``provider = llm`` plus a ``judge`` spec on the loop is
      the whole authorization (RFC ``rfc-wake-judge``). An owner-gated point
      (``model.route``) also needs :func:`owner_switch_on`, read as the owner's act
      rather than as consent to a destination, because its lane knob is
      agent-writable and a routed turn can run on a dearer model; the runner then
      sends only on the asking session's backend (:func:`_oracle`). Every request
      scope in *scopes* is held against the keystone on this lane too, because a
      scope names a category of content, not a destination.

    ``auto`` resolves against the endpoint ARMED, not merely consented
    (:func:`point_lane`). The FLEET ceiling (``capabilities.decisions``) binds both
    lanes, so the LLM lane pays the governed probe itself.

    Fail-closed on anything unreadable: ``(LANE_ENDPOINT, False)``.
    """
    try:
        entry = LANE_POINTS[point]
        endpoint_armed = endpoint_consented and (
            not entry.endpoint_needs_scope or _point_scope_granted(point, _consent.load_state())
        )
        lane = point_lane(point, config, endpoint_consented=endpoint_armed)
        if lane == LANE_ENDPOINT:
            return LANE_ENDPOINT, endpoint_armed
        if entry.llm_owner_gated or scopes:
            state = _consent.load_state()
            if entry.llm_owner_gated and not owner_switch_on(config, state):
                return LANE_LLM, False
            if not _request_scopes_consented(scopes, state):
                return LANE_LLM, False
        return LANE_LLM, not _capability_denied(session_key)
    except Exception as exc:
        logger.debug("decisions: %s lane authority unreadable (%s)", point, type(exc).__name__)
        return LANE_ENDPOINT, False


def _judge_authority(
    config: Any | None, session_key: str | None, *, endpoint_consented: bool
) -> tuple[str, bool]:
    """:func:`_lane_authority` for :data:`JUDGE_POINT`."""
    return _lane_authority(JUDGE_POINT, config, session_key, endpoint_consented=endpoint_consented)


def judge_evidence_scope_granted(
    *, session_key: str | None = None, config: Any | None = None
) -> bool:
    """Whether the owner granted :data:`JUDGE_POINT`'s OWN egress scope. Never raises.

    Narrower than :func:`is_enabled`, which the LLM lane satisfies on the provider key
    alone. A loop whose owner armed no brief lacks the ``judge`` spec half of that
    lane's authorization, so screening it asks whether this point's own egress scope
    was granted. Fail-closed: anything unreadable answers False.

    In an LTS build an endpoint the build refuses (hosted Jev, or one written by hand,
    :func:`capability.edition_refuses`) can never be armed, so the judge falls to the
    LLM lane, which sends to no decision endpoint. For that endpoint the consent
    recorded for it, its scope and the row decide, not the endpoint's eligibility.
    """
    try:
        cfg = config if config is not None else _snapshot()
        if cfg is None:
            return False
        from kiro_crew.decisions.capability import edition_refuses, provider_id

        endpoint = configured_endpoint(cfg)
        if edition_refuses(provider_id(endpoint, configured_provider_model(cfg))):
            state = _consent.load_state()
            if not _consent.permits(endpoint, state) or _capability_denied(session_key):
                return False
            return _point_scope_granted(JUDGE_POINT, state)
        if not _consented_for(cfg, session_key, JUDGE_POINT):
            return False
        return _point_scope_granted(JUDGE_POINT, _consent.load_state())
    except Exception as exc:
        logger.debug("decisions: judge scope unreadable (%s)", type(exc).__name__)
        return False


def history_budget_chars(config: Any | None = None) -> int:
    """Characters of prior conversation this decision may carry. Never raises.

    The SMALLER of what ``config.json`` asks for (a preference, agent-writable) and
    what the keystone recorded the owner reviewing (the authorization, sealed
    read-only in every sandbox). Raising the budget past the reviewed ceiling takes
    a new consent; an agent rewriting ``config.json`` cannot.

    0 whenever either side is unreadable, including a consent with no recorded
    ceiling: that owner reviewed a request with no prior turns.

    The keystone read is filesystem IO on the caller's thread.
    """
    asked = _budget("history_budget_chars", DECISION_HISTORY_BUDGET_DEFAULT, config)
    if asked <= 0:
        return 0
    try:
        ceiling = _consent.consented_history_budget()
    except Exception:
        logger.debug("decisions: history ceiling unreadable; sending no prior turns")
        return 0
    return min(asked, ceiling)


def model_route_map(config: Any | None = None) -> dict[str, str]:
    """``decisions.model_route`` as a ``{tier: model_id}`` mapping. Never raises.

    ``""`` is KEPT for a tier, because it is the shipped value and it means
    "inherit -- leave this turn's model alone", which the log and the strip report
    rather than treat as absence. Only a non-string is dropped.

    Returns ``{}`` for an absent or unreadable section. Every tier then reads as
    unpinned, which applies nothing -- the fail-closed direction for a value that
    decides what a turn costs.
    """
    try:
        raw = getattr(_decisions_config(config), "model_route", None)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        tier: model.strip()
        for tier, model in raw.items()
        if isinstance(tier, str) and isinstance(model, str)
    }


def model_route_derive(config: Any | None = None) -> bool:
    """``decisions.model_route_derive``: whether empty tiers are derived. Never raises.

    ``False`` for an absent, unreadable or non-bool value, so every failure keeps
    the shipped behaviour where an unpinned tier applies nothing.
    """
    try:
        raw = getattr(_decisions_config(config), "model_route_derive", False)
    except Exception:
        return False
    return raw is True


def _budget(name: str, default: int, config: Any | None = None) -> int:
    """One bounded integer knob off the decisions section, or *default*."""
    try:
        value = int(getattr(_decisions_config(config), name, default))
    except Exception:
        return default
    return max(0, value)


def _request_needs(
    questions: Sequence[Question], images: Mapping[str, ImageAsset] | None = None
) -> frozenset[str]:
    """What a request needs from its provider beyond the text question types:
    ``image`` when it carries an image, ``box`` when it asks a Box question."""
    needs: set[str] = set()
    if images:
        needs.add(_provider.CAPABILITY_IMAGE)
    if any(isinstance(q, Box) for q in questions):
        needs.add(_provider.KIND_BOX)
    return frozenset(needs)


def provider_supports(needs: frozenset[str], config: Any | None = None) -> bool:
    """Whether the endpoint lane's configured provider declares every one of *needs*.

    Pure: the registry selection reads the config snapshot and the preset catalog,
    no file and no network. Unreadable reads as unsupported, so an image is never
    sent to a provider nobody established can read one.
    """
    if not needs:
        return True
    try:
        provider = getattr(_decisions_config(config), "provider", None)
        spec = _provider.select(
            LANE_ENDPOINT,
            endpoint=_consent.normalize_endpoint(getattr(provider, "endpoint", "")),
            model=str(getattr(provider, "model", "") or ""),
        )
    except Exception:
        return False
    return needs <= spec.supports


def capabilities(config: Any | None = None) -> _provider.Capabilities | None:
    """What the endpoint lane's configured provider declares, or ``None``. Pure.

    A caller that adapts its pace or its inputs (the browser's ``reflex`` loop)
    reads this instead of a provider's name. Grants nothing: every request still
    goes through :func:`decide`, which re-checks support, consent and scopes.

    One spec serves every local preset, so a preset's measured median
    (``LocalModel.p50_secs``) replaces the spec's ``latency_ms`` when it is
    slower; it never lowers it.
    """
    try:
        from kiro_crew.decisions import local_models

        cfg = config if config is not None else _snapshot()
        provider = getattr(_decisions_config(cfg), "provider", None)
        endpoint = _consent.normalize_endpoint(getattr(provider, "endpoint", ""))
        model = str(getattr(provider, "model", "") or "")
        spec = _provider.select(LANE_ENDPOINT, endpoint=endpoint, model=model)
    except Exception:
        return None
    caps = spec.capabilities()
    preset = local_models.get(local_models.active_id(endpoint, model))
    if preset is None:
        return caps
    return replace(caps, latency_ms=max(caps.latency_ms, round(preset.p50_secs * 1000)))


async def warm(point: str, *, session_key: str | None = None) -> bool:
    """Open the provider's connection before a burst of decisions. Never raises.

    Only where :func:`decide` would send (the same consent, governance and bucket
    checks), and only to a provider whose client offers ``warm()``; it carries no
    state and no question. ``False`` when nothing was opened.
    """
    try:
        cfg = _snapshot()
        if cfg is None:
            return False
        consented = await off_loop(_consented_for, cfg, session_key, point)
        if point == JUDGE_POINT or not _sampled(point, session_key, cfg, consented=consented):
            return False
        provider = getattr(_decisions_config(cfg), "provider", None)
        model = lane_model(cfg, lane=LANE_ENDPOINT)
        # The fleet's lists bind the HEAD too: a warm-up is a request to the endpoint.
        if await off_loop(_targets_denied, cfg, session_key, point, model, LANE_ENDPOINT):
            return False
        oracle = _oracle(LANE_ENDPOINT, provider, model)
        opener = getattr(oracle, "warm", None)
        if opener is None:
            return False
        await asyncio.wait_for(opener(), timeout=timeout_secs(cfg) + 1.0)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("decisions: warm(%s) failed (%s)", point, type(exc).__name__)
        return False


def request_scope_granted(scope: str) -> bool:
    """Whether the keystone records *scope* (:data:`REQUEST_SCOPES`). Filesystem IO.

    Only the scope: consent itself, the endpoint and governance are
    :func:`is_enabled`'s question. Unknown or unreadable reads False.
    """
    try:
        return _request_scopes_consented((scope,), _consent.load_state())
    except Exception:
        return False


def _sampled(point: str, session_key: str | None, config: Any | None, *, consented: bool) -> bool:
    """Refusals 1-3, shared by :func:`is_enabled` and :func:`decide` so the two
    cannot drift. No ``await``, no IO, no import of an implementation: the one
    read with IO -- the keystone -- is done by the caller and passed in as
    *consented*, so each caller can do it off the event loop in its own way."""
    if consented is not True:
        return False
    decisions = _decisions_config(config)
    if decisions is None:
        return False
    if point not in DECISION_POINT_NAMES:
        # WARNING, not debug: the caller is code in this repo, so an unknown name
        # is a typo in a point file rather than an operator's config.
        logger.warning("decisions: unknown point %r (known: %s)", point, DECISION_POINT_NAMES)
        return False
    return in_bucket(session_key, getattr(decisions, "bucket", _BUCKET_MOD))


def is_enabled(point: str, *, session_key: str | None = None, config: Any | None = None) -> bool:
    """Whether *point* would get past refusals 1-3 right now. Never raises.

    For a hook whose STATE is expensive to build -- walking the skill tree, reading
    frontmatter -- which would otherwise do that work on the default configuration
    and hand it to a ``decide`` that refuses on its first line. It is not a second
    gate and grants nothing: ``decide`` re-runs every refusal, so skipping it is
    merely wasteful and racing a config change costs one row.
    """
    try:
        # ONE snapshot for the whole check, so the endpoint the keystone is held
        # against and the bucket read below cannot come from two different
        # config generations. Synchronous keystone read: this runs on the
        # caller's thread, which in production is an executor worker (see
        # points/skills_select.py), never the event loop.
        cfg = config if config is not None else _snapshot()
        if cfg is None:
            return False
        consented = _consented_for(cfg, session_key, point)
        # A two-lane point's authority is not simply the keystone. Resolved here as
        # well as in ``decide`` so a hook that skips expensive state building on a
        # False reads the same answer the call would give.
        authorized = (
            _lane_authority(point, cfg, session_key, endpoint_consented=consented)[1]
            if point in LANE_POINTS
            else consented
        )
        return _sampled(point, session_key, cfg, consented=authorized)
    except Exception as exc:
        logger.debug("decisions: is_enabled(%s) failed (%s)", point, type(exc).__name__)
        return False


async def decide(
    point: str,
    state: dict | str,
    questions: list[Question],
    *,
    session_key: str | None = None,
    config: Any | None = None,
    extra: dict[str, Any] | None = None,
    receipt: dict[str, Any] | None = None,
    scopes: Sequence[str] = (),
    images: Mapping[str, ImageAsset] | None = None,
    max_wait_s: float | None = None,
    unclipped: str = "",
    backend: str | None = None,
    work_dir: str | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
) -> Answers | None:
    """Ask *questions* about *state* at *point*, or return ``None``.

    ``None`` is the ONLY failure signal and it is never exceptional: every refusal,
    every provider error, every timeout and an unreadable config all return it. A
    caller therefore needs no try/except and no enable check of its own --
    ``answers = await decide(...)`` then ``if answers is None: <existing
    behaviour>`` is the complete integration.

    ``asyncio.CancelledError`` is the one exception that propagates: cancellation
    is the caller going away, not a decision failure, and swallowing it would break
    structured concurrency.

    *config* injects a config instead of reading the live snapshot; production
    callers leave it unset.

    *extra* is written onto whichever row this call produces (a split menu's round,
    a shared turn id) and is never sent, so ``scan_texts`` skips it; a key naming a
    core row field is dropped by the log. A refusal that writes no row (no consent,
    unknown point, unsampled) writes no extra either.

    *receipt* reports whether this attempted decision is on record: ``row_written``
    starts ``False``, and once an append starts it resolves to true on commitment or
    false on a definitive refusal, even if the retention sweep outlives the write
    budget. If neither arrives within the bounded grace it stays ``None`` and the
    gate logs one warning naming the point, the row and the time waited. Without a
    receipt the call returns when the write budget expires and pays no grace.

    *scopes* names keystone scopes THIS request needs beyond its point's own
    (:data:`REQUEST_SCOPES`). They are checked against the same keystone read that
    authorizes the endpoint, so a consent change between a caller's own check and
    the send cannot let the request through under the wider category; a missing,
    unknown or unreadable scope refuses with no row.

    *images* are pictures the state names by asset id. They are sent only when
    *scopes* names one of :data:`IMAGE_SCOPES` -- an image cannot be scrubbed, so it
    needs a grant of its own -- and only to a provider whose registry entry
    declares ``image`` (and ``box`` for a Box question). A request that needs
    either from a provider that does not declare it, or a Box question with no
    image, refuses with no row and no IO.

    *max_wait_s* narrows the provider budget for this one call; it never widens it.

    *unclipped* is the text a point clipped to build *state*, usually the new
    message. It is scanned by :func:`scrub_reason` and never sent, so a credential
    the clip halved still refuses the request.

    *backend* is the asking session's backend (``""`` is kiro-cli, ``None``
    unreadable), which an owner-gated point's LLM lane must run on. *work_dir* is
    that session's working folder; a provider-setting project layer there refuses.
    Other points leave both unset. *start_priority* carries the caller's evidence
    for whether a person waits on the LLM lane's shared-runtime session start.

    For an owner-gated point (:data:`LANE_POINTS`) every row carries ``lane``, and
    the receipt carries it too once the config is read.
    """
    if receipt is not None:
        receipt["row_written"] = False
    needs = _request_needs(questions, images)
    if _provider.KIND_BOX in needs and not images:
        return None
    if images and not (
        IMAGE_SCOPES.intersection(scopes)
        and all(isinstance(asset, ImageAsset) for asset in images.values())
    ):
        logger.debug("decisions: %s images refused: no image scope named", point)
        return None

    # Guarded because *config* may be an arbitrary object whose attribute reads
    # raise, and this seam must never alter the turn it sits in.
    try:
        # ONE snapshot, resolved before the first await and used for every read
        # below: the endpoint consent is checked against, the bucket, the budget
        # and the provider the request is sent to. Reading the live snapshot
        # twice would let a config swap during the keystone await pass consent on
        # the old endpoint and then send to the new one.
        cfg = config if config is not None else _snapshot()
        if cfg is None:
            # An unprimed watcher fails CLOSED here rather than letting a later
            # helper re-read a snapshot that may have appeared in the meantime.
            return None
        if not provider_supports(needs, cfg):
            return None
        # The keystone is a file read, so it leaves the event loop; everything
        # else `_sampled` checks is attribute reads on the snapshot.
        consented = await off_loop(_consented_for, cfg, session_key, point, scopes)
        # Which provider answers, and on whose authority. Every point outside
        # ``LANE_POINTS`` has exactly one lane and exactly one authority -- the
        # keystone -- so this is inert for all of them. ``_lane_authority`` is where
        # the two-lane reasoning lives. Off the loop for the same reason the
        # keystone read is: it reads the keystone and may run the governed
        # capability probe, both from disk.
        lane, authorized = LANE_ENDPOINT, consented
        if point in LANE_POINTS:
            lane, authorized = await off_loop(
                _lane_authority,
                point,
                cfg,
                session_key,
                endpoint_consented=consented,
                scopes=scopes,
            )
            # Every row an owner-gated point writes says which lane it was on, so a
            # timeout on the small model is not read as an endpoint timeout. The
            # gate's word wins over a caller's stale one.
            if LANE_POINTS[point].llm_owner_gated:
                extra = {**(extra or {}), "lane": lane}
                if receipt is not None:
                    receipt["lane"] = lane
        if not _sampled(point, session_key, cfg, consented=authorized):
            return None
        budget = timeout_secs(cfg, lane=lane)
        if max_wait_s is not None and math.isfinite(max_wait_s) and max_wait_s > 0:
            budget = min(budget, max_wait_s)
        provider = getattr(_decisions_config(cfg), "provider", None)
    except Exception as exc:
        logger.debug("decisions: %s config read failed (%s)", point, type(exc).__name__)
        return None

    # The usage metrics' label for the provider that answers, resolved once so the
    # call counter, the latency sample and the burst window agree on it.
    # The same spec builds the provider below, so one decision selects once. A
    # select that fails here is left to the provider build, which raises inside
    # its guard and lands on ERROR_PROVIDER as before.
    try:
        answering_spec: Any = _select_spec(lane, provider)
    except Exception:
        answering_spec = None
    provider_kind = _metric_provider_kind(answering_spec)

    async def _write(
        *,
        latency_ms: int,
        answers: Answers | None,
        error: str | None,
        meta: dict[str, Any] | None = None,
        provider_ms: int | None = None,
    ) -> None:
        # Counted for every row this call writes, before the row is built, so a
        # row that fails to build or append is still an attempted decision. Never
        # raises (``metrics/decision_calls.py``). The latency sample is the
        # answering attempt alone (*provider_ms*), not the whole decision, so a
        # failed first attempt of the LLM lane's retry is not in it.
        _record_call_metric(
            point, lane, provider_kind, error, latency_ms if provider_ms is None else provider_ms
        )
        # Guarded here as well as inside ``log.append``: ``append`` protects the
        # WRITE, this protects BUILDING the row, which renders values an
        # implementation supplied. The class only, never a message, for the same
        # reason.
        row_written: bool | None = False
        try:
            # Provider-stamped metadata (model, usage, request id) is merged
            # UNDER the caller's extra, so a point's own field always wins a name
            # collision and the metadata only ever adds fields. Both are bounded
            # again by the log's own ``extra`` handling.
            row_extra = extra
            if meta:
                row_extra = {**meta, **(extra or {})}
            row = _log.build_row(
                point=point,
                session_key=session_key,
                latency_ms=latency_ms,
                answers=answers,
                scrubbed=error in SCRUB_ERRORS,
                error=error,
                extra=row_extra,
            )
            # A caller that asked for no receipt observes nothing about commitment, so
            # it gets the bare call this seam has always made: no event to set, no
            # keyword to accept, and no grace to pay. The receipt path is the only one
            # that needs a commit signal, so it is the only one that creates it.
            commit_event = threading.Event() if receipt is not None else None
            row_written = None
            append_started = time.monotonic()
            append_task = asyncio.create_task(
                off_loop(_log.append, row)
                if commit_event is None
                else off_loop(_log.append, row, commit_event=commit_event)
            )
            try:
                row_written = await asyncio.wait_for(asyncio.shield(append_task), _LOG_BUDGET_SECS)
            except asyncio.TimeoutError:
                if commit_event is None:
                    # Nothing reads a receipt here, so the write budget is the end of
                    # what this call waits for.
                    return
                commit_wait = asyncio.create_task(
                    off_loop(commit_event.wait, _LOG_COMMIT_GRACE_SECS)
                )
                # Bounded on the loop: the waiter can queue behind other decision
                # work on the pool, and the grace must not start only when it runs.
                await asyncio.wait(
                    (append_task, commit_wait),
                    timeout=_LOG_COMMIT_GRACE_SECS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if commit_event.is_set():
                    row_written = True
                elif append_task.done():
                    row_written = append_task.result() is True
                else:
                    # Neither outcome arrived, so the receipt stays unknown and a
                    # caller that scores only a confirmed row (the wake judge's join
                    # key) loses this one. The worker may still commit it, so the
                    # receipt is not turned into a refusal: the loss is logged.
                    logger.warning(
                        "decisions: %s row %s commit unconfirmed after %.3fs; receipt left unknown",
                        point,
                        row.get("verdict_id") or row.get("ts"),
                        time.monotonic() - append_started,
                    )
                if not commit_wait.done():
                    commit_wait.cancel()
        except Exception as exc:
            row_written = False
            logger.warning("decisions: could not record %s row (%s)", point, type(exc).__name__)
        finally:
            if receipt is not None:
                receipt["row_written"] = row_written

    # The model id the SELECTED lane will name, so the scanned id IS the sent id.
    # For every lane but the judge's LLM one this is ``provider.model`` with the
    # same fallback the System One client applies, unchanged.
    model = lane_model(cfg, lane=lane, point=point)
    # Before the scrub, so what is scanned is what is sent.
    state, questions = _encodable(state, questions)
    # The scrub runs first: the list check below writes the model id to the SEL,
    # so an id the scrub refuses (a pasted credential) never reaches that row.
    state, questions, unclipped, refusal = _readable(state, questions, unclipped)
    refusal = refusal or scrub_reason(state, questions, model=model, unclipped=unclipped)
    if refusal is not None:
        await _write(latency_ms=0, answers=None, error=refusal)
        return None
    # The fleet's lists: which points, models and endpoints the seam may use. Like
    # the capability row in ``_consented_for``, a refusal here writes no decision
    # row (its audit is the SEL ``governance_decision`` row) and costs nothing on
    # an unconsented install, which never reaches this line.
    if await off_loop(_targets_denied, cfg, session_key, point, model, lane):
        return None

    started = time.monotonic()
    abandoned = False
    authorized_token: tuple[int, int, Any] | None = None
    # When the latest provider attempt started, for the latency sample.
    attempt_started = started
    # The answering attempt's own round trip, set when its ``ask`` returns.
    answered_ms: int | None = None
    oracle: Any = None
    dispatch_scopes = tuple(scopes)

    async def _confirm_authority() -> None:
        """Check and record one token covering the keystone, config and governance.

        Re-runs every config-derived refusal decide made before the send (sampling,
        lane authority, targets) plus the history ceiling; request-shaped ones
        cannot change.
        """
        token = _authority_token()
        from kiro_crew.decisions.impl_llm import REFUSED_AUTHORITY_WITHDRAWN
        from kiro_crew.platform.interfaces import DecisionRefused

        live = token[2]
        if live is None:
            raise DecisionRefused(REFUSED_AUTHORITY_WITHDRAWN)
        confirmed_lane, authorized = await off_loop(
            _lane_authority,
            point,
            live,
            session_key,
            endpoint_consented=consented,
            scopes=dispatch_scopes,
        )
        authority_lost = confirmed_lane != LANE_LLM or not _sampled(
            point, session_key, live, consented=authorized
        )
        history_chars = int((extra or {}).get("history_chars") or 0)
        if (
            authority_lost
            or await off_loop(_targets_denied, live, session_key, point, model, lane)
            or history_chars > await off_loop(history_budget_chars, live)
        ):
            raise DecisionRefused(REFUSED_AUTHORITY_WITHDRAWN)
        nonlocal authorized_token
        authorized_token = token

    def _prompt_gate() -> None:
        """Refuse abandonment or any authority change before the prompt write."""
        if (
            not abandoned
            and authorized_token is not None
            and _authority_unchanged(authorized_token)
        ):
            return
        from kiro_crew.decisions.impl_llm import REFUSED_AUTHORITY_WITHDRAWN
        from kiro_crew.platform.interfaces import DecisionRefused

        raise DecisionRefused(REFUSED_AUTHORITY_WITHDRAWN)

    lane_entry = LANE_POINTS.get(point)
    owner_gated_llm = lane == LANE_LLM and lane_entry is not None and lane_entry.llm_owner_gated
    confirm_authority = _confirm_authority if owner_gated_llm else None
    prompt_gate = _prompt_gate if owner_gated_llm else None
    # The LLM lane is a model call that fails fast (~3 s) and often enough to cost a
    # full turn each time, so it gets ONE retry inside the same budget. A second
    # failure still lands on ERROR_PROVIDER, and the caller fires as before.
    attempts = 2 if lane == LANE_LLM else 1

    async def _ask() -> Answers:
        nonlocal oracle, attempt_started, answered_ms
        for attempt in range(1, attempts + 1):
            try:
                # Constructed inside the guard so a lane import or constructor failure
                # is the same never-raise ERROR_PROVIDER as a call failure, not an
                # exception out of ``decide``. Bound to a name so its response
                # metadata can be read after a successful call.
                oracle = _oracle(
                    lane,
                    provider,
                    model,
                    point,
                    backend,
                    work_dir,
                    spec=answering_spec,
                    confirm_authority=confirm_authority,
                    prompt_gate=prompt_gate,
                    start_priority=start_priority,
                )
                ask_kwargs: dict[str, Any] = {}
                # Assets only to a provider that declared images (checked above), so
                # every other provider keeps the two-argument call.
                if images:
                    ask_kwargs["assets"] = images
                # An edition entry's provider is told which decision it answers and
                # how long it has, so it can refuse or pause one kind of decision
                # and stay inside a caller's shorter wait. Text only, by its spec.
                elif _takes_call(lane, provider):
                    from kiro_crew.platform.interfaces import DecisionCall

                    left = max(0.0, budget - (time.monotonic() - started))
                    ask_kwargs["call"] = DecisionCall(point=point, time_left_s=left)
                # The burst second is read after the call is prepared, so the
                # attempt falls in the second it is dispatched in. One burst count
                # per provider attempt, in start order (the LLM lane's retry is a
                # second attempt); a provider's own local stop after this line (a
                # one-word refusal, a missing key) still counts, and
                # ``decisions.calls`` says how each decision ended.
                _note_call_started(provider_kind, now=time.monotonic())
                # The latency sample starts after the burst count, at ``ask``.
                attempt_started = time.monotonic()
                result = await oracle.ask(state, questions, **ask_kwargs)
                # Timed here, the moment this attempt's ``ask`` returned, so the
                # latency sample is the provider round trip alone: no earlier failed
                # attempt, no gate validation, no wait for this task to resume.
                answered_ms = _elapsed_ms(attempt_started)
                return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A refusal sent nothing and would refuse again.
                if attempt >= attempts or _refusal_error(exc) is not None:
                    raise
                logger.info(
                    "decisions: %s provider call failed (%s); retrying once",
                    point,
                    type(exc).__name__,
                )
        raise AssertionError("unreachable")  # pragma: no cover

    try:
        try:
            answers = await asyncio.wait_for(_ask(), timeout=budget)
        finally:
            abandoned = True
    except asyncio.TimeoutError:
        # Named apart from the generic branch: "timeout" is the one failure an
        # operator can act on mechanically (raise timeout_ms, or accept the rate).
        await _write(latency_ms=_elapsed_ms(started), answers=None, error=ERROR_TIMEOUT)
        return None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # The class, and no traceback: a provider message -- and the locals a
        # traceback renders -- can quote the request back. The class still
        # separates a transport failure from a protocol one. WARNING the first time
        # a point fails with a class, so the cause is in the gateway log on the
        # shipped WARNING level; INFO after that, so a failing provider is not one
        # warning per decision.
        cause = (point, type(exc).__name__)
        level = logging.INFO if cause in _provider_error_warned else logging.WARNING
        _provider_error_warned.add(cause)
        # An edition entry's provider that REFUSED sent nothing and says why in one
        # word: the row carries that word in place of "provider", so a refusal and
        # a real failure are counted apart. The log line says which of the two it
        # was and names the class only, either way, at the same once-then-INFO level.
        refused = _refusal_error(exc)
        what = "refused the decision" if refused else "call failed"
        logger.log(level, "decisions: %s provider %s (%s)", cause[0], what, cause[1])
        await _write(latency_ms=_elapsed_ms(started), answers=None, error=refused or ERROR_PROVIDER)
        return None

    latency_ms = _elapsed_ms(started)
    if not answers or not _answers_are_valid(answers, questions):
        # An implementation returning an empty or out-of-domain mapping broke its
        # contract (raise, never return either), so it is recorded as an
        # error rather than as an answer.
        await _write(latency_ms=latency_ms, answers=None, error=ERROR_INVALID_RESULT)
        return None

    # Written with the answers in hand, outside ``budget`` and under
    # ``_LOG_BUDGET_SECS``: the write cannot spend the provider deadline, cannot
    # hold the caller longer than that budget, and cannot cost it the result.
    # The lane's provider-stamped metadata (model, usage, request id) rides onto
    # this row only -- an error row never carries it, because an oracle sets it
    # only on a fully-valid response. A lane that stamps none (the LLM judge)
    # leaves the attribute unset and the row simply has no metadata.
    meta = getattr(oracle, "last_response_meta", None)
    await _write(
        latency_ms=latency_ms,
        answers=answers,
        error=None,
        meta=meta,
        provider_ms=answered_ms,
    )
    return answers


def _elapsed_ms(started: float) -> int:
    """Whole milliseconds since *started* (a ``time.monotonic()`` reading)."""
    return int((time.monotonic() - started) * 1000)


def _record_call_metric(
    point: str, lane: str, provider_kind: str, error: str | None, latency_ms: int
) -> None:
    """Emit ``kirocrew.decisions.calls`` (and latency when answered). Never raises.

    Imported at call time: ``metrics.decision_calls`` imports this module for the
    closed point list and error categories.
    """
    try:
        from kiro_crew.metrics import decision_calls

        decision_calls.record_decision_call(
            point, lane=lane, provider_kind=provider_kind, error=error, latency_ms=latency_ms
        )
    except Exception:
        logger.debug("decisions: call metric skipped", exc_info=True)


def _note_call_started(provider_kind: str, *, now: float) -> None:
    """Count one provider attempt dispatched at *now* toward ``kirocrew.decisions.burst``.

    Never raises.
    """
    try:
        from kiro_crew.metrics import decision_calls

        decision_calls.note_decision_started(provider_kind, now=now)
    except Exception:
        logger.debug("decisions: burst metric skipped", exc_info=True)
