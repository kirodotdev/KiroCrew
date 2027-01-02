"""The per-turn usage store's read path, importable without the dashboard handlers.

``kirocrew usage`` and the Usage tab's "Spend over time" chart read one population:
every ``tokens`` row of the daily shards (``<data home>/usage/tokens/YYYY-MM-DD.jsonl``)
with a parseable local day. This module holds what reads it: the shard walk
(:func:`shards_in_window`), the row field and slot readers, the row parser
(:func:`_row_from`), the bounded, cached scan (:func:`load_rows`) and the report the CLI
prints (:func:`build_report`), and one session's per-turn rows (:func:`slot_turn_rows`),
which ``kirocrew chat --headless`` sums a run's credits from. They are plain functions over
the files, and they live
outside ``kiro_crew.dashboard.handlers`` because importing anything under that package
runs its ``__init__``, which loads about 1,800 modules: the CLI reads the store without
them. ``dashboard.handlers.usage_store`` imports the readers from here and the usage
facade serves them, and ``dashboard.handlers.usage_series`` builds the chart from the
same scan.

The shard directory is the data home's unless a caller names one, and a row's channel is
:func:`usage_channel_of`'s unless a caller passes its own classifier. The usage facade
keeps its ``_TOKEN_USAGE_DIR`` override, its clock and its patchable
``usage_channel_of``, so the dashboard passes its lister (``usage._shards_in_window``)
and its classifier to :func:`load_rows` and :func:`_row_from`; the CLI, which never loads
the facade, reads the data home's directory with this module's classifier.

The parsed rows are cached on the shard fingerprint (``(path, mtime, size)`` per shard in
the window, plus a TTL), so a dashboard switching dimension re-aggregates a few thousand
small tuples instead of re-reading the shards. The cache is bounded on both axes the rule
``a-bound-bounds-every-field-it-retains`` names: :data:`MAX_ROWS` caps how many rows the
window may retain and :data:`MAX_FIELD_CHARS` caps every string a row keeps. The count
bound is applied as each shard is read -- a shard holds at most the rows the window still
has room for while it is being parsed, never the whole file -- so when the cap trips the
NEWEST rows are kept, the oldest are counted rather than retained, and the scan says so
(``dropped`` and ``complete_from``: the first day every row of which was kept) instead of
presenting a shortened window as the whole one.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from kiro_crew import model_registry
from kiro_crew.config.paths import data_home
from kiro_crew.effort import EFFORT_LEVEL_SHAPE_RE
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.messaging.link import telemetry_channel_of

logger = logging.getLogger(__name__)

#: Local days the scan covers: the shard retention window. The Usage page's token
#: history reads the same window from here (``usage_history._TOKEN_HISTORY_DAYS``). A
#: longer axis would only add empty days.
WINDOW_DAYS = 30

#: Rows the window may retain. ``bounded_records`` bounds each record's size;
#: this bounds their count, so the parsed-row cache (and with it the handler's
#: memory) stays finite however busy a day's shard got. Sized at roughly two
#: turns a minute around the clock for the whole window — far above a single
#: operator's install, which the chart exists for. A store past it keeps its
#: newest rows and the payload counts the oldest ones left out.
MAX_ROWS = 100_000
#: Longest string a retained row keeps for any field (session key, agent,
#: model). No writer produces one this long; the bound exists so a hand-edited
#: or foreign shard cannot grow the cache through its fields.
MAX_FIELD_CHARS = 256

#: The bucket of a row with no value for the dimension. Chosen so no real channel,
#: agent, model or week date can collide with it (dimension values are free text but
#: a user-facing name wrapped in double underscores is not one anyone writes).
UNATTRIBUTED_KEY = "__unattributed__"

_ROW_FIELDS = {"channel": "channel", "agent": "agent", "model": "model", "effort": "effort"}
#: The four token counts a row's ``tokens`` sums, as the daily token chart does.
_TOKEN_FIELDS = ("input", "output", "cache_create", "cache_read")

# Parsed-row cache: keyed on the channel classifier and the shard fingerprint, plus a
# TTL safety net for clock skew and in-place edits, the same posture as
# usage._parse_token_history.
_SCAN_CACHE: _Scan | None = None
_SCAN_CACHE_KEY: tuple[ChannelOf, tzinfo | None, tuple[tuple[str, float, int], ...]] | None = None
_SCAN_CACHE_TS: float = 0.0
_SCAN_CACHE_TTL = 120.0


#: Days a shard's name can sit from the day of a row it holds: a shard is named in the
#: zone in force when it was written (the process's, or the ``timezone`` setting's when
#: one was set), and two zones are at most 26 hours apart.
_SHARD_DAY_MARGIN = 2


def usage_zone() -> tzinfo | None:
    """The zone usage days are cut in, or ``None`` for this process's own zone.

    The ``timezone`` setting, when it names a zone that loads (looked up once per name).
    With no zone set, ``local``, or a name that does not load, it is ``None``, and
    ``astimezone(None)`` gives the days every reader cut before the setting was read.
    That is where it differs from :func:`kiro_crew.memory.memory_zone`, the
    ``[CURRENT DATE]`` zone: with no zone set or ``local``, that one is the host zone
    last detected, which leaves this process's zone when the host zone changes while
    the process runs, so following it would move where an unset install files its
    rows. Read once per scan, not per row. The imports are here so ``kirocrew usage``
    pays for them only when it runs.
    """
    from kiro_crew.config.loader_snapshots import published_config_timezone
    from kiro_crew.host_timezone import is_local_timezone

    name = published_config_timezone().strip()
    if not name or is_local_timezone(name):
        return None
    return _loaded_zone(name)


@functools.lru_cache(maxsize=8)
def _loaded_zone(name: str) -> tzinfo | None:
    """*name* as a zone, or ``None`` when it does not load: one zone-file lookup per name."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def usage_day(moment: datetime, zone: tzinfo | None) -> date:
    """The usage day *moment* falls on in *zone* (:func:`usage_zone`).

    A naive *moment* is read as the process's local time, as ``datetime.now()`` and
    ``datetime.fromtimestamp`` give it.
    """
    return moment.astimezone(zone).date()


def first_shard_day(first_day: str) -> str:
    """The oldest shard name that can hold a row of *first_day* (``YYYY-MM-DD``)."""
    return (date.fromisoformat(first_day) - timedelta(days=_SHARD_DAY_MARGIN)).isoformat()


def token_usage_dir() -> Path:
    """The data home's per-turn usage shard directory, resolved on each call.

    ``usage_store._token_usage_dir`` answers it too, unless a caller set the usage
    facade's ``_TOKEN_USAGE_DIR`` override.
    """
    return data_home() / "usage" / "tokens"


def shards_in_window(
    days: float,
    until: float | None = None,
    *,
    directory: Path | None = None,
    now: datetime | None = None,
) -> list[Path]:
    """Return shards that can hold rows of the last ``days`` days, oldest day first.

    That is the shards named for the window's days and the :data:`_SHARD_DAY_MARGIN`
    days on each side of them.

    ``until`` (an epoch) anchors the window's END instead of now, so a range
    that ended in the past also drops the shards written after it. *directory*
    is the shard directory (the data home's when omitted), and *now* the instant
    an open-ended window ends at (the wall clock when omitted).

    The directory listing is cheap (≤31 entries) and we filter by filename
    rather than statting each file, so this stays well under a millisecond
    even on years-old installs. A listing has no order of its own (ext4 and
    overlayfs list by name hash), so the shards are sorted by the date their
    name carries and every reader walks the days in one order: a reader that
    keeps the last value it reads, such as ``cost_breakdown``'s transcript and
    app per session, keeps the newest day's.

    A directory that exists but cannot be listed (a permission change, a
    roaming or network home that is briefly unreachable) yields the same empty
    window as a missing one: every reader of the shards treats an unreadable
    shard as "no rows", and the directory is held to the same rule, so a
    transient listing failure costs one refresh rather than the whole request.
    """
    dated: list[tuple[date, Path]] = []
    shard_dir = token_usage_dir() if directory is None else directory
    if not shard_dir.exists():
        return []
    zone = usage_zone()
    if until is not None:
        end = datetime.fromtimestamp(until).astimezone(zone)
    else:
        end = (datetime.now() if now is None else now).astimezone(zone)
    # Subtract in epoch seconds, then convert: ``end - timedelta`` would keep
    # END's UTC offset, so a window whose start sits on the other side of a DST
    # change lands on the wrong local day and drops that day's shard.
    cutoff_date = usage_day(datetime.fromtimestamp(end.timestamp() - days * 86400), zone)
    # A shard named in another zone (the configured one, or one set and since unset)
    # can hold rows of a day inside the window; the readers keep only those rows, by
    # their timestamps.
    cutoff_date -= timedelta(days=_SHARD_DAY_MARGIN)
    last_date = end.date() + timedelta(days=_SHARD_DAY_MARGIN)
    try:
        entries = list(shard_dir.iterdir())
    except OSError as exc:
        logger.warning("usage: cannot list the per-turn usage shard directory: %s", exc)
        return []
    for p in entries:
        if not p.is_file() or p.suffix != ".jsonl":
            continue
        try:
            shard_date = datetime.strptime(p.stem, "%Y-%m-%d").date()
        except ValueError:
            continue
        if cutoff_date <= shard_date and (until is None or shard_date <= last_date):
            dated.append((shard_date, p))
    return [p for _day, p in sorted(dated)]


def _parse_row_dt(raw: Any) -> datetime | None:
    """A row's timestamp as a ``datetime``, or ``None`` when unparseable.

    THE one spelling for reading a stored row timestamp (``Z`` rewritten to
    ``+00:00`` for py3.10's ``fromisoformat``; a naive stamp left naive so a
    caller's ``.timestamp()`` reads it in local time): every reader of the same
    rows derives from this helper, because two readers that disagree about
    which rows a window contains produce numbers that cannot be reconciled.
    """
    if not isinstance(raw, str) or not raw:
        return None
    try:
        ts_str = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        return datetime.fromisoformat(ts_str)
    except ValueError:
        return None


def _parse_row_ts(raw: str) -> float | None:
    """A shard row's ``ts`` as an epoch, or ``None`` when unparseable.

    ``timestamp()`` is guarded too: a parseable-but-extreme stamp (year 1)
    raises ``ValueError`` on local-time conversion, and a corrupt row must
    never take a read path down.
    """
    dt = _parse_row_dt(raw)
    if dt is None:
        return None
    try:
        return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _parse_row_day(raw: Any, zone: tzinfo | None) -> str | None:
    """A row timestamp's usage day (``YYYY-MM-DD``) in *zone* (:func:`usage_zone`), or ``None``.

    Same guard rationale as :func:`_parse_row_ts`: ``astimezone()`` performs
    the same local-time conversion and raises on the same extreme stamps.
    """
    dt = _parse_row_dt(raw)
    if dt is None:
        return None
    try:
        return usage_day(dt, zone).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def _usage_number(value: Any) -> int | float | None:
    """A shard row's numeric field, or ``None`` when it is not a usable number.

    ints are accepted directly: ``math.isfinite`` would convert to float first
    and an oversized int raises ``OverflowError`` (a corrupt row must never 500
    a read path). bool is an int subclass and is not a count.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    return None


#: Numeric per-turn fields copied from a shard row into a usage-turns row, in
#: the order the API returns them. One owner: the reader below and its tests
#: both consume this tuple, so a field added to the recorder shows up in the
#: API by being added HERE, not by editing two lists that can drift.
TURN_USAGE_FIELDS: tuple[str, ...] = (
    "input",
    "output",
    "cache_create",
    "cache_read",
    "credits",
    "cost",
    "duration_ms",
    "context_used",
    "context_window",
)


def slot_turn_rows(
    slot: str,
    days: float,
    *,
    app: str | None = None,
    until: float | None = None,
    list_shards: Callable[[float, float | None], list[Path]] | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Per-turn usage rows for ONE session, oldest first.

    The per-turn drill-down under ``usage_spend.slot_spend``'s aggregate: each row is
    one turn's shard record — model, token counts, credits, duration, the
    context meter, and ``delivered`` where the row records it — for the slot
    named. Built for the app-facing usage API: an app that runs agent
    sessions (via app-owned slots) can account for what its own turns cost
    without reaching into the shard files, whose location and row shape are
    this module's private contract.

    Per-session per-turn detail stays OUT of the OTEL pipeline because slot keys are
    unbounded-cardinality labels. Malformed lines and foreign slots are
    skipped, not errors — a shard is an append-only log written by a live
    gateway, and a torn tail line is expected during a write.

    ``app`` is the ownership filter for app callers: only rows STAMPED with
    that app at write time are returned. Ownership recorded on the row is what
    survives the slot — a live-slot check both leaks on slot-name reuse (a
    recreated slot vouches for the previous owner's rows) and denies an app
    its own completed sessions. Rows written before the stamp existed carry no
    ``app`` and are invisible to app callers: deny-by-default for ownership
    that was never recorded. ``None`` (the dashboard) reads everything.

    The window is enforced per ROW, not only per shard file: the oldest shard
    in the window covers a whole day, so without a row-level cutoff a request
    for N days returns rows up to a day older than asked — wrong in the one
    place this API exists for, accounting. ``until`` ends the window at that
    epoch instead of now (see ``usage_store.TimeWindow``).

    The rows are sorted by ``ts``. A shard is named for the local day its rows
    were written on, so the days' order is not always the turns' order: after
    the host's time zone moves west, a later turn lands in an earlier day's shard.

    *list_shards* lists the window's shard files, as :func:`shards_in_window` does for
    the data home's directory, its default, and *now* is the instant an open-ended
    window ends at (the wall clock when omitted). The usage facade's ``slot_turn_usage``
    passes its own lister and clock; ``kirocrew chat --headless`` passes neither and
    reads the data home's shard directory at the wall clock. The row parser and the
    number guard are this module's: a patch of one through the usage facade does not
    reach this walk.
    """
    out: list[dict[str, Any]] = []
    for _ts, obj in slot_rows(
        lambda obj: str(obj.get("slot") or "") == slot,
        days,
        app=app,
        until=until,
        list_shards=list_shards,
        now=now,
    ):
        row: dict[str, Any] = {
            "ts": str(obj.get("ts") or ""),
            "model": str(obj.get("model") or ""),
        }
        for field in TURN_USAGE_FIELDS:
            value = _usage_number(obj.get(field))
            if value is not None:
                row[field] = value
        if isinstance(obj.get("delivered"), bool):
            row["delivered"] = obj["delivered"]
        out.append(row)
    return out


#: A ``tokens`` row and its ``ts`` as an epoch.
TimedRow = tuple[float, dict[str, Any]]


def token_row(line: str, keep: Callable[[dict[str, Any]], bool]) -> TimedRow | None:
    """The ``tokens`` row *line* holds, or ``None`` when it is not one *keep* accepts.

    An unparseable timestamp cannot prove it is inside a window; accounting excludes
    what it cannot date.
    """
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):  # past the nesting limit
        return None
    if not isinstance(obj, dict) or obj.get("_type") != "tokens" or not keep(obj):
        return None
    ts = _parse_row_ts(str(obj.get("ts") or ""))
    return None if ts is None else (ts, obj)


def _read_token_rows(
    shard_path: Path, keep: Callable[[dict[str, Any]], bool]
) -> Iterator[TimedRow]:
    """Every row of one shard *keep* accepts, in file order."""
    with shard_path.open("rb") as fh:
        for line in bounded_records(fh, shard_path, label="usage"):
            row = token_row(line, keep)
            if row is not None:
                yield row


def slot_rows(
    keep: Callable[[dict[str, Any]], bool],
    days: float,
    *,
    app: str | None = None,
    until: float | None = None,
    list_shards: Callable[[float, float | None], list[Path]] | None = None,
    now: float | None = None,
    read_shard: Callable[[Path, Callable[[dict[str, Any]], bool]], Iterable[TimedRow]] = (
        _read_token_rows
    ),
) -> list[TimedRow]:
    """The window's ``tokens`` rows *keep* accepts, as ``(ts, row)``, oldest first.

    The walk under :func:`slot_turn_rows`, which reads one key; a caller that reads a
    session under more than one key (a tab and the session it is linked to) passes its
    own test. *app*, the window, *list_shards* and *now* are :func:`slot_turn_rows`'s.
    Each row is the shard's own dict, unfiltered beyond the slot, the app and the window.
    *read_shard* gives one shard's accepted rows in file order; ``usage_row_tail`` passes
    one that remembers what it read.
    """
    lister = shards_in_window if list_shards is None else list_shards
    timed: list[TimedRow] = []
    end = until if until is not None else (time.time() if now is None else now)
    cutoff = end - days * 86400
    upper = math.inf if until is None else until
    for shard_path in lister(days, until):
        try:
            for ts, obj in read_shard(shard_path, keep):
                if app is not None and str(obj.get("app") or "") != app:
                    continue
                if cutoff <= ts < upper:
                    timed.append((ts, obj))
        except (OSError, UnicodeDecodeError):
            continue
    # Stable: rows with the same ``ts`` keep the order they were read in.
    timed.sort(key=lambda pair: pair[0])
    return timed


#: Keys that are not a session at all, and so are not rows.
#:
#: A subagent is a FRAGMENT of another session's turn, not a session with its own
#: lifecycle — nobody starts one, resumes one, or goes to look at one. It also
#: cannot be nested under its parent: a `subagent:*` usage row names no parent.
#: A newer row names only the session its run tree started from
#: (`root_session_key`), which only the Bot Usage card reads.
#: Ranking 218 of them beside 34 real sessions buried the list in work the user
#: never held.
#:
#: These rows are dropped at the point the row is READ, so their credits leave
#: the window total, the deltas and every breakdown together. That is deliberate:
#: filtering at the grouping step instead would leave the money in the total with
#: no row that could explain it, and no two views would agree. The consequence is
#: that these totals are the totals of the sessions the panel LISTS, not of the
#: account — stated in `docs/system-specs/modules/metrics.md` and pinned by
#: `test_a_subagent_is_not_a_session_and_reaches_no_figure`.
_NON_SESSION_CHANNELS = frozenset({"subagent"})


def is_session_slot(slot: str) -> bool:
    """Whether *slot* is a session in its own right, and so earns a row."""
    return bool(slot) and telemetry_channel_of(slot) not in _NON_SESSION_CHANNELS


#: The channel a usage reader gives every turn a Bot ran.
BOT_CHANNEL = "bot"

_THREAD_PREFIX = "thread:"


def usage_channel_of(slot: str, agent: str = "") -> str:
    """The channel a usage reader shows a turn under: ``bot`` for a Bot's own work.

    :func:`telemetry_channel_of` reads a Bot's own chat (``member-<slug>``) as an
    unrecognised ``other`` key, and a worker the Bot opened (a ``chat-<n>-<ts>``
    slot) as ``dashboard``. Both are decided here instead, at read time, so every
    stored row is shown under ``bot`` with no row rewritten: a key under the Bot
    thread prefix in any layer spelling (the thread itself, or an app's turn for
    the Bot), a reply thread on such a chat (``thread:<member key>:<mid>``), or a
    turn whose ``agent`` is one of the two Bot service agents (the conductor a
    Bot's chat runs on, the worker its tasks run on). Only a Bot thread may hold a
    ``member-`` slot name (``slot_registry`` refuses it to any other mode).
    Everything else keeps the telemetry label, so the metric labels and the
    dispatch callers of that function are unchanged.
    """
    # Imported here, not at module level, so the usage facade does not serve them.
    from kiro_crew.agent_files import is_mate_service_agent
    from kiro_crew.members import DM_SLOT_KEY_PREFIX, _slot_part

    channel = telemetry_channel_of(slot or None)
    # A sub-agent fragment is not a session and keeps its own label, whoever
    # spawned it, so it stays one ``subagent`` row everywhere it is reported.
    if channel in _NON_SESSION_CHANNELS:
        return channel
    if is_mate_service_agent(agent):
        return BOT_CHANNEL
    key = _slot_part(slot)
    if key.startswith(_THREAD_PREFIX):
        key = _slot_part(key[len(_THREAD_PREFIX) :])
    if key.startswith(DM_SLOT_KEY_PREFIX):
        return BOT_CHANNEL
    return channel


@dataclass(frozen=True, slots=True)
class _Row:
    """One admitted per-turn row, reduced to what the series and the report need."""

    day: str
    ts: float
    slot: str
    channel: str
    agent: str
    model: str
    credits: float
    cost: float = 0.0
    #: Input + output + cache-create + cache-read: the per-turn figure the Usage
    #: page's daily token chart sums. ``build_series`` ignores it.
    tokens: int = 0
    #: The reasoning effort the turn asked for (:func:`_effort_of`); ``""`` when
    #: the row names none in a level's shape. Only ``build_report`` reads it.
    effort: str = ""


@dataclass(frozen=True, slots=True)
class _Scan:
    """The window's retained rows plus how the retention cap shortened it.

    ``dropped`` is how many admitted rows the cap refused. ``complete_from`` is
    the oldest day every row of which was kept — the first day the chart shows
    whole — or ``None`` when no day is (the cap tripped inside the newest shard)
    or nothing was refused.
    """

    rows: list[_Row]
    dropped: int
    complete_from: str | None = None


def _str_field(obj: dict[str, Any], key: str) -> str:
    """The row's string field, clipped to :data:`MAX_FIELD_CHARS` at retention."""
    value = obj.get(key)
    return value[:MAX_FIELD_CHARS] if isinstance(value, str) else ""


def _credits_of(obj: dict[str, Any], field: str = "credits") -> float:
    """The row's numeric *field* (``credits``, ``cost``, a token count) as a finite float.

    Anything else counts 0.

    ``float`` of an int wider than a double raises rather than answers, and a
    non-finite value would reach the client as ``Infinity``, which is not JSON.
    """
    number = _usage_number(obj.get(field))
    if number is None:
        return 0.0
    try:
        value = float(number)
    except OverflowError:
        return 0.0
    return value if math.isfinite(value) else 0.0


def _effort_of(obj: dict[str, Any]) -> str:
    """The row's ``reasoning_effort`` when it has the shape of a level, else ``""``.

    The writers store only levels the gateway knew at the time, and a level it
    learned from an engine is not in a fresh CLI process's set, so the read
    checks the same shape the persistence layer checks a level read back from
    disk against (``effort.EFFORT_LEVEL_SHAPE_RE``). Anything else (a hand-edited row)
    lands in the unattributed bucket rather than being printed raw.
    """
    value = obj.get("reasoning_effort")
    return value if isinstance(value, str) and EFFORT_LEVEL_SHAPE_RE.fullmatch(value) else ""


#: Answers the channel a turn is shown under, from its slot and agent.
ChannelOf = Callable[[str, str], str]


def _row_from(
    obj: dict[str, Any], channel_of: ChannelOf | None = None, zone: tzinfo | None = None
) -> _Row | None:
    """The admitted row *obj* holds, or ``None``; *channel_of* classifies its slot.

    *channel_of* defaults to :func:`usage_channel_of`, read when the row is, and the
    row's day is cut in *zone* (:func:`usage_zone`, which a scan reads once).
    """
    if obj.get("_type") != "tokens":
        return None
    ts_raw = obj.get("ts")
    ts_epoch = _parse_row_ts(str(ts_raw or ""))
    day = _parse_row_day(ts_raw, zone)
    if ts_epoch is None or day is None:
        return None
    slot = _str_field(obj, "slot")
    agent = _str_field(obj, "agent")
    classify = usage_channel_of if channel_of is None else channel_of
    return _Row(
        day=day,
        ts=ts_epoch,
        slot=slot,
        # From the session key (and, for a Bot's work, the agent), not the row's
        # ``surface`` field: historical rows can carry a wrong but non-empty
        # ``surface`` (``dashboard`` for a Telegram turn). A row with no key and
        # no Bot agent has no channel to derive and stays unattributed rather
        # than taking the classifier's ``unknown``.
        channel=channel if (channel := classify(slot, agent)) != "unknown" else "",
        agent=agent,
        # Same canonicalisation the daily chart applies, so a model that
        # crossed a provider id migration never splits into two buckets.
        model=model_registry.canonicalize_for_provider(
            _str_field(obj, "model"), _str_field(obj, "provider")
        ),
        credits=_credits_of(obj),
        cost=_credits_of(obj, "cost"),
        tokens=sum(int(_credits_of(obj, field)) for field in _TOKEN_FIELDS),
        effort=_effort_of(obj),
    )


def _shard_rows(
    path: Path,
    budget: int,
    channel_of: ChannelOf | None = None,
    zone: tzinfo | None = None,
    first_day: str = "",
) -> tuple[list[_Row], int, str]:
    """The newest ``budget`` admitted rows of one shard from *first_day* on, how many it
    refused, and the newest day of a refused row (``""`` when none was).

    Within a day the file is chronological, so a deque bounded by the budget
    holds the tail as the file streams past: an admitted row beyond the bound
    is counted and let go at the point of retention, and the shard never sits
    in memory whole however large it grew.
    """
    kept: deque[_Row] = deque(maxlen=budget)
    refused, lost = 0, ""
    with path.open("rb") as fh:
        for line in bounded_records(fh, path, label="usage"):
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):  # past the nesting limit
                continue
            if not isinstance(obj, dict):
                continue
            row = _row_from(obj, channel_of, zone)
            if row is None or row.day < first_day:
                continue
            if len(kept) == budget:
                refused += 1
                lost = max(lost, kept[0].day if kept else row.day)
            kept.append(row)
    return list(kept), refused, lost


def _scan_rows(
    days: int,
    list_shards: Callable[[float], list[Path]],
    channel_of: ChannelOf | None = None,
    zone: tzinfo | None = None,
) -> _Scan:
    rows: list[_Row] = []
    dropped = 0
    complete_from: str | None = None
    lost = ""
    unbroken = True
    # The shard window's cutoff is inclusive, so it also yields the shard for the
    # day before the axis opens; its rows never reach the chart, so they must not
    # spend the row budget or be counted as refused. A shard named in another zone
    # can hold rows of the first day, so only the margin's shards are read for them.
    axis = _day_axis(days, usage_day(datetime.now(), zone))
    first_day = axis[0]
    oldest = first_shard_day(first_day)
    shards = [p for p in list_shards(days) if p.stem >= oldest]
    # Newest shard first, so the cap — when it trips — shortens the window from
    # its OLD end and the recent days a spend chart is read for stay whole.
    for path in sorted(shards, key=lambda p: p.name, reverse=True):
        try:
            shard, refused, shard_lost = _shard_rows(
                path, MAX_ROWS - len(rows), channel_of, zone, first_day
            )
        except (OSError, UnicodeDecodeError):
            # A corrupt or unreadable shard costs its own rows, not the window;
            # but a day whose rows were lost is not complete, so "complete from"
            # cannot reach past it either. Named in another zone, it can hold rows
            # of the margin's days after its name.
            unbroken = False
            margin_end = date.fromisoformat(path.stem) + timedelta(days=_SHARD_DAY_MARGIN)
            lost = max(lost, margin_end.isoformat())
            continue
        rows.extend(shard)
        # Shards are read newest first and the cap only ever refuses from the
        # old end, so every shard retained whole before the first refusal is a
        # day the chart shows complete; the oldest of them is where "complete"
        # starts. A day with no shard at all counts as complete too.
        if unbroken and refused == 0 and not dropped:
            complete_from = path.stem
        dropped += refused
        lost = max(lost, shard_lost)
    if complete_from is not None and lost >= complete_from:
        # A shard named in another zone can hold a later day's rows: that day lost a row.
        after = (date.fromisoformat(lost) + timedelta(days=1)).isoformat()
        complete_from = after if after <= axis[-1] else None
    if dropped:
        logger.warning(
            "usage series: the window held %d more rows than the %d retained; "
            "the oldest were left out",
            dropped,
            MAX_ROWS,
        )
    return _Scan(rows, dropped, complete_from if dropped else None)


def load_rows(
    list_shards: Callable[[float], list[Path]] | None = None,
    channel_of: ChannelOf | None = None,
) -> _Scan:
    """Every retained row in the window, cached on the shard fingerprint and the classifier.

    *list_shards* lists a window's shard files, as :func:`shards_in_window` does
    for the data home's directory, its default; *channel_of* classifies each row's
    slot (:func:`_row_from`). Returns the rows together with the count the cap
    refused, so the caller can disclose a shortened window instead of serving it
    as the whole one.
    """
    global _SCAN_CACHE, _SCAN_CACHE_KEY, _SCAN_CACHE_TS

    lister = shards_in_window if list_shards is None else list_shards
    classify = usage_channel_of if channel_of is None else channel_of
    zone = usage_zone()
    shard_paths = lister(WINDOW_DAYS)
    # The zone is in the key: a new ``timezone`` setting moves every row's day while
    # the shards stay the same.
    cache_key: tuple[ChannelOf, tzinfo | None, tuple[tuple[str, float, int], ...]] | None
    try:
        cache_key = (
            classify,
            zone,
            tuple(sorted((str(p), p.stat().st_mtime, p.stat().st_size) for p in shard_paths)),
        )
    except OSError:
        cache_key = None
    now = time.time()
    if (
        _SCAN_CACHE is not None
        and cache_key is not None
        and _SCAN_CACHE_KEY == cache_key
        and (now - _SCAN_CACHE_TS) < _SCAN_CACHE_TTL
    ):
        return _SCAN_CACHE
    scan = _scan_rows(WINDOW_DAYS, lister, classify, zone)
    _SCAN_CACHE = scan
    _SCAN_CACHE_KEY = cache_key
    _SCAN_CACHE_TS = now
    return scan


def _day_axis(days: int, today: date) -> list[str]:
    start = today - timedelta(days=days - 1)
    return [(start + timedelta(days=i)).isoformat() for i in range(days)]


def _round(value: float) -> float:
    return round(value, 6)


def _add(total: float, value: float) -> float:
    """``total + value``, or ``total`` unchanged when the sum leaves the finite range.

    Every operand is finite, but a sum of finite floats can still overflow to
    ``Infinity``, which is not JSON. Same rule as the Daily History credits: the
    contribution that would push a figure past the finite range is dropped.
    """
    candidate = total + value
    return candidate if math.isfinite(candidate) else total


def _sum(values: Iterable[float]) -> float:
    total = 0.0
    for value in values:
        total = _add(total, value)
    return total


def _report_key(row: _Row, by: str) -> str:
    """The bucket a report row lands in; ``session`` is the report's own dimension.

    A slot that is not a session in its own right (a ``subagent:*`` fragment of
    another session's turn) is keyed by its channel, so every such turn forms
    one ``subagent`` row and stays in the total.
    """
    if by == "session":
        return row.slot if is_session_slot(row.slot) else row.channel
    return getattr(row, _ROW_FIELDS[by])


def _report_cell(key: str, cell: list[Any]) -> dict[str, Any]:
    """One report cell, printing no figure its harness does not report.

    The Daily History table's per-day rule (``usage_sessions``, the
    ``if credits or not cost:`` block), applied to every cell: ``credits`` is
    ``None`` on dollar-billed spend (zero credits, positive cost); ``cost`` and
    ``tokens`` are ``None`` when they sum to zero, because kiro-cli and KAS
    write both as a hard zero, so a zero there means "not reported".
    """
    credits, cost, turns, tokens = cell
    return {
        "key": key,
        "credits": _round(credits) if credits or not cost else None,
        "cost": _round(cost) if cost else None,
        "turns": turns,
        "tokens": tokens or None,
    }


def build_report(
    rows: list[_Row],
    *,
    by: str | None = None,
    days: int = WINDOW_DAYS,
    dropped: int = 0,
    complete_from: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Aggregate ``rows`` into the ``kirocrew usage`` report. Pure.

    ``by=None`` answers one row per day of the dense local-day axis, oldest
    first and zero-filled; a dimension (``model``, ``agent``, ``channel``,
    ``session`` or ``effort``, the level the turn asked for) answers one row per bucket, credits descending then key, with
    no top-N fold. ``dropped`` and ``complete_from`` are the scan's; the report
    discloses them only when they can reach its own window.
    """
    today = today or usage_day(datetime.now(), usage_zone())
    dates = _day_axis(days, today)
    in_window = set(dates)
    # [credits, cost, turns, tokens] per key, plus the window total.
    cells: dict[str, list[Any]] = {d: [0.0, 0.0, 0, 0] for d in dates} if by is None else {}
    total: list[Any] = [0.0, 0.0, 0, 0]
    for row in rows:
        if row.day not in in_window:
            continue
        key = row.day if by is None else (_report_key(row, by) or UNATTRIBUTED_KEY)
        # Every admitted row is one turn, a zero-credit one included: unlike
        # build_series (``if value == 0.0: continue``, a zero adds no layer), a
        # report counts what ran.
        for cell in (cells.setdefault(key, [0.0, 0.0, 0, 0]), total):
            cell[0] = _add(cell[0], row.credits)
            cell[1] = _add(cell[1], row.cost)
            cell[2] += 1
            cell[3] += row.tokens
    if by is None:
        order = dates
    else:
        order = sorted(cells, key=lambda k: (-cells[k][0], k))
    truncated = dropped > 0 and (complete_from is None or complete_from > dates[0])
    totals = _report_cell("", total)
    del totals["key"]
    return {
        "by": by or "day",
        "days": days,
        "from": dates[0],
        "to": dates[-1],
        "totals": totals,
        "rows": [_report_cell(key, cells[key]) for key in order],
        "truncated": truncated,
        "complete_from": complete_from if truncated else None,
    }
