"""Cardinal System identity and legacy boundary regressions (offline only)."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import patch

from kiro_byo.runtime.turn_loop_types import MAX_PROVIDER_ROUNDS, _ProviderLoopState


def _loop_state():
    return _ProviderLoopState(
        provider=None, model=None, mode_fallbacks=[], relay=None,
        turn_effort="", turn_thinking="", turn_run_id="", turn_trace_id="",
    )


def test_cardinal_system_is_the_canonical_runtime_name_with_legacy_import():
    from kiro_byo.cardinal.system import Cardinal, CardinalSystem
    from kiro_byo.acp.acp_server import AcpServer

    assert Cardinal is CardinalSystem
    assert CardinalSystem.__name__ == "CardinalSystem"
    server = AcpServer()
    try:
        runtime = server._cardinal()
        assert type(runtime) is CardinalSystem
        assert runtime is server._cardinal()
        assert runtime is server._kiro_cardinal  # historical integration seam
    finally:
        server._executor.shutdown()


def test_cardinal_system_owns_the_existing_shared_budget_without_another_counter():
    from kiro_byo.cardinal.system import CardinalSystem, reserve_provider_round

    session = SimpleNamespace(state_lock=RLock(), cancel_event=Event())
    state = _loop_state()
    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(pool.map(
            lambda _: CardinalSystem.reserve_provider_round(session, state, keep_for_lead=True),
            range(MAX_PROVIDER_ROUNDS * 2),
        ))
    assert sum(accepted) == MAX_PROVIDER_ROUNDS - 1
    assert state.provider_rounds_total == state.turn_state.provider_rounds == MAX_PROVIDER_ROUNDS - 1
    assert reserve_provider_round(session, state)  # existing function still usable
    assert not CardinalSystem.reserve_provider_round(session, state)
    assert state.turn_state.provider_rounds == MAX_PROVIDER_ROUNDS
    session.cancel_event.set()
    assert not CardinalSystem.reserve_provider_round(session, _loop_state())


def test_cardinal_system_keeps_route_selection_local_and_crew_plan_owner():
    from kiro_byo.cardinal.system import CardinalSystem
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
    from kiro_byo.host.crew_session_options import CrewSessionOptions

    model = ModelSpec(provider_id="p", provider_name="Fixture", model_id="m", name="Model")
    provider = ProviderSpec(id="p", name="Fixture", type="openai-compatible",
                            base_url="https://fixture.invalid/v1", api_key="", models=(model,))
    config = KiroByoConfig(providers=(provider,), mode_pack="core", mode_type="auto")
    session = Session("s", ".", "fixture", host_options=CrewSessionOptions(
        crew_managed=True, confirmed=True, orchestration_role="conductor"))
    with patch("kiro_byo.secure_http.open_request", side_effect=AssertionError("unapproved provider request")) as network:
        decision = CardinalSystem.route(config, pack="core", policy="auto", prompt="hello", history=(), has_image=False,
                                        use_runtime_evidence=False)
        assert decision is not None
        plan = CardinalSystem.plan(session, decision)
        network.assert_not_called()
    assert plan.mode == "single_pass" and plan.worker is None and plan.post_stage is None
