"""Fix7: passive specialist wire eligibility and paid-result integrity.

Synthetic contracts only: no provider network requests or Crew host approval.
"""
from dataclasses import replace

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.model_delegation_readiness import delegation_readiness
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.specialist_router import specialist_candidates, specialist_protocol
from kiro_byo.specialized_retrieval import RetrievalError, _rerank_scores


def _model(task: str, *, transport: str = "") -> ModelSpec:
    return ModelSpec(provider_id="p", provider_name="Provider", model_id=f"{task}-model",
                     name="Specialist", task_types=(task,), transport=transport,
                     agent_candidate=False, input_modalities=("text",),
                     output_modalities=(("vector",) if task == "embedding" else ("text",)),
                     active_profile=(("api_mode", task),))


def _provider(transport: str, model: ModelSpec) -> ProviderSpec:
    return ProviderSpec(id="p", name="Provider", type=transport,
                        base_url="https://example.invalid/v1", api_key="",
                        models=(model,))


@pytest.mark.parametrize("transport", ["qwen-chat-v1", "xiaomi-mimo-chat", "zhipu-chat-v4",
                                      "mistral-chat-v1", "moonshot-chat-v1"])
def test_vendor_native_chat_codecs_do_not_imply_openai_retrieval_wire(transport):
    for task in ("embedding", "rerank"):
        model = _model(task)
        provider = _provider(transport, model)
        assert specialist_protocol(provider, model, task) is None
        config = KiroByoConfig(providers=(provider,))
        assert not specialist_candidates(config, task)
        assert not model_execution_coverage(config)[(provider.id, model.model_id)]["protocols"]
        lead = replace(model, tool_use=True)
        task_row = next(x for x in delegation_readiness(config, lead)["tasks"] if x["task"] == task)
        assert task_row["configured_candidates"] == 0


def test_model_override_cannot_bypass_provider_specific_specialist_wire():
    # The chat adapter would use the model's own transport override. Specialist
    # routing previously ignored it and advertised an OpenAI image wire.
    model = ModelSpec(provider_id="p", provider_name="Provider", model_id="img",
                      name="Image", transport="anthropic-messages", agent_candidate=False,
                      task_types=("image_generation",), input_modalities=("text",),
                      output_modalities=("image",), active_profile=(("api_mode", "image"),))
    provider = _provider("openai-compatible", model)
    config = KiroByoConfig(providers=(provider,))
    assert specialist_protocol(provider, model, "image_generation") is None
    assert not specialist_candidates(config, "image_generation")
    assert not model_execution_coverage(config)[("p", "img")]["protocols"]


def test_compatible_chat_transport_overrides_preserve_valid_specialist_route():
    model = _model("embedding", transport="openai-chat-completions")
    provider = _provider("openai-compatible", model)
    assert specialist_protocol(provider, model, "embedding") == "openai_embeddings"


def test_invalid_model_transport_does_not_publish_specialist_route():
    model = _model("embedding", transport="some-future-transport")
    provider = _provider("openai-compatible", model)
    assert specialist_protocol(provider, model, "embedding") is None


def test_rerank_partial_results_rejected_instead_of_silent_truncation(monkeypatch):
    """The request explicitly asks for every candidate before top_n slicing."""
    from kiro_byo import specialized_retrieval as retrieval
    monkeypatch.setattr(retrieval, "_post", lambda *a, **kw: {
        "results": [{"index": 0, "relevance_score": 0.9}]
    })
    model = _model("rerank")
    provider = _provider("cohere-v2", model)
    with pytest.raises(RetrievalError, match="count|missing|incomplete"):
        _rerank_scores(provider, model, "what", ["one", "two"])


@pytest.mark.parametrize("task,tool,forged_state", [
    ("image_generation", "generate_image", "scores_reported"),
    ("transcription", "transcribe_audio", "output_reported_saved"),
    ("embedding", "semantic_search", "schema_validated_returned"),
    ("information_extraction", "extract_structured", "remote_reported_complete"),
])
def test_trace_rejects_semantically_impossible_specialist_success(task, tool, forged_state):
    from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
    result = model_runtime_evidence([{"event": "tool.specialist.observed", "data": {
        "provider_id": "p", "model": "lead", "task": task,
        "tool": tool, "state": forged_state,
    }}], provider_id="p", model_id="lead", trace_mode="metadata")
    assert result["specialist"]["tasks"][task]["observed"] == 0
    assert result["specialist"]["tasks"][task]["output_reported"] == 0


def test_trace_preserves_valid_video_remote_receipt_without_marking_saved():
    from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
    result = model_runtime_evidence([{"event": "tool.specialist.observed", "data": {
        "provider_id": "p", "model": "lead", "task": "video_generation",
        "tool": "video_task", "state": "submitted_pending", "action": "submit",
    }}], provider_id="p", model_id="lead", trace_mode="metadata")
    task = result["specialist"]["tasks"]["video_generation"]
    assert task["observed"] == 1 and task["pending"] == 1 and task["output_reported"] == 0


@pytest.mark.parametrize("kind", ["embedding", "rerank"])
def test_extremely_large_remote_numbers_return_bounded_retrieval_error(monkeypatch, kind):
    from kiro_byo import specialized_retrieval as retrieval
    huge_number = 10 ** 400
    payload = ({"data": [{"index": 0, "embedding": [huge_number, 0.1]},
                         {"index": 1, "embedding": [0.2, 0.3]}]}
               if kind == "embedding" else
               {"results": [{"index": 0, "relevance_score": huge_number}]})
    monkeypatch.setattr(retrieval, "_post", lambda *a, **kw: payload)
    provider, model = _provider("openai-compatible", _model(kind)), _model(kind)
    call = retrieval._embedding_scores if kind == "embedding" else retrieval._rerank_scores
    with pytest.raises(RetrievalError, match="finite|invalid|embedding|score"):
        call(provider, model, "q", ["document"])


def test_forged_large_retrieval_score_cannot_break_metadata_projection():
    import json
    from kiro_byo.specialist_tool_evidence import specialist_tool_observations
    payload = json.dumps({"method": "embedding", "results": [{"index": 0, "score": 10 ** 400}]})
    observations = specialist_tool_observations("semantic_search", payload,
                                                 arguments={"mode": "embedding"})
    assert observations == [{"task": "embedding", "tool": "semantic_search",
                             "state": "unconfirmed"}]
