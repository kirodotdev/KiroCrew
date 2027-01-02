"""A later eval session reads the lessons and preference records its store holds.

Between two sessions the runner consolidates the finished one, and the consolidator
stores each lesson it extracts in the scenario's own vector store. A later session's
context reads that store's lessons and preference records, each within its budget,
unless the scenario seeds ``seed.lessons``: the lessons block has one source, so such a
scenario reads the seeded file in every later session. The real runner, conversation
log and consolidator run here; only the model is scripted.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import recall_pool
from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.eval.runner import EvalRunner
from kiro_crew.eval.scenario import _parse_scenario
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.vector_memory import VectorMemoryStore

#: The consolidation passes here are background helper turns, which are refused while
#: the host's memory posture is critical (see ``ample_host_free_memory``).
pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

_TEACH = "From now on write dates as year, month, day."
_LEARNED = "Always write dates as year, month, day in the crate ledger."
_SEEDED = "Sign every crate ledger entry with the shift letter."
_PREFERENCE = "viridian ink"
_EXTRACTED = json.dumps(
    {
        "history_entry": "The user asked for one date format in the crate ledger.",
        "lessons": [{"rule": _LEARNED, "category": "knowledge"}],
    }
)


def _store_a_preference() -> None:
    """Put one preference record into the running scenario's store, as an agent's memory tool does."""
    store = VectorMemoryStore(db_path=Path(os.environ["KIROCREW_WORKSPACE"]) / "vector_memory.db")
    try:
        store.init()
        store.set_semantic("pref.ledger_ink", _PREFERENCE, source="user_explicit", confidence=1.0)
    finally:
        store.close()


class _Provider:
    """Records each message under its session key; a consolidation session extracts one lesson.

    With *remembers*, the first session also stores a preference record.
    """

    cwd = model_pin_refused = ""
    session_head_held = False

    def __init__(self, key: str, seen: list[tuple[str, str]], remembers: bool) -> None:
        self._key, self._seen, self._remembers = key, seen, remembers

    async def start(self) -> None: ...
    async def shutdown(self) -> None: ...

    async def stream(self, message: str, **_kw: Any):
        self._seen.append((self._key, message))
        if self._remembers and self._key.startswith("eval_teach_"):
            await asyncio.to_thread(_store_a_preference)
        text = "Noted." if self._key.startswith("eval_") else _EXTRACTED
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        yield LLMEvent(kind=EVENT_COMPLETE)


async def _sent(
    ws: Any, seed: dict[str, Any] | None = None, remembers: bool = False
) -> dict[str, str]:
    """The message each of three sessions was sent by the real runner, by session name."""
    doc = {
        "name": "ledger",
        "sessions": [
            {"name": "teach", "turns": [{"user": _TEACH}]},
            {"name": "recall", "turns": [{"user": "Add today's crate entry."}]},
            {"name": "again", "turns": [{"user": "Add another crate entry."}]},
        ],
        **({"seed": seed} if seed else {}),
    }
    seen: list[tuple[str, str]] = []
    runner = EvalRunner(
        provider_factory=lambda key, **kw: _Provider(key, seen, remembers), workspace_dir=ws
    )
    await runner.run_scenario(_parse_scenario(doc))
    return {
        name: message
        for key, message in seen
        for name in ("teach", "recall", "again")
        if key.startswith(f"eval_{name}_")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "seed",
    [
        pytest.param(None, id="no-seed"),
        pytest.param({"preferences": "# User Preferences\n- Ink: green\n"}, id="other-seed"),
    ],
)
async def test_a_stored_lesson_is_in_every_later_sessions_prompt(tmp_path, seed) -> None:
    sent = await _sent(tmp_path, seed)
    assert sent["teach"] == _TEACH
    assert _LEARNED in sent["recall"]
    assert _LEARNED in sent["again"]


@pytest.mark.asyncio
async def test_a_stored_preference_record_is_in_every_later_sessions_prompt(tmp_path) -> None:
    sent = await _sent(tmp_path, remembers=True)
    assert sent["teach"] == _TEACH
    assert f"pref.ledger_ink: {_PREFERENCE}" in sent["recall"]
    assert f"pref.ledger_ink: {_PREFERENCE}" in sent["again"]


@pytest.mark.asyncio
async def test_a_scenario_that_seeds_file_lessons_reads_them_in_every_later_session(
    tmp_path,
) -> None:
    sent = await _sent(tmp_path, {"lessons": [_SEEDED]})
    assert sent["teach"] == _TEACH
    assert _SEEDED in sent["recall"]
    assert _SEEDED in sent["again"]


@pytest.mark.asyncio
async def test_the_stored_lessons_are_read_in_this_process_with_the_recall_pool_on(
    tmp_path, monkeypatch
) -> None:
    """No read is handed to a recall pool child, which would hold the store's database open."""
    handed: list[str] = []
    monkeypatch.setattr(recall_pool, "pool_enabled", lambda: True)
    monkeypatch.setattr(recall_pool, "offload", lambda _store, kind, _args: handed.append(kind))
    recorder = recall_pool.offload
    sent = await _sent(tmp_path)
    assert _LEARNED in sent["recall"]
    assert handed == [] and recall_pool.offload is recorder
