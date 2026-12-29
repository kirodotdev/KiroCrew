"""The Usage page's session activity: the kiro-cli sessions on disk and the sessions
of KAS and other harnesses from their usage rows, the parse cached and run off the
event loop, and the snapshot a request waits for only briefly.

An owner of :mod:`kiro_crew.dashboard.handlers.usage`: callers and tests import and
patch these names through that facade, which mirrors a patch into every module of the
family that holds the name.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import stat
import time
from array import array
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers.usage_spend import daily_spend, spend_key_for_slot
from kiro_crew.dashboard.handlers.usage_store import (
    _RECORD_KEEPING_HARNESSES,
    _SESSIONS_HISTORY_DAYS,
    _SHARD_COUNTED_HARNESSES,
    _SHARD_COUNTED_PROVIDERS,
    _parse_row_day,
    _parse_row_ts,
    _sessions_dir,
    _shards_in_window,
    is_session_slot,
    usage_day,
    usage_zone,
)
from kiro_crew.hooks import validate_file_path
from kiro_crew.jsonl_util import bounded_records
from kiro_crew.loop_lock import LoopBoundLock

# The facade's logger, so a log filter or capture keyed on the usage handler's name
# sees this module's records too.
logger = logging.getLogger("kiro_crew.dashboard.handlers.usage")


_CACHE_TTL = 2 * 60


# Cache for the raw _parse_sessions() result, used by api_usage's
# claude_code/bedrock branch (api_kiro_usage has its own _CACHE of the full
# response). _parse_sessions does a full iterdir + per-file stat + line-by-line
# json.loads of every in-window shard, so it is both TTL-cached (120s) and run
# off the event loop. _SESSIONS_CACHE_LOCK collapses concurrent cold-cache
# requests into a single parse (mirrors api_kiro_usage's _CACHE_LOCK).
# None = unpopulated. A sentinel (not truthiness) so a valid-but-empty parse
# result ({}) is still cached and served from the fast path, rather than
# re-parsing on every call.
_SESSIONS_CACHE: dict[str, Any] | None = None


_SESSIONS_CACHE_TS: float = 0.0


_SESSIONS_CACHE_LOCK = LoopBoundLock()


# Per-transcript counts from the last parse, keyed on the resolved path and
# checked against ``(st_mtime_ns, st_size)``: a refresh reads again only the
# transcripts that changed since. Each parse replaces the whole map with the
# entries it saw, so a deleted transcript leaves it on the next parse. A KAS
# record's entry also holds the times of its tool calls inside the window it
# was read in, which a later parse counts against its own window. The first row's
# timestamp is kept rather than its day, so a new ``timezone`` setting moves the day.
_TRANSCRIPT_COUNTS: dict[str, tuple[int, int, str | None, int, int, array[float]]] = {}


#: The transcript file inside each KAS record directory.
_KAS_MESSAGES = "messages.jsonl"


def _kas_transcripts(
    kas_root: Path, cli_dir: Path
) -> tuple[list[tuple[Path, os.stat_result | None]], int]:
    """The KAS ``messages.jsonl`` paths under ``kas_root`` and the unread directory count.

    The KAS harness writes one record per session as
    ``<kas_root>/<id>/sess_<uuid>/messages.jsonl``, beside kiro-cli's flat ``cli``
    directory, and deletes the record when it tears the session down. A directory
    that disappears during the listing is skipped. One that exists but cannot be
    listed, or a root the path check refuses, leaves its sessions out of the totals
    and is therefore counted as a directory that did not load. How many transcripts
    it holds is unknown, so it is not counted as a transcript.

    Each record directory is opened through the pin that :func:`_pin_listing_dir`
    takes on the root. A link at the name fails that open and is skipped without a
    listing.

    Each path comes with the ``lstat`` of its messages file, read through a pin on
    the record directory, or ``None`` when the record is a link or could not be
    read. :func:`_parse_sessions` uses it to leave the path check to the
    transcripts it reads. A record directory that holds no messages file is left
    out: the record holds only its session.json, or the harness tore it down after
    the listing.
    """
    try:
        root = _pin_listing_dir(kas_root)
    except (FileNotFoundError, NotADirectoryError):
        return [], 0
    except OSError:
        return [], 1
    if root is None:
        # Refused by the path check, as a home on an untrusted network share is:
        # its sessions did not load, so it counts like an unreadable root.
        return [], 1
    found: list[tuple[Path, os.stat_result | None]] = []
    unread_dirs = 0
    with root:
        try:
            names = root.names()
        except (FileNotFoundError, NotADirectoryError):
            return [], 0
        except OSError:
            return [], 1
        for name in names:
            if name == cli_dir.name:
                continue
            try:
                child = root.child_if_real_dir(name)
                if child is None:
                    continue
                with child:
                    for r in child.names():
                        record = _kas_record(child, r) if r.startswith("sess_") else None
                        if record is not None:
                            found.append(record)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                unread_dirs += 1
                continue
    return found, unread_dirs


def _kas_record(
    parent: platform_compat.PinnedDirectory, name: str
) -> tuple[Path, os.stat_result | None] | None:
    """The record *name*'s messages path with its ``lstat``, or ``None`` when it has none.

    The ``lstat`` is read through a pin on the record directory, and is ``None`` when
    the record is a link or the pin could not answer, so the path check decides what
    happens to that transcript. A real record directory without a messages file
    answers ``None``.
    """
    path = Path(parent.path, name, _KAS_MESSAGES)
    try:
        pinned = parent.child_if_real_dir(name)
        if pinned is None:
            return path, None
        with pinned:
            leaf = pinned._lstat(_KAS_MESSAGES)
            if leaf is None and _KAS_MESSAGES not in pinned.names():
                return None
    except OSError:
        return path, None
    return path, leaf


def _pin_listing_dir(path: Path) -> platform_compat.PinnedDirectory | None:
    """A pin on *path* for listing it, or ``None`` when *path* fails the path check.

    The pin opens the canonical path that :func:`validate_file_path` returns, once
    the check has passed. On Windows, opening or listing a link to a UNC share sends
    an SMB authentication request to the share's host. The check therefore fails
    such a link before any open. A link planted at the name after the check fails
    the pin's open instead, and while the pin is held, the directory and its
    ancestors cannot be renamed.

    Only a reparse point that stands for another name is refused (``links_only``),
    so a Windows cloud-files or dedup directory is listed as the directory it is.
    The children that the listing opens through the pin are pinned with
    ``links_only`` too.

    Raises ``OSError`` when the directory does not open, for example when it does
    not exist.
    """
    canonical = validate_file_path(str(path))
    if canonical is None:
        return None
    pinned = platform_compat.pin_directory(canonical, links_only=True)
    return platform_compat.PinnedDirectory(pinned, canonical, links_only=True)


def _count_row(obj: dict, kas: bool) -> tuple[int, int]:
    """The (messages, tool calls) counts that a transcript row adds.

    A kiro-cli row states its kind in a top-level ``kind`` field, and a KAS row
    states it in ``payload.type``. KAS assistant rows include reasoning steps, and of
    those rows a message is one whose ``operationType`` is ``Say``.

    A kiro-cli ``ToolResults`` row answers every tool use of the reply before it,
    one ``toolResult`` in its ``data.content`` per call, so it adds that many tool
    calls; a row that lists none adds one.
    """
    if not kas:
        kind = obj.get("kind", "")
        if kind in ("Prompt", "AssistantMessage"):
            return 1, 0
        if kind != "ToolResults":
            return 0, 0
        data = obj.get("data")
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, list):
            return 0, 1
        results = sum(1 for c in content if isinstance(c, dict) and c.get("kind") == "toolResult")
        return 0, max(results, 1)
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return 0, 0
    row_type = payload.get("type")
    if row_type == "user" or (row_type == "assistant" and payload.get("operationType") == "Say"):
        return 1, 0
    return (0, 1) if row_type == "tool_call" else (0, 0)


def _count_transcript(path: Path, kas: bool) -> tuple[str | None, int, int, array[float]] | None:
    """A transcript's (first stamp, messages, tool calls, call times), or ``None`` when it cannot be read.

    The first stamp is the timestamp of the first row that carries a usable one, or
    ``None`` when no row carries one. The call times are a KAS record's tool calls as epochs,
    oldest first, so a later parse counts the calls of its own window without a read;
    a call without a parseable timestamp sorts last, inside every window. A kiro-cli
    transcript has none.
    """
    first: str | None = None
    msgs = 0
    tools = 0
    calls_at: list[float] = []
    try:
        with path.open("rb") as fh:
            for line in bounded_records(fh, path, label="usage.sessions"):
                try:
                    obj = json.loads(line)
                except (ValueError, RecursionError):  # past the nesting limit
                    continue
                if not isinstance(obj, dict):
                    continue
                if first is None:
                    stamp = str(obj.get("timestamp") or "")
                    if _parse_row_ts(stamp) is not None:
                        first = stamp
                row_msgs, row_tools = _count_row(obj, kas)
                msgs += row_msgs
                tools += row_tools
                if kas and row_tools:
                    called = _parse_row_ts(str(obj.get("timestamp") or ""))
                    calls_at.append(math.inf if called is None else called)
    except (OSError, UnicodeDecodeError):
        return None
    return first, msgs, tools, array("d", sorted(calls_at))


#: The ``surface`` prefix of a background one-liner's row (a title, a tag, a
#: folder suggestion; ``llm_helpers_parts/background_turns.py``). Such a call is
#: no turn of any session, whatever slot it borrows.
_BACKGROUND_CALL_SURFACE_PREFIX = "bg:"


#: The text :func:`_shard_sessions` tests a line for before parsing it: a row a
#: counted provider or harness wrote names it in one of these spellings. A row's
#: ``harness`` is matched as its whole JSON member, because a bare id such as
#: ``pi`` is a substring of most rows (``input``).
_SHARD_COUNTED_NEEDLES = tuple(sorted(_SHARD_COUNTED_PROVIDERS)) + tuple(
    f'"harness": "{harness}"' for harness in sorted(_SHARD_COUNTED_HARNESSES)
)


def _row_messages(obj: dict) -> int:
    """Messages one usage row stands for: the user's prompt, and the reply.

    The same two transcript rows :func:`_count_row` counts for a kiro-cli turn. A
    row marked ``delivered: false`` produced no reply, so it is the prompt alone; a
    row without the field (an older shard) counts both.
    """
    return 1 if obj.get("delivered") is False else 2


def _shard_sessions(days: int) -> tuple[dict[str, tuple[str, int, int | None]], set[str]]:
    """Sessions of :data:`_SHARD_COUNTED_PROVIDERS` and :data:`_SHARD_COUNTED_HARNESSES`
    over the last *days*, from the usage rows, and the KAS sessions the rows hold.

    ``{session: (day, messages, tool calls)}``, the tool calls added up from the
    rows' ``tool_calls`` field, or ``None`` when no row of the session carries
    it (a row written before the field). A session is the row's ``acp_session_id``, else
    its ``transcript`` key, else its ``slot``. Its day is the local day of its earliest row in the window, the
    way a transcript is filed under its first row's day. A row outside the per-row
    epoch cutoff, with no parseable day, with no key, written by a
    background one-liner (:data:`_BACKGROUND_CALL_SURFACE_PREFIX`), or whose slot
    is not a session in its own right (:func:`is_session_slot`, which leaves out
    subagents) is skipped. A shard that cannot be read costs only its own rows.

    A row of :data:`_RECORD_KEEPING_HARNESSES` counts only with its
    ``acp_session_id``, the one key its engine record is named by. The set holds
    every such id of a row inside the window, a skipped row's too, so
    :func:`_parse_sessions` counts none of those records a second time; a session
    whose rows all fall before the window is counted from its record.
    """
    cutoff = time.time() - (days * 86400)
    zone = usage_zone()
    first: dict[str, tuple[float, str]] = {}
    messages: Counter = Counter()
    tools: dict[str, int] = {}
    row_owned: set[str] = set()
    for path in _shards_in_window(days):
        try:
            with path.open("rb") as fh:
                for line in bounded_records(fh, path, label="usage"):
                    # A cheap text test before the parse: most rows are kiro-cli or
                    # KAS turns, and a row whose text holds none of these needles
                    # cannot carry a counted ``provider`` or ``harness``.
                    if not any(needle in line for needle in _SHARD_COUNTED_NEEDLES):
                        continue
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):  # past the nesting limit
                        continue
                    if not isinstance(obj, dict) or obj.get("_type") != "tokens":
                        continue
                    # A name that is not a string (a list, an object) reads as a missing
                    # one: the set tests below would raise on it.
                    provider = obj.get("provider")
                    provider = provider if isinstance(provider, str) else None
                    harness = obj.get("harness")
                    harness = harness if isinstance(harness, str) else None
                    if (
                        provider not in _SHARD_COUNTED_PROVIDERS
                        and harness not in _SHARD_COUNTED_HARNESSES
                    ):
                        continue
                    ts_raw = obj.get("ts")
                    ts_epoch = _parse_row_ts(str(ts_raw or ""))
                    if ts_epoch is None or ts_epoch < cutoff:
                        continue
                    if harness in _RECORD_KEEPING_HARNESSES:
                        sid = obj.get("acp_session_id")
                        if not isinstance(sid, str) or not sid:
                            continue
                        row_owned.add(sid)
                    surface = obj.get("surface")
                    if isinstance(surface, str) and surface.startswith(
                        _BACKGROUND_CALL_SURFACE_PREFIX
                    ):
                        continue
                    slot = obj.get("slot")
                    if isinstance(slot, str) and slot and not is_session_slot(slot):
                        continue
                    day = _parse_row_day(ts_raw, zone)
                    # One conversation per ACP session, as kiro-cli writes one
                    # transcript per session: a cron job or a channel thread reuses
                    # its slot for every run. A row from before the field falls back
                    # to its transcript key, then to its slot (a bare dashboard slot
                    # filed under the session key its chat's transcript rows carry).
                    key = (
                        obj.get("acp_session_id")
                        or obj.get("transcript")
                        or (spend_key_for_slot(slot) if isinstance(slot, str) and slot else None)
                    )
                    if day is None or not isinstance(key, str) or not key:
                        continue
                    messages[key] += _row_messages(obj)
                    row_tools = obj.get("tool_calls")
                    if isinstance(row_tools, int) and not isinstance(row_tools, bool):
                        tools[key] = tools.get(key, 0) + max(row_tools, 0)
                    if key not in first or ts_epoch < first[key][0]:
                        first[key] = (ts_epoch, day)
        except (OSError, UnicodeDecodeError):
            continue
    return {key: (first[key][1], messages[key], tools.get(key)) for key in first}, row_owned


def _parse_sessions() -> dict:
    """Parse local kiro session files for usage analytics."""
    sessions_dir = _sessions_dir()

    cutoff = time.time() - (_SESSIONS_HISTORY_DAYS * 86400)
    daily: Counter = Counter()
    daily_msgs: Counter = Counter()
    daily_tools: Counter = Counter()
    total_sessions = 0
    total_msgs = 0
    total_tools = 0
    all_time_sessions = 0
    # Count of transcript FILES that did not load for any reason (validator
    # refusal, stat failure, read failure) -- surfaced so the page can say the
    # totals are incomplete instead of rendering a silent under-count. The name
    # matches the payload/frontend contract; it is the did-not-load total.
    refused_transcripts = 0
    # Count of session DIRECTORIES that did not load: the refused sessions/cli
    # directory, and a KAS root or record directory that was refused or could not
    # be listed. The number of transcripts inside such a directory is unknown, so
    # it is reported apart from ``refused_transcripts`` rather than added to it.
    unreadable_session_dirs = 0
    zone = usage_zone()
    today_day = usage_day(datetime.now(), zone)

    # Set when the directory could not be read at all. Carried ALONGSIDE the
    # statistics rather than instead of them: every consumer of this payload
    # reads the period keys unconditionally, so an error-only object is not a
    # degraded answer, it is a differently-shaped one.
    read_error: dict[str, str] = {}
    leaves: dict[str, os.stat_result | None] = {}
    try:
        pinned = _pin_listing_dir(sessions_dir)
        if pinned is None:
            # The path check refuses the directory itself when the home is on a
            # network share the UNC gate does not trust. Its transcripts did not
            # load, which the warning reports; an ``error`` here would make the
            # frontend drop the billing that does not depend on transcripts.
            entries = []
            unreadable_session_dirs += 1
        else:
            with pinned:
                names = pinned.names()
                entries = [Path(pinned.path) / name for name in names]
                leaves = {name: pinned._lstat(name) for name in names if name.endswith(".jsonl")}
    except FileNotFoundError:
        # First-run homes have no transcript directory yet; use the same
        # complete zero statistics as an existing, empty directory.
        entries = []
    except OSError as exc:
        # The OSError carries a filesystem path; keep it server-side and report a
        # generic message (the ``error`` field is rendered verbatim in the UI).
        logger.warning("usage: cannot read sessions directory: %s", exc)
        entries = []
        read_error = {
            "error": "cannot read sessions directory",
            "code": "sessions_dir_unreadable",
        }

    transcripts = [(f, False, leaves.get(f.name)) for f in entries if f.suffix == ".jsonl"]
    kas_records, unread_kas_dirs = _kas_transcripts(sessions_dir.parent, sessions_dir)
    unreadable_session_dirs += unread_kas_dirs
    transcripts += [(f, True, leaf) for f, leaf in kas_records]

    # Sessions on a harness that writes none of the transcripts above (Claude
    # Code), and KAS sessions, are counted from their usage rows, tool calls
    # included. A row written before ``tool_calls`` carries none: a KAS record
    # still on disk then adds the tool calls it holds inside the window beyond
    # the rows, and one the rows do not name (a turn written before ``harness``)
    # is counted from the record.
    shard_sessions, row_owned = _shard_sessions(_SESSIONS_HISTORY_DAYS)

    global _TRANSCRIPT_COUNTS
    previous_counts = _TRANSCRIPT_COUNTS
    seen_counts: dict[str, tuple[int, int, str | None, int, int, array[float]]] = {}
    # (mtime, first stamp, messages, tool calls, KAS session id, call times) of every
    # transcript in the window; the id is None for a kiro-cli transcript.
    counted: list[tuple[float, str | None, int, int, str | None, array[float]]] = []

    for f, kas, leaf in transcripts:
        sid = f.parent.name if kas else None
        # The path check gates the READ. It resolves its anchors afresh on every call,
        # so over many transcripts it is most of a refresh's time. The window and the
        # counts cache are therefore asked first, of the regular file the directory
        # pin found at the name: one outside the window is counted and never read,
        # and an unchanged one keeps the counts of the checked read that stored them.
        # A link, an entry the pin could not read, and every transcript that is read
        # take the full check below.
        if leaf is not None and stat.S_ISREG(leaf.st_mode):
            if leaf.st_mtime < cutoff:
                all_time_sessions += sid not in row_owned
                continue
            unchanged = previous_counts.get(str(f))
            if unchanged is not None and unchanged[:2] == (leaf.st_mtime_ns, leaf.st_size):
                seen_counts[str(f)] = unchanged
                counted.append(
                    (leaf.st_mtime, unchanged[2], unchanged[3], unchanged[4], sid, unchanged[5])
                )
                continue
        # Validate path through hooks.py (resolves symlinks, checks sensitive)
        resolved_str = validate_file_path(str(f))
        if resolved_str is None:
            # Counted, not swallowed: a refusal here is indistinguishable
            # from an idle account in the rendered numbers. Aggregated after the
            # loop rather than logged per file. A roaming-profile (UNC) home is
            # refused one level up, at the directory listing, and counted in
            # ``unreadable_session_dirs``.
            refused_transcripts += 1
            continue
        resolved = Path(resolved_str)
        try:
            st = resolved.stat()
        except FileNotFoundError:
            if kas:
                # A KAS record without a messages file is not a failed load: the
                # record holds only its session.json, or the harness deleted it at
                # teardown after the listing.
                continue
            refused_transcripts += 1
            continue
        except OSError:
            # A transcript that validated but cannot be stat'd did not load, so
            # it is dropped from the counts exactly like a refusal. Count
            # it in the same total: the warning's absence promises complete data,
            # so every did-not-load branch must feed it, not just the UNC refusal.
            refused_transcripts += 1
            continue
        mtime = st.st_mtime
        if mtime < cutoff:
            all_time_sessions += sid not in row_owned
            continue

        key = str(resolved)
        cached = previous_counts.get(key)
        if cached is not None and cached[:2] == (st.st_mtime_ns, st.st_size):
            seen_counts[key] = cached
            first, msgs, tools, calls_at = cached[2], cached[3], cached[4], cached[5]
        else:
            parsed = _count_transcript(resolved, kas)
            if parsed is None:
                # Same as the stat branch above: a transcript that could not be
                # read did not load, so it counts toward the incomplete-data
                # warning rather than vanishing from the totals.
                refused_transcripts += 1
                continue
            first, msgs, tools, calls_at = parsed
            # The window only moves on, so a call before it now never counts
            # again: the cache keeps the window's calls alone. shortcut: a wall
            # clock set back leaves the dropped calls out until the record
            # changes; keep every time if a clock that steps back matters here.
            calls_at = calls_at[bisect_left(calls_at, cutoff) :]
            seen_counts[key] = (st.st_mtime_ns, st.st_size, first, msgs, tools, calls_at)
        counted.append((mtime, first, msgs, tools, sid, calls_at))

    for mtime, first, msgs, tools, sid, calls_at in counted:
        if sid in row_owned:
            # Counted from its rows below; a session the rows leave out (a
            # sub-agent, a background call) adds nothing here either. The record
            # holds every turn's tool calls, the rows only the window's turns
            # written since ``tool_calls``, so the session counts the larger of
            # the rows and the record's calls inside the window: the record adds
            # what it holds there beyond the rows. Its calls from before the
            # window stay out, as the window's messages do.
            if sid in shard_sessions:
                in_window = len(calls_at) - bisect_left(calls_at, cutoff)
                extra = max(in_window - (shard_sessions[sid][2] or 0), 0)
                daily_tools[shard_sessions[sid][0]] += extra
                total_tools += extra
            continue
        # Filed under the day of its first row, or of its last write when no row
        # carries a usable time.
        day = (
            _parse_row_day(first, zone)
            or usage_day(datetime.fromtimestamp(mtime), zone).isoformat()
        )

        daily[day] += 1
        total_sessions += 1
        all_time_sessions += 1
        daily_msgs[day] += msgs
        daily_tools[day] += tools
        total_msgs += msgs
        total_tools += tools

    _TRANSCRIPT_COUNTS = seen_counts

    for day, msgs, row_tools in shard_sessions.values():
        daily[day] += 1
        total_sessions += 1
        all_time_sessions += 1
        daily_msgs[day] += msgs
        total_msgs += msgs
        daily_tools[day] += row_tools or 0
        total_tools += row_tools or 0

    if refused_transcripts:
        # Server-side only: %s of a Path is a filesystem path, which the
        # returned payload deliberately never carries (see the listing handler
        # above). Counts every transcript did-not-load branch (validator
        # refusal, stat failure, read failure).
        logger.warning(
            "usage: %d transcript(s) could not be loaded in %s; "
            "the reported session counts exclude them",
            refused_transcripts,
            sessions_dir,
        )
    if unreadable_session_dirs:
        logger.warning(
            "usage: %d session dir(s) under %s could not be read; "
            "the reported session counts exclude their transcripts",
            unreadable_session_dirs,
            sessions_dir.parent,
        )

    # Build daily history sorted by date. Spend comes from the per-turn usage
    # shards, not the transcripts, so a day can carry spend without a transcript
    # (a background slot, a refused file): such a day still gets a row, with
    # zero sessions, so that spend is shown rather than dropped. Counter lookups
    # on those days read 0 without inserting a key.
    spend_by_day = daily_spend(_SESSIONS_HISTORY_DAYS)
    all_days = sorted(set(daily.keys()) | set(spend_by_day.keys()))
    history: list[dict[str, Any]] = []
    for d in all_days:
        spend = spend_by_day.get(d, {})
        credits = spend.get("credits", 0.0)
        cost = spend.get("cost", 0.0)
        row: dict[str, Any] = {
            "date": d,
            "sessions": daily[d],
            "messages": daily_msgs[d],
            "tool_calls": daily_tools[d],
        }
        # Every row records both fields, so presence cannot tell a credit-billed
        # turn from a dollar-billed one. A day whose only spend is dollars (a
        # Claude Code day) leaves ``credits`` off, so the page shows a dash rather
        # than a 0.00 that reads as "nothing was spent". A day with no spend at
        # all keeps its 0.00, as before.
        if credits or not cost:
            row["credits"] = round(credits, 2)
        if cost:
            # Unrounded: formatCost rounds for display, and a round here would
            # double-round a total or turn a fraction of a cent into zero.
            row["cost_usd"] = cost
        history.append(row)

    # Compute period summaries
    week_start = (today_day - timedelta(days=today_day.weekday())).isoformat()
    month_start = today_day.replace(day=1).isoformat()

    today = [h for h in history if h["date"] == today_day.isoformat()]
    week = [h for h in history if h["date"] >= week_start]
    month = [h for h in history if h["date"] >= month_start]

    return {
        "total_sessions": total_sessions,
        "total_messages": total_msgs,
        "total_tool_calls": total_tools,
        "all_time_sessions": all_time_sessions,
        "daily_history": history,
        "today": {
            "sessions": sum(h["sessions"] for h in today),
            "messages": sum(h["messages"] for h in today),
            "tool_calls": sum(h["tool_calls"] for h in today),
        },
        "this_week": {
            "sessions": sum(h["sessions"] for h in week),
            "messages": sum(h["messages"] for h in week),
            "tool_calls": sum(h["tool_calls"] for h in week),
        },
        "this_month": {
            "sessions": sum(h["sessions"] for h in month),
            "messages": sum(h["messages"] for h in month),
            "tool_calls": sum(h["tool_calls"] for h in month),
        },
        "avg_msgs_per_session": round(total_msgs / max(total_sessions, 1), 1),
        "avg_tools_per_session": round(total_tools / max(total_sessions, 1), 1),
        # How many transcript files did not load. Carried in the payload -- not
        # just the server log -- so the page can say the count is incomplete
        # instead of rendering a confident zero.
        "refused_transcripts": refused_transcripts,
        # How many session directories did not load. On a roaming-profile (UNC)
        # home the path check refuses both session directories, so a zero
        # session count with a positive count here is the silent failure this
        # field makes visible. The page reports it without a number, because the
        # transcripts inside those directories were never counted.
        "unreadable_session_dirs": unreadable_session_dirs,
        # Present only when the directory read itself failed. ``api_kiro_usage``
        # keys its no-cache decision on this, and the zeros above are then a
        # SHAPE, not a measurement -- which is why the message has to travel with
        # them rather than replace them.
        **read_error,
    }


async def _cached_parse_sessions() -> dict:
    """Run _parse_sessions() off the event loop with a 120s TTL cache.

    Both usage endpoints call this so neither blocks the aiohttp loop on the
    iterdir + per-file stat + json.loads scan, and a burst of polls reuses one
    parse. A missing sessions directory is parsed into the route's complete zero
    shape; returning a bare ``{}`` would violate the frontend contract.
    """
    global _SESSIONS_CACHE, _SESSIONS_CACHE_TS
    now = time.time()
    # Fast path — lock-free read (double-checked locking, like api_kiro_usage).
    # `is not None` (not truthiness) so a valid-but-empty {} parse is still a hit.
    if now - _SESSIONS_CACHE_TS < _CACHE_TTL and _SESSIONS_CACHE is not None:
        return _SESSIONS_CACHE
    async with _SESSIONS_CACHE_LOCK:
        # Re-check: a concurrent request may have refreshed while we waited, so
        # a burst of cold-cache polls collapses into a single parse.
        now = time.time()
        if now - _SESSIONS_CACHE_TS < _CACHE_TTL and _SESSIONS_CACHE is not None:
            return _SESSIONS_CACHE
        loop = asyncio.get_running_loop()
        sessions = await loop.run_in_executor(None, _parse_sessions)
        if isinstance(sessions, dict) and "error" not in sessions:
            _SESSIONS_CACHE = sessions
            _SESSIONS_CACHE_TS = time.time()
    return sessions


# A cold 30-day session scan can traverse many large JSONL transcripts. Local
# dashboard requests can wait for it, but a phone reaches the gateway through an
# extra transport; waiting for the whole scan leaves its Usage card empty until
# completion. Give cheap scans a small synchronous budget, then return cached
# billing + a truthful refreshing marker while the one shared scan continues.
_USAGE_SESSION_WAIT_SECONDS = 0.05


_USAGE_SESSION_REFRESH_TASK: asyncio.Task[dict[str, Any]] | None = None


def _empty_session_summary() -> dict[str, Any]:
    """Complete zero-shaped session payload used only during a cold refresh."""
    empty_period = {"sessions": 0, "messages": 0, "tool_calls": 0}
    return {
        "total_sessions": 0,
        "total_messages": 0,
        "total_tool_calls": 0,
        "all_time_sessions": 0,
        "daily_history": [],
        "today": dict(empty_period),
        "this_week": dict(empty_period),
        "this_month": dict(empty_period),
        "avg_msgs_per_session": 0.0,
        "avg_tools_per_session": 0.0,
        "refused_transcripts": 0,
        "unreadable_session_dirs": 0,
    }


async def _usage_sessions_snapshot() -> tuple[dict[str, Any], bool]:
    """Return session analytics and whether a slower refresh is still running."""
    global _USAGE_SESSION_REFRESH_TASK

    loop = asyncio.get_running_loop()
    task = _USAGE_SESSION_REFRESH_TASK
    if task is not None and task.done():
        _USAGE_SESSION_REFRESH_TASK = None
        if task.cancelled():
            task = None
        else:
            completed = task.result()
            # Successful production refreshes populate _SESSIONS_CACHE before the
            # task completes. A patched/test refresh or an error result does not;
            # return that one result rather than discarding its only copy. Otherwise
            # continue through freshness below so an expired cache starts a new scan.
            if _SESSIONS_CACHE is None or "error" in completed:
                return completed, False
            task = None
    elif task is not None and task.get_loop() is not loop:
        # Module globals survive pytest/event-loop replacement and embedded
        # gateway restarts. A task cannot be awaited from a different loop.
        if not task.done():
            task.cancel()
        task = None
        _USAGE_SESSION_REFRESH_TASK = None

    now = time.time()
    if now - _SESSIONS_CACHE_TS < _CACHE_TTL and _SESSIONS_CACHE is not None:
        return _SESSIONS_CACHE, False

    if task is None:
        task = loop.create_task(_cached_parse_sessions(), name="usage-session-refresh")
        _USAGE_SESSION_REFRESH_TASK = task

    try:
        sessions = await asyncio.wait_for(asyncio.shield(task), timeout=_USAGE_SESSION_WAIT_SECONDS)
    except asyncio.TimeoutError:
        stale = _SESSIONS_CACHE
        if isinstance(stale, dict) and "today" in stale:
            return stale, True
        return _empty_session_summary(), True
    except Exception:
        if task.done():
            _USAGE_SESSION_REFRESH_TASK = None
        raise

    _USAGE_SESSION_REFRESH_TASK = None
    return sessions, False
