"""Fix6 regressions: observe the specialist tasks actually displayed in drawer.

Metadata only; no live Provider, host approval or quality certification.
"""
from __future__ import annotations

import json

from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
from kiro_byo.specialist_tool_evidence import specialist_tool_observation, specialist_tool_observations


def test_default_vision_description_is_not_mislabelled_as_ocr():
    payload = json.dumps({"status": "text_reported_not_accuracy_verified", "text": "private image text"})
    assert specialist_tool_observation("analyze_image", payload)["task"] == "multimodal_understanding"
    assert specialist_tool_observation("analyze_image", payload, arguments={})["task"] == "multimodal_understanding"
    assert specialist_tool_observation("analyze_image", payload, arguments={"mode": "ocr"})["task"] == "ocr_document_understanding"


def test_vision_description_survives_runtime_aggregation():
    result = model_runtime_evidence([{"event": "tool.specialist.observed", "data": {
        "provider_id": "p", "model": "lead", "task": "multimodal_understanding",
        "tool": "analyze_image", "state": "text_reported_returned",
    }}], provider_id="p", model_id="lead", trace_mode="metadata")
    assert result["specialist"]["tasks"]["multimodal_understanding"] == {
        "observed": 1, "output_reported": 1, "pending": 0, "uncertain": 0,
    }


def test_hybrid_retrieval_emits_both_bounded_task_events_no_content():
    private = "highly private client document"
    payload = json.dumps({"method": "embedding+rerank", "results": [
        {"index": 0, "score": 0.93, "text": private}
    ], "api_key": "insecure-secret"})
    observations = specialist_tool_observations(
        "semantic_search", payload, arguments={"mode": "hybrid", "query": private, "documents": [private], "top_n": 1}
    )
    assert observations == [
        {"task": "embedding", "tool": "semantic_search", "state": "scores_reported"},
        {"task": "rerank", "tool": "semantic_search", "state": "scores_reported"},
    ]
    assert private not in json.dumps(observations) and "insecure-secret" not in json.dumps(observations)
    events = [{"event": "tool.specialist.observed", "data": {
        "provider_id": "p", "model": "lead", **observation
    }} for observation in observations]
    report = model_runtime_evidence(events, provider_id="p", model_id="lead", trace_mode="metadata")
    for task in ("embedding", "rerank"):
        assert report["specialist"]["tasks"][task]["observed"] == 1
        assert report["specialist"]["tasks"][task]["output_reported"] == 1
    assert report["quality_verified"] is False and report["capability_verified"] is False


def test_semantic_search_never_reports_scores_on_invalid_result_or_wrong_mode():
    bad = json.dumps({"method": "embedding+rerank", "results": []})
    for payload in (bad, "Error: paid call timeout", json.dumps({"method": "embedding", "results": [{"index": 0, "score": "high"}]})):
        events = specialist_tool_observations("semantic_search", payload, arguments={"mode": "hybrid"})
        assert all(row["state"] != "scores_reported" for row in events)
    assert specialist_tool_observations("semantic_search", bad, arguments={"mode": "auto"}) == []
    assert specialist_tool_observations("semantic_search", json.dumps({"method": "embedding", "results": [{"index": 0, "score": 0.4}]}),
                                        arguments={"mode": "rerank"})[0]["state"] == "unconfirmed"


def test_forged_observation_invalid_tool_task_combination_rejected():
    for task, tool in (("rerank", "analyze_image"), ("multimodal_understanding", "semantic_search")):
        result = model_runtime_evidence([{"event": "tool.specialist.observed", "data": {
            "provider_id": "p", "model": "lead", "task": task,
            "tool": tool, "state": "scores_reported"
        }}], provider_id="p", model_id="lead", trace_mode="metadata")
        assert result["specialist"]["tasks"][task]["observed"] == 0


def test_untrusted_retrieval_enums_do_not_crash_optional_trace():
    for mode in ([], {}, None, 7):
        assert specialist_tool_observations("semantic_search", "{}", arguments={"mode": mode}) == []
    for method in ([], {}, None, 7):
        outcome = specialist_tool_observations("semantic_search", json.dumps({"method": method, "results": [{"index": 0, "score": 0.3}]}),
                                               arguments={"mode": "embedding"})
        assert outcome and outcome[0]["state"] == "unconfirmed"


def test_real_native_batch_emits_two_retrieval_events_but_runs_tool_once():
    """One hybrid Crew-gated tool call creates two task observations, not two API calls."""
    from threading import Event
    from types import SimpleNamespace
    from kiro_byo.config import ModelSpec, ProviderSpec
    from kiro_byo.runtime.tool_batch_execution import ToolBatchExecutionMixin

    leader = ModelSpec(provider_id="lead-p", provider_name="Lead", model_id="chat", name="Chat")
    provider = ProviderSpec(id="lead-p", name="Lead", type="openai-compatible",
                            base_url="https://fake.invalid/v1", api_key="test", models=(leader,))
    class Harness(ToolBatchExecutionMixin):
        def __init__(self):
            self.calls = 0
            self.events = []
            self.results = []
        def _runtime_event(self, event, session, *, data=None, **kw):
            self.events.append((event, data))
        def _tool_effect_class(self, *args):
            return "network-read"
        def _execute_native_tool(self, session, call, args):
            self.calls += 1
            return json.dumps({"method": "embedding+rerank", "results": [
                {"index": 0, "score": 0.8, "text": "SENSITIVE_USER_TEXT"}
            ]}), 1.0, ""
        def _append_tool_result(self, session, call_id, result_text):
            self.results.append(result_text)
        def _observe_tool_execution_guard(self, *args, **kwargs):
            from kiro_byo.runtime.execution_guard import GuardDecision
            return GuardDecision(), "", ""
    runner = Harness()
    session = SimpleNamespace(events=[], native=SimpleNamespace(
        has_tool=lambda name: name == "semantic_search", canonical_name=lambda name: name),
        cancel_event=Event(), steer_event=Event())
    call = SimpleNamespace(call_id="retrieval-call", name="semantic_search", arguments_text="{}",
                           validated_arguments=lambda: {"mode": "hybrid", "query": "SECRET_QUERY", "documents": ["SENSITIVE_USER_TEXT"], "top_n": 1})
    from kiro_byo.runtime.execution_guard import ExecutionGuard
    guard = ExecutionGuard()
    output = runner._execute_tool_batch_impl(
        session, tool_calls=[call], round_role="lead", round_provider=provider,
        round_model=leader, step=1, execution_guard=guard, provider_rounds_total=1,
    )
    observed = [data for name, data in runner.events if name == "tool.specialist.observed"]
    assert runner.calls == 1 and output.native_calls == 1 and len(runner.results) == 1
    assert {row["task"] for row in observed} == {"embedding", "rerank"}
    assert all(row["state"] == "scores_reported" for row in observed)
    assert guard.specialist_execution_state == "outputs_reported"
    assert "SECRET_QUERY" not in json.dumps(observed)
    assert "SENSITIVE_USER_TEXT" not in json.dumps(observed)


def test_evidence_and_ability_drawer_share_one_task_tool_contract():
    from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
    from kiro_byo.models.model_delegation_readiness import delegation_readiness
    from kiro_byo.specialist_tool_evidence import TASK_TOOL_PAIRS
    lead = ModelSpec(provider_id="p", provider_name="P", model_id="lead", name="Lead")
    cfg = KiroByoConfig(providers=(ProviderSpec(
        id="p", name="P", type="openai-compatible", base_url="https://example.invalid/v1",
        api_key="", models=(lead,)),))
    rows = delegation_readiness(cfg, lead)["tasks"]
    blank = model_runtime_evidence([], provider_id="p", model_id="lead", trace_mode="metadata")
    assert [(row["task"], row["tool"]) for row in rows] == list(TASK_TOOL_PAIRS)
    assert set(blank["specialist"]["tasks"]) == {task for task, _ in TASK_TOOL_PAIRS}


def test_pinned_handoff_receipt_must_match_approved_input_digest():
    digest = 'a'*64
    for name, field, payload, args, state in (
        ('analyze_image', 'image_sha256', {'status': 'text_reported_not_accuracy_verified', 'text': 'ok'}, {}, 'text_reported_returned'),
        ('transcribe_audio', 'audio_sha256', {'text': 'ok'}, {}, 'text_reported_returned'),
        ('media_specialist', 'input_sha256', {'task': 'image_edit', 'integrity_check': 'sha256_verified', 'path': 'byo-media/image.png', 'bytes': 1, 'sha256': 'b'*64}, {'task': 'image_edit'}, 'output_reported_saved'),
        ('video_task', 'reference_image_sha256', {'local_id': 'c'*64, 'remote_id': 'job', 'status': 'queued', 'reference_image_used': True}, {'action': 'submit'}, 'submitted_pending'),
    ):
        args = {**args, 'expected_sha256': digest}
        for receipt in (payload, {**payload, field: 'd'*64}):
            assert specialist_tool_observation(name, json.dumps(receipt), arguments=args)['state'] == 'unconfirmed'
        obs = specialist_tool_observation(name, json.dumps({**payload, field: digest}), arguments=args)
        assert obs['state'] == state
        assert digest not in json.dumps(obs)
