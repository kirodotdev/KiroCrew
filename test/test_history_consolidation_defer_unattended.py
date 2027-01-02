"""``memory.defer_unattended_consolidation``: an automatic pass waits for a person's row.

A tab that only automation drives (auto-nudges, cron notes, another session's
messages) got, and billed, a consolidation pass after every wake. With the setting
on, an automatic pass over a span no person sent a row of returns
``_CONSOLIDATION_DEFERRED`` before anything is prompted: the rows stay pending and
are consolidated with the next span that holds a person-sent turn, unless 120 rows
are waiting or the oldest is 24 hours old. Off (the default) changes nothing. The
provider call is a counting stub throughout.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from history_consolidation_retry_helpers import _make_consolidator

from kiro_crew import history as history_mod
from kiro_crew.history import ConversationLog, HistoryConsolidator

KEY = "dashboard:automation-tab"
CHANNEL_KEY = "slack:C0TEST:1700000000.000100"
THRESHOLD = history_mod._CONSOLIDATION_THRESHOLD
#: The caps the decision fixed: 120 waiting rows, an oldest row 24 hours old.
CAP_ROWS = 120
CAP_AGE_SECS = 24 * 3600


def _ts(age_secs: float) -> str:
    """A transcript ``ts`` *age_secs* before now; the caps sit hours away from it."""
    now = time.time()  # flake-ok: the ages are minutes or a day, against a 24 h cap
    return datetime.fromtimestamp(now - age_secs, timezone.utc).isoformat()


def _automation_row(i: int) -> dict:
    kind = i % 5
    if kind == 0:
        return {"role": "nudge", "content": f"[auto-nudge cycle {i}] keep going"}
    if kind == 1:
        return {"role": "inject", "content": f'[Cron notification from "report"] run {i}'}
    if kind == 2:
        # A cron prompt: a user row with no person-sent marker.
        return {"role": "user", "content": f"Run the nightly report (cron prompt {i})"}
    return {"role": "assistant", "content": f"Status {i}: nothing new."}


def _seed(tmp_path: Path, count: int, key: str = KEY, first_ts: str | None = None):
    """A transcript of *count* automation rows, the oldest one hour old."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    rows = [{**_automation_row(i), "ts": _ts(3600 - i)} for i in range(count)]
    if first_ts is not None:
        rows[0]["ts"] = first_ts
    meta = {"_type": "metadata", "created_at": rows[0]["ts"], "last_consolidated": 0}
    path = log._path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in [meta, *rows]), encoding="utf-8")
    return log


def _append_person(log: ConversationLog, key: str = KEY) -> None:
    with history_mod.allow_on_loop_persist():
        log.append(key, "user", "I prefer short status notes.", extra_meta={"human": True})
        log.append(key, "assistant", "Noted.")


@pytest.fixture
def setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write ``memory.defer_unattended_consolidation`` (None: no key) to a home of its own.

    ``memory.lesson_origin_gate`` and ``memory.fact_origin_gate`` are written ``off``,
    since nothing waits under their default ``enforce``; a test that names one
    overrides that.
    """
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    def write(value: bool | None, **other: str) -> None:
        memory = {} if value is None else {"defer_unattended_consolidation": value}
        (home / "config.json").write_text(
            json.dumps(
                {
                    "memory": {
                        "lesson_origin_gate": "off",
                        "fact_origin_gate": "off",
                        **memory,
                        **other,
                    }
                }
            ),
            encoding="utf-8",
        )

    return write


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every prompt the provider stub was sent."""
    prompts: list[str] = []

    async def stub(self, prompt: str, **_kw) -> dict:
        prompts.append(prompt)
        return {"history_entry": "The nightly report ran."}

    monkeypatch.setattr(HistoryConsolidator, "_call_llm", stub)
    return prompts


async def _drain(c: HistoryConsolidator) -> None:
    while c._tasks:
        await asyncio.wait_for(asyncio.gather(*list(c._tasks), return_exceptions=True), 30)
        # A gather of done tasks does not yield; let their discard callbacks run.
        await asyncio.sleep(0)


async def _idle(c: HistoryConsolidator, key: str = KEY) -> None:
    c._activity_seeded = True
    c._last_activity[key] = 0.0
    c.check_idle_sessions()
    await _drain(c)


async def _turn(c: HistoryConsolidator) -> None:
    c.maybe_consolidate(KEY)
    await _drain(c)


def _marker(log: ConversationLog, key: str = KEY) -> int:
    return int(log.get_metadata(key).get("last_consolidated", 0) or 0)


def _total(log: ConversationLog, key: str = KEY) -> int:
    return log.consolidation_counts(key)[0]


@pytest.mark.asyncio
async def test_the_idle_pass_waits_then_consolidates_with_a_person_row(
    tmp_path, setting, calls, caplog
) -> None:
    setting(True)
    log = _seed(tmp_path, 25)
    c = _make_consolidator(log)

    with caplog.at_level("INFO", logger="kiro_crew.history"):
        await _idle(c)

    assert calls == []
    assert _marker(log) == 0
    assert "consolidation_attempts" not in log.get_metadata(KEY)
    assert KEY in c._history_consolidated  # the sweep does not re-read it every tick
    assert KEY not in c._idle_clean  # checked again once the idle window passes
    assert "consolidation deferred for dashboard:automation-tab: 25 row(s)" in caplog.text

    _append_person(log)
    await _idle(c)

    assert len(calls) == 1
    assert "cron prompt 2" in calls[0] and "auto-nudge cycle 0" in calls[0]
    assert "short status notes" in calls[0]
    assert _marker(log) == _total(log) == 27


@pytest.mark.asyncio
async def test_the_threshold_pass_waits_then_consolidates_with_a_person_row(
    tmp_path, setting, calls
) -> None:
    setting(True)
    log = _seed(tmp_path, THRESHOLD + 5)
    c = _make_consolidator(log)

    await _turn(c)

    assert calls == []
    assert c._prefs_offset.get(KEY, 0) == 0
    failures, retry_at = c._prefs_retry[KEY]
    assert failures == 0  # a wait, not a failure
    assert retry_at > time.time()  # flake-ok: the wait is 300 s long
    assert _marker(log) == 0

    c._prefs_retry[KEY] = (0, 0.0)  # the wait is over
    _append_person(log)
    await _turn(c)

    assert len(calls) == 1
    assert "cron prompt 2" in calls[0] and "short status notes" in calls[0]
    assert c._prefs_offset[KEY] == _total(log) == THRESHOLD + 7


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("count", "first_ts"),
    [
        pytest.param(CAP_ROWS, None, id="120-rows"),
        pytest.param(25, "AGE", id="oldest-row-24h-old"),
        pytest.param(25, "not a time", id="unreadable-ts"),
    ],
)
async def test_a_span_past_a_cap_is_consolidated(tmp_path, setting, calls, count, first_ts) -> None:
    setting(True)
    if first_ts == "AGE":
        first_ts = _ts(CAP_AGE_SECS + 60)
    log = _seed(tmp_path, count, first_ts=first_ts)
    c = _make_consolidator(log)

    await _idle(c)

    assert len(calls) == 1
    assert _marker(log) == count


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, False], ids=["no-key", "off"])
async def test_off_consolidates_an_automation_span_as_before(
    tmp_path, setting, calls, value
) -> None:
    setting(value)
    log = _seed(tmp_path, THRESHOLD + 5)
    c = _make_consolidator(log)

    await _turn(c)
    assert len(calls) == 1
    assert c._prefs_offset[KEY] == THRESHOLD + 5

    await _idle(c)
    assert len(calls) == 2
    assert _marker(log) == THRESHOLD + 5


@pytest.mark.asyncio
async def test_a_manual_consolidate_is_never_deferred(tmp_path, setting, calls) -> None:
    setting(True)
    log = _seed(tmp_path, 25)
    c = _make_consolidator(log)

    assert await c.consolidate_now(KEY) is True

    assert len(calls) == 1
    assert _marker(log) == 25


@pytest.mark.asyncio
async def test_a_messaging_channel_session_is_never_deferred(tmp_path, setting, calls) -> None:
    setting(True)
    log = _seed(tmp_path, 25, key=CHANNEL_KEY)
    c = _make_consolidator(log)

    await _idle(c, CHANNEL_KEY)

    assert len(calls) == 1
    assert _marker(log, CHANNEL_KEY) == 25


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["fact_origin_gate", "lesson_origin_gate"])
async def test_an_enforcing_origin_gate_still_judges_the_span_alone(
    tmp_path, setting, calls, gate
) -> None:
    # The gate judges a span by whether it holds a person's row: a span that waited
    # would reach it beside the person's next row and keep what it drops.
    setting(True, **{gate: "enforce"})
    log = _seed(tmp_path, 25)
    c = _make_consolidator(log)

    await _idle(c)

    assert len(calls) == 1
    assert _marker(log) == 25


@pytest.mark.asyncio
async def test_a_session_end_deferral_leaves_the_span_to_the_idle_sweep(
    tmp_path, setting, calls
) -> None:
    setting(True)
    log = _seed(tmp_path, 25)
    c = _make_consolidator(log)
    assert KEY not in c._last_activity  # no turn and no seed tracked it

    c.consolidate_session(KEY)
    await _drain(c)

    assert calls == []
    assert _marker(log) == 0
    assert KEY in c._last_activity  # the idle sweep checks it again; the age cap fires
