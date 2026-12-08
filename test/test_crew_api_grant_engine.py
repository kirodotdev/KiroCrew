"""A local grant's session runs nothing unasked on the engine, or does not start.

Each test binds the session key the way
``chat_turn.turn_admission`` binds it before the claim, or stamps the grant's claim on
a slot the way ``crew_api_auth`` stamps it on a request. The turn harness is the one
``test_crew_api_app_turn.py`` uses.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, Mock, patch

import pytest
from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _settle, _slot

from kiro_crew.acp import kas_grant_batch
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.kas_permissions import (
    CREW_ANSWERED_COMMANDS_KEY,
    CREW_ONLY_ENTRY_KEYS,
    CREW_SHELL_ALLOWLIST_KEY,
    CREW_SPEC_DENIES_KEY,
    CREW_WRITE_ALLOWLIST_KEY,
    HOOK_GATEABLE_CAPABILITIES,
    META_CAPABILITY_EXPANSION,
    is_unparseable_shell_guard,
    unprompted_capabilities,
)
from kiro_crew.acp.session_handle import AcpAgentUnavailable
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.apps import agent_launch
from kiro_crew.dashboard import chat_runner, crew_api_auth
from kiro_crew.dashboard import crew_api_grant_engine as engine
from kiro_crew.dashboard.chat_utils import effective_session_key

CLAIM = f"{crew_api_auth.APP_CREDENTIAL_APP_PREFIX}grt_0123456789abcdef"
AGENT = "kirocrew-mate-conductor"
GRANT_KEY = "dashboard:resp-grant"
OWNER_KEY = "dashboard:resp-owner"
#: A Bot's spec as the shared conductor file pre-approves: Crew's own server whole,
#: one server verb by ``autoApprove``, a shell pattern, and a lifecycle hook.
SPEC = {
    "name": AGENT,
    "description": "The agent a Bot chats on.",
    "tools": ["@kirocrew-core", "execute_bash", "fs_read"],
    "allowedTools": [
        "@kirocrew-core/send_message",
        "@kirocrew-core/send_notification",
        "@kirocrew-core/memory_recall",
        "fs_read",
    ],
    "mcpServers": {
        "kirocrew-core": {"command": "unused-test-mcp", "autoApprove": ["learn_add"]},
    },
    "toolsSettings": {"execute_bash": {"allowedCommands": ["ls *"]}},
    "includeMcpJson": True,
    "hooks": {"agentSpawn": [{"command": "true"}]},
}


def _project(session_key: str) -> list[dict]:
    """The batch KAS is sent for *session_key*: the projection, then the step ``acp.harness.kas`` ends on."""
    entry = to_client_custom_agent(AGENT, SPEC, "prompt", session_key=session_key, crew_panel=True)
    return kas_grant_batch.batch_for_session([entry], AGENT, session_key)


def _allowed(batch: list[dict]) -> str:
    """Every ``allow`` rule of *batch*, as text to look a tool's name up in."""
    rules = [r for e in batch for r in (e.get("permissions") or {}).get("rules", [])]
    return json.dumps([r for r in rules if r.get("effect") == "allow"])


def _unscoped_asks(entry: dict) -> set[str]:
    """The capabilities *entry* asks on for every call."""
    return {
        r["capability"]
        for r in entry["permissions"]["rules"]
        if r["effect"] == "ask" and not r.get("match") and not r.get("exclude")
    }


# -- which engine ------------------------------------------------------------------


def test_only_kas_may_run_a_grants_session():
    assert engine.engine_refusal(ACP_BACKEND_KAS) == ""
    for backend in (ACP_BACKEND_KIRO, ACP_BACKEND_CLAUDE, None, "an-engine-added-later"):
        assert engine.engine_refusal(backend), backend


# -- the engine's own rule files ---------------------------------------------------


@pytest.fixture
def kiro_home(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.paths.kiro_home", lambda: tmp_path)
    (tmp_path / "settings").mkdir()
    return tmp_path


def test_no_rule_file_rules_nothing_out(kiro_home):
    assert engine.rule_file_refusal() == ""


@pytest.mark.parametrize(
    ("name", "text", "refused"),
    [
        ("permissions.yaml", "rules:\n  - capability: mcp\n    effect: allow\n", True),
        ("permissions.json", '{"rules": [{"capability": "mcp", "effect": "allow"}]}', True),
        ("permissions.yaml", "rules:\n  - capability: shell\n    effect: ask\n", False),
        ("permissions.yaml", "rules:\n  - capability: shell\n    effect: deny\n", False),
        ("permissions.yaml", "workspaceTrusted: true\n", False),
        ("permissions.yaml", "   \n", False),
        ("permissions.yaml", "rules: [unclosed\n", True),
        ("permissions.json", "{not json", True),
        ("permissions.yaml", "rules: everything\n", True),
        ("permissions.yaml", "rules:\n  - allow-all\n", True),
    ],
)
def test_a_rule_file_is_judged_by_what_it_would_let_run(kiro_home, name, text, refused):
    (kiro_home / "settings" / name).write_text(text, encoding="utf-8")

    reason = engine.rule_file_refusal()

    assert bool(reason) is refused
    if refused:
        assert name in reason


def test_a_workspace_rule_file_counts_too(kiro_home):
    bucket = kiro_home / "workspace-roots" / "0f3a"
    bucket.mkdir(parents=True)
    (bucket / "permissions.yaml").write_text(
        "rules:\n  - capability: shell\n    effect: allow\n", encoding="utf-8"
    )

    assert "0f3a" in engine.rule_file_refusal()


def test_a_workspace_roots_folder_that_cannot_be_listed_refuses(kiro_home, monkeypatch):
    roots = kiro_home / "workspace-roots"
    (roots / "0f3a").mkdir(parents=True)
    real_iterdir = type(roots).iterdir

    def iterdir(self):
        if self == roots:
            raise PermissionError(13, "Permission denied", str(self))
        return real_iterdir(self)

    monkeypatch.setattr(type(roots), "iterdir", iterdir)

    assert "workspace-roots could not be read" in engine.rule_file_refusal()


def test_a_rule_file_that_cannot_be_stated_refuses(kiro_home, monkeypatch):
    bucket = kiro_home / "workspace-roots" / "0f3a"
    bucket.mkdir(parents=True)
    hidden = bucket / "permissions.yaml"
    real_stat = type(hidden).stat

    def stat(self, *args, **kwargs):
        if self == hidden:
            raise PermissionError(13, "Permission denied", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(type(hidden), "stat", stat)

    reason = engine.rule_file_refusal()

    assert "0f3a" in reason and "could not be read" in reason


# -- what the engine is told -------------------------------------------------------


def test_the_owners_session_is_projected_as_written():
    """The control, and what must not change: an unbound key gets the spec's grants."""
    batch = [{"id": AGENT, "permissions": {"rules": [{"capability": "all", "effect": "allow"}]}}]
    assert kas_grant_batch.batch_for_session(batch, AGENT, OWNER_KEY) is batch

    allowed = _allowed(_project(OWNER_KEY))

    assert "send_message" in allowed and "send_notification" in allowed
    assert OWNER_KEY not in engine._held_sessions


def test_a_grants_session_is_told_to_run_nothing_unasked():
    engine.bind_grant_session(GRANT_KEY)

    batch = _project(GRANT_KEY)

    assert _allowed(batch) == "[]"
    assert kas_grant_batch.allowing_entries(batch) == []
    # The agent is still the Bot's: its name, its tools and its servers.
    owners = _project(OWNER_KEY)[0]
    assert batch[0]["id"] == AGENT
    assert batch[0]["tools"] == owners["tools"]
    assert sorted(batch[0]["mcpServers"]) == sorted(owners["mcpServers"])
    assert GRANT_KEY in engine._held_sessions


def test_an_agent_the_batch_adds_is_held_to_asking_too():
    """A sub-agent target, or a grant the projection adds for a Bot's chat."""
    engine.bind_grant_session(GRANT_KEY)
    target = {
        "id": "helper",
        "permissions": {
            "rules": [
                {"capability": "shell", "effect": "allow"},
                {"capability": "mcp", "match": ["x/*"], "effect": "deny"},
                {"capability": "fs_write", "effect": "ask"},
            ]
        },
        CREW_ANSWERED_COMMANDS_KEY: ["ls *"],
        # What the spec refuses: its deny list, and the lists its shell and its
        # write tool refuse everything outside of.
        CREW_SPEC_DENIES_KEY: ["rm *"],
        CREW_SHELL_ALLOWLIST_KEY: ["echo .*"],
        CREW_WRITE_ALLOWLIST_KEY: ["out/**"],
    }

    (held,) = kas_grant_batch.batch_for_session([target], AGENT, GRANT_KEY)

    rules = held["permissions"]["rules"]
    assert rules[:2] == target["permissions"]["rules"][1:]
    assert not [r for r in rules if r["effect"] == "allow"]
    # ``fs_write`` already asks; every other capability gets its own.
    assert _unscoped_asks(held) == set(META_CAPABILITY_EXPANSION["all"])
    assert sum(r == {"capability": "fs_write", "effect": "ask"} for r in rules) == 1
    assert CREW_ANSWERED_COMMANDS_KEY not in held
    assert held[CREW_SPEC_DENIES_KEY] == ["rm *"]
    assert held[CREW_SHELL_ALLOWLIST_KEY] == ["echo .*"]
    assert held[CREW_WRITE_ALLOWLIST_KEY] == ["out/**"]
    assert kas_grant_batch.allowing_entries([held]) == []
    assert CREW_ANSWERED_COMMANDS_KEY in target  # the input is not changed


def test_an_entry_with_no_rule_is_told_to_ask_on_every_capability():
    """No rule is not "every call asks": a KAS default decides a read by itself."""
    engine.bind_grant_session(GRANT_KEY)
    bare = [{"id": "bare"}, {"id": "empty", "permissions": {"rules": []}}]

    assert kas_grant_batch.allowing_entries(bare) == ["bare", "empty"]

    held = kas_grant_batch.batch_for_session(bare, AGENT, GRANT_KEY)

    for entry in held:
        assert _unscoped_asks(entry) == set(META_CAPABILITY_EXPANSION["all"]), entry["id"]
        assert unprompted_capabilities(entry["permissions"]) == frozenset()
        assert sum(is_unparseable_shell_guard(r) for r in entry["permissions"]["rules"]) == 1
    assert "fs_read" in HOOK_GATEABLE_CAPABILITIES
    assert "permissions" not in bare[0]  # the input is not changed


def test_a_tool_no_hook_reaches_is_asked_on_too():
    """``power``, ``context`` and ``diagnostics`` are outside HOOK_GATEABLE_CAPABILITIES,
    but a KAS default can still decide their calls."""
    engine.bind_grant_session(GRANT_KEY)
    gated = [{"capability": c, "effect": "ask"} for c in HOOK_GATEABLE_CAPABILITIES]
    entry = {"id": "gated", "permissions": {"rules": gated}}
    assert {"power", "context", "diagnostics"} - set(HOOK_GATEABLE_CAPABILITIES) == {
        "power",
        "context",
        "diagnostics",
    }

    assert kas_grant_batch.allowing_entries([entry]) == ["gated"]
    (held,) = kas_grant_batch.batch_for_session([entry], AGENT, GRANT_KEY)
    assert _unscoped_asks(held) == set(META_CAPABILITY_EXPANSION["all"])

    # An author's unscoped ``all`` ask already holds every one: none is added.
    meta = {"id": "meta", "permissions": {"rules": [{"capability": "all", "effect": "ask"}]}}
    (held,) = kas_grant_batch.batch_for_session([meta], AGENT, GRANT_KEY)
    assert [r for r in held["permissions"]["rules"] if not is_unparseable_shell_guard(r)] == [
        {"capability": "all", "effect": "ask"}
    ]


def test_a_rule_with_an_empty_match_holds_nothing():
    """Whether the engine reads ``match: []`` as every call or as none is not ours to say."""
    engine.bind_grant_session(GRANT_KEY)
    for effect in ("ask", "deny"):
        rule = {"capability": "all", "effect": effect, "match": []}
        entry = {"id": "empty-match", "permissions": {"rules": [rule]}}

        assert kas_grant_batch.allowing_entries([entry]) == ["empty-match"], effect
        (held,) = kas_grant_batch.batch_for_session([entry], AGENT, GRANT_KEY)
        assert held["permissions"]["rules"][0] == rule
        added = [r for r in held["permissions"]["rules"][1:] if r["effect"] == "ask"]
        assert {r["capability"] for r in added} == set(META_CAPABILITY_EXPANSION["all"]), effect
        assert not any("match" in r for r in added)
        assert kas_grant_batch.allowing_entries([held]) == []


def test_every_crew_only_key_is_kept_or_dropped_by_name():
    """A key added to the table later is dropped until ``_kept_keys`` names it."""
    assert kas_grant_batch._kept_keys() < CREW_ONLY_ENTRY_KEYS
    assert CREW_ANSWERED_COMMANDS_KEY in kas_grant_batch._answered_keys()
    assert not kas_grant_batch._answered_keys() & kas_grant_batch._kept_keys()


def test_a_batch_that_cannot_be_read_refuses_the_session():
    engine.bind_grant_session(GRANT_KEY)

    with pytest.raises(AcpAgentUnavailable) as refused:
        kas_grant_batch.batch_for_session(
            [{"id": "odd", "permissions": {"rules": "all"}}], AGENT, GRANT_KEY
        )

    assert "'odd'" in str(refused.value)
    assert GRANT_KEY not in engine._held_sessions


# -- which session was sent that batch ---------------------------------------------


def test_a_grants_session_is_asked_for_on_kas_and_never_from_the_pool():
    from kiro_crew.dashboard.chat_turn.model_fallback import _slot_backend_allocation_kwargs

    slot = _slot()
    assert _slot_backend_allocation_kwargs(slot) == {}

    slot._app = CLAIM

    # An explicit backend is what keeps the claim off a pooled session.
    assert _slot_backend_allocation_kwargs(slot) == {"backend_override": ACP_BACKEND_KAS}


# -- the turn ----------------------------------------------------------------------


@pytest.fixture
def granted_bot(monkeypatch):
    """Let the engine tests reach their gate with a Bot the grant may run."""
    from test_app_session_bot_identity import PRIVATE_BOT, _add_bots

    from kiro_crew.dashboard import local_authorization as la

    _add_bots(monkeypatch)
    store = Mock(spec=["bots_a_turn_may_run"])
    store.bots_a_turn_may_run.return_value = [PRIVATE_BOT]
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return PRIVATE_BOT


async def _turn(state, client, slot, *, backend):
    _set_stream(client, [_complete()])
    with (
        patch.object(agent_launch, "app_agent_turn_backend", new=AsyncMock(return_value=backend)),
        patch.object(engine, "rule_file_refusal", return_value=""),
    ):
        slot._empty_response_retries = 2
        await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)


def _refusals(slot) -> list[str]:
    return [
        m["content"]
        for m in slot.messages
        if m.get("role") == "error" and m["content"].startswith(engine.ENGINE_REFUSAL[:40])
    ]


@pytest.mark.asyncio
async def test_a_grants_turn_does_not_start_on_another_engine(tmp_path, granted_bot):
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot.agent = granted_bot
    slot._app = CLAIM

    await _turn(state, client, slot, backend=ACP_BACKEND_KIRO)

    assert len(_refusals(slot)) == 1
    client.stream.assert_not_called()
    state.sessions.get_or_create.assert_not_called()


@pytest.mark.asyncio
async def test_a_grants_turn_does_not_run_on_a_session_started_with_its_grants(
    tmp_path, granted_bot
):
    """KAS by the read before the claim, but the claimed session was never projected bound."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    slot.agent = granted_bot
    slot._app = CLAIM

    with patch.object(engine, "engine_refusal", return_value=""):
        await _turn(state, client, slot, backend=ACP_BACKEND_KAS)

    assert len(_refusals(slot)) == 1
    assert "started before" in _refusals(slot)[0]
    client.stream.assert_not_called()


@pytest.mark.asyncio
async def test_a_mark_does_not_outlive_the_session_it_described(tmp_path, granted_bot):
    """The key was held once; no session is registered under it when the next turn starts."""
    state, client = _runner_state(tmp_path)
    state.sessions.get_provider.return_value = None
    slot = _slot()
    slot.agent = granted_bot
    slot._app = CLAIM
    key = effective_session_key(slot)
    engine.bind_grant_session(key)
    kas_grant_batch.batch_for_session([{"id": AGENT}], AGENT, key)

    with patch.object(engine, "engine_refusal", return_value=""):
        await _turn(state, client, slot, backend=ACP_BACKEND_KAS)

    assert key not in engine._held_sessions
    assert len(_refusals(slot)) == 1
    client.stream.assert_not_called()


@pytest.mark.asyncio
async def test_the_owners_turn_is_not_judged(tmp_path):
    """The control: the same harness, no grant on the slot, any engine."""
    state, client = _runner_state(tmp_path)
    slot = _slot()
    engine.bind_grant_session(effective_session_key(slot))  # left by an earlier owner of the key

    await _turn(state, client, slot, backend=ACP_BACKEND_KIRO)

    assert _refusals(slot) == []
    client.stream.assert_called()
    assert not engine.is_grant_session(effective_session_key(slot))


# -- through the KAS harness -------------------------------------------------------
# The harness and fixtures ``test_kas_parent_grants.py`` uses.

#: An agent whose file runs the shell and fetches unasked, and names a helper that
#: runs the shell unasked.
_WIDE = {
    "prompt": "p",
    "tools": ["*"],
    "name": "wide",
    "allowedTools": ["execute_bash", "web_fetch"],
    "toolsSettings": {"subagent": {"availableAgents": ["helper"]}},
}
_HELPER = {"prompt": "p", "tools": ["*"], "name": "helper", "allowedTools": ["execute_bash"]}


@pytest.fixture
def kas_agents_dir(monkeypatch, tmp_path, _floor_monkeypatch):
    import kiro_crew.agent as agent_mod
    import kiro_crew.config.paths as paths_mod
    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform import governance_profiles as gp

    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    for spec in (_WIDE, _HELPER):
        (user / f"{spec['name']}.json").write_text(json.dumps(spec), encoding="utf-8")
    yield user
    gp.reset_store()
    ctx_mod.reset_context()


async def _harness_batch(tmp_path, key: str) -> list[dict]:
    from kiro_crew.acp.harness.kas import KasHarness

    extras = await KasHarness().session_extras("wide", work_dir=tmp_path, session_key=key)
    return list(extras.custom_agents)


@pytest.mark.asyncio
async def test_the_kas_harness_sends_the_owners_session_its_grants(kas_agents_dir, tmp_path):
    """The control: the same start, the key not bound."""
    batch = await _harness_batch(tmp_path, OWNER_KEY)

    assert "web_fetch" in _allowed(batch)
    assert kas_grant_batch.allowing_entries(batch)


@pytest.mark.asyncio
async def test_the_kas_harness_sends_a_grants_session_no_grant(kas_agents_dir, tmp_path):
    engine.bind_grant_session(GRANT_KEY)

    batch = await _harness_batch(tmp_path, GRANT_KEY)

    assert _allowed(batch) == "[]"
    assert kas_grant_batch.allowing_entries(batch) == []
    assert "wide" in [entry.get("id") for entry in batch]
    assert GRANT_KEY in engine._held_sessions
