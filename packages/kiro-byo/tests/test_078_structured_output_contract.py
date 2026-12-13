"""Focused structured-output codec, registry and capability regression tests."""
from dataclasses import replace
import copy

import pytest

from kiro_byo.config import ModelSpec, ProviderSpec, KiroByoConfig
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.providers.base import ChatTurn, UsageInfo, ProviderInterrupted
from kiro_byo.providers.registry import structured_completion_turn, _ADAPTERS
from kiro_byo.providers.feature_contracts import feature_contracts
from kiro_byo.providers.structured_output import (
    StructuredOutputError, project_schema_body, validate_result, validate_schema,
    schema_wire_contract,
)


SCHEMA = {
    "type": "object", "properties": {
        "title": {"type": "string"},
        "ratings": {"type": "array", "items": {"type": "integer"}},
        "approved": {"type": "boolean"},
    }, "required": ["title", "ratings", "approved"], "additionalProperties": False,
}


def _model(**kw):
    return replace(ModelSpec(provider_id="p", provider_name="P", model_id="m", name="M",
                             tool_use=True, active_profile=(("structured_outputs", True),)), **kw)


def _provider(wire="openai-compatible", **kw):
    return replace(ProviderSpec(id="p", name="P", type=wire, base_url="https://example.invalid/v1",
                                api_key="secret-do-not-leak", models=(_model(),)), **kw)


@pytest.mark.parametrize(("wire", "field", "shape"), [
    ("openai-compatible", "response_format", "json_schema"),
    ("openai-chat-completions", "response_format", "json_schema"),
    ("openai-responses", "text", "json_schema"),
    ("anthropic-messages", "output_config", "json_schema"),
    ("gemini-interactions", "response_format", "text"),
    ("gemini-generate-content", "generationConfig", "application/json"),
    ("cohere-v2", "response_format", "json_object"),
])
def test_native_schema_projection_and_declared_coverage(wire, field, shape):
    name, part = project_schema_body(wire, "result", SCHEMA)
    assert name == field
    if wire == "openai-responses":
        assert part["format"]["strict"] is True
        assert part["format"]["schema"] == SCHEMA
    elif wire == "anthropic-messages":
        assert part["format"]["schema"] == SCHEMA
    elif wire == "openai-compatible" or wire == "openai-chat-completions":
        assert part["json_schema"]["strict"] is True
        assert part["json_schema"]["schema"] == SCHEMA
    elif wire == "gemini-generate-content":
        assert part["responseJsonSchema"] == SCHEMA
    else:
        assert part["schema"] == SCHEMA
    assert schema_wire_contract(wire)[0] == "encodable"
    assert feature_contracts(wire, _model(), provider=_provider(wire))["structured_output"] == {
        "state": "encodable", "model_declared": True, "parameter": schema_wire_contract(wire)[1],
        "reason": "request_scoped_schema_wire_unverified_endpoint", "configured": None,
        "source": "installed_adapter_contract", "deployment_verified": False,
    }
    assert shape in str(part)


def test_other_vendor_transports_cannot_inherit_schema_by_family_or_brand():
    for wire in _ADAPTERS:
        if wire not in {"openai-compatible", "openai-chat-completions", "openai-responses",
                        "anthropic-messages", "gemini-interactions", "gemini-generate-content", "cohere-v2"}:
            assert schema_wire_contract(wire)[0] == "unmapped"
            with pytest.raises(StructuredOutputError):
                project_schema_body(wire, "result", SCHEMA)


@pytest.mark.parametrize("corrupt", [
    {"type": "object", "properties": {"a": {"type": "string"}}, "required": [], "additionalProperties": False},
    {"type": "object", "properties": {}, "required": [], "additionalProperties": True},
    {"type": "object", "properties": {}, "required": [], "additionalProperties": False, "$ref": "#"},
    {"type": "object", "properties": {"a": {"type": ["string", "null"]}}, "required": ["a"], "additionalProperties": False},
    {"type": "object", "properties": {"a": {"type": "string", "pattern": "a"}}, "required": ["a"], "additionalProperties": False},
    {"type": "object", "properties": {"a": {"type": "array"}}, "required": ["a"], "additionalProperties": False},
    {"type": "array", "items": {"type": "string"}},
    {"type": "object", "properties": {"a": {"type": "number", "enum": [float('nan')]}}, "required": ["a"], "additionalProperties": False},
])
def test_unsupported_schema_fails_closed(corrupt):
    with pytest.raises(StructuredOutputError):
        validate_schema(corrupt)


def test_bounded_result_validator_rejects_invalid_json_and_wrong_types():
    good = '{"title":"OK","ratings":[1,2],"approved":true}'
    assert validate_result(good, SCHEMA)["approved"] is True
    for row in (
        '{"title":"OK","ratings":[1,2],"approved":1}',
        '{"title":"OK","ratings":[true],"approved":true}',
        '{"title":"OK","ratings":[],"approved":true,"extra":1}',
        '{"title":"OK","ratings":[],"approved":true',
        '{"title":"OK","ratings":[],"approved":NaN}',
        '{"title":"OK","title":"duplicate","ratings":[],"approved":true}',
    ):
        with pytest.raises(StructuredOutputError):
            validate_result(row, SCHEMA)


def test_request_scoped_invocation_reuses_actual_registry_and_does_not_mutate_saved_config(monkeypatch):
    captured = []
    class FakeAdapter:
        def completion_turn(self, bound, model_id, messages, on_text, **kw):
            captured.append((bound, model_id, copy.deepcopy(messages), kw))
            # Output is returned as a normal ChatTurn through the installed seam.
            on_text('not visible before validation')
            return ChatTurn('{"title":"OK","ratings":[1,2],"approved":true}',
                            usage=UsageInfo(input_tokens=42), served_model="upstream-m")
    monkeypatch.setitem(_ADAPTERS, "openai-responses", FakeAdapter())
    model = _model(transport="openai-responses")
    p = _provider(models=(model,), extra_body={"text": {"verbosity": "low"}}, stream=True)
    saved = copy.deepcopy(p)
    output = structured_completion_turn(p, model, [{"role": "user", "content": "extract"}], SCHEMA)
    assert output.value == {"title": "OK", "ratings": [1,2], "approved": True}
    assert output.usage.input_tokens == 42
    assert output.served_model == "upstream-m"
    bound, model_id, messages, kw = captured[0]
    assert model_id == "m" and bound.type == "openai-responses" and bound.stream is False
    assert bound.extra_body["text"]["verbosity"] == "low"
    assert bound.extra_body["text"]["format"]["strict"] is True
    assert kw["tools"] is None
    assert p == saved
    assert output.source == "response_validated_locally_not_deployment_certified"


def test_no_request_on_unsupported_wire_explicit_model_claim_or_conflicting_setting(monkeypatch):
    class Never:
        def completion_turn(self, *a, **k):
            pytest.fail("no network/invocation before validation")
    monkeypatch.setitem(_ADAPTERS, "openai-compatible", Never())
    with pytest.raises(StructuredOutputError):
        structured_completion_turn(_provider("qwen-chat-v1"), _model(), [], SCHEMA)
    false_claim = _model(active_profile=(("structured_outputs", False),))
    with pytest.raises(StructuredOutputError):
        structured_completion_turn(_provider(models=(false_claim,)), false_claim, [], SCHEMA)
    with pytest.raises(StructuredOutputError):
        structured_completion_turn(_provider(extra_body={"response_format": {"type": "json_object"}}), _model(), [], SCHEMA)
    with pytest.raises(ProviderInterrupted):
        structured_completion_turn(_provider(), _model(), [], SCHEMA, should_interrupt=lambda: True)


def test_results_are_validated_before_released_to_callers(monkeypatch):
    class FakeAdapter:
        def completion_turn(self, *a, **k):
            return ChatTurn('{"title":"No","ratings":[],"approved":"sure"}')
    monkeypatch.setitem(_ADAPTERS, "cohere-v2", FakeAdapter())
    with pytest.raises(StructuredOutputError):
        structured_completion_turn(_provider("cohere-v2"), _model(), [], SCHEMA)


def test_drawer_and_registry_use_same_installed_wire_fact():
    m = _model()
    p = replace(_provider("openai-responses"), models=(m,))
    result = model_execution_coverage(KiroByoConfig(providers=(p,)))
    contract = result[("p", "m")]["feature_contracts"]["structured_output"]
    assert contract["state"] == "encodable" and contract["deployment_verified"] is False
    assert contract["model_declared"] is True

@pytest.mark.parametrize("wire", [
    "openai-compatible", "openai-chat-completions", "openai-responses",
    "anthropic-messages", "gemini-interactions", "cohere-v2",
])
def test_real_installed_body_builder_preserves_structured_format_without_network(wire):
    """The reviewed fragment must survive the *actual* existing codec body."""
    from kiro_byo.providers import (
        openai_compatible, responses_api, anthropic_messages, gemini_interactions, cohere_v2,
    )
    field, fragment = project_schema_body(wire, "result", SCHEMA)
    p = _provider(wire, extra_body={field: fragment}, stream=False)
    model = _model()
    history = [{"role": "user", "content": "Return a structured rating"}]
    if wire in {"openai-compatible", "openai-chat-completions"}:
        body = openai_compatible._body(p, "m", history, model=model)
    elif wire == "openai-responses":
        body = responses_api._body(p, "m", history, reasoning_effort=None,
                                   thinking_mode="", model=model, cache_key="", tools=None)
    elif wire == "anthropic-messages":
        body = anthropic_messages._body(p, "m", history, reasoning_effort=None,
                                        thinking_mode="", model=model, tools=None)
    elif wire == "gemini-interactions":
        body = gemini_interactions._body(p, "m", history, reasoning_effort=None,
                                        thinking_mode="", model=model, tools=None)
    else:
        body = cohere_v2._body(p, "m", history, thinking_mode="", model=model, tools=None)
    assert body[field] == fragment
    assert body["stream"] is False
    assert "tools" not in body


def test_cross_provider_or_stale_model_identity_is_rejected_before_any_api_call(monkeypatch):
    class Never:
        def completion_turn(self, *a, **kw):
            pytest.fail("mismatched credentials/model must never call upstream")
    monkeypatch.setitem(_ADAPTERS, "openai-compatible", Never())
    model = _model()
    for invalid in (replace(model, provider_id="other"), replace(model, name="stale")):
        with pytest.raises(StructuredOutputError, match="saved provider"):
            structured_completion_turn(_provider(models=(model,)), invalid, [], SCHEMA)
