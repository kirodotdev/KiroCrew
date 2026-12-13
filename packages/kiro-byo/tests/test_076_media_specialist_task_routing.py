"""Frozen mixed Agent/specialist turns. Synthetic only, no provider calls or approvals."""
from dataclasses import replace

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.mode_router import infer_tools_required, route_model
from kiro_byo.models.model_delegation_readiness import delegation_readiness
from kiro_byo.specialist_router import specialist_candidates
from kiro_byo.providers.feature_contracts import feature_contracts
from kiro_byo.providers.registry import _ADAPTERS


def tool(name):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


@pytest.mark.parametrize(("message", "tool_name"), [
    ("帮我画一张猫咪插画", "generate_image"),
    ("给我画画，画只猫", "generate_image"),
    ("画一只猫", "generate_image"),
    ("请制作一张封面图", "generate_image"),
    ("Draw a cat", "generate_image"),
    ("猫の絵を描いてください", "generate_image"),
    ("给我制作一个四秒视频", "video_task"),
    ("生成8秒短视频", "video_task"),
    ("Generate a video of a cat", "video_task"),
    ("请把这段文字朗读出来", "synthesize_speech"),
    ("把这句话转成语音", "synthesize_speech"),
    ("请把音频转录为文字", "transcribe_audio"),
    ("Please transcribe this audio", "transcribe_audio"),
])
def test_explicit_media_action_requires_matching_visible_tool(message, tool_name):
    assert infer_tools_required(message, tools=[tool(tool_name)], history=[]) is True
    assert infer_tools_required(message, tools=[tool("web_search")], history=[]) is False
    assert infer_tools_required(message, tools=[], history=[]) is False


@pytest.mark.parametrize("message", [
    "视频生成的原理是什么？", "如何制作视频？", "为什么图片生成模型很贵？",
    "请介绍绘画模型的工作原理", "How do I generate a video?",
    "Explain how to draw a cat", "帮我分析这段视频", "请总结这张图片",
])
def test_questions_and_understanding_are_not_paid_media_actions(message):
    assert infer_tools_required(message, tools=[tool("generate_image"), tool("video_task")], history=[]) is False


def test_background_crew_context_does_not_trigger_image_call():
    prompt = ("[SESSION CONTEXT — background reference only, NOT a task to act on.]\n"
              "[USER PROFILE]\n我喜欢生成图片和制作视频。\n[END OF SESSION CONTEXT]\n"
              "[CURRENT USER REQUEST — respond to this]\n你好")
    assert not infer_tools_required(prompt, tools=[tool("generate_image"), tool("video_task")], history=[])


def _model(mid, **kw):
    return ModelSpec(provider_id="p", provider_name="Relay", model_id=mid, name=mid,
                     task_types=("agent_chat",), output_modalities=("text",), **kw)


def test_chat_lead_needs_tools_but_specialist_is_not_a_chat_lead():
    unsupported = _model("unavailable-tools", tool_use=False)
    leader = _model("agent-tools", tool_use=True)
    image = replace(_model("img"), task_types=("image_generation",), agent_candidate=False,
                    input_modalities=("text",), output_modalities=("image",),
                    active_profile=(("api_mode", "image"),))
    provider = ProviderSpec(id="p", name="Relay", type="openai-compatible",
                            base_url="https://relay.invalid/v1", api_key="", models=(unsupported, leader, image))
    config = KiroByoConfig(providers=(provider,))
    required = infer_tools_required("帮我画一张猫咪插画", tools=[tool("generate_image")], history=[])
    decision = route_model(config, prompt="帮我画一张猫咪插画", history=[], has_image=False,
                           tools_required=required, tools_available=True)
    assert decision is not None and decision.signals.tools_required
    assert decision.model.model_id == "agent-tools"
    assert "img" not in [row.model.model_id for row in decision.candidates]
    assert specialist_candidates(config, "image_generation") == [(provider, image)]
    readiness = delegation_readiness(replace(config, tool_only=True), leader)
    row = next(x for x in readiness["tasks"] if x["task"] == "image_generation")
    assert row["configured_candidates"] == 1 and row["status"] == "configured_not_verified"


def test_installed_encoder_is_never_proof_of_deployment_or_schema_support():
    m = _model("agent-tools", tool_use=True, active_profile=(("structured_outputs", True),))
    contract = feature_contracts("openai-compatible", m)
    assert contract["tool_calling"]["state"] == "encodable"
    # The opt-in schema encoder now serializes this wire, but a generic relay
    # and an asserted model capability are still not live API verification.
    assert contract["structured_output"]["state"] == "encodable"
    assert not contract["structured_output"]["deployment_verified"]
    assert not contract["tool_calling"]["deployment_verified"]

@pytest.mark.parametrize("pack_id, policy_id", [
    ("tiga", "sky"), ("tiga", "multi"), ("tiga", "power"),
    ("tiga", "glitter"), ("dyna", "miracle"), ("dyna", "flash"),
    ("dyna", "strong"),
])
def test_actual_seven_policies_preserve_specialist_boundary(pack_id, policy_id, monkeypatch):
    """Use the real unchanged optional policy JSON, not a fictional second router."""
    import json
    from pathlib import Path
    import kiro_byo.cardinal.mode_router as router
    from kiro_byo.policy_packs import parse_policy_pack
    root = Path(__file__).resolve().parents[2]
    payload = json.loads((root / pack_id.capitalize() / "policy.json").read_text('utf-8'))
    pack = parse_policy_pack(payload, source="builtin")
    definition = pack.policy(policy_id)
    assert definition is not None
    monkeypatch.setattr(router, "_resolved_policy", lambda requested_pack, requested_type:
                        (pack.id, pack.display_name, definition))
    leader = _model("agent-tools", tool_use=True)
    disabled = _model("unavailable-tools", tool_use=False)
    image = replace(_model("img"), agent_candidate=False, task_types=("image_generation",),
                    input_modalities=("text",), output_modalities=("image",),
                    active_profile=(("api_mode", "image"),))
    provider = ProviderSpec(id="p", name="Relay", type="openai-compatible",
                            base_url="https://relay.invalid/v1", api_key="", models=(disabled, leader, image))
    config = KiroByoConfig(providers=(provider,), mode_pack="core")
    decision = router.route_model(config, pack=pack.id, policy=policy_id,
                                  prompt="帮我画一张猫咪插画", history=[], has_image=False,
                                  tools_required=True, tools_available=True)
    assert decision is not None, f"{pack_id}:{policy_id}"
    assert decision.model.model_id == "agent-tools", f"{pack_id}:{policy_id}"
    assert not any(row.model.model_id == "img" for row in decision.execution_fallbacks)

@pytest.mark.parametrize("chat_transport", sorted(_ADAPTERS))
def test_19_chat_transports_can_lead_separate_compatible_specialist(chat_transport):
    """Transport/agent role is independent from a different provider's image endpoint."""
    from kiro_byo.providers.feature_contracts import feature_contracts
    lead = replace(_model("non_vendor_specific-chat", tool_use=True), provider_id="chat")
    p_chat = ProviderSpec(id="chat", name="Any Chat", type=chat_transport,
                          base_url="https://chat.invalid/v1", api_key="", models=(lead,))
    image = replace(_model("image-endpoint"), provider_id="media", task_types=("image_generation",),
                    output_modalities=("image",), input_modalities=("text",), agent_candidate=False,
                    active_profile=(("api_mode", "image"),))
    p_media = ProviderSpec(id="media", name="Media", type="openai-compatible",
                           base_url="https://media.invalid/v1", api_key="", models=(image,))
    config = KiroByoConfig(providers=(p_chat, p_media))
    assert feature_contracts(chat_transport, lead)["tool_calling"]["state"] == "encodable"
    decision = route_model(config, prompt="帮我画一张插画", history=[], has_image=False,
                           tools_required=infer_tools_required("帮我画一张插画", tools=[tool("generate_image")]),
                           tools_available=True)
    assert decision is not None
    assert decision.provider.id == "chat" and decision.model.model_id == lead.model_id
    assert specialist_candidates(config, "image_generation") == [(p_media, image)]


def test_route_trace_only_records_bounded_task_classes_not_private_media_prompt():
    from kiro_byo.diagnostics.routing_events import selected_route_event_data
    from kiro_byo.cardinal.mode_router import build_execution_plan
    from kiro_byo.runtime.agent_runtime import ExecutionPlan
    secret = "用户私人照片描述 9A20F28ZZ"
    leader = _model("agent-tools", tool_use=True)
    p = ProviderSpec(id="p", name="Relay", type="openai-compatible",
                     base_url="https://chat.invalid/v1", api_key="", models=(leader,))
    decision = route_model(KiroByoConfig(providers=(p,)), prompt=f"帮我画一张插画，{secret}",
                           history=[], has_image=False, tools_required=True, tools_available=True)
    assert decision is not None
    payload = selected_route_event_data(
        requested_model="mode:tiga:multi", selection={"kind": "mode"}, decision=decision,
        execution_plan=build_execution_plan(decision), review_target=None,
        provider=decision.provider, model=decision.model)
    labels = payload["signals"]["task_intents"]
    assert "image_generation" in labels
    assert secret not in str(payload)
    assert payload["signals"]["tools_required"] is True
