"""Channel-neutral recent-sessions collector.

Every surface that offers a "recent sessions" list — the Slack slash command,
the Slack Home Tab, and a chat channel's ``/sessions`` — needs the same three
answers about each transcript on disk: what it is called, which agent ran it,
and whether it is live. That reading is pure filesystem work with no channel in
it, so it lives here and each surface owns only its own rendering.

Dependency direction stays one-way: this module imports ``config.paths``,
``cron_service.identity``, ``history`` and ``security``, and nothing from
``kiro_crew.slack`` / ``kiro_crew.dashboard``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import history_state_line, history_turn_state
from kiro_crew.config.paths import data_home
from kiro_crew.cron_service.identity import is_stateless_cron_run_key
from kiro_crew.history import transcript_sort_key, transcript_stem
from kiro_crew.history_late_results import merged
from kiro_crew.mrkdwn_title import (
    is_slack_session_key,
    slack_title_text,
    stored_title_is_mrkdwn,
)
from kiro_crew.security import redact
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.session import SessionManager

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_SESSIONS_MAX_MSG_CHARS = 4000
_SESSIONS_MAX_PREVIEW = 5
_SESSIONS_DEFAULT_LIMIT = 10

#: Metadata-line field holding the instant of a session's newest HUMAN turn,
#: written by the dashboard slot save (``chat_persistence._save_slot_to_history``)
#: and read here as the ranking key. It sits on line 0, so ranking on it costs one
#: line per candidate rather than a transcript read, and it is CONTENT: unlike
#: ``st_mtime`` it survives archival, consolidation, rotation, backup and
#: migration, none of which are conversation activity.
_META_LAST_USER_AT = "last_user_at"

_SESSION_KIND_DASHBOARD = "dashboard"
_SESSION_KIND_TASKRUNNER = "taskrunner"
_SESSION_KIND_OTHER = "other"


def _sessions_dir() -> Path:
    """Sessions directory, resolved per call against the live data home.

    Never captured at import: an import-time binding freezes the data home and
    defeats pod isolation, the lazy legacy-home migration and test isolation.
    A caller that owns its own override passes ``sessions_dir=`` instead of
    shadowing this — there is one override knob, not two.
    """
    return data_home() / "sessions"


def _rank_by_human_activity(jsonl: Path, mtime: float) -> float:
    """Rank *jsonl* by its newest human turn, falling back to *mtime*.

    Returns epoch seconds: the transcript's recorded human turn when it has a
    usable one, and *mtime* otherwise.

    ``st_mtime`` records the last WRITE, and a write is machine activity: a cron
    wake, a monitor loop, a subagent turn, an auto-title refresh and any bulk
    maintenance pass over the directory all advance it although nobody read the
    session. A pass that iterates in activity order INVERTS the list outright,
    because the freshest session is rewritten first and so ends up holding the
    oldest stamp. A recorded human turn has none of those properties: it is
    content, so archival, consolidation, rotation, backup and migration all leave
    it alone.

    Costs ONE line, and the small file a newer turn's time is kept in
    (``history_turn_state``). Line 0 is always the metadata line -- every writer in
    ``history`` rewrites it in place instead of appending a second record -- so a
    stamp that is missing, malformed, or not on a metadata line costs a single
    ``readline`` and falls back rather than raising.
    """
    try:
        with jsonl.open(encoding="utf-8") as fh:
            first = fh.readline()
    except (OSError, UnicodeError):
        # Unreadable, deleted between the glob and this open, or not valid UTF-8.
        # The decode case is why ``UnicodeError`` is caught and not merely
        # tolerated: this runs for EVERY candidate before the ``limit`` break, so
        # one corrupt transcript anywhere in the directory would otherwise raise
        # out through the collector and render "Sessions unavailable" on every
        # surface, on every scan, until someone deleted the file. A
        # ``UnicodeDecodeError`` is a ``ValueError``, so the I/O clause alone does
        # not stop it. Rank by mtime; the read loop below skips the file if it is
        # still unreadable there.
        return mtime
    if not first:
        return mtime
    try:
        head = json.loads(first.strip())
    except ValueError:
        # Covers json.JSONDecodeError, which subclasses ValueError.
        return mtime
    if not isinstance(head, dict) or head.get("_type") != "metadata":
        return mtime
    stamped = history_turn_state.overlay(head, jsonl).get(_META_LAST_USER_AT)
    if not isinstance(stamped, str) or not stamped:
        return mtime
    try:
        bucket, seconds = transcript_sort_key(stamped)
    except (ValueError, OverflowError, OSError):
        # A stamp can PARSE and still be unusable. ``transcript_sort_key``
        # resolves a naive value with ``astimezone()``, which raises at the
        # representable boundary -- measured, not hypothetical: "year 0 is out of
        # range" for ``0001-01-01T00:00:00`` and "year 10000" for
        # ``9999-12-31T23:59:59`` -- and ``timestamp()`` can overflow on some
        # platforms. This helper promises that a bad stamp costs one readline and
        # falls back, so the CONVERSION has to sit inside that promise too:
        # otherwise one such file raises out through the collector and every
        # surface renders "Sessions unavailable" on every scan until someone
        # deletes it.
        return mtime
    if bucket != 0:
        # Unparseable. ``transcript_sort_key`` reports that through its BUCKET,
        # and pairs it with a fallback epoch of 0.0 -- so a rank taken from its
        # seconds alone would not merely be wrong, it would pin the session to
        # 1970 and bury it below every other row permanently. The file's mtime is
        # a real instant, so fall back to it: a corrupt stamp costs the session
        # its precision, not its place in the list.
        return mtime
    return seconds


def _is_untabbed_stateless_run(jsonl: Path, key: str) -> bool:
    """True when *jsonl* is one fire of a stateless cron job that opened no chat tab.

    Such a job writes a transcript per fire (``cron_<job>_<run>``) and the residue
    prune keeps each job's newest 20 of them, so ranked by mtime they take every
    slot of the list from the conversations it exists to show. Session search
    leaves them out for the same reason (``history_search._searchable``), with the
    same exception: a ``new_chat_per_run`` run that opened its own tab is tagged
    ``cron_run="tab"`` and is a conversation. Costs one line, and only for a key
    of that shape.
    """
    if not is_stateless_cron_run_key(key):
        return False
    try:
        with jsonl.open(encoding="utf-8") as fh:
            head = json.loads(fh.readline().strip() or "null")
    except (OSError, ValueError):
        # ValueError covers a decode failure and a line that is not JSON.
        return True
    return not (isinstance(head, dict) and head.get("cron_run") == "tab")


# ---------------------------------------------------------------------------
# Classification + default titles
# ---------------------------------------------------------------------------


def _classify_session_key(key: str) -> str:
    """Classify a session key as ``dashboard``, ``taskrunner``, or ``other``."""
    if key.startswith("dashboard:") or key.startswith("dashboard_"):
        return _SESSION_KIND_DASHBOARD
    if key.startswith("taskrunner:") or key.startswith("taskrunner_"):
        return _SESSION_KIND_TASKRUNNER
    return _SESSION_KIND_OTHER


def _default_session_title(key: str, kind: str) -> str:
    """Build a default title for a session that has no metadata title.

    The taskrunner branch drops the leading ``taskrunner_`` plus the next
    segment so that on-disk keys like ``taskrunner_run_<task_id>`` (from
    ``taskrunner.py`` after ``_safe_key`` colon→underscore mangling) render as
    ``Task Runner <task_id>`` instead of ``Task Runner run_<task_id>``.
    """
    if kind == _SESSION_KIND_DASHBOARD:
        if ":" in key:
            return f"Dashboard {key.split(':', 1)[1]}"
        # Defensive: _collect_recent_sessions normalises ``dashboard_xxx`` to
        # ``dashboard:xxx`` before classifying, so this branch is unreachable
        # via the canonical path. Kept for callers that pass raw filenames.
        if "_" in key:
            return f"Dashboard {key.split('_', 1)[1]}"
    if kind == _SESSION_KIND_TASKRUNNER:
        if ":" in key:
            return f"Task Runner {key.split(':', 2)[-1]}"
        if "_" in key:
            return f"Task Runner {key.split('_', 2)[-1]}"
    return key


# ---------------------------------------------------------------------------
# Dismissal
# ---------------------------------------------------------------------------


def _resolved_session_key(stem_key: str, sessions: "SessionManager | None") -> str:
    """The real session key behind a transcript filename, where one is knowable.

    ``history._safe_key`` folds every ``:`` in a session key to ``_`` to build
    the filename, and that fold is not reversible: nothing in
    ``slack_C123.1700000000`` says which underscores were colons. Two cases can
    still be answered:

    * ``dashboard_`` has exactly one colon, at a fixed position, so *stem_key*
      arrives already unfolded from the caller;
    * a CHANNEL session's unfolded key is held by the session map, and
      ``SessionManager.channel_key_for_stem`` is the only authority on it. An
      empty answer means "not knowable", and then the folded spelling stands.

    Getting this wrong is not cosmetic here. The key decides ``has_session``,
    so a live Slack conversation read under its folded spelling looks idle --
    which now means its row is HIDDEN if it carries a dismissal, and the End
    button on that row carries a key naming no live session, so it writes the
    dismissal without stopping the process it appeared to end. It is also the
    key the Resume and End buttons carry, so the resolved spelling is what
    makes those buttons address the session the channel is actually running.

    *sessions* is duck-typed (the collector documents only ``has_session``), so
    the resolver is optional and its absence simply leaves the fold in place.

    The answer is VERIFIED rather than trusted: it counts only when folding it
    back reproduces the stem that was asked about, the same check
    ``messaging.session_resume`` applies to this resolver. Binding a row to a
    key the filename does not fold to would put the End button on one
    conversation and the transcript of another.
    """
    resolve = getattr(sessions, "channel_key_for_stem", None)
    if not callable(resolve):
        return stem_key
    try:
        resolved = str(resolve(stem_key) or "")
    except Exception:  # noqa: BLE001 - a listing must not fail on a map read
        logger.debug("sessions view: stem resolve failed for %s", stem_key, exc_info=True)
        return stem_key
    if not resolved or transcript_stem(resolved) != stem_key:
        return stem_key
    return resolved


def _row_is_ended(*, dismissed: bool, active: bool) -> bool:
    """True when a row has been dismissed and is not live again.

    THE definition of "ended" for every surface that lists sessions, so the
    End button, the row marker and the opt-in cannot drift apart.

    *dismissed* is the transcript metadata's ``closed`` flag — the durable
    record that the user put this conversation away, written by the Slack End
    button and by a dashboard tab close. There is one such record per
    transcript: a tab and its channel conversation share the file, so a
    dismissal is stored once and every surface reads the same one.

    A live session outranks the flag. ``has_session`` is true only while a
    process is actually serving the key, so a resumed conversation is back in
    the list immediately, without waiting for anyone to rewrite the file.

    The flag alone otherwise decides, and deliberately **not** "unless the
    file was written after the dismissal", which is how
    ``dashboard.channel_slots._close_stands`` reads the same flag for the
    dashboard's own listing. The two surfaces are answering different
    questions. That one asks whether a conversation outran a closed tab and
    compares against the channel's last write. This one asks whether the user
    still wants the row, and background housekeeping writes the file without
    the user doing anything — consolidation on end, skill extraction, an
    auto-title. Letting any write undo the dismissal would put the row
    straight back, which is the behaviour End is supposed to stop.
    """
    return dismissed and not active


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------


def _collect_recent_sessions(
    sessions: "SessionManager | None" = None,
    *,
    limit: int = _SESSIONS_DEFAULT_LIMIT,
    kind: "str | Iterable[str] | None" = None,
    sessions_dir: Path | None = None,
    with_messages: bool = True,
    include_ended: bool = False,
) -> list[dict]:
    """Read JSONLs under ``<config_dir>/sessions/`` and return a sorted list.

    Each row: ``{key, title, agent, mtime, active, ended, kind, msgs}`` where
    ``msgs`` is a list of ``{"role": str, "content": str}`` dicts (last
    ``_SESSIONS_MAX_PREVIEW`` user/assistant messages, truncated to
    ``_SESSIONS_MAX_MSG_CHARS`` chars but **not** redacted — redaction
    happens in ``_build_sessions_blocks`` via ``session_task_card``).

    *sessions* is an optional ``SessionManager``-like object exposing
    ``has_session(key) -> bool`` for the active marker. Pass ``None`` to
    skip the active check (returned ``active`` will always be ``False``).

    *kind* filters by ``_SESSION_KIND_*``. Accepts a single kind string,
    an iterable of kinds (the Home Tab uses this to fetch dashboard +
    taskrunner in a single directory scan), or ``None`` for no filter.

    *include_ended* keeps rows the user has dismissed. Default ``False``: a
    dismissed row is what the End button promises to take away, and leaving
    it in means End appears to do nothing while the row still competes for
    one of *limit* slots. See :func:`_row_is_ended` for what counts.

    Sorted by last HUMAN activity descending, capped at *limit*. The rank key is
    a session's ``last_user_at`` metadata stamp when it has one and its
    ``st_mtime`` when it does not, because mtime measures machine activity: a
    cron wake, a monitor loop, a subagent, or any bulk pass over the directory
    rewrites the file and reorders the whole list, and a pass that iterates in
    activity order inverts it. The kind filter still needs no file open (kind
    comes from the filename stem), and the rank costs ONE line per candidate --
    line 0 is always the metadata line -- so only the newest *limit*
    matching transcripts are read in FULL. It is the whole-transcript reads that
    stay capped at *limit*, not the scan: the one-line rank read does grow with
    the directory, by one open and one short read per file, which is what a
    content-based rank costs and what ``stat`` cannot answer.

    Three things are skipped: an empty file, an unreadable one, and a
    dismissed row. Skipping keeps going down the rank order rather than ending
    the scan, so the result still holds *limit* rows whenever enough usable
    transcripts exist. The first two are corrupt-file cases; a dismissal is an
    ORDINARY state, so with the *n* highest-ranked rows dismissed, *n*
    transcripts are read and discarded before the first row is kept. That cost
    is accepted rather than avoided, because the flag lives on the metadata
    line and cannot be read from ``stat``, and because the alternative --
    letting a dismissed row hold its slot -- is the bug this exists to fix. It
    is bounded by the directory and cheap to bound further:
    ``with_messages=False`` reads line 0 and the last state line, which is where the
    flag is. Finding that line searches a file once (``history_state_places``).

    A stateless cron job's per-run transcript never becomes a candidate (see
    :func:`_is_untabbed_stateless_run`).

    This function performs synchronous filesystem I/O (directory scan plus
    up to *limit* whole-file reads plus one per skipped candidate, each
    bounded only by transcript size).
    Callers on the asyncio event loop MUST use
    :func:`_collect_recent_sessions_off_loop` instead of calling this
    directly — a multi-MB transcript read on the loop stalls every other
    task, including the loop-watchdog heartbeat.
    """
    # A configured limit below 1 cannot render anything: the read loop breaks on
    # ``len(rows) >= limit`` before it opens a file, so 0 and every negative
    # value produce an empty list and the surface silently stops working. Treat
    # such a value as unset rather than as "show nothing" -- an operator turning
    # the list off disables the surface, and this is the one chokepoint every
    # caller passes through, so no surface can skip the guard.
    #
    # Coerced rather than compared directly: the value now arrives from config
    # (``slack.sessions_limit``) through a caller that may hold a stub or a
    # hand-edited file, and an uncomparable value here would raise INSIDE each
    # surface's try block -- turning a bad number into "Sessions unavailable"
    # plus an error audit instead of a list.
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = _SESSIONS_DEFAULT_LIMIT
    if limit < 1:
        limit = _SESSIONS_DEFAULT_LIMIT
    sessions_dir = sessions_dir if sessions_dir is not None else _sessions_dir()
    if not sessions_dir.exists():
        return []

    if kind is None:
        kinds_set: set[str] | None = None
    elif isinstance(kind, str):
        kinds_set = {kind}
    else:
        kinds_set = set(kind)

    # Pre-scan: classify + stat every entry WITHOUT reading it, then sort
    # newest-first so the read loop below opens at most ``limit`` valid
    # transcripts instead of every file in the directory.
    candidates: list[tuple[float, float, Path, str, str]] = []
    for jsonl in sessions_dir.glob("*.jsonl"):
        if jsonl.is_symlink():
            continue
        raw_key = jsonl.stem
        # Restore canonical session key form (filenames replace ':' with '_').
        if raw_key.startswith("dashboard_"):
            key = "dashboard:" + raw_key[len("dashboard_") :]
        else:
            key = raw_key

        row_kind = _classify_session_key(key)
        if kinds_set is not None and row_kind not in kinds_set:
            continue
        if _is_untabbed_stateless_run(jsonl, key):
            continue

        try:
            mtime = jsonl.stat().st_mtime
        except OSError:
            # Deleted between glob and stat — skip.
            continue
        rank_ts = _rank_by_human_activity(jsonl, mtime)
        candidates.append((rank_ts, mtime, jsonl, key, row_kind))

    # Stable sort keyed on the human-activity rank only, so entries that tie on
    # it keep directory-enumeration order (the same tie order the mtime sort
    # had). A file with no recorded human turn ties on its mtime instead, so the
    # two populations interleave on one timeline rather than one preceding the
    # other wholesale.
    candidates.sort(key=lambda c: c[0], reverse=True)

    rows: list[dict] = []
    for _rank_ts, mtime, jsonl, key, row_kind in candidates:
        if len(rows) >= limit:
            break

        try:
            if with_messages:
                data = history_state_line.folded(jsonl.read_bytes())
                lines = data.decode("utf-8").splitlines()
            else:
                # Only the metadata is needed, and it is ALWAYS line 0: every writer
                # in ``history`` rewrites ``lines[0]`` in place rather than appending
                # a second record. So read one line instead of pulling a transcript
                # that can be multiple MB into memory to throw all but its header
                # away. This is the saving the parameter exists for; skipping only
                # the ``msgs`` append would leave the read cost untouched.
                # The chat's close can be on a later line, which is looked up for it.
                with jsonl.open("rb") as raw:
                    head = history_state_line.head_with_state(raw.readline(), raw, jsonl)
                lines = [head.decode("utf-8")] if head else []
        except (OSError, UnicodeError):
            # UnicodeError alongside the I/O clause for the same reason the rank
            # helper catches it, and this is a SECOND decode site the helper
            # cannot cover: a transcript whose line 0 decodes but whose body does
            # not reaches here, and one such file would take down the whole list
            # instead of costing its own row. Skipping keeps the scan walking
            # down the rank order.
            continue
        if not lines:
            continue

        title = ""
        agent = "kirocrew"
        dismissed = False
        msgs: list[dict] = []
        saved: list[dict] = []

        for line in lines:
            try:
                d = json.loads(line.strip())
            except ValueError:
                # Covers json.JSONDecodeError, which subclasses ValueError.
                continue
            if not isinstance(d, dict):
                continue
            if d.get("_type") == "metadata":
                title = d.get("title") or title
                if (
                    title
                    and is_slack_session_key(key)
                    and stored_title_is_mrkdwn(title, d.get("title_origin"))
                ):
                    # Stored raw by an earlier build: read as plain text. A
                    # person's rename and a non-string title are left as stored.
                    title = slack_title_text(title)
                agent = d.get("agent") or agent
                dismissed = bool(d.get("closed"))
                continue
            if with_messages:
                saved.append(d)

        # A reply's last word can be on a later row of the file.
        for d in merged(saved):
            role = d.get("role", "")
            if role not in ("user", "assistant"):
                continue
            content = (d.get("content") or "")[:_SESSIONS_MAX_MSG_CHARS]
            # Upstream truncation bounds the in-memory ``rows`` list before
            # rendering; ``session_task_card._msg_elements`` truncates again
            # to the same limit when building Block Kit text.
            if content:
                msgs.append({"role": role, "content": content})

        if not title:
            title = _default_session_title(key, row_kind)

        # Resolved HERE and not in the pre-scan: the resolver walks the session
        # map, so doing it per candidate would make the scan cost grow with the
        # directory, which the pre-scan exists to avoid. One resolve per
        # candidate READ, which is *limit* kept rows plus the skipped ones --
        # not *limit* flat, for the reason the read-count paragraph above gives.
        row_key = _resolved_session_key(key, sessions)
        active = bool(sessions and sessions.has_session(row_key))
        ended = _row_is_ended(dismissed=dismissed, active=active)
        if ended and not include_ended:
            continue
        rows.append(
            {
                "key": row_key,
                "title": title[:80],
                "agent": agent,
                "mtime": mtime,
                "active": active,
                "ended": ended,
                "kind": row_kind,
                "msgs": msgs[-_SESSIONS_MAX_PREVIEW:],
            }
        )

    return rows


async def _collect_recent_sessions_off_loop(
    sessions: "SessionManager | None" = None,
    *,
    limit: int = _SESSIONS_DEFAULT_LIMIT,
    kind: "str | Iterable[str] | None" = None,
    sessions_dir: Path | None = None,
    with_messages: bool = True,
    include_ended: bool = False,
) -> list[dict]:
    """Run :func:`_collect_recent_sessions` in a worker thread.

    The collector does synchronous filesystem I/O (a directory scan plus up
    to *limit* whole-transcript reads, each bounded only by transcript
    size). Run on the event loop, that starves every other task — including
    the loop-watchdog heartbeat, which hard-exits the process after
    sustained silence. This wrapper is the single chokepoint async callers
    must use; it keeps the offload decision out of each call site.

    The collector is safe to run off-loop: it is pure I/O + parsing, and
    the only shared-state touch is ``SessionManager.has_session``, a plain
    dict-membership read.

    *sessions_dir* overrides where to read, for a surface that owns its own
    data-home override; ``None`` resolves the live home per call.

    *with_messages* builds the ``msgs`` preview. Pass ``False`` when the caller
    renders only the title, agent and active marker: the preview is the whole
    reason each transcript is read to the end and JSON-parsed line by line, so a
    caller that discards it otherwise pays a multi-MB read per row for nothing.
    A ``False`` row still carries ``msgs``, as an empty list, so the shape does
    not fork.

    *include_ended* keeps rows the user dismissed with End; see
    :func:`_collect_recent_sessions`.
    """
    return await asyncio.to_thread(
        _collect_recent_sessions,
        sessions,
        limit=limit,
        kind=kind,
        sessions_dir=sessions_dir,
        with_messages=with_messages,
        include_ended=include_ended,
    )


async def collect_recent_sessions_audited(
    sessions: "SessionManager | None" = None,
    *,
    caller: str,
    source: str,
    limit: int = _SESSIONS_DEFAULT_LIMIT,
    kind: "str | Iterable[str] | None" = None,
    with_messages: bool = True,
) -> list[dict] | None:
    """The collector plus its SEL audit, as one call. ``None`` = already audited.

    Reading this directory reaches into the operator's data home and hands what it
    finds to an external surface, so the read is audited — on BOTH outcomes. The
    failure path is the one that matters most and the one easiest to leave out: an
    I/O error that is not audited makes the access attempt invisible to the
    security pipeline, which is exactly when knowing someone asked is worth most.

    Every surface that lists sessions owes the same two events with the same
    resource strings, so they live here rather than being re-typed per channel —
    a fourth copy is how one of them ends up auditing only the success.

    *caller* and *source* are the audit's subject and surface (e.g. a session key
    and ``"telegram"``). Returns the rows, or ``None`` when the collector failed
    and the caller only has to choose its own wording.

    No ``include_ended`` passthrough: this wrapper has no callers yet, so the
    parameter would be a surface nothing exercises. Add it with the first caller
    that needs it.
    """
    try:
        rows = await _collect_recent_sessions_off_loop(
            sessions, limit=limit, kind=kind, with_messages=with_messages
        )
    except Exception as exc:
        sel().log_api_access(
            caller=caller,
            operation=f"{source}.sessions_data_access",
            outcome="error",
            source=source,
            resources="0 sessions read (collector failed)",
            # Redact-then-truncate, so truncation cannot split a credential
            # pattern out of the matcher's reach.
            error=redact(str(exc))[:200],
        )
        logger.exception("%s: recent-sessions collector failed", source)
        return None
    sel().log_api_access(
        caller=caller,
        operation=f"{source}.sessions_data_access",
        outcome="allowed",
        source=source,
        resources=f"{len(rows)} sessions read",
    )
    return rows
