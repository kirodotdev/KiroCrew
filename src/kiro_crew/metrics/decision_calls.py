"""Decision-call usage: how many decision calls one install sends, how fast, how bursty.

The decision log (``decisions/log.py``) already records one row per decision the
gate attempted, but it never leaves the machine. A hosted decision provider sizes
per-user capacity from three numbers the log alone cannot give it: the sustained
call rate, how high that rate bursts, and how often calls fail. These instruments
carry exactly those, and nothing about what was decided.

``kirocrew.decisions.calls`` (counter)
    One per row the gate writes (``gate.decide``'s ``_write``), so the counter and
    the log agree on what "a decision call" is. A scrub refusal counts too: it is
    an attempt the gate made, refused before anything was sent, and ``outcome``
    says so.

``kirocrew.decisions.latency`` (histogram, ms)
    The provider round-trip of each ANSWERED call. A histogram, so it reaches the
    local sink and an operator's own collector but not a product destination,
    whose allowlist takes counters and gauges only (``product_metrics.py``).

``kirocrew.decisions.burst`` (counter)
    The burst signal. Each process cuts time into one-second windows and counts
    the provider calls STARTED in each, per ``provider_kind``. When the count in
    the current window reaches a threshold in :data:`BURST_THRESHOLDS`, this
    counter adds one with ``at_least`` naming that threshold. So over any export
    interval, the delta of ``at_least=ge_N`` is how many windows reached N calls
    during the interval, and the highest ``N`` with a non-zero delta is the peak
    one-second rate reached around it, to the threshold's resolution. A window
    does not split at a collection, so it can include calls that started just
    before the interval began.

    Why a threshold counter and not a peak gauge: a gauge read at collection time
    would have to reset its peak on each read, and every reader (the local sink
    and each OTLP destination) collects on its own schedule, so each would see a
    different peak and one reader's reset would hide the burst from the others. A
    counter is additive across readers, intervals and processes, fits both
    temporalities, and is emitted the moment the threshold is crossed, so no
    window is lost when a process goes quiet or stops. It is the bucket-labelled
    counter the product allowlist asks for in place of a histogram.

    The windows are fixed one-second slices of ``time.monotonic()``, not a sliding
    window: a burst of N calls that straddles a slice boundary reads as two smaller
    seconds. That undercounts a peak by at most a factor of two and costs one
    integer per provider kind, where a sliding window would keep every start time.

**Cardinality.** Every attribute value is folded to a closed set here, never
trusted from the caller: ``point`` is a point this build ships
(``gate.DECISION_POINT_NAMES``), ``lane`` is ``endpoint`` or ``llm``,
``provider_kind`` is one of :data:`PROVIDER_KINDS` and ``outcome`` is one of
:data:`OUTCOMES`. An edition provider's refusal reason, a model id, an endpoint
address, a session key and any text stay out: ``refused:<word>`` folds to
``refused``.

Best-effort throughout, behind ``telemetry.enabled``: a disabled process holds a
recorder with no meter, and every emit here swallows its own failure, so a
decision never fails because its telemetry did.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from kiro_crew.decisions import provider as _provider
from kiro_crew.decisions.gate import (
    DECISION_POINT_NAMES,
    ERROR_INVALID_RESULT,
    ERROR_PROVIDER,
    ERROR_PROVIDER_PREFIX,
    ERROR_REFUSED_PREFIX,
    ERROR_TIMEOUT,
)

logger = logging.getLogger(__name__)

DECISION_CALLS_METRIC = "kirocrew.decisions.calls"
DECISION_LATENCY_METRIC = "kirocrew.decisions.latency"
DECISION_BURST_METRIC = "kirocrew.decisions.burst"

#: The remainder value of every attribute here.
OTHER = "other"

#: ``lane``: the configured decision endpoint, or one model call on the session's
#: own provider. Labelled by role rather than by the persisted lane words.
LANE_ENDPOINT = "endpoint"
LANE_LLM = "llm"
_LANE_LABELS = {
    _provider.LANE_ENDPOINT: LANE_ENDPOINT,
    _provider.LANE_SESSION_LLM: LANE_LLM,
}

#: ``provider_kind``: the registry's kinds, plus ``edition`` for a provider an
#: edition registered (``decisions.provider.entry_spec``), which the registry files
#: as hosted but which a capacity reader needs apart.
PROVIDER_KIND_EDITION = "edition"
_REGISTRY_KINDS = (_provider.KIND_HOSTED, _provider.KIND_LOCAL, _provider.KIND_SESSION_LLM)
PROVIDER_KINDS = _REGISTRY_KINDS + (PROVIDER_KIND_EDITION, OTHER)

#: The id prefix ``decisions.provider.entry_spec`` gives an edition's provider.
_EDITION_ID_PREFIX = "edition:"

#: ``outcome``: the row's ``error`` category, folded.
OUTCOME_OK = "ok"
OUTCOME_TIMEOUT = "timeout"
OUTCOME_PROVIDER = "provider"
OUTCOME_REFUSED = "refused"
OUTCOME_SCRUBBED = "scrubbed"
OUTCOME_INVALID = "invalid"
OUTCOMES = (
    OUTCOME_OK,
    OUTCOME_TIMEOUT,
    OUTCOME_PROVIDER,
    OUTCOME_REFUSED,
    OUTCOME_SCRUBBED,
    OUTCOME_INVALID,
    OTHER,
)

#: The prefix every scrub refusal's category starts with (``gate.SCRUB_ERRORS``).
_SCRUBBED_PREFIX = "scrubbed:"

#: Calls started in one second that :data:`DECISION_BURST_METRIC` reports reaching.
#: Spaced so the low end separates "one call" from "a few", and the top reaches
#: past the tens of calls per second a hosted provider's per-user limit sits at.
BURST_THRESHOLDS = (1, 2, 5, 10, 20, 50)
_BURST_LABEL_BY_COUNT = {n: f"ge_{n}" for n in BURST_THRESHOLDS}
BURST_LABELS = tuple(_BURST_LABEL_BY_COUNT.values())

_burst_lock = threading.Lock()
#: provider_kind -> [window, calls started in it]. One entry per kind, so bounded.
_burst_windows: dict[str, list[int]] = {}


def lane_label(lane: object) -> str:
    """The ``lane`` value for a gate lane word; anything unknown is ``other``."""
    return _LANE_LABELS.get(lane, OTHER) if isinstance(lane, str) else OTHER


def provider_kind_for(spec: object) -> str:
    """The ``provider_kind`` value for a registry ``ProviderSpec``. Never raises."""
    try:
        if str(getattr(spec, "id", "")).startswith(_EDITION_ID_PREFIX):
            return PROVIDER_KIND_EDITION
        kind = getattr(spec, "kind", None)
        return kind if kind in _REGISTRY_KINDS else OTHER
    except Exception:
        return OTHER


def outcome_for_error(error: object) -> str:
    """Fold a decision row's ``error`` category to one of :data:`OUTCOMES`."""
    if error is None:
        return OUTCOME_OK
    if not isinstance(error, str):
        return OTHER
    if error == ERROR_TIMEOUT:
        return OUTCOME_TIMEOUT
    if error == ERROR_PROVIDER or error.startswith(ERROR_PROVIDER_PREFIX):
        return OUTCOME_PROVIDER
    if error == ERROR_INVALID_RESULT:
        return OUTCOME_INVALID
    if error.startswith(ERROR_REFUSED_PREFIX):
        return OUTCOME_REFUSED
    if error.startswith(_SCRUBBED_PREFIX):
        return OUTCOME_SCRUBBED
    return OTHER


def record_decision_call(
    point: str,
    *,
    lane: str,
    provider_kind: str,
    error: str | None,
    latency_ms: int,
) -> None:
    """Count one attempted decision, and time it when it was answered; never raises.

    *error* is the row's category (``None`` for an answered call). The latency
    sample is skipped for any call that was not answered, and for a ``<= 0`` span:
    an absent sample reads as "no data", while a recorded 0 would read as a
    plausible instant answer.
    """
    try:
        recorder = _ready_recorder()
        if recorder is None:
            return
        outcome = outcome_for_error(error)
        recorder.counter(
            DECISION_CALLS_METRIC,
            attrs={
                "point": point if point in DECISION_POINT_NAMES else OTHER,
                "lane": lane_label(lane),
                "provider_kind": provider_kind if provider_kind in PROVIDER_KINDS else OTHER,
                "outcome": outcome,
            },
            description="Decision calls the gate attempted, by point, lane, provider kind and outcome.",
        )
        if outcome != OUTCOME_OK or latency_ms <= 0:
            return
        recorder.histogram(
            DECISION_LATENCY_METRIC,
            latency_ms,
            unit="ms",
            attrs={
                "point": point if point in DECISION_POINT_NAMES else OTHER,
                "provider_kind": provider_kind if provider_kind in PROVIDER_KINDS else OTHER,
            },
            description="Provider round-trip of answered decision calls (ms).",
        )
    except Exception:
        logger.debug("decision call metric emit failed", exc_info=True)


def note_decision_started(provider_kind: str, *, now: float | None = None) -> None:
    """Count one provider call starting toward the burst windows; never raises.

    *now* is a ``time.monotonic()`` reading, injectable for tests.
    """
    try:
        # Three cases below: no recorder built yet, or mid-rebuild, skips this
        # attempt and keeps the window; a no-op recorder with consent withdrawn
        # drops the window, so calls made while recording is off never count
        # after it is turned on; a no-op placeholder with consent unknown skips
        # and keeps the window, so a rebuild never splits one second.
        recorder = _ready_recorder()
        kind = provider_kind if provider_kind in PROVIDER_KINDS else OTHER
        if recorder is None:
            # Not built yet, or mid-rebuild: skip this attempt but keep the window,
            # so a rebuild that leaves recording on does not split the second.
            return
        if getattr(recorder, "enabled", True) is False:
            # A no-op recorder is either consent withdrawn (the built consent reads
            # False: drop the window, so calls made while off never count after it
            # is turned on) or a placeholder served while a rebuild that keeps
            # recording on runs (consent unknown: skip but keep the window).
            if _consent_withdrawn():
                with _burst_lock:
                    _burst_windows.pop(kind, None)
            return
        window = int(time.monotonic() if now is None else now)
        with _burst_lock:
            slot = _burst_windows.get(kind)
            if slot is None or slot[0] != window:
                slot = [window, 0]
                _burst_windows[kind] = slot
            slot[1] += 1
            count = slot[1]
        label = _BURST_LABEL_BY_COUNT.get(count)
        if label is None:
            return
        recorder.counter(
            DECISION_BURST_METRIC,
            attrs={
                "provider_kind": kind if kind in PROVIDER_KINDS else OTHER,
                "at_least": label if label in BURST_LABELS else OTHER,
            },
            description="Seconds in which at least N decision calls started, by provider kind.",
        )
    except Exception:
        logger.debug("decision burst metric emit failed", exc_info=True)


def _ready_recorder() -> Any:
    """The process recorder through ``get_recorder``, or ``None`` before the first build.

    Both hooks run on the decision's event loop, inside its deadline. Once the
    process has a recorder, ``get_recorder`` reads no config and builds nothing on
    the calling thread (a due consent recheck goes to its own worker), so it is
    called as every other emitter calls it. After a detach (a config change, a
    shutdown) it serves a no-op and rebuilds on its worker, so decision traffic
    alone brings the recorder back. Only the very first build of a process is
    synchronous; until something else has made it (the gateway does at boot, off
    the loop) the point is skipped.
    """
    from kiro_crew.metrics import provider as metrics_provider

    if not getattr(metrics_provider, "_initialized", False) and not getattr(
        metrics_provider, "_ever_built", False
    ):
        return None
    return metrics_provider.get_recorder()


def _consent_withdrawn() -> bool:
    """Whether the live recorder was built with recording consent off. Never blocks."""
    from kiro_crew.metrics import provider as metrics_provider

    return getattr(metrics_provider, "_built_consent", None) is False


def reset_burst_windows() -> None:
    """Drop the burst bookkeeping. For test isolation, not production use."""
    with _burst_lock:
        _burst_windows.clear()
