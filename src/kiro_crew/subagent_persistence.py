"""Subagent persistence — disk I/O for agent folders.

Each subagent gets a folder at ``~/.kiro/crew/subagents/{id}/`` containing:
- ``state.json``   — running state (task, PID, turns, last_tool)
- ``result.txt``   — streamed result text
- ``tombstone.json`` — written on abnormal exit only
"""

from __future__ import annotations

import asyncio
import heapq
import importlib as _importlib
import json
import logging
import os
import re
import shutil
import sys as _sys
import tempfile
import threading
import time
import weakref
from collections.abc import Collection
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Callable, NamedTuple, Protocol

import kiro_crew._facade_mirror as _facade_mirror
from kiro_crew import platform_compat, released_sessions, sandbox_launch_mark
from kiro_crew.acp.types import PROVIDER_LABEL_DEFAULT
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.claude_transcripts import (
    claude_project_dir_name,
    delete_claude_session_files,
    is_claude_provider_label,
)
from kiro_crew.agent_sdk.codex_transcripts import (
    delete_codex_session_files,
    is_codex_provider_label,
)
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.bounded_read import bounded_read
from kiro_crew.config.paths import data_home, kiro_sessions_dir
from kiro_crew.execution_context import ExecutionContext
from kiro_crew.jsonl_util import rotate_jsonl_at
from kiro_crew.owner_only_files import ensure_directory, owner_only_opener_for
from kiro_crew.providers.cleanup import _is_safe_path
from kiro_crew.security import is_sensitive_path, redact_credentials, redact_exfiltration_urls
from kiro_crew.subagent_persistence_dismissals import (
    _PANEL_APP_CAP,
    _PANEL_ID_CAP,
    _PANEL_PARENT_SESSION_CAP,
    DISMISSAL_FAILED,
    DISMISSAL_NO_FOLDER,
    DISMISSAL_RECORDED,
    _delete_panel_dismissal,
    dismissed_panel_ids,
    panel_dismissal_recorded,
    prune_orphan_panel_dismissals,
    record_panel_dismissal,
    record_panel_dismissal_outcome,
)
from kiro_crew.subagent_persistence_layout import (
    _CLEANUP_IDENTITY_LOCK,
    _LIVE_CLEANUP_HINTS,
    _LIVE_CLEANUP_IDENTITIES,
    _RUN_WORKTREE_FILE,
    SUBAGENT_CONVERSATION_PREFIX,
    _agent_dir,
    _CleanupIdentitySweepReader,
    _delete_cleanup_identities_file,
    _live_cleanup_identities,
    _merge_cleanup_identity_records,
    _parse_run_worktree_file,
    _read_cleanup_identities_file,
    _subagents_dir,
    agent_dir_for_display,
    has_live_cleanup_identity,
    logger,
    publish_live_cleanup_hint,
    publish_live_cleanup_identity,
    read_run_worktree_record,
    remember_live_cleanup_identity,
    subagent_id_from_conversation_key,
    trusted_cleanup_identity_record,
    write_run_worktree_record,
)
from kiro_crew.subagent_persistence_state import (
    RetentionPromotionResult,
    _acquire_retention_locks,
    _read_state_at,
    _read_tombstone_at,
    _release_retention_locks,
    bind_session_memory_mode,
    create_agent_folder,
    promote_retention,
    read_run_agent_selection,
    read_run_app,
    read_run_execution,
    read_run_memory_mode,
    read_run_memory_store,
    read_session_memory_mode,
    read_state,
    read_tombstone,
    tighten_run_memory_mode,
    update_execution_context,
    update_state,
    write_result_chunk,
    write_run_agent,
)
from kiro_crew.subagent_persistence_tombstones import (
    PARENT_END_TOMBSTONE_CAUSE,
    RESTART_TOMBSTONE_CAUSE,
    _finite_time,
    _forget_inherited_session_record,
    clear_leaked_process,
    clear_tombstone,
    delete_agent_folder,
    forget_live_run_state,
    has_owed_tombstones,
    list_leaked_processes,
    list_orphans,
    mark_delivered,
    record_slow_command,
    result_is_whole,
    retry_owed_tombstones,
    settle_delivered_batch,
    write_finished_result,
    write_tombstone,
    write_tombstone_if_absent,
)

#: The one tombstone cause that marks a run whose result reached its parent.
_DELIVERED_CAUSE = "delivered"

#: Named caps on every string a panel record RETAINS. ``keep`` bounds the ROW
#: count only, and a bounded number of unbounded rows is unbounded, so each
#: retained field carries its own limit and a cut field says that it was cut.
_PANEL_TASK_CAP = 2000
_PANEL_AGENT_CAP = 200
_PANEL_ERROR_CAP = 500
_PANEL_RESULT_CAP = 3000
_PANEL_TRUNC_MARKER = " ...(truncated)"

#: Extra bytes read past ``_PANEL_RESULT_CAP`` before redaction runs, so a
#: credential straddling the cut is present whole when it is matched. Bounded on
#: purpose: the alternative is reading the file whole, which the cap exists to
#: refuse. Wide enough for any single token the redactors recognise.
_PANEL_REDACT_MARGIN = 1024


def _panel_keys_plausible(agent_id: str, app: str, parent_session: str) -> bool:
    """Whether every equality key on a record is a plausible size.

    One predicate over all three, so a key added to the record is added here too
    rather than acquiring its own scattered guard.
    """
    return all(
        len(value) <= cap
        for value, cap in (
            (agent_id, _PANEL_ID_CAP),
            (app, _PANEL_APP_CAP),
            (parent_session, _PANEL_PARENT_SESSION_CAP),
        )
    )


#: Ceiling on the scan's own working set, as a multiple of ``keep``. The walk
#: retains at most this many folder candidates at a time, so a registry holding
#: hundreds of thousands of folders costs what one holding a hundred costs.
#: Above ``keep`` so a run of skipped folders still leaves depth to fill a page.
_PANEL_CANDIDATE_MULTIPLE = 4

#: Terminal values a tombstone may record, and which of them is a user stop.
_PANEL_OUTCOMES = ("completed", "failed", "stopped")


def _clamp(text: str, cap: int) -> str:
    """Return *text* within *cap*, ending in the marker when it had to be cut.

    The marker IS the truncation report: it travels inside the value to every
    reader, so no separate flag has to be carried and kept in step.
    """
    if len(text) <= cap:
        return text
    return text[:cap] + _PANEL_TRUNC_MARKER


def _redact_then_clamp(text: str, cap: int) -> str:
    """Redact the WHOLE value, then clamp it.

    Order matters and this is the order the native card path already requires: a
    credential cut at the cap first loses the tail its pattern needs, so the
    consumers' own redaction cannot match the fragment that survives. Redacting
    before the cut leaves nothing for the boundary to split.
    """
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    return _clamp(text, cap)


def _record_memory_mode(state: dict) -> str:
    """The run's memory mode, from the top-level field or the execution record.

    Answers ``""`` when neither spells one, which every caller treats as "not
    persistent". Failing closed here costs at most one card; failing open would
    put an incognito run's task text on screen.
    """
    mode = state.get("memory_mode")
    if isinstance(mode, str) and mode:
        return mode
    execution = state.get("execution_context")
    if isinstance(execution, dict):
        nested = execution.get("memory_mode")
        if isinstance(nested, str) and nested:
            return nested
    return ""


def _record_app(state: dict) -> str:
    """The app that executed the run, from the top level or the execution record.

    Answers ``""`` for a run no app owns, which is a real value and not a
    fallback: a slot a person created has no app owner either, so the two compare
    equal and a human run replays to a human slot.
    """
    app = state.get("app")
    if isinstance(app, str) and app:
        return app
    execution = state.get("execution_context")
    if isinstance(execution, dict):
        nested = execution.get("app")
        if isinstance(nested, str) and nested:
            return nested
    return ""


def classify_persisted_ending(
    agent_dir: Path,
    tombstone_read: tuple[dict | None, bool] | None = None,
    state: dict | None = None,
) -> tuple[str, str, bool]:
    """How a run on disk ended, as ``(outcome, error, stopped)``.

    The ONE classification site, shared by the panel list and the single-card
    read, so one folder cannot read "completed" in a list and "Orphaned:
    delivered" when opened. Takes the resolved folder so callers resolve it once.
    A caller that already read the tombstone passes that ``_read_tombstone_at``
    pair as *tombstone_read*, so the file is opened once and every field the
    caller uses comes from the same version of it.

    The tombstone's ``outcome`` wins over its ``cause``: a user stop is
    ``stopped`` there, while ``cause`` alone would report it as a failure.
    ``detail`` carries the specific reason where ``cause`` is a coarse bucket.

    With no tombstone, the run's *state* decides, so both readers pass the one they
    read. A completed run records its whole answer there at its ending and gets its
    tombstone only when that answer is delivered. From the tombstone alone the list
    would leave the run out until then, and the turn it is delivered to may be the one
    asking, which would wait for a tombstone its own end writes.

    With neither, NOTHING recorded an ending, so this answers ``""`` and callers
    skip the folder until the orphan reconciler writes one; calling it
    ``completed`` would show a green card for a run the restart killed. A
    tombstone PRESENT but unreadable is reported as an unknown cause.
    """
    if tombstone_read is None:
        tombstone_read = _read_tombstone_at(agent_dir / "tombstone.json")
    tombstone, present = tombstone_read
    if tombstone is None:
        if present:
            return "failed", "Orphaned (unknown cause)", False
        whole = state is not None and result_is_whole(state)
        return ("completed" if whole else ""), "", False
    recorded = tombstone.get("outcome")
    cause = str(tombstone.get("cause") or "")
    if recorded in _PANEL_OUTCOMES:
        outcome = str(recorded)
    elif cause == _DELIVERED_CAUSE:
        outcome = "completed"
    else:
        outcome = "failed"
    if outcome == "stopped":
        # A stop is not an error, and the consumers drop error text for it.
        return outcome, "", True
    if outcome == "completed":
        return outcome, "", False
    detail = str(tombstone.get("detail") or "")
    return outcome, detail or f"Orphaned: {cause or 'unknown'}", False


def _panel_result_text(agent_dir: Path) -> str:
    """Capped result text for a panel record, or ``""`` when unreadable."""
    path = agent_dir / "result.txt"
    if is_sensitive_path(str(path)):
        return ""
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            # Read a bounded MARGIN past the cap so a credential straddling the
            # cut is present whole when redaction runs, and one byte past that so
            # a value exactly at the cap is not marked as cut. The margin keeps
            # the read bounded; nothing here reads the file whole.
            text = bounded_read(handle, _PANEL_RESULT_CAP + _PANEL_REDACT_MARGIN + 1)
    except OSError:
        return ""
    return _redact_then_clamp(text, _PANEL_RESULT_CAP)


def _result_written_at(agent_dir: Path) -> float:
    """When the run's own output last reached disk, or ``0.0`` when it never did.

    Only the run writes ``result.txt`` (as output streams, and once more at its
    ending before ``result_complete``); delivery and retention only read or
    remove it, so its mtime is when the run stopped producing. That is the run's
    ending only for a completed run: the other endings leave a file under the cap
    as it streamed. A run with no output has no file, and the caller falls back
    to the tombstone, or without one to the state's ``updated_at``.
    """
    try:
        return _finite_time((agent_dir / "result.txt").stat().st_mtime)
    except OSError:
        return 0.0


def resumed_as_of(tombstone: dict | None) -> str:
    """The run id a restart's resume continues this run under, or ``""``.

    ``resume_and_settle`` writes ``recovery_action: "resumed"`` and ``resumed_as``
    on the old run's tombstone. Only an id-shaped value is returned, so a read that
    echoes it never carries a path or free text.
    """
    resumed_as = (tombstone or {}).get("resumed_as")
    if (
        (tombstone or {}).get("recovery_action") == "resumed"
        and isinstance(resumed_as, str)
        and resumed_as.isalnum()
    ):
        return resumed_as
    return ""


def _panel_record(agent_id: str, *, cutoff: float, include_result: bool) -> dict | None:
    """One panel record, or ``None`` when the folder supplies no usable one."""
    state = read_state(agent_id)
    if state is None:
        return None
    if _record_memory_mode(state) != "persistent":
        return None
    parent_session = str(state.get("parent_session") or "")
    if not parent_session:
        # Without an owning conversation there is no slot to route a frame to,
        # and an empty slot is read by older clients as the active one.
        return None
    try:
        agent_dir = _agent_dir(agent_id)
    except ValueError:
        return None
    app = _record_app(state)
    if not _panel_keys_plausible(agent_id, app, parent_session):
        # An equality key this size is refused outright: clamping one would make
        # it compare unequal while still reading as a value.
        return None
    started = _finite_time(state.get("started"))
    tombstone_read = _read_tombstone_at(agent_dir / "tombstone.json")
    tombstone = tombstone_read[0]
    ended = _finite_time((tombstone or {}).get("died")) or _finite_time(state.get("updated_at"))
    # The runtime the run recorded on its tombstone (an ending of a run that
    # started writes it, and later writes carry it), the value ``spawn_status``
    # reports. A tombstone that records none (a refusal, a queued stop, a restart
    # with no ending to carry), or no tombstone yet, falls back to a derived span:
    # the end of the RUN, not of its bookkeeping. On the queued and digest-held
    # paths the first tombstone is the delivery acknowledgement, so its ``died``
    # includes the wait for the parent, and the earlier of it and the result file's
    # mtime is taken. That mtime is the ending only for a completed run, which
    # rewrites the file; any other ending leaves it at the last streamed chunk. Only
    # the duration uses these: the age cutoff stays on the latest timestamp, so a
    # just-delivered run stays in the panel.
    elapsed = 0.0
    if (tombstone or {}).get("started") == state.get("started"):
        # A tombstone left by an earlier claim of the row is another run's.
        elapsed = _finite_time((tombstone or {}).get("elapsed"))
    if not elapsed:
        written = _result_written_at(agent_dir)
        ran_until = min(ended, written) if (ended and written) else (ended or written)
        elapsed = ran_until - started if ran_until > started else 0.0
    if max(started, ended) < cutoff:
        return None
    outcome, error, stopped = classify_persisted_ending(agent_dir, tombstone_read, state)
    if not outcome:
        # No ending is recorded yet, so this run has no outcome to show. A card
        # now could only carry an invented one; the folder is picked up on a
        # later read, once the reconciler has written its ending.
        return None
    record: dict = {
        "id": agent_id,
        "task": _redact_then_clamp(str(state.get("task") or ""), _PANEL_TASK_CAP),
        "agent": _redact_then_clamp(str(state.get("agent") or ""), _PANEL_AGENT_CAP),
        "app": app,
        "parent_session": parent_session,
        "started": started,
        "elapsed": elapsed,
        "outcome": outcome,
        "error": _redact_then_clamp(error, _PANEL_ERROR_CAP),
        "stopped": stopped,
    }
    # The run a restart's resume carries this work on under, as the single-card
    # read reports it, so a listing does not show resumed work as a failure.
    if resumed_as := resumed_as_of(tombstone):
        record["resumed_as"] = resumed_as
    if include_result:
        record["result"] = _panel_result_text(agent_dir)
    return record


class PanelRecords(NamedTuple):
    """One panel rebuild's records, plus what the count bound left out.

    The overflow is returned so a panel showing 50 of 51 does not look like one
    showing all 50; every consumer surfaces it once per rebuild.

    ``overflow_is_lower_bound`` says the scan's own candidate window filled up, so
    more admissible folders may exist past it and the count is a floor.
    """

    records: list[dict]
    overflow: int
    overflow_is_lower_bound: bool


def read_panel_records(
    *,
    keep: int,
    max_age_secs: float,
    exclude_ids: Collection[str] = (),
    include_result: bool = False,
    admit: "Callable[[dict], bool] | None" = None,
) -> PanelRecords:
    """Bounded, newest-first run records for rebuilding a subagent panel.

    The durable half of a panel: a replacement gateway has nothing in memory for
    runs it never tracked, so this reads one entry per run folder with the
    fields a terminal panel frame needs.

    ``exclude_ids`` are the ids the caller's live manager holds; those folders
    are skipped, never merged, since a live entry is the authority on its run.
    Runs the user DISMISSED are skipped too, from the durable record the delete
    route leaves, so a dismissed card does not come back.

    ``admit`` is the caller's OWN visibility filter, and it runs before the cap
    rather than after it. Filtering afterwards lets a record the caller may not
    see occupy a slot its own runs need, and makes the overflow count describe a
    population that is not the caller's -- which discloses how many foreign runs
    exist. Applied here, both the cap and the count are the caller's own.

    ``keep`` bounds the burst a caller delivers at once; ``max_age_secs`` bounds
    how far back a rebuild reaches, measured against the run's own times. A row
    count is not a memory bound, so every retained string has its own cap and an
    oversized equality key refuses the record. What ``keep`` cut is COUNTED.

    A non-``persistent`` run writes no folder; a folder whose record spells a
    non-persistent mode is skipped too, however it came to exist.

    Blocking. A caller on the event loop must wrap this in
    :func:`asyncio.to_thread`.
    """
    if keep <= 0:
        return PanelRecords([], 0, False)
    cutoff = time.time() - max_age_secs if max_age_secs > 0 else float("-inf")
    # Dismissals are NOT unioned in: that set would grow with the registry and
    # break the bounded working set. They are probed per candidate below, still
    # BEFORE the heap, so a dismissed folder never takes a visible run's slot.
    skip = set(exclude_ids)
    # One candidate BEYOND ``keep`` must fit, or the overflow could not be seen.
    candidate_cap = max(keep + 1, keep * _PANEL_CANDIDATE_MULTIPLE)
    # A bounded min-heap on mtime caps the walk's working set. Old folders and
    # known ids are dropped before they occupy the heap or cost a state read.
    newest: list[tuple[float, str]] = []
    saturated = False
    try:
        scan = os.scandir(_subagents_dir())
    except OSError:
        return PanelRecords([], 0, False)
    with scan:
        for entry in scan:
            try:
                if not entry.is_dir():
                    continue
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff or entry.name in skip:
                continue
            # After the cheap tests: this one costs a stat.
            if panel_dismissal_recorded(entry.name):
                continue
            if len(newest) < candidate_cap:
                heapq.heappush(newest, (mtime, entry.name))
            else:
                saturated = True
                if mtime > newest[0][0]:
                    heapq.heapreplace(newest, (mtime, entry.name))
    records: list[dict] = []
    overflow = 0
    for _mtime, agent_id in sorted(newest, reverse=True):
        at_cap = len(records) >= keep
        # Past the cap the record itself is not wanted, only the answer to
        # "would this one have been shown", so the result read is skipped.
        record = _panel_record(
            agent_id, cutoff=cutoff, include_result=include_result and not at_cap
        )
        if record is None:
            continue
        if admit is not None and not admit(record):
            # The caller's OWN filter runs before the cap, not after it. A record
            # this caller may not see must not occupy a slot its own runs need,
            # and must not be counted as something the cap withheld from it --
            # that count would disclose how many foreign runs exist.
            continue
        if at_cap:
            overflow += 1
            continue
        records.append(record)
    # ``saturated`` is NOT ANDed with the count: the window closes on mtime
    # before validity and ``admit`` run, so a window of rejected records gives a
    # zero count while older admissible folders were never inspected.
    return PanelRecords(records, overflow, saturated)


# ── prune ────────────────────────────────────────────────────────────

# Preserve unknown retention state long enough to outlive the six-hour
# continuable-conversation window, then reclaim it using tombstone metadata.
_UNREADABLE_STATE_GRACE_SECS = 24 * 3600
_UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS = 90 * 86400


def _tombstone_died(ts: dict[str, object], path: Path, now: float) -> int | float:
    """Return a finite, positive, non-future death time with bounded fallback."""
    died = ts.get("died")
    if isinstance(died, (int, float)) and not isinstance(died, bool) and 0 < died <= now:
        return died
    try:
        fallback = path.stat().st_mtime
    except OSError:
        return now
    if 0 < fallback <= now:
        return fallback
    return now


def _should_defer_tombstone_cleanup(
    *,
    retention_state: dict[str, object],
    retention_unknown: bool,
    cleanup_session_id: object,
    died: object,
    cutoff: float,
    now: float,
) -> bool:
    """Return whether prune must preserve provider files and identity folder."""
    if retention_unknown:
        if not cleanup_session_id or not (
            isinstance(died, (int, float)) and not isinstance(died, bool) and 0 < died <= now
        ):
            return False
        return died >= cutoff - _UNREADABLE_STATE_GRACE_SECS
    return retention_state.get("keep") is True


def _trusted_cleanup_records(
    agent_id: str, durable: list[dict[str, object]] | None
) -> list[dict[str, object]]:
    """*durable* (read here when None) merged with a fresh live snapshot."""
    if durable is None:
        durable = _read_cleanup_identities_file(agent_id)
    return _merge_cleanup_identity_records(durable, _live_cleanup_identities(agent_id))


def _cleanup_identity_fallback_record(
    agent_id: str, session_id: object, durable: list[dict[str, object]] | None = None
) -> dict[str, object] | None:
    """Return the matching generation, or latest when top-level SID is absent."""
    records = _trusted_cleanup_records(agent_id, durable)
    if not records:
        return None
    if isinstance(session_id, str) and session_id:
        for record in reversed(records):
            if record.get("session_id") == session_id:
                return record
        # Agent-writable state cannot suppress protected retention authority by
        # naming an unrelated SID. Fall back to the latest trusted generation;
        # this record can preserve ownership but never expands deletion authority.
    return records[-1]


def _cleanup_retention_fallback(
    agent_id: str, session_id: object, durable: list[dict[str, object]] | None = None
) -> tuple[bool | None, str, str]:
    """Return trusted fallback retention, owner, and SID."""
    record = _cleanup_identity_fallback_record(agent_id, session_id, durable)
    if record is None:
        return None, "", ""
    keep = record.get("keep")
    conversation_key = record.get("conversation_key")
    record_sid = record.get("session_id")
    return (
        keep if isinstance(keep, bool) else None,
        conversation_key if isinstance(conversation_key, str) else "",
        record_sid if isinstance(record_sid, str) else "",
    )


def _tombstone_cleanup_identities(
    agent_id: str, durable: list[dict[str, object]] | None = None
) -> list[tuple[str, str, str, str]]:
    """Return gateway-authorized cleanup generations only.

    Each is ``(session id, provider, cwd, codex home)``. Tombstone and state
    identity fields live in the agent-writable run folder.
    They remain compatibility/display hints, but cannot expand the set of provider
    transcripts prune may delete. Durable protected records and synchronous live
    gateway publication are the only deletion authorities.
    """
    records = _trusted_cleanup_records(agent_id, durable)
    identities: list[tuple[str, str, str, str]] = []
    for identity_record in records:
        sid = identity_record.get("session_id")
        if not isinstance(sid, str) or not sid:
            continue
        record_provider = identity_record.get("provider")
        record_cwd = identity_record.get("cwd")
        record_codex_home = identity_record.get("codex_home")
        identities.append(
            (
                sid,
                (
                    record_provider
                    if isinstance(record_provider, str) and record_provider
                    else PROVIDER_LABEL_DEFAULT
                ),
                record_cwd if isinstance(record_cwd, str) else "",
                record_codex_home if isinstance(record_codex_home, str) else "",
            )
        )
    return identities


#: Runs a full pass left in place for a reason that holds until their files change:
#: agent id -> (what the verdict was read from, when the retry window ends). A sweep
#: skips such a run while both still hold, so a run this build cannot reclaim costs
#: three stats a sweep instead of a full evaluation. See ``_unreclaimable_evidence``.
_UNRECLAIMABLE_MEMO: dict[str, tuple[tuple[object, ...], float]] = {}

#: Not-yet-due runs: agent id -> (tombstone identity, death time, delivered).
_NOT_DUE_MEMO: dict[str, tuple[tuple[int, int, int], int | float, bool]] = {}

#: Sessions each run folder records: agent id -> (its evidence, ``_run_sessions``).
_RUN_SESSIONS: dict[str, tuple[tuple[object, ...], list[tuple[str, object, bool | None]]]] = {}

#: Runs whose folder a prune kept because their scratch binding's parent could not
#: be recorded; each is warned about once.
_BACKFILL_HELD: set[str] = set()


def _file_identity(path: str) -> tuple[int, int, int] | None:
    """Inode, size and modification time of *path*, or None when absent.

    Not the change time: reading a protected record tightens its mode, which moves
    the change time on every evaluation and would make no two samples equal.
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _unreclaimable_evidence(
    run_dir: Path, identity_reader: _CleanupIdentitySweepReader
) -> tuple[object, ...]:
    """Everything a "cannot be reclaimed yet" verdict on *run_dir* was read from.

    The tombstone and the state (the death time, the session id, the owner), the
    protected cleanup record, and the identities published in this process. A write
    to any of them changes this value, and the run is then evaluated in full again.
    """
    base = os.fspath(run_dir)
    return (
        _file_identity(os.path.join(base, "tombstone.json")),
        _file_identity(os.path.join(base, "state.json")),
        _file_identity(identity_reader.record_file(run_dir.name)),
        _live_cleanup_identities(run_dir.name),
    )


def _provider_cleanup_has_route(provider: str) -> bool:
    """Whether :func:`_cleanup_session_files_sync` can delete *provider*'s files at all.

    For a provider with no route that function answers False every time, so a retry
    cannot succeed until this build changes. That function refuses a provider through
    this predicate before it tries any route, so the two cannot disagree: a route
    added there and not here fails its own test instead of being remembered as absent.
    """
    return (
        provider == PROVIDER_LABEL_DEFAULT
        or provider == ACP_BACKEND_KAS
        or is_claude_provider_label(provider)
        or is_codex_provider_label(provider)
    )


def _schedule_kas_session_delete(session_id: str) -> bool:
    """Hand a KAS session's record to the engine's own delete. Blocking.

    The record belongs to the KAS engine, under a folder Crew does not record, so
    it is queued in ``released_sessions`` for the next cleanup tick, which sends
    ``_kiro/session/delete`` while KAS is the chat backend. True once the entry is
    written; False when it cannot be (a bad id, a write error, or a sandboxed
    process, where ``released-sessions/`` is masked), so the run is kept and
    tried again.
    """
    if sandbox_launch_mark.launched_in_sandbox():
        return False
    try:
        released_sessions.schedule(session_id, backend=ACP_BACKEND_KAS, delay_secs=0.0)
    except (OSError, ValueError):
        logger.warning(
            "_cleanup_session_files_sync: could not schedule the delete of KAS session %s",
            session_id,
            exc_info=True,
        )
        return False
    return True


def _identity_cleanup_has_route(provider: str, codex_home: str = "") -> bool:
    """Whether :func:`_cleanup_session_files_sync` can delete one identity's files at all.

    A Codex identity names its store through *codex_home*. Without one the cleanup
    cannot say which store the child wrote, so it answers False on every call, as it
    does for a provider with no route. The sweep remembers that verdict through this
    same predicate, so a Codex run recorded before stores were recorded is not
    evaluated again every minute.
    """
    if is_codex_provider_label(provider):
        return bool(codex_home)
    return _provider_cleanup_has_route(provider)


def _session_store(provider: str, cwd: str, codex_home: str) -> object:
    """Where *provider* keeps a session: Claude Code's per project, Codex's per home, else one.

    Each is compared by the location it resolves to, not by how it was spelled. Blocking."""
    if is_claude_provider_label(provider):
        return provider, claude_project_dir_name(cwd)
    if is_codex_provider_label(provider) and codex_home:
        return provider, os.path.realpath(codex_home)
    return provider, ""


def _run_sessions(
    run: Path, reader: _CleanupIdentitySweepReader
) -> list[tuple[str, object, bool | None]]:
    """(session id, store, trusted) for each session run folder *run* records. Blocking.

    Trusted: one its protected record names; None: one only this process published, or any while
    that record cannot be read (read again next sweep, a read one once its sample changes). An
    ended run, which gains no session, is sampled once a sweep (``reader.ended``) and counts,
    untrusted and with no store, by a session only its ``state.json`` names (a live run publishes
    first): the run can write that file, even in place, so it only delays a cleanup."""
    if (known := reader.ended.get(run.name)) is not None:
        return known
    evidence = _unreclaimable_evidence(run, reader)
    ended = evidence[0] is not None  # its tombstone was there
    by_state = (_read_state_at(run) or {}).get("session_id") if ended else None
    state_sid = by_state if isinstance(by_state, str) else ""
    sampled = (*evidence, state_sid)
    if (memo := _RUN_SESSIONS.get(run.name)) is not None and memo[0] == sampled:
        return reader.ended.setdefault(run.name, memo[1]) if ended else memo[1]
    durable: list[dict[str, object]] | None
    try:
        durable = reader.read_once(run.name, evidence) if evidence[2] is not None else []
    except (OSError, ValueError, RecursionError):
        durable = None
    named = _tombstone_cleanup_identities(run.name, durable or [])
    recorded = dict.fromkeys((r.get("session_id") for r in durable or []), True)
    found = [(s, _session_store(p, c, h), recorded.get(s)) for s, p, c, h in named]
    if state_sid and all(s != state_sid for s, *_ in named):
        found.append((state_sid, None, None if durable is None else False))
    if durable is not None:
        _RUN_SESSIONS[run.name] = (sampled, found)
    return reader.ended.setdefault(run.name, found) if ended else found


def _held_elsewhere(
    identity: tuple[str, str, str, str], run_dir: Path, reader: _CleanupIdentitySweepReader
) -> set[bool | None]:
    """How the other run folders, listed afresh, hold *identity*'s session if still there once read.

    *identity* is ``(session id, provider, cwd, codex home)``; a folder holds it by the same id in
    the same store, or by the same id with no store. Blocking.
    """
    sid, store = identity[0], _session_store(*identity[1:])
    others = (o for o in run_dir.parent.iterdir() if o != run_dir)
    sessions = ((o, s, st, t) for o in others for s, st, t in _run_sessions(o, reader))
    return {t for o, s, st, t in sessions if s == sid and st in (None, store) and o.is_dir()}


def prune_stale_tombstones(
    max_age_days: int = 7,
    delivered_ttl_secs: int = 3600,
    keep: Callable[[str, dict], bool] | None = None,
) -> int:
    """Delete tombstoned folders past their retention window. Returns count pruned.

    Two windows: abnormal-exit tombstones (timeout / error / orphan) are kept for
    *max_age_days* for post-mortem diagnostics; ``cause="delivered"`` tombstones
    (successful deliveries retained so the parent can read the full transcript)
    are pruned after the shorter *delivered_ttl_secs* to bound disk growth.

    *keep*, given the agent id and the tombstone, says a folder is retained past
    its window regardless: the caller's own knowledge of what the tombstone is
    still the only record of (the reaper keeps a refusal tombstone whose task
    row has not settled, since the boot reconcile reads the row's ending from it).
    """
    now = time.time()
    default_cutoff = now - (max_age_days * 86400)
    delivered_cutoff = now - max(0, delivered_ttl_secs)
    pruned = 0
    # Once per cycle, and before the walk: a record whose folder left by some
    # other route has nothing left to suppress, and this sweep is what reclaims
    # it. Not added to ``pruned``, which counts folders.
    prune_orphan_panel_dismissals()
    try:
        subagents_root = _subagents_dir()
        dirs = sorted(subagents_root.iterdir())
        # One registry and trust root for the whole sweep, so each folder does
        # not re-resolve the data home or re-lock the shared trust parents.
        identity_reader = _CleanupIdentitySweepReader(subagents_root)
    except (FileNotFoundError, OSError):
        return 0

    seen: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        seen.add(d.name)
        held = _UNRECLAIMABLE_MEMO.get(d.name)
        if held is not None:
            if now < held[1] and held[0] == _unreclaimable_evidence(d, identity_reader):
                continue
            del _UNRECLAIMABLE_MEMO[d.name]
        ts_path = d / "tombstone.json"
        # Sampled before the read, so a write that lands during it shows next sweep.
        ts_identity = _file_identity(os.fspath(ts_path))
        not_due = _NOT_DUE_MEMO.pop(d.name, None)
        if not_due is not None and ts_identity is not None and not_due[0] == ts_identity:
            if not_due[1] > (delivered_cutoff if not_due[2] else default_cutoff):
                _NOT_DUE_MEMO[d.name] = not_due
                continue
        if not ts_path.exists():
            continue
        try:
            ts = read_tombstone(d.name)
            if ts is None:
                logger.debug("prune: skipping corrupt tombstone in %s", d.name)
                continue
            if ts.get("leaked_process") is True:
                # The folder is the only record of a process still owed its end
                # (``list_leaked_processes``); it is pruned once that flag clears.
                continue
            if keep is not None and keep(d.name, ts):
                continue
            delivered = ts.get("cause") == _DELIVERED_CAUSE
            cutoff = delivered_cutoff if delivered else default_cutoff
            died = _tombstone_died(ts, ts_path, now)
            if died > cutoff and ts_identity is not None:
                # On a forward clock _tombstone_died's fallbacks only move later: no skip ends late.
                _NOT_DUE_MEMO[d.name] = (ts_identity, died, delivered)
            if died <= cutoff:
                # Sampled before any of it is read, so a write that lands during the
                # evaluation leaves this unequal to the next sweep's sample.
                evidence = _unreclaimable_evidence(d, identity_reader)
                retry_until = died + _UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS
                tombstone_session_id = ts.get("session_id", "")
                # One read serves every decision below; an invalid record raises.
                durable = identity_reader.read_once(d.name, evidence)
                state_hint = read_state(d.name)
                claim_hint = d.name
                hinted_key = ""
                if isinstance(state_hint, dict):
                    hinted_session_id = state_hint.get("session_id", "")
                    _, fallback_key, fallback_sid = _cleanup_retention_fallback(
                        d.name,
                        hinted_session_id,
                        durable,
                    )
                    # Protected acquisition-time ownership outranks all
                    # agent-writable state, including an empty or conflicting
                    # conversation key. Legacy runs without a generation retain
                    # the compatibility hint from state.
                    hinted_key = (
                        fallback_key
                        if fallback_sid
                        else str(state_hint.get("conversation_key") or "")
                    )
                else:
                    hinted_record = _cleanup_identity_fallback_record(d.name, "", durable)
                    if hinted_record is not None:
                        hinted_key = str(hinted_record.get("conversation_key") or "")
                hinted_owner = subagent_id_from_conversation_key(hinted_key)
                if hinted_owner:
                    try:
                        identity_reader.agent_dir(hinted_owner)
                    except ValueError:
                        pass
                    else:
                        claim_hint = hinted_owner
                locked_agent_ids = {d.name, claim_hint}
                retention_holders = _acquire_retention_locks(*locked_agent_ids)
                try:
                    state = read_state(d.name)
                    claim_agent_id = d.name
                    lookup_session_id = tombstone_session_id
                    if isinstance(state, dict):
                        lookup_session_id = state.get("session_id") or tombstone_session_id
                        retention_unknown = False
                        retention_state: dict[str, object] = state
                        session_id = state.get("session_id", "")
                        # Every completed plain run records keep=False. A continuation
                        # follows readable original-owner state; unreadable owner
                        # intent receives bounded grace.
                        state_key = str(state.get("conversation_key") or "")
                        (
                            fallback_keep,
                            fallback_key,
                            fallback_sid,
                        ) = _cleanup_retention_fallback(
                            d.name,
                            session_id,
                            durable,
                        )
                        if fallback_sid:
                            # State is agent-writable. Once gateway-published
                            # identity exists, it cannot erase or redirect the
                            # continuation owner used for retention arbitration.
                            conversation_key = fallback_key
                            if not session_id:
                                session_id = fallback_sid
                            if "keep" not in state and fallback_keep is not None:
                                retention_state = dict(state)
                                retention_state["keep"] = fallback_keep
                        else:
                            conversation_key = state_key
                        owner_id = subagent_id_from_conversation_key(conversation_key)
                        if owner_id and owner_id != d.name:
                            try:
                                identity_reader.agent_dir(owner_id)
                            except ValueError:
                                retention_unknown = True
                            else:
                                claim_agent_id = owner_id
                                owner_state = read_state(owner_id)
                                if isinstance(owner_state, dict):
                                    retention_state = owner_state
                                else:
                                    retention_unknown = True
                    else:
                        fallback_record = _cleanup_identity_fallback_record(d.name, "", durable)
                        retention_state = {}
                        retention_unknown = True
                        session_id = ""
                        conversation_key = ""
                        if fallback_record is not None:
                            session_id = fallback_record.get("session_id", session_id)
                            sidecar_keep = fallback_record.get("keep")
                            if isinstance(sidecar_keep, bool):
                                retention_state["keep"] = sidecar_keep
                                # A durable false predates any later promotion
                                # that landed only in now-unreadable state. It
                                # cannot authorize immediate deletion; keep the
                                # bounded unknown-retention grace. True is safe
                                # to honor because it only preserves material.
                                if sidecar_keep:
                                    retention_unknown = False
                            conversation_key = str(fallback_record.get("conversation_key") or "")
                        owner_id = subagent_id_from_conversation_key(conversation_key)
                        if owner_id and owner_id != d.name:
                            try:
                                identity_reader.agent_dir(owner_id)
                            except ValueError:
                                retention_unknown = True
                            else:
                                claim_agent_id = owner_id
                                owner_state = read_state(owner_id)
                                if isinstance(owner_state, dict):
                                    retention_state = owner_state
                                    retention_unknown = False
                                else:
                                    retention_unknown = True
                    if claim_agent_id not in locked_agent_ids:
                        continue
                    defer_cleanup = _should_defer_tombstone_cleanup(
                        retention_state=retention_state,
                        retention_unknown=retention_unknown,
                        cleanup_session_id=session_id,
                        died=died,
                        cutoff=cutoff,
                        now=now,
                    )
                    if defer_cleanup:
                        continue
                    if not d.exists():
                        # Deleted since the read, with its record: the read is stale.
                        continue
                    # Hold arbitration through cleanup and rmtree. A promotion
                    # arriving after the keep=False decision returns retryable
                    # instead of writing keep=True just before deletion.
                    cleanup_identities = _tombstone_cleanup_identities(d.name, durable)
                    within_retry_window = died >= now - _UNRECLAIMABLE_LOOKUP_MAX_AGE_SECS
                    # Legacy/pre-upgrade runs can carry a SID only in the
                    # agent-writable state/tombstone. It is not safe deletion
                    # authority, but the folder is useful for a later trusted
                    # migration. Bound that lookup window so an unavailable
                    # migration cannot accumulate private run folders forever.
                    if lookup_session_id and not cleanup_identities and within_retry_window:
                        if claim_agent_id == d.name:
                            # No trusted identity exists, and one can only arrive
                            # as a record or a publication, which the evidence sees.
                            _UNRECLAIMABLE_MEMO[d.name] = (evidence, retry_until)
                        continue
                    # Any folder recording a session can be continued: the last one cleans it.
                    holders = {
                        i: _held_elsewhere(i, d, identity_reader) for i in cleanup_identities
                    }
                    # It waits only if its record names all it has: a restart forgets the rest.
                    own = {r.get("session_id") for r in durable}
                    waits = [*holders.values()] if own >= {i[0] for i in cleanup_identities} else []
                    if within_retry_window and any(None in h or h == {False} for h in waits):
                        continue  # held by state alone, or by a record unread or unwritten
                    # The record is the last place a scratch binding's spawn parent
                    # is read from; carry it into the parent row before any session goes.
                    parent = state.get("parent_session") if isinstance(state, dict) else None
                    if isinstance(parent, str) and parent:
                        from kiro_crew import agent_scratch_trees

                        # A continuation binds its scratch under its record's key.
                        bound_key = str(conversation_key or "")
                        if subagent_id_from_conversation_key(bound_key) is None:
                            bound_key = SUBAGENT_CONVERSATION_PREFIX + d.name
                        if not agent_scratch_trees.backfill_parent(bound_key, parent):
                            if within_retry_window:
                                # The record is the only place the binding's parent is
                                # read from: keep the folder until a sweep records it,
                                # for at most the retry window.
                                if d.name not in _BACKFILL_HELD:
                                    _BACKFILL_HELD.add(d.name)
                                    logger.warning(
                                        "prune: kept subagent %s's run folder: its scratch "
                                        "binding's parent could not be recorded",
                                        d.name,
                                    )
                                continue
                            logger.warning(
                                "prune: removing subagent %s's run folder past its retry "
                                "window; its scratch binding keeps no recorded parent",
                                d.name,
                            )
                    _BACKFILL_HELD.discard(d.name)
                    # The session a continue resumes goes last, and a failure inside the
                    # window stops the rest: a folder kept for another try still has it.
                    cleanup_succeeded = True
                    for identity in sorted(cleanup_identities, key=lambda i: i[0] == session_id):
                        if not cleanup_succeeded and within_retry_window:
                            break
                        if True in holders[identity]:
                            continue
                        cleanup_sid, cleanup_provider, cleanup_cwd, cleanup_codex_home = identity
                        # Only a Codex generation records a store. Other calls keep their shape.
                        store = {"codex_home": cleanup_codex_home} if cleanup_codex_home else {}
                        try:
                            if (
                                _cleanup_session_files_sync(
                                    cleanup_sid,
                                    cleanup_provider,
                                    cwd=cleanup_cwd,
                                    **store,
                                )
                                is False
                            ):
                                cleanup_succeeded = False
                        except Exception:
                            cleanup_succeeded = False
                            logger.debug(
                                "prune: session cleanup failed for %s (%s)",
                                d.name,
                                cleanup_sid,
                                exc_info=True,
                            )
                    if not cleanup_succeeded and within_retry_window:
                        if claim_agent_id == d.name and not any(
                            _identity_cleanup_has_route(provider, codex_home)
                            for _sid, provider, _cwd, codex_home in cleanup_identities
                        ):
                            # Every transcript belongs to a provider this build has
                            # no route to, so the next attempt fails the same way.
                            # A provider with a route may have failed on a passing
                            # fault, and is tried again on every sweep.
                            _UNRECLAIMABLE_MEMO[d.name] = (evidence, retry_until)
                        continue
                    # An isolated run's worktree goes when its retention does,
                    # read from the run folder's record before the folder is
                    # deleted below; a kept or failed one never holds the prune back.
                    from kiro_crew.subagent_worktree import remove_recorded_worktree

                    remove_recorded_worktree(
                        d.name, _parse_run_worktree_file(d / _RUN_WORKTREE_FILE, unmade=True)
                    )
                    shutil.rmtree(d, ignore_errors=True)
                    if not d.exists():
                        with _CLEANUP_IDENTITY_LOCK:
                            _delete_cleanup_identities_file(d.name)
                            _delete_panel_dismissal(d.name)
                            _LIVE_CLEANUP_IDENTITIES.pop(d.name, None)
                            _LIVE_CLEANUP_HINTS.discard(d.name)
                        _forget_inherited_session_record(d.name)
                    pruned += 1
                finally:
                    _release_retention_locks(retention_holders)
        except (OSError, ValueError, RecursionError):
            logger.debug("prune: tombstone processing failed for %s", d.name)
    for gone in _UNRECLAIMABLE_MEMO.keys() - seen:
        del _UNRECLAIMABLE_MEMO[gone]
    for gone in _NOT_DUE_MEMO.keys() - seen:
        del _NOT_DUE_MEMO[gone]
    for gone in _RUN_SESSIONS.keys() - seen:
        del _RUN_SESSIONS[gone]
    return pruned


# ── session file cleanup ──────────────────────────────────────────────


def _cleanup_session_files_sync(
    session_id: str,
    provider: str = PROVIDER_LABEL_DEFAULT,
    *,
    cwd: str = "",
    codex_home: str = "",
) -> bool:
    """Delete provider session files, returning whether cleanup completed.

    Synchronous — used during tombstone pruning (which runs in the reaper loop).
    A false result preserves the run folder and protected identity record so a
    future provider cleanup implementation or transient filesystem recovery can
    retry instead of making the leaked transcript permanently unreachable.

    The kiro-cli backend's replay log, Claude Code's own store (spelled from the
    recorded *cwd*, ``agent_sdk.claude_transcripts``), Codex's rollout under
    the recorded *codex_home* (``agent_sdk.codex_transcripts``) and a KAS
    session record (:func:`_schedule_kas_session_delete`) are the transcripts
    this function can reach. A Codex record without *codex_home*
    cannot say which store its child wrote, so its cleanup is not done. Any
    other *provider* is logged and its files are left in place, since reporting
    success without deleting anything hides the leak.
    """
    if not session_id:
        return True
    if session_id in (".", ".."):
        return False
    try:
        if not _identity_cleanup_has_route(provider, codex_home):
            if is_codex_provider_label(provider):
                logger.debug(
                    "_cleanup_session_files_sync: no recorded Codex store for session %s; "
                    "files retained",
                    session_id,
                )
                return False
            # Every other backend owns its own session storage, which this function
            # has no route to. Report failure so prune retains retry metadata. The
            # sweep remembers a "no route" verdict from this same predicate, so a
            # route is named there first or it is never reached here.
            logger.debug(
                "_cleanup_session_files_sync: no cleanup route for provider %s; "
                "session %s files retained",
                provider,
                session_id,
            )
            return False
        if provider == PROVIDER_LABEL_DEFAULT:
            sessions_dir = kiro_sessions_dir()
            succeeded = True
            for suffix in (".json", ".jsonl"):
                target = sessions_dir / f"{session_id}{suffix}"
                if not _is_safe_path(target, sessions_dir):
                    logger.error(
                        "_cleanup_session_files_sync: path traversal blocked for %s",
                        target,
                    )
                    return False
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    succeeded = False
                    logger.warning(
                        "_cleanup_session_files_sync: failed to delete %s",
                        target,
                        exc_info=True,
                    )
            return succeeded
        if provider == ACP_BACKEND_KAS:
            return _schedule_kas_session_delete(session_id)
        if is_claude_provider_label(provider):
            return delete_claude_session_files(session_id, cwd)
        if is_codex_provider_label(provider):
            # The recorded root is handed back as the CODEX_HOME the child ran with.
            return delete_codex_session_files(session_id, {"CODEX_HOME": codex_home})
        return False
    except Exception:
        logger.warning(
            "_cleanup_session_files_sync: unexpected error cleaning session %s",
            session_id,
            exc_info=True,
        )
        return False


# This module keeps two of the readers that sweep every run folder: the panel records
# (:func:`read_panel_records`, which redacts and clamps what a record retains) and the
# stale-tombstone prune with its session-file cleanup. Every name its owners define still
# resolves as ``kiro_crew.subagent_persistence.<name>``. A write through this module
# (``monkeypatch.setattr``, ``mock.patch``) reaches every owner holding the name
# (``kiro_crew._facade_mirror``). No owner imports this module; an owner imports only the
# owners listed before it.
# The owners log as ``kiro_crew.subagent_persistence``. New work goes to the owner of its
# responsibility:
#   ``subagent_persistence_layout`` -- run-folder paths, the registry root, the cleanup
#     identities, the owner-only record write
#   ``subagent_persistence_dismissals`` -- panel dismissals and the record-key ceilings
#   ``subagent_persistence_state`` -- creating the folder, its execution context, state.json
#     reads and locked writes, the tombstone reads, retention promotion, result streaming,
#     a session's memory mode
#   ``subagent_persistence_tombstones`` -- the finished result, the tombstone (owed and
#     retried), delivery, the slow-command log, deletion, orphans and leaked processes
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.subagent_persistence_layout",
    "kiro_crew.subagent_persistence_dismissals",
    "kiro_crew.subagent_persistence_state",
    "kiro_crew.subagent_persistence_tombstones",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: the unsplit module's public names, and TYPE_CHECKING.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.subagent_persistence_dismissals import (  # noqa: F401
        _PANEL_DISMISSAL_LEAF,
        _panel_dismissal_path,
        _panel_dismissals_dir,
    )
    from kiro_crew.subagent_persistence_layout import (  # noqa: F401
        _CLEANUP_IDENTITIES_FILE,
        _CLEANUP_IDENTITIES_TRUST_DIR,
        _RUN_WORKTREE_BASE_RE,
        _SUBAGENTS_DIR,
        _agent_dir_under,
        _atomic_write,
        _cleanup_identities_path,
        _cleanup_identity_record,
        _lock_down_cleanup_dir,
        _lock_down_cleanup_file,
        _parse_cleanup_identities_file,
        _protect_cleanup_identities_path,
    )
    from kiro_crew.subagent_persistence_state import (  # noqa: F401
        _LIVE_RUN_STATES,
        _RETENTION_LOCKS,
        _RETENTION_LOCKS_GUARD,
        _STATE_LOCKS,
        _STATE_LOCKS_GUARD,
        _AgentLock,
        _live_run_key,
        _lock_for_agent,
        _lock_for_registry,
        _on_event_loop,
        _replace_in_run_folder,
        _retention_lock_for_agent,
        _try_acquire_registry_lock,
        _try_acquire_retention_lock,
        _try_acquire_state_lock,
    )
    from kiro_crew.subagent_persistence_tombstones import (  # noqa: F401
        _CLEARED_TOMBSTONE,
        _OWED_TOMBSTONE_MAX_BYTES,
        _OWED_TOMBSTONES_MAX,
        _SLOW_LOG_MAX_BYTES,
        _UNREADABLE_PRIOR_LOGGED,
        _check_result_available,
        _create_exclusive,
        _owe_tombstone,
        _owed_retry_lock,
        _owed_tombstones,
        _owed_tombstones_lock,
        _retry_owed_tombstones_locked,
        _SettleableDelivery,
        _write_tombstone_file,
    )
