"""The Telemetry panel's spend breakdown: a window's credits by session, category and
model, against the preceding window.

An owner of :mod:`kiro_crew.dashboard.handlers.usage`: callers and tests import and
patch these names through that facade, which mirrors a patch into every module of the
family that holds the name.
"""

from __future__ import annotations

import contextlib
import heapq
import json
import math
import time
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from kiro_crew import model_registry
from kiro_crew.dashboard.handlers.usage_sessions import (
    _BACKGROUND_CALL_SURFACE_PREFIX,
)
from kiro_crew.dashboard.handlers.usage_spend import _finite_number
from kiro_crew.dashboard.handlers.usage_store import (
    NAVIGABLE_CATEGORY,
    SPEND_WINDOW_DAYS,
    _coerce_int,
    _parse_row_ts,
    _shards_in_window,
    is_session_slot,
    session_category,
    usage_channel_of,
    usage_day,
    usage_zone,
)
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.messaging.link import telemetry_channel_of

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.telemetry_spend_day_table import DayTable

_COST_CACHE: dict[str, Any] | None = None


_COST_CACHE_KEY: tuple[Any, ...] | None = None


_COST_CACHE_TS: float = 0.0


_COST_CACHE_TTL = 30.0


# A payload backstop, not a display choice: the panel polls every few seconds,
# so an account with thousands of sessions should not ship all of them on every
# refetch. The shown/total pair travels with the list either way, so truncation
# is stated rather than implied.
_COST_TOP_CONVOS = 500
# How many sessions ``slot_spend`` keeps for the folder roll-up, one key set
# shared by both periods. It rides the memoised payload, so it needs a count
# bound like every retained list. :func:`_slot_spend` applies it once the rows
# are read. Sessions past the cap are summed into ``unsorted``, so every credit
# is still counted, just not attributed to a folder.
_COST_SLOT_SPEND_CAP = 5000
#: Longest session key ``slot_spend`` retains. The count cap above bounds what
#: the cache holds only when each retained field is bounded too, and the key is
#: a field: a slot name reaches the token rows from the API. A longer key is
#: never kept; its spend goes to ``unsorted`` (counted in Unfiled, not
#: attributed). Generous by design and the same bound as
#: ``messaging/turn_ceiling.py``'s ``MAX_RETAINED_KEY_CHARS``: real keys are
#: ``chat-<n>-<ts>``, ``cron:<job>:<run>``, ``task-review-<token>`` or a surface
#: name plus provider ids, well inside it.
_COST_SLOT_KEY_MAX_CHARS = 256


# Below this, a per-turn growth slope is noise rather than a trend.
_COST_MIN_GROWTH_TURNS = 6


# Occupancy at which the runtime compacts, so the projection has a real target.
_COMPACTION_PCT = 90.0


# A turn-to-turn occupancy fall this large is a compaction, not measurement
# jitter, and so ends the segment a growth slope may be fitted on. Occupancy
# does drift down by a fraction of a point between turns (what counts toward
# `context_used` varies), which is why the threshold is not simply "any fall".
_COMPACTION_DROP_PCT = 1.0


def _purpose_of(obj: dict[str, Any], slot: str) -> str:
    """What a turn was for: a helper kind, ``automation``, ``turn`` or ``unknown``.

    The session key decides everything but the helper case, as it does for the
    channel: a historical row's ``surface`` can be wrong but non-empty, so only
    the ``bg:`` prefix, which only the background-call writers produce, is read
    from it. A ``bg:`` row is a helper whatever its slot, so the prefix is read
    before the slot is. The task after the prefix names the kind: a title is
    ``helper_title`` (``chat_title``, or a messaging ``<source>_auto_title``), a
    sidebar summary is ``helper_summary``, memory upkeep is ``helper_memory``,
    and every other helper call, and every row written before these task names
    were stamped, stays ``helper``.
    """
    surface = str(obj.get("surface") or "")
    if surface.startswith(_BACKGROUND_CALL_SURFACE_PREFIX):
        task = surface[len(_BACKGROUND_CALL_SURFACE_PREFIX) :]
        if task == "chat_title" or task.endswith("auto_title"):
            return "helper_title"
        if task == "session_summary":
            return "helper_summary"
        if task in ("consolidation", "skill_dedupe", "skill_merge"):
            return "helper_memory"
        return "helper"
    if not slot:
        return "unknown"
    return "automation" if session_category(slot) == "bg" else "turn"


def _billed(obj: dict[str, Any], key: str) -> bool:
    """Whether the token row *obj* billed a finite, positive amount in *key*."""
    value = _finite_number(obj.get(key))
    return value is not None and value > 0


def _skips(own_billed: bool, other_billed: bool, leave_unbilled: bool) -> bool:
    """:func:`_skip_spend_row`'s rule over whether the row billed each unit."""
    return not own_billed and (other_billed or leave_unbilled)


def _skip_spend_row(obj: dict[str, Any], field: str, split: bool) -> bool:
    """Exclude other-unit turns and leave unbilled split turns to the credits view."""
    other = "credits" if field == "cost" else "cost"
    return _skips(_billed(obj, field), _billed(obj, other), split and field == "cost")


def _per_turn(e: dict[str, Any], places: int = 1) -> float:
    t = int(e["turns"])
    return round(float(e["credits"]) / t, places) if t else 0.0


def rank_spend(
    bucket: dict[str, dict[str, Any]],
    deltas: dict[str, float] | None,
    total: float,
    places: int = 1,
) -> list[dict[str, Any]]:
    """Rank one spend grouping, largest first, with share and period delta.

    *bucket* maps a grouping key to ``{"name", "credits", "turns"}`` (plus any
    extra identity fields, which are copied through); *deltas* maps the same key
    to the preceding period's credits. The key and the displayed name differ only
    for folders, whose names are not unique, so the delta is looked up by key.
    *places* is the rounding of the amounts: one decimal for credits, more for
    dollars (see ``cost_breakdown``'s ``unit``). ``share_ratio`` is the row's
    credits over *total* before either is rounded, or None when *total* is 0: a part
    can round to the window's total, and only that ratio then says it is a part.
    ``share_pct`` is the same share as a percentage, to one decimal.
    """
    out = []
    for key, e in sorted(bucket.items(), key=lambda kv: -float(kv[1]["credits"])):
        row = {
            **{k: v for k, v in e.items() if k not in ("credits", "turns")},
            "name": e["name"],
            "credits": round(float(e["credits"]), places),
            "turns": int(e["turns"]),
            "per_turn": _per_turn(e, places),
            "share_pct": round(float(e["credits"]) / total * 100, 1) if total else 0.0,
            "share_ratio": float(e["credits"]) / total if total else None,
        }
        if deltas is not None:
            was = deltas.get(key, 0.0)
            # A name with no prior spend has no percentage to report; the
            # frontend renders that as "new" rather than a fake infinity.
            row["delta_pct"] = (
                round((float(e["credits"]) - was) / was * 100, 0) if was > 0 else None
            )
        out.append(row)
    return out


def _slot_spend(
    current: dict[str, dict[str, Any]],
    prior: dict[str, float],
    prior_transcripts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Cut the per-session spend of one pass down to what the cache may hold.

    *current* maps a session key to its exact current-period ``credits`` and
    ``turns`` (``cost_breakdown``'s ``convos``, plus ``""`` for rows with no
    slot); *prior* maps a key to its exact prior-period credits. ONE key set
    serves both periods, so a kept session keeps its prior spend and its
    folder's delta compares like with like. The empty key is always kept: it is
    Unfiled whatever happens. Of the rest, a key longer than
    ``_COST_SLOT_KEY_MAX_CHARS`` is never kept, and the top
    ``_COST_SLOT_SPEND_CAP`` by current credits, then prior credits, then key,
    are. Every other session's credits, turns and prior credits are summed into
    ``unsorted``, so kept plus ``unsorted`` is every credit and turn.

    ``transcripts`` maps a kept key to the transcript its rows recorded, the
    current period's over *prior_transcripts*. One longer than
    ``_COST_SLOT_KEY_MAX_CHARS`` is not kept, and its key falls back to the
    key-shape rules.
    """
    ranked = heapq.nsmallest(
        _COST_SLOT_SPEND_CAP,
        (k for k in {*current, *prior} if k and len(k) <= _COST_SLOT_KEY_MAX_CHARS),
        key=lambda k: (
            -float(current[k]["credits"]) if k in current else 0.0,
            -prior.get(k, 0.0),
            k,
        ),
    )
    kept = {"", *ranked}
    unsorted: dict[str, Any] = {"credits": 0.0, "turns": 0, "prior_credits": 0.0}
    kept_current: dict[str, dict[str, Any]] = {}
    for k, e in current.items():
        if k in kept:
            kept_current[k] = {"credits": float(e["credits"]), "turns": int(e["turns"])}
        else:
            unsorted["credits"] += float(e["credits"])
            unsorted["turns"] += int(e["turns"])
    kept_prior: dict[str, float] = {}
    for k, credits in prior.items():
        if k in kept:
            kept_prior[k] = credits
        else:
            unsorted["prior_credits"] += credits
    recorded = dict(prior_transcripts or {})
    recorded.update(
        (k, str(e.get("transcript") or "")) for k, e in current.items() if e.get("transcript")
    )
    kept_transcripts = {
        k: t for k, t in recorded.items() if k and k in kept and len(t) <= _COST_SLOT_KEY_MAX_CHARS
    }
    return {
        "current": kept_current,
        "prior": kept_prior,
        "unsorted": unsorted,
        "transcripts": kept_transcripts,
    }


#: How a row counts in each mode, for :func:`_day_tables`: ``(field, split)`` of
#: :func:`_skip_spend_row`, in the order of the table's ``MODES``.
_MODE_RULES: tuple[tuple[str, bool], ...] = (("credits", False), ("cost", True), ("cost", False))


def _shard_rows(
    shard_path: Path, failed: list[Path] | None = None
) -> Iterator[tuple[dict[str, Any], str, float]]:
    """Each token row of the shard with a parseable stamp, in file order.

    A shard that cannot be read to its end yields the rows before the failure and is added
    to *failed*.
    """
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
                if ts_epoch is None:
                    continue
                yield obj, ts_raw, ts_epoch
    except (OSError, UnicodeDecodeError):
        if failed is not None:
            failed.append(shard_path)


def _day_tables(shard_path: Path, failed: list[Path]) -> Iterator[DayTable]:
    """The shard's rows that count in some mode, classified, as :class:`DayTable` chunks.

    What a row is (its model, channel, category, purpose, and what it adds in each unit) is
    decided here, once, so the pass that adds the window up never looks at a row again. A
    chunk is given once it holds ``CHUNK_ROWS`` rows, so a day is never held whole.
    """
    from kiro_crew.dashboard.handlers import telemetry_spend_day_table as day_table

    table = day_table.DayTable()
    # What one key decides is remembered for the shard, so a session's hundreds of turns
    # classify it once.
    is_session: dict[str, bool] = {}
    models: dict[tuple[str, str], str] = {}
    channels: dict[tuple[str, str], str] = {}
    categories: dict[tuple[str, str], str] = {}
    purposes: dict[tuple[str, str], str] = {}
    scanned = 0
    for obj, ts_raw, ts_epoch in _shard_rows(shard_path, failed):
        scanned += 1
        if scanned % day_table.CHUNK_ROWS == 0:
            # Whatever the rows held, the memos hold no more than a chunk's worth of keys.
            is_session.clear()
            models.clear()
            channels.clear()
            categories.clear()
            purposes.clear()
        slot = str(obj.get("slot") or "")
        # Dropped here, before ANY accumulator sees it, so every figure on the page is
        # computed over one population. A subagent is a fragment of another session's turn
        # rather than a session, and it carries no field pointing back at the session that
        # spawned it, so it can be neither listed nor attributed. Filtering at the grouping
        # step instead would leave it in the totals and force a reconciling footnote for
        # money with no row.
        if slot:
            ok = is_session.get(slot)
            if ok is None:
                ok = is_session[slot] = is_session_slot(slot)
            if not ok:
                continue
        billed_credits, billed_cost = _billed(obj, "credits"), _billed(obj, "cost")
        values: list[float | None] = []
        for field, split in _MODE_RULES:
            own, other = (billed_credits, billed_cost)[:: 1 if field == "credits" else -1]
            if _skips(own, other, split and field == "cost"):
                values.append(None)
                continue
            raw_credits = obj.get(field)
            # Shards written before the persist-side guard can already hold `NaN` /
            # `Infinity` -- `json.loads` accepts those bare tokens even though they are not
            # valid JSON. Letting one through would poison every total it touches and make
            # `web.json_response` emit a body no browser can parse, so the row is dropped
            # rather than counted as free. A string or an int wider than a double is dropped
            # the same way; a row with no credits is a turn that billed none.
            values.append(0.0 if not raw_credits else _finite_number(raw_credits))
        if all(v is None for v in values):
            continue
        provider = str(obj.get("provider") or "")
        model_raw = str(obj.get("model") or "")
        model = models.get((model_raw, provider))
        if model is None:
            # Same canonicalisation the daily chart and the series apply, so a model that
            # crossed a provider id migration never splits into two rows.
            model = models[(model_raw, provider)] = (
                model_registry.canonicalize_for_provider(model_raw, provider) or "unknown"
            )
        # The app that owns the session, stamped at write time from `slot._app`. Read per
        # row and grouped over every row in the window, so an app's total does not depend
        # on its sessions surviving the `_COST_TOP_CONVOS` cut below.
        app_raw = obj.get("app")
        app = app_raw if isinstance(app_raw, str) else ""
        agent_raw = obj.get("agent")
        agent = agent_raw if isinstance(agent_raw, str) else ""
        channel = channels.get((slot, agent))
        if channel is None:
            channel = channels[(slot, agent)] = usage_channel_of(slot, agent)
        category = categories.get((slot, app))
        if category is None:
            category = categories[(slot, app)] = session_category(slot, app)
        surface = str(obj.get("surface") or "")
        purpose = purposes.get((surface, slot))
        if purpose is None:
            purpose = purposes[(surface, slot)] = _purpose_of(obj, slot)
        table.add(
            ts_raw,
            ts_epoch,
            (  # in the order of the table's ``KINDS``
                slot,
                model,
                channel,
                category,
                purpose,
                app,
                str(obj["transcript"]) if obj.get("transcript") else "",
            ),
            _coerce_int(obj.get("context_used")),
            _coerce_int(obj.get("context_window")),
            billed_credits,
            billed_cost,
            values,
        )
        if table.n >= day_table.CHUNK_ROWS or table.size >= day_table.CHUNK_BYTES:
            yield table
            table = day_table.DayTable()
    if table.n:
        yield table


def _classification_fingerprint() -> str:
    """A digest of what the classifiers answer for a fixed set of keys.

    A day's table keeps each row's channel, category, purpose and model as classified when
    it was built. The cache is tied to the release, but the classifiers can change between
    releases (a new transport, a renamed purpose); a change the probes can see changes this
    digest, so tables built before it are rebuilt. The answers of a key the probes do not
    reach are not covered: delete ``usage/tokens-derived/`` after such an edit.
    """
    import hashlib

    # A shape of every transport the session key can name, and the surfaces and models the
    # rules tell apart.
    slots = (
        "", "chat-1-1700000000", "telegram_1", "slack:C1:1", "discord:1", "cron:nightly",
        "cron:nightly:run-a", "_hb", "subagent:w1", "member-ops.memory-member-ops-1a2b",
        "thread:member-ops.memory-member-ops-1a2b:9", "task-review-x", "taskrunner:t0",
        "notes-1", "kas-1", "workflow:w", "unrecognised",
    )  # fmt: skip
    surfaces = (
        *("", "dashboard", "bg:chat_title", "bg:x_auto_title", "bg:session_summary"),
        *("bg:consolidation", "bg:skill_merge", "bg:other"),
    )
    models = ("opus", "claude-sonnet-4-5", "global.anthropic.claude-opus-4-1", "kiro-auto")
    seen: list[Any] = []
    for slot in slots:
        seen.append(
            (
                is_session_slot(slot),
                usage_channel_of(slot, ""),
                usage_channel_of(slot, "kirocrew-mate-worker"),
                session_category(slot),
                session_category(slot, "notes"),
                [_purpose_of({"surface": surface}, slot) for surface in surfaces],
            )
        )
    for provider in ("claude_code", "acp"):
        seen.append([model_registry.canonicalize_for_provider(m, provider) for m in models])
    # The code that decides what a row adds, so an edit to it between two releases counts too.
    from kiro_crew.dashboard.handlers.telemetry_spend_day_table import DayTable

    seen.append((_day_tables.__code__.co_code, DayTable.add.__code__.co_code))
    return hashlib.sha256(repr(seen).encode("utf-8")).hexdigest()[:16]


def _shard_tables(
    shard_path: Path, today: date, build: str, *, cached: bool = True
) -> Iterator[DayTable]:
    """The :class:`DayTable` chunks of one shard, in file order.

    A closed day's come from the derived cache while it holds them for the shard as it is
    now; when it does not, they are built from the shard and written as they are made. A
    shard is closed when it is named for a usage day before *today*: nothing appends to it
    any more, and a late append that does happen changes its size, which the cache notices.
    The open day's shard, and any shard not named for a day, is read every time and kept
    nowhere. A file whose frame cannot be used raises the cache's ``CacheFault``.
    """
    from kiro_crew.dashboard.handlers import telemetry_spend_day_cache as day_cache
    from kiro_crew.dashboard.handlers.telemetry_spend_day_table import DayTable

    try:
        named = date.fromisoformat(shard_path.stem)
    except ValueError:
        named = None
    closed = cached and named is not None and named < today
    if closed:
        frames = day_cache.open_frames(shard_path, build)
        if frames is not None:
            with contextlib.closing(frames):  # the file is shut before a fault is handled
                for doc in frames:
                    try:
                        table = DayTable.from_json(doc)
                    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
                        raise day_cache.CacheFault(shard_path) from exc
                    yield table
            return
    writer = None
    if closed:
        try:
            writer = day_cache.begin(shard_path, build, shard_path.stat())
        except OSError:
            writer = None
    failed: list[Path] = []
    finished = False
    try:
        for table in _day_tables(shard_path, failed):
            if writer is not None:
                writer.add(table.to_json())
            yield table
        finished = not failed
    finally:
        if writer is not None:
            if finished:
                writer.commit()
            else:
                writer.abort()


def cost_breakdown(
    days: float = SPEND_WINDOW_DAYS,
    until: float | None = None,
    spend_field: str | None = None,
    *,
    _sums: tuple[dict[str, Any], bool, bool] | None = None,
) -> dict[str, Any]:
    """Aggregate per-turn spend from the token row store into a cost view.

    Answers "what did the last *days* cost, compared with the *days* before it,
    and what drove the difference". ``credits`` is the billing dimension the
    Kiro harnesses populate, with ``context_used`` as the second real signal; a
    window whose turns carry no credits but a dollar ``cost`` (a dollar-billed
    harness) is aggregated from ``cost`` instead, and ``unit`` names which. A
    window holding both kinds of turn is the credits view with the same view
    over ``cost`` nested under ``usd``, so neither unit's spend reads as zero.
    *spend_field* (``"credits"`` or ``"cost"``) skips the choice and sums that
    field alone; it is how the nested view is built.

    Three deliberate shapes:

    * **Every** model is reported, never a top-N slice. A truncated list hides a
      model switch, which on real data moved the bill far more than usage volume
      did, and a single-user store is small enough to render complete.
    * ``channel`` is derived from the session key, NOT read from the row's
      ``surface`` field. Historical rows can carry a wrong but non-empty value
      such as ``dashboard`` for a Telegram turn, and the token-row schema has no
      version or writer marker that distinguishes them from trustworthy rows.
      The key therefore remains authoritative until the store gains such a
      boundary; a surface-first fallback would silently misattribute history.
    * Context bands are absolute token counts rather than occupancy ratios:
      spend tracks how many tokens get re-sent, and window sizes differ per
      model, so a ratio would average incomparable populations.

    ``until`` ends the window at that epoch instead of now (see
    :class:`TimeWindow`). The comparison period is always the equal-length
    stretch immediately before the window, whichever way it is anchored.
    """
    now = time.time()
    anchor = now if until is None else until
    upper = math.inf if until is None else until
    cutoff = anchor - (days * 86400)
    prior_cutoff = anchor - (2 * days * 86400)

    shard_paths = _shards_in_window(2 * days, until)
    try:
        cache_key: tuple[Any, ...] | None = (
            days,
            until,
            spend_field,
            tuple(sorted((str(p), p.stat().st_mtime, p.stat().st_size) for p in shard_paths)),
        )
    except OSError:
        cache_key = None
    if (
        _sums is None
        and cache_key is not None
        and _COST_CACHE_KEY == cache_key
        and _COST_CACHE is not None
        and (now - _COST_CACHE_TS) < _COST_CACHE_TTL
    ):
        return _COST_CACHE

    # Imported here, not at module level: a name an owner imports from outside
    # the usage family is served by the facade, and this helper is not part of it.
    from kiro_crew.dashboard.handlers.telemetry_spend_advice import (
        HIGH_CONTEXT_TOKENS,
        spend_advice,
    )
    from kiro_crew.dashboard.handlers.telemetry_spend_day_cache import build_id
    from kiro_crew.dashboard.handlers.telemetry_spend_day_table import MODES, replay
    from kiro_crew.dashboard.handlers.telemetry_subagent_credits import subagent_credit_parts

    nested = _sums is not None
    # Every unit's sums over the window, from ONE pass over its rows. A closed day's rows
    # come from the derived per-day cache, the open day's from its shard. The nested dollar
    # view of a window with both units is handed the credits view's pass: its answer is part
    # of the outer one, so it is neither looked up in nor kept in the memo.
    build = build_id(HIGH_CONTEXT_TOKENS, _classification_fingerprint())
    today = usage_day(datetime.fromtimestamp(now), usage_zone())

    def _pass(modes: tuple[str, ...]) -> tuple[dict[str, Any], bool, bool]:
        from kiro_crew.dashboard.handlers.telemetry_spend_day_cache import CacheFault, discard

        faults = 0
        while True:
            try:
                return replay(
                    (
                        table
                        for shard_path in shard_paths
                        for table in _shard_tables(shard_path, today, build, cached=faults < 3)
                    ),
                    prior_cutoff,
                    cutoff,
                    upper,
                    HIGH_CONTEXT_TOKENS,
                    modes,
                )
            except CacheFault as fault:
                # A frame passed the file's checks and still cannot be used: drop the file and
                # add the window up again, that day now from its shard. After three such
                # passes the cache is left out of it.
                discard(fault.shard)
                faults += 1

    if _sums is None:
        if spend_field is None:
            _sums = _pass(MODES)
        else:
            _sums = _pass((MODES[0] if spend_field == "credits" else MODES[1],))
    states, saw_credits, saw_cost = _sums

    # The unit is read off the rows rather than the configured harness: a
    # dollar-billed harness records `cost` and leaves `credits` empty, and the
    # store may hold turns from a harness other than the current default. A
    # window with credits and no dollar cost is shown in credits, one with
    # dollar cost and no credits in dollars, and one with both in credits with
    # the dollar view beside it.
    # Decided on the rows the headline sums: this window's session turns. The
    # window before it may predate a harness switch, so a credit row there must
    # not hold a window of dollar turns at zero; its amounts are then read as
    # dollars too, and a prior window that billed none reads as no prior spend.
    mixed = False
    if spend_field is not None:
        field = spend_field
    else:
        field = "cost" if saw_cost and not saw_credits else "credits"
        mixed = saw_credits and saw_cost
    unit = "usd" if field == "cost" else "credits"
    # No view counts a turn billed only in the other unit: in a window before a
    # harness switch it would read as a free turn. A view split by unit also
    # leaves turns that billed nothing to the credits card, so the two cards
    # together hold each turn once.
    split = mixed or spend_field is not None
    # Dollars keep their cents; credits read to one decimal as before.
    places = 4 if unit == "usd" else 1
    # A window with no credits counts every turn no unit billed too (`_skip_spend_row`).
    sums = states[MODES[0] if field == "credits" else MODES[1 if split else 2]]
    cur_tot, prev_tot = sums.cur_tot, sums.prev_tot
    by_model, by_channel = sums.by_model, sums.by_channel
    by_category, by_purpose = sums.by_category, sums.by_purpose
    prev_model, prev_channel = sums.prev_model, sums.prev_channel
    prev_category, prev_purpose = sums.prev_category, sums.prev_purpose
    bands, convos, no_slot = sums.bands, sums.convos, sums.no_slot
    # Per-session spend for the folder roll-up. The current period reads
    # ``convos``; these hold what it does not: prior-period credits per session,
    # and current spend on rows with no slot.
    prev_slot, prev_transcript = sums.prev_slot, sums.prev_transcript
    priciest, high_context = sums.priciest, sums.high_context

    def _store(result: dict[str, Any]) -> dict[str, Any]:
        global _COST_CACHE, _COST_CACHE_KEY, _COST_CACHE_TS
        if mixed:
            # Built before this view is memoised: the nested call stores its
            # own result in the same single-entry cache, replaced just below
            # unless a prime is pending.
            result["usd"] = cost_breakdown(days, until, spend_field="cost", _sums=_sums)
        if cache_key is not None and not priming and not nested:
            _COST_CACHE, _COST_CACHE_KEY, _COST_CACHE_TS = result, cache_key, now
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

    # Read for every session of the window, not only the listed ones, so the total
    # beside the window's credits does not depend on the `_COST_TOP_CONVOS` cut. The
    # fold bills sub-agents in credits, so a dollar view carries no part: in a mixed
    # window a session listed in both views then counts its children once.
    # A pending prime leaves this result uncached, so the next poll reads the part the
    # prime produced instead of a memo the shard fingerprint cannot invalidate.
    # Rows that share one crew log give its part to the costliest of them, the row the
    # session list shows first.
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
        # Fit the slope only on the stretch since the last compaction, never
        # across the whole window. Occupancy is sawtooth, not monotonic: a
        # compaction drops it back to near-empty, and 7 of the 8 top-spending
        # conversations measured carry between one and four such drops. A secant
        # from the first turn to the last therefore spans discontinuities and is
        # dragged down by every reset, which understates the live growth rate by
        # ~47x on real data (one 104-turn conversation projected 795 turns of
        # headroom while its current segment was climbing at 4%/turn, i.e. ~17
        # turns from compaction). Erring toward "plenty of room left" is the
        # damaging direction for a figure whose whole purpose is a warning.
        seg = occ
        for i in range(1, len(occ)):
            if occ[i][1] < occ[i - 1][1] - _COMPACTION_DROP_PCT:
                seg = occ[i:]
        # A slope needs enough points in the CURRENT segment, not merely enough
        # turns in the window: a long conversation freshly past a compaction
        # knows nothing about its new trajectory yet, and withholding is the
        # honest answer rather than projecting from two or three points.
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
                # The session taxonomy the panel groups by: `bg` for machine
                # work, otherwise the transport it came from. The frontend needs
                # it for two things — the category chip, and linkability, since
                # only a dashboard session has a route to open. Deriving either
                # from the key shape in the frontend would put a second,
                # drifting copy of session-key knowledge there.
                "category": session_category(c["slot"], c["app"]),
                # The unollapsed label underneath the category, so a `bg` row
                # still says whether it was a subagent, a cron or the heartbeat
                # instead of becoming an anonymous lump.
                # The session's transport (``telemetry_channel_of``), not the
                # ``bot`` label ``by_channel`` sums under: the frontend links a
                # row by it, and a Bot's worker is a dashboard chat it can open.
                "channel": telemetry_channel_of(c["slot"]),
                "credits": round(float(c["credits"]), places),
                # What the session's sub-agents spent, beside and never inside
                # `credits`; None is "Not reported", never 0.
                "credits_subagents": None if part is None else round(part, places),
                "turns": int(c["turns"]),
                "peak_pct": round(float(c["peak_pct"]), 1),
                "span_days": round((float(c["last_ts"]) - float(c["first_ts"])) / 86400, 1),
                # A closed conversation has no stored title, so the frontend
                # labels it by start date -- eight rows all reading "untitled"
                # cannot be told apart, which defeats the ranking.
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
            # What every amount below is counted in: "credits", or "usd" when
            # the window's turns were billed in dollars. The keys keep their
            # `credits` names either way.
            "unit": unit,
            "credits": round(total, places),
            # Every window session's sub-agent part summed, beside the total above and
            # never inside it; None when no session's part was reported.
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
            # Every session's own spend, current and preceding period, so a
            # caller holding the dashboard state can group by something this
            # module cannot see (the sidebar folder a session is filed in).
            # Internal: the handler consumes and drops it before the payload
            # leaves, since it is one entry per session in the window.
            "slot_spend": _slot_spend(slot_current, prev_slot, prev_transcript),
            "context_bands": band_rows,
            # Measured recommendations with their share of the window, or `[]`.
            "advice": advice,
            "conversations": convo_rows,
            # Slot -> the transcript its rows recorded, for the endpoint to title
            # a closed linked tab by; the endpoint drops it from the response.
            "transcripts": transcripts,
            "conversation_count": len(convos),
            # The one category with a route. Sent rather than duplicated in
            # the frontend so a change here cannot leave a dead link there.
            "navigable_category": NAVIGABLE_CATEGORY,
        }
    )
