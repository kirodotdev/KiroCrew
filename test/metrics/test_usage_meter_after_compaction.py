"""After an in-place compaction the Context panel's meter must not keep the reading
taken before it.

Drives the REAL emitter into a real crew log, folds it with the real ``usage`` fold and
reads it back through ``context_trace``, as the Context panel does. No clock is read
and nothing waits: every entry is written and drained before the read.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from crew_log_drain import assert_drained

from kiro_crew.acp import kas_profile
from kiro_crew.context_blocks import PHASE_PER_TURN, USER_LABEL
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import projection_usage_measured as measured_mod
from kiro_crew.dashboard.handlers import usage as usage_mod

SLOT = "chat-compaction-meter"
UNIT = "acp-compaction-meter"
WINDOW = 200_000
FRAMES = Path(__file__).parent.parent / "fixtures" / "acp_frames" / "kas" / "profile"


def _engine_profile() -> dict[str, Any]:
    """The engine's own measurement, built by the real parser from a captured frame."""
    stats = type("Stats", (), {"kas_profile": None})()
    completion = json.loads((FRAMES / "turn_completion.summary.json").read_text("utf-8"))
    kas_profile.record_breakdown(stats, completion["params"]["update"]["_meta"]["kiro"])
    profile = copy.deepcopy(stats.kas_profile)
    profile["turn_id"] = "engine-turn-1"
    return profile


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()


def _turn(
    turn: int,
    chars: int,
    used: int,
    window: int = WINDOW,
    profile: dict[str, Any] | None = None,
) -> None:
    crew_log_emit.on_context_composed(
        UNIT, turn, blocks={USER_LABEL: 40, "lessons": chars - 40}, phase=PHASE_PER_TURN
    )
    crew_log_emit.on_context_measured(UNIT, turn, profile=profile)
    crew_log_emit.on_turn_completed(
        UNIT,
        turn,
        model="model-a",
        credits=0.1,
        context_used=used,
        context_window=window,
        stop_reason="end_turn",
    )


def _latest() -> dict[str, Any]:
    assert_drained()
    crew_log.forget_slot_folds()
    latest = usage_mod.context_trace(SLOT, 14)["latest"]
    assert latest is not None
    return latest


def test_the_meter_after_an_in_place_compaction_is_the_after_reading():
    crew_log_emit.on_session_opened(UNIT, slot=SLOT)
    crew_log_emit.on_request_configured(
        UNIT, 1, model="model-a", provider="acp", context_window=WINDOW
    )
    _turn(2, 4_000, used=120_000)
    _turn(4, 4_000, used=170_000)
    before = _latest()
    # Guard: the turn's own reading is what the panel shows before the compaction.
    assert (before["context_used"], before["context_window"]) == (170_000, WINDOW)

    # The gateway compacts the session in place, between turns, 85% -> 20%.
    crew_log_emit.on_compaction_applied(UNIT, pct_before=85.0, pct_after=20.0)
    after = _latest()

    # Crew's own sums restarted (this already holds on the pin) ...
    assert sum(after["ours"].values()) == 0
    # ... but the meter must be the provider's after-reading, 20% of the same window,
    # not the 170,000 tokens (85%) read before the compaction.
    assert after["context_used"] == 40_000, after["context_used"]
    assert after["context_window"] == WINDOW
    assert after["loop_chars"] == int(40_000 * measured_mod.CHARS_PER_TOKEN)

    # The next turn's own reading still wins.
    _turn(6, 1_000, used=41_500)
    assert _latest()["context_used"] == 41_500


def test_a_reading_with_no_window_is_unknown_after_an_in_place_compaction():
    crew_log_emit.on_session_opened(UNIT, slot=SLOT)
    _turn(2, 4_000, used=170_000, window=0)
    crew_log_emit.on_compaction_applied(UNIT, pct_before=85.0, pct_after=20.0)
    after = _latest()
    # A percentage cannot be turned into tokens without a window: the pre-compaction
    # count describes a context that is gone, so the panel is told nothing rather
    # than 170,000.
    assert after["context_used"] == 0, after["context_used"]
    assert after["loop_chars"] == 0


def test_an_engine_breakdown_from_before_an_in_place_compaction_is_not_shown_as_current():
    """Kiro Agent with an explicit threshold: the gateway compacts in place, and the
    newest engine breakdown belongs to the turn that closed before it."""
    crew_log_emit.on_session_opened(UNIT, slot=SLOT)
    _turn(2, 4_000, used=170_000, profile=_engine_profile())
    before = _latest()
    # Guard: the engine's own breakdown is what the panel shows before the compaction.
    assert before["engine"] is not None
    crew_log_emit.on_compaction_applied(UNIT, pct_before=85.0, pct_after=20.0)
    after = _latest()
    assert after["engine"] is None, after["engine"] and after["engine"]["total_chars"]
    assert after["context_used"] == 40_000
