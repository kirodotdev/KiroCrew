"""Cross-model structured task bridge through Crew's existing native tool gate.

These are offline mocks and contract tests. They DO NOT reach real APIs or
claim schema-valid results imply factual correctness.
"""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.model_delegation_readiness import delegation_readiness
from kiro_byo.native_tools import NativePermissionEngine, NativeRuntimePolicy, NativeToolRuntime, ToolValidationError, PermissionDecision
from kiro_byo.runtime.native_tool_dispatch import _SPECIALIST_TOOLS, _native_autoapproved
from kiro_byo.native_specs import STRUCTURED_EXTRACT_SPEC
from kiro_byo.providers.base import ProviderInterrupted, UsageInfo
from kiro_byo.providers.structured_output import StructuredOutputError, StructuredResult
from kiro_byo.specialized_structured import structured_candidates, structured_extract
from kiro_byo.providers.registry import _ADAPTERS

SCHEMA = {"type": "object", "properties": {"label": {"type": "string"}},
          "required": ["label"], "additionalProperties": False}


def _model(model_id="extraction", **kw):
    return replace(ModelSpec(provider_id="data", provider_name="Data Provider", model_id=model_id,
                             name=model_id, task_types=("agent_chat",),
                             input_modalities=("text",), output_modalities=("text",),
                             active_profile=(("structured_outputs", True),)), **kw)


def _config(transport="openai-compatible", models=None):
    m = tuple(models if models is not None else (_model(),))
    p = ProviderSpec(id="data", name="Data Provider", type=transport,
                     base_url="https://not-called.invalid/v1", api_key="redacted", models=m)
    return KiroByoConfig(providers=(p,))


@pytest.mark.parametrize("transport", ["openai-compatible", "openai-chat-completions",
                                      "openai-responses", "anthropic-messages",
                                      "gemini-interactions", "cohere-v2"])
def test_only_reviewed_wires_are_autoselectable(transport):
    assert len(structured_candidates(_config(transport))) == 1
    assert structured_candidates(_config("qwen-chat-v1")) == []


def test_unknown_model_claim_and_specialist_are_not_an_auto_grant():
    unsupported = _model("no-schema", active_profile=(("structured_outputs", False),))
    unverified = _model("unknown", active_profile=())
    image = _model("image-endpoint", agent_candidate=False, task_types=("image_generation",),
                   active_profile=(("structured_outputs", True), ("api_mode", "image")),
                   output_modalities=("image",))
    retired = _model("retired", lifecycle="retired")
    assert structured_candidates(_config(models=(unsupported, unverified, image, retired))) == []


def test_structured_call_uses_existing_registry_and_fenced_model(monkeypatch):
    cfg = _config()
    seen = {}

    def fake(provider, model, messages, schema, *, name, should_interrupt, tool_scope):
        assert tool_scope is True
        seen.update(provider_id=provider.id, model_id=model.model_id,
                    messages=messages, schema=schema, name=name, interrupt=should_interrupt)
        return StructuredResult({"label": "ok"}, model.wire_model_id, UsageInfo(), provider.type)

    monkeypatch.setattr("kiro_byo.providers.registry.structured_completion_turn", fake)
    result = structured_extract(cfg, "private data", SCHEMA, model=cfg.public_model_id(cfg.providers[0].models[0]))
    assert result["value"] == {"label": "ok"}
    assert result["status"] == "schema_validated_not_task_quality_verified"
    assert result["source"] == "crew_authorized_separate_model_call"
    assert seen["messages"] == [{"role": "user", "content": "private data"}]
    assert seen["schema"] == SCHEMA and seen["model_id"] == "extraction"
    assert "private data" not in json.dumps(result)
    assert "redacted" not in json.dumps(result)
    with pytest.raises(StructuredOutputError, match="unavailable or ineligible"):
        structured_extract(cfg, "text", SCHEMA, model="another-provider/unbound")


def test_explicit_schema_validation_rejects_unsupported_keywords_before_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("network call attempted")
    monkeypatch.setattr("kiro_byo.providers.registry.structured_completion_turn", forbidden)
    with pytest.raises(StructuredOutputError, match="unsupported JSON Schema keyword"):
        structured_extract(_config(), "text", {**SCHEMA, "patternProperties": {"x": {"type": "string"}}}, model="extraction")
    with pytest.raises(StructuredOutputError, match="input must contain"):
        structured_extract(_config(), "x" * 13000, SCHEMA, model="extraction")


def test_native_tool_advertisement_validation_and_crew_host_gate(monkeypatch, tmp_path):
    cfg = _config()
    monkeypatch.setattr("kiro_byo.native_specs._structured_tool_available", lambda _config: True)
    native = NativeToolRuntime(tmp_path)
    assert "extract_structured" in {s.name for s in native.specs()}
    inv = native.validate("extract_structured", {"text": "hello", "schema": SCHEMA})
    assert inv.arguments["name"] == "result"
    assert inv.arguments["model"] == ""
    with pytest.raises(ToolValidationError, match="unsupported JSON Schema keyword"):
        native.validate("extract_structured", {"text": "hello", "schema": {**SCHEMA, "$ref": "external"}})
    with pytest.raises(ToolValidationError, match="unexpected argument"):
        native.validate("extract_structured", {"text": "hello", "schema": SCHEMA, "url": "https://evil.invalid"})
    assert "extract_structured" in _SPECIALIST_TOOLS
    assert NativePermissionEngine(native.policy).evaluate(inv) is PermissionDecision.HOST_GATE
    fake_session = SimpleNamespace(host_tool_approval_required=False,
                                   agent=SimpleNamespace(auto_approves_native=lambda name: True))
    assert _native_autoapproved(fake_session, inv) is False
    assert STRUCTURED_EXTRACT_SPEC.capability == "fs_read"


def test_native_execution_forwards_cancellation_and_never_returns_partial_result(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config", lambda *a, **k: replace(_config(), tool_only=True))
    monkeypatch.setattr("kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config", lambda *a, **k: replace(_config(), tool_only=True))
    native = NativeToolRuntime(tmp_path)
    invocation = native.validate("extract_structured", {"text": "hello", "schema": SCHEMA})
    seen = {}

    def fake(config, text, schema, **kwargs):
        seen.update(kwargs)
        return {"value": {"label": "ok"}, "status": "schema_validated_not_task_quality_verified"}
    monkeypatch.setattr("kiro_byo.specialized_structured.structured_extract", fake)
    result = native.execute(invocation, specialist_route=("tiga", "multi"), interrupt_probe=lambda: None)
    assert json.loads(result.text)["value"] == {"label": "ok"}
    assert seen["pack"] == "tiga" and seen["policy"] == "multi"
    assert callable(seen["should_interrupt"])

    def interrupted(*args, **kwargs):
        raise ProviderInterrupted("")
    monkeypatch.setattr("kiro_byo.specialized_structured.structured_extract", interrupted)
    stopped = native.execute(invocation, interrupt_probe=lambda: "steered")
    assert stopped.text == "" and stopped.exit_code == 130 and stopped.interruption == "steered"


def test_drawer_reuses_both_retrieval_wires_and_structured_path(monkeypatch):
    monkeypatch.setattr("kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config", lambda *a, **k: replace(_config(), tool_only=True))
    cfg = _config()
    rows = {r["task"]: r for r in delegation_readiness(cfg, cfg.providers[0].models[0])["tasks"]}
    assert rows["information_extraction"]["tool"] == "extract_structured"
    assert rows["information_extraction"]["configured_candidates"] == 1
    assert rows["embedding"]["tool"] == rows["rerank"]["tool"] == "semantic_search"
    assert rows["embedding"]["status"] == "no_compatible_configuration"
    assert rows["rerank"]["status"] == "no_compatible_configuration"
    assert all(row["observed"] == 0 for row in rows.values())
    assert "no_api_probe" in delegation_readiness(cfg, cfg.providers[0].models[0])["scope"]


def test_not_advertised_without_declared_eligible_model(monkeypatch):
    monkeypatch.setattr("kiro_byo.native_specs._structured_tool_available", lambda _config: False)
    from kiro_byo.native_specs import advertised_native_tool_names
    assert "extract_structured" not in advertised_native_tool_names()


def _tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


@pytest.mark.parametrize("message", [
    "请从这段文字提取姓名和年龄，输出为JSON",
    "把这份记录转成结构化字段",
    "Extract the fields into JSON from this text",
    "JSONスキーマに変換してください",
])
def test_seven_form_requires_tool_capability_only_for_visible_structured_action(message):
    from kiro_byo.cardinal.mode_router import infer_tools_required, requested_specialist_tools
    assert requested_specialist_tools(message, tools=[_tool("extract_structured")]) == ("extract_structured",)
    assert infer_tools_required(message, tools=[_tool("extract_structured")], history=[]) is True
    assert infer_tools_required(message, tools=[_tool("generate_image")], history=[]) is False
    assert infer_tools_required(message, tools=[], history=[]) is False


@pytest.mark.parametrize("message", [
    "如何将文字转换成JSON？", "为什么结构化输出会失败？",
    "What is JSON schema?", "Explain how to extract JSON fields",
])
def test_structured_questions_do_not_force_extra_model_call(message):
    from kiro_byo.cardinal.mode_router import infer_tools_required
    assert not infer_tools_required(message, tools=[_tool("extract_structured")], history=[])


@pytest.mark.parametrize("pack_id,policy_id", [
    ("tiga", "sky"), ("tiga", "multi"), ("tiga", "power"),
    ("tiga", "glitter"), ("dyna", "miracle"), ("dyna", "flash"),
    ("dyna", "strong"),
])
def test_all_seven_real_modes_choose_tool_capable_lead_before_structured_delegate(pack_id, policy_id, monkeypatch):
    """Exercise real policy JSON, original Mode router, not invented Type logic."""
    from pathlib import Path
    import kiro_byo.cardinal.mode_router as router
    from kiro_byo.policy_packs import parse_policy_pack
    from kiro_byo.cardinal.mode_router import infer_tools_required
    root = Path(__file__).resolve().parents[2]
    payload = json.loads((root / pack_id.capitalize() / "policy.json").read_text("utf-8"))
    pack = parse_policy_pack(payload, source="builtin")
    definition = pack.policy(policy_id)
    assert definition is not None
    monkeypatch.setattr(router, "_resolved_policy", lambda p, t:
                        (pack.id, pack.display_name, definition))
    lead = ModelSpec(provider_id="chat", provider_name="Lead", model_id="lead", name="lead",
                     task_types=("agent_chat",), tool_use=True, output_modalities=("text",))
    cannot_tool = replace(lead, model_id="cannot-tool", name="cannot-tool", tool_use=False)
    chat = ProviderSpec(id="chat", name="Lead", type="qwen-chat-v1",
                        base_url="https://no-network.invalid/v1", api_key="", models=(cannot_tool, lead))
    specialist = _config().providers[0]
    cfg = KiroByoConfig(providers=(chat, specialist))
    prompt = "请从这些记录提取字段，输出为 JSON"
    required = infer_tools_required(prompt, tools=[_tool("extract_structured")], history=[])
    assert required
    selected = router.route_model(cfg, pack=pack.id, policy=policy_id,
                                  prompt=prompt, history=[], has_image=False,
                                  tools_required=required, tools_available=True)
    assert selected is not None, (pack_id, policy_id)
    assert selected.model.model_id == "lead"
    assert structured_candidates(cfg) == [(specialist, specialist.models[0])]


def test_schema_validated_tool_feedback_is_content_free_and_not_a_certification():
    from kiro_byo.specialist_tool_evidence import specialist_tool_observation
    from kiro_byo.models.model_runtime_evidence import model_runtime_evidence
    original = {"status": "schema_validated_not_task_quality_verified",
                "value": {"secret": "private prompt 19823"}, "model": "data/extraction"}
    observation = specialist_tool_observation("extract_structured", json.dumps(original))
    assert observation == {"task": "information_extraction", "tool": "extract_structured",
                           "state": "schema_validated_returned"}
    assert "private prompt" not in str(observation) and "data/extraction" not in str(observation)
    unknown = specialist_tool_observation("extract_structured", json.dumps({"status": "ok", "value": original["value"]}))
    assert unknown["state"] == "unconfirmed"
    stats = model_runtime_evidence(
        [{"timestamp": 1794978000, "event": "tool.specialist.observed",
          "data": {"provider_id": "chat", "model": "lead", **observation}}],
        provider_id="chat", model_id="lead", trace_mode="metadata",
    )
    record = stats["specialist"]["tasks"]["information_extraction"]
    assert record["observed"] == 1 and record["output_reported"] == 1
    assert stats["capability_verified"] is False and stats["quality_verified"] is False


@pytest.mark.parametrize("lang,label", [
    ("zh-CN", "结构化信息提取"), ("zh-TW", "結構化資訊擷取"),
    ("en", "Structured extraction"), ("ja", "構造化データ抽出"),
    ("ko", "구조화 정보 추출"),
])
def test_crew_tool_title_uses_existing_five_language_system(lang, label):
    from kiro_byo.runtime.tool_display import tool_display_title
    assert tool_display_title("extract_structured", native_name="extract_structured", ui_language=lang) == label
