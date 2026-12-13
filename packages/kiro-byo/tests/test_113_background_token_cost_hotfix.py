"""0.6.2 local hotfix: background cost is separate from seven-form chat.

These tests are fully offline; they neither contact providers nor mutate Crew.
"""
from __future__ import annotations

from types import SimpleNamespace

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.adaptive_routing import snapshot_from_rows
from kiro_byo.agent_projection import AgentProjection
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.protocol import type_selection_id


def _model(*, levels=("low", "high", "max"), default="high", mode="auto"):
    return ModelSpec(
        provider_id="p", provider_name="Synthetic", model_id="safe-chat-model", name="Safe",
        task_types=("agent_chat",), output_modalities=("text",),
        effort_supported_levels=levels, effort_default_level=default,
        reasoning_mode=mode, reasoning_supported=True,
    )


def test_background_utility_observations_are_not_seven_form_runtime_evidence():
    rows = [
        dict(provider_id="p", served_model="a", timestamp=1000.0,
             outcome="success", task_profile="casual", first_visible_basis="acp_reply_enqueued",
             first_visible_ms=900.0, total_ms=1000.0, is_background_role=False),
        dict(provider_id="p", served_model="a", timestamp=1001.0,
             outcome="success", task_profile="concrete", first_visible_basis="acp_reply_enqueued",
             first_visible_ms=2.0, total_ms=3.0, is_background_role=True),
        dict(provider_id="p", served_model="b", timestamp=1002.0,
             outcome="success", task_profile="concrete", first_visible_basis="acp_reply_enqueued",
             first_visible_ms=1.0, total_ms=2.0, is_background_role=True),
    ]
    snapshot = snapshot_from_rows(rows, task_profile="casual", now=1003.0)
    assert snapshot.turns == 3  # Raw ledger still preserves every billable turn.
    assert snapshot.for_model("p", "a").samples == 1  # The real foreground turn only.
    assert snapshot.for_model("p", "b").samples == 0  # Background-only model is unprofiled.


def test_background_form_effort_is_bounded_only_when_wire_declares_low():
    m = _model()
    assert AcpServer._effort_default(m) == "high"
    assert AcpServer._background_type_effort_default(m) == "low"
    assert AcpServer._background_type_effort_default(_model(levels=("high", "max"))) == "high"
    assert AcpServer._background_type_effort_default(_model(levels=())) == ""
    assert AcpServer._background_type_effort_default(_model(mode="fixed")) == "high"


def test_switching_background_form_is_refused_without_routing(monkeypatch):
    m = _model()
    p = ProviderSpec(id="p", name="Synthetic", type="openai-compatible",
                     base_url="https://invalid.example/v1", api_key="", models=(m,))
    config = KiroByoConfig(providers=(p,), mode_pack="tiga", mode_type="multi")
    server = object.__new__(AcpServer)
    route_calls = []
    monkeypatch.setattr('kiro_byo.cardinal.mode_router.route_model', lambda *_a, **_kw: route_calls.append(1))
    session = Session(session_id="synthetic", cwd="", model="safe-chat-model",
                      agent=AgentProjection(agent_id="kirocrew-lite"), effort="high")
    assert server._set_model(session, config, "auto") is False
    assert server._set_model(session, config, type_selection_id('tiga', 'multi')) is False
    assert route_calls == []
    assert session.model == "safe-chat-model" and session.effort == "high"


def test_structured_post_seal_telemetry_failure_keeps_turn_success(monkeypatch):
    import time
    from kiro_byo.runtime import provider_loop_terminal as terminal

    class Harness(terminal.ProviderLoopTerminalMixin):
        def __init__(self):
            self.events = []
            self.logs = []
            self.telemetry = SimpleNamespace(record=lambda _row: None)

        def _finish_durable_run(self, *_a, **_kw):
            return True

        def _runtime_event(self, event, _session, **kw):
            self.events.append((event, kw))

        def trace(self, line):
            self.logs.append(line)

        def _reasoning_summary(self, _values):
            return ""

    def fail(_a, _b, **_kw):
        raise ValueError("SENSITIVE CONTENT SHOULD NOT BE PERSISTED")

    monkeypatch.setattr(terminal, "build_turn_telemetry", fail)
    session = SimpleNamespace(session_id="synthetic", model="safe-chat-model", events=[], active_turn_id="turn-one")
    state_data = dict(
        telemetry_recorded=False, served_provider_id="p", served_model_id="safe-chat-model",
        provider=SimpleNamespace(id="p"), model=SimpleNamespace(model_id="safe-chat-model"),
        side_effect_risk_seen=False, tool_calls_total=0, provider_rounds_total=1,
        tool_calls_seen=0, turn_trace_id="turn-one", turn_run_id="run-one",
        observed_efforts=set(), observed_thinking_modes=set(),
        execution_guard=SimpleNamespace(tool_calls_seen=0), first_visible_at=None,
    )
    class State(SimpleNamespace):
        def __getattr__(self, key):
            return 0
    h = Harness()
    assert h._record_provider_turn_telemetry(
        session, State(**state_data), outcome="success", t_prompt=time.perf_counter()
    ) is True
    failures = [payload for event, payload in h.events if event == "turn.telemetry.failed"]
    assert len(failures) == 1
    assert failures[0]["data"] == {"stage": "telemetry", "error_type": "ValueError"}
    assert "SENSITIVE" not in repr(failures)
    assert any(event == "turn.completed" for event, _ in h.events)
    assert not any(event == "turn.telemetry.write_completed" for event, _ in h.events)

    # A fresh successful projection emits one content-free receipt, without
    # replaying an already sealed or already recorded turn.
    monkeypatch.setattr(terminal, "build_turn_telemetry", lambda *a, **kw: object())
    h = Harness()
    state = State(**state_data)
    assert h._record_provider_turn_telemetry(session, state, outcome="success", t_prompt=time.perf_counter())
    assert h._record_provider_turn_telemetry(session, state, outcome="success", t_prompt=time.perf_counter())
    receipts = [payload for event, payload in h.events if event == "turn.telemetry.write_completed"]
    assert len(receipts) == 1
    assert receipts[0]["data"] == {"stage": "telemetry"}
    assert not any(event == "turn.telemetry.failed" for event, _ in h.events)

