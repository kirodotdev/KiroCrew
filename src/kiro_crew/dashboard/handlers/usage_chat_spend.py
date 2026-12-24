"""One chat's spend since its first turn, for the Spend section of the chat's side panel.

``GET /api/usage/chat-spend?slot=<key>`` reads the same per-turn usage rows the
Telemetry panel's Spend tab reads, filtered to one session key, with no reporting
window: every row since the chat's first turn counts, across resets, model switches
and compactions, because the rows are keyed by the session and not by the crew log
the chat is writing now. The per-row rules are the Spend tab's
(:func:`kiro_crew.dashboard.handlers.usage_cost.cost_breakdown`): the same unit
choice, the same non-finite guard, the same model canonicalisation and the same
purpose names, so a figure here matches the chat's Spend tab row over a window that
covers the whole chat.

Dashboard-only: an app caller is refused with a 404, SEL-audited, as the context
trace refuses one. This route has no row-ownership model to answer an app with.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from aiohttp import web

from kiro_crew import model_registry
from kiro_crew import sel as _sel_mod
from kiro_crew.dashboard.handlers.telemetry_subagent_credits import subagent_credit_parts
from kiro_crew.dashboard.handlers.usage_cost import (
    _COMPACTION_DROP_PCT,
    _purpose_of,
    rank_spend,
)
from kiro_crew.dashboard.handlers.usage_spend import _finite_number
from kiro_crew.dashboard.handlers.usage_store import _coerce_int, _parse_row_ts, _shards_in_window
from kiro_crew.jsonl_util import bounded_records

#: A dashboard chat key names the second it was opened: ``chat-<seq>-<epoch>``.
_CHAT_KEY_EPOCH_RE = re.compile(r"^chat-\d+-(\d{9,11})$")

#: How far back a key that names no start is read.
#: shortcut: a chat whose key carries no start epoch reads ten years of shards;
#: move to a per-slot index if a store ever holds enough days to make that slow.
_NO_START_DAYS = 3650.0

#: Longest ``slot`` value read. Real keys are well inside it (see
#: ``usage_cost._COST_SLOT_KEY_MAX_CHARS``); a longer one is refused.
_MAX_SLOT_CHARS = 256

#: The four token counts summed per turn, as the Usage page's token chart sums them.
_TOKEN_FIELDS = ("input", "output", "cache_create", "cache_read")


def _start_epoch(slot: str) -> float | None:
    """The second a dashboard chat was opened, read off its key, or ``None``."""
    match = _CHAT_KEY_EPOCH_RE.fullmatch(slot)
    return float(match.group(1)) if match else None


def _read_rows(slot: str, now: float) -> list[tuple[float, dict[str, Any]]]:
    """Every ``tokens`` row of *slot* since the chat opened, oldest first."""
    start = _start_epoch(slot)
    # One day before the key's second, so a host whose clock moved since does not
    # drop the first shard.
    days = (now - start) / 86400 + 1 if start is not None and start < now else _NO_START_DAYS
    timed: list[tuple[float, dict[str, Any]]] = []
    for shard_path in _shards_in_window(days):
        try:
            with shard_path.open("rb") as fh:
                for line in bounded_records(fh, shard_path, label="usage"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(obj, dict) or obj.get("_type") != "tokens":
                        continue
                    if str(obj.get("slot") or "") != slot:
                        continue
                    ts = _parse_row_ts(str(obj.get("ts") or ""))
                    if ts is None:
                        continue
                    timed.append((ts, obj))
        except (OSError, UnicodeDecodeError):
            continue
    timed.sort(key=lambda pair: pair[0])
    return timed


def _billed(obj: dict[str, Any], key: str) -> bool:
    value = _finite_number(obj.get(key))
    return value is not None and value > 0


def _add(bucket: dict[str, dict[str, Any]], name: str, credits: float) -> None:
    e = bucket.setdefault(name, {"name": name, "credits": 0.0, "turns": 0})
    e["credits"] = float(e["credits"]) + credits
    e["turns"] = int(e["turns"]) + 1


def chat_spend(slot: str, now: float | None = None) -> dict[str, Any]:
    """What *slot* has cost since its first turn, split by model, agent and purpose.

    ``unit`` is ``credits`` unless the chat's turns billed dollars and no credits,
    as the Spend tab decides it. A chat with both carries its dollar total under
    ``usd`` beside the credits view. ``tokens`` sums each count over every turn that
    reported one, and ``tokens_reported`` counts those turns, so a chat whose
    provider reported none reads as unmeasured rather than as zero.

    ``compactions`` counts the turns whose context was smaller than the turn
    before by more than ``_COMPACTION_DROP_PCT`` of the earlier turn's window, the
    drop ``cost_breakdown`` reads as a compaction. A reset that empties the context
    is counted too: the rows do not say which of the two shrank it.
    ``context_reported`` is how many turns reported their context.
    """
    now = time.time() if now is None else now
    rows = _read_rows(slot, now)
    saw_credits = any(_billed(obj, "credits") for _ts, obj in rows)
    saw_cost = any(_billed(obj, "cost") for _ts, obj in rows)
    field = "cost" if saw_cost and not saw_credits else "credits"
    other = "credits" if field == "cost" else "cost"
    mixed = saw_credits and saw_cost
    unit = "usd" if field == "cost" else "credits"
    places = 4 if unit == "usd" else 1

    total = 0.0
    turns = 0
    usd_total = 0.0
    usd_turns = 0
    by_model: dict[str, dict[str, Any]] = {}
    by_agent: dict[str, dict[str, Any]] = {}
    by_purpose: dict[str, dict[str, Any]] = {}
    tokens = dict.fromkeys(_TOKEN_FIELDS, 0)
    tokens_reported = 0
    compactions = 0
    context_reported = 0
    last_context: tuple[int, int] | None = None
    first_ts: float | None = None
    last_ts: float | None = None

    for ts, obj in rows:
        reported = [f for f in _TOKEN_FIELDS if _coerce_int(obj.get(f)) > 0]
        for f in reported:
            tokens[f] += _coerce_int(obj.get(f))
        tokens_reported += 1 if reported else 0
        purpose = _purpose_of(obj, slot)
        # A helper call carries the chat's key but not the chat's context, so only
        # the chat's own turns feed the compaction count.
        used = _coerce_int(obj.get("context_used"))
        window = _coerce_int(obj.get("context_window"))
        if purpose in ("turn", "automation") and used > 0 and window > 0:
            context_reported += 1
            if last_context is not None:
                prev_used, prev_window = last_context
                if prev_used - used > prev_window * _COMPACTION_DROP_PCT / 100:
                    compactions += 1
            last_context = (used, window)
        if mixed and _billed(obj, "cost"):
            cost = _finite_number(obj.get("cost"))
            usd_total += cost or 0.0
            usd_turns += 1
        # The Spend tab's admission rule: a turn billed only in the other unit is
        # that unit's, never a free turn in this one.
        if not _billed(obj, field) and _billed(obj, other):
            continue
        raw = obj.get(field)
        credits = 0.0 if not raw else _finite_number(raw)
        if credits is None:
            continue
        total += credits
        turns += 1
        first_ts = ts if first_ts is None else first_ts
        last_ts = ts
        model = (
            model_registry.canonicalize_for_provider(
                str(obj.get("model") or ""), str(obj.get("provider") or "")
            )
            or "unknown"
        )
        agent_raw = obj.get("agent")
        _add(by_model, model, credits)
        _add(by_agent, agent_raw if isinstance(agent_raw, str) else "", credits)
        _add(by_purpose, purpose, credits)

    part: float | None = None
    if field == "credits" and turns:
        parts, _priming = subagent_credit_parts([slot])
        part = parts.get(slot)

    return {
        "slot": slot,
        "unit": unit,
        "credits": round(total, places),
        "turns": turns,
        # What the chat's sub-agents spent, beside and never inside ``credits``;
        # None is "Not reported", never 0.
        "credits_subagents": None if part is None else round(part, places),
        "usd": {"credits": round(usd_total, 4), "turns": usd_turns} if mixed else None,
        "first_ts": None if first_ts is None else round(first_ts, 3),
        "last_ts": None if last_ts is None else round(last_ts, 3),
        "tokens": tokens,
        "tokens_reported": tokens_reported,
        "compactions": compactions,
        "context_reported": context_reported,
        "by_model": rank_spend(by_model, None, total, places),
        "by_agent": rank_spend(by_agent, None, total, places),
        "by_purpose": rank_spend(by_purpose, None, total, places),
    }


async def api_usage_chat_spend(request: web.Request) -> web.Response:
    """GET /api/usage/chat-spend?slot=<session key> -- one chat's spend, whole life."""
    request_app = str(request.get("app", "") or "")
    slot = (request.query.get("slot") or "").strip()
    if request_app:

        def _audit_denied() -> None:
            _sel_mod.sel().log_api_access(
                caller=request_app,
                operation="usage_chat_spend",
                outcome="denied",
                source="app_isolation",
                resources=f"slot={slot[:_MAX_SLOT_CHARS] or '(missing)'}",
                error="dashboard-only endpoint",
            )

        await asyncio.to_thread(_audit_denied)
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    if not slot:
        return web.json_response({"error": "slot is required", "code": "slot_required"}, status=400)
    if len(slot) > _MAX_SLOT_CHARS:
        return web.json_response({"error": "slot is too long", "code": "slot_invalid"}, status=400)
    return web.json_response(await asyncio.to_thread(chat_spend, slot))
