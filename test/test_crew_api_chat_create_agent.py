"""``POST /v1/crew/chats`` with a body: the agent or Bot, the language model and the effort.

A real dashboard create over a real config and agent folder; only the engine is a double.
The chat is compared with the one the dashboard's own create makes for the same pick.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from test_crew_api_chat_create import KEY, _Crew, crew, seen  # noqa: F401 -- fixtures

from kiro_crew import model_registry
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO
from kiro_crew.agent_discovery import _kiro_agents_dir, clear_list_agents_cache
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.dashboard import chat_handlers, crew_api_chat_edit
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_models

SERVED = ["claude-sonnet-4.5", "deepseek-3.2"]
#: A Bot, an agent template, and a Bot whose name a template has too.
BOT, TEMPLATE, BOTH = "scout", "reviewer", "twin"


@pytest_asyncio.fixture
async def picks(crew: _Crew, monkeypatch) -> _Crew:  # noqa: F811 -- the fixture
    """*crew* with Bots and agents to pick, and a list of models its engine serves."""
    folder = _kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for name in (TEMPLATE, BOTH, "behind-the-bots"):
        spec = {"name": name, "description": "", "prompt": "Help.", "tools": []}
        (folder / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")
    cfg = KiroCrewConfig.load()
    for name in (BOT, BOTH):
        cfg.agents[name] = KiroCrewAgentConfig(kiro_agent="behind-the-bots")
    cfg.save()
    clear_list_agents_cache()
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {"acp": list(SERVED)})
    crew.http.app.router._frozen = False
    crew.http.app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
    return crew


def _only_slot(crew: _Crew) -> Any:  # noqa: F811 -- the argument
    [slot] = crew.state._slots.values()
    return slot


def _row(crew: _Crew, key: str) -> dict[str, Any]:  # noqa: F811 -- the argument
    """The sidebar row of a chat, without what tells two chats apart."""
    row = dict(crew.state.serialize_slot(crew.state._slots[key]))
    own = {
        "key",
        "history_key",
        "title",
        "created",
        "created_at",
        "last_activity",
        "incarnation",
        "row_identity",
        "tags_revision",
    }
    row["attribution"] = {k: v for k, v in row["attribution"].items() if k != "created_at"}
    return {name: value for name, value in row.items() if name not in own}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "typed"),
    [
        ({"model": BOT}, {"agent": BOT, "agent_kind": "member"}),
        ({"model": TEMPLATE}, {"agent": TEMPLATE, "agent_kind": "template"}),
        ({"model": BOTH}, {"agent": BOTH, "agent_kind": "member"}),
        ({"llm": "deepseek-3.2"}, {"model": "deepseek-3.2"}),
        ({"reasoning_effort": "high"}, {"reasoning_effort": "high"}),
        ({"llm": "", "reasoning_effort": ""}, {}),
        (
            {"model": BOT, "llm": "deepseek-3.2", "reasoning_effort": "max"},
            {
                "agent": BOT,
                "agent_kind": "member",
                "model": "deepseek-3.2",
                "reasoning_effort": "max",
            },
        ),
    ],
)
async def test_the_chat_is_the_one_the_dashboard_makes(picks, body, typed) -> None:
    made = await picks.post(body)
    ours = _only_slot(picks).key
    if "model" in body:
        assert made["model"] == body["model"]
    resp = await picks.http.post("/api/chat/slots", json=typed)
    theirs = (await resp.json())["key"]
    assert resp.status < 300 and theirs != ours
    # The approval mode is in the row: the pick never loosens it beyond the dashboard's.
    assert _row(picks, ours) == _row(picks, theirs)
    picks.restart()
    assert [row["model"] for row in await picks.listed() if row["id"] == made["id"]] == [
        made["model"]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"llm": "deepseek-3.2", "reasoning_effort": "high"},
        {"model": BOT, "llm": "deepseek-3.2", "reasoning_effort": "max"},
        {"model": TEMPLATE, "reasoning_effort": "low"},
    ],
    ids=repr,
)
async def test_a_restart_right_after_the_201_keeps_all_the_chat_was_made_with(picks, body) -> None:
    """No periodic save ran: what the restart reads is what the create wrote."""
    made = await picks.post(body, headers=KEY)
    key = _only_slot(picks).key
    before = _row(picks, key)
    picks.restart()
    assert _row(picks, key) == before
    assert (before["model"], before["reasoning_effort"]) == (
        body.get("llm", ""),
        body.get("reasoning_effort", ""),
    )
    assert await picks.listed() == [made]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [{"return_value": False}, {"side_effect": OSError("full")}])
async def test_a_choice_that_is_not_on_disk_is_not_a_201(picks, monkeypatch, failure) -> None:
    body = {"llm": "deepseek-3.2", "reasoning_effort": "high"}
    with monkeypatch.context() as full:
        full.setattr(chat_handlers, "_persist_birth_line", AsyncMock(**failure))
        answer = await picks.post(body, status=503, headers=KEY)
    assert answer["error"]["code"] == "instance_unavailable" and picks.nothing_kept()
    await picks.post(body, headers=KEY)


#: An id of Claude Code on Bedrock, with a version after a colon.
BEDROCK = "us.anthropic.claude-sonnet-4-20250514-v1:0"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "llm", "served"),
    [
        (ACP_BACKEND_CLAUDE, BEDROCK, True),
        (ACP_BACKEND_KIRO, BEDROCK, False),
        (ACP_BACKEND_KIRO, "deepseek-3.2", True),
        (ACP_BACKEND_KIRO, "auto", True),
        # A name of the registry, which this engine has no id for: a turn could not run it.
        (ACP_BACKEND_KIRO, "fable-5-1m", False),
    ],
)
async def test_create_and_edit_take_the_same_language_models(
    picks, monkeypatch, backend, llm, served
) -> None:
    starts_on = AsyncMock(return_value=backend)
    monkeypatch.setattr(chat_handlers, "_configured_backend_for_slot", starts_on)
    monkeypatch.setattr(chat_handlers, "configured_backend_for_session", lambda *_: backend)
    picks.http.app.router.add_patch(names.CHAT_PATH, crew_api_chat_edit.api_chat_edit)
    plain = await picks.post()
    path = names.CHAT_PATH.replace("{chat_id}", plain["id"])
    edited = await picks.http.patch(path, json={"llm": llm})
    assert (edited.status == 200) is served, await edited.text()
    made = await picks.post({"llm": llm}, status=201 if served else 400)
    if served:
        assert list(picks.state._slots.values())[-1].model == llm
    else:
        assert made["error"]["code"] == "model_unavailable" and len(picks.state._slots) == 1


@pytest.mark.asyncio
async def test_a_bot_made_during_the_call_is_not_half_seen(picks, monkeypatch) -> None:
    """One look at the roster answers both which agent runs and what the 201 names."""
    rows = MagicMock(side_effect=[[crew_api_models._row(BOT, "bot", "")], []])
    monkeypatch.setattr(crew_api_models, "usable_models", rows)
    assert (await picks.post({"model": BOT}))["model"] == BOT


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["nobody", "", "behind-the-bot", "../reviewer", "auto"])
async def test_an_agent_that_is_not_listed_makes_no_chat(picks, seen, name) -> None:  # noqa: F811
    await picks.refused({"model": name}, 404, "model_not_found", headers=KEY)
    assert seen == [] and picks.nothing_kept()


@pytest.mark.asyncio
async def test_an_agent_gone_since_it_was_listed_is_not_replaced(picks, monkeypatch) -> None:
    stale = [crew_api_models._row("gone", "agent", "")]
    monkeypatch.setattr(crew_api_models, "usable_models", lambda: stale)
    await picks.refused({"model": "gone"}, 404, "model_not_found", headers=KEY)
    assert picks.nothing_kept()


@pytest.mark.asyncio
async def test_a_list_that_cannot_be_read_makes_no_chat(picks, monkeypatch) -> None:
    monkeypatch.setattr(crew_api_models, "usable_models", MagicMock(side_effect=OSError("disk")))
    await picks.refused({"model": BOT}, 503, "instance_unavailable", headers=KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [None, BOT, TEMPLATE])
async def test_a_language_model_the_engine_does_not_serve_makes_no_chat(picks, model) -> None:
    body = {"llm": "no-such-model"} | ({"model": model} if model else {})
    await picks.refused(body, 400, "model_unavailable", headers=KEY)
    assert picks.nothing_kept()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"model": None},
        {"model": ["scout"]},
        {"model": {"id": BOT, "prompt": "x"}},
        {"llm": None},
        {"llm": 5},
        {"llm": "two words"},
        {"reasoning_effort": None},
        {"reasoning_effort": "extreme"},
        {"reasoning_effort": "High"},
        {"model": BOT, "approval_mode": "yolo"},
        {"model": BOT, "agent_kind": "member"},
        {"model": BOT, "prompt": "You are"},
        {"llm": "deepseek-3.2", "refuse_unserved_model": False},
    ],
    ids=repr,
)
async def test_a_value_the_route_does_not_take_is_400(picks, seen, body) -> None:  # noqa: F811
    await picks.refused(body, 400, "invalid_request")
    assert seen == []


@pytest.mark.asyncio
async def test_a_retry_gets_the_first_chat_also_when_its_agent_is_gone(picks, monkeypatch) -> None:
    made = await picks.post({"model": TEMPLATE}, headers=KEY)
    monkeypatch.setattr(crew_api_models, "usable_models", list)
    assert await picks.post({"model": TEMPLATE}, headers=KEY) == made
    other = await picks.post({"model": BOT}, status=422, headers=KEY)
    assert other["error"]["code"] == "idempotency_key_reused" and len(picks.state._slots) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["X-Test-User", "X-Test-Grant", "X-Test-App"])
async def test_a_body_opens_the_route_to_nobody_else(picks, seen, header) -> None:  # noqa: F811
    await picks.refused({"model": BOT}, 403, "owner_only", headers={header: "someone-else"})
    assert seen == []
