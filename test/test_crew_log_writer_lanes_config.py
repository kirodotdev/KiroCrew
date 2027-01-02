"""``session.crew_log_writer_lanes`` sets the writer's lanes and the executor's workers together.

The writer holds one unit (and so one slot) per lane, so a few slow units take every lane
when the count is fixed. The default scales with the host (a quarter of the cpus, from 4 to
32), and the value that is configured must reach both the writer's limits and the pool that
runs its drain loops, or lanes would wait for a worker.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import executors
from kiro_crew.crew_log import emit, emit_runtime


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    yield home


def _configure(home, lanes) -> None:
    (home / "config.json").write_text(
        json.dumps({"session": {"crew_log_writer_lanes": lanes}}), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("cpus", "lanes"),
    [(1, 4), (8, 4), (16, 4), (32, 8), (64, 16), (192, 32)],
)
def test_the_default_scales_with_the_cpus_between_the_floor_and_the_cap(cpus, lanes):
    from kiro_crew.crew_log.writer_limits import auto_lanes

    assert auto_lanes(cpus) == lanes


@pytest.mark.parametrize(("stored", "used"), [(0, None), (6, 6), (500, 32), (-3, None)])
def test_a_configured_value_is_used_and_bounded(_isolated_home, stored, used):
    from kiro_crew.crew_log.writer_limits import auto_lanes, configured_lanes

    _configure(_isolated_home, stored)

    assert configured_lanes() == (used if used is not None else auto_lanes())


def test_the_configured_value_reaches_the_writer_and_the_executor(_isolated_home, monkeypatch):
    _configure(_isolated_home, 6)
    monkeypatch.setattr(executors, "_crew_log_pool", None)
    emit.reset_caches()
    try:
        assert emit_runtime._writer().limits.lanes == 6
        pool = executors.crew_log_executor()
        assert pool._max_workers == 6
    finally:
        emit.reset_caches()
        executors.crew_log_executor().shutdown(wait=True)
