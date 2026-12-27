"""``memory.batch_preference_passes``: fewer, larger preference-only passes.

Off (the default) a preference-only pass runs every 30 rows whoever wrote them. On, it
waits for 300 rows, and a window no person wrote in is covered with no model call. The
history marker never moves for a skipped window, so the idle, session-end and manual
passes still prompt its rows. The provider call is a counting stub throughout.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from history_consolidation_retry_helpers import _drain, _make_consolidator

from kiro_crew import history as history_mod
from kiro_crew.consolidation_defer import (
    BATCH_PREFS_ROWS,
    batch_preference_passes,
    drain_position,
)
from kiro_crew.history import ConversationLog, HistoryConsolidator

KEY = "dashboard:worker-tab"
CHANNEL_KEY = "slack:C0TEST:1700000000.000100"
THRESHOLD = history_mod._CONSOLIDATION_THRESHOLD


def _row(i: int, text: str = "") -> dict:
    """An automation row: a relayed brief, a wake, a cron prompt or a reply."""
    kind = i % 4
    if kind == 0:
        return {"role": "user", "content": f"brief {i} {text}", "meta": {"relay": {"from": "x"}}}
    if kind == 1:
        return {"role": "nudge", "content": f"[auto-nudge cycle {i}] {text}"}
    if kind == 2:
        return {"role": "user", "content": f"cron prompt {i} {text}"}
    return {"role": "assistant", "content": f"status {i} {text}"}


def _person(text: str = "I prefer short status notes.") -> dict:
    return {"role": "user", "content": text, "meta": {"human": True}}


def _seed(tmp_path: Path, rows: list[dict], key: str = KEY) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    now = time.time()  # flake-ok: every row is an hour old, no cap is near
    stamp = datetime.fromtimestamp(now - 3600, timezone.utc).isoformat()
    meta = {"_type": "metadata", "created_at": stamp, "last_consolidated": 0}
    path = log._path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [meta, *({**r, "ts": stamp} for r in rows)]
    path.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    return log


def _append(log: ConversationLog, rows: list[dict], key: str = KEY) -> None:
    with history_mod.allow_on_loop_persist():
        for row in rows:
            log.append(key, row["role"], row["content"], extra_meta=row.get("meta"))


@pytest.fixture
def setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write ``memory.batch_preference_passes`` (None: no key) to a home of its own.

    Every other key is left out, so both origin gates run at their default ``enforce``.
    """
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))

    def write(value: object) -> None:
        memory = {} if value is None else {"batch_preference_passes": value}
        (home / "config.json").write_text(json.dumps({"memory": memory}), encoding="utf-8")

    return write


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every prompt the provider stub was sent."""
    prompts: list[str] = []

    async def stub(self, prompt: str, **_kw) -> dict:
        prompts.append(prompt)
        return {"history_entry": "Work was done."}

    monkeypatch.setattr(HistoryConsolidator, "_call_llm", stub)
    return prompts


async def _turn(c: HistoryConsolidator, key: str = KEY) -> None:
    c.maybe_consolidate(key)
    await _drain(c)


async def _idle(c: HistoryConsolidator, key: str = KEY) -> None:
    c._activity_seeded = True
    c._last_activity[key] = 0.0
    c.check_idle_sessions()
    await _drain(c)


async def _end(c: HistoryConsolidator, key: str = KEY) -> None:
    c.consolidate_session(key)
    await _drain(c)


async def _manual(c: HistoryConsolidator, key: str = KEY) -> None:
    assert await c.consolidate_now(key) is True


def _marker(log: ConversationLog, key: str = KEY) -> int:
    return int(log.get_metadata(key).get("last_consolidated", 0) or 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, False], ids=["no-key", "off"])
async def test_off_runs_a_pass_every_30_rows_whoever_wrote_them(
    tmp_path, setting, calls, value
) -> None:
    setting(value)
    log = _seed(tmp_path, [_row(i) for i in range(THRESHOLD)])
    c = _make_consolidator(log)

    await _turn(c)

    assert len(calls) == 1
    assert c._prefs_offset[KEY] == THRESHOLD


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", [_idle, _end, _manual], ids=["idle", "session-end", "manual"])
async def test_an_automation_window_costs_no_call_and_a_history_pass_still_reads_it(
    tmp_path, setting, calls, caplog, reader
) -> None:
    setting(True)
    log = _seed(tmp_path, [_row(i) for i in range(BATCH_PREFS_ROWS)])
    c = _make_consolidator(log)

    with caplog.at_level("INFO", logger="kiro_crew.history"):
        await _turn(c)

    assert calls == []
    assert c._prefs_offset[KEY] == BATCH_PREFS_ROWS
    assert log.prefs_position(KEY) == (BATCH_PREFS_ROWS, 0)  # a restart does not re-read it
    assert _marker(log) == 0
    assert "consolidation_attempts" not in log.get_metadata(KEY)
    assert f"preference pass skipped for {KEY}: 300 row(s)" in caplog.text

    await reader(c)

    assert len(calls) == 1
    assert "brief 0 " in calls[0] and "status 299 " in calls[0]
    assert _marker(log) == BATCH_PREFS_ROWS


@pytest.mark.asyncio
async def test_a_persons_row_is_prompted_once_300_rows_wait(tmp_path, setting, calls) -> None:
    setting(True)
    log = _seed(tmp_path, [_person(), *(_row(i) for i in range(BATCH_PREFS_ROWS - 2))])
    c = _make_consolidator(log)

    await _turn(c)
    assert calls == []
    assert KEY not in c._prefs_offset

    _append(log, [{"role": "assistant", "content": "Done."}])
    await _turn(c)

    assert len(calls) == 1
    assert "short status notes" in calls[0]
    assert c._prefs_offset[KEY] == BATCH_PREFS_ROWS


@pytest.mark.asyncio
async def test_a_short_chat_keeps_its_preference_through_the_idle_pass(
    tmp_path, setting, calls
) -> None:
    setting(True)
    log = _seed(tmp_path, [_person(), {"role": "assistant", "content": "Noted."}])
    c = _make_consolidator(log)

    await _turn(c)
    assert calls == []
    await _idle(c)

    assert len(calls) == 1
    assert "short status notes" in calls[0]


@pytest.mark.asyncio
async def test_a_persons_row_past_a_skipped_chunk_stays_pending(tmp_path, setting, calls) -> None:
    """The chunk stops at the prompt budget, so only the rows it covers are skipped."""
    setting(True)
    rows = [_row(i, "x" * 1000) for i in range(BATCH_PREFS_ROWS - 1)]
    log = _seed(tmp_path, [*rows, _person()])
    c = _make_consolidator(log)

    await _turn(c)
    covered = c._prefs_offset[KEY]
    assert calls == []
    assert 0 < covered < BATCH_PREFS_ROWS - 1

    _append(log, [_row(i) for i in range(BATCH_PREFS_ROWS)])  # another batch waits
    for _ in range(8):  # one chunk a turn, until less than a batch is left
        await _turn(c)

    assert len(calls) == 1
    assert "short status notes" in calls[0]


@pytest.mark.asyncio
async def test_a_channel_session_is_batched_but_never_skipped(tmp_path, setting, calls) -> None:
    """Most channel transports write the person's row with no ``meta.human``."""
    setting(True)
    rows = [{"role": "user", "content": f"m{i}"} for i in range(BATCH_PREFS_ROWS)]
    log = _seed(tmp_path, rows, CHANNEL_KEY)
    c = _make_consolidator(log)

    await _turn(c, CHANNEL_KEY)

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_restart_before_the_first_batch_keeps_the_waiting_rows(
    tmp_path, setting, calls
) -> None:
    setting(True)
    log = _seed(tmp_path, [_person(), *(_row(i) for i in range(BATCH_PREFS_ROWS - 2))])
    await _turn(_make_consolidator(log))

    _append(log, [{"role": "assistant", "content": "Done."}])
    await _turn(_make_consolidator(log))

    assert len(calls) == 1
    assert "short status notes" in calls[0]


@pytest.mark.asyncio
async def test_turning_it_off_applies_at_the_next_turn_and_repeats_nothing(
    tmp_path, setting, calls
) -> None:
    setting(True)
    log = _seed(tmp_path, [_row(i) for i in range(BATCH_PREFS_ROWS)])
    c = _make_consolidator(log)
    await _turn(c)
    assert calls == []

    setting(False)
    await _turn(c)
    assert calls == []  # the skipped window stays covered

    _append(log, [_row(1000 + i) for i in range(THRESHOLD)])
    await _turn(c)

    assert len(calls) == 1
    assert "status 299 " not in calls[0] and "brief 1000 " in calls[0]


@pytest.mark.parametrize(
    ("value", "expected"), [(None, False), (False, False), (True, True), ("nonsense", False)]
)
def test_the_setting_reads_strictly(setting, value, expected) -> None:
    setting(value)
    assert batch_preference_passes() is expected


def test_an_unreadable_config_reads_as_off(monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    def refuse(*_a, **_kw):
        raise OSError("unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", refuse)
    assert batch_preference_passes() is False


async def _replay(tmp_path, setting, calls, on: bool, turns: list[list[dict]]) -> tuple[int, int]:
    """Model calls and prompt characters for *turns*, then the idle pass that ends the chat."""
    calls.clear()
    base = tmp_path / ("on" if on else "off")
    setting(on)
    log = _seed(base, [])
    c = _make_consolidator(log)
    for rows in turns:
        _append(log, rows)
        await _turn(c)
    while _marker(log) < log.consolidation_counts(KEY)[0]:
        c._history_consolidated.clear()
        await _idle(c)
    return len(calls), sum(map(len, calls))


@pytest.mark.asyncio
async def test_replayed_chats_need_far_fewer_passes(tmp_path, setting, calls) -> None:
    """20 turns of 15 rows: a worker tab needs only its history pass, a person's tab one more."""
    worker = [[_row(t * 15 + i) for i in range(15)] for t in range(20)]
    person = [[_person(f"note {t}"), *rows[1:]] for t, rows in enumerate(worker)]

    worker_off = await _replay(tmp_path / "w", setting, calls, False, worker)
    worker_on = await _replay(tmp_path / "w", setting, calls, True, worker)
    person_off = await _replay(tmp_path / "p", setting, calls, False, person)
    person_on = await _replay(tmp_path / "p", setting, calls, True, person)

    assert (worker_off[0], worker_on[0]) == (11, 1)
    assert (person_off[0], person_on[0]) == (11, 2)
    assert worker_on[1] < worker_off[1] and person_on[1] < person_off[1]


#: A rotation size small enough for a test chat to pass it: about 600 rows of these.
ROTATE_BYTES = 60_000


def _history_prompts(calls: list[str]) -> list[str]:
    return [p for p in calls if '"history_entry"' in p]


async def _busy_chat(
    log: ConversationLog,
    turns: int,
    restart_every: int | None = None,
    person_every: int | None = None,
) -> HistoryConsolidator:
    """*turns* turns of 15 rows with no idle gap; a fresh consolidator every *restart_every*."""
    c = _make_consolidator(log)
    for t in range(turns):
        if restart_every and t and t % restart_every == 0:
            c = _make_consolidator(log)
        rows = [_row(t * 15 + i, "end") for i in range(15)]
        if person_every and t % person_every == 0:
            rows[0] = _person(f"person note {t} end")
        _append(log, rows)
        await _turn(c)
    return c


def _rotations(log: ConversationLog) -> int:
    return int(log.get_metadata(KEY).get("rotation_generation", 0) or 0)


@pytest.fixture
def small_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history_mod, "_SESSION_MAX_BYTES", ROTATE_BYTES)


@pytest.mark.asyncio
@pytest.mark.parametrize("restart_every", [None, 7], ids=["one-process", "restarts"])
async def test_a_rotation_archives_no_row_a_pass_has_not_read(
    tmp_path, setting, calls, small_rotation, restart_every
) -> None:
    """A busy chat has no idle gap, so only a history pass started by a turn reads its rows."""
    setting(True)
    log = _seed(tmp_path, [])

    await _busy_chat(log, 90, restart_every=restart_every)

    assert _rotations(log) >= 1
    read = "\n".join(calls)
    live = {r["content"] for r in log.read_messages(KEY)}
    unread = [
        i
        for i in range(90 * 15)
        if _row(i, "end")["content"] not in read and _row(i, "end")["content"] not in live
    ]
    assert unread == []
    assert len(_history_prompts(calls)) == len(calls)  # no preference pass was billed


@pytest.mark.asyncio
async def test_a_persons_rows_reach_a_prompt_across_a_rotation(
    tmp_path, setting, calls, small_rotation
) -> None:
    setting(True)
    log = _seed(tmp_path, [])

    await _busy_chat(log, 90, person_every=5)

    assert _rotations(log) >= 1
    read = "\n".join(calls)
    live = {r["content"] for r in log.read_messages(KEY)}
    notes = [f"person note {t} end" for t in range(0, 90, 5)]
    assert [n for n in notes if n not in read and n not in live] == []


@pytest.mark.asyncio
async def test_a_drain_moves_the_preference_position_to_the_marker(
    tmp_path, setting, calls, small_rotation
) -> None:
    """The history pass prompted the preference keys too, so the next batch starts there."""
    setting(True)
    log = _seed(tmp_path, [_person(), *(_row(i, "x" * 250) for i in range(149))])
    assert log._path(KEY).stat().st_size * 2 >= ROTATE_BYTES
    c = _make_consolidator(log)

    await _turn(c)

    assert len(calls) == 1 and '"history_entry"' in calls[0]
    assert "short status notes" in calls[0]
    assert _marker(log) == 150
    assert log.prefs_position(KEY) == (150, 0)  # a restart starts the next batch there


@pytest.mark.parametrize(
    ("recorded", "expected"), [(120, 120), (30, 50), (None, 50)], ids=["further", "behind", "none"]
)
def test_a_drain_resumes_at_the_marker_or_a_further_recorded_position(
    tmp_path, recorded, expected
) -> None:
    """After a restart the in-memory offset is empty; a recorded batch end past the marker stands."""
    log = _seed(tmp_path, [_row(i) for i in range(150)])
    fields: dict = {"last_consolidated": 50}
    if recorded is not None:
        fields |= {"prefs_consolidated": recorded, "prefs_consolidated_generation": 0}
    log.update_metadata(KEY, fields)

    assert drain_position(log, KEY) == (expected, 0)


@pytest.mark.asyncio
async def test_a_drain_whose_answer_goes_stale_waits_before_the_next(
    tmp_path, setting, small_rotation, monkeypatch
) -> None:
    """A message during the drain's model call discards its answer; the next turn waits."""
    setting(True)
    log = _seed(tmp_path, [_row(i, "x" * 250) for i in range(150)])
    prompts: list[str] = []

    async def stub(self, prompt: str, **_kw) -> dict:
        prompts.append(prompt)
        _append(self._log, [_person("A message sent while the model reads.")])
        return {"history_entry": "Work was done."}

    monkeypatch.setattr(HistoryConsolidator, "_call_llm", stub)
    c = _make_consolidator(log)

    await _turn(c)
    assert len(prompts) == 1 and _marker(log) == 0  # the answer was discarded

    await _turn(c)
    assert len(prompts) == 1


@pytest.mark.asyncio
async def test_off_starts_no_history_pass_from_a_turn(
    tmp_path, setting, calls, small_rotation
) -> None:
    setting(False)
    log = _seed(tmp_path, [])

    await _busy_chat(log, 30)

    assert calls and _history_prompts(calls) == []


@pytest.mark.asyncio
async def test_a_small_batched_chat_starts_no_history_pass_from_a_turn(
    tmp_path, setting, calls, small_rotation
) -> None:
    """Under half the rotation size the rows wait for the idle or session-end pass."""
    setting(True)
    log = _seed(tmp_path, [])

    await _busy_chat(log, 15)

    assert log._path(KEY).stat().st_size * 2 < ROTATE_BYTES
    assert calls == []
