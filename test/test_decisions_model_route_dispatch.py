"""Pre-send guards for ``model.route`` after its background session is acquired."""

from __future__ import annotations

import asyncio

import pytest
import test_decisions_model_route_lane as lane_helpers
from test_decisions_model_route_lane import (  # noqa: F401 -- fixtures are requested by name
    log_home,
    no_fleet_denial,
)

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.decisions import gate, impl_llm
from kiro_crew.decisions.points import model_route as mr
from kiro_crew.testing.wait import await_until


async def _decision(
    floor,
    sessions: object,
    *,
    config: object,
    live: list[object | None],
    history_chars: int = 0,
) -> object:
    floor.setattr(gate, "_consented_for", lambda *a, **k: False)
    floor.setattr(gate, "_snapshot", lambda: live[0])
    lane_helpers._keystone(floor, enabled=True, history_budget_chars=10_000)

    def _factory(model: str, source: impl_llm.JudgeSource):
        return impl_llm.build_session_runner(sessions, model=model, source=source)

    impl_llm.set_runner_factory(_factory)
    return await gate.decide(
        gate.ROUTE_POINT,
        {"message": "hi"},
        mr.questions(),
        session_key="chat-1",
        config=config,
        backend=ACP_BACKEND_KIRO,
        extra={"history_chars": history_chars},
    )


def test_a_point_denial_during_acquisition_refuses_before_sending(
    _floor_monkeypatch, log_home  # noqa: F811 -- fixtures imported above
) -> None:
    denied = False
    checks: list[tuple[object, ...]] = []

    def _point_denied(*args: object) -> bool:
        checks.append(args)
        return denied

    def _deny_point() -> None:
        nonlocal denied
        denied = True

    _floor_monkeypatch.setattr(gate, "_targets_denied", _point_denied)
    handle, prompts, destroy = lane_helpers._real_handle(ACP_BACKEND_KIRO)
    sessions = lane_helpers._SharedRuntime(ACP_BACKEND_KIRO, handle, on_acquire=_deny_point)
    config = lane_helpers._config(provider="llm")

    assert (
        asyncio.run(_decision(_floor_monkeypatch, sessions, config=config, live=[config])) is None
    )
    assert prompts == []
    assert len(checks) == 2
    assert checks[0] == checks[1]
    assert destroy.await_count == sessions.acquired == 1
    assert lane_helpers._refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)


@pytest.mark.asyncio
async def test_cancelling_decide_during_acquisition_prompts_nothing(
    _floor_monkeypatch,
    no_fleet_denial,  # noqa: F811 -- fixtures imported above
) -> None:
    acquired = asyncio.Event()
    release = asyncio.Event()
    destroyed = asyncio.Event()
    handle, prompts, destroy = lane_helpers._real_handle(ACP_BACKEND_KIRO)

    async def _destroy() -> None:
        destroyed.set()

    destroy.side_effect = _destroy

    class BlockedAcquisition(lane_helpers._SharedRuntime):
        async def get_bg_session(self, start_priority: object = None) -> object:
            self.acquired += 1
            acquired.set()
            await release.wait()
            return self.handle

    sessions = BlockedAcquisition(ACP_BACKEND_KIRO, handle)
    config = lane_helpers._config(provider="llm")
    task = asyncio.create_task(
        _decision(_floor_monkeypatch, sessions, config=config, live=[config])
    )

    await await_until(acquired, what="the routing judge session acquisition")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the cancelled routing decision")
    release.set()
    await await_until(destroyed, what="the abandoned routing judge cleanup")

    assert prompts == []
    assert sessions.acquired == 1


def test_an_absent_live_snapshot_refuses_before_sending(
    _floor_monkeypatch,
    no_fleet_denial,  # noqa: F811 -- fixtures imported above
    log_home,  # noqa: F811 -- fixtures imported above
) -> None:
    config = lane_helpers._config(provider="llm")
    handle, prompts, destroy = lane_helpers._real_handle(ACP_BACKEND_KIRO)
    sessions = lane_helpers._SharedRuntime(ACP_BACKEND_KIRO, handle)

    real_lane_authority = gate._lane_authority

    def _must_not_check_missing_live_config(point, config, *args, **kwargs):
        if config is None:
            raise AssertionError("lane authority read a missing live snapshot")
        return real_lane_authority(point, config, *args, **kwargs)

    _floor_monkeypatch.setattr(gate, "_lane_authority", _must_not_check_missing_live_config)
    assert asyncio.run(_decision(_floor_monkeypatch, sessions, config=config, live=[None])) is None
    assert prompts == []
    assert destroy.await_count == sessions.acquired == 1
    assert lane_helpers._refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)


def test_a_live_judge_switch_during_acquisition_refuses_before_sending(
    _floor_monkeypatch,
    no_fleet_denial,  # noqa: F811 -- fixtures imported above
    log_home,  # noqa: F811 -- fixtures imported above
) -> None:
    config = lane_helpers._config(provider="llm")
    live: list[object | None] = [lane_helpers._config(provider="llm")]

    def _switch_to_jev() -> None:
        live[0] = lane_helpers._config(provider="jev")

    handle, prompts, destroy = lane_helpers._real_handle(ACP_BACKEND_KIRO)
    sessions = lane_helpers._SharedRuntime(ACP_BACKEND_KIRO, handle, on_acquire=_switch_to_jev)

    assert asyncio.run(_decision(_floor_monkeypatch, sessions, config=config, live=live)) is None
    assert prompts == []
    assert destroy.await_count == sessions.acquired == 1
    assert lane_helpers._refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)


def test_a_live_history_ceiling_below_the_request_refuses_before_sending(
    _floor_monkeypatch,
    no_fleet_denial,  # noqa: F811 -- fixtures imported above
    log_home,  # noqa: F811 -- fixtures imported above
) -> None:
    config = lane_helpers._config(provider="llm")
    live_config = lane_helpers._config(provider="llm")
    live: list[object | None] = [live_config]

    def _lower_ceiling() -> None:
        live_config.decisions.history_budget_chars = 1

    handle, prompts, destroy = lane_helpers._real_handle(ACP_BACKEND_KIRO)
    sessions = lane_helpers._SharedRuntime(ACP_BACKEND_KIRO, handle, on_acquire=_lower_ceiling)

    assert (
        asyncio.run(
            _decision(
                _floor_monkeypatch,
                sessions,
                config=config,
                live=live,
                history_chars=2,
            )
        )
        is None
    )
    assert prompts == []
    assert destroy.await_count == sessions.acquired == 1
    assert lane_helpers._refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)


def test_a_live_sampling_share_of_zero_refuses_before_sending(
    _floor_monkeypatch,
    no_fleet_denial,  # noqa: F811 -- fixtures imported above
    log_home,  # noqa: F811 -- fixtures imported above
) -> None:
    config = lane_helpers._config(provider="llm")
    live_config = lane_helpers._config(provider="llm")
    live: list[object | None] = [live_config]

    def _withdraw_sampling() -> None:
        live_config.decisions.bucket = 0

    handle, prompts, destroy = lane_helpers._real_handle(ACP_BACKEND_KIRO)
    sessions = lane_helpers._SharedRuntime(ACP_BACKEND_KIRO, handle, on_acquire=_withdraw_sampling)

    assert asyncio.run(_decision(_floor_monkeypatch, sessions, config=config, live=live)) is None
    assert prompts == []
    assert destroy.await_count == sessions.acquired == 1
    assert lane_helpers._refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)


@pytest.mark.asyncio
async def test_stop_between_session_confirmation_and_prompt_write_refuses(
    _floor_monkeypatch,
    no_fleet_denial,  # noqa: F811 -- fixtures imported above
    monkeypatch,
) -> None:
    confirmed = asyncio.Event()
    release_write = asyncio.Event()
    finished = asyncio.Event()
    prompts: list[str] = []

    async def _run_bg_oneliner(sessions, prompt: str, **kwargs):
        await kwargs["confirm_session"](sessions.handle)
        confirmed.set()
        await release_write.wait()
        try:
            kwargs["prompt_gate"]()
        finally:
            finished.set()
        prompts.append(prompt)
        return lane_helpers._tier_response("complex")

    monkeypatch.setattr("kiro_crew.llm_helpers.run_bg_oneliner", _run_bg_oneliner)
    config = lane_helpers._config(provider="llm")
    handle, _, _ = lane_helpers._real_handle(ACP_BACKEND_KIRO)
    sessions = lane_helpers._SharedRuntime(ACP_BACKEND_KIRO, handle)
    task = asyncio.create_task(
        _decision(_floor_monkeypatch, sessions, config=config, live=[config])
    )

    await await_until(confirmed, what="the routing judge authority confirmation")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the stopped routing decision")
    release_write.set()
    await await_until(finished, what="the abandoned prompt write gate")

    assert prompts == []
