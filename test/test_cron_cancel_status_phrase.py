"""The reason a user cancel writes, as the Schedule page reads it.

The Schedule page shows "Cancelled", not "Error", for a run the user cancelled,
while ``last_status`` stays ``error``. It recognises the cancel by the opening of
the reason ``CronService.cancel()`` writes, a pattern it reads from
``website/src/lib/backendPhrases.json`` (backend prose the UI matches), so a
reworded reason must fail here rather than turn the badge back into "Error".
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_cron_cancel import _make_job, _mock_sessions

from kiro_crew.cron import CronService, _RunClaim
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.cron_service.service.run_kill import FENCED_START_REFUSED, without_fenced_start
from kiro_crew.process_identity import join_failures, spawn_in_flight, with_kill_failure


def _pattern() -> re.Pattern[str]:
    phrases = json.loads(
        (Path(__file__).resolve().parents[1] / "website/src/lib/backendPhrases.json").read_text(
            encoding="utf-8"
        )
    )
    return re.compile(phrases["cronCancelledByUserPattern"])


@pytest.mark.asyncio
async def test_the_schedule_page_reads_a_user_cancel_from_its_reason(tmp_path: Path) -> None:
    pattern = _pattern()
    svc = CronService(base_dir=None, on_job=AsyncMock())
    svc._history = CronHistoryStore(base_dir=tmp_path)
    svc._sessions = _mock_sessions()
    job = _make_job("run1")
    svc._jobs = [job]
    task = MagicMock(done=MagicMock(return_value=False))
    # Any start time: the reason's elapsed seconds are only matched as digits.
    svc._claims["run1"] = _RunClaim(trigger="manual", claimed_at=1_770_000_000.0, task=task)

    with patch("kiro_crew.sel.sel"), patch.object(svc, "_save"):
        assert await svc.cancel("run1") is True

    assert job.last_status == "error"
    assert job.last_error is not None and pattern.match(job.last_error), job.last_error


def test_the_pattern_reads_no_other_failure() -> None:
    pattern = _pattern()
    assert not pattern.match("Traceback: boom")
    assert not pattern.match("stderr: Cancelled by user after 4s")
    # A cancel whose kill failed stays a failure on the page.
    assert not pattern.match(with_kill_failure("Cancelled by user after 4s", "RuntimeError: boom"))


def test_the_fenced_start_phrase_is_the_one_spawn_in_flight_writes() -> None:
    sessions = SimpleNamespace(
        _spawn_in_flight=lambda _key: "refused at registration, its provider hard-killed there"
    )
    assert spawn_in_flight(sessions, "cron:job") == FENCED_START_REFUSED


def test_only_the_fenced_start_is_taken_out_of_the_failure() -> None:
    other = "pid 7 still leased by another tenant"
    unconfirmed = FENCED_START_REFUSED.replace(
        "its provider hard-killed there", "1 refused at registration during the ending"
    )
    assert without_fenced_start(None) is None
    assert without_fenced_start(FENCED_START_REFUSED) is None
    assert without_fenced_start(join_failures(FENCED_START_REFUSED, FENCED_START_REFUSED)) is None
    assert without_fenced_start(join_failures(other, FENCED_START_REFUSED)) == other
    assert without_fenced_start(join_failures(FENCED_START_REFUSED, other)) == other
    assert without_fenced_start(unconfirmed) == unconfirmed
