"""The Older-sessions pane leaves a stateless cron job's per-run transcripts out.

A job with ``persistent_session=False`` runs every fire under a fresh key,
``cron:<job id>:<run id>``, so every fire leaves its own ``cron_<job>_<run>.jsonl``,
tagged ``cron_run="ephemeral"`` when the run starts (``cron_turn.py``). The
run-residue prune keeps each job's 20 newest such files for up to 7 days
(``cron_service/run_residue.py``). Newest first, they would sit ahead of the
person's closed conversations in ``GET /api/sessions?user_only=1``, which is why
session search leaves the same files out (``history_search._searchable``).

A run that opened its own chat tab (``new_chat_per_run``, re-tagged
``cron_run="tab"``) is a conversation and stays listed, and so does a persistent
job's one ``cron:<job id>`` chat. Without ``user_only`` (memory consolidation, the
command palette's recents) the runs are still listed.

Counts rows, never time: every file gets an explicit mtime. An async test writes its
transcripts on a worker thread: ``update_metadata`` ends in a rename that makes one
attempt on the event loop (testing conventions, Async tests).
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web

from kiro_crew.cron_service.run_residue import RUN_TRANSCRIPT_KEEP_PER_JOB
from kiro_crew.dashboard.handlers import api_sessions
from kiro_crew.dashboard.handlers.sessions import _clearable_history_keys
from kiro_crew.history import ConversationLog, transcript_stem

_JOB = "0939f281"
_BASE = 1_700_000_000
_PANE = {"limit": "30", "offset": "0", "exclude_open": "1", "user_only": "1"}


def _write(log: ConversationLog, key: str, at: int, *, meta: dict) -> str:
    """One transcript written by the product's writer, with mtime *at*."""
    log.update_metadata(key, meta)
    log.append(key, "user", "check the build queue")
    log.append(key, "assistant", "queue empty")
    stem = transcript_stem(key)
    os.utime(log._dir / f"{stem}.jsonl", (at, at))
    return stem


def _seed(base: Path, runs: int) -> ConversationLog:
    log = ConversationLog(base_dir=base)
    _write(log, "dashboard:chat-1-1700000000", _BASE + 10, meta={"title": "Release plan"})
    _write(log, "dashboard:chat-2-1700000100", _BASE + 20, meta={"title": "Incident review"})
    _write(log, f"cron:{_JOB}", _BASE + 30, meta={"title": "Daily digest"})  # persistent job
    for i in range(runs):
        # Every fire is newer than every conversation: one each 5 minutes.
        _write(log, f"cron:{_JOB}:{i:08x}", _BASE + 1000 + 300 * i, meta={"cron_run": "ephemeral"})
    return log


def _state(log: ConversationLog) -> SimpleNamespace:
    return SimpleNamespace(conversation_log=log, _slots={}, _published_slot_keys=set())


async def _titles(log: ConversationLog, query: dict[str, str]) -> list[str]:
    request = MagicMock(spec=web.Request)
    request.get = {}.get  # the dashboard user: no app claim
    request.app = {"state": _state(log)}
    request.query = query
    body = json.loads((await api_sessions(request)).body.decode("utf-8"))
    return [row["title"] for row in body["sessions"]]


@pytest.mark.asyncio
async def test_stateless_runs_take_no_row_in_the_older_sessions_pane(tmp_path: Path) -> None:
    log = await asyncio.to_thread(_seed, tmp_path, RUN_TRANSCRIPT_KEEP_PER_JOB)
    titles = await _titles(log, _PANE)
    assert titles == ["Daily digest", "Incident review", "Release plan"], titles
    # The full inventory, without user_only, still lists them.
    assert len(await _titles(log, {"limit": "200"})) == 3 + RUN_TRANSCRIPT_KEEP_PER_JOB


@pytest.mark.asyncio
async def test_a_run_that_opened_its_own_chat_tab_stays_listed(tmp_path: Path) -> None:
    log = await asyncio.to_thread(_seed, tmp_path, 3)
    tab_run = {"cron_run": "tab", "title": "Report"}
    await asyncio.to_thread(_write, log, "cron:7e2b9a40:abcdef01", _BASE + 9000, meta=tab_run)
    titles = await _titles(log, _PANE)
    assert titles == ["Report", "Daily digest", "Incident review", "Release plan"], titles


def test_delete_all_from_the_pane_leaves_the_runs_on_disk(tmp_path: Path) -> None:
    log = _seed(tmp_path, runs=5)
    clearable, _skipped, _unreadable = _clearable_history_keys(_state(log), log, user_only=True)
    assert sorted(clearable) == [
        f"cron_{_JOB}",
        "dashboard_chat-1-1700000000",
        "dashboard_chat-2-1700000100",
    ]
