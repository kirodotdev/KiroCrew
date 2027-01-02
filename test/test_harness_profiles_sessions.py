"""A harness profile id answers as its base at every selection gate, and a session
started on it runs its base with the profile's ``CLAUDE_CONFIG_DIR``.

The gates are ``resolve_selected_backend`` (H3/H4), ``CrewBackendPin.resolve``
(H17) and the spawn check ``_requested_backend``. The factory is driven through
the real ``create_provider_factory`` with a stub ``build_acp_provider``.
"""

from __future__ import annotations

import itertools
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.agent_sdk import backends
from kiro_crew.agent_sdk import harness_profiles as hp
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

MEMBER_ID = "atlas-0123456789ab"
DM_KEY = f"dashboard:member-{MEMBER_ID}"


@pytest.fixture
def selectable(monkeypatch: pytest.MonkeyPatch):
    current = {"kas", "claude", "codex"}
    monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset(current))
    return current


@pytest.fixture
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selectable) -> str:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return str(tmp_path / "claude-work")


@pytest.fixture
def profiles(work_dir: str, tmp_path: Path) -> None:
    table = {
        "claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": work_dir}},
        "claude-home": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": str(tmp_path / "h")}},
    }
    hp.install(hp.parse_harness_profiles(table))


def _bot_cfg(pin: str) -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(member_acp_backend="kas", acp_backend="kas", kas_bundle=False),
        agents={
            "atlas": KiroCrewAgentConfig(member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=pin)
        },
    )


# ── The gates ────────────────────────────────────────────────────────────────


def test_the_selection_gate_answers_the_base_and_degrades_with_it(profiles, selectable):
    resolve = backends.resolve_selected_backend
    assert resolve("claude-work") == "claude"
    # Not installed: an unknown value like any other, never the base.
    assert resolve("claude-gone") == resolve("no-such-harness") != "claude"
    selectable.discard("claude")
    assert resolve("claude-work") == resolve("claude") != "claude"


def test_a_bot_pin_starts_on_its_base_and_refuses_with_it(profiles, selectable):
    from kiro_crew.crewmate_harness import (
        CrewmateHarnessUnavailable,
        crewmate_backend_pin,
        display_stored_harness,
        harness_for_query,
    )

    pin = crewmate_backend_pin(_bot_cfg("claude-work"), DM_KEY)
    assert (pin.backend, pin.stored) == ("claude", "claude-work")
    assert display_stored_harness("claude-work") == "claude-work"
    assert harness_for_query("claude-work") == "claude"
    with pytest.raises(CrewmateHarnessUnavailable):
        crewmate_backend_pin(_bot_cfg("claude-gone"), DM_KEY)
    selectable.discard("claude")
    with pytest.raises(CrewmateHarnessUnavailable):
        crewmate_backend_pin(_bot_cfg("claude-work"), DM_KEY)


def test_a_profile_is_a_worker_harness_exactly_when_its_base_is(profiles, selectable):
    """The Bot picker warns on a pick missing from ``worker_harnesses``."""
    from kiro_crew.crewmate_harness import worker_harnesses

    cfg = _bot_cfg("")
    assert {"claude", "claude-work", "claude-home"} <= set(worker_harnesses(cfg))
    selectable.discard("claude")
    assert not {"claude", "claude-work", "claude-home"} & set(worker_harnesses(cfg))


@pytest.fixture
def installs(monkeypatch: pytest.MonkeyPatch):
    """The spawn check's view: Claude, Codex and KAS are selectable; Codex is missing."""
    from kiro_crew import acp_backends
    from kiro_crew.agent_sdk import backend_install
    from kiro_crew.agent_sdk.backend_install import INSTALLED, MISSING, BackendInstallState

    state = {"claude": INSTALLED, "codex": MISSING, "kas": INSTALLED}
    monkeypatch.setattr(acp_backends, "selectable_backend_values", lambda: sorted(state))
    monkeypatch.setattr(
        backend_install,
        "probe_backend",
        lambda b: BackendInstallState(
            b, b, state[b], missing_components=("x",) if state[b] == MISSING else ()
        ),
    )
    return state


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory")
async def test_the_spawn_check_judges_a_profile_as_its_base(profiles, installs):
    from kiro_crew.agent_sdk.backend_install import MISSING
    from kiro_crew.dashboard.handlers.messaging import _requested_backend

    assert await _requested_backend("claude-work") == ("claude-work", None, None)
    _b, _f, refusal = await _requested_backend("claude-gone")
    body = json.loads(refusal.body)
    assert body["code"] == "unknown_backend"
    assert body["backends"] == ["claude", "claude-home", "claude-work", "kas"]
    installs["claude"] = MISSING
    backend, _f, refusal = await _requested_backend("claude-work")
    body = json.loads(refusal.body)
    assert backend is None and body["code"] == "backend_not_installed"
    # A profile never fails over to another vendor.
    assert body["failover_chain"] == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("healthy_host_memory")
async def test_spawn_run_records_the_profile_on_the_run(profiles, installs, monkeypatch):
    from kiro_crew.dashboard.handlers import messaging

    async def _persistent(*_a):
        return "persistent"

    async def _json() -> dict:
        return {"task": "x", "parent_session": "dashboard:w", "backend": "claude-work"}

    monkeypatch.setattr(messaging, "_spawn_request_memory_mode", _persistent)
    mgr = MagicMock()
    mgr.spawn.return_value = SimpleNamespace(id="a1", done=False, error="")
    mgr.max_concurrent = 4
    state = SimpleNamespace(
        subagents=mgr,
        conversation_log=MagicMock(),
        _slots={},
        sessions=SimpleNamespace(get_agent_selection=lambda key: ("template", "")),
    )
    request = MagicMock(app={"state": state}, headers={}, json=_json)
    response = await messaging.api_spawn(request)
    assert response.status == 200, response.text
    assert mgr.spawn.call_args.kwargs["backend"] == "claude-work"


def test_with_no_profile_every_selection_answer_is_mains(selectable):
    from kiro_crew.crewmate_harness import CrewBackendPin
    from kiro_crew.members import select_provider_backend, select_provider_choice

    hp._reset_for_tests()
    hp.install({})
    pins = [None, CrewBackendPin("atlas", "claude").checked()]
    overrides = [None, "", "kas", "claude", "codex", "nonesuch", "kiro"]
    for key, member, default, override, pin in itertools.product(
        ["dashboard:x", DM_KEY], ["kas", "claude"], ["kas", "claude"], overrides, pins
    ):
        choice = select_provider_choice(
            key, member, default, override, crew_backend=pin, configured_profile=default
        )
        assert choice.profile == ""
        assert choice.backend == select_provider_backend(
            key, member, default, override, crew_backend=pin
        )


# ── The provider factory ─────────────────────────────────────────────────────


def _load(work_dir: str, **agent: str) -> KiroCrewConfig:
    """A config loaded from disk, as the gateway loads it, naming one profile."""
    from kiro_crew.config.loader_locations import config_path

    table = {"claude-work": {"base": "claude", "env": {"CLAUDE_CONFIG_DIR": work_dir}}}
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {**agent, "harness_profiles": table}}), encoding="utf-8")
    return KiroCrewConfig.load()


@pytest.mark.parametrize(
    "default, call, expected_env",
    [
        pytest.param("claude-work", {}, {"CLAUDE_CONFIG_DIR": "DIR"}, id="default_and_pool_fill"),
        pytest.param(
            "claude-work",
            {"extra_env": {"A": "1", "CLAUDE_CONFIG_DIR": "/elsewhere"}},
            {"A": "1", "CLAUDE_CONFIG_DIR": "DIR"},
            id="profile_wins_over_caller",
        ),
        pytest.param(
            "kas", {"backend_override": "claude-work"}, {"CLAUDE_CONFIG_DIR": "DIR"}, id="override"
        ),
        pytest.param("claude-work", {"backend_override": "claude"}, None, id="base_override"),
        pytest.param(
            "kas",
            {"session_key": DM_KEY, "agent": "atlas"},
            {"CLAUDE_CONFIG_DIR": "DIR"},
            id="bot_pin",
        ),
        pytest.param("claude", {}, None, id="no_profile"),
    ],
)
def test_the_factory_starts_the_base_with_the_profile_directory(
    work_dir, monkeypatch, default, call, expected_env
):
    from kiro_crew.agent_sdk.drivers import acp

    cfg = _load(work_dir, acp_backend=default)
    cfg.agents["atlas"] = KiroCrewAgentConfig(
        member_id=MEMBER_ID, kiro_agent="atlas", acp_backend="claude-work"
    )
    built: list[dict] = []
    monkeypatch.setattr(acp, "build_acp_provider", lambda **kw: built.append(kw) or kw)
    cfg.create_provider_factory()(**call)
    assert built[0]["acp_backend"] == "claude"
    if expected_env is not None:
        expected_env = {k: work_dir if v == "DIR" else v for k, v in expected_env.items()}
    assert (built[0]["extra_env"] or None) == expected_env


def test_a_stored_profile_id_reads_back_as_written(work_dir):
    from kiro_crew.config.loader_locations import config_path

    cfg = _load(work_dir, acp_backend="claude-work")
    assert cfg.agent.acp_backend == "claude"
    assert cfg.to_dict()["agent"]["acp_backend"] == "claude-work"
    cfg.save()
    assert json.loads(config_path().read_text())["agent"]["acp_backend"] == "claude-work"


@pytest.mark.parametrize(
    "stored, base",
    [
        pytest.param("claude-work", "claude", id="profile"),
        pytest.param("claude", "claude", id="no_profile"),
        pytest.param("kas", "kas", id="another_harness"),
    ],
)
def test_the_config_response_names_the_base_beside_the_stored_choice(work_dir, stored, base):
    """``acp_backend`` round-trips the choice; ``acp_backend_base`` is what the dashboard compares."""
    from kiro_crew.dashboard.handlers.core_config_view import _config_body

    agent = _config_body(_load(work_dir, acp_backend=stored))["agent"]
    assert (agent["acp_backend"], agent["acp_backend_base"]) == (stored, base)


def test_the_member_field_reads_a_profile_id_as_no_choice(work_dir):
    from kiro_crew.config.loader_builders import MEMBER_BACKEND_INHERITED_ATTR

    cfg = _load(work_dir, acp_backend="kas", member_acp_backend="claude-work")
    assert cfg.agent.member_acp_backend != "claude"
    # The same answer for the inheritance flag, so the Bot's KAS fallback still applies.
    assert getattr(cfg.agent, MEMBER_BACKEND_INHERITED_ATTR) is True


@pytest.mark.parametrize(
    "member, expected_env",
    [
        pytest.param(None, "DIR", id="inherited_carries_the_profile"),
        pytest.param("claude", None, id="explicit_base_stays_the_base"),
    ],
)
def test_an_unpinned_bot_follows_the_default_profile_only_when_inherited(
    work_dir, monkeypatch, member, expected_env
):
    from kiro_crew.agent_sdk.drivers import acp

    agent = {"acp_backend": "claude-work"}
    if member is not None:
        agent["member_acp_backend"] = member
    cfg = _load(work_dir, **agent)
    built: list[dict] = []
    monkeypatch.setattr(acp, "build_acp_provider", lambda **kw: built.append(kw) or kw)
    cfg.create_provider_factory()(session_key=DM_KEY)
    assert built[0]["acp_backend"] == "claude"
    env = built[0]["extra_env"] or None
    assert env == ({"CLAUDE_CONFIG_DIR": work_dir} if expected_env else None)


@pytest.mark.parametrize(
    "member, expected",
    [
        pytest.param(
            None, ("claude-work", "settings", "claude-work"), id="inherited_names_the_profile"
        ),
        pytest.param(
            "claude", ("claude", "legacy", "claude-work"), id="explicit_base_stays_the_base"
        ),
    ],
)
def test_the_bot_readout_names_the_profile_a_bot_inherits(work_dir, member, expected):
    """What Inherited gives reads as the sign-in it runs on, not the base's name."""
    from kiro_crew.crewmate_harness import inherited_harness_source

    agent = {"acp_backend": "claude-work"}
    if member is not None:
        agent["member_acp_backend"] = member
    source = inherited_harness_source(_load(work_dir, **agent))
    assert (source.harness, source.source, source.settings_harness) == expected


def test_two_sign_ins_never_share_a_chat_runtime():
    from kiro_crew.acp.chat_runtime_sharing import ChatRuntimeKey

    def key(extra_env: dict[str, str] | None) -> object:
        return ChatRuntimeKey.build(
            work_dir="/w",
            agent="kirocrew",
            sandbox_mode="",
            extra_env=extra_env,
            acp_backend="claude",
            tool_search=None,
            memory_mode="",
            mcp_gateway_overlay=None,
            mcp_gateway_socket=None,
        )

    keys = [key(None), key({"CLAUDE_CONFIG_DIR": "/p/a"}), key({"CLAUDE_CONFIG_DIR": "/p/b"})]
    assert all(a != b for a, b in itertools.combinations(keys, 2))
    assert key({"CLAUDE_CONFIG_DIR": "/p/a"}) == keys[1]


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"agent": {"acp_backend": "claude-work"}}, id="main_choice"),
        pytest.param(
            {"agent": {"acp_backend": "kas"}, "knowledge": {"extraction_backend": "claude-work"}},
            id="extraction_pick",
        ),
    ],
)
def test_the_knowledge_pool_never_runs_a_profile_on_its_base(
    profiles, config, caplog: pytest.LogCaptureFixture
):
    """The pool spawns its own client with no profile env, so a profile reads as no choice."""
    from kiro_crew.knowledge import llm_pool

    with caplog.at_level(logging.WARNING, logger=llm_pool.__name__):
        try:
            landed = llm_pool._get_acp_backend(config, pick_key="extraction_backend")
        except llm_pool.KnowledgeHarnessUnavailable:
            landed = None
    assert landed != "claude"
    assert any("claude-work" in r.getMessage() for r in caplog.records)


def test_an_ignored_extraction_profile_runs_where_no_pick_runs(profiles):
    """A profile pick is no choice: the configured default harness, not the pool's floor."""
    from kiro_crew.knowledge import extraction_backend, llm_pool

    unset = {"agent": {"acp_backend": "claude"}}
    picked = {**unset, "knowledge": {"extraction_backend": "claude-work"}}
    assert llm_pool._get_acp_backend(unset, pick_key="extraction_backend") == "claude"
    assert llm_pool._get_acp_backend(picked, pick_key="extraction_backend") == "claude"
    assert extraction_backend.runs_on("claude-work") is None


@pytest.mark.parametrize(
    "pin, live_env, reset",
    [
        pytest.param("claude-home", {"CLAUDE_CONFIG_DIR": "DIR"}, True, id="profile_to_profile"),
        pytest.param("claude", {"CLAUDE_CONFIG_DIR": "DIR"}, True, id="profile_to_base"),
        pytest.param("claude-work", {}, True, id="base_to_profile"),
        pytest.param("claude-work", {"CLAUDE_CONFIG_DIR": "DIR"}, False, id="unchanged"),
        pytest.param("claude", {"A": "1"}, False, id="base_unchanged"),
    ],
)
def test_a_bot_pin_moved_between_sign_ins_resets_its_live_chat(
    profiles, work_dir, tmp_path, pin, live_env, reset
):
    from chat_test_helpers import _make_state

    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.dashboard.chat_runner import _live_session_off_slot_backend

    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = "kas"
    cfg.agent.member_acp_backend = "kas"
    cfg.agents["atlas"] = KiroCrewAgentConfig(
        member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=pin
    )
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(f"member-{MEMBER_ID}", agent="atlas", mode="member")
    env = {k: work_dir if v == "DIR" else v for k, v in live_env.items()}
    client = SimpleNamespace(_extra_env=env)
    provider = SimpleNamespace(capabilities=capabilities_for("claude"), _client=client)
    state.sessions = SimpleNamespace(get_provider=lambda key: provider, _cfg=cfg, _factory_cfg=cfg)

    assert _live_session_off_slot_backend(state, slot) is reset
