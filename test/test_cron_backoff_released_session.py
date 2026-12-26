"""A cron re-run after a backoff takes back the session its earlier attempt released.

A turn that hits a transient backend error after its claim, before its prompt went
out, releases its session without a reset and runs again on it after a backoff:
``_cron_run_single`` re-enters the cron callback on the run's own key, and a
sequence step re-runs inside ``_cron_run_sequence``. Both arms record the release
(``_cron_note_released_session``), and the record decides each exit of the re-run:

- The re-run claims the released session. When the released claim was a new
  session, the re-run's prompt is the session's first, with the session-start
  context, though its claim reads the session as started. A session that was
  already started stays a later turn.
- The run's deadline lands in the backoff, or the re-run's own claim fails. No
  re-run takes the session, so the run resets it and retires its key
  (``_cron_end_run_session``), unless the key's sub-agents are still pending.

Each case runs the real cron callback through ``test_cron_agent_arm_parity``'s
harness, for one agent and for a sequence of two.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from cron_gateway_integration_helpers import _make_llm_job
from test_cron_agent_arm_parity import (
    _JOB_ID,
    _SEQUENCE,
    _SINGLE,
    _Arm,
    _DeadlineWhen,
    _transient,
)

from kiro_crew.cron import CronJob
from kiro_crew.cron_service.service import run_execution

_ARMS = pytest.mark.parametrize("agents", [_SINGLE, _SEQUENCE], ids=["single", "sequence"])


def _job(agents: list[str], *, persistent: bool = False) -> CronJob:
    return _make_llm_job(id=_JOB_ID, agent_sequence=agents, persistent_session=persistent)


def _last_step_key(agents: list[str]) -> str:
    """The key a persistent job's last agent runs on."""
    return f"cron:{_JOB_ID}" + (f":{agents[-1]}" if agents else "")


def _run_once(arm: _Arm, job: CronJob) -> dict[str, Any]:
    """Run *job* once and return the keys it still has registered."""

    async def go() -> dict[str, Any]:
        async with arm.scheduler() as service:
            await service._execute_with_timeout(job)
            return dict(service._active_session_keys.get(job.id) or {})

    return asyncio.run(go())


def _fail_the_last_build_once(arm: _Arm, agents: list[str]) -> list[tuple[bool, str]]:
    """The last agent's first context build raises a transient error, after its claim.

    Returns the (is_new, key) of every context build, filled in as the run goes.
    """
    builds: list[tuple[bool, str]] = []

    async def _build(_build_message: Any, _prompt: str, is_new: bool, key: str, **_kw: Any) -> Any:
        builds.append((is_new, key))
        if len(builds) == max(1, len(agents)):
            raise _transient()
        return ("full prompt", None)

    arm.build.side_effect = _build
    return builds


@_ARMS
@pytest.mark.parametrize("persistent", [False, True], ids=["stateless", "persistent"])
def test_a_re_run_on_a_released_session_sends_its_first_turn(
    tmp_path: Path, agents: list[str], persistent: bool
) -> None:
    arm = _Arm(tmp_path, agents, [], "done", 1, None, None)
    builds = _fail_the_last_build_once(arm, agents)
    job = _job(agents, persistent=persistent)

    left = _run_once(arm, job)

    assert job.last_status == "ok"
    assert (left, arm.live) == ({}, {})
    # The last agent ran twice on its one key, and both prompts were a new session's.
    assert builds[-1][1] == builds[-2][1]
    assert [is_new for is_new, _ in builds] == [True] * len(builds)


@_ARMS
def test_a_re_run_on_a_started_session_stays_a_later_turn(
    tmp_path: Path, agents: list[str]
) -> None:
    arm = _Arm(tmp_path, agents, [], "done", 1, None, None)
    builds = _fail_the_last_build_once(arm, agents)
    key = _last_step_key(agents)
    arm.started.add(key)
    job = _job(agents, persistent=True)

    _run_once(arm, job)

    assert job.last_status == "ok"
    assert [is_new for is_new, built_on in builds if built_on == key] == [False, False]


@_ARMS
def test_a_deadline_in_the_backoff_ends_the_released_session(
    tmp_path: Path, agents: list[str]
) -> None:
    arm = _Arm(tmp_path, agents, [], "done", 1, None, None)
    builds = _fail_the_last_build_once(arm, agents)
    # Only the deadline ends this backoff.
    arm.backoff_secs = 3600.0
    job = _job(agents)

    with patch.object(run_execution, "_wait_awake", _DeadlineWhen(arm.backoff_began).wait_for):
        left = _run_once(arm, job)

    assert len(builds) == max(1, len(agents))
    assert job.last_status == "error"
    assert job.last_error.startswith("Timed out after")
    assert (left, arm.live) == ({}, {})


@_ARMS
def test_a_re_run_whose_claim_fails_ends_the_released_session(
    tmp_path: Path, agents: list[str]
) -> None:
    claims: list[Any] = [None] * max(1, len(agents)) + [RuntimeError("spawn failed")]
    arm = _Arm(tmp_path, agents, claims, "done", 1, None, None)
    _fail_the_last_build_once(arm, agents)
    job = _job(agents)

    left = _run_once(arm, job)

    assert job.last_status == "error"
    assert "spawn failed" in (job.last_error or "")
    assert (left, arm.live) == ({}, {})


@_ARMS
def test_a_released_session_whose_sub_agents_are_pending_keeps_its_key(
    tmp_path: Path, agents: list[str]
) -> None:
    """An earlier run's sub-agent still reports into the persistent key, so nothing ends it."""
    claims: list[Any] = [None] * max(1, len(agents)) + [RuntimeError("spawn failed")]
    arm = _Arm(tmp_path, agents, claims, "done", 1, None, None)
    _fail_the_last_build_once(arm, agents)
    key = _last_step_key(agents)
    arm.pending.add(key)

    left = _run_once(arm, _job(agents, persistent=True))

    assert list(left) == [key]
    assert list(arm.live) == [key]
