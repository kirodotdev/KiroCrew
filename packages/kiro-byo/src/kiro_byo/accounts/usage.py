"""Recent completed provider-round facts, not a complete financial ledger.

Reuse the retained runtime trace instead of inventing totals or attributing a
multi-provider turn's aggregate tokens to its final provider. No new disk writes.
"""
from __future__ import annotations

from ..providers.usage_receipt import TOKEN_FIELDS, TRACE_FLAGS, _count, _stamp, usage_receipt, merge_receipt


def project_recent_usage(rows, provider_ids, *, include_coverage=False):
    ids = set(provider_ids)
    output = {}
    for row in rows:
        event = row.get('event')
        if event not in ('provider.round.completed', 'agent.subagent.provider_completed',
                         'model.route.ai_decision', 'account.auxiliary.completed'):
            continue
        data = row.get('data')
        if isinstance(data, dict) and event == 'model.route.ai_decision':
            # The selected execution provider is NOT the decision model provider.
            if data.get('judge_returned') is not True:
                continue
            data = {**data, 'provider_id': data.get('judge_provider')}
        if not isinstance(data, dict) or not isinstance(data.get('provider_id'),str) or data.get('provider_id') not in ids:
            continue
        p = data['provider_id']
        out = output.setdefault(p, {'completed_rounds': 0, 'source': 'retained_trace'})
        out['completed_rounds'] += 1
        for k, flag in [('input_tokens', None), ('output_tokens', None), ('cached_tokens','cached_tokens_reported'), ('cache_write_tokens','cache_write_tokens_reported'), ('reasoning_tokens','reasoning_tokens_reported')]:
            n = data.get(k)
            if type(n) is not int or n < 0 or (n == 0 and (not flag or data.get(flag) is not True)):
                continue
            out[k] = out.get(k,0) + n
            if include_coverage:
                reported = out.setdefault('reported_rounds', {})
                reported[k] = reported.get(k, 0) + 1
        stamp = row.get('timestamp')
        if type(stamp) in (int,float) and 0 < stamp < 1e12:
            out['from'] = min(out.get('from',stamp),stamp)
            out['to'] = max(out.get('to',stamp),stamp)
    return output


def recent_usage_payload(rows, provider_ids, *, recording_enabled=True):
    """Stable per-provider contract, including providers without retained events.

    Missing token fields stay absent; the frontend renders them as unknown.
    A zero count is only a statement about the retained trace, not billing.
    """
    ids = [p for p in provider_ids if isinstance(p, str) and p]
    observed = project_recent_usage(rows, ids, include_coverage=True)
    return {p: {**observed.get(p, {"completed_rounds": 0, "source": "retained_trace"}),
                "recording_enabled": recording_enabled} for p in ids}


# Turn receipts and short-lived trace events describe the same calls. The
# shared projection below never joins by model name or proximity in time.
TURN_FLAGS = {"cached_tokens": "cache_usage_reported", "cache_write_tokens": "cache_write_usage_reported", "reasoning_tokens": "reasoning_usage_reported"}


def _turn_receipt(row, count):
    """Historical aggregate, only used after the caller proves attribution."""
    result = {"completed_rounds": count, "reported_rounds": {}}
    for k in TOKEN_FIELDS:
        n = row.get(k)
        if type(n) is int and 0 <= n <= 10**12 and (n > 0 or row.get(TURN_FLAGS.get(k, "")) is True):
            result[k] = n
            # An aggregate proves at least one observation, not every round.
            result["reported_rounds"][k] = 1
    from ..providers.base import cache_observation
    eligible, read = cache_observation({**row, "cached_tokens_reported": row.get("cache_usage_reported", False)})
    result.update(cache_observed_input_tokens=eligible, cache_observed_read_tokens=read)
    for k, value in (("from", row.get("started_at") or row.get("timestamp")), ("to", row.get("completed_at") or row.get("timestamp"))):
        if _stamp(value) is not None:
            result[k] = value
    return result


def _event_fact(row):
    event, data = row.get("event"), row.get("data")
    if not isinstance(data, dict):
        return None
    if event == "model.route.ai_decision":
        if data.get("judge_returned") is not True:
            return None
        p = data.get("judge_provider")
        suffix = ":decision"
    elif event in ("provider.round.completed", "agent.subagent.provider_completed", "account.auxiliary.completed"):
        p, suffix = data.get("provider_id"), ""
    else:
        return None
    if not isinstance(p, str) or not p:
        return None
    tid = row.get("turn_id")
    tid = tid + suffix if isinstance(tid, str) and tid else ""
    # Compaction does not enter the parent turn's token aggregate.
    separate = event == "account.auxiliary.completed" and data.get("role") == "compaction"
    result = usage_receipt(data)
    stamp = _stamp(row.get("timestamp"))
    if stamp is not None:
        result["from"] = _stamp(data.get("started_at")) or stamp
        result["to"] = _stamp(data.get("completed_at")) or stamp
    return tid, p, result, separate, event


def retained_usage_projection(turns, trace_rows):
    """One read-only accounting view for Records and Accounts.

    A durable Turn receipt wins over correlated trace copies. Historical turns
    with complete single-provider direct-call evidence may restore aged-out
    trace facts. Unattributable positive counters remain explicit, never
    assigned to the final model. Trace-only auxiliary and in-flight receipts
    are included once; no extra journal or user content is needed.
    """
    providers, unassigned, grouped = {}, {}, {}
    no_child_graphs = set()
    def add(provider, fact):
        merge_receipt(providers.setdefault(provider, {}), fact)
    for row in trace_rows:
        if row.get("event") == "agent.plan.completed" and row.get("turn_id"):
            data = row.get("data") or {}
            agents = data.get("agents") if isinstance(data, dict) else None
            if (isinstance(agents, list) and agents and
                    all(isinstance(a, dict) and a.get("role") in ("lead", "review", "reviewer", "verifier") for a in agents)):
                no_child_graphs.add(row["turn_id"])
        item = _event_fact(row)
        if item is None:
            continue
        tid, provider, fact, separate, event = item
        if not tid or separate:
            add(provider, fact)
        else:
            grouped.setdefault(tid, []).append((provider, fact, event))
    seen = set()
    for row in turns:
        tid = row.get("turn_id")
        if tid and tid in seen:
            continue
        if tid:
            seen.add(tid)
        events = grouped.pop(tid, []) if tid else []
        p = row.get("provider_id")
        is_decision = row.get("request_source") == "form_decision" or row.get("selection_source") == "form_decision"
        snapshot = row.get("provider_usage")
        # New snapshots reflect returned calls actually accumulated into the
        # turn. Do not overwrite them with an incomplete trace window.
        if (isinstance(snapshot, dict) and snapshot and
                all(isinstance(k, str) and k and isinstance(v, dict) for k,v in snapshot.items())):
            facts = dict(snapshot)
            # Trace may contain a returned response that was not accumulated
            # into the Turn (e.g. rejected review). Use at most one aggregate
            # per provider per correlated Turn; never add overlapping copies.
            traced = {}
            for ep, fact, _ in events:
                merge_receipt(traced.setdefault(ep, {}), fact)
            for ep, fact in traced.items():
                existing = facts.get(ep)
                if existing is None or _count(fact.get("completed_rounds")) > _count(existing.get("completed_rounds")):
                    facts[ep] = fact
        elif is_decision and isinstance(p, str) and p and (row.get("decision_returned") is True or row.get("outcome") == "success" or any(_count(row.get(k)) for k in TOKEN_FIELDS)):
            facts = {p: _turn_receipt(row, 1)}
            if events:
                facts = {}
                for ep, fact, _ in events:
                    merge_receipt(facts.setdefault(ep, {}), fact)
                # The decision Turn has the exact same invocation interval.
                if p in facts:
                    facts[p]["from"] = row.get("started_at") or facts[p].get("from")
                    facts[p]["to"] = row.get("completed_at") or facts[p].get("to")
        else:
            calls = row.get("reasoning_calls")
            direct = _count(row.get("direct_usage_rounds"))
            complete = (direct > 0 and isinstance(calls, list) and len(calls) == direct == row.get("reasoning_call_count")
                        and all(isinstance(c, dict) and c.get("provider_id") == p for c in calls))
            # The retained direct input must explain the whole input; child
            # contributions and contradictory deployment evidence forbid an
            # aggregate fallback. No inferred cross-provider assignments.
            single = (isinstance(p, str) and bool(p) and complete
                      and _count(row.get("direct_input_observations")) == direct
                      and _count(row.get("direct_input_tokens")) == _count(row.get("input_tokens")) > 0
                      and not _count(row.get("child_input_tokens"))
                      and all(ep == p and kind != "agent.subagent.provider_completed" for ep, _, kind in events))
            if single and sum(f["completed_rounds"] for _,f,_ in events) < direct:
                facts = {p: _turn_receipt(row, direct)}
                # Historical child aggregates only track *positive* input.
                # Recover direct input and count with certainty. Recover the
                # other aggregate counters only when no separate child graph
                # can have contributed, or the recorded plan proves no child
                # was executed. Otherwise keep those counters unassigned.
                no_child = (row.get("mode_type") in (None, "", "concrete", "sky")
                            or row.get("agent_join_status") == "not_observed"
                            or tid in no_child_graphs
                            or row.get("child_input_tokens") == 0)
                if not no_child:
                    # Direct input is independently measured. Preserve any
                    # actual retained per-round counters, not a guessed split.
                    restored = facts[p]
                    for key in TOKEN_FIELDS[1:]:
                        restored.pop(key, None)
                        restored["reported_rounds"].pop(key, None)
                    restored.pop("cache_observed_input_tokens", None)
                    restored.pop("cache_observed_read_tokens", None)
                    known = {}
                    for ep, event_fact, _ in events:
                        merge_receipt(known, event_fact)
                    for key in TOKEN_FIELDS[1:]:
                        if key in known:
                            restored[key] = known[key]
                            restored["reported_rounds"][key] = known["reported_rounds"].get(key, 0)
                    for key in ("cache_observed_input_tokens", "cache_observed_read_tokens"):
                        if key in known:
                            restored[key] = known[key]
            else:
                facts = {}
                for ep, fact, _ in events:
                    merge_receipt(facts.setdefault(ep, {}), fact)
        attributed = {}
        for ep, fact in facts.items():
            # New receipts are timed at actual completion; old aggregated
            # receipts may only know the enclosing Turn interval.
            fact = dict(fact)
            if not _stamp(fact.get("from")):
                fact["from"] = row.get("started_at") or row.get("timestamp")
            if not _stamp(fact.get("to")):
                fact["to"] = row.get("completed_at") or row.get("timestamp")
            add(ep, fact)
            merge_receipt(attributed, fact)
        residual = {}
        for k in TOKEN_FIELDS:
            difference = _count(row.get(k)) - _count(attributed.get(k))
            if difference > 0:
                residual[k] = difference
        if residual:
            residual["reported_rounds"] = {k: 1 for k in TOKEN_FIELDS if k in residual}
            whole = _turn_receipt(row, 0)
            eligible = _count(whole.get("cache_observed_input_tokens")) - _count(attributed.get("cache_observed_input_tokens"))
            read = _count(whole.get("cache_observed_read_tokens")) - _count(attributed.get("cache_observed_read_tokens"))
            if 0 <= read <= eligible:
                residual.update(cache_observed_input_tokens=eligible, cache_observed_read_tokens=read)
            merge_receipt(unassigned, residual)
            unassigned["turns"] = unassigned.get("turns", 0) + 1
    for events in grouped.values():
        for p, fact, _ in events:
            add(p, fact)
    total = {}
    for fact in providers.values():
        merge_receipt(total, fact)
    merge_receipt(total, unassigned)
    total["unassigned"] = unassigned
    total["cache_read_token_share"] = (total.get("cache_observed_read_tokens", 0) / total["cache_observed_input_tokens"] if 0 <= total.get("cache_observed_read_tokens", 0) <= total.get("cache_observed_input_tokens", 0) and total.get("cache_observed_input_tokens", 0) > 0 else None)
    return {"providers": providers, "total": total, "source": "retained_records"}


def local_usage_snapshot(provider_ids=None, *, turns=None, trace_rows=None, recording_enabled=None):
    from ..diagnostics.runtime_trace import RuntimeTraceStore
    from ..diagnostics.telemetry import TurnTelemetryStore
    from ..diagnostics.record_revision import records_revision_snapshot
    trace, telemetry = RuntimeTraceStore(), TurnTelemetryStore()
    before = records_revision_snapshot()["revision"]
    turns = telemetry.recent(telemetry.max_records) if turns is None else turns
    trace_rows = trace.retained_snapshot() if trace_rows is None else trace_rows
    projection = retained_usage_projection(turns, trace_rows)
    # Trace off does not mean the separate metadata-only Turn ledger is off.
    # Existing retained receipts remain usable; do not invent fresh usage.
    enabled = trace.mode != "off" if recording_enabled is None else recording_enabled
    after = records_revision_snapshot()["revision"]
    usage = {}
    for p in (projection["providers"] if provider_ids is None else provider_ids):
        if not isinstance(p, str) or not p:
            continue
        fact = projection["providers"].get(p, {"completed_rounds": 0})
        usage[p] = {**fact, "source": projection["source"], "recording_enabled": enabled,
                    "unassigned_turns": projection["total"]["unassigned"].get("turns", 0)}
    return {"usage": usage, "total": projection["total"], "recording_enabled": enabled, "revision": before if before != after else after,
            "unstable": before != after or after == "unavailable"}
