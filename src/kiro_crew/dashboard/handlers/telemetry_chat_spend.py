"""One chat's spend since its first turn, for the Spend section of the chat's side panel.

``GET /api/usage/chat-spend?slot=<key>`` reads the same per-turn usage rows the
Telemetry panel's Spend tab reads, filtered to one chat, with no reporting window:
every row since the chat's first turn counts, across resets, model switches and
compactions, because the rows are keyed by the session and not by the crew log the
chat is writing now. The per-row rules are the Spend tab's
(:func:`kiro_crew.dashboard.handlers.usage_cost.cost_breakdown`): the same unit
choice, the same billed-amount test, the same non-finite guard, the same model
canonicalisation and the same purpose names.

A dashboard tab linked to another session (a cron job's tab, a channel thread's
tab) writes its turns under that session's key, so the chat's rows are read under
both: the tab's own key and the ``linked_session_key`` the live slot carries.

Dashboard-only: an app caller is refused with a 404, SEL-audited, as the context
trace refuses one. This route has no row-ownership model to answer an app with.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable

from aiohttp import web

from kiro_crew import model_registry
from kiro_crew import sel as _sel_mod
from kiro_crew.dashboard.handlers.telemetry_subagent_credits import subagent_credit_parts

# Read through the usage facade: a module outside the usage family never imports
# an owner directly (test_usage_facade.py).
from kiro_crew.dashboard.handlers.usage import (
    _billed,
    _coerce_int,
    _finite_number,
    _purpose_of,
    _shards_in_window,
    rank_spend,
    spend_key_for_slot,
)
from kiro_crew.usage_rows import slot_rows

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


def _row_keys(slot: str, linked: str) -> Callable[[str], bool]:
    """Which row ``slot`` values belong to the tab *slot* linked to session *linked*.

    The tab's own key, and any row filed under the linked session
    (:func:`spend_key_for_slot`, the one rule that maps a row's key to a session
    key, so a ``dashboard:chat-…`` link takes the bare ``chat-…`` rows its chat
    wrote). A cron job's session is ``cron:<job>`` and each run writes
    ``cron:<job>:<run>``, every one shown in the job's tab, so a linked cron key also
    takes its runs.
    """
    cron_prefix = linked + ":" if linked.startswith("cron:") and linked.count(":") == 1 else ""

    def keep(key: str) -> bool:
        if key == slot:
            return True
        if not linked or not key:
            return False
        return spend_key_for_slot(key) == linked or bool(
            cron_prefix and key.startswith(cron_prefix)
        )

    return keep


def _amount(obj: dict[str, Any], key: str) -> float | None:
    """The row's *key* amount: 0 when absent, ``None`` when present but not a finite number."""
    raw = obj.get(key)
    return 0.0 if not raw else _finite_number(raw)


def _add(bucket: dict[str, dict[str, Any]], name: str, main: float, usd: float) -> None:
    e = bucket.setdefault(name, {"name": name, "credits": 0.0, "usd": 0.0, "turns": 0})
    e["credits"] = float(e["credits"]) + main
    e["usd"] = float(e["usd"]) + usd
    e["turns"] = int(e["turns"]) + 1


def _rank(
    bucket: dict[str, dict[str, Any]], total: float, places: int, mixed: bool
) -> list[dict[str, Any]]:
    rows = rank_spend(bucket, None, total, places)
    for row in rows:
        usd = row.pop("usd", 0.0)
        if mixed:
            row["usd"] = round(float(usd), 4)
    return rows


def chat_spend(slot: str, linked: str = "", now: float | None = None) -> dict[str, Any]:
    """What *slot* has cost since its first turn, split by model, agent and purpose.

    *linked* is the session the tab's turns run on when it is not the tab's own
    (``linked_session_key``); its rows count too.

    ``unit`` is ``credits`` unless the chat's turns billed dollars and no credits,
    as the Spend tab decides it. A chat billed in both is the credits view with its
    dollars beside it: ``usd`` holds the dollar total, and each split row carries its
    own ``usd`` amount, so every turn is counted once and every amount has a row.
    ``tokens`` sums each count over every turn that reported one, and
    ``tokens_reported`` counts those turns, so a chat whose provider reported none
    reads as unmeasured rather than as zero.

    ``subagents_pending`` is True while the sub-agent part is being read for the
    first time, so the caller asks again instead of showing it as not reported.
    """
    now = time.time() if now is None else now
    start = _start_epoch(slot)
    # One day before the key's second, so a host whose clock moved since does not
    # drop the first shard.
    days = (now - start) / 86400 + 1 if start is not None and start < now else _NO_START_DAYS
    rows = slot_rows(_row_keys(slot, linked), days, list_shards=_shards_in_window, now=now)
    saw_credits = any(_billed(obj, "credits") for _ts, obj in rows)
    saw_cost = any(_billed(obj, "cost") for _ts, obj in rows)
    unit = "usd" if saw_cost and not saw_credits else "credits"
    mixed = saw_credits and saw_cost
    places = 4 if unit == "usd" else 1

    total = 0.0
    usd_total = 0.0
    turns = 0
    by_model: dict[str, dict[str, Any]] = {}
    by_agent: dict[str, dict[str, Any]] = {}
    by_purpose: dict[str, dict[str, Any]] = {}
    tokens = dict.fromkeys(_TOKEN_FIELDS, 0)
    tokens_reported = 0
    # The row keys this chat's turns were filed under, the tab's own first: a
    # linked tab's sub-agents are in the crew log of the session it links to.
    matched: list[str] = [slot]

    for _ts, obj in rows:
        # Each unit is checked on its own, as each Spend tab view checks only its
        # own. A row with no finite amount in any unit the chat is read in is
        # dropped (it cannot be counted, and it is not a free turn); in a chat
        # billed in both, a bad amount in one unit costs only that amount.
        main_raw = _amount(obj, "cost" if unit == "usd" else "credits")
        usd_raw = _amount(obj, "cost") if mixed else 0.0
        if main_raw is None and not (mixed and _billed(obj, "cost")):
            continue
        main = main_raw or 0.0
        usd = usd_raw or 0.0
        reported = [f for f in _TOKEN_FIELDS if _coerce_int(obj.get(f)) > 0]
        for f in reported:
            tokens[f] += _coerce_int(obj.get(f))
        tokens_reported += 1 if reported else 0
        total += main
        usd_total += usd
        turns += 1
        model = (
            model_registry.canonicalize_for_provider(
                str(obj.get("model") or ""), str(obj.get("provider") or "")
            )
            or "unknown"
        )
        row_slot = str(obj.get("slot") or "")
        if row_slot not in matched:
            matched.append(row_slot)
        agent_raw = obj.get("agent")
        _add(by_model, model, main, usd)
        _add(by_agent, agent_raw if isinstance(agent_raw, str) else "", main, usd)
        _add(by_purpose, _purpose_of(obj, row_slot), main, usd)

    part: float | None = None
    pending = False
    if unit == "credits" and turns:
        parts, pending = subagent_credit_parts(matched)
        measured = [p for p in parts.values() if p is not None]
        part = sum(measured) if measured else None

    return {
        "slot": slot,
        "unit": unit,
        "credits": round(total, places),
        "turns": turns,
        # What the chat's sub-agents spent, beside and never inside ``credits``;
        # None is "Not reported", never 0.
        "credits_subagents": None if part is None else round(part, places),
        "subagents_pending": bool(pending and part is None),
        "usd": {"credits": round(usd_total, 4)} if mixed else None,
        "tokens": tokens,
        "tokens_reported": tokens_reported,
        "by_model": _rank(by_model, total, places, mixed),
        "by_agent": _rank(by_agent, total, places, mixed),
        "by_purpose": _rank(by_purpose, total, places, mixed),
    }


def _linked_session_key(request: web.Request, slot: str) -> str:
    """The session the live tab *slot* runs its turns on, when it is another one."""
    state = request.app.get("state")
    get_slot = getattr(state, "get_slot", None)
    if not callable(get_slot):
        return ""
    try:
        live = get_slot(slot)
    except Exception:  # noqa: BLE001 - an unreadable registry reads the tab's own rows
        return ""
    linked = getattr(live, "linked_session_key", "") if live is not None else ""
    return linked if isinstance(linked, str) and len(linked) <= _MAX_SLOT_CHARS else ""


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
    linked = _linked_session_key(request, slot)
    return web.json_response(await asyncio.to_thread(chat_spend, slot, linked))
