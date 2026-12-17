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
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.config.sections import DecisionsConfig, ModelRouteJudgeConfig, NudgeWakeConfig
from kiro_crew.decisions import gate, impl_llm
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions.points import model_route as mr
from kiro_crew.decisions.types import Answer, Choice

#: A tier map for the tests. Nothing ships one, so every case expecting a turn to
#: move supplies this.
TIER_MAP = {"simple": "model-a", "medium": "model-b", "complex": "model-c"}


def _config(
    *,
    provider: str = "auto",
    llm_model: str = "",
    judge_provider: str = "auto",
    bucket: int = 100,
) -> SimpleNamespace:
    """A config shaped like the live snapshot, carrying only what the gate reads."""
    return SimpleNamespace(
        decisions=DecisionsConfig(
            bucket=bucket,
            model_route=dict(TIER_MAP),
            model_route_judge=ModelRouteJudgeConfig(provider=provider, llm_model=llm_model),
            nudge_wake=NudgeWakeConfig(provider=judge_provider),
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
            )
        )


class TestLaneModel:
    def test_the_route_point_reads_its_own_llm_model(self) -> None:
        cfg = _config(llm_model="router-1")
        cfg.decisions.nudge_wake.llm_model = "judge-1"
        assert gate.lane_model(cfg, lane=gate.LANE_LLM, point=gate.ROUTE_POINT) == "router-1"
        assert gate.lane_model(cfg, lane=gate.LANE_LLM, point=gate.JUDGE_POINT) == "judge-1"
        assert gate.lane_model(cfg, lane=gate.LANE_LLM) == "judge-1"

    def test_an_empty_model_inherits(self) -> None:
        assert (
            gate.lane_model(_config(), lane=gate.LANE_LLM, point=gate.ROUTE_POINT)
            == impl_llm.JUDGE_MODEL_DEFAULT
        )

    def test_the_configured_model_reaches_the_factory(self, no_fleet_denial, monkeypatch):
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
                config=_config(provider="llm", llm_model="router-1"),
                backend=ACP_BACKEND_KIRO,
            )
        )
        assert answers is not None
        assert asked == [
            (
                "router-1",
                impl_llm.JudgeSource(
                    "model_route_judge",
                    "decisions.model_route_judge.llm_model",
                    backend=ACP_BACKEND_KIRO,
                ),
            )
        ]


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
        shared_runtime=True,
    ):
        from kiro_crew.dashboard.handlers import decisions as handlers

        monkeypatch.setattr(handlers, "_sampling_admits_anybody", lambda: True)
        monkeypatch.setattr(
            handlers,
            "_point_lane",
            lambda name, armed, p=provider: gate.point_lane(
                name, _config(provider=p), endpoint_consented=armed
            ),
        )
        monkeypatch.setattr(handlers, "_llm_lane_available", lambda: runner)
        state = {"enabled": permits if enabled is None else enabled}
        rows = handlers._points(
            state,
            permits=permits,
            denied=denied,
            judge_denied=denied,
            shared_runtime=shared_runtime,
        )
        return {row["id"]: row for row in rows}

    def test_a_pinned_small_model_is_active_with_no_consent(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)[gate.ROUTE_POINT]
        assert (row["status"], row["lane"]) == (handlers._POINT_ACTIVE, gate.LANE_LLM)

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
            monkeypatch, provider="llm", permits=False, enabled=True, shared_runtime=False
        )
        assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_OFF
        # The runtime is the only variable: the same pinned row on a shared one is active.
        rows = self._rows(monkeypatch, provider="llm", permits=False, enabled=True)
        assert rows[gate.ROUTE_POINT]["status"] == handlers._POINT_ACTIVE

    def test_the_card_reads_the_runtime_off_the_gateways_session_manager(self) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        def _request(sessions):
            return SimpleNamespace(app={"state": SimpleNamespace(sessions=sessions)})

        shared = SimpleNamespace(_bg_backend_supports_runtime=lambda: True)
        unshared = SimpleNamespace(_bg_backend_supports_runtime=lambda: False)
        assert handlers._bg_shared_runtime(_request(shared)) is True
        assert handlers._bg_shared_runtime(_request(unshared)) is False
        assert handlers._bg_shared_runtime(SimpleNamespace(app={})) is False

    def test_auto_with_no_consent_is_off_and_names_no_lane(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="auto", permits=False)[gate.ROUTE_POINT]
        assert row["status"] == handlers._POINT_OFF
        assert "lane" not in row

    def test_auto_with_consent_is_the_endpoint_and_active(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import decisions as handlers

        row = self._rows(monkeypatch, provider="auto", permits=True)[gate.ROUTE_POINT]
        assert (row["status"], row["lane"]) == (handlers._POINT_ACTIVE, gate.LANE_JEV)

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

    def test_the_model_is_kept_verbatim_and_stripped(self) -> None:
        assert ModelRouteJudgeConfig.from_raw({"llm_model": " router-1 "}).llm_model == "router-1"
        assert ModelRouteJudgeConfig.from_raw({"llm_model": 7}).llm_model == ""

    def test_the_section_rides_the_decisions_parse_and_leaves_the_tier_map(self) -> None:
        cfg = DecisionsConfig.from_raw(
            {"model_route": {"complex": "model-c"}, "model_route_judge": {"provider": "llm"}}
        )
        assert cfg.model_route_judge.provider == "llm"
        assert cfg.model_route == {"simple": "", "medium": "", "complex": "model-c"}
        assert DecisionsConfig.from_raw({}).model_route_judge == ModelRouteJudgeConfig()

    def test_both_keys_are_editable_through_the_config_route(self) -> None:
        from kiro_crew.dashboard.handlers.core_config_schema import _EDITABLE_CONFIG

        spec = _EDITABLE_CONFIG["decisions.model_route_judge.provider"]
        assert spec["type"] == "enum"
        assert set(spec["values"]) == {"auto", "jev", "llm"}
        model = _EDITABLE_CONFIG["decisions.model_route_judge.llm_model"]
        assert model == _EDITABLE_CONFIG["decisions.nudge_wake.llm_model"]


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


# --- The asking session's backend, held against the session the call acquires ---


#: One tier question, enough for a call to reach the runner and parse its answer.
_TIER_QUESTION = Choice(
    id=mr.QUESTION_ID, prompt="Which tier?", options=["simple", "medium", "complex"]
)


class _SharedRuntime:
    """A session manager whose background backend has a shared runtime."""

    def __init__(self, backend: str = ACP_BACKEND_KIRO, handle: object = None) -> None:
        self.backend = backend
        self.handle = handle
        self.acquired = 0

    def _bg_backend_supports_runtime(self) -> bool:
        return True

    def _configured_bg_backend_raw(self) -> str | None:
        return self.backend

    async def get_bg_session(self, start_priority: object = None) -> object:
        self.acquired += 1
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


def _real_handle(backend: str) -> tuple[AcpSessionHandle, list[str], AsyncMock]:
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

    async def _answer(text: str, *, allow_image: bool = True):
        prompts.append(text)
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text=_tier_response("complex"))
        yield SimpleNamespace(kind=EVENT_COMPLETE, text="")

    destroy = AsyncMock()
    setattr(handle, "prompt", _answer)
    setattr(handle, "destroy", destroy)
    return handle, prompts, destroy


def _decide_on_llm(backend: str | None, sessions: object, floor) -> object:
    """Run ``model.route`` on the ``llm`` lane for *backend* over the runner on *sessions*."""
    floor.setattr(gate, "_consented_for", lambda *a, **k: False)
    _keystone(floor, enabled=True)

    def _factory(model: str, source: impl_llm.JudgeSource):
        return impl_llm.build_session_runner(sessions, model=model, source=source)

    impl_llm.set_runner_factory(_factory)
    return asyncio.run(
        gate.decide(
            gate.ROUTE_POINT,
            {"message": "hi"},
            mr.questions(),
            session_key="chat-1",
            config=_config(provider="llm"),
            backend=backend,
        )
    )


def _refused_on_the_llm_lane(rows: list[dict], reason: str) -> bool:
    expected = [(gate.ERROR_REFUSED_PREFIX + reason, gate.LANE_LLM)]
    return [(row["error"], row["lane"]) for row in rows] == expected


class TestTheAskingBackend:
    def test_a_matching_shared_runtime_handle_sends_once(
        self, _floor_monkeypatch, no_fleet_denial, log_home
    ) -> None:
        handle, prompts, destroy = _real_handle(ACP_BACKEND_KIRO)
        sessions = _SharedRuntime(ACP_BACKEND_KIRO, handle)
        assert _decide_on_llm(ACP_BACKEND_KIRO, sessions, _floor_monkeypatch) is not None
        assert len(prompts) == 1
        destroy.assert_awaited_once()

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

    def test_a_routed_turn_is_billed_as_the_routing_judge(
        self, _floor_monkeypatch, no_fleet_denial, log_home, monkeypatch
    ) -> None:
        calls: list[dict] = []

        async def _fake(sessions, prompt, **kwargs):
            calls.append(kwargs)
            return _tier_response("complex")

        monkeypatch.setattr("kiro_crew.llm_helpers.run_bg_oneliner", _fake)
        assert _decide_on_llm(ACP_BACKEND_KIRO, _SharedRuntime(), _floor_monkeypatch) is not None
        assert [call["sel_source"] for call in calls] == ["model_route_judge"]
        assert calls[0]["confirm_session"] is not None

    def test_the_wake_judge_is_still_billed_as_wake_judge_and_unchecked(self, monkeypatch):
        calls: list[dict] = []

        async def _fake(sessions, prompt, **kwargs):
            calls.append(kwargs)
            return _tier_response("complex")

        monkeypatch.setattr("kiro_crew.llm_helpers.run_bg_oneliner", _fake)
        runner = impl_llm.build_session_runner(_SharedRuntime(backend="claude"), model="")
        asyncio.run(runner("prompt"))
        assert [(c["sel_source"], c["confirm_session"]) for c in calls] == [("wake_judge", None)]


class TestTheCallersPassTheirBackend:
    def _route_turn(self, monkeypatch, client) -> list[str | None]:
        from kiro_crew.dashboard.chat_turn import decisions_hooks as hooks

        seen: list[str | None] = []

        async def _routed(*_args, **kwargs):
            seen.append(kwargs.get("backend"))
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
            )
        )
        return seen

    def test_the_chat_turn_passes_its_backend(self, monkeypatch) -> None:
        client = SimpleNamespace(backend="claude", available_models=lambda: [])
        assert self._route_turn(monkeypatch, client) == ["claude"]

    def test_the_chat_turn_tells_kiro_from_an_unreadable_backend(self, monkeypatch) -> None:
        kiro = SimpleNamespace(backend=ACP_BACKEND_KIRO, available_models=lambda: [])
        assert self._route_turn(monkeypatch, kiro) == [""]
        assert self._route_turn(monkeypatch, SimpleNamespace(available_models=lambda: [])) == [None]

    def test_an_unpinned_spawn_passes_its_parent_backend(self, monkeypatch) -> None:
        from kiro_crew.subagent_parts import model_choice

        seen: list[str | None] = []

        async def _routed(*_args, **kwargs):
            seen.append(kwargs.get("backend"))
            return "", "medium"

        provider = SimpleNamespace(backend="claude")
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
            id="run-1",
        )
        monkeypatch.setattr(mr, "derive_enabled", lambda config=None: True)
        monkeypatch.setattr(model_choice, "_subagent_default_model", lambda cfg=None: "")
        monkeypatch.setattr(mr, "inherited_baseline", lambda _provider: "model-b")
        monkeypatch.setattr(mr, "rate_lookup", lambda _provider: None)
        monkeypatch.setattr(mr, "routed_spawn_model", _routed)
        asyncio.run(model_choice._route_unpinned_start(info, "template", sessions))
        assert seen == ["claude"]
