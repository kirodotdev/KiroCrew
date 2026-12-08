"""The recent-sessions list leaves a stateless cron job's per-run transcripts out.

A job with ``persistent_session=False`` runs every fire under a fresh key,
``cron:<job id>:<run id>``, so every fire leaves its own
``cron_<job>_<run>.jsonl`` in the sessions directory, tagged
``cron_run="ephemeral"`` when the run starts (``cron_turn.py``). The run-residue
prune keeps each job's 20 newest such files whatever their age
(``cron_service/run_residue.py``: "Nothing reads them once the run ends").
Session search already leaves them out of its window for exactly this reason
(``history_search._searchable``); the recent-sessions collector did not, so a job
firing every few minutes filled every one of a ``/sessions`` list's slots with
run files and pushed the person's conversations off it.

The run that opened its own chat tab (``new_chat_per_run``, re-tagged
``cron_run="tab"``) is a conversation and stays listed, as do a persistent job's
``cron:<job id>`` transcript and an agent-sequence step's ``cron:<job id>:<agent>``.

Counts rows, never time: every file gets an explicit mtime.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from kiro_crew.cron_service.run_residue import RUN_TRANSCRIPT_KEEP_PER_JOB
from kiro_crew.history import ConversationLog, transcript_stem
from kiro_crew.messaging.sessions_view import _collect_recent_sessions

_JOB = "0939f281"
_BASE = 1_700_000_000


def _chat(base: Path, stem: str, title: str, at: int) -> None:
    path = base / f"{stem}.jsonl"
    path.write_text(
        json.dumps({"_type": "metadata", "title": title})
        + "\n"
        + json.dumps({"role": "user", "content": f"about {title}"})
        + "\n",
        encoding="utf-8",
    )
    os.utime(path, (at, at))


def _stateless_run(
    log: ConversationLog, base: Path, run_id: str, at: int, *, tag: str = "ephemeral"
) -> str:
    """One fire's transcript, written by the writer the cron run uses."""
    key = f"cron:{_JOB}:{run_id}"
    log.update_metadata(key, {"cron_run": tag})
    log.append(key, "user", "check the build queue")
    log.append(key, "assistant", "queue empty")
    stem = transcript_stem(key)
    os.utime(base / f"{stem}.jsonl", (at, at))
    return stem


def _seed(base: Path, runs: int) -> ConversationLog:
    _chat(base, "dashboard_chat-1-1700000000", "Release plan", _BASE + 10)
    _chat(base, "slack_1700000123.000100", "Incident review", _BASE + 20)
    _chat(base, f"cron_{_JOB}", "Daily digest", _BASE + 30)  # a persistent job's one chat
    log = ConversationLog(base_dir=base)
    for i in range(runs):
        # Every fire is newer than every conversation: one each 5 minutes.
        _stateless_run(log, base, f"{i:08x}", _BASE + 1000 + 300 * i)
    return log


def test_stateless_runs_take_no_slot_in_the_list(tmp_path: Path) -> None:
    _seed(tmp_path, runs=RUN_TRANSCRIPT_KEEP_PER_JOB)
    rows = _collect_recent_sessions(None, limit=10, sessions_dir=tmp_path)
    run_rows = [r["key"] for r in rows if r["key"].startswith(f"cron_{_JOB}_")]
    assert run_rows == [], f"{len(run_rows)} of {len(rows)} rows are finished cron runs"
    assert [r["title"] for r in rows] == ["Daily digest", "Incident review", "Release plan"]


def test_a_run_that_opened_its_own_chat_tab_stays_listed(tmp_path: Path) -> None:
    log = _seed(tmp_path, runs=3)
    tab_stem = _stateless_run(log, tmp_path, "abcdef01", _BASE + 9000, tag="tab")
    rows = _collect_recent_sessions(None, limit=10, sessions_dir=tmp_path)
    keys = [r["key"] for r in rows]
    assert keys[0] == tab_stem
    assert keys.count(tab_stem) == 1
    assert len(rows) == 4


def test_agent_sequence_step_of_a_persistent_job_stays_listed(tmp_path: Path) -> None:
    _chat(tmp_path, f"cron_{_JOB}_builder-agent", "Builder", _BASE + 50)
    rows = _collect_recent_sessions(None, limit=10, sessions_dir=tmp_path)
    assert [r["title"] for r in rows] == ["Builder"]


def test_the_without_messages_read_skips_runs_too(tmp_path: Path) -> None:
    _seed(tmp_path, runs=12)
    rows = _collect_recent_sessions(None, limit=10, sessions_dir=tmp_path, with_messages=False)
    assert len(rows) == 3
