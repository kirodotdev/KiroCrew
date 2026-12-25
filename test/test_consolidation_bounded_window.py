"""A consolidation pass reads only the rows it can prompt.

One pass prompts one budget-sized chunk. Decoding, deep-copying and re-reading
the whole unconsolidated tail for it costs hundreds of MiB on a long channel
member's transcript (a 163 MB tail). The pass holds memory in proportion to its
chunk, prompts exactly the chunk ``_consolidation_chunk`` picks, advances the
marker by exactly that chunk, and still notices a transcript that changed while
the model ran.
"""

import asyncio
import gc
import json
import tracemalloc
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew.history import (
    _CONSOLIDATION_PROMPT_BUDGET_CHARS,
    ConversationLog,
    HistoryConsolidator,
    _consolidation_chunk,
    _fmt_message,
)
from kiro_crew.history_consolidation import _CONSOLIDATION_STALE

KEY = "dashboard:chat-bounded-window"
ROWS = 20000
BODY = 1000  # ~20 MB of tail; one chunk is ~60 rows of it


def _make_consolidator(log: ConversationLog, **kw: Any) -> HistoryConsolidator:
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    kw.setdefault("history_idle_secs", 0)
    kw.setdefault("sessions", None)
    return HistoryConsolidator(log=log, memory=memory, migrated=True, **kw)


def _long_log(tmp_path) -> ConversationLog:
    """A transcript of ROWS alternating user/assistant rows, none consolidated.

    Two rows go through ``append`` so the file has the real metadata line and
    row shape; the rest are copies of those two rows written straight to the
    file, which keeps the fixture fast at this size.
    """
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        log.append(KEY, "user", "row-0-")
        log.append(KEY, "assistant", "row-1-")
    path = log._path(KEY)
    lines = path.read_text(encoding="utf-8").splitlines()
    meta, samples = lines[: len(lines) - 2], [json.loads(line) for line in lines[-2:]]
    filler = "abcdefghij" * (BODY // 10)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(meta) + "\n")
        for i in range(ROWS):
            row = dict(samples[i % 2])
            row["content"] = f"row-{i}-" + filler
            fh.write(json.dumps(row) + "\n")
    return log


def _fresh(tmp_path) -> ConversationLog:
    """A new log object on the same files: nothing is cached in memory yet."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    return log


@pytest.mark.asyncio
async def test_a_pass_over_a_long_tail_holds_about_one_chunk(tmp_path) -> None:
    _long_log(tmp_path)
    log = _fresh(tmp_path)
    c = _make_consolidator(log)
    held: dict[str, int] = {}

    async def model(_prompt, **_kw):
        gc.collect()
        held["during"] = tracemalloc.get_traced_memory()[0] - held["base"]
        return {"history_entry": "e"}

    gc.collect()
    tracemalloc.start()
    try:
        held["base"] = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        with patch.object(c, "_call_llm", AsyncMock(side_effect=model)):
            await c._consolidate(KEY, include_history=True)
        peak = tracemalloc.get_traced_memory()[1] - held["base"]
    finally:
        tracemalloc.stop()
    tail_bytes = ROWS * BODY
    # One chunk is 64 K characters; allow generous room for parsing and the
    # prompt, but far less than the ~20 MB tail a whole-tail read holds.
    assert held["during"] < tail_bytes // 4, held
    assert peak < tail_bytes // 2, (peak, tail_bytes)


@pytest.mark.asyncio
async def test_the_prompt_and_the_marker_are_exactly_one_chunk(tmp_path) -> None:
    log = _long_log(tmp_path)
    everything = log.read_messages(KEY)
    expected = _consolidation_chunk(everything)
    assert 0 < len(expected) < len(everything)
    log = _fresh(tmp_path)
    c = _make_consolidator(log)
    seen: list[str] = []

    async def model(prompt, **_kw):
        seen.append(prompt)
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", AsyncMock(side_effect=model)):
        await c._consolidate(KEY, include_history=True)

    assert len(seen) == 1
    rendered = "\n".join(_fmt_message(m) for m in expected)
    assert rendered in seen[0]
    first_unprompted = _fmt_message(everything[len(expected)])
    assert first_unprompted not in seen[0]
    assert int(log.get_metadata(KEY).get("last_consolidated", 0)) == len(expected)
    assert len("\n".join(_fmt_message(m) for m in expected)) <= _CONSOLIDATION_PROMPT_BUDGET_CHARS


@pytest.mark.asyncio
async def test_a_second_pass_starts_where_the_first_stopped(tmp_path) -> None:
    log = _long_log(tmp_path)
    everything = log.read_messages(KEY)
    first = _consolidation_chunk(everything)
    second = _consolidation_chunk(everything[len(first) :])
    log = _fresh(tmp_path)
    c = _make_consolidator(log)
    prompts: list[str] = []

    async def model(prompt, **_kw):
        prompts.append(prompt)
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", AsyncMock(side_effect=model)):
        await c._consolidate(KEY, include_history=True)
        c._history_consolidated.clear()
        await c._consolidate(KEY, include_history=True)

    assert len(prompts) == 2
    assert "\n".join(_fmt_message(m) for m in second) in prompts[1]
    assert int(log.get_metadata(KEY).get("last_consolidated", 0)) == len(first) + len(second)


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ("edit_prompted_row", "user_append", "marker_moved"))
async def test_a_change_while_the_model_runs_still_discards_the_result(tmp_path, mutation) -> None:
    _long_log(tmp_path)
    log = _fresh(tmp_path)
    c = _make_consolidator(log)

    async def model(_prompt, **_kw):
        with history_mod.allow_on_loop_persist():
            if mutation == "edit_prompted_row":
                rows = log.read_messages(KEY)
                rows[3]["content"] = "edited while the model was thinking"
                await asyncio.to_thread(log.rewrite_session, KEY, rows)
            elif mutation == "user_append":
                log.append(KEY, "user", "a new message from the person")
            else:
                generation = log.rotation_generation(KEY)
                log.mark_consolidated(KEY, 2, generation)
        return {"history_entry": "e"}

    with patch.object(c, "_call_llm", AsyncMock(side_effect=model)):
        outcome = await c._consolidate(KEY, include_history=True)

    assert outcome is _CONSOLIDATION_STALE
    c._memory.append_history.assert_not_called()
    marker = int(log.get_metadata(KEY).get("last_consolidated", 0))
    if mutation == "user_append":
        assert marker < 0  # the append rotated: the unread rows that left are counted
    else:
        assert marker == (2 if mutation == "marker_moved" else 0)
