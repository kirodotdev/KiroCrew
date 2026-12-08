"""A dashboard turn whose session withheld the slot's pinned model bills the model that ran.

When an account stops serving a chat's pinned model (a plan downgrade, a retired
model), the session start withholds the pin and the session runs on the backend
default; the pin is kept on the slot on purpose (``_settle_session_model``) and the
slot reports ``model_withheld``. The cron path blanks such a pin on its usage row
"instead of billing a model that never ran" (model-selection.md). The dashboard
turn's completion (``turn_stats._on_complete``) must do the same: the usage row it
writes, read by the Usage page, names the model that served the turn, as the turn's
own footer does, never the withheld pin.

Drives the real ``_run_chat`` over the real usage row store; counts the rows and
reads the model each one names.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.acp.types import STOP_REASON_END_TURN, TurnUsage
from kiro_crew.dashboard.chat_runner import _run_chat
from kiro_crew.dashboard.handlers import usage as usage_mod

WITHHELD_PIN = "pinned-model-no-longer-served"
SERVED_DEFAULT = "backend-default-model"


def _rows(shard_dir):
    return [
        json.loads(ln)
        for path in sorted(shard_dir.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].jsonl"))
        for ln in path.read_text().splitlines()
        if ln.strip()
    ]


class _Stats:
    def __init__(self, credits: float) -> None:
        self.credits = credits

    def to_turn_usage(self) -> TurnUsage:
        return TurnUsage(credits=self.credits)


def _wire(tmp_path):
    state = _make_state(tmp_path)
    client = MagicMock()
    client.client = client
    # What the session serves: the backend default it fell back to, as the
    # provider chain reports it (``read_turn_model`` walks these).
    client._resolved_model_id = SERVED_DEFAULT
    client._model = ""
    client.served_model = SERVED_DEFAULT
    client.model_pin_refused = WITHHELD_PIN
    client.last_prompt_stats = _Stats(0.0)
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.sessions.record_failure = AsyncMock()
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot("withheld-pin-slot")
    slot.append("user", "hello", "msg msg-u")
    client.shutdown = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=1.0)
    # The person's pin, kept on the slot; the session that spawned for it
    # withheld it (the verdict ``_settle_session_model`` records at spawn).
    slot.model = WITHHELD_PIN
    slot.record_model_withheld(True)
    assert slot.model_withheld is True
    return state, slot, client


@pytest.mark.asyncio
async def test_usage_row_names_the_model_that_ran_not_the_withheld_pin(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    state, slot, client = _wire(tmp_path)

    async def _stream(msg):
        client.last_prompt_stats = _Stats(2.5)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="the answer")
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason=STOP_REASON_END_TURN,
            # A reported duration gives the footer its elapsed time without a clock.
            usage=TurnUsage(credits=2.5, duration_ms=1200),
        )

    client.stream = _stream
    client.stream_command = _stream
    await _run_chat(state, slot, "test message")

    rows = _rows(tmp_path)
    assert len(rows) == 1, rows
    assert rows[0]["credits"] == pytest.approx(2.5)
    # The footer of the same turn names the model that served it.
    (reply,) = [m for m in slot.messages if m.get("content") == "the answer"]
    assert reply["meta"]["turn_stats"]["model"] == SERVED_DEFAULT
    # The pin is still on the slot (kept for re-upgrade) ...
    assert slot.model == WITHHELD_PIN
    # ... but the usage row must not bill it: the session never ran it.
    models_billed = [r["model"] for r in rows]
    assert models_billed.count(WITHHELD_PIN) == 0, models_billed
    assert models_billed == [SERVED_DEFAULT]


@pytest.mark.asyncio
async def test_a_pin_the_session_runs_is_still_billed_as_the_pin(tmp_path, monkeypatch) -> None:
    """Guard: a pin the session serves (verdict False) keeps billing the pin."""
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    state, slot, client = _wire(tmp_path)
    slot.record_model_withheld(False)
    client._resolved_model_id = WITHHELD_PIN
    client.served_model = WITHHELD_PIN
    client.model_pin_refused = ""

    async def _stream(msg):
        client.last_prompt_stats = _Stats(1.0)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="the answer")
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason=STOP_REASON_END_TURN,
            usage=TurnUsage(credits=1.0, duration_ms=1200),
        )

    client.stream = _stream
    client.stream_command = _stream
    await _run_chat(state, slot, "test message")

    assert [r["model"] for r in _rows(tmp_path)] == [WITHHELD_PIN]


@pytest.mark.asyncio
async def test_a_cut_turn_does_not_fall_back_to_the_withheld_pin(tmp_path, monkeypatch) -> None:
    """A turn that ends without ``EVENT_COMPLETE`` (Stop, ceiling) and whose chain
    names no model leaves the model blank for the usage store's own walk instead
    of billing the withheld pin."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    state, slot, client = _wire(tmp_path)
    monkeypatch.setattr(
        chat_runner, "provider_last_turn_usage", lambda c, *, since=None: TurnUsage(credits=3.0)
    )
    monkeypatch.setattr(chat_runner, "read_turn_model", lambda c: "")
    wrote = await chat_runner._persist_abnormal_turn_usage(
        slot,
        object(),
        slot.key,
        elapsed_ms=1_000,
        stop_reason=chat_runner.STOP_REASON_CANCELLED,
    )
    assert wrote is True
    rows = _rows(tmp_path)
    assert len(rows) == 1, rows
    assert rows[0]["credits"] == pytest.approx(3.0)
    assert rows[0]["model"] != WITHHELD_PIN, rows[0]
