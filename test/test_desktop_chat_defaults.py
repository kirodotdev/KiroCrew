"""A new chat of the Ask Kiro Crew panel starts on Sonnet 5.6, low effort, Approve for me.

Each is a default of that one chat: a model the harness does not list, a stricter choice of
the owner and a place Approve for me cannot run leave what the chat starts with today.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner
from turn_harness import ScriptedProvider, TurnScript, run_turn

import kiro_crew.dashboard.chat_runner  # noqa: F401 - binds the chat-turn names
from kiro_crew import approval_mode_policy, change_card_catalog_plans, model_registry
from kiro_crew.acp.client import AcpModelUnavailable
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
    TurnUsage,
)
from kiro_crew.agent_sdk import kas_approve_for_me, kas_model_catalog
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections_agent_fields import coerce_role_efforts, coerce_role_models
from kiro_crew.dashboard import (
    approve_for_me,
    chat_trust_restart,
    desktop_chat_defaults,
    desktop_routine,
    late_press,
    mode_scope,
)
from kiro_crew.dashboard.chat_turn.model_fallback import _settle_session_model
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.effective_mode import effective_chat_mode
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
from kiro_crew.dashboard.handlers import usage
from kiro_crew.llm_helpers import slot_switch_session_lock
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.shared_crew.teammate_rules import owner_rule_for_config_key
from kiro_crew.testing.wait import async_wait_until

SONNET = model_registry.ASK_PANEL_MODEL
ASK = f"{desk.PATH}/ask"


@pytest.fixture
def basis(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The generation of the policy and the profiles, and the config in force.

    Held still here: in a new process the first read of the policy installs it, which counts
    as a change and has the ask read once more.
    """
    now: dict[str, Any] = {"generation": 1, "config": "first"}
    monkeypatch.setattr(
        "kiro_crew.platform.governance_profiles.governance_answer_generation",
        lambda: now["generation"],
    )
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: now["config"])
    return now


@pytest.fixture
def cfg(tmp_path, basis, monkeypatch: pytest.MonkeyPatch) -> KiroCrewConfig:
    """The live config, on KAS, with the panel on and an engine that sends its verdict."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(desk, "preview_on", lambda: True)
    on = desk.Facts(computer_use_on=True, preview=True)
    monkeypatch.setattr(desk, "read_facts", lambda: on)
    monkeypatch.setattr(
        "kiro_crew.acp_backends.resolve_selected_backend", lambda backend, *_a, **_k: backend
    )
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)
    monkeypatch.setattr(kas_approve_for_me, "engine_supported", lambda: True)
    monkeypatch.setattr(approval_mode_policy, "session_mode_permitted", lambda _mode: True)
    monkeypatch.setattr(approve_for_me, "session_mode_permitted", lambda _mode: True)
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: False)
    return cfg


@pytest.fixture
def lists(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """What KAS recorded for the account ``me``, and what each other harness listed last, by
    namespace. The saved Kiro list always holds the model, for whatever account."""
    held = {"me": ["auto", SONNET], capabilities_for(ACP_BACKEND_KAS).model_id_namespace: [SONNET]}
    monkeypatch.setattr(kas_model_catalog, "vault_identity", lambda: "me")
    monkeypatch.setattr(
        kas_model_catalog,
        "recorded_catalog_snapshot",
        lambda who: [{"model_id": m, "model_name": m} for m in held.get(who, ())] or None,
    )
    monkeypatch.setattr(model_registry, "advertised_models", lambda ns: list(held.get(ns, ())))
    return held


@pytest.fixture
def state(tmp_path) -> Any:
    state = _make_state(tmp_path)
    state.sessions.active_providers.return_value = []
    state.sessions._fold_key = lambda key: key
    return state


def _app(state: Any) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post(ASK, desk.api_desktop_agent_ask)
    desk.bind_desktop_agent(app, is_macos=lambda: True)
    return app


#: No two asks have one id: the second would be the first, sent again.
_SENT = itertools.count(100)


async def _ask(state: Any, *bodies: dict[str, Any]) -> list[Any]:
    """The chats that the panel's asks with *bodies* are on."""
    slots = []
    async with TestClient(TestServer(as_owner(_app(state)))) as client:
        for body in bodies:
            answer = await client.post(ASK, json={"send_id": f"desktop-{next(_SENT)}", **body})
            assert answer.status == 200, await answer.text()
            slots.append(state._slots[(await answer.json())["slot"]])
    return slots


def _mode(state: Any, slot: Any) -> str:
    return effective_chat_mode(state, slot).mode


@pytest.mark.asyncio
async def test_a_new_panel_chat_starts_on_the_three_defaults(cfg, lists, state) -> None:
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == (SONNET, "low")
    assert _mode(state, slot) == "approve_for_me"
    assert not slot._trust and not slot._trust_reads


@pytest.mark.asyncio
async def test_what_the_person_picks_stays_and_only_a_new_chat_takes_the_defaults(
    cfg, lists, state
) -> None:
    (first,) = await _ask(state, {})
    first.model, first.reasoning_effort = "claude-opus-5.6", "high"
    approve_for_me.approve_for_me_keys(state).discard(effective_session_key(first))
    again, new = await _ask(state, {}, {"new": True})
    assert again is first and new is not first
    assert (first.model, first.reasoning_effort) == ("claude-opus-5.6", "high")
    assert _mode(state, first) == "normal"
    assert (new.model, new.reasoning_effort) == (SONNET, "low")
    assert _mode(state, new) == "approve_for_me"


@pytest.mark.parametrize("listed", [[], ["auto", "claude-opus-5.6", "claude-sonnet-5.5"]])
@pytest.mark.asyncio
async def test_a_model_that_is_not_listed_leaves_model_and_effort_alone(
    cfg, lists, state, listed
) -> None:
    lists["me"] = listed
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == ("", "")
    assert _mode(state, slot) == "approve_for_me"


@pytest.mark.parametrize(
    ("made_with", "why", "now"),
    [
        ([], "", (SONNET, "low")),  # the list came in after the chat was made
        (["auto", SONNET], "", None),
        ([], "no list yet", None),
        (["auto", SONNET], "the list is gone", None),
        ([], "auto chosen", None),
        ([], "theirs is not in it", ("", "")),
        ([], "unreadable", None),
    ],
)
@pytest.mark.asyncio
async def test_a_chat_made_ahead_learns_the_model_its_list_named_since(
    cfg, lists, state, monkeypatch, made_with, why, now
) -> None:
    if why == "auto chosen":
        cfg.agent.role_models = {"ask_panel": "auto"}
    elif why == "theirs is not in it":
        cfg.agent.role_models = {"ask_panel": "claude-opus-9.9"}
    lists["me"] = made_with
    asked, _ = await asyncio.to_thread(desktop_chat_defaults._read_blocking)
    model, effort = await desktop_chat_defaults._model_and_effort(state, None, asked)
    start = desktop_chat_defaults.Start(model=model, effort=effort)
    lists["me"] = [] if why in ("no list yet", "the list is gone") else ["auto", SONNET]
    if why == "unreadable":
        monkeypatch.setattr(desktop_chat_defaults, "_read_blocking", lambda: 1 / 0)
    assert await desktop_chat_defaults.model_now(state, None, start) == now


@pytest.mark.asyncio
async def test_a_list_of_another_account_is_no_evidence(cfg, lists, state, monkeypatch) -> None:
    monkeypatch.setattr(kas_model_catalog, "vault_identity", lambda: "somebody else")
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == ("", "")


@pytest.mark.parametrize(("listed", "model"), [("claude-haiku-5.5", ""), (SONNET, SONNET)])
@pytest.mark.asyncio
async def test_kiro_cli_takes_it_from_a_live_session_alone(
    cfg, lists, state, listed, model
) -> None:
    cfg.agent.acp_backend = ACP_BACKEND_KIRO
    live = SimpleNamespace(
        capabilities=capabilities_for(ACP_BACKEND_KIRO),
        available_models=lambda: [{"modelId": "auto"}, {"modelId": listed}],
    )
    first = await _ask(state, {})
    state.sessions.active_providers.return_value = [live]
    second = await _ask(state, {"new": True})
    assert [slot.model for slot in (*first, *second)] == ["", model]


@pytest.mark.asyncio
async def test_a_model_with_no_effort_level_gets_none(cfg, lists, state, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.effort.model_supports_effort", lambda _model: False)
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == (SONNET, "")


@pytest.mark.parametrize(
    ("backend", "listed", "model", "effort"),
    [
        (
            ACP_BACKEND_CLAUDE,
            "global.anthropic.claude-sonnet-5-6[1m]",
            "global.anthropic.claude-sonnet-5-6[1m]",
            "low",
        ),
        (ACP_BACKEND_CODEX, "gpt-6-astra[low]", "", ""),
    ],
)
@pytest.mark.asyncio
async def test_another_engine_takes_its_own_spelling_and_asks(
    cfg, lists, state, backend, listed, model, effort
) -> None:
    cfg.agent.acp_backend = backend
    lists[capabilities_for(backend).model_id_namespace] = [listed]  # saved: no evidence
    (cold,) = await _ask(state, {})
    assert (cold.model, cold.reasoning_effort) == ("", "")
    live = SimpleNamespace(
        capabilities=capabilities_for(backend), available_models=lambda: [{"modelId": listed}]
    )
    state.sessions.active_providers.return_value = [live]
    (slot,) = await _ask(state, {"new": True})
    assert (slot.model, slot.reasoning_effort) == (model, effort)
    assert _mode(state, slot) == "normal"


def _started(backend: str, *listed: str) -> Any:
    """What a turn has once its chat's session is up. That start brought the account's list."""
    provider = MagicMock(spec=AcpProvider, served_model="claude-opus-5.6")
    provider.capabilities = capabilities_for(backend)
    provider.available_models.return_value = [{"modelId": model} for model in listed]
    takes = AsyncMock(side_effect=lambda model: setattr(provider, "served_model", model))
    provider.client = SimpleNamespace(backend=backend, set_model=takes)
    return provider


async def _first_turn(slot: Any, provider: Any, *, is_new: bool = True) -> Any:
    """What a turn settles once its session is up, before the question goes out. Without
    *is_new* it is a later turn of the same session."""
    turn = SimpleNamespace(_applied_turn_effort="")
    await _settle_session_model(
        slot,
        provider,
        "acp",
        "Turn off the kitchen light.",
        is_new=is_new,
        resumed=False,
        _is_refusal_retry_turn=False,
        _synthetic_recovery_turn=False,
        turn=turn,
    )
    return turn


async def _first_chat(cfg: Any, lists: Any, state: Any, effort: str) -> Any:
    """The chat of the panel's first ask after a start: no list was there as it was opened, and
    its own session brought one since. *effort* is the person's, if any."""
    cfg.agent.role_efforts = {"ask_panel": effort} if effort else {}
    lists["me"] = []
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == ("", effort)
    lists["me"] = ["auto", SONNET]
    return slot


@pytest_asyncio.fixture(params=["", "high"])
async def unsettled(cfg, lists, state, request) -> Any:
    return await _first_chat(cfg, lists, state, request.param)


@pytest.mark.parametrize(
    ("backend", "listed", "sent"),
    [
        (ACP_BACKEND_KAS, (), SONNET),
        (ACP_BACKEND_KIRO, (SONNET,), SONNET),
        (
            ACP_BACKEND_CLAUDE,
            ("claude-sonnet-5-6[1m]",),
            "global.anthropic.claude-sonnet-5-6[1m]",
        ),
    ],
)
@pytest.mark.parametrize(
    ("theirs", "takes_one", "level"), [("", True, "low"), ("high", True, "high"), ("", False, "")]
)
@pytest.mark.asyncio
async def test_the_first_question_after_a_start_runs_on_the_panels_model(
    cfg, lists, state, monkeypatch, backend, listed, sent, theirs, takes_one, level
) -> None:
    """KAS records its list for the account, the others have it on the session alone."""
    monkeypatch.setattr("kiro_crew.effort.model_supports_effort", lambda _model: takes_one)
    cfg.agent.acp_backend = backend
    slot, provider = await _first_chat(cfg, lists, state, theirs), _started(backend, *listed)
    turn = await _first_turn(slot, provider)
    assert (slot.model, slot.reasoning_effort) == ("".join(listed) or SONNET, level)
    assert turn._applied_turn_effort == level
    provider.client.set_model.assert_awaited_once_with(sent)
    push, other = provider.change_effort, provider.reapply_live_effort  # the default level
    if not level:
        push, other = other, push
    push.assert_awaited_once_with(level)
    other.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_whole_first_turn_asks_on_the_model_and_its_usage_names_the_effort(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(usage, "_TOKEN_USAGE_DIR", tmp_path)
    monkeypatch.setattr(desktop_chat_defaults, "_recorded", lambda _backend: [SONNET])

    class Provider(ScriptedProvider):
        @property
        def client(self) -> Any:
            return SimpleNamespace(backend=ACP_BACKEND_KAS, set_model=self.set_model)

        async def set_model(self, model: str) -> None:
            self.record("model", model)

        async def change_effort(self, level: str) -> bool:
            self.record("level", level)
            return True

    done = {"stop_reason": STOP_REASON_END_TURN, "usage": TurnUsage(credits=1.0)}
    record = await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="It is off."),
                AcpEvent(kind=EVENT_COMPLETE, **done),
            ],
            provider=Provider,
            setup=lambda ctx: setattr(ctx.slot, "_panel_model_due", True),
        )
    )
    first = [(call.name, *call.args) for call in record.provider_calls[:3]]
    assert first[:2] == [("model", SONNET), ("level", "low")] and first[2][0] == "stream"
    (shard,) = tmp_path.glob("*.jsonl")
    (row,) = shard.read_text(encoding="utf-8").splitlines()
    assert json.loads(row)["reasoning_effort"] == "low"


@pytest.mark.parametrize(
    "why", ["auto chosen", "theirs", "not listed", "auto picked", "effort picked"]
)
@pytest.mark.asyncio
async def test_a_first_turn_with_nothing_to_settle_leaves_the_chat_alone_for_good(
    cfg, lists, state, why
) -> None:
    chosen = {"auto chosen": "auto", "theirs": "claude-opus-5.6"}.get(why)
    cfg.agent.role_models = {"ask_panel": chosen} if chosen else {}
    lists["me"] = []
    (slot,) = await _ask(state, {})
    slot._model_pick_gen += why == "auto picked"
    slot._effort_pick_gen += why == "effort picked"
    before = (slot.model, slot.reasoning_effort)
    provider = _started(ACP_BACKEND_KAS)
    first = ["auto", "claude-opus-5.6"] if why == "not listed" else ["auto", SONNET]
    for listed in (first, ["auto", SONNET]):
        lists["me"] = listed
        await _first_turn(slot, provider)
    assert (slot.model, slot.reasoning_effort) == before
    provider.client.set_model.assert_not_awaited()


@pytest.mark.parametrize("held", ["of the session", "of the chat"])
@pytest.mark.asyncio
async def test_a_pick_that_goes_on_is_waited_for_and_stays(unsettled, held) -> None:
    slot, provider = unsettled, _started(ACP_BACKEND_KAS)
    effort, lock = slot.reasoning_effort, slot._model_pick_lock
    if held == "of the session":
        lock = slot_switch_session_lock(effective_session_key(slot))
    async with lock:
        turn = asyncio.create_task(_first_turn(slot, provider))
        await async_wait_until(lambda: lock._waiters or turn.done(), describe=lambda: "no wait")
        slot.model = "claude-opus-5.6"
        slot._model_pick_gen += 1
    await turn
    assert (slot.model, slot.reasoning_effort) == ("claude-opus-5.6", effort)
    provider.client.set_model.assert_not_awaited()


@pytest.mark.parametrize(
    ("fails", "model"),
    [("refused", ""), ("the model", ""), ("the level", SONNET), ("no level there", SONNET)],
)
@pytest.mark.asyncio
async def test_a_step_that_fails_leaves_what_the_session_took(unsettled, fails, model) -> None:
    """The turn goes on, and its usage names no level that the session did not take."""
    slot, provider, effort = unsettled, _started(ACP_BACKEND_KAS), unsettled.reasoning_effort
    provider.model_pin_refused = SONNET if fails == "refused" else ""
    if fails == "the model":
        gone = AcpModelUnavailable(SONNET, ["auto"], backend=ACP_BACKEND_KAS)
        provider.client.set_model.side_effect = gone
    elif fails == "the level":
        provider.change_effort.side_effect = OSError("the engine is gone")
    provider.change_effort.return_value = fails != "no level there"
    for _turn in range(2):
        turn = await _first_turn(slot, provider)
        assert (slot.model, slot.reasoning_effort, turn._applied_turn_effort) == (model, effort, "")
    provider.client.set_model.assert_awaited_once()


@pytest.mark.parametrize(
    ("step", "runs_on"),
    [
        ("no list", "claude-opus-5.6"),
        ("auto alone", "claude-opus-5.6"),  # the engine's own list is still on the way
        ("the model", ""),
        ("the level", SONNET),
    ],
)
@pytest.mark.asyncio
async def test_what_a_late_list_or_a_stop_left_open_is_done_by_the_next_turn(
    lists, unsettled, step, runs_on
) -> None:
    """And the chat names the model its running session is on, after each of the two."""
    slot, provider = unsettled, _started(ACP_BACKEND_KAS)
    before, listed = (slot.model, slot.reasoning_effort), lists["me"]
    if step in ("no list", "auto alone"):
        lists["me"] = ["auto"] if step == "auto alone" else []
        await _first_turn(slot, provider)
        provider.client.set_model.assert_not_awaited()
    else:
        call = provider.client.set_model if step == "the model" else provider.change_effort
        takes, call.side_effect = call.side_effect, asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await _first_turn(slot, provider)
        call.side_effect = takes
    assert (slot.model, slot.reasoning_effort, slot.served_model) == (*before, runs_on)
    lists["me"] = listed
    await _first_turn(slot, provider, is_new=False)
    assert (slot.model, slot.reasoning_effort) == (SONNET, before[1] or "low")
    assert slot.served_model == SONNET


@pytest.mark.parametrize(
    ("stored", "mode"),
    [
        ("off", "approve_for_me"),
        ("approve_for_me", "approve_for_me"),
        ("trust", "approve_for_me"),
        ("trust_reads", "trust_reads"),
        ("normal_all_chats", "normal"),
    ],
)
@pytest.mark.asyncio
async def test_a_stricter_choice_of_the_owner_wins_and_a_looser_one_does_not(
    cfg, lists, state, stored, mode
) -> None:
    cfg.dashboard.default_approval_mode = stored
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == mode


@pytest.mark.parametrize(
    ("panel", "every_chat", "mode"),
    [
        ("normal", "off", "normal"),
        ("normal", "trust_reads", "normal"),
        ("normal", "trust", "normal"),
        ("trust_reads", "off", "trust_reads"),
        ("trust_reads", "normal_all_chats", "normal"),
        ("approve_for_me", "trust_reads", "trust_reads"),
        ("approve_for_me", "normal_all_chats", "normal"),
    ],
)
@pytest.mark.asyncio
async def test_the_stricter_of_the_panels_mode_and_every_chats_wins(
    cfg, lists, state, panel, every_chat, mode
) -> None:
    cfg.computer_use.desktop_agent.start_mode = panel
    cfg.dashboard.default_approval_mode = every_chat
    (slot,) = await _ask(state, {})
    assert (_mode(state, slot), slot.model) == (mode, SONNET)
    # The gateway notes that it is the panel's, also on a mode that ends with the app's Quit.
    assert slot._panel_mode == (mode if mode == "approve_for_me" else "")


@pytest.mark.parametrize(
    ("stored", "read"),
    [
        ({}, "approve_for_me"),
        ({"start_mode": "approve_for_me"}, "approve_for_me"),
        ({"start_mode": "trust_reads"}, "trust_reads"),
        ({"start_mode": "normal"}, "normal"),
        ({"start_mode": "Normal"}, "normal"),
        ({"start_mode": "trust"}, "normal"),
        ({"start_mode": None}, "normal"),
        ({"start_mode": ["approve_for_me"]}, "normal"),
    ],
)
def test_the_start_mode_is_read_from_the_file(tmp_path, monkeypatch, stored, read) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = json.dumps({"computer_use": {"desktop_agent": stored}})
    (tmp_path / "config.json").write_text(text, encoding="utf-8")
    assert KiroCrewConfig.load().computer_use.desktop_agent.start_mode == read


@pytest.mark.parametrize("over", [{"computer_use": None}, {"computer_use": {"desktop_agent": 1}}])
def test_a_section_that_is_no_object_does_not_widen_a_chosen_normal(
    tmp_path, monkeypatch, over
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    chosen = {"computer_use": {"desktop_agent": {"start_mode": "normal"}}}
    (tmp_path / "config.json").write_text(json.dumps(chosen), encoding="utf-8")
    (tmp_path / "config.local.json").write_text(json.dumps(over), encoding="utf-8")
    assert KiroCrewConfig.load().computer_use.desktop_agent.start_mode == "normal"


def test_the_start_mode_is_the_machine_owners_and_ranked() -> None:
    key = "computer_use.desktop_agent.start_mode"
    assert owner_rule_for_config_key(key) is not None
    assert change_card_catalog_plans._setting_risk(key, "normal", "approve_for_me") == "widen"
    # On a harness without Approve for me the chat was on Normal, and Reads runs there.
    assert change_card_catalog_plans._setting_risk(key, "approve_for_me", "trust_reads") == "widen"
    assert change_card_catalog_plans._setting_risk(key, "approve_for_me", "normal") == "tighten"


@pytest.mark.parametrize("why", ["policy", "profile", "engine", "config", "not-saved"])
@pytest.mark.asyncio
async def test_where_approve_for_me_cannot_run_the_chat_asks(
    cfg, lists, state, monkeypatch, why
) -> None:
    if why == "policy":
        for owner in (approval_mode_policy, approve_for_me):
            monkeypatch.setattr(owner, "session_mode_permitted", lambda mode: mode == "normal")
    elif why == "profile":
        monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: True)
    elif why == "engine":
        monkeypatch.setattr(kas_approve_for_me, "engine_supported", lambda: False)
    elif why == "config":
        monkeypatch.setattr(cfg, "_config_layer_unread", True, raising=False)
    else:
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_trust_restart.propose", lambda *_a, **_k: None
        )
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == "normal"
    assert approve_for_me.approve_for_me_keys(state) == set()
    assert slot.model == ("" if why == "config" else SONNET)


@pytest.mark.parametrize(("why", "mode"), [("engine", "trust_reads"), ("profile", "normal")])
@pytest.mark.asyncio
async def test_reads_chosen_for_the_panel_runs_on_any_engine_but_under_no_profile(
    cfg, lists, state, monkeypatch, why, mode
) -> None:
    cfg.computer_use.desktop_agent.start_mode = "trust_reads"
    if why == "engine":
        cfg.agent.acp_backend = ACP_BACKEND_CLAUDE
    else:
        monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: True)
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == mode


@pytest.mark.asyncio
async def test_a_routines_chat_takes_none_of_it(cfg, lists, state) -> None:
    slot = desktop_routine._new_chat(
        SimpleNamespace(state=state), SimpleNamespace(id="j1", name="Morning")
    )
    await _first_turn(slot, _started(ACP_BACKEND_KAS))
    assert (slot.model, slot.reasoning_effort) == ("", "")
    assert _mode(state, slot) == "normal"
    assert slot._panel_mode is None


@pytest.mark.asyncio
async def test_an_all_chats_press_that_goes_on_is_waited_for_and_wins(cfg, lists, state) -> None:
    lock = mode_scope._all_chats_lock(state)
    await lock.acquire()
    asked = asyncio.create_task(_ask(state, {}))
    await async_wait_until(lambda: bool(lock._waiters), describe=lambda: "the ask did not wait")
    assert not state._slots
    cfg.dashboard.default_approval_mode = "normal_all_chats"
    lock.release()
    (slot,) = await asked
    assert _mode(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_mode_set_for_every_chat_while_the_defaults_are_read_wins(
    cfg, lists, state, monkeypatch
) -> None:
    read = desktop_chat_defaults.read

    async def _then_normal(*args: Any) -> Any:
        start = await read(*args)
        late_press.modes_for_every_chat(state)[late_press.arrive()] = True
        return start

    monkeypatch.setattr(desktop_chat_defaults, "read", _then_normal)
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_press_that_waits_for_the_new_chat_finds_it(cfg, lists, state, monkeypatch) -> None:
    """Its pick counts are from before the chat: the seed must not look like a newer pick."""
    arrived = dict(mode_scope._pick_gens(state))
    (slot,) = await _ask(state, {})
    key = effective_session_key(slot)
    assert mode_scope._pick_gens(state).get(key, 0) == arrived.get(key, 0)


def _during_the_save(monkeypatch: pytest.MonkeyPatch, act: Any) -> list[str]:
    """Run *act* in the worker while the mode is saved. Returns what the record is told."""
    told: list[str] = []

    def _propose(state: Any, slots: list[Any], mode: str, **_kw: Any) -> Any:
        told.append(f"{mode} {slots[0].key}")
        act(state)
        return lambda: told.append("released")

    monkeypatch.setattr("kiro_crew.dashboard.chat_trust_restart.propose", _propose)
    return told


@pytest.mark.asyncio
async def test_yolo_for_the_gateway_during_the_save_ends_the_mode_for_good(
    cfg, lists, state, monkeypatch
) -> None:
    ends = frozenset({"approve_for_me"})
    _during_the_save(monkeypatch, lambda st: chat_trust_restart.end_in_missing_chats(st, ends))
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == "normal"


@pytest.mark.asyncio
async def test_an_account_that_signs_in_during_the_save_gets_its_own_model(
    cfg, lists, state, monkeypatch
) -> None:
    def _switch(_state: Any) -> None:
        monkeypatch.setattr(kas_model_catalog, "vault_identity", lambda: "somebody else")

    _during_the_save(monkeypatch, _switch)
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == ("", "")


@pytest.mark.asyncio
async def test_the_chat_is_made_with_its_mode_after_the_save(
    cfg, lists, state, monkeypatch
) -> None:
    seen: list[Any] = []
    told = _during_the_save(monkeypatch, lambda st: seen.append(dict(st._slots)))
    monkeypatch.setattr(
        desk, "_push_slots", lambda st: seen.extend(_mode(st, s) for s in st._slots.values())
    )
    (slot,) = await _ask(state, {})
    assert seen == [{}, "approve_for_me"]
    assert told == [f"approve_for_me {slot.key}", "released"]


@pytest.mark.asyncio
async def test_computer_use_turned_off_during_the_save_refuses_the_ask(
    cfg, lists, state, monkeypatch
) -> None:
    told = _during_the_save(monkeypatch, lambda _st: desk.computer_use_turned_off())
    async with TestClient(TestServer(as_owner(_app(state)))) as client:
        answer = await client.post(ASK, json={"send_id": "desktop-1"})
        assert (answer.status, (await answer.json())["code"]) == (409, desk.ERR_STOPPED)
    assert not state._slots and told[-1] == "released"
    assert approve_for_me.approve_for_me_keys(state) == set()


@pytest.mark.asyncio
async def test_no_other_chat_gets_the_name_the_mode_is_saved_for(
    cfg, lists, state, monkeypatch
) -> None:
    refused: list[str] = []

    def _take(st: Any) -> None:
        with pytest.raises(ValueError):
            st.get_or_create_slot(told[0].split()[1], origin="user")
        refused.append(told[0])

    told = _during_the_save(monkeypatch, _take)
    (slot,) = await _ask(state, {})
    assert refused and [slot] == list(state._slots.values())
    assert not state._slots_under_construction


@pytest.mark.asyncio
async def test_a_name_another_chat_is_being_made_under_is_not_taken(
    cfg, lists, state, monkeypatch
) -> None:
    monkeypatch.setattr(desktop_chat_defaults, "time", SimpleNamespace(time=lambda: 1_800_000_000))
    taken = {f"chat-{state._slot_counter + 1}-1800000000"}
    state._slots_under_construction |= taken
    (slot,) = await _ask(state, {})
    assert slot.key not in taken and _mode(state, slot) == "normal"
    assert state._slots_under_construction == taken


@pytest.mark.asyncio
async def test_a_policy_that_is_being_replaced_is_waited_for(
    cfg, lists, state, monkeypatch
) -> None:
    final: list[bool] = []
    monkeypatch.setattr(approval_mode_policy, "ensure_resolved", lambda: final.append(True))
    for owner in (approval_mode_policy, approve_for_me):
        monkeypatch.setattr(owner, "session_mode_permitted", lambda _mode: bool(final))
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == "approve_for_me"


@pytest.mark.asyncio
async def test_a_profile_of_the_default_agent_holds_the_chat_on_normal(
    cfg, lists, state, monkeypatch
) -> None:
    cfg.agent.default_agent = "mine"
    monkeypatch.setattr(approve_for_me, "profile_binds", lambda _key, agent="": agent == "mine")
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_cancelled_ask_leaves_no_saved_mode(cfg, lists, state, monkeypatch) -> None:
    saving, go_on = threading.Event(), threading.Event()

    def _slow(_state: Any) -> None:
        saving.set()
        assert go_on.wait(10)

    async def _start(*_a: Any) -> Any:
        return desktop_chat_defaults.Start(mode="approve_for_me", key="chat-1-1"), ""

    async def _open() -> None:
        async with desktop_chat_defaults.opening(state, None):
            raise AssertionError("the ask went on")

    told = _during_the_save(monkeypatch, _slow)
    monkeypatch.setattr(desktop_chat_defaults, "read", _start)
    opened = asyncio.create_task(_open())
    await async_wait_until(saving.is_set, describe=lambda: "the save did not start")
    opened.cancel()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await opened
    assert told == ["approve_for_me chat-1-1", "released"]


@pytest.mark.parametrize(
    ("models", "efforts", "want"),
    [
        ({"ask_panel": "auto"}, {}, ("", "")),
        ({"ask_panel": "auto"}, {"ask_panel": "high"}, ("", "high")),
        ({"ask_panel": "claude-opus-5.6"}, {}, ("claude-opus-5.6", "")),
        ({"ask_panel": "claude-opus-5.6"}, {"ask_panel": "max"}, ("claude-opus-5.6", "max")),
        ({}, {"ask_panel": "medium"}, (SONNET, "medium")),
        ({"ask_panel": "claude-haiku-5.5"}, {"ask_panel": "max"}, ("", "")),  # not offered
        ({"subagent": "claude-opus-5.6"}, {"background": "max"}, (SONNET, "low")),
    ],
)
@pytest.mark.asyncio
async def test_the_persons_own_values_for_the_panel_win(
    cfg, lists, state, models, efforts, want
) -> None:
    lists["me"] = ["auto", SONNET, "claude-opus-5.6"]
    cfg.agent.role_models = coerce_role_models(models)
    cfg.agent.role_efforts = coerce_role_efforts(efforts)
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == want


@pytest.mark.asyncio
async def test_a_list_with_auto_alone_takes_no_model_of_theirs_away(cfg, lists, state) -> None:
    """The engine names no other until its list is there. Then the session's start judges it."""
    cfg.agent.role_models = {"ask_panel": "claude-opus-5.6"}
    lists["me"] = ["auto"]
    (slot,) = await _ask(state, {})
    assert slot.model == "claude-opus-5.6"
    start = desktop_chat_defaults.Start(model=slot.model)
    assert await desktop_chat_defaults.model_now(state, None, start) is None


@pytest.mark.asyncio
async def test_a_choice_that_cannot_be_read_is_not_overruled(
    cfg, lists, state, monkeypatch
) -> None:
    monkeypatch.setattr(cfg, "_config_layer_unread", True, raising=False)
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort) == ("", "")


@pytest.mark.parametrize("section", ["agent", "dashboard", "computer_use"])
@pytest.mark.asyncio
async def test_a_section_that_cannot_be_read_leaves_normal(
    cfg, lists, state, monkeypatch, section
) -> None:
    monkeypatch.setattr(cfg, "_read_degraded_sections", (section,), raising=False)
    (slot,) = await _ask(state, {})
    assert _mode(state, slot) == "normal"


@pytest.mark.asyncio
async def test_a_profile_bound_during_the_save_holds_the_chat_on_normal(
    cfg, lists, state, monkeypatch, basis
) -> None:
    def _bind(_state: Any) -> None:
        basis["generation"] += 1
        monkeypatch.setattr(approve_for_me, "profile_binds", lambda *_a: True)

    told = _during_the_save(monkeypatch, _bind)
    (slot,) = await _ask(state, {})
    assert (_mode(state, slot), slot.model) == ("normal", SONNET)
    assert len(state._slots) == 1 and told[-1] == "released"


@pytest.mark.asyncio
async def test_a_policy_that_forbids_computer_use_during_the_save_refuses_the_ask(
    cfg, lists, state, monkeypatch, basis
) -> None:
    app = _app(state)
    agent = desk.desktop_agent_for(app)

    def _forbid(_state: Any) -> None:
        basis["generation"] += 1
        agent.read_facts = lambda: desk.Facts()

    _during_the_save(monkeypatch, _forbid)
    async with TestClient(TestServer(as_owner(app))) as client:
        answer = await client.post(ASK, json={"send_id": "desktop-1"})
        assert (answer.status, (await answer.json())["code"]) == (409, desk.ERR_COMPUTER_USE_OFF)
    assert not state._slots and not state._slots_under_construction


@pytest.mark.asyncio
async def test_a_harness_switched_during_the_save_gets_nothing_of_the_old_one(
    cfg, lists, state, monkeypatch, basis
) -> None:
    def _switch(_state: Any) -> None:
        cfg.agent.acp_backend, basis["config"] = ACP_BACKEND_CODEX, "second"

    _during_the_save(monkeypatch, _switch)
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort, _mode(state, slot)) == ("", "", "normal")
    assert len(state._slots) == 1


@pytest.mark.asyncio
async def test_a_config_that_only_became_unreadable_during_the_save_is_read_again(
    cfg, lists, state, monkeypatch, basis
) -> None:
    basis["config"], damaged = KiroCrewConfig(), KiroCrewConfig()
    damaged._read_degraded_sections = ("agent",)
    assert damaged == basis["config"]  # the mark is no part of what two configs compare

    def _damage(_state: Any) -> None:
        basis["config"] = damaged
        monkeypatch.setattr(cfg, "_read_degraded_sections", ("agent",), raising=False)

    _during_the_save(monkeypatch, _damage)
    (slot,) = await _ask(state, {})
    assert (_mode(state, slot), slot.model) == ("normal", "")


@pytest.mark.asyncio
async def test_what_changes_each_time_ends_on_todays_defaults(
    cfg, lists, state, monkeypatch, basis
) -> None:
    def _change(_state: Any) -> None:
        basis["generation"] += 1

    told = _during_the_save(monkeypatch, _change)
    (slot,) = await _ask(state, {})
    assert (slot.model, slot.reasoning_effort, _mode(state, slot)) == ("", "", "normal")
    assert len(told) == 4 and told.count("released") == 2
    assert not state._slots_under_construction


def test_a_chosen_auto_is_kept_for_the_panel_alone() -> None:
    raw = {"ask_panel": " auto ", "background": "auto", "optimizer": ""}
    assert coerce_role_models(raw) == {"ask_panel": "auto"}
    assert coerce_role_models({"ask_panel": ""}) == {}


def test_low_is_set_only_where_the_harness_takes_a_level() -> None:
    takes = desktop_chat_defaults._takes_effort
    assert takes(SONNET, ACP_BACKEND_KAS) and takes(SONNET, ACP_BACKEND_KIRO)
    assert not takes(f"anthropic/{SONNET}", ACP_BACKEND_MIMOCODE)
    assert not takes(f"anthropic/{SONNET}", ACP_BACKEND_OPENCODE) and not takes("", ACP_BACKEND_KAS)


@pytest.mark.asyncio
async def test_the_first_frame_shows_the_mode(cfg, lists, state, monkeypatch) -> None:
    cfg.dashboard.default_approval_mode = "trust_reads"
    seen: list[str] = []
    inside: list[bool] = []

    @contextlib.contextmanager
    def _held() -> Any:
        inside.append(True)
        yield
        seen.extend(_mode(state, slot) for slot in state._slots.values())

    monkeypatch.setattr(state, "suspend_slots_push", _held)
    await _ask(state, {})
    assert (inside, seen) == ([True], ["trust_reads"])


@pytest.mark.parametrize(
    ("listed", "model"),
    [
        (["anthropic/claude-sonnet-5-6", "x/claude-opus-5-6"], "anthropic/claude-sonnet-5-6"),
        (["a/claude-sonnet-5-6", "b/claude-sonnet-5-6"], ""),
        (["a/us.anthropic.claude-sonnet-5-6", "a/claude-sonnet-5.6"], "a/claude-sonnet-5.6"),
    ],
)
def test_a_model_named_with_its_provider(listed, model) -> None:
    assert desktop_chat_defaults._spelling(listed) == model


@pytest.mark.parametrize(("stored", "mode"), [("off", "approve_for_me")] + [("trust_reads",) * 2])
@pytest.mark.asyncio
async def test_the_mode_is_audited_once_on_its_chat(
    cfg, lists, state, monkeypatch, stored, mode
) -> None:
    rows: list[dict[str, Any]] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    cfg.dashboard.default_approval_mode = stored
    (slot,) = await _ask(state, {})
    row = {
        "caller": "chat_default_mode",
        "operation": f"mode_change:{mode}",
        "outcome": "enabled",
        "resources": slot.key,
    }
    assert rows.count(row) == 1


@pytest.mark.asyncio
async def test_the_profiles_are_read_off_the_loop(cfg, lists, state, monkeypatch) -> None:
    threads = []
    loop = threading.get_ident()

    def _binds(*_a: Any) -> bool:
        threads.append(threading.get_ident())
        return False

    monkeypatch.setattr(approve_for_me, "profile_binds", _binds)
    await _ask(state, {})
    assert threads and loop not in threads
