"""The Telemetry spend breakdown as ``usage_cost.cost_breakdown`` computed it before the per-day
partials: one pass over the raw token rows for every view.

A frozen copy of that function (comments and docstring dropped), kept so a test can hold the
partial-merging implementation to the same output over the same rows. Only the shard list (the
module's ``SHARDS``) and the result cache (none) differ from the original. Do not change it to
follow the implementation: a difference between the two is a finding in the implementation.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Iterator

from kiro_crew import model_registry
from kiro_crew.dashboard.handlers.usage_cost import (
    _COMPACTION_DROP_PCT,
    _COMPACTION_PCT,
    _COST_MIN_GROWTH_TURNS,
    _COST_TOP_CONVOS,
    _billed,
    _per_turn,
    _purpose_of,
    _skip_spend_row,
    _slot_spend,
    rank_spend,
)
from kiro_crew.dashboard.handlers.usage_spend import _finite_number
from kiro_crew.dashboard.handlers.usage_store import (
    NAVIGABLE_CATEGORY,
    SPEND_WINDOW_DAYS,
    _coerce_int,
    _parse_row_ts,
    is_session_slot,
    session_category,
    usage_channel_of,
)
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.messaging.link import telemetry_channel_of

#: The shards one call reads, oldest day first; the test sets it.
SHARDS: list[Path] = []


def reference_cost_breakdown(
    days: float = SPEND_WINDOW_DAYS,
    until: float | None = None,
    spend_field: str | None = None,
) -> dict[str, Any]:
    now = time.time()
    anchor = now if until is None else until
    upper = math.inf if until is None else until
    cutoff = anchor - (days * 86400)
    prior_cutoff = anchor - (2 * days * 86400)

    shard_paths = list(SHARDS)
    from kiro_crew.dashboard.handlers.telemetry_spend_advice import (
        HIGH_CONTEXT_TOKENS,
        spend_advice,
    )
    from kiro_crew.dashboard.handlers.telemetry_subagent_credits import subagent_credit_parts

    def _blank() -> dict[str, Any]:
        return {"credits": 0.0, "turns": 0}

    cur_tot, prev_tot = _blank(), _blank()
    by_model: dict[str, dict[str, Any]] = {}
    by_channel: dict[str, dict[str, Any]] = {}
    prev_model: dict[str, float] = {}
    prev_channel: dict[str, float] = {}
    bands: dict[int, list[float]] = {}
    convos: dict[str, dict[str, Any]] = {}
    by_category: dict[str, dict[str, Any]] = {}
    prev_category: dict[str, float] = {}
    by_purpose: dict[str, dict[str, Any]] = {}
    prev_purpose: dict[str, float] = {}
    prev_slot: dict[str, float] = {}
    prev_transcript: dict[str, str] = {}
    no_slot = _blank()
    priciest: dict[str, Any] = {"credits": 0.0, "slot": "", "ts": ""}
    high_context = 0.0

    def _window_rows() -> Iterator[tuple[dict[str, Any], str, float]]:
        """Each token row stamped inside the window or the one before it."""
        for shard_path in shard_paths:
            try:
                with shard_path.open("rb") as fh:
                    for line in bounded_records(fh, shard_path, label="usage"):
                        try:
                            obj = json.loads(line)
                        except (ValueError, RecursionError):  # past the nesting limit
                            continue
                        if not isinstance(obj, dict) or obj.get("_type") != "tokens":
                            continue
                        ts_raw = str(obj.get("ts") or "")
                        ts_epoch = _parse_row_ts(ts_raw)
                        if ts_epoch is None or ts_epoch < prior_cutoff or ts_epoch >= upper:
                            continue
                        yield obj, ts_raw, ts_epoch
            except (OSError, UnicodeDecodeError):
                continue

    mixed = False
    if spend_field is not None:
        field = spend_field
    else:
        saw_credits = saw_cost = False
        for obj, _ts_raw, ts_epoch in _window_rows():
            row_slot = str(obj.get("slot") or "")
            if ts_epoch < cutoff or (row_slot and not is_session_slot(row_slot)):
                continue
            saw_credits = saw_credits or _billed(obj, "credits")
            saw_cost = saw_cost or _billed(obj, "cost")
            if saw_credits and saw_cost:
                break
        field = "cost" if saw_cost and not saw_credits else "credits"
        mixed = saw_credits and saw_cost
    unit = "usd" if field == "cost" else "credits"
    split = mixed or spend_field is not None
    places = 4 if unit == "usd" else 1
    for obj, ts_raw, ts_epoch in _window_rows():
        if _skip_spend_row(obj, field, split):
            continue
        raw_credits = obj.get(field)
        credits = 0.0 if not raw_credits else _finite_number(raw_credits)
        if credits is None:
            continue
        model = (
            model_registry.canonicalize_for_provider(
                str(obj.get("model") or ""), str(obj.get("provider") or "")
            )
            or "unknown"
        )
        slot = str(obj.get("slot") or "")

        if slot and not is_session_slot(slot):
            continue
        app_raw = obj.get("app")
        app = app_raw if isinstance(app_raw, str) else ""
        agent_raw = obj.get("agent")
        ch = usage_channel_of(slot, agent_raw if isinstance(agent_raw, str) else "")

        if ts_epoch < cutoff:
            prev_tot["credits"] += credits
            prev_tot["turns"] = int(prev_tot["turns"]) + 1
            prev_model[model] = prev_model.get(model, 0.0) + credits
            prev_channel[ch] = prev_channel.get(ch, 0.0) + credits
            cat = session_category(slot, app)
            prev_category[cat] = prev_category.get(cat, 0.0) + credits
            purpose = _purpose_of(obj, slot)
            prev_purpose[purpose] = prev_purpose.get(purpose, 0.0) + credits
            prev_slot[slot] = prev_slot.get(slot, 0.0) + credits
            if slot and obj.get("transcript"):
                prev_transcript[slot] = str(obj["transcript"])
            continue

        cur_tot["credits"] += credits
        cur_tot["turns"] = int(cur_tot["turns"]) + 1
        if credits > float(priciest["credits"]):
            priciest = {"credits": credits, "slot": slot, "ts": ts_raw}

        for bucket, name in (
            (by_model, model),
            (by_channel, ch),
            (by_category, session_category(slot, app)),
            (by_purpose, _purpose_of(obj, slot)),
        ):
            e = bucket.setdefault(name, {"name": name, "credits": 0.0, "turns": 0})
            e["credits"] = float(e["credits"]) + credits
            e["turns"] = int(e["turns"]) + 1

        used = _coerce_int(obj.get("context_used"))
        if used > 0 and credits > 0:
            bands.setdefault(min(used // 200_000, 5), []).append(credits)
            if used >= HIGH_CONTEXT_TOKENS:
                high_context += credits

        if slot:
            c = convos.setdefault(
                slot,
                {
                    "slot": slot,
                    "credits": 0.0,
                    "turns": 0,
                    "peak_pct": 0.0,
                    "first_ts": ts_epoch,
                    "last_ts": ts_epoch,
                    "_occ": [],
                    "transcript": "",
                    "app": "",
                },
            )
            if app:
                c["app"] = app
            if obj.get("transcript"):
                c["transcript"] = str(obj["transcript"])
            c["credits"] = float(c["credits"]) + credits
            c["turns"] = int(c["turns"]) + 1
            c["first_ts"] = min(float(c["first_ts"]), ts_epoch)
            c["last_ts"] = max(float(c["last_ts"]), ts_epoch)
            window = _coerce_int(obj.get("context_window"))
            if used > 0 and window > 0:
                pct = used / window * 100.0
                c["peak_pct"] = max(float(c["peak_pct"]), pct)
                c["_occ"].append((ts_epoch, pct))
        else:
            no_slot["credits"] += credits
            no_slot["turns"] = int(no_slot["turns"]) + 1

    def _store(result: dict[str, Any]) -> dict[str, Any]:
        if mixed:
            result["usd"] = reference_cost_breakdown(days, until, spend_field="cost")
        return result

    total = float(cur_tot["credits"])

    def _rank(
        bucket: dict[str, dict[str, Any]], deltas: dict[str, float] | None
    ) -> list[dict[str, Any]]:
        return rank_spend(bucket, deltas, total, places)

    slot_current: dict[str, dict[str, Any]] = dict(convos)
    if int(no_slot["turns"]):
        slot_current[""] = no_slot

    band_rows = []
    for idx in sorted(bands):
        vals = bands[idx]
        lo = idx * 200_000
        band_rows.append(
            {
                "label": f"{lo // 1000}k–{(lo + 200_000) // 1000}k" if idx < 5 else "1M+",
                "turns": len(vals),
                "mean_credits": round(sum(vals) / len(vals), places),
            }
        )

    ranked = sorted(convos, key=lambda s: -float(convos[s]["credits"]))
    parts, priming = subagent_credit_parts(ranked) if field == "credits" else ({}, False)
    reported_parts = [part for part in parts.values() if part is not None]
    subagent_total = round(sum(reported_parts), places) if reported_parts else None

    convo_rows = []
    transcripts: dict[str, str] = {}
    for c in sorted(convos.values(), key=lambda x: -float(x["credits"]))[:_COST_TOP_CONVOS]:
        if c["transcript"]:
            transcripts[c["slot"]] = c["transcript"]
        occ = sorted(c.pop("_occ"))
        growth: float | None = None
        to_90: int | None = None
        seg = occ
        for i in range(1, len(occ)):
            if occ[i][1] < occ[i - 1][1] - _COMPACTION_DROP_PCT:
                seg = occ[i:]
        if len(seg) >= _COST_MIN_GROWTH_TURNS:
            rate = (seg[-1][1] - seg[0][1]) / (len(seg) - 1)
            if rate > 0:
                growth = round(rate, 2)
                remaining = _COMPACTION_PCT - seg[-1][1]
                to_90 = math.ceil(remaining / rate) if remaining > 0 else 0
        part = parts.get(c["slot"])
        convo_rows.append(
            {
                "slot": c["slot"],
                "category": session_category(c["slot"], c["app"]),
                "channel": telemetry_channel_of(c["slot"]),
                "credits": round(float(c["credits"]), places),
                "credits_subagents": None if part is None else round(part, places),
                "turns": int(c["turns"]),
                "peak_pct": round(float(c["peak_pct"]), 1),
                "span_days": round((float(c["last_ts"]) - float(c["first_ts"])) / 86400, 1),
                "first_ts": round(float(c["first_ts"]), 3),
                "growth_pct_per_turn": growth,
                "turns_to_compaction": to_90,
            }
        )

    prev_credits = float(prev_tot["credits"])
    advice = spend_advice(total, high_context, by_model)
    return _store(
        {
            "window_days": days,
            "unit": unit,
            "credits": round(total, places),
            "credits_subagents": subagent_total,
            "turns": int(cur_tot["turns"]),
            "per_turn": _per_turn(cur_tot, places),
            "prior_credits": round(prev_credits, places),
            "prior_turns": int(prev_tot["turns"]),
            "prior_per_turn": _per_turn(prev_tot, places),
            "delta_pct": (
                round((total - prev_credits) / prev_credits * 100, 0) if prev_credits > 0 else None
            ),
            "priciest": {
                "credits": round(float(priciest["credits"]), places),
                "slot": priciest["slot"],
                "ts": priciest["ts"],
            },
            "by_model": _rank(by_model, prev_model),
            "by_channel": _rank(by_channel, prev_channel),
            "by_category": _rank(by_category, prev_category),
            "by_purpose": _rank(by_purpose, prev_purpose),
            "slot_spend": _slot_spend(slot_current, prev_slot, prev_transcript),
            "context_bands": band_rows,
            "advice": advice,
            "conversations": convo_rows,
            "transcripts": transcripts,
            "conversation_count": len(convos),
            "navigable_category": NAVIGABLE_CATEGORY,
        }
    )
