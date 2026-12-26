"""The queue's byte budget sits under what the header readers take.

Export, the restricted-session gate, pins and ``/note`` read at most
``TRANSCRIPT_HEADER_MAX_BYTES`` of a transcript's first line and treat a longer
one as unreadable. A queue the save keeps stays under that on its own, and a
prompt past the budget is reported as not durable by the card verdict and the
save alike. A restore admits more, so a line saved under a larger budget comes
back whole, its part past the writer's budget marked on the card.
"""

from __future__ import annotations

import pytest
from test_queued_prompt_durability import _busy_slot, _make_state, _meta

from kiro_crew.dashboard import slot_queue_repository as sqr
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.slot_persistence import metadata_line
from kiro_crew.dashboard.slot_queue_repository import (
    MAX_DURABLE_QUEUE_BYTES,
    refused_durable_ids,
    sanitize_restored_queue,
    warn_if_not_durable,
)
from kiro_crew.history import TRANSCRIPT_HEADER_MAX_BYTES


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


def _first_line(state) -> bytes:
    return state.conversation_log._path("dashboard:s1").read_bytes().split(b"\n")[0]


class TestTheHeaderCeiling:
    def test_a_prompt_too_long_for_the_header_readers_is_reported_not_durable(
        self, state, caplog
    ) -> None:
        slot = _busy_slot(state)
        pins = {"store": "", "pins": [{"kind": "lesson", "id": "l1", "said": ["p" * 20_000]}]}
        state.conversation_log.update_metadata("dashboard:s1", {"pinned_memories": pins})
        big_id = slot.queue_append("x" * 70_000)
        slot.queue_append("my follow-up")

        assert refused_durable_ids(slot.durable_source()) == {big_id}
        assert warn_if_not_durable(slot.durable_source(), big_id, slot.key) is False
        caplog.clear()
        with caplog.at_level("WARNING"):
            assert _save_slot_to_history(state, slot, closed=False) is True

        assert len(_first_line(state)) < TRANSCRIPT_HEADER_MAX_BYTES
        meta = _meta(state)
        assert [e["content"] for e in meta["queued_prompts"]] == ["my follow-up"]
        assert meta["pinned_memories"] == pins
        warnings = [
            r
            for r in caplog.records
            if r.name == metadata_line.logger.name and "exceed the durable queue" in r.getMessage()
        ]
        assert len(warnings) == 1
        assert "1 queued prompt(s)" in warnings[0].getMessage()
        # Reported once, not owed again, so the flush does not rewrite it every tick.
        assert slot.queue_persist_pending is False

    def test_a_queue_that_fills_its_whole_budget_still_fits_the_header_readers(self, state) -> None:
        slot = _busy_slot(state)
        prompts = ["x" * (MAX_DURABLE_QUEUE_BYTES // 4 - 200) for _ in range(4)]
        for prompt in prompts:
            slot.queue_append(prompt)

        assert _save_slot_to_history(state, slot, closed=False) is True

        assert [e["content"] for e in _meta(state)["queued_prompts"]] == prompts
        assert refused_durable_ids(slot.durable_source()) == set()
        assert len(_first_line(state)) < TRANSCRIPT_HEADER_MAX_BYTES


def _two_halves() -> list[dict[str, str]]:
    # Past the header ceiling together, and each alone within the writer's budget.
    half = TRANSCRIPT_HEADER_MAX_BYTES // 2 + 1_000
    assert half < MAX_DURABLE_QUEUE_BYTES < TRANSCRIPT_HEADER_MAX_BYTES < 2 * half
    assert 2 * half < sqr.MAX_RESTORED_QUEUE_BYTES
    return [{"id": "q1", "content": "x" * half}, {"id": "q2", "content": "y" * half}]


def test_a_line_past_the_writers_budget_restores_whole_and_marks_the_rest() -> None:
    # A line saved under a 256,000-byte budget must restore whole.
    assert sqr.MAX_RESTORED_QUEUE_BYTES >= 256_000

    restored = sanitize_restored_queue(_two_halves())

    assert [e["id"] for e in restored] == ["q1", "q2"]
    assert refused_durable_ids(restored) == {"q2"}


def _restored_from(state, raw: list[dict[str, str]]):
    slot = _busy_slot(state)
    assert _save_slot_to_history(state, slot, closed=False) is True
    del state._slots["s1"]
    state.conversation_log.update_metadata("dashboard:s1", {"queued_prompts": raw})
    restored = _rehydrate_slot_from_history(state, "s1")
    assert restored is not None
    return restored


class TestARestoreOfALargerQueue:
    def test_it_owes_the_save_that_writes_the_part_that_fits(self, state) -> None:
        slot = _restored_from(state, _two_halves())
        assert len(_first_line(state)) > TRANSCRIPT_HEADER_MAX_BYTES

        assert [e["id"] for e in slot._queue] == ["q1", "q2"]
        # Owed, so cancelling q2 now is not left for the next restart to undo.
        assert slot.queue_persist_pending is True
        assert _save_slot_to_history(state, slot, closed=False) is True

        assert len(_first_line(state)) < TRANSCRIPT_HEADER_MAX_BYTES
        assert [e["id"] for e in _meta(state)["queued_prompts"]] == ["q1"]
        assert slot.queue_persist_pending is False

    def test_a_queue_that_fits_owes_no_write(self, state) -> None:
        slot = _restored_from(state, [{"id": "q1", "content": "my follow-up"}])

        assert [e["content"] for e in slot._queue] == ["my follow-up"]
        assert slot.queue_persist_pending is False
