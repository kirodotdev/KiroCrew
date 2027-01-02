"""A scheduled turn whose engine died while its context was built runs on a new engine.

With hundreds of chats busy a minute or more passes between a cron's session claim and
its prompt. An engine killed in between got nothing of the turn, so the run is made
once more instead of being recorded as a failure.

A run is also made once more when its process exits later in the turn. That one is told of a
command the exit cut.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from cron_gateway_integration_helpers import _make_llm_job
from test_cron_agent_arm_parity import _RESULT, _SEQUENCE, _SINGLE, _Arm
from test_cut_commands_fabric import _Engine

from kiro_crew.acp.client import AcpProcessDied
from kiro_crew.agent_sdk.cut_commands_fabric import CUT_ATTEMPT_TEXT


def _run(
    tmp_path: Path,
    agents: list[str],
    deaths: int,
    *,
    dies_after_prompt: bool = False,
    quiet_only: bool = False,
) -> tuple[Any, _Arm, list[Any]]:
    """One run whose first *deaths* context builds each end with a dead engine.

    With *dies_after_prompt* the engine takes the first prompt and then dies; with
    *quiet_only* each is an engine that runs and only sent nothing for ten minutes.
    """
    arm = _Arm(tmp_path, agents, [], _RESULT, 1, None, None)
    left = [deaths]
    prompted: list[Any] = []

    async def build(*_args: Any, **_kwargs: Any) -> tuple[str, None]:
        if left[0]:
            left[0] -= 1
            engine = arm.live[arm.claimed[-1]]
            engine.is_alive.return_value = False
            engine.is_process_alive.return_value = quiet_only
        return "full prompt", None

    answer = arm._stream

    async def stream(client: Any, *args: Any, **kwargs: Any) -> Any:
        prompted.append(client)
        if dies_after_prompt:
            client.is_process_alive.return_value = False
        if client.is_process_alive.return_value is False:
            raise AcpProcessDied("runtime is dead")
        return await answer(client, *args, **kwargs)

    arm.build.side_effect = build
    arm._stream = stream  # type: ignore[method-assign]
    job = _make_llm_job(agent_sequence=list(agents))
    arm.run(job, 1)
    return job, arm, prompted


@pytest.mark.parametrize("agents", [_SINGLE, _SEQUENCE], ids=["single", "sequence"])
@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_turn_runs_once_more_on_a_new_engine(tmp_path: Path, agents: list[str]) -> None:
    job, arm, prompted = _run(tmp_path, agents, deaths=1)

    turns = max(1, len(agents))
    assert (job.last_status, job.consecutive_failures) == ("ok", 0)
    assert len(arm.claimed) == turns + 1
    assert len(prompted) == turns  # the dead engine was sent nothing


@pytest.mark.usefixtures("runtime_fabric_on")
def test_an_engine_that_was_only_quiet_keeps_the_turn(tmp_path: Path) -> None:
    job, arm, prompted = _run(tmp_path, _SINGLE, deaths=1, quiet_only=True)

    assert job.last_status == "ok"
    assert len(arm.claimed) == len(prompted) == 1


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_second_death_in_a_row_ends_the_run_as_a_failure(tmp_path: Path) -> None:
    job, arm, prompted = _run(tmp_path, _SINGLE, deaths=2)

    assert job.last_status == "error"
    assert len(arm.claimed) == 2 and not prompted


@pytest.mark.parametrize("agents", [_SINGLE, _SEQUENCE], ids=["single", "sequence"])
@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_turn_whose_prompt_went_out_is_never_sent_again(
    tmp_path: Path, agents: list[str]
) -> None:
    job, arm, prompted = _run(tmp_path, agents, deaths=0, dies_after_prompt=True)

    assert job.last_status == "error"
    assert len(prompted) == len(arm.claimed) == 1


@pytest.mark.parametrize("open_", [True, False], ids=["under-a-command", "under-no-command"])
@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_run_made_again_is_told_of_a_command_the_death_cut(tmp_path: Path, open_: bool) -> None:
    """Its session is a new one, which shows it nothing of the attempt before."""
    arm = _Arm(tmp_path, _SINGLE, [], _RESULT, 2, None, None)
    answer = arm._stream

    async def stream(client: Any, *args: Any, **kwargs: Any) -> Any:
        if len(arm.claimed) > 1:
            return await answer(client, *args, **kwargs)
        engine = _Engine()
        client._client = engine.session
        if open_:
            engine.call("call-1")
        raise engine.die()

    arm._stream = stream  # type: ignore[method-assign]
    job = _make_llm_job()
    arm.run(job, 2)  # the second run is no attempt at the work of the first
    assert job.last_status == "ok" and len(arm.claimed) == 3
    before = [call.kwargs["request_prefix_context"] or "" for call in arm.build.await_args_list]
    assert [CUT_ATTEMPT_TEXT in one for one in before] == [False, open_, False]
