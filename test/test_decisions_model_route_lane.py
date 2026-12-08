"""``model.route`` on the LLM lane: who answers the tier question, and on whose authority.

Pins the second two-lane point end to end: the lane resolver against the provider
knob and the consent; the authority matrix (provider x consent x keystone switch x
fleet ceiling x request scopes); the asking session's backend held against the
session the call acquires; every row carrying the lane that answered; the arm the
chat turn asks; the row the card draws; and the wake judge left as it was.

The consent is PATCHED rather than staged on disk, as ``test_decisions_judge_llm``
does it, so each case states its own authority.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.config.sections import (
    DECISION_PROVIDER_ENDPOINT_DEFAULT,
    DecisionProviderConfig,
    DecisionsConfig,
    ModelRouteJudgeConfig,
    NudgeWakeConfig,
)
from kiro_crew.decisions import consent, gate, impl_llm
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions.local_models import ENDPOINT_NONE
from kiro_crew.decisions.points import model_route as mr
from kiro_crew.decisions.types import Answer, Choice
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

#: A tier map for the tests. Nothing ships one, so every case expecting a turn to
#: move supplies this.
TIER_MAP = {"simple": "model-a", "medium": "model-b", "complex": "model-c"}


def _config(
    *,
    provider: str = "auto",
    judge_provider: str = "auto",
    bucket: int = 100,
    endpoint: str | None = None,
    model: str = "",
) -> SimpleNamespace:
    """A config shaped like the live snapshot, carrying only what the gate reads."""
    provider_config = (
        DecisionProviderConfig(model=model)
        if endpoint is None
        else DecisionProviderConfig(endpoint=endpoint, model=model)
    )
    return SimpleNamespace(
        decisions=DecisionsConfig(
            bucket=bucket,
            model_route=dict(TIER_MAP),
            model_route_judge=ModelRouteJudgeConfig(provider=provider),
            nudge_wake=NudgeWakeConfig(provider=judge_provider),
            provider=provider_config,
        )
    )


@pytest.fixture(autouse=True)
def _no_leaked_registration():
    """Both runner seams empty before and after, so a case states its own runner."""
    impl_llm.set_runner(None)
    impl_llm.set_runner_factory(None)
    yield
    impl_llm.set_runner(None)
    impl_llm.set_runner_factory(None)


@pytest.fixture
def no_fleet_denial(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(gate, "_capability_denied", lambda *_a, **_k: False)


def _keystone(monkeypatch: pytest.MonkeyPatch, *, enabled: bool, **scopes: bool) -> None:
    """Pin the keystone file's contents; ``_consented_for`` is patched on its own."""
    state = {"enabled": enabled, **scopes}
    monkeypatch.setattr(gate._consent, "load_state", lambda: dict(state))


@pytest.fixture
def log_home(tmp_path, monkeypatch):
    """Isolate disk writes and expose the rows actually built, in order."""
    monkeypatch.setattr(log_mod, "log_dir", lambda: tmp_path / "decisions")
    built: list[dict] = []
    real = log_mod.build_row

    def _record(**kwargs):
        row = real(**kwargs)
        built.append(row)
        return row

    monkeypatch.setattr(log_mod, "build_row", _record)
    return lambda: list(built)


def _tier_response(tier: str, p: float = 0.9) -> str:
    """One well-formed LLM-lane response to the tier question."""
    return json.dumps({mr.QUESTION_ID: {"choice": tier, "probabilities": {tier: p}}})


def _install_llm(text: str) -> list[str]:
    """Register a fixture runner answering *text*; returns the prompts it saw."""
    prompts: list[str] = []

    async def _run(prompt: str) -> str:
        prompts.append(prompt)
        return text

    impl_llm.set_runner(_run)
    return prompts


def _route(**kwargs):
    # The default asking backend is kiro-cli's (``""``), the shipped install.
    kwargs.setdefault("backend", ACP_BACKEND_KIRO)
    return asyncio.run(mr.routed_model("please redesign the scheduler", **kwargs))


class TestTheLaneTable:
    def test_both_two_lane_points_are_registered_and_no_other(self) -> None:
        assert set(gate.LANE_POINTS) == {gate.JUDGE_POINT, gate.ROUTE_POINT}
        assert gate.ROUTE_POINT == mr.POINT
        assert gate.LANE_POINTS[gate.ROUTE_POINT].sel_source == "model_route_judge"
        assert gate.LANE_POINTS[gate.JUDGE_POINT].sel_source == "wake_judge"

    def test_a_one_lane_point_resolves_to_the_endpoint_whatever_the_knob(self) -> None:
        for point in gate.DECISION_POINT_NAMES:
            if point in gate.LANE_POINTS:
                continue
            for consented in (True, False):
                lane = gate.point_lane(point, _config(provider="llm"), endpoint_consented=consented)
                assert lane == gate.LANE_ENDPOINT

    def test_the_route_point_reads_its_own_section_not_the_judges(self) -> None:
        cfg = _config(provider="llm", judge_provider="jev")
        assert gate.point_lane(gate.ROUTE_POINT, cfg, endpoint_consented=True) == gate.LANE_LLM
        assert gate.point_lane(gate.JUDGE_POINT, cfg, endpoint_consented=True) == gate.LANE_JEV
        cfg = _config(provider="jev", judge_provider="llm")
        assert gate.point_lane(gate.ROUTE_POINT, cfg, endpoint_consented=False) == gate.LANE_JEV
        assert gate.point_lane(gate.JUDGE_POINT, cfg, endpoint_consented=False) == gate.LANE_LLM


class TestLaneSelection:
    """``auto`` never falls to the small model on this point, consented or not."""

    @pytest.mark.parametrize(
        "provider,consented,expected",
        [
            ("auto", True, gate.LANE_JEV),
            ("auto", False, gate.LANE_JEV),
            ("jev", True, gate.LANE_JEV),
            ("jev", False, gate.LANE_JEV),
            ("llm", True, gate.LANE_LLM),
            ("llm", False, gate.LANE_LLM),
        ],
    )
    def test_only_a_pinned_llm_reaches_the_small_model(
        self, provider: str, consented: bool, expected: str
    ) -> None:
        cfg = _config(provider=provider)
        assert gate.point_lane(gate.ROUTE_POINT, cfg, endpoint_consented=consented) == expected

    def test_a_config_without_the_section_reads_as_auto(self) -> None:
        assert gate.point_lane(gate.ROUTE_POINT, object(), endpoint_consented=False) == (
            gate.LANE_JEV
        )

    def test_the_judge_still_falls_to_the_small_model_under_auto(self) -> None:
        assert gate.LANE_POINTS[gate.ROUTE_POINT].llm_owner_gated is True
        assert gate.LANE_POINTS[gate.JUDGE_POINT].llm_owner_gated is False
        cfg = _config(judge_provider="auto")
        assert gate.point_lane(gate.JUDGE_POINT, cfg, endpoint_consented=False) == gate.LANE_LLM


class TestAuthority:
    """The keystone binds both lanes: as consent for the endpoint, as the owner's
    switch for the small model, which the agent-writable pin cannot replace."""

    def _authority(self, provider: str, *, consented: bool, scopes=()) -> tuple[str, bool]:
        return gate._lane_authority(
            gate.ROUTE_POINT,
            _config(provider=provider),
            "s",
            endpoint_consented=consented,
            scopes=scopes,
        )

    def test_auto_consented_is_the_endpoint_authorized(self, no_fleet_denial, monkeypatch):
        _keystone(monkeypatch, enabled=True)
        assert self._authority("auto", consented=True) == (gate.LANE_JEV, True)

    def test_auto_unconsented_is_the_endpoint_refused(self, no_fleet_denial, monkeypatch):
        _keystone(monkeypatch, enabled=True)
        assert self._authority("auto", consented=False) == (gate.LANE_JEV, False)

    def test_llm_with_the_keystone_on_is_authorized_without_consent(
        self, no_fleet_denial, monkeypatch
    ):
        _keystone(monkeypatch, enabled=True)
        assert self._authority("llm", consented=False) == (gate.LANE_LLM, True)
        assert self._authority("llm", consented=True) == (gate.LANE_LLM, True)

    def test_llm_with_no_model_selected_is_refused(self, no_fleet_denial, monkeypatch):
        _keystone(monkeypatch, enabled=True)
        assert gate._lane_authority(
            gate.ROUTE_POINT,
            _config(provider="llm", endpoint=ENDPOINT_NONE),
            "s",
            endpoint_consented=False,
        ) == (gate.LANE_LLM, False)

    def test_llm_with_the_keystone_off_is_refused(self, no_fleet_denial, monkeypatch):
        """A pin an agent could have written is no act; the keystone switch is the owner's."""
        _keystone(monkeypatch, enabled=False)
        assert self._authority("llm", consented=False) == (gate.LANE_LLM, False)

    def test_the_switch_must_be_a_literal_true(self, no_fleet_denial, monkeypatch):
        monkeypatch.setattr(gate._consent, "load_state", lambda: {"enabled": "true"})
        assert self._authority("llm", consented=False) == (gate.LANE_LLM, False)

    def test_llm_under_the_fleet_ceiling_is_refused(self, monkeypatch):
        _keystone(monkeypatch, enabled=True)
        monkeypatch.setattr(gate, "_capability_denied", lambda *_a, **_k: True)
        assert self._authority("llm", consented=False) == (gate.LANE_LLM, False)

    def test_a_request_scope_binds_the_small_model_too(self, no_fleet_denial, monkeypatch):
        _keystone(monkeypatch, enabled=True, tool_args=False)
        assert self._authority("llm", consented=False, scopes=mr.SPAWN_SCOPES) == (
            gate.LANE_LLM,
            False,
        )
        _keystone(monkeypatch, enabled=True, tool_args=True)
        assert self._authority("llm", consented=False, scopes=mr.SPAWN_SCOPES) == (
            gate.LANE_LLM,
            True,
        )

    def test_a_pinned_endpoint_unconsented_is_refused_not_substituted(
        self, no_fleet_denial, monkeypatch
    ):
        _keystone(monkeypatch, enabled=True)
        assert self._authority("jev", consented=False) == (gate.LANE_JEV, False)

    def test_the_endpoint_side_reads_no_scope(self, no_fleet_denial, monkeypatch):
        """``model.route`` has no scope of its own: the endpoint consent is the arming."""

        def _boom():
            raise AssertionError("model.route must not read the keystone for a scope")

        monkeypatch.setattr(gate._consent, "load_state", _boom)
        assert self._authority("jev", consented=True) == (gate.LANE_JEV, True)

    def test_is_enabled_agrees_with_the_authority(self, no_fleet_denial, monkeypatch):
        """The chat turn's implicit arm reads this, so it must give ``decide``'s answer."""
        monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        _keystone(monkeypatch, enabled=True)
        assert gate.is_enabled(gate.ROUTE_POINT, config=_config(provider="llm")) is True
        assert gate.is_enabled(gate.ROUTE_POINT, config=_config(provider="jev")) is False
        assert gate.is_enabled(gate.ROUTE_POINT, config=_config(provider="auto")) is False
        assert gate.is_enabled(gate.ROUTE_POINT, config=_config(provider="llm", bucket=0)) is False
        _keystone(monkeypatch, enabled=False)
        assert gate.is_enabled(gate.ROUTE_POINT, config=_config(provider="llm")) is False


class TestTheArm:
    """The chat turn's implicit arm asks ``is_enabled``; the default install routes nothing."""

    def test_the_default_install_routes_nothing(self, no_fleet_denial, monkeypatch):
        monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        _keystone(monkeypatch, enabled=False)
        monkeypatch.setattr(gate, "_snapshot", lambda: _config(provider="auto"))
        from kiro_crew.dashboard.chat_turn import decisions_hooks as hooks

        assert hooks._jev_preview_on("chat-x") is False

    def test_a_pinned_small_model_needs_the_keystone_switch(self, no_fleet_denial, monkeypatch):
        from kiro_crew.dashboard.chat_turn import decisions_hooks as hooks

        monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        monkeypatch.setattr(gate, "_snapshot", lambda: _config(provider="llm"))
        _keystone(monkeypatch, enabled=False)
        assert hooks._jev_preview_on("chat-x") is False
        _keystone(monkeypatch, enabled=True)
        assert hooks._jev_preview_on("chat-x") is True

    def test_a_refused_implicit_arm_reads_nothing_further(self, monkeypatch):
        from kiro_crew.dashboard.chat_turn import decisions_hooks as hooks

        monkeypatch.setattr(hooks, "_jev_preview_on", lambda key: False)

        def _no_baseline(*a, **k):
            raise AssertionError("a refused arm must not read the baseline or route")

        monkeypatch.setattr(hooks, "_jev_route_baseline", _no_baseline)
        asyncio.run(
            hooks._route_model_for_turn(
                SimpleNamespace(),
                SimpleNamespace(jev_route=False),
                object(),
                "hi",
                "chat-x",
                prompt="hi",
                start_priority=StartPriority.BACKGROUND,
            )
        )


class TestLaneModel:
    def test_the_route_point_inherits_while_the_wake_judge_keeps_its_pin(self) -> None:
        cfg = _config()
        cfg.decisions.nudge_wake.llm_model = "judge-1"
        assert (
            gate.lane_model(cfg, lane=gate.LANE_LLM, point=gate.ROUTE_POINT)
            == impl_llm.JUDGE_MODEL_DEFAULT
        )
        assert gate.lane_model(cfg, lane=gate.LANE_LLM, point=gate.JUDGE_POINT) == "judge-1"
        assert gate.lane_model(cfg, lane=gate.LANE_LLM) == "judge-1"

    def test_the_inherited_model_reaches_the_route_judge(self, no_fleet_denial, monkeypatch):
        asked: list[tuple[str, impl_llm.JudgeSource]] = []

        def factory(model: str, source: impl_llm.JudgeSource):
            asked.append((model, source))

            async def _run(prompt: str) -> str:
                return _tier_response("complex")

            return _run

        impl_llm.set_runner_factory(factory)
        monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        _keystone(monkeypatch, enabled=True)
        monkeypatch.setattr(gate._log, "append", lambda row, **_k: True)
        answers = asyncio.run(
            gate.decide(
                gate.ROUTE_POINT,
                {"message": "hi"},
                mr.questions(),
                config=_config(provider="llm"),
                backend=ACP_BACKEND_KIRO,
            )
        )
        assert answers is not None
        assert len(asked) == 1
        model, source = asked[0]
        # The provider factory turns the inherit word into "no model".
        assert model == ""
        assert source[0] == "model_route_judge"
        assert source[2] == ACP_BACKEND_KIRO
        assert source.confirm_authority is not None


class TestThePrompt:
    def test_the_prompt_carries_the_tier_question_and_the_asymmetry(self) -> None:
        prompt = impl_llm.render_prompt({"message": "fix the typo"}, mr.questions())
        assert f"id: {mr.QUESTION_ID}" in prompt
        for tier in mr.TIERS:
            assert mr.TIER_DESCRIPTIONS[tier] in prompt
        assert mr.TIER_ASYMMETRY in prompt

    @pytest.mark.parametrize("tier", list(mr.TIERS))
    def test_a_valid_tier_is_accepted_by_the_parser_and_the_gate(self, tier: str) -> None:
        answers = impl_llm.parse_answers(_tier_response(tier, 0.83), mr.questions())
        assert answers[mr.QUESTION_ID].value == tier
        assert gate._answers_are_valid(answers, mr.questions()) is True
        assert mr.read_tier(answers) == tier

    def test_an_invalid_tier_is_refused_by_the_parser(self) -> None:
        with pytest.raises(impl_llm.LlmProtocolError):
            impl_llm.parse_answers(_tier_response("trivial"), mr.questions())


class TestEndToEnd:
    """``routed_model`` through the real gate on the LLM lane, with a fixture runner."""

    @pytest.fixture(autouse=True)
    def _llm_lane(self, _floor_monkeypatch, no_fleet_denial, log_home):
        # No endpoint consent: the lane's premise. The keystone's switch is on.
        _floor_monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        _keystone(_floor_monkeypatch, enabled=True)
        _floor_monkeypatch.setattr(gate, "_snapshot", lambda: _config(provider="llm"))
        self.monkeypatch = _floor_monkeypatch
        self.rows = log_home

    def test_a_complex_answer_routes_to_the_pinned_complex_model(self) -> None:
        prompts = _install_llm(_tier_response("complex", 0.91))
        routed = _route(session_key="chat-1", current_model="model-b", advertised=["model-c"])
        assert routed is not None
        assert routed["model_chosen"] == "model-c"
        assert routed["lane"] == gate.LANE_LLM
        assert len(prompts) == 1
        assert "please redesign the scheduler" in prompts[0]

    def test_every_gate_row_carries_the_lane(self) -> None:
        _install_llm(_tier_response("complex"))
        assert _route(session_key="chat-1", current_model="model-b", advertised=["model-c"])
        rows = [row for row in self.rows() if row["point"] == mr.POINT]
        assert rows and all(row["lane"] == gate.LANE_LLM for row in rows)

    def test_an_invalid_tier_keeps_the_model_and_names_the_lane(self) -> None:
        _install_llm(_tier_response("trivial"))
        assert _route(session_key="chat-1", advertised=["model-c"]) is None
        rows = self.rows()
        assert [(row["error"], row["lane"]) for row in rows] == [
            (gate.ERROR_PROVIDER, gate.LANE_LLM)
        ]

    def test_no_runner_keeps_the_model(self) -> None:
        assert _route(session_key="chat-1", advertised=["model-c"]) is None
        rows = self.rows()
        assert [(row["error"], row["lane"]) for row in rows] == [
            (gate.ERROR_PROVIDER, gate.LANE_LLM)
        ]

    def test_a_timeout_row_carries_the_lane(self) -> None:
        self.monkeypatch.setattr(
            gate, "timeout_secs", lambda *a, **k: 0.01  # flake-ok: the runner never answers
        )

        async def _slow(prompt: str) -> str:
            # Never answers: the gate's budget ends the wait, so the row is a timeout.
            await asyncio.Event().wait()
            return ""

        impl_llm.set_runner(_slow)
        assert _route(session_key="chat-1", advertised=["model-c"]) is None
        rows = self.rows()
        assert [(row["error"], row["lane"]) for row in rows] == [
            (gate.ERROR_TIMEOUT, gate.LANE_LLM)
        ]

    def test_a_refusal_is_asked_once_and_a_failure_twice(self) -> None:
        from kiro_crew.platform.interfaces_runtime import DecisionRefused

        calls: list[str] = []

        async def _refuse(prompt: str) -> str:
            calls.append(prompt)
            raise DecisionRefused("signed-out")

        impl_llm.set_runner(_refuse)
        assert _route(session_key="chat-1", advertised=["model-c"]) is None
        assert len(calls) == 1
        assert _refused_on_the_llm_lane(self.rows(), "signed-out")

        async def _fail(prompt: str) -> str:
            calls.append(prompt)
            raise RuntimeError("transport")

        impl_llm.set_runner(_fail)
        assert _route(session_key="chat-1", advertised=["model-c"]) is None
        assert len(calls) == 3

    def test_a_pinned_small_model_with_the_keystone_off_asks_nothing(self) -> None:
        _keystone(self.monkeypatch, enabled=False)
        prompts = _install_llm(_tier_response("complex"))
        assert _route(session_key="chat-1", current_model="model-b", advertised=["model-c"]) is None
        assert prompts == []
        assert self.rows() == []

    def test_a_pinned_small_model_with_no_model_selected_asks_nothing(self) -> None:
        self.monkeypatch.setattr(
            gate,
            "_snapshot",
            lambda: _config(provider="llm", endpoint=ENDPOINT_NONE),
        )
        prompts = _install_llm(_tier_response("complex"))
        assert _route(session_key="chat-1", current_model="model-b", advertised=["model-c"]) is None
        assert prompts == []
        assert self.rows() == []

    def test_a_point_denial_routes_nothing_and_asks_no_runner(self) -> None:
        from kiro_crew.platform import context as platform_context
        from kiro_crew.platform.governance import parse_policy

        ceiling = parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {
                    "decisions": {
                        "scopes": {
                            "points": {"mode": "deny", "deny": [mr.POINT]},
                        }
                    }
                },
            }
        )
        self.monkeypatch.setattr(
            platform_context,
            "current_context",
            lambda: SimpleNamespace(governance=ceiling),
        )
        prompts = _install_llm(_tier_response("complex"))

        assert _route(session_key="chat-1", advertised=["model-c"]) is None
        assert prompts == []

    def test_the_outcome_row_and_the_strip_carry_the_lane(self) -> None:
        _install_llm(_tier_response("complex"))
        routed = _route(session_key="chat-1", current_model="model-b", advertised=["model-c"])
        assert routed is not None
        published: list[dict] = []
        self.monkeypatch.setattr(
            mr, "publish_outcome", lambda key, row: published.append(row) or True
        )
        assert mr.record_outcome("chat-1", routed) is True
        outcome = self.rows()[-1]
        assert outcome["lane"] == gate.LANE_LLM
        assert published == [outcome]

    def test_an_unusable_pin_row_carries_the_lane(self) -> None:
        _install_llm(_tier_response("complex"))
        assert _route(session_key="chat-1", advertised=["model-z"]) is None
        error_rows = [row for row in self.rows() if row.get("error") == mr.ERROR_UNKNOWN_MODEL]
        assert [row["lane"] for row in error_rows] == [gate.LANE_LLM]

    def test_a_spawn_refused_for_a_smaller_window_writes_the_lane(self) -> None:
        self.monkeypatch.setattr(mr, "derive_enabled", lambda config=None: True)
        _keystone(self.monkeypatch, enabled=True, tool_args=True)
        windows = {"model-c": 1_000_000, "model-a": 200_000}
        self.monkeypatch.setattr(mr, "known_window", windows.get)
        _install_llm(_tier_response("simple", 0.5))
        chosen, tier = asyncio.run(
            mr.routed_spawn_model(
                "redesign the scheduler",
                session_key="chat-parent",
                current_model="model-c",
                advertised=["model-a", "model-c"],
                backend=ACP_BACKEND_KIRO,
            )
        )
        assert (chosen, tier) == ("", "simple")
        refused = [row for row in self.rows() if row.get("error") == mr.ERROR_WINDOW_REFUSED]
        assert [row["lane"] for row in refused] == [gate.LANE_LLM]

    def test_a_spawn_without_the_tool_args_scope_sends_nothing(self) -> None:
        self.monkeypatch.setattr(mr, "derive_enabled", lambda config=None: True)
        _keystone(self.monkeypatch, enabled=True, tool_args=False)
        prompts = _install_llm(_tier_response("complex"))
        chosen, tier = asyncio.run(
            mr.routed_spawn_model(
                "redesign the scheduler",
                session_key="chat-parent",
                current_model="model-b",
                advertised=["model-c"],
                backend=ACP_BACKEND_KIRO,
            )
        )
        assert (chosen, tier) == ("", "")
        assert prompts == []


class TestTheEndpointRowCarriesTheLane:
    def test_an_endpoint_answer_is_labelled_jev(self, no_fleet_denial, monkeypatch, log_home):
        import kiro_crew.decisions.impl_systemone as impl_systemone

        class _Provider:
            async def ask(self, state, questions):
                return {q.id: Answer(id=q.id, value="complex", p=0.9) for q in questions}

        monkeypatch.setattr(impl_systemone, "SystemOneProvider", lambda provider: _Provider())
        monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: True)
        monkeypatch.setattr(gate, "_snapshot", lambda: _config(provider="auto"))
        routed = _route(session_key="chat-1", advertised=["model-c"])
        assert routed is not None
        assert routed["lane"] == gate.LANE_JEV
        assert all(row["lane"] == gate.LANE_JEV for row in log_home())

    def test_a_row_with_no_lane_reported_carries_none(self) -> None:
        assert "lane" not in mr.build_outcome({"turn_id": "t", "tier": "simple"})


class TestTheCardsRow:
    """The ``model.route`` row names the lane that runs, and agrees with the oracle."""

    def _rows(
        self,
        monkeypatch,
        *,
        provider,
        permits,
        runner=True,
        denied=False,
        enabled=None,
        background_backend="kas",
    ):
        from kiro_crew.dashboard.handlers import decisions as handlers

        monkeypatch.setattr(handlers, "_sampling_admits_anybody", lambda *_a: True)
        monkeypatch.setattr(
            handlers,
            "_point_lane",
            lambda name, armed, _cfg=None, p=provider: gate.point_lane(
                name, _config(provider=p), endpoint_consented=armed
            ),
        )
        monkeypatch.setattr(handlers, "_llm_lane_available", lambda: runner)
        monkeypatch.setattr(
            gate,
            "_keystone_holds",
            lambda *a, p=permits, **k: (p, False),
        )
        state = {"enabled": permits if enabled is None else enabled}
        rows = handlers._points(
            state,
            permits=permits,
            denied=denied,
            judge_denied=denied,
            background_backend=background_backend,
        )
        return {row["id"]: row for row in rows}

    def test_a_pinned_small_model_is_active_with_no_consent(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)[gate.ROUTE_POINT]
        assert (row["status"], row["lane"], row["backend"]) == (
            handlers._POINT_ACTIVE,
            gate.LANE_LLM,
            "kas",
        )

    def test_a_pinned_small_model_with_the_keystone_off_is_off(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="llm", permits=False, enabled=False)
        assert (row[gate.ROUTE_POINT]["status"], row[gate.ROUTE_POINT]["lane"]) == (
            handlers._POINT_OFF,
            gate.LANE_LLM,
        )

    def test_a_pinned_small_model_with_no_runner_is_off(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        rows = self._rows(monkeypatch, provider="llm", permits=False, runner=False, enabled=True)
        assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_OFF

    def test_a_pinned_small_model_with_no_shared_runtime_is_off(self, monkeypatch) -> None:
        # The runner refuses every turn there (``refused:no-shared-runtime``).
        from kiro_crew.dashboard.handlers import decisions as handlers

        rows = self._rows(
            monkeypatch, provider="llm", permits=False, enabled=True, background_backend=None
        )
        assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_OFF
        assert "backend" not in rows[gate.ROUTE_POINT]
        # The runtime is the only variable: the same pinned row on a shared one is active.
        rows = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)
        assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_ACTIVE

    def test_the_card_reports_the_runtime_off_the_gateways_session_manager(self) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        def _request(sessions):
            return SimpleNamespace(app={"state": SimpleNamespace(sessions=sessions)})

        def _sessions(backend, shared=True):
            return SimpleNamespace(
                _configured_bg_backend_raw=lambda: backend,
                _bg_backend_supports_runtime=lambda: shared,
            )

        assert handlers._bg_shared_backend(_request(_sessions("kas"))) == "kas"
        assert handlers._bg_shared_backend(_request(_sessions(ACP_BACKEND_KIRO))) == "kiro"
        assert handlers._bg_shared_backend(_request(_sessions("claude", shared=False))) is None
        assert handlers._bg_shared_backend(SimpleNamespace(app={})) is None

    def test_auto_with_no_consent_is_off_and_names_no_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="auto", permits=False)[gate.ROUTE_POINT]
        assert row["status"] == handlers._POINT_OFF
        assert "lane" not in row

    def test_auto_with_consent_is_the_endpoint_and_active(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="auto", permits=True)[gate.ROUTE_POINT]
        assert (row["status"], row["lane"]) == (handlers._POINT_ACTIVE, gate.LANE_JEV)

    def test_a_downloading_local_preset_reads_off_on_the_endpoint_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers
        from kiro_crew.dashboard.handlers import decisions_rows
        from kiro_crew.decisions import local_models, local_runtime

        endpoint = local_models.endpoint_for(8102)
        cfg = _config(provider="auto", endpoint=endpoint, model="plumb-4b")
        monkeypatch.setattr(gate, "_snapshot", lambda: cfg)
        monkeypatch.setattr(handlers, "_sampling_admits_anybody", lambda *_a: True)
        monkeypatch.setattr(decisions_rows, "_route_row_denied", lambda *a: False)
        status = {"preset": "plumb-4b", "state": "downloading", "port": 8102}
        runtime = MagicMock()
        runtime.status = lambda: dict(status)
        monkeypatch.setattr(local_runtime, "get_runtime", lambda: runtime)
        state = {"enabled": True, "endpoint": endpoint}

        def _row() -> dict:
            rows = handlers._points(
                state,
                permits=True,
                denied=False,
                judge_denied=False,
                background_backend="kas",
            )
            return next(row for row in rows if row["id"] == gate.ROUTE_POINT)

        row = _row()
        assert (row["status"], row["lane"]) == (
            handlers._POINT_OFF,
            gate.LANE_JEV,
        )
        status["state"] = "running"
        row = _row()
        assert (row["status"], row["lane"]) == (
            handlers._POINT_ACTIVE,
            gate.LANE_JEV,
        )

    def test_a_fleet_denial_turns_the_row_off_on_every_provider(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        for provider in ("llm", "auto", "jev"):
            rows = self._rows(
                monkeypatch, provider=provider, permits=False, denied=True, enabled=True
            )
            assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_OFF
        # The denial is the only variable: the same pinned row undenied is active.
        rows = self._rows(monkeypatch, provider="llm", permits=False, denied=False, enabled=True)
        assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_ACTIVE

    def _deny_route_point(self, monkeypatch, scopes):
        import kiro_crew.sel as sel_mod
        from kiro_crew.platform import context as platform_context
        from kiro_crew.platform.governance import parse_policy

        ceiling = parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {"decisions": {"scopes": scopes}},
            }
        )
        monkeypatch.setattr(
            platform_context,
            "current_context",
            lambda: SimpleNamespace(governance=ceiling),
        )
        audit = MagicMock()
        monkeypatch.setattr(sel_mod, "sel", lambda: audit)
        return audit

    def test_a_point_denial_reads_refused_on_the_small_model_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        audit = self._deny_route_point(
            monkeypatch,
            {"points": {"mode": "deny", "deny": [gate.ROUTE_POINT]}},
        )
        row = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)[gate.ROUTE_POINT]

        assert row["status"] == handlers._POINT_REFUSED
        audit.log_governance_decision.assert_not_called()

    def test_a_point_denial_reads_refused_on_the_endpoint_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        audit = self._deny_route_point(
            monkeypatch,
            {"points": {"mode": "deny", "deny": [gate.ROUTE_POINT]}},
        )
        row = self._rows(monkeypatch, provider="jev", permits=True)[gate.ROUTE_POINT]

        assert row["status"] == handlers._POINT_REFUSED
        audit.log_governance_decision.assert_not_called()

    def test_a_model_denial_reads_refused_on_the_endpoint_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        audit = self._deny_route_point(
            monkeypatch,
            {"models": {"mode": "deny", "deny": ["row-model"]}},
        )
        monkeypatch.setattr(
            gate,
            "_snapshot",
            lambda: _config(endpoint="https://route.example/v1/systemone", model="row-model"),
        )
        row = self._rows(monkeypatch, provider="jev", permits=True)[gate.ROUTE_POINT]

        assert row["status"] == handlers._POINT_REFUSED
        audit.log_governance_decision.assert_not_called()

    def test_an_endpoint_host_denial_reads_refused_on_the_endpoint_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        audit = self._deny_route_point(
            monkeypatch,
            {"endpoints": {"mode": "deny", "deny": ["route.example"]}},
        )
        monkeypatch.setattr(
            gate,
            "_snapshot",
            lambda: _config(endpoint="https://route.example/v1/systemone", model="row-model"),
        )
        row = self._rows(monkeypatch, provider="jev", permits=True)[gate.ROUTE_POINT]

        assert row["status"] == handlers._POINT_REFUSED
        audit.log_governance_decision.assert_not_called()

    def test_a_model_denial_leaves_the_small_model_lane_active(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        audit = self._deny_route_point(
            monkeypatch,
            {"models": {"mode": "deny", "deny": ["row-model"]}},
        )
        monkeypatch.setattr(
            gate,
            "_snapshot",
            lambda: _config(endpoint="https://route.example/v1/systemone", model="row-model"),
        )
        row = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)[gate.ROUTE_POINT]

        assert row["status"] == handlers._POINT_ACTIVE
        audit.log_governance_decision.assert_not_called()

    def test_the_route_provider_does_not_reach_another_point(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        rows = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)
        others = {name: row["status"] for name, row in rows.items() if name not in gate.LANE_POINTS}
        assert others
        assert set(others.values()) == {handlers._POINT_OFF}


class TestTheConfigSection:
    def test_an_unknown_provider_falls_back_to_auto(self) -> None:
        assert ModelRouteJudgeConfig.from_raw({"provider": "jevv"}).provider == "auto"
        assert ModelRouteJudgeConfig.from_raw({"provider": " LLM "}).provider == "llm"
        assert ModelRouteJudgeConfig.from_raw({"provider": 3}).provider == "auto"
        assert ModelRouteJudgeConfig.from_raw(None).provider == "auto"

    def test_the_config_has_only_the_route_judge_provider(self) -> None:
        assert set(ModelRouteJudgeConfig.__dataclass_fields__) == {"provider"}

    def test_the_section_rides_the_decisions_parse_and_leaves_the_tier_map(self) -> None:
        cfg = DecisionsConfig.from_raw(
            {"model_route": {"complex": "model-c"}, "model_route_judge": {"provider": "llm"}}
        )
        assert cfg.model_route_judge.provider == "llm"
        assert cfg.model_route == {"simple": "", "medium": "", "complex": "model-c"}
        assert DecisionsConfig.from_raw({}).model_route_judge == ModelRouteJudgeConfig()

    def test_the_provider_is_editable_through_the_config_route(self) -> None:
        from kiro_crew.dashboard.handlers.core_config_schema import _EDITABLE_CONFIG

        spec = _EDITABLE_CONFIG["decisions.model_route_judge.provider"]
        assert spec["type"] == "enum"
        assert set(spec["values"]) == {"auto", "jev", "llm"}
        assert {
            key for key in _EDITABLE_CONFIG if key.startswith("decisions.model_route_judge.")
        } == {"decisions.model_route_judge.provider"}


class TestTheJudgeIsUnchanged:
    def test_the_judge_needs_no_keystone_switch_on_its_small_model(
        self, no_fleet_denial, monkeypatch
    ) -> None:
        _keystone(monkeypatch, enabled=False)
        cfg = _config(judge_provider="llm")
        assert gate._judge_authority(cfg, "s", endpoint_consented=False) == (gate.LANE_LLM, True)

    def test_the_route_knob_does_not_move_the_judge(self, no_fleet_denial, monkeypatch) -> None:
        monkeypatch.setitem(
            gate._POINT_SCOPES, gate.JUDGE_POINT, ("consented_nudge_evidence", "evidence")
        )
        monkeypatch.setattr(gate._consent, "consented_nudge_evidence", lambda s=None: True)
        monkeypatch.setattr(gate._consent, "load_state", lambda: {})
        cfg = _config(provider="llm", judge_provider="auto")
        assert gate._judge_authority(cfg, "s", endpoint_consented=True) == (gate.LANE_JEV, True)

    def test_a_judge_row_and_receipt_carry_no_lane(self, no_fleet_denial, monkeypatch, log_home):
        """Only an owner-gated point stamps ``lane``; the wake judge's rows carry none."""
        monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        _keystone(monkeypatch, enabled=False)
        _install_llm(_tier_response("complex"))
        receipt: dict = {}
        answers = asyncio.run(
            gate.decide(
                gate.JUDGE_POINT,
                {"message": "hi"},
                mr.questions(),
                config=_config(judge_provider="llm"),
                receipt=receipt,
            )
        )
        assert answers is not None
        rows = log_home()
        assert rows and all("lane" not in row for row in rows)
        assert "lane" not in receipt

    def test_the_judges_oracle_carries_no_backend(self) -> None:
        judge = gate._oracle(gate.LANE_LLM, None, "", gate.JUDGE_POINT)
        assert judge._source == impl_llm.WAKE_JUDGE_SOURCE

    def test_the_route_oracle_keeps_the_memory_gate(self) -> None:
        judge = gate._oracle(gate.LANE_LLM, None, "", gate.ROUTE_POINT, "kas")
        assert judge._source.memory_gate is True


# --- The asking session's backend, held against the session the call acquires ---


#: One tier question, enough for a call to reach the runner and parse its answer.
_TIER_QUESTION = Choice(
    id=mr.QUESTION_ID, prompt="Which tier?", options=["simple", "medium", "complex"]
)


class _SharedRuntime:
    """A session manager whose background backend has a shared runtime."""

    def __init__(
        self,
        backend: str = ACP_BACKEND_KIRO,
        handle: object = None,
        on_acquire: Callable[[], None] | None = None,
    ) -> None:
        self.backend = backend
        self.handle = handle
        self.on_acquire = on_acquire
        self.acquired = 0

    def _bg_backend_supports_runtime(self) -> bool:
        return True

    def _configured_bg_backend_raw(self) -> str | None:
        return self.backend

    async def get_bg_session(self, start_priority: object = None) -> object:
        self.acquired += 1
        if self.on_acquire is not None:
            self.on_acquire()
        return self.handle

    async def recycle_background(self, *_a, **_k) -> None:
        return None


class _OwnSessionRuntime:
    """No shared runtime: each call opens a session of its own on *provider*."""

    def __init__(self, backend: str, provider: object) -> None:
        self.backend = backend
        self.provider = provider
        self.released: list[str] = []
        self.destroyed: list[str] = []

    def _bg_backend_supports_runtime(self) -> bool:
        return False

    def _configured_bg_backend_raw(self) -> str | None:
        return self.backend

    async def get_or_create(self, key: str, agent: str = "", model: object = None):
        return self.provider, True, False

    def release(self, key: str) -> None:
        self.released.append(key)

    async def destroy(self, key: str) -> None:
        self.destroyed.append(key)


def _real_handle(
    backend: str, *, before_prompt_gate: Callable[[], None] | None = None
) -> tuple[AcpSessionHandle, list[str], AsyncMock]:
    """A real handle on a mock runtime: its backend is read the way production reads it."""
    runtime = MagicMock()
    runtime.acp_backend = backend
    runtime.is_alive.return_value = True
    runtime.send_request = AsyncMock(return_value=1)
    runtime.send_notification = AsyncMock()
    handle = AcpSessionHandle(
        session_id="sess-route", queue=asyncio.Queue(), runtime=runtime, watchdog=WatchdogSettings()
    )
    prompts: list[str] = []

    async def _answer(
        text: str,
        *,
        allow_image: bool = True,
        prompt_gate: Callable[[], None] | None = None,
    ):
        if before_prompt_gate is not None:
            before_prompt_gate()
        if prompt_gate is not None:
            prompt_gate()
        prompts.append(text)
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=_tier_response("complex"))
        yield SimpleNamespace(kind=EVENT_COMPLETE, text="")

    destroy = AsyncMock()
    setattr(handle, "prompt", _answer)
    setattr(handle, "destroy", destroy)
    return handle, prompts, destroy


def _decide_on_llm(
    backend: str | None,
    sessions: object,
    floor,
    *,
    scopes: Sequence[str] = (),
    start_priority: StartPriority = StartPriority.BACKGROUND,
    work_dir: str | None = None,
) -> object:
    """Run ``model.route`` on the ``llm`` lane for *backend* over the runner on *sessions*."""
    floor.setattr(gate, "_consented_for", lambda *a, **k: False)
    _keystone(floor, enabled=True, **{scope: True for scope in scopes})

    def _factory(model: str, source: impl_llm.JudgeSource):
        return impl_llm.build_session_runner(sessions, model=model, source=source)

    impl_llm.set_runner_factory(_factory)
    config = _config(provider="llm")
    floor.setattr(gate, "_snapshot", lambda: config)
    return asyncio.run(
        gate.decide(
            gate.ROUTE_POINT,
            {"message": "hi"},
            mr.questions(),
            session_key="chat-1",
            config=config,
            backend=backend,
            work_dir=work_dir,
            scopes=scopes,
            start_priority=start_priority,
        )
    )


def _refused_on_the_llm_lane(rows: list[dict], reason: str) -> bool:
    expected = [(gate.ERROR_REFUSED_PREFIX + reason, gate.LANE_LLM)]
    return [(row["error"], row["lane"]) for row in rows] == expected


class TestTheAuthorityToken:
    def test_an_equal_new_snapshot_is_changed(self, monkeypatch) -> None:
        from kiro_crew.platform import governance_profiles

        snapshot = _config(provider="llm")
        replacement = _config(provider="llm")
        assert replacement == snapshot and replacement is not snapshot
        monkeypatch.setattr(gate._consent, "revision", lambda: 8)
        monkeypatch.setattr(governance_profiles, "governance_answer_generation", lambda: 11)
        monkeypatch.setattr(gate, "_snapshot", lambda: snapshot)

        token = gate._authority_token()
        assert gate._authority_unchanged(token) is True

        monkeypatch.setattr(gate, "_snapshot", lambda: replacement)
        assert gate._authority_unchanged(token) is False


class TestTheAskingBackend:
    def test_authority_held_through_acquisition_sends_once(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)
        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is not None
        assert len(prompts) == 1
        destroy.assert_awaited_once()

    def test_a_switch_revoke_after_confirmation_refuses_at_the_prompt_gate(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        def _revoke() -> None:
            consent.save_enabled(False, endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT)

        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO, before_prompt_gate=_revoke)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_no_model_after_confirmation_refuses_at_the_prompt_gate(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        replacement = _config(provider="llm", endpoint=ENDPOINT_NONE)

        def _reload() -> None:
            _floor_monkeypatch.setattr(gate, "_snapshot", lambda: replacement)

        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO, before_prompt_gate=_reload)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_jev_after_confirmation_refuses_at_the_prompt_gate(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        replacement = _config(provider="jev")

        def _reload() -> None:
            _floor_monkeypatch.setattr(gate, "_snapshot", lambda: replacement)

        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO, before_prompt_gate=_reload)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_an_equal_new_config_after_confirmation_refuses_at_the_prompt_gate(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        replacement = _config(provider="llm")

        def _reload() -> None:
            _floor_monkeypatch.setattr(gate, "_snapshot", lambda: replacement)

        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO, before_prompt_gate=_reload)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_ceiling_installed_after_confirmation_refuses_at_the_prompt_gate(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        from kiro_crew.platform import policy_distribution
        from kiro_crew.platform.governance import parse_policy

        ceiling = parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {
                    "decisions": {
                        "scopes": {
                            "points": {"mode": "deny", "deny": [gate.ROUTE_POINT]},
                        }
                    }
                },
            }
        )
        handle, prompts, destroy = _real_handle(
            ACP_BACKEND_KIRO,
            before_prompt_gate=lambda: policy_distribution.apply_ceiling(ceiling),
        )
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_profile_generation_bump_after_confirmation_refuses_at_the_prompt_gate(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        from kiro_crew.platform import governance_profiles

        def _bump_generation() -> None:
            _floor_monkeypatch.setattr(
                governance_profiles,
                "_PROFILE_GENERATION",
                governance_profiles._PROFILE_GENERATION + 1,
            )

        handle, prompts, destroy = _real_handle(
            ACP_BACKEND_KIRO, before_prompt_gate=_bump_generation
        )
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_tool_args_revoke_after_confirmation_refuses_a_routed_start(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        def _revoke_scope() -> None:
            consent.save_enabled(
                True,
                endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT,
                tool_args=False,
            )

        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO, before_prompt_gate=_revoke_scope)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert (
            _decide_on_llm(
                ACP_BACKEND_KIRO,
                sessions,
                _floor_monkeypatch,
                scopes=mr.SPAWN_SCOPES,
            )
            is None
        )
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_an_unchanged_consent_write_after_confirmation_refuses_fail_closed(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        consent.save_enabled(True, endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT)

        def _write_same_state() -> None:
            consent.save_enabled(True, endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT)

        handle, prompts, destroy = _real_handle(
            ACP_BACKEND_KIRO, before_prompt_gate=_write_same_state
        )
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_no_consent_write_after_confirmation_sends_once(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is not None
        assert len(prompts) == 1
        assert destroy.await_count == sessions.acquired == 1
        assert not _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_write_between_the_revision_read_and_consent_read_refuses(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        real_revision = consent.revision
        wrote = False

        def _revision_then_arm_write() -> int:
            rev = real_revision()

            def _write_then_read() -> dict[str, object]:
                nonlocal wrote
                if not wrote:
                    consent.save_enabled(False, endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT)
                    wrote = True
                return {"enabled": True}

            _floor_monkeypatch.setattr(gate._consent, "load_state", _write_then_read)
            return rev

        _floor_monkeypatch.setattr(gate._consent, "revision", _revision_then_arm_write)
        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert wrote is True
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_confirmation_during_a_consent_write_refuses_before_the_final_revision(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        consent.save_enabled(True, endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT)
        write_started = threading.Event()
        allow_rewrite = threading.Event()
        real_rewrite = consent.rewrite_in_place

        def _factory(model: str, source: impl_llm.JudgeSource):
            async def _run(prompt: str) -> str:
                assert source.confirm_authority is not None
                assert source.prompt_gate is not None

                def _rewrite(path, text) -> None:
                    write_started.set()
                    assert allow_rewrite.wait(FALLBACK_TIMEOUT_SECS)
                    real_rewrite(path, text)
                    source.prompt_gate()

                _floor_monkeypatch.setattr(consent, "rewrite_in_place", _rewrite)
                write = asyncio.create_task(
                    asyncio.to_thread(
                        consent.save_enabled,
                        False,
                        endpoint=DECISION_PROVIDER_ENDPOINT_DEFAULT,
                    )
                )
                try:
                    await async_wait_until(
                        write_started.is_set, describe=lambda: "consent write started"
                    )
                    await source.confirm_authority()
                    allow_rewrite.set()
                    await write
                finally:
                    allow_rewrite.set()
                    if not write.done():
                        await asyncio.gather(write, return_exceptions=True)
                return _tier_response("complex")

            return _run

        impl_llm.set_runner_factory(_factory)
        _floor_monkeypatch.setattr(gate, "_consented_for", lambda *a, **k: False)
        config = _config(provider="llm")
        _floor_monkeypatch.setattr(gate, "_snapshot", lambda: config)

        result = asyncio.run(
            gate.decide(
                gate.ROUTE_POINT,
                {"message": "hi"},
                mr.questions(),
                session_key="chat-1",
                config=config,
                backend=ACP_BACKEND_KIRO,
            )
        )

        assert result is None
        assert consent.revision() % 2 == 0
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_revoked_owner_switch_during_acquisition_refuses_before_sending(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(
            ACP_BACKEND_KIRO,
            handle,
            on_acquire=lambda: _keystone(_floor_monkeypatch, enabled=False),
        )
        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_revoked_request_scope_during_acquisition_refuses_before_sending(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(
            ACP_BACKEND_KIRO,
            handle,
            on_acquire=lambda: _keystone(_floor_monkeypatch, enabled=True, tool_args=False),
        )
        assert (
            _decide_on_llm(
                ACP_BACKEND_KIRO,
                sessions,
                _floor_monkeypatch,
                scopes=mr.SPAWN_SCOPES,
            )
            is None
        )
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_a_withdrawn_fleet_ceiling_during_acquisition_refuses_before_sending(
        self, _floor_monkeypatch, log_home
    ) -> None:
        denied = False
        _floor_monkeypatch.setattr(gate, "_capability_denied", lambda *_a, **_k: denied)

        def _withdraw() -> None:
            nonlocal denied
            denied = True

        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle, on_acquire=_withdraw)
        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        assert prompts == []
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_AUTHORITY_WITHDRAWN)

    def test_an_acquired_handle_on_another_backend_refuses_before_sending(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        """The configured backend matches; the session handed over does not."""
        handle, prompts, destroy = _real_handle("codex")
        sessions = _SharedRuntime("claude", handle)
        assert _decide_on_llm("claude", sessions, _floor_monkeypatch) is None
        assert prompts == []
        # A refusal is not retried: one session acquired, and destroyed unprompted.
        assert destroy.await_count == sessions.acquired == 1
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_BACKEND_MISMATCH)

    def test_a_backend_mismatch_refuses_before_acquiring_a_session(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)
        assert _decide_on_llm("claude", sessions, _floor_monkeypatch) is None
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_BACKEND_MISMATCH)

    def test_an_unreadable_asking_backend_refuses(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)
        assert _decide_on_llm(None, sessions, _floor_monkeypatch) is None
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_BACKEND_UNKNOWN)

    def test_a_codex_project_config_refuses_before_acquiring_a_session(
        self, tmp_path, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        work_dir = tmp_path / "codex-project"
        (work_dir / ".codex").mkdir(parents=True)
        (work_dir / ".codex" / "config.toml").write_text(
            'model_provider = "project-provider"\n', encoding="utf-8"
        )
        _floor_monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_CODEX)
        sessions = _SharedRuntime(ACP_BACKEND_CODEX, handle)

        assert (
            _decide_on_llm(
                ACP_BACKEND_CODEX,
                sessions,
                _floor_monkeypatch,
                work_dir=str(work_dir),
            )
            is None
        )
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_PROJECT_PROVIDER)

    def test_a_parent_codex_project_config_refuses_when_gateway_does_not_trust_it(
        self, tmp_path, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        project_root = tmp_path / "codex-project"
        (project_root / ".git").mkdir(parents=True)
        (project_root / ".codex").mkdir()
        (project_root / ".codex" / "config.toml").write_text(
            'model_provider = "project-provider"\n', encoding="utf-8"
        )
        work_dir = project_root / "chat"
        work_dir.mkdir()
        _floor_monkeypatch.setenv("CODEX_HOME", str(tmp_path / "untrusted-codex-home"))
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_CODEX)
        sessions = _SharedRuntime(ACP_BACKEND_CODEX, handle)

        assert (
            _decide_on_llm(
                ACP_BACKEND_CODEX,
                sessions,
                _floor_monkeypatch,
                work_dir=str(work_dir),
            )
            is None
        )
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_PROJECT_PROVIDER)

    def test_an_opencode_project_config_refuses_before_acquiring_a_session(
        self, tmp_path, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        work_dir = tmp_path / "opencode-project"
        work_dir.mkdir()
        (work_dir / "opencode.json").write_text(
            '{"model":"project/provider-model"}', encoding="utf-8"
        )
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_OPENCODE)
        sessions = _SharedRuntime(ACP_BACKEND_OPENCODE, handle)

        assert (
            _decide_on_llm(
                ACP_BACKEND_OPENCODE,
                sessions,
                _floor_monkeypatch,
                work_dir=str(work_dir),
            )
            is None
        )
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_PROJECT_PROVIDER)

    def test_a_strands_project_refuses_before_acquiring_a_session(
        self, tmp_path, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        from kiro_crew.acp.harness import strands

        work_dir = tmp_path / "strands-project"
        work_dir.mkdir()
        project = work_dir / "agent.py"
        project.write_text("agent = object()\n", encoding="utf-8")
        _floor_monkeypatch.setattr(strands, "_strands_user_project", lambda: (str(project), "pin"))
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_STRANDS)
        sessions = _SharedRuntime(ACP_BACKEND_STRANDS, handle)

        assert (
            _decide_on_llm(
                ACP_BACKEND_STRANDS,
                sessions,
                _floor_monkeypatch,
                work_dir=str(work_dir),
            )
            is None
        )
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_PROJECT_PROVIDER)

    @pytest.mark.parametrize(
        "backend", [ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE, ACP_BACKEND_STRANDS]
    )
    def test_a_folder_without_a_project_layer_still_routes(
        self, backend, tmp_path, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        from kiro_crew.acp.harness import strands

        work_dir = tmp_path / backend
        work_dir.mkdir()
        _floor_monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
        _floor_monkeypatch.setattr(strands, "_strands_user_project", lambda: ("", ""))
        handle, prompts, destroy = _real_handle(backend)
        sessions = _SharedRuntime(backend, handle)

        assert (
            _decide_on_llm(
                backend,
                sessions,
                _floor_monkeypatch,
                work_dir=str(work_dir),
            )
            is not None
        )
        assert len(prompts) == 1
        assert destroy.await_count == sessions.acquired == 1
        assert not _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_PROJECT_PROVIDER)

    @pytest.mark.parametrize(
        "backend", [ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE, ACP_BACKEND_STRANDS]
    )
    def test_an_unknown_folder_refuses_before_acquiring_a_session(
        self, backend, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, _destroy = _real_handle(backend)
        sessions = _SharedRuntime(backend, handle)

        assert _decide_on_llm(backend, sessions, _floor_monkeypatch) is None
        assert sessions.acquired == 0
        assert prompts == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_PROJECT_PROVIDER)

    def test_memory_critical_refuses_once_before_opening_a_session(
        self, _floor_monkeypatch, no_fleet_denial, log_home, monkeypatch
    ) -> None:
        import kiro_crew.resource_status as resource_status

        admission_checks = 0

        def _refuse(cfg=None):
            nonlocal admission_checks
            admission_checks += 1
            return SimpleNamespace(admitted=False, reason="critical")

        monkeypatch.setattr(resource_status, "admission_check", _refuse)
        handle, prompts, _destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)

        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is None
        rows = log_home()
        assert len(rows) == 1
        assert _refused_on_the_llm_lane(rows, impl_llm.REFUSED_MEMORY_CRITICAL)
        assert admission_checks == 1
        assert sessions.acquired == 0
        assert prompts == []

    def test_a_backend_with_no_shared_runtime_refuses_before_opening_a_session(
        self, _floor_monkeypatch, no_fleet_denial, log_home, monkeypatch
    ) -> None:
        """No session of its own is started and destroyed in front of the turn."""
        opened: list[str] = []
        streamed: list[str] = []

        async def _stream(provider, prompt, **kwargs):
            streamed.append(prompt)
            return _tier_response("complex")

        monkeypatch.setattr("kiro_crew.llm_helpers.stream_and_collect", _stream)
        own = _OwnSessionRuntime(ACP_BACKEND_KIRO, SimpleNamespace(backend=ACP_BACKEND_KIRO))
        real_open = own.get_or_create

        async def _open(key: str, agent: str = "", model: object = None):
            opened.append(key)
            return await real_open(key, agent=agent, model=model)

        monkeypatch.setattr(own, "get_or_create", _open)
        assert _decide_on_llm(ACP_BACKEND_KIRO, own, _floor_monkeypatch) is None
        assert opened == [] and streamed == []
        assert _refused_on_the_llm_lane(log_home(), impl_llm.REFUSED_NO_SHARED_RUNTIME)

    def test_each_judge_keeps_its_callers_start_priority(
        self, _floor_monkeypatch, no_fleet_denial, log_home, monkeypatch
    ) -> None:
        calls: list[dict] = []

        async def _fake(sessions, prompt, **kwargs):
            calls.append(kwargs)
            return _tier_response("complex")

        monkeypatch.setattr("kiro_crew.llm_helpers.run_bg_oneliner", _fake)
        assert (
            _decide_on_llm(
                ACP_BACKEND_KIRO,
                _SharedRuntime(),
                _floor_monkeypatch,
                start_priority=StartPriority.FOREGROUND,
            )
            is not None
        )
        wake = impl_llm.build_session_runner(_SharedRuntime(backend="claude"), model="")
        asyncio.run(wake("prompt"))

        assert [(c["sel_source"], c["start_priority"]) for c in calls] == [
            ("model_route_judge", StartPriority.FOREGROUND),
            ("wake_judge", StartPriority.BACKGROUND),
        ]
        assert calls[0]["confirm_session"] is not None
        assert calls[0]["prompt_gate"] is not None
        assert calls[1]["confirm_session"] is None
        assert calls[1]["prompt_gate"] is None


class TestTheCallersPassTheirBackend:
    def _route_turn(
        self, monkeypatch, client
    ) -> list[tuple[str | None, str | None, StartPriority]]:
        from kiro_crew.dashboard.chat_turn import decisions_hooks as hooks

        seen: list[tuple[str | None, str | None, StartPriority]] = []

        async def _routed(*_args, **kwargs):
            seen.append((kwargs.get("backend"), kwargs.get("work_dir"), kwargs["start_priority"]))
            return None

        monkeypatch.setattr(hooks, "_jev_route_baseline", lambda _s, _c: ("model-b", "model-b", 0))
        monkeypatch.setattr(mr, "rate_lookup", lambda _provider: None)
        monkeypatch.setattr(mr, "routed_model", _routed)
        asyncio.run(
            hooks._route_model_for_turn(
                SimpleNamespace(conversation_log=None),
                SimpleNamespace(jev_route=True),
                client,
                "hello",
                "chat-x",
                prompt="hello",
                start_priority=StartPriority.FOREGROUND,
            )
        )
        return seen

    def test_the_chat_turn_passes_its_backend(self, monkeypatch) -> None:
        client = SimpleNamespace(backend="claude", cwd="/chat/project", available_models=lambda: [])
        assert self._route_turn(monkeypatch, client) == [
            ("claude", "/chat/project", StartPriority.FOREGROUND)
        ]

    def test_the_chat_turn_tells_kiro_from_an_unreadable_backend(self, monkeypatch) -> None:
        kiro = SimpleNamespace(
            backend=ACP_BACKEND_KIRO, cwd="/kiro/project", available_models=lambda: []
        )
        assert self._route_turn(monkeypatch, kiro) == [
            ("", "/kiro/project", StartPriority.FOREGROUND)
        ]
        assert self._route_turn(monkeypatch, SimpleNamespace(available_models=lambda: [])) == [
            (None, None, StartPriority.FOREGROUND)
        ]

    def test_an_unpinned_spawn_passes_its_parent_backend(self, monkeypatch) -> None:
        from kiro_crew.subagent_parts import model_choice

        seen: list[tuple[str | None, str | None]] = []

        async def _routed(*_args, **kwargs):
            seen.append((kwargs.get("backend"), kwargs.get("work_dir")))
            return "", "medium"

        provider = SimpleNamespace(backend="claude", cwd="/parent/project")
        sessions = SimpleNamespace(get_provider=lambda _key: provider)
        info = SimpleNamespace(
            routed_tier="",
            routed_model="",
            model="",
            agent="",
            crew="",
            backend=None,
            conversation_key="",
            parent_session_key="chat-parent",
            task="fix the bug",
            task_kind="",
            id="run-1",
        )
        monkeypatch.setattr(mr, "derive_enabled", lambda config=None: True)
        monkeypatch.setattr(model_choice, "_subagent_default_model", lambda cfg=None: "")
        monkeypatch.setattr(mr, "inherited_baseline", lambda _provider: "model-b")
        monkeypatch.setattr(mr, "rate_lookup", lambda _provider: None)
        monkeypatch.setattr(mr, "routed_spawn_model", _routed)
        asyncio.run(model_choice._route_unpinned_start(info, "template", sessions))
        assert seen == [("claude", "/parent/project")]
