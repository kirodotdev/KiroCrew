"""Read-only observability model for Tiga adaptive routing.

This module powers the Modes page. It never mutates routing configuration and
never exposes sliders for internal weights: users can inspect what Tiga has
observed and why it chose a model, while policy packs remain the authority for
routing intent.
"""
from __future__ import annotations

import math
import statistics
import time
from collections import Counter, defaultdict
from dataclasses import replace
from typing import Any, Mapping, Sequence

from ..adaptive_routing import blend_speed, runtime_failure_rows, snapshot_from_rows, task_profile_label, invocation_observations
from ..models.deployment_binding import execution_binding
from ..config import KiroByoConfig
from ..cardinal.mode_router import _model_priors, model_tiers
from ..policy_packs import get_policy_pack
from ..protocol import parse_type_selection
from .runtime_trace import RuntimeTraceStore
from ..session.durable_runs import DurableRunStore
from .telemetry import TurnTelemetryStore


def _median(values: Sequence[float]) -> float | None:
    clean = [float(v) for v in values if v is not None and float(v) >= 0]
    return statistics.median(clean) if clean else None


def _rate(rows: Sequence[Mapping[str, Any]]) -> float | None:
    if not rows:
        return None
    return sum(1 for row in rows if str(row.get("outcome") or "") == "success") / len(rows)


def _confidence_zh(value: str) -> str:
    return {"high": "高", "medium": "中", "low": "低", "none": "暂无"}.get(str(value or ""), "暂无")


def _model_key(row: Mapping[str, Any]) -> tuple[str, str]:
    return str(row.get("provider_id") or ""), str(row.get("served_model") or "")


def _telemetry_policy(row: Mapping[str, Any]) -> tuple[str, str]:
    from .resource_attribution import record_form
    if record_form(dict(row))["kind"] == "none":
        return "", ""
    pack = str(row.get("mode_pack") or "").strip()
    policy = str(row.get("mode_type") or "").strip()
    if pack and policy and policy != "concrete":
        return pack, policy
    selected = parse_type_selection(str(row.get("requested_model") or ""))
    if selected is not None:
        return selected.mode_id, selected.type_id
    return "", ""


def _recent_policy_usage(
    rows: Sequence[Mapping[str, Any]],
    *,
    pack_id: str,
    policy_id: str,
    model_names: Mapping[tuple[str, str], str],
    now: float,
    window_hours: int = 60,
    compact: bool = False,
) -> dict[str, Any]:
    cutoff = now - max(1, int(window_hours)) * 3600
    scoped = [
        row for row in rows
        if float(row.get("timestamp") or 0.0) >= cutoff
        and _telemetry_policy(row) == (pack_id, policy_id)
    ]
    total = len(scoped)
    success = sum(1 for row in scoped if str(row.get("outcome") or "") == "success")
    failed = sum(1 for row in scoped if str(row.get("outcome") or "") in {"error", "failed"})
    other = max(0, total - success - failed)
    counts: Counter[tuple[str, str]] = Counter(
        (str(row.get("provider_id") or ""), str(row.get("served_model") or ""))
        for row in scoped
        if str(row.get("served_model") or "")
    )
    valid_turns = sum(counts.values())
    peak = max(counts.values(), default=0)
    # Usage is an observation, not an inference that routing is malfunctioning.
    # Unknown/missing served IDs are excluded from the share denominator.
    diversity = {
        "observed_models": len(counts),
        "sample_turns": valid_turns,
        "top_share": round(peak / valid_turns, 4) if valid_turns else None,
        "sufficient_sample": valid_turns >= 20,
    }
    # The normal Modes view does not display the per-task drill-down.
    # Preserve it for the full diagnostic endpoint and other consumers.
    task_routes = []
    if not compact:
        task_counts: dict[str, Counter[tuple[str, str]]] = defaultdict(Counter)
        for row in scoped:
            identity = _model_key(row)
            task = str(row.get("task_profile") or "unknown")
            if all(identity) and task not in {"", "unknown", "concrete"}:
                task_counts[task][identity] += 1
        task_routes = [
            {"task": task, "label": task_profile_label(task), "turns": sum(models_by_task.values()),
             "top_model": {"provider_id": top_id[0], "model": top_id[1],
                           "name": model_names.get(top_id, top_id[1]), "turns": top_count}}
            for task, models_by_task in task_counts.items()
            for top_id, top_count in models_by_task.most_common(1)
        ]
        task_routes.sort(key=lambda row: (-row["turns"], row["task"]))
    models = [
        {
            "provider_id": provider_id,
            "model": model_id,
            "name": model_names.get((provider_id, model_id), model_id),
            "turns": count,
            "share": (count / valid_turns) if valid_turns else 0.0,
        }
        for (provider_id, model_id), count in counts.most_common()
    ]
    recent_calls = []
    for row in reversed(scoped):
        model_id = str(row.get("served_model") or "")
        provider_id = str(row.get("provider_id") or "")
        if not model_id:
            continue
        recent_calls.append({
            "timestamp": float(row.get("timestamp") or 0.0),
            "provider_id": provider_id,
            "model": model_id,
            "name": model_names.get((provider_id, model_id), model_id),
            "outcome": str(row.get("outcome") or ""),
            "total_ms": float(row.get("total_ms") or 0.0),
        })
        if len(recent_calls) >= 5:
            break
    return {
        "window_hours": int(window_hours),
        "diversity": diversity,
        "task_routes": task_routes[:6],
        "turns": total,
        "success": success,
        "failed": failed,
        "other": other,
        "models": models,
        "recent_calls": recent_calls,
        "median_total_ms": _median([
            float(row.get("total_ms") or 0.0) for row in scoped
            if str(row.get("outcome") or "") == "success" and float(row.get("total_ms") or 0.0) > 0
        ]),
    }


def _durable_mode_evidence(
    telemetry_rows: Sequence[Mapping[str, Any]],
    durable_rows: Sequence[Mapping[str, Any]],
    *, pack_id: str, policy_id: str, now: float, window_hours: int = 60,
) -> dict[str, int]:
    """Account for terminal ACP Runs omitted by optional TurnTelemetry.

    The immutable Run selection can prove the requested Type and terminal
    control-plane state, but cannot prove the *served* model or task quality.
    Never silently backfill telemetry or train adaptive routing from this view.
    """
    cutoff = now - max(1, int(window_hours)) * 3600
    projected_ids = {str(row.get("run_id") or "") for row in telemetry_rows if row.get("run_id")}
    terminal, missing = 0, 0
    for run in durable_rows:
        if not isinstance(run, Mapping) or str(run.get("status") or "") not in {"completed", "failed", "cancelled"}:
            continue
        selection = parse_type_selection(str(run.get("selection") or ""))
        if selection is None or (selection.mode_id, selection.type_id) != (pack_id, policy_id):
            continue
        try:
            completed_at = float(run.get("completed_at") or 0.0)
        except (ValueError, TypeError, OverflowError):
            continue
        if not (cutoff <= completed_at <= now + 5):
            continue
        terminal += 1
        if str(run.get("run_id") or "") not in projected_ids:
            missing += 1
    return {"terminal_runs": terminal, "missing_telemetry_runs": missing}



def _trace_mode_observations(
    trace_rows: Sequence[Mapping[str, Any]],
    durable_rows: Sequence[Mapping[str, Any]],
    *, pack_id: str, policy_id: str,
    model_names: Mapping[tuple[str, str], str],
    now: float, window_hours: int = 60,
) -> dict[str, Any]:
    """Show actual provider invocations, not inferred turns or scheduled models.

    A single user turn can invoke several providers. The bounded runtime trace
    has one terminal event per invocation even when optional TurnTelemetry fails
    after the canonical Run was committed. Correlation is by opaque run_id and
    either canonical selection or an actual model.route.selected event. Only a
    tight metadata allowlist is projected: never expose event data wholesale.
    """
    cutoff = now - max(1, int(window_hours)) * 3600
    scoped_runs: set[str] = set()
    for run in durable_rows:
        if not isinstance(run, Mapping):
            continue
        selection = parse_type_selection(str(run.get("selection") or ""))
        if selection and (selection.mode_id, selection.type_id) == (pack_id, policy_id):
            run_id = str(run.get("run_id") or "")
            if run_id:
                scoped_runs.add(run_id)
    # A trace route decision can retain the exact mode identity even after its
    # safe terminal Run has rotated out of the bounded Run ledger.
    for event in trace_rows:
        if not isinstance(event, Mapping) or event.get("event") != "model.route.selected":
            continue
        data = event.get("data")
        if not isinstance(data, Mapping) or (str(data.get("pack") or ""), str(data.get("policy") or "")) != (pack_id, policy_id):
            continue
        run_id = str(event.get("run_id") or "")
        if run_id:
            scoped_runs.add(run_id)

    def timestamp(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return number if math.isfinite(number) else 0.0

    def safe_ms(value: Any) -> float:
        number = timestamp(value)
        return round(number, 2) if 0.0 < number < 3_600_000 else 0.0

    def signal_vector(value: Any) -> dict[str, float]:
        if not isinstance(value, Mapping):
            return {}
        signals = {}
        for name in (
            "complexity", "breadth", "parallelizability", "risk",
            "tool_intensity", "write_intensity", "context_demand",
            "verification_value", "latency_sensitivity",
        ):
            val = timestamp(value.get(name))
            if isinstance(value.get(name), (int, float)) and 0 <= val <= 1:
                signals[name] = round(val, 4)
        return signals

    calls: list[dict[str, Any]] = []
    last_route: dict[str, Any] | None = None
    for event in trace_rows:
        if not isinstance(event, Mapping) or str(event.get("run_id") or "") not in scoped_runs:
            continue
        at = timestamp(event.get("timestamp"))
        if not (cutoff <= at <= now + 5):
            continue
        kind = str(event.get("event") or "")
        data = event.get("data")
        if not isinstance(data, Mapping):
            continue
        if kind == "model.route.selected":
            if (str(data.get("pack") or ""), str(data.get("policy") or "")) != (pack_id, policy_id):
                continue
            signals = signal_vector(data.get("signals"))
            if signals and (last_route is None or at > last_route["timestamp"]):
                provider_id = str(data.get("provider_id") or "")[:128]
                model_id = str(data.get("resolved_model") or "")[:256]
                task = str((data.get("signals") or {}).get("task_profile") or "unknown")[:64]
                last_route = {
                    "timestamp": at, "pack": pack_id, "policy": policy_id,
                    "provider_id": provider_id, "model": model_id,
                    "model_name": model_names.get((provider_id, model_id), model_id),
                    "task_profile": task, "task_profile_label": task_profile_label(task),
                    "complexity": signals.get("complexity"), "signals": signals,
                    "outcome": "", "diagnostics": {}, "reasons": [], "candidates": [],
                    "source": "runtime_trace",
                }
            continue
        if kind not in {"provider.round.completed", "provider.round.failed"}:
            continue
        provider_id = str(data.get("provider_id") or "")[:128]
        model_id = str(
            (data.get("served_model") or data.get("requested_model"))
            if kind == "provider.round.completed" else data.get("model") or ""
        )[:256]
        if not provider_id or not model_id:
            continue
        calls.append({
            "timestamp": at, "provider_id": provider_id, "model": model_id,
            "name": model_names.get((provider_id, model_id), model_id),
            "outcome": "success" if kind == "provider.round.completed" else "error",
            "total_ms": safe_ms(data.get("upstream_elapsed_ms")),
            "run_id": str(event.get("run_id") or "")[:160],
        })

    calls.sort(key=lambda row: row["timestamp"])
    counts = Counter((row["provider_id"], row["model"]) for row in calls)
    total = len(calls)
    successes = [row for row in calls if row["outcome"] == "success"]
    return {
        "calls": total, "success": len(successes), "failed": total - len(successes),
        "models": [
            {
                "provider_id": provider_id, "model": model_id,
                "name": model_names.get((provider_id, model_id), model_id),
                "calls": count, "share": count / total if total else 0.0,
            }
            for (provider_id, model_id), count in counts.most_common()
        ],
        "recent_calls": [
            {key: value for key, value in row.items() if key != "run_id"}
            for row in reversed(calls[-5:])
        ],
        "median_total_ms": _median([row["total_ms"] for row in successes if row["total_ms"]]),
        "last_route": last_route,
        "source": "runtime_trace" if total else "unavailable",
    }


def build_routing_dashboard(
    config: KiroByoConfig,
    *,
    telemetry: TurnTelemetryStore | None = None,
    trace: RuntimeTraceStore | None = None,
    durable: DurableRunStore | None = None,
    limit: int = 500,
    compact: bool = False,
) -> dict[str, Any]:
    telemetry = telemetry or TurnTelemetryStore(max_records=max(500, limit))
    trace = trace or RuntimeTraceStore()
    rows = telemetry.recent(limit)
    trace_rows = trace.retained_snapshot()
    # Only the Modes page reads this bounded canonical ledger; no Gateway
    # startup scan or new persistent store is introduced.
    durable_rows = durable.list(limit=500) if durable is not None else []
    # Compact mode is a read-only projection for the visible Modes page.
    # Do not compute unused per-model adaptive evidence just to show usage.
    evidence_events = trace_rows[-max(1, min(int(limit), 500)):]
    evidence_rows = list(rows) + runtime_failure_rows(trace, limit=limit, events=evidence_events) if not compact else []
    pack = get_policy_pack(config.mode_pack)
    selected_policy = pack.policy(config.mode_type) if pack is not None else None
    if selected_policy is None and pack is not None:
        selected_policy = pack.policy(pack.default_policy)
    adaptive_profile = (
        selected_policy.execution.routing.adaptive if selected_policy is not None else None
    )
    snapshot = snapshot_from_rows(evidence_rows, profile=adaptive_profile) if not compact else None
    if snapshot is not None and trace.mode != "off":
        timing, usage, scoped = invocation_observations(evidence_events, now=snapshot.generated_at, profile=snapshot.profile)
        snapshot = replace(snapshot, invocation_latency=timing, invocation_usage=usage, deployment_evidence=scoped)
    now = time.time()
    model_names = {
        (provider.id, model.model_id): model.name
        for provider in config.providers
        for model in provider.models
    }

    model_profiles: list[dict[str, Any]] = []
    if not compact:
        # One pass over telemetry, instead of rescanning the same history for each
        # configured model. This matters for relays that expose hundreds of models.
        task_rows_by_model: dict[tuple[str, str], dict[str, list[Mapping[str, Any]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for row in rows:
            task_rows_by_model[_model_key(row)][
                str(row.get("task_profile") or "unknown")
            ].append(row)

        max_alpha = 0.52
        if selected_policy is not None:
            routing = selected_policy.execution.routing
            max_alpha = max(
                routing.adaptive.speed_alpha_min,
                min(
                    routing.adaptive.speed_alpha_max,
                    routing.adaptive.speed_alpha_base
                    + routing.adaptive.speed_alpha_speed_weight * float(routing.speed),
                ),
            )
        for provider in config.providers:
            for model in provider.models:
                quality, static_speed, economy, _reasons = _model_priors(model)
                binding = execution_binding(provider, model)
                evidence = snapshot.for_model(provider.id, model.model_id, binding=binding)
                effective_speed = blend_speed(
                    static_speed, evidence, max_alpha=max_alpha, profile=adaptive_profile
                )
                task_rows = task_rows_by_model.get((provider.id, model.model_id), {})
                task_profiles = [
                    {
                        "id": task,
                        "label": task_profile_label(task),
                        "samples": len(items),
                        "success_rate": _rate(items),
                    }
                    for task, items in sorted(task_rows.items(), key=lambda item: (-len(item[1]), item[0]))
                    if task not in {"", "concrete", "unknown"}
                ]
                model_profiles.append({
                    "provider_id": provider.id,
                    "provider_name": provider.name,
                    "model": model.model_id,
                    "name": model.name,
                    "tiers": list(model_tiers(model)),
                    "samples": evidence.samples,
                    "evidence_basis": "first_lead_adapter_availability" if binding else "legacy_turn_observations",
                    "confidence": evidence.confidence,
                    "confidence_label": _confidence_zh(evidence.confidence),
                    "success_rate": evidence.success_rate,
                    "reliability": evidence.reliability,
                    "median_ttft_ms": evidence.median_ttft_ms,
                    "median_total_ms": evidence.median_total_ms,
                    "static": {
                        "quality": quality,
                        "speed": static_speed,
                        "economy": economy,
                    },
                    "runtime": {
                        "speed": evidence.runtime_speed,
                        "reliability": evidence.reliability if evidence.samples else None,
                    },
                    "effective": {
                        "quality": quality,
                        "speed": effective_speed,
                        "economy": economy,
                        "reliability": evidence.reliability,
                    },
                    "routing_source": str(getattr(model, "routing_source", "unknown") or "unknown"),
                    "routing_confidence": str(getattr(model, "routing_confidence", "unknown") or "unknown"),
                    "task_profiles": task_profiles[:6],
                })

    policy_cards: list[dict[str, Any]] = []
    # The user-visible "last task features" must describe a retained,
    # completed request, not a transient router event that may already have
    # rolled out of the trace window or survived a request-history clear.
    recent_routes: list[dict[str, Any]] = []
    for row in reversed(rows):
        raw_signals = row.get("route_signals")
        if not isinstance(raw_signals, dict) or not raw_signals:
            continue  # Old schema v4 turns have no durable feature vector.
        pack_id, policy_id = _telemetry_policy(row)
        if not pack_id or not policy_id:
            continue
        signals = {
            key: max(0.0, min(1.0, float(raw_signals[key])))
            for key in (
                "complexity", "breadth", "parallelizability", "risk",
                "tool_intensity", "write_intensity", "context_demand",
                "verification_value", "latency_sensitivity",
            ) if isinstance(raw_signals.get(key), (int, float))
        }
        if not signals:
            continue
        model_id = str(row.get("served_model") or "")
        provider_id = str(row.get("provider_id") or "")
        diagnostic = row.get("route_diagnostics") if not compact else {}
        diagnostic = diagnostic if isinstance(diagnostic, dict) else {}
        recent_routes.append({
            "timestamp": float(row.get("timestamp") or 0.0),
            "pack": pack_id, "policy": policy_id,
            "policy_label": policy_id.title() + " Type",
            "provider_id": provider_id, "model": model_id,
            "model_name": model_names.get((provider_id, model_id), model_id),
            "task_profile": str(row.get("task_profile") or "unknown"),
            "task_profile_label": task_profile_label(str(row.get("task_profile") or "unknown")),
            "complexity": signals.get("complexity"),
            "signals": signals,
            "score": float(row.get("routing_score") or 0.0),
            "runtime_confidence": str(row.get("routing_confidence") or "none"),
            "outcome": str(row.get("outcome") or ""),
            "reasons": list(diagnostic.get("reasons") or []),
            "candidates": list(diagnostic.get("candidates") or []),
            "diagnostics": diagnostic,
        })
        if len(recent_routes) >= 40:
            break
    if pack is not None:
        for policy in pack.policies:
            policy_rows = [row for row in rows if _telemetry_policy(row) == (pack.id, policy.id)]
            recent = next((row for row in recent_routes if row.get("pack") == pack.id and row.get("policy") == policy.id), None)
            # A relay and an official provider may expose the same model ID.
            # Count concrete provider/model pairs, not model labels alone.
            model_counts = Counter(
                _model_key(row) for row in policy_rows
                if all(_model_key(row))
            )
            routing = policy.execution.routing
            provider_calls = _trace_mode_observations(
                trace_rows, durable_rows, pack_id=pack.id, policy_id=policy.id,
                model_names=model_names, now=now, window_hours=60,
            )
            # Both sources are real observations. Keep the newest feature
            # vector; an old TurnTelemetry must not hide a newer trace route.
            latest_route = recent
            trace_route = provider_calls.get("last_route")
            if trace_route is not None and (
                latest_route is None or
                float(trace_route.get("timestamp") or 0) > float(latest_route.get("timestamp") or 0)
            ):
                latest_route = trace_route
            policy_cards.append({
                "id": policy.id,
                "display_name": policy.display_name,
                "localized_name": policy.localized_name,
                "short_description": policy.short_description,
                "description": policy.description,
                "turns": len(policy_rows),
                "success_rate": _rate(policy_rows),
                "median_ttft_ms": _median([
                    float(row.get("first_visible_ms") or -1) for row in policy_rows
                    if row.get("first_visible_basis") == "acp_reply_enqueued"
                ]),
                "median_total_ms": _median([float(row.get("total_ms") or -1) for row in policy_rows]),
                "tier_pool": str(routing.primary_tier_pool or routing.tier_pool or "any"),
                "tier_fallback": str(routing.tier_fallback or "capability"),
                "weights": {
                    "quality": float(routing.quality),
                    "speed": float(routing.speed),
                    "economy": float(routing.economy),
                },
                "thinking_auto": str(policy.execution.auto_reasoning.thinking),
                "effort_auto": str(policy.execution.auto_reasoning.effort),
                "collaboration": str(policy.execution.collaboration),
                "sticky": bool(policy.execution.sticky),
                "max_agents": int(policy.execution.orchestration.max_agents),
                "max_parallel": int(policy.execution.orchestration.max_parallel),
                "worker_mode": str(policy.execution.orchestration.worker_mode),
                "lightweight_single_pass": bool(policy.execution.orchestration.lightweight_single_pass),
                "worker_tier_pool": str(policy.execution.orchestration.worker_tier_pool),
                "single_writer": bool(policy.execution.orchestration.single_writer),
                "secondary_enabled": policy.execution.secondary is not None,
                "secondary_always": bool(policy.execution.secondary and policy.execution.secondary.trigger.always),
                "top_models": [
                    {"provider_id": provider_id, "model": model_id, "turns": count}
                    for (provider_id, model_id), count in model_counts.most_common(4)
                ],
                "recent_usage": {
                    **_recent_policy_usage(
                        rows,
                        pack_id=pack.id,
                        policy_id=policy.id,
                        model_names=model_names,
                        now=now,
                        window_hours=60,
                        compact=compact,
                    ),
                    **_durable_mode_evidence(
                        rows, durable_rows, pack_id=pack.id,
                        policy_id=policy.id, now=now, window_hours=60,
                    ),
                    "provider_calls": {key: value for key, value in provider_calls.items() if key != "last_route"},
                },
                "last_route": latest_route,
            })

    routed_rows = [row for row in rows if _telemetry_policy(row) != ("", "")]
    task_profiles = []
    if not compact:
        routed_by_task: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for row in routed_rows:
            routed_by_task[str(row.get("task_profile") or "unknown")].append(row)
        task_counts = Counter({key: len(items) for key, items in routed_by_task.items()})
        for task, count in task_counts.most_common():
            items = routed_by_task[task]
            task_profiles.append({
                "id": task,
                "label": task_profile_label(task),
                "turns": count,
                "success_rate": _rate(items),
            })

    oldest = min((float(row.get("timestamp") or now) for row in rows), default=now)
    window_days = min(30.0, max(0.0, (now - oldest) / 86400.0))
    confidence_counts = Counter(profile["confidence"] for profile in model_profiles if profile["samples"])
    observed_models = snapshot.observed_models if snapshot is not None else len({
        _model_key(row) for row in routed_rows if all(_model_key(row))
    })
    state = "ready" if len(routed_rows) >= 30 and observed_models >= 2 else ("learning" if routed_rows else "waiting")
    return {
        "schema_version": 1,
        "generated_at": now,
        "pack": pack.id if pack is not None else config.mode_pack,
        "pack_label": pack.short_name if pack is not None else config.mode_pack,
        "adaptive": {
            "enabled": True,
            "strategy": "telemetry_blend",
            "router_model": False,
            "state": state,
            "learned_turns": len(routed_rows),
            "observed_models": observed_models,
            "telemetry_turns": len(rows),
            "window_days": round(window_days, 1),
            "confidence": dict(confidence_counts),
            "signals": ["recent_latency", "success_reliability", "task_profile"],
            "non_adaptive": ["quality_prior", "economy_prior"],
            "policy_driven": True,
            "active_policy": selected_policy.id if selected_policy is not None else "",
            "history_limit": adaptive_profile.history_limit if adaptive_profile is not None else limit,
            "half_life_days": adaptive_profile.half_life_days if adaptive_profile is not None else None,
        },
        "policies": policy_cards,
        "models": sorted(model_profiles, key=lambda row: (-int(row["samples"]), row["provider_name"], row["name"])),
        "task_profiles": task_profiles,
        "recent_routes": recent_routes[:20],
    }
