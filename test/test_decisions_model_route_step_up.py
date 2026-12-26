"""A routed turn that fails before any output retries once on the next tier's model.

The model ids are fakes; test files are outside the tree the model-id gate reads.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_decisions_strip_rides_message import (  # noqa: F401 - the fixture is used by name
    _quiet_sel,
    _runner_state,
    _settle,
    _slot,
    generous_decision_log_append,
)

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT, DecisionsConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions import outcomes
from kiro_crew.decisions.points import model_route as mr
from kiro_crew.decisions.types import Answer
from kiro_crew.providers.base import LLMEvent

pytestmark = pytest.mark.usefixtures("generous_decision_log_append")

ADVERTISED = ["model-a", "model-b", "model-c"]
TIER_MAP = {"simple": "model-a", "medium": "model-b", "complex": "model-c"}


@pytest.fixture(autouse=True)
def clean_state():
    outcomes.reset()
    yield
    outcomes.reset()


@pytest.fixture(autouse=True)
def consented(tmp_path, _floor_monkeypatch):
    path = tmp_path / "decisions_consent.json"
    path.write_text(
        json.dumps({"enabled": True, "endpoint": DECISION_PROVIDER_ENDPOINT_DEFAULT}),
        encoding="utf-8",
    )
    _floor_monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    _floor_monkeypatch.setattr(log_mod, "log_dir", lambda: tmp_path / "decisions")


@pytest.fixture
def switch(monkeypatch):
    def _set(on: bool, tier_map: dict[str, str] | None = None) -> None:
        cfg = DecisionsConfig(model_route=dict(tier_map or TIER_MAP), model_route_step_up=on)
        monkeypatch.setattr(gate_mod, "_snapshot", lambda: SimpleNamespace(decisions=cfg))

    _set(True)
    return _set


@pytest.fixture
def answers(monkeypatch):
    import kiro_crew.decisions.impl_systemone as impl_mod

    state = {"tier": "simple"}

    class _Oracle:
        async def ask(self, _state, questions):
            return {q.id: Answer(id=q.id, value=state["tier"], p=0.91) for q in questions}

    monkeypatch.setattr(impl_mod, "SystemOneProvider", lambda provider: _Oracle())

    def _set(tier: str) -> None:
        state["tier"] = tier

    return _set


def _server_error() -> AcpError:
    err = AcpError("502 Bad Gateway", transient=True)
    err.server_error = True
    return err


def _model_unavailable() -> AcpError:
    err = AcpError("The model is temporarily unavailable", transient=True)
    err.model_unavailable = True
    return err


def _unentitled() -> AcpError:
    err = AcpError("This model is not available to your account", transient=False)
    err.unentitled = True
    return err


def _dropped_connection() -> AcpError:
    err = AcpError("connection reset by peer", transient=True)
    err.connection_failure = True
    return err


async def _run(
    tmp_path,
    slot,
    *,
    fail: BaseException | None,
    after_text: bool = False,
    recovery: bool = False,
    served_on_failure: str = "",
    ignored_switches: tuple[str, ...] = (),
    redirected_switches: dict[str, str] | None = None,
    start_served: str = "model-b",
    failing_restore: bool = False,
    stop_on_switch: str = "",
    raise_after_switch: str = "",
    cancel_after_switch: str = "",
    restore_lands_on: str = "",
):
    state, client = _runner_state(tmp_path)
    client.available_models = MagicMock(return_value=[{"modelId": name} for name in ADVERTISED])
    client.served_model = start_served

    async def _switch(model, *_args, **_kwargs):
        if failing_restore and client.set_model.await_count > 2:
            raise RuntimeError("switch refused")
        if restore_lands_on and client.set_model.await_count > 2:
            client.served_model = restore_lands_on
            raise RuntimeError("switch reply lost")
        if stop_on_switch and model == stop_on_switch:
            slot._stop_state = "stopping"
        if model not in ignored_switches:
            client.served_model = (redirected_switches or {}).get(model, model)
        if raise_after_switch and model == raise_after_switch:
            raise RuntimeError("switch reply lost")
        if cancel_after_switch and model == cancel_after_switch:
            raise asyncio.CancelledError

    client.set_model = AsyncMock(side_effect=_switch)

    async def _stream(*_args, **_kwargs):
        if fail is not None:
            if served_on_failure:
                client.served_model = served_on_failure
                slot.record_served_model(served_on_failure)
            if after_text:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="half an answer")
            raise fail
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="an answer")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client.stream = MagicMock(side_effect=lambda *a, **k: _stream())
    with _quiet_sel():
        await chat_runner._run_chat(
            state,
            slot,
            "please rename this variable",
            _directive_user_origin=True,
            _synthetic_recovery_turn=recovery,
        )
    await _settle(slot)
    return client


def _routed_slot(key: str = "chat-step-up-1"):
    slot = _slot(key)
    slot.jev_route = True
    return slot


def _switched_to(client) -> list[str]:
    return [call.args[0] for call in client.set_model.await_args_list]


def _stepped_rows(tmp_path) -> list[dict]:
    rows = []
    for path in sorted((tmp_path / "decisions").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return [row for row in rows if "model_chosen" in row and row.get("stepped_from")]


class TestNextTierStep:
    def test_the_next_pinned_tier_answers(self):
        assert mr.next_tier_step("simple", "model-a", TIER_MAP, ADVERTISED) == (
            "medium",
            "model-b",
        )

    def test_a_tier_on_the_failed_model_or_unpinned_is_skipped(self):
        same = {"simple": "model-a", "medium": "model-a", "complex": "model-c"}
        assert mr.next_tier_step("simple", "model-a", same, ADVERTISED) == ("complex", "model-c")
        unpinned = {"simple": "model-a", "medium": "", "complex": "model-c"}
        assert mr.next_tier_step("simple", "model-a", unpinned, ADVERTISED) == (
            "complex",
            "model-c",
        )

    def test_complex_is_the_last_step(self):
        assert mr.next_tier_step("complex", "model-c", TIER_MAP, ADVERTISED) is None
        assert mr.next_tier_step("", "model-a", TIER_MAP, ADVERTISED) is None

    def test_the_switch_is_off_by_default_and_takes_only_a_real_bool(self):
        assert DecisionsConfig().model_route_step_up is False
        assert (
            DecisionsConfig.from_raw({"model_route_step_up": "true"}).model_route_step_up is False
        )
        assert DecisionsConfig.from_raw({"model_route_step_up": True}).model_route_step_up is True

    def test_the_row_names_the_starting_tier_and_the_failure(self):
        row = mr.build_outcome(
            {"tier": "medium", "stepped_from": "simple", "step_failure": "http_5xx"}
        )
        assert row["stepped_from"] == "simple" and row["step_failure"] == "http_5xx"
        assert "stepped_from" not in mr.build_outcome({"tier": "medium"})


class TestFailureNames:
    def test_only_the_four_failures_step_up(self):
        from kiro_crew.dashboard.chat_turn.decisions_hooks import _route_step_up_failure

        assert _route_step_up_failure(SimpleNamespace(unentitled=True)) == mr.FAILURE_UNENTITLED
        assert _route_step_up_failure(SimpleNamespace(model_unavailable=True)) == (
            "model_unavailable"
        )
        assert (
            _route_step_up_failure(SimpleNamespace(transient=True, connection_failure=True))
            == "connection"
        )
        assert (
            _route_step_up_failure(SimpleNamespace(transient=True, server_error=True)) == "http_5xx"
        )
        assert (
            _route_step_up_failure(
                SimpleNamespace(transient=True, server_error=True, model_unavailable=True)
            )
            == "model_unavailable"
        )
        assert _route_step_up_failure(SimpleNamespace(transient=True, throttle=True)) == ""
        assert _route_step_up_failure(SimpleNamespace(usage_limit=True)) == ""
        assert _route_step_up_failure(SimpleNamespace(malformed_request=True)) == ""
        assert _route_step_up_failure(SimpleNamespace(context_overflow=True)) == ""
        assert _route_step_up_failure(SimpleNamespace()) == ""
        assert (
            _route_step_up_failure(
                SimpleNamespace(transient=True, throttle=True, user_rate_limit=True)
            )
            == ""
        )


class TestTheRunnerStepsUp:
    @pytest.mark.asyncio
    async def test_a_failed_simple_turn_retries_on_the_medium_model(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-a", "model-b"]
        stepped = _stepped_rows(tmp_path)
        assert len(stepped) == 1
        assert stepped[0]["tier"] == "medium"
        assert stepped[0]["stepped_from"] == "simple"
        assert stepped[0]["step_failure"] == mr.FAILURE_UNENTITLED
        assert stepped[0]["model_used"] == "model-b"
        assert "_step_failed_model" not in stepped[0]
        assert queued == [chat_runner.SYNTHETIC_RECOVERY_KIND]

    @pytest.mark.asyncio
    async def test_with_the_switch_off_the_turn_ends_as_before(self, tmp_path, switch, answers):
        switch(False)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_with_the_switch_off_a_spent_connection_ladder_does_not_step(
        self, tmp_path, switch, answers
    ):
        switch(False)
        slot = _routed_slot()
        answers("simple")
        slot._transient_5xx_retries = chat_runner.TRANSIENT_RETRIES
        slot._transient_ladder_started = -1.0
        client = await _run(tmp_path, slot, fail=_dropped_connection())
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("synthetic", "depth", "classified"),
        [(True, 0, False), (False, 1, False), (False, 0, True)],
        ids=["continuation", "nested", "control"],
    )
    async def test_a_continuation_or_a_nested_turn_never_steps(
        self, switch, monkeypatch, synthetic, depth, classified
    ):
        seen: list[BaseException] = []
        monkeypatch.setattr(
            chat_runner, "_route_step_up_failure", lambda exc: seen.append(exc) or ""
        )
        monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda _slot: False)
        monkeypatch.setattr(chat_runner, "_stop_pressed", lambda _turn: False)
        client = MagicMock()
        client.set_model = AsyncMock()
        turn = SimpleNamespace(
            slot=SimpleNamespace(_route_answer={"tier": "simple", "model_used": "model-a"}),
            client=client,
            _turn_emitted=False,
            _is_synthetic=synthetic,
            _prompt_depth=depth,
        )
        assert await chat_runner._route_step_up_switch(turn, _unentitled()) is None
        assert bool(seen) is classified
        client.set_model.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_complex_turn_has_nowhere_to_go(self, tmp_path, switch, answers):
        slot = _routed_slot()
        answers("complex")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-c"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_turn_that_emitted_output_is_never_replayed(self, tmp_path, switch, answers):
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled(), after_text=True)
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_the_step_belongs_to_the_turn_that_failed(
        self, tmp_path, switch, answers, monkeypatch
    ):
        slot = _routed_slot()
        answers("simple")
        await _run(tmp_path, slot, fail=_unentitled())
        assert len(_stepped_rows(tmp_path)) == 1
        slot._queue.clear()
        slot.jev_route = False
        monkeypatch.setattr(chat_runner, "_jev_preview_on", lambda _key: False)
        await _run(tmp_path, slot, fail=_unentitled())
        assert len(_stepped_rows(tmp_path)) == 1, "an unrouted turn never steps"

    @pytest.mark.asyncio
    async def test_a_dropped_connection_steps_once_its_retries_are_spent(
        self, tmp_path, switch, answers, monkeypatch
    ):
        slot = _routed_slot()
        answers("simple")
        slot._transient_5xx_retries = chat_runner.TRANSIENT_RETRIES
        slot._transient_ladder_started = -1.0
        observed: list[tuple[int, float]] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            observed.append((slot._transient_5xx_retries, slot._transient_ladder_started))
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        client = await _run(tmp_path, slot, fail=_dropped_connection())
        assert observed == [(chat_runner.TRANSIENT_RETRIES, 0.0)]
        assert _switched_to(client) == ["model-a", "model-b"]
        stepped = _stepped_rows(tmp_path)
        assert [row["step_failure"] for row in stepped] == ["connection"]

    @pytest.mark.asyncio
    async def test_a_replay_that_fails_again_steps_to_complex_and_stops(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        await _run(tmp_path, slot, fail=_unentitled())
        slot._queue.clear()
        second = await _run(
            tmp_path, slot, fail=_unentitled(), recovery=True, start_served="model-b"
        )
        assert _switched_to(second) == ["model-c"]
        slot._queue.clear()
        third = await _run(
            tmp_path, slot, fail=_unentitled(), recovery=True, start_served="model-c"
        )
        assert _switched_to(third) == []
        stepped = _stepped_rows(tmp_path)
        assert [(row["tier"], row["stepped_from"]) for row in stepped] == [
            ("medium", "simple"),
            ("complex", "simple"),
        ]

    @pytest.mark.asyncio
    async def test_a_turn_no_longer_on_its_routed_model_does_not_step(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled(), served_on_failure="model-x")
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_step_that_does_not_take_writes_no_row_and_queues_nothing(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled(), ignored_switches=("model-b",))
        assert _switched_to(client) == ["model-a", "model-b"]
        assert _stepped_rows(tmp_path) == []
        assert queued == []

    @pytest.mark.asyncio
    async def test_a_step_that_lands_on_another_model_is_no_step(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        slot = _routed_slot()
        answers("simple")
        client = await _run(
            tmp_path, slot, fail=_unentitled(), redirected_switches={"model-b": "model-x"}
        )
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert _stepped_rows(tmp_path) == []
        assert queued == []
        assert slot._route_answer["model_used"] == "model-a"

    @pytest.mark.asyncio
    async def test_an_unpinned_tier_on_its_baseline_steps_from_the_model_it_ran_on(
        self, tmp_path, switch, answers
    ):
        switch(True, {"simple": "", "medium": "model-b", "complex": "model-c"})
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-c"]
        stepped = _stepped_rows(tmp_path)
        assert [(row["tier"], row["stepped_from"]) for row in stepped] == [("complex", "simple")]

    @pytest.mark.asyncio
    async def test_a_step_that_lands_on_no_model_switches_back(self, tmp_path, switch, answers):
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled(), redirected_switches={"model-b": ""})
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert client.served_model == "model-a"
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_failed_switch_back_ends_the_turn_without_a_step(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        slot = _routed_slot()
        answers("simple")
        client = await _run(
            tmp_path,
            slot,
            fail=_unentitled(),
            redirected_switches={"model-b": "model-x"},
            failing_restore=True,
        )
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert _stepped_rows(tmp_path) == []
        assert queued == []

    @pytest.mark.asyncio
    async def test_a_row_that_cannot_be_written_still_replays_the_turn(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real_queue = chat_runner._queue_recovery
        real_record = mr.record_outcome

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real_queue(turn, index, content, **kwargs)

        def _record(session_key, routed):
            if routed.get("stepped_from"):
                raise OSError("disk full")
            return real_record(session_key, routed)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        monkeypatch.setattr(mr, "record_outcome", _record)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-a", "model-b"]
        assert queued == [chat_runner.SYNTHETIC_RECOVERY_KIND]
        assert slot._route_answer["tier"] == "medium"

    @pytest.mark.asyncio
    async def test_a_stop_during_the_step_writes_no_row_and_queues_nothing(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled(), stop_on_switch="model-b")
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert client.served_model == "model-a"
        assert _stepped_rows(tmp_path) == []
        assert queued == []

    @pytest.mark.asyncio
    async def test_a_stop_after_the_step_lands_switches_back(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real_queue = chat_runner._queue_recovery
        real_discard = chat_runner._discard_unanswered_attempt

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real_queue(turn, index, content, **kwargs)

        async def _discard_then_stop(turn):
            await real_discard(turn)
            turn.slot._stop_state = "stopping"

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        monkeypatch.setattr(chat_runner, "_discard_unanswered_attempt", _discard_then_stop)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert client.served_model == "model-a"
        assert _stepped_rows(tmp_path) == []
        assert queued == []
        assert slot._transient_5xx_retries == 0

    @pytest.mark.asyncio
    async def test_a_dropped_connection_retries_the_same_model_first(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_dropped_connection())
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_switch_that_moves_the_session_and_then_raises_switches_back(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled(), raise_after_switch="model-b")
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert client.served_model == "model-a"
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_pick_before_the_row_leaves_no_step_row(
        self, tmp_path, switch, answers, monkeypatch
    ):
        queued: list[str] = []
        real_queue = chat_runner._queue_recovery
        real_discard = chat_runner._discard_unanswered_attempt

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real_queue(turn, index, content, **kwargs)

        async def _discard_then_pick(turn):
            await real_discard(turn)
            turn.client.served_model = "model-x"
            turn.slot.record_served_model("model-x")

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        monkeypatch.setattr(chat_runner, "_discard_unanswered_attempt", _discard_then_pick)
        slot = _routed_slot()
        answers("simple")
        await _run(tmp_path, slot, fail=_unentitled())
        assert queued == [chat_runner.SYNTHETIC_RECOVERY_KIND]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_target_with_a_smaller_window_is_no_step(
        self, tmp_path, switch, answers, monkeypatch
    ):
        windows = {"model-a": 200_000, "model-b": 100_000, "model-c": 400_000}
        monkeypatch.setattr(mr, "known_window", lambda model_id: windows.get(model_id))
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=_unentitled())
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_throttle_past_its_retries_does_not_step(self, tmp_path, switch, answers):
        slot = _routed_slot()
        answers("simple")
        slot._transient_5xx_retries = chat_runner.TRANSIENT_RETRIES
        err = AcpError("rate limit exceeded", transient=True)
        err.throttle = True
        client = await _run(tmp_path, slot, fail=err)
        assert "model-b" not in _switched_to(client)
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_cancel_after_the_switch_lands_leaves_the_served_model_synced(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        with pytest.raises(asyncio.CancelledError):
            await _run(tmp_path, slot, fail=_unentitled(), cancel_after_switch="model-b")
        assert slot.served_model == "model-b"
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_stop_during_the_switch_ends_the_turn_without_the_fallback(
        self, tmp_path, switch, answers, monkeypatch
    ):
        walked: list[str] = []

        async def _no_fallback(*_args, **_kwargs):
            walked.append("fallback")
            return None

        monkeypatch.setattr(chat_runner, "_fallback_swap_for_turn", _no_fallback)
        slot = _routed_slot()
        answers("simple")
        slot._transient_5xx_retries = chat_runner.TRANSIENT_RETRIES
        slot._transient_ladder_started = -1.0
        client = await _run(tmp_path, slot, fail=_dropped_connection(), stop_on_switch="model-b")
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert walked == []
        assert _stepped_rows(tmp_path) == []
        assert slot._transient_5xx_retries == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failure", "name"),
        [(_server_error, "http_5xx"), (_model_unavailable, "model_unavailable")],
    )
    async def test_a_provider_failure_steps_once_its_retries_are_spent(
        self, tmp_path, switch, answers, monkeypatch, failure, name
    ):
        queued: list[str] = []
        real = chat_runner._queue_recovery

        def _spy(turn, index, content, **kwargs):
            queued.append(kwargs["kind"])
            return real(turn, index, content, **kwargs)

        monkeypatch.setattr(chat_runner, "_queue_recovery", _spy)
        slot = _routed_slot()
        answers("simple")
        slot._transient_5xx_retries = chat_runner.TRANSIENT_RETRIES
        client = await _run(tmp_path, slot, fail=failure())
        assert _switched_to(client) == ["model-a", "model-b"]
        assert queued == [chat_runner.SYNTHETIC_RECOVERY_KIND]
        stepped = _stepped_rows(tmp_path)
        assert [(row["tier"], row["stepped_from"], row["step_failure"]) for row in stepped] == [
            ("medium", "simple", name)
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failure", [_server_error, _model_unavailable])
    async def test_a_provider_failure_retries_the_same_model_first(
        self, tmp_path, switch, answers, monkeypatch, failure
    ):
        retried: list[int] = []
        real = chat_runner._on_acp_transient_retry

        async def _spy(turn, exc):
            await real(turn, exc)
            retried.append(turn.slot._transient_5xx_retries)

        monkeypatch.setattr(chat_runner, "_on_acp_transient_retry", _spy)
        slot = _routed_slot()
        answers("simple")
        client = await _run(tmp_path, slot, fail=failure())
        assert retried == [1]
        assert _switched_to(client) == ["model-a"]
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_switch_back_that_moves_and_raises_leaves_the_served_model_synced(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        client = await _run(
            tmp_path,
            slot,
            fail=_unentitled(),
            redirected_switches={"model-b": "model-x"},
            restore_lands_on="model-y",
        )
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert client.served_model == "model-y"
        assert slot.served_model == "model-y"
        assert _stepped_rows(tmp_path) == []

    @pytest.mark.asyncio
    async def test_a_stop_whose_switch_back_moves_and_raises_leaves_the_served_model_synced(
        self, tmp_path, switch, answers
    ):
        slot = _routed_slot()
        answers("simple")
        client = await _run(
            tmp_path, slot, fail=_unentitled(), stop_on_switch="model-b", restore_lands_on="model-y"
        )
        assert _switched_to(client) == ["model-a", "model-b", "model-a"]
        assert client.served_model == "model-y"
        assert slot.served_model == "model-y"
        assert _stepped_rows(tmp_path) == []
