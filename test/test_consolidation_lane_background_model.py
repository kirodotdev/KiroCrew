"""With the fabric on, a saved Background Model reaches every consolidation lane.

Main keeps one ``_consolidate`` session and resets it when a setting it started with
changes; the fabric runs consolidation on ``consolidation_gate.keys()``. The callers,
the config file and the session manager are the real ones of
``test_lite_start_takes_background_model``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_lite_start_takes_background_model import (  # noqa: F401  (started_on is a fixture)
    BACKGROUND_PIN,
    SAVED_PIN,
    TEMPLATE_PIN,
    _Recorder,
    _save_background,
    _save_template,
    _watch,
    started_on,
)

from kiro_crew import consolidation_gate, llm_helpers
from kiro_crew.config import live
from kiro_crew.config.loader import _session_work_dir, config_path
from kiro_crew.session import BACKGROUND_KEY

pytestmark = pytest.mark.usefixtures("ample_host_free_memory", "runtime_fabric_on")

LANE = consolidation_gate.CONSOLIDATE_KEYS[2]


async def _turn(sessions) -> str:
    async with llm_helpers.background_turn(
        sessions, task="consolidation", agent="kirocrew-lite", session_key=LANE
    ) as client:
        return client.built_with


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("save", "saved"),
    [(_save_background, SAVED_PIN), (_save_template, TEMPLATE_PIN)],
    ids=["background-model", "template-pin"],
)
async def test_a_save_between_jobs_reaches_the_next_job_on_a_lane(
    started_on, save, saved  # noqa: F811
):
    ran_on: list[str] = []

    async def jobs(sessions):
        ran_on.append(await _turn(sessions))
        save(saved)
        ran_on.append(await _turn(sessions))

    assert await started_on(jobs, background=BACKGROUND_PIN) == [BACKGROUND_PIN, saved]
    assert ran_on == [BACKGROUND_PIN, saved]


def _save_env() -> None:
    doc = json.loads(config_path().read_text(encoding="utf-8"))
    doc["agent"]["env"] = {"BACKGROUND_PROBE": "after"}
    config_path().write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "save",
    [lambda: _save_background(SAVED_PIN), lambda: _save_template(TEMPLATE_PIN), _save_env],
    ids=["background-model", "template-pin", "agent-env"],
)
async def test_each_setting_a_lane_starts_with_resets_every_lane_once(
    started_on, save  # noqa: F811
):
    resets: list[tuple[str, ...]] = []

    async def jobs(sessions):
        await _turn(sessions)
        reset = sessions.reset_after_turns

        async def counted(keys):
            resets.append(tuple(keys))
            return await reset(keys)

        sessions.reset_after_turns = counted
        _watch(sessions)
        save()
        assert await live.watch().refresh_now() is not None
        assert sessions.get_provider(LANE) is None

    await started_on(jobs, background=BACKGROUND_PIN)
    assert resets == [(BACKGROUND_KEY, *consolidation_gate.CONSOLIDATE_KEYS)]


@pytest.mark.asyncio
async def test_every_lane_starts_in_the_first_lane_s_folder(started_on):  # noqa: F811
    """macOS and Windows share an engine only between sessions of one folder."""
    lanes = consolidation_gate.CONSOLIDATE_KEYS[:3]

    async def jobs(sessions):
        for lane in lanes:
            async with llm_helpers.background_turn(
                sessions, task="consolidation", agent="kirocrew-lite", session_key=lane
            ):
                pass

    assert len(await started_on(jobs, background=BACKGROUND_PIN)) == len(lanes)
    folders = {Path(b["work_dir"]) for b in _Recorder.built}
    assert folders == {_session_work_dir(lanes[0])}


def test_only_a_lane_past_the_first_is_given_a_folder():
    given = [bool(consolidation_gate.lane_folder(k)) for k in consolidation_gate.keys()]
    assert given == [False] + [True] * (consolidation_gate.CONSOLIDATION_LANES - 1)
    assert not consolidation_gate.lane_folder(BACKGROUND_KEY)
