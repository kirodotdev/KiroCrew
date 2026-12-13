"""Runtime evidence for deterministic Tiga model routing.

The adaptive layer deliberately does *not* use another LLM to choose a model.
It turns bounded, content-free TurnTelemetry into recent performance evidence
that the deterministic router can blend with static/curated model priors.

Only facts we can actually observe are adapted today:

* speed: completed-turn first-visible and total latency, relative to peers;
* reliability: completed turns and attributable model/provider failures.

A user cancellation, interruption, tool checkpoint failure or BYO internal
failure is still visible in diagnostics, but it is not evidence that the
selected model is unreliable. Synthetic trace events carry the same boundary.

Quality/cost priors remain catalog facts until Kiro BYO has a trustworthy,
provider-neutral signal for them. This prevents "learning" made-up facts from
Token counts or model names.
"""
from __future__ import annotations

import math
import statistics
import threading
import time
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Sequence

from .policy_packs import AdaptiveRoutingProfile
from .diagnostics.telemetry import TurnTelemetryStore
from .diagnostics.runtime_trace import RuntimeTraceStore


def _profile(value: AdaptiveRoutingProfile | None) -> AdaptiveRoutingProfile:
    return value if value is not None else AdaptiveRoutingProfile()


def task_profile_label(value: str) -> str:
    return {
        "vision": "Vision",
        "code": "Code",
        "tool": "Tool",
        "long_context": "Long Context",
        "research": "Research",
        "casual": "Casual",
        "concrete": "Concrete Model",
    }.get(str(value or ""), str(value or "Unknown"))


def confidence_label(samples: float, profile: AdaptiveRoutingProfile | None = None) -> str:
    profile = _profile(profile)
    n = max(0.0, float(samples or 0))
    if n >= profile.confidence_high:
        return "high"
    if n >= profile.confidence_medium:
        return "medium"
    if n >= 1:
        return "low"
    return "none"


def _recency_weight(timestamp: float, now: float, profile: AdaptiveRoutingProfile) -> float:
    # Missing timestamps and observations older than six half-lives are not
    # current evidence. A permanent weight floor previously let ancient
    # successes retain high confidence and block cold-start exploration.
    if not math.isfinite(timestamp) or timestamp <= 0 or timestamp > now + 60:
        return 0.0
    age = max(0.0, now - timestamp)
    half_life_seconds = max(1.0, profile.half_life_days * 86400.0)
    if age > 6.0 * half_life_seconds:
        return 0.0
    return 0.5 ** (age / half_life_seconds)


def _weighted_mean(values: Sequence[tuple[float, float]]) -> float | None:
    clean = [(float(value), max(0.0, float(weight))) for value, weight in values if math.isfinite(float(value))]
    total = sum(weight for _value, weight in clean)
    if total <= 0:
        return None
    return sum(value * weight for value, weight in clean) / total


def _median(values: Iterable[float]) -> float | None:
    clean = [float(value) for value in values if math.isfinite(float(value))]
    return statistics.median(clean) if clean else None


@dataclass(frozen=True)
class RuntimeModelEvidence:
    provider_id: str
    model_id: str
    samples: int = 0
    effective_samples: float = 0.0
    successful_samples: int = 0
    task_samples: int = 0
    effective_task_samples: float = 0.0
    success_rate: float | None = None
    task_success_rate: float | None = None
    reliability: float = 0.94
    reliability_prior: float = 0.94
    median_ttft_ms: float | None = None
    median_total_ms: float | None = None
    latency_index: float | None = None
    runtime_speed: float | None = None
    confidence: str = "none"
    sample_full: int = 24
    task_sample_full: int = 16

    @property
    def sample_factor(self) -> float:
        return min(1.0, max(0.0, self.effective_samples) / float(max(1, self.sample_full)))

    @property
    def task_factor(self) -> float:
        return min(1.0, max(0.0, self.effective_task_samples) / float(max(1, self.task_sample_full)))


@dataclass(frozen=True)
class AdaptiveRoutingSnapshot:
    evidence: Mapping[tuple[str, str], RuntimeModelEvidence]
    turns: int
    task_profile: str
    generated_at: float
    profile: AdaptiveRoutingProfile = AdaptiveRoutingProfile()
    # Bounded projection of the same trace read, not a second persistent ledger.
    invocation_latency: Mapping[tuple[str, ...], tuple[float, float]] = field(default_factory=dict)

    # Same bounded trace read. Adapter availability is not turn/task success.
    deployment_evidence: Mapping[str, RuntimeModelEvidence] = field(default_factory=dict)
    invocation_usage: Mapping[tuple[str, ...], tuple[float, float, float]] = field(default_factory=dict)

    def for_model(self, provider_id: str, model_id: str, *, binding: str = "") -> RuntimeModelEvidence:
        key = (str(provider_id), str(model_id))
        row = self.deployment_evidence.get(binding) if binding else self.evidence.get(key)
        if row is not None and (row.provider_id, row.model_id) == key:
            return row
        return RuntimeModelEvidence(*key, reliability=self.profile.reliability_prior,
            reliability_prior=self.profile.reliability_prior, sample_full=self.profile.sample_full,
            task_sample_full=self.profile.task_sample_full)

    @property
    def observed_models(self) -> int:
        return sum(1 for row in self.evidence.values() if row.samples > 0)


_SNAPSHOT_CACHE: dict[tuple[Any, ...], AdaptiveRoutingSnapshot] = {}
_SNAPSHOT_CACHE_LOCK = threading.Lock()
# Recency-weighted evidence must age even if no one writes to either ledger.
# This is a cache refresh cadence, not a model-scoring or Type weight.
_SNAPSHOT_CACHE_TTL_SECONDS = 60.0


# This classifier changes *only* router feedback, never raw telemetry or
# request-outcome statistics. Old telemetry has no category: retain its explicit
# errors as legacy evidence, while modern non-provider categories fail closed.
_MODEL_FAILURE_CATEGORIES = frozenset({"", "provider", "transport", "timeout", "overloaded"})  # availability, not user quotas/control


def _model_evidence_outcome(row: Mapping[str, Any]) -> bool | None:
    """Return success/failure for attributable model observations, else None.

    ProviderInterrupted was historically emitted by Reviewer events without a
    category, so recognize that legacy marker as a host-control outcome too.
    """
    outcome = str(row.get("outcome") or "").strip().lower()
    if outcome == "success":
        return True
    if outcome not in {"error", "failed"}:
        return None
    if str(row.get("error_category") or "").strip().lower() not in _MODEL_FAILURE_CATEGORIES:
        return None
    if str(row.get("error_kind") or "").endswith("Interrupted"):
        return None
    return False


def _finite_number(value: Any, default: float) -> float:
    """Do not let malformed old/local diagnostics break model selection."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def snapshot_from_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    task_profile: str = "",
    now: float | None = None,
    profile: AdaptiveRoutingProfile | None = None,
) -> AdaptiveRoutingSnapshot:
    adaptive_profile = _profile(profile)
    now = float(now if now is not None else time.time())
    task_key = str(task_profile or "")
    from .diagnostics.resource_attribution import FORM_SOURCES
    buckets: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        # Crew's short utility turns (title, memory maintenance, etc.) are not
        # evidence about the model's latency or reliability in user-facing
        # conversations. Retain them in telemetry and usage reports, but do
        # not let them skew the eleven-form adaptive ranking or cold start.
        source = row.get("request_source")
        if row.get("accounting_only") is True or row.get("is_background_role") is True or (isinstance(source, str) and source and source not in FORM_SOURCES):
            continue
        provider = str(row.get("provider_id") or "").strip()
        model = str(row.get("served_model") or "").strip()
        if not provider or not model:
            continue
        # A cancelled-only or control-failure-only model has no reliability or
        # speed observation. Keep those outcomes in the raw ledger, not here.
        if _model_evidence_outcome(row) is None:
            continue
        buckets.setdefault((provider, model), []).append(row)

    interim: dict[tuple[str, str], dict[str, Any]] = {}
    for key, model_rows in buckets.items():
        weighted_success: list[tuple[float, float]] = []
        task_weighted_success: list[tuple[float, float]] = []
        latency_values: list[tuple[float, float]] = []
        ttfts: list[float] = []
        totals: list[float] = []
        successes = 0
        task_samples = 0
        for row in model_rows:
            attributable = _model_evidence_outcome(row)
            if attributable is None:
                continue
            timestamp = _finite_number(row.get("timestamp"), 0.0)
            weight = _recency_weight(timestamp, now, adaptive_profile)
            if weight <= 0.0:
                continue
            success = 1.0 if attributable else 0.0
            weighted_success.append((success, weight))
            if attributable:
                successes += 1
            row_profile = str(row.get("task_profile") or "")
            if task_key and row_profile == task_key:
                task_samples += 1
                task_weighted_success.append((success, weight))
            if attributable:
                # Pre-r22 rows may have started this clock on invisible
                # reasoning or may represent completed buffered text. Never
                # mix that historical number into reply-latency learning.
                first = (_finite_number(row.get("first_visible_ms"), -1.0)
                         if row.get("first_visible_basis") == "acp_reply_enqueued"
                         else -1.0)
                total = _finite_number(row.get("total_ms"), -1.0)
                if first >= 0:
                    ttfts.append(first)
                if total >= 0:
                    totals.append(total)
                if total > 0:
                    # Historical rows have no comparable reply clock. Their
                    # speed learning uses total time with neutral 20% proxy.
                    first_for_index = max(0.0, first) if first >= 0 else total * 0.20
                    latency_weight_total = adaptive_profile.latency_ttft_weight + adaptive_profile.latency_total_weight
                    latency_weight_total = max(1e-9, latency_weight_total)
                    ttft_weight = adaptive_profile.latency_ttft_weight / latency_weight_total
                    total_weight = adaptive_profile.latency_total_weight / latency_weight_total
                    metric = ttft_weight * math.log1p(first_for_index) + total_weight * math.log1p(total)
                    latency_values.append((metric, weight))

        weighted = _weighted_mean(weighted_success)
        reliability = (
            sum(value * weight for value, weight in weighted_success) + adaptive_profile.reliability_prior * adaptive_profile.reliability_prior_weight
        ) / (sum(weight for _value, weight in weighted_success) + adaptive_profile.reliability_prior_weight)
        task_weighted = _weighted_mean(task_weighted_success) if task_weighted_success else None
        latency_index = _weighted_mean(latency_values)
        if not weighted_success:
            continue
        interim[key] = {
            "samples": len(weighted_success),
            "effective_samples": sum(weight for _outcome, weight in weighted_success),
            "effective_task_samples": sum(weight for _outcome, weight in task_weighted_success),
            "successful_samples": successes,
            "task_samples": task_samples,
            "success_rate": weighted,
            "task_success_rate": task_weighted,
            "reliability": max(0.0, min(1.0, reliability)),
            "median_ttft_ms": _median(ttfts),
            "median_total_ms": _median(totals),
            "latency_index": latency_index,
        }

    # Runtime speed is deliberately *relative to currently observed peers*.
    # Absolute latency varies by task, network and Provider. Rank-based scoring
    # remains stable without pretending a global 5s threshold means the same
    # thing for every workload.
    latency_ranked = sorted(
        ((key, row["latency_index"]) for key, row in interim.items() if row["latency_index"] is not None),
        key=lambda item: float(item[1]),
    )
    runtime_speed: dict[tuple[str, str], float] = {}
    if len(latency_ranked) == 1:
        runtime_speed[latency_ranked[0][0]] = adaptive_profile.runtime_speed_single
    elif len(latency_ranked) > 1:
        denom = float(len(latency_ranked) - 1)
        # Equal measured latency must not become an insertion-order advantage.
        i = 0
        while i < len(latency_ranked):
            j = i + 1
            while j < len(latency_ranked) and latency_ranked[j][1] == latency_ranked[i][1]:
                j += 1
            percentile = 1.0 - ((i + j - 1) / 2.0) / denom
            for key, _value in latency_ranked[i:j]:
                runtime_speed[key] = adaptive_profile.runtime_speed_floor + adaptive_profile.runtime_speed_span * percentile
            i = j

    evidence: dict[tuple[str, str], RuntimeModelEvidence] = {}
    for key, row in interim.items():
        evidence[key] = RuntimeModelEvidence(
            provider_id=key[0],
            model_id=key[1],
            samples=int(row["samples"]),
            effective_samples=float(row["effective_samples"]),
            successful_samples=int(row["successful_samples"]),
            task_samples=int(row["task_samples"]),
            effective_task_samples=float(row["effective_task_samples"]),
            success_rate=row["success_rate"],
            task_success_rate=row["task_success_rate"],
            reliability=float(row["reliability"]),
            reliability_prior=adaptive_profile.reliability_prior,
            median_ttft_ms=row["median_ttft_ms"],
            median_total_ms=row["median_total_ms"],
            latency_index=row["latency_index"],
            runtime_speed=runtime_speed.get(key),
            confidence=confidence_label(round(float(row["effective_samples"])), adaptive_profile),
            sample_full=adaptive_profile.sample_full,
            task_sample_full=adaptive_profile.task_sample_full,
        )
    return AdaptiveRoutingSnapshot(
        evidence=evidence,
        turns=len(rows),
        task_profile=task_key,
        generated_at=now,
        profile=adaptive_profile,
    )


def invocation_latency_key(binding: str, task: str, tokens: Any, thinking: str, effort: str) -> tuple[str, ...] | None:
    """Comparable first lead-round controls; sizes are local route estimates."""
    import re
    if not isinstance(binding, str) or not re.fullmatch(r"[0-9a-f]{32}", binding):
        return None
    if not isinstance(task, str) or task not in {"casual", "code", "tool", "vision", "long_context", "research"}:
        return None
    if type(tokens) is not int or not 0 < tokens <= 10_000_000:
        return None
    if not isinstance(thinking, str) or thinking not in {"on", "off", "default"}:
        return None
    if not isinstance(effort, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", effort):
        return None
    band = str((tokens - 1).bit_length())
    return binding, task, band, thinking, effort


def invocation_observations(events: Sequence[Mapping[str, Any]], *, now: float,
                            profile: AdaptiveRoutingProfile):
    """Bounded adapter evidence; no turn success, billing or quality inference."""
    import re
    latencies: dict[tuple[str, ...], list[tuple[float, float]]] = {}
    usage: dict[tuple[str, ...], list[tuple[int, int, float]]] = {}
    availability: dict[str, list[tuple[str, str, float, bool]]] = {}
    for event in events:
        if not isinstance(event, Mapping) or event.get("event") not in ("provider.round.completed", "provider.round.failed"):
            continue
        data = event.get("data")
        if not isinstance(data, Mapping) or (type(data.get("observation_version")) is not int
                or data.get("observation_version") != 1 or data.get("adapter_entered") is not True
                or data.get("workload") != "chat" or data.get("role") != "lead"
                or type(data.get("step")) is not int or data.get("step") != 1):
            continue
        binding = data.get("deployment_binding")
        if not isinstance(binding, str) or not re.fullmatch(r"[0-9a-f]{32}", binding):
            continue
        weight = _recency_weight(_finite_number(event.get("timestamp"), 0.0), now, profile)
        if weight <= 0:
            continue
        success = event.get("event") == "provider.round.completed"
        provider = data.get("provider_id")
        model = data.get("requested_model") if success else data.get("model")
        if success and model != data.get("served_model"):
            continue
        if not success and (str(data.get("error_category")) not in {"provider", "transport", "timeout", "overloaded"}
                            or str(data.get("error") or "").endswith("Interrupted")):
            continue
        if isinstance(provider, str) and provider and isinstance(model, str) and model:
            availability.setdefault(binding, []).append((provider, model, weight, success))
        if not success or data.get("reasoning_stage") != "planning":
            continue
        key = invocation_latency_key(binding, data.get("task_profile"),
            data.get("route_input_tokens"), data.get("thinking_mode"), data.get("effort"))
        raw_elapsed = data.get("upstream_elapsed_ms")
        elapsed = _finite_number(raw_elapsed, -1.0) if type(raw_elapsed) in (int, float) else -1.0
        if key is None or not 0 < elapsed <= 86_400_000:
            continue
        latencies.setdefault(key, []).append((math.log1p(elapsed), weight))
        inp, out = data.get("input_tokens"), data.get("output_tokens")
        # UsageInfo historically defaults missing counts to zero. Require two
        # positive counts; do not invent missing usage or add reasoning twice.
        if type(inp) is int and type(out) is int and 0 < inp <= 10_000_000 and 0 < out <= 10_000_000:
            usage.setdefault(key, []).append((inp, out, weight))
    timing = {key: (float(_weighted_mean(values)), sum(w for _, w in values))
              for key, values in latencies.items() if sum(w for _, w in values) >= 4}
    token_usage = {}
    for key, values in usage.items():
        n = sum(w for _, _, w in values)
        if n >= 4:
            token_usage[key] = (sum(i*w for i, _, w in values)/n, sum(o*w for _, o, w in values)/n, n)
    scoped = {}
    for binding, values in availability.items():
        identity = {(p, m) for p, m, _, _ in values}
        if len(identity) != 1:
            continue
        provider, model = next(iter(identity))
        n = sum(w for _, _, w, _ in values)
        successes = sum(w for _, _, w, ok in values if ok)
        reliability = (successes + profile.reliability_prior * profile.reliability_prior_weight) / max(1e-9, n + profile.reliability_prior_weight)
        scoped[binding] = RuntimeModelEvidence(provider, model, samples=len(values), effective_samples=n,
            successful_samples=sum(ok for _, _, _, ok in values), success_rate=successes/n,
            reliability=reliability, reliability_prior=profile.reliability_prior,
            confidence=confidence_label(round(n), profile), sample_full=profile.sample_full,
            task_sample_full=profile.task_sample_full)
    return timing, token_usage, scoped


def invocation_latency_from_events(events: Sequence[Mapping[str, Any]], *,
                                   now: float, profile: AdaptiveRoutingProfile) -> dict[tuple[str, ...], tuple[float, float]]:
    """Compatibility view of comparable adapter timings."""
    return invocation_observations(events, now=now, profile=profile)[0]


def runtime_failure_rows(trace: RuntimeTraceStore | None = None, *, limit: int = 500, events: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Project recoverable model-role failures into reliability observations.

    A successful final turn can hide a provider fallback, failed Glitter worker
    or failed reviewer. Those are real reliability facts for the model that
    failed even though TurnTelemetry correctly records the final turn as a
    success. RuntimeTrace already stores these events without prompt content in
    metadata mode, so the adaptive layer can use them without inventing a new
    content ledger.
    """
    if events is None:
        trace = trace or RuntimeTraceStore()
        try:
            events = trace.recent(limit)
        except OSError:
            return []
    out: list[dict[str, Any]] = []
    for event in events:
        name = str(event.get("event") or "")
        data = event.get("data") if isinstance(event.get("data"), Mapping) else {}
        provider = model = ""
        if name == "model.route.fallback":
            provider = str(data.get("from_provider") or "")
            model = str(data.get("from_model") or "")
        elif name == "model.relay.worker_failed":
            provider = str(data.get("provider_id") or "")
            model = str(data.get("model") or "")
        elif name.startswith("model.execution.") and name.endswith(".failed"):
            provider = str(data.get("review_provider") or "")
            model = str(data.get("review_model") or "")
        if not provider or not model:
            continue
        if str(data.get("error") or "").endswith("Interrupted"):
            continue
        category = str(data.get("error_category") or "").strip().lower()
        if category not in _MODEL_FAILURE_CATEGORIES:
            continue
        out.append({
            "timestamp": _finite_number(event.get("timestamp"), 0.0),
            "provider_id": provider,
            "served_model": model,
            "outcome": "error",
            "task_profile": "",
            "first_visible_ms": -1.0,
            "total_ms": -1.0,
            "adaptive_source": name,
            "error_category": category,
            "error_kind": str(data.get("error") or ""),
        })
    return out


def current_snapshot(
    *, task_profile: str = "", limit: int | None = None,
    profile: AdaptiveRoutingProfile | None = None,
) -> AdaptiveRoutingSnapshot:
    """Return a snapshot cached until telemetry or routing-failure trace changes.

    Glitter may route several worker invocations in one turn. Re-reading the
    bounded ledgers for each worker would add pointless disk I/O, so all task
    profiles share a tiny mtime-keyed process cache.
    """
    profile = _profile(profile)
    limit = int(limit if limit is not None else profile.history_limit)
    store = TurnTelemetryStore(max_records=max(500, limit))
    trace = RuntimeTraceStore()
    try:
        stat = store.path.stat()
        telemetry_mtime = int(stat.st_mtime_ns)
        telemetry_size = int(stat.st_size)
    except OSError:
        telemetry_mtime = 0
        telemetry_size = 0
    try:
        trace_stat = trace.path.stat()
        trace_mtime = int(trace_stat.st_mtime_ns)
        trace_size = int(trace_stat.st_size)
    except OSError:
        trace_mtime = 0
        trace_size = 0
    # Keep each ledger's identity as independent key components. Folding two
    # mtimes with XOR (and summing sizes) collided whenever the two files shared
    # an mtime or merely swapped values, which could silently serve a stale
    # routing snapshot. Fixed-width ints make a precise key cheap, so there is
    # no need to compress identity at the cost of correctness.
    key = (
        str(store.path),
        telemetry_mtime, telemetry_size,
        trace_mtime, trace_size,
        int(limit), str(task_profile or ""), profile, trace.mode,
    )
    with _SNAPSHOT_CACHE_LOCK:
        cached = _SNAPSHOT_CACHE.get(key)
        if cached is not None and 0.0 <= time.time() - cached.generated_at < _SNAPSHOT_CACHE_TTL_SECONDS:
            return cached
    try:
        rows = store.recent(limit)
    except OSError:
        rows = []
    try:
        events = trace.recent(limit)
    except OSError:
        events = []
    rows = list(rows) + runtime_failure_rows(trace, limit=limit, events=events)
    snapshot = snapshot_from_rows(rows, task_profile=task_profile, profile=profile)
    if trace.mode != "off":
        timing, usage, scoped = invocation_observations(events, now=snapshot.generated_at, profile=profile)
        snapshot = replace(snapshot, invocation_latency=timing, invocation_usage=usage, deployment_evidence=scoped)
    with _SNAPSHOT_CACHE_LOCK:
        # Evict the single oldest entry (dict preserves insertion order) rather
        # than clearing the whole cache, so one new key cannot wipe every other
        # task profile's valid snapshot and cause routing-wide re-reads.
        while len(_SNAPSHOT_CACHE) >= 24:
            _SNAPSHOT_CACHE.pop(next(iter(_SNAPSHOT_CACHE)))
        _SNAPSHOT_CACHE[key] = snapshot
    return snapshot


def blend_speed(
    prior: float, evidence: RuntimeModelEvidence, *, max_alpha: float,
    profile: AdaptiveRoutingProfile | None = None,
) -> float:
    profile = _profile(profile)
    runtime = evidence.runtime_speed
    if runtime is None or evidence.samples <= 0:
        return max(0.0, min(1.0, float(prior)))
    alpha = max(0.0, min(profile.speed_blend_ceiling, float(max_alpha))) * evidence.sample_factor
    return max(0.0, min(1.0, (1.0 - alpha) * float(prior) + alpha * float(runtime)))


def reliability_adjustment(
    evidence: RuntimeModelEvidence, *, strength: float,
    profile: AdaptiveRoutingProfile | None = None,
) -> float:
    """Small bounded score adjustment from observed success/reliability.

    This is a reliability signal, *not* a claim that telemetry directly measures
    model intelligence. Task-specific evidence receives extra weight only after
    enough matching turns exist.
    """
    profile = _profile(profile)
    if evidence.samples <= 0:
        return 0.0
    # Policy data already bounds the requested blend. The core only enforces a
    # universal [0, 1] safety range instead of imposing another hidden Type
    # personality constant.
    strength = max(0.0, min(1.0, float(strength)))
    baseline = float(evidence.reliability_prior)
    global_delta = (evidence.reliability - baseline) * strength * evidence.sample_factor
    task_delta = 0.0
    if evidence.task_success_rate is not None and evidence.task_samples > 0:
        task_delta = (
            float(evidence.task_success_rate) - baseline
        ) * strength * profile.reliability_task_weight * evidence.task_factor
    return max(
        profile.reliability_adjustment_floor,
        min(profile.reliability_adjustment_ceiling, global_delta + task_delta),
    )
