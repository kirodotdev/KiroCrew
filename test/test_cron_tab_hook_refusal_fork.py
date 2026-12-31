"""A hook the cron profile refuses in a job's tab offers the tab's Fork.

Every call on a scheduled job's key (``cron:<job_id>``) is judged by the ``cron``
surface profile, whoever's turn runs in the job's tab. When that profile refuses
a PreToolUse hook, the hook's refusal names who refused it
(``ScriptHookResult.governance_layer`` / ``governance_bind``), and a reply the person
typed in the tab gets the same "Continue in new chat" offer a refused tool call
gets; the new chat runs under the dashboard's rules. Nothing else gets the offer,
and nothing on the job's key leaves the ``cron`` profile.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_hook_store,
    _make_state,
    _patch_stats,
    _permission_event,
    _set_stream,
)

from kiro_crew import session_surface
from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.hook_runtime.script_hooks import ScriptHookResult
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook
from kiro_crew.platform import governance_profiles as gp

SCOPE = "capabilities.script_hooks"
JOB_KEY = "cron:job-1"
TAB = "cron-job-1"
_REFUSAL = "Blocked by governance policy: hook 'asme-probe' is not in " + SCOPE + ".scopes.commands"


def _refused_hook(layer: str = "profile", bind: str = "surface") -> ScriptHookResult:
    result = ScriptHookResult(
        hook_id="asme-probe",
        hook_name="asme-probe",
        event=HOOK_EVENT_PRE_TOOL_USE,
        error=_REFUSAL,
        exit_code=2,
        refused=True,
    )
    # Set after construction: who refused is what ``run_script_hook`` stamps.
    result.governance_layer, result.governance_bind = layer, bind
    return result


def _hook_denied() -> ScriptHookResult:
    return ScriptHookResult(
        hook_id="guard", hook_name="guard", event=HOOK_EVENT_PRE_TOOL_USE, stderr="no", exit_code=2
    )


def _slot(linked: str = JOB_KEY) -> _ChatSlot:
    slot = _ChatSlot(TAB if linked.startswith("cron:") else "chat-1-test")
    slot.linked_session_key = linked
    return slot


async def _blocked_metas(tmp_path, results, *, slot: _ChatSlot | None = None, **turn) -> list:
    """The pill meta of each hook-blocked call of one turn."""
    store = _make_hook_store()
    store.fire.return_value = results
    state, client = _make_state(tmp_path, context_builder=_context_builder(), hook_store=store)
    slot = slot or _slot()
    event = _permission_event(title="fs_write")
    event.request_id, event.tool_call_id = "req-0", "tc-0"
    _set_stream(client, [event, _complete_event()])
    with _patch_stats():
        await _run_chat(state, slot, "write it", **turn)
    client.reject_tool.assert_called()
    return [
        row["meta"]
        for row in slot.messages
        if row.get("role") == "tool" and "(hook blocked)" in row.get("content", "")
    ]


@pytest.mark.asyncio
async def test_a_hook_the_cron_profile_refuses_in_a_typed_reply_offers_the_fork(tmp_path):
    metas = await _blocked_metas(tmp_path, [_refused_hook()], _from_composer=True)
    assert [meta.get("fork_offer") for meta in metas] == ["cron"]
    assert metas[0]["tool_call_id"] == "tc-0"


@pytest.mark.parametrize(
    ("layer", "bind"),
    [
        pytest.param("policy", "", id="policy layer"),
        pytest.param("both", "surface", id="policy and profile"),
        pytest.param("profile", "task", id="agent task binding"),
        pytest.param("profile", "app", id="app binding"),
        pytest.param("", "", id="refusal names no layer"),
    ],
)
@pytest.mark.asyncio
async def test_a_hook_refusal_a_fork_would_not_lift_offers_no_fork(tmp_path, layer, bind):
    metas = await _blocked_metas(tmp_path, [_refused_hook(layer, bind)], _from_composer=True)
    assert len(metas) == 1 and "fork_offer" not in metas[0]


@pytest.mark.asyncio
async def test_a_dashboard_chat_whose_profile_refuses_a_hook_offers_no_fork(tmp_path):
    metas = await _blocked_metas(
        tmp_path, [_refused_hook()], slot=_slot(linked=""), _from_composer=True
    )
    assert len(metas) == 1 and "fork_offer" not in metas[0]


@pytest.mark.asyncio
async def test_another_hook_that_blocks_the_call_offers_no_fork(tmp_path):
    metas = await _blocked_metas(tmp_path, [_refused_hook(), _hook_denied()], _from_composer=True)
    assert len(metas) == 1 and "fork_offer" not in metas[0]


@pytest.mark.parametrize(
    "turn",
    [
        pytest.param({"_from_composer": True, "_text_injected": True}, id="app-sent text"),
        pytest.param({"_from_composer": True, "_card_origin": True}, id="dashboard card send"),
        pytest.param({}, id="not typed in the composer"),
    ],
)
@pytest.mark.asyncio
async def test_a_turn_the_person_did_not_type_offers_no_fork_on_a_hook_refusal(tmp_path, turn):
    metas = await _blocked_metas(tmp_path, [_refused_hook()], **turn)
    assert len(metas) == 1 and "fork_offer" not in metas[0]


# ── Who refused: the hook's own result names it ─────────────────────────────────


def _write(d, name, body):
    (d / f"{name}.json").write_text(json.dumps(body))


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    from kiro_crew.platform import context as pc

    d = tmp_path / "profiles"
    d.mkdir()
    _write(
        d,
        "cron-tight",
        {
            "name": "cron-tight",
            "bind": {"type": "surface", "id": "cron"},
            "tools": {"mode": "allow", "allow": ["read"]},
            "capabilities": {
                "cron": {"enabled": False},
                "script_hooks": {
                    "enabled": True,
                    "scopes": {"commands": {"mode": "allow", "allow": ["exit 0"]}},
                },
            },
        },
    )
    _write(
        d,
        "dash",
        {
            "name": "dash",
            "bind": {"type": "surface", "id": "dashboard"},
            "tools": {"mode": "allow", "allow": ["read", "shell"]},
        },
    )
    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    real = pc.current_context()
    ctx = SimpleNamespace(governance=None, security=real.security)
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


@pytest.mark.asyncio
async def test_a_hook_the_cron_profile_refuses_names_the_cron_surface_profile(profiles):
    from kiro_crew.hooks import run_script_hook

    hook = ScriptHook(id="asme-probe", name="asme-probe", event="PreToolUse", command="echo hi")
    result = await run_script_hook(hook, "", {"session_key": JOB_KEY})
    assert result.refused and result.exit_code == 2
    who = (getattr(result, "governance_layer", None), getattr(result, "governance_bind", None))
    assert who == ("profile", "surface")


@pytest.mark.asyncio
async def test_a_surface_refusal_of_an_agents_hook_names_the_surface_not_its_task_profile(
    profiles,
):
    """The agent's own task profile permits the hook; the cron surface profile refuses
    it. The refusal names the profile that refused, not the one bound to the agent."""
    import dataclasses

    from kiro_crew.agent_sdk.spec_hooks import _convert
    from kiro_crew.hooks import run_script_hook

    _write(
        profiles,
        "mate-task",
        {
            "name": "mate-task",
            "bind": {"type": "task", "id": "mate"},
            "capabilities": {"script_hooks": {"enabled": True}},
        },
    )
    gp.reset_store()
    hooks, _ = _convert("mate", {"hooks": {"preToolUse": [{"command": "echo hi"}]}})
    (hook,) = [dataclasses.replace(h, spec_origin="user") for h in hooks]
    result = await run_script_hook(hook, "", {"session_key": JOB_KEY})
    assert result.refused
    who = (getattr(result, "governance_layer", None), getattr(result, "governance_bind", None))
    assert who == ("profile", "surface")


# ── The job's key stays on the cron profile while the owner's turn runs ─────────


@pytest.fixture
def owner_turn_in_tab(monkeypatch):
    """The job's open tab, with a turn the owner typed running in it."""
    slot = SimpleNamespace(
        key=TAB,
        linked_session_key=JOB_KEY,
        running=True,
        _turn_user_sent=True,
        _turn_owner_sent=True,
        _turn_teammate_sent=False,
        _turn_channel_origin=False,
        _turn_channel_narrowed=False,
        _turn_contributors=(),
    )
    state = SimpleNamespace(get_slot=lambda name: slot if name == TAB else None)
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset({JOB_KEY}))
    monkeypatch.setattr(deny_override, "live_dashboard_state", lambda state_=None: state)
    return slot


@pytest.mark.parametrize(
    "agent", ["", "mate"], ids=["the turn or the scheduler", "an app callback"]
)
def test_every_call_on_the_job_key_resolves_the_cron_profile(profiles, owner_turn_in_tab, agent):
    prof = gp.resolve_active_scope(JOB_KEY, agent=agent)
    assert prof is not None and prof.name == "cron-tight"


def test_the_scheduler_fire_check_stays_on_the_cron_profile(profiles, owner_turn_in_tab):
    from kiro_crew.mcp_cron_vet import _vet_cron_capability_governance

    refusal = _vet_cron_capability_governance(session_key=JOB_KEY)
    assert refusal is not None


def test_a_hook_command_the_cron_profile_refuses_stays_refused(profiles, owner_turn_in_tab):
    decision = gp.governance_permits(SCOPE, "commands:/opt/probe hook", session_key=JOB_KEY)
    assert getattr(decision, "permitted", None) is False
