from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from kiro_byo.cardinal import mode_router
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.paths import use_app_home
from kiro_byo.policy_packs import execution_policy_sha256




def test_cardinal_type_preparation_reads_one_coherent_session_snapshot():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.host.crew_session_options import CrewSessionOptions

    model = ModelSpec(provider_id="p", provider_name="Fixture", model_id="m", name="Model")
    provider = ProviderSpec(id="p", name="Fixture", type="openai-compatible",
                            base_url="https://fixture.invalid/v1", api_key="", models=(model,))
    config = KiroByoConfig(providers=(provider,), mode_pack="core", mode_type="auto")
    session = Session("s", ".", "fixture", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, orchestration_role="conductor"))
    decision = mode_router.route_model(config, prompt="你好", history=(), has_image=False,
                                       use_runtime_evidence=False)
    snapshots = []

    def snapshot(owner):
        snapshots.append(owner)
        return SimpleNamespace(messages=(), route_pins={})

    server = AcpServer()
    try:
        with patch.object(type(server._cardinal()), "snapshot", side_effect=snapshot), patch.object(
            type(server._cardinal()), "route", return_value=decision
        ):
            route = server._select_type_prompt_route(
                1, session.session_id, session, config, "你好", False,
                {"kind": "type", "source": "fixture"}, "auto",
            )
        assert snapshots == [session]
        assert route.execution_plan.mode == "single_pass"
        assert route.execution_plan.post_stage is None
        assert [item.role for item in route.execution_plan.agents] == ["lead"]
    finally:
        server._executor.shutdown()


def test_loading_a_legacy_catalog_for_routing_never_discovers_remote_models():
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.config import config_path

    data = {"providers": [{
        "id": "p", "name": "Fixture", "type": "openai-compatible",
        "base_url": "https://fixture.invalid/v1", "auto_discover_models": True,
        "metadata_schema_version": 2, "models": [{"id": "saved", "name": "Saved model"}],
    }]}
    with TemporaryDirectory() as scratch, use_app_home(scratch):
        path = config_path()
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        with patch("kiro_byo.models.discovery.discover_models", side_effect=AssertionError("network discovery during ACP")) as discover:
            config = AcpServer._config()
            discover.assert_not_called()
        assert [model.model_id for model in config.models] == ["saved"]
        assert json.loads(path.read_text(encoding="utf-8")) == data


def test_seven_forms_select_chat_and_specialist_models_without_provider_calls():
    from kiro_byo.cardinal.system import Cardinal
    from kiro_byo import specialist_router
    from kiro_byo.policy_packs import parse_policy_pack

    source = Path(__file__).resolve().parents[2]
    packs = {key: parse_policy_pack(json.loads(
        (source / name / "policy.json").read_text(encoding="utf-8")
    )) for key, name in (("tiga", "Tiga"), ("dyna", "Dyna"))}

    def chat(provider_id, *, tier, image=False):
        return ModelSpec(provider_id=provider_id, provider_name=provider_id, model_id="chat",
                         name="chat", task_types=("agent_chat",), tool_use=True,
                         input_modalities=("text", "image") if image else ("text",),
                         output_modalities=("text",), routing_tiers=(tier,),
                         effort_supported_levels=("low", "medium", "high"), reasoning_supported=True,
                         context_window=131072, agent_candidate=True)

    embedding = ModelSpec(provider_id="c", provider_name="c", model_id="embed", name="embed",
                          task_types=("embedding",), input_modalities=("text",),
                          output_modalities=("vector",), active_profile=(("api_mode", "embedding"),),
                          agent_candidate=False)
    providers = tuple(ProviderSpec(id=model.provider_id, name=model.provider_name,
                                   type="openai-compatible", api_key="",
                                   base_url=f"https://{model.provider_id}.invalid/v1", models=(model,))
                      for model in (chat("a", tier="fast"), chat("b", tier="strong", image=True), embedding))
    config = KiroByoConfig(providers=providers)
    prohibited = AssertionError("provider execution during selection")
    with TemporaryDirectory() as scratch, use_app_home(scratch), patch.object(
        mode_router, "get_policy_pack", side_effect=packs.get,
    ), patch.object(specialist_router, "get_policy_pack", side_effect=packs.get), patch(
        "kiro_byo.secure_http.open_request", side_effect=prohibited,
    ) as http, patch("kiro_byo.providers.registry.chat_completion_turn", side_effect=prohibited) as invoke:
        for pack in packs.values():
            for form in pack.policies:
                route = Cardinal.route(
                    config, pack=pack.id, policy=form.id, prompt="解释这个电路。", history=(),
                    has_image=True, tools_required=False, use_runtime_evidence=True,
                )
                assert route is not None and route.provider.id == "b"
                assert all(candidate.model is not embedding for candidate in route.candidates)
                worker = Cardinal.route_collaboration(
                    config, route.execution_intent, route.signals,
                    leader_provider=route.provider, leader_model=route.model,
                )
                assert worker is None
                picked_provider, picked_model, details = specialist_router.choose_task_specialist(
                    config, "embedding", pack=pack.id, policy=form.id,
                )
                assert picked_model is embedding and picked_provider.id == "c"
                assert details["execution_protocol"] == "openai_embeddings"
        complex_route = Cardinal.route(
            config, pack="tiga", policy="glitter",
            prompt="分头整理三份设计记录，比较取舍，并复核最终建议。",
            history=(), has_image=False, tools_required=True, tools_available=True,
            reasoning_effort="high",
        )
        assert complex_route is not None
        plan = Cardinal.plan(SimpleNamespace(), complex_route)
        assert plan.worker is not None and plan.post_stage is not None
        teammate = Cardinal.route_collaboration(
            config, complex_route.execution_intent, complex_route.signals,
            leader_provider=complex_route.provider, leader_model=complex_route.model,
        )
        assert teammate is not None and teammate.provider.id != complex_route.provider.id
        http.assert_not_called()
        invoke.assert_not_called()
