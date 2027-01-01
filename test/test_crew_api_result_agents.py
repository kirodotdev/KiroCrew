"""Which agents can hand in a ``json_schema`` result (``crew_api_result_agents``).

The agent specs are real files in the isolated agents folder. The turn is the stand-in of
``test_crew_api_responses.py``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_crew_api_instance import _catalog, _request
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_responses import MODEL, _ask, _contract_error, _no_slot_left
from test_crew_api_responses import client as _responses_client
from test_crew_api_responses_json_schema import ASKED, GOOD, _turn

from kiro_crew import template_mcp_additions
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.config.sections_session import KiroCrewAgentConfig
from kiro_crew.dashboard import crew_api_instance as instance
from kiro_crew.dashboard import crew_api_result_agents as result_agents

client = _responses_client  # the route fixture of the POST /v1/responses tests

CORE = "kirocrew-core"
WITHHOLDS = {
    "server policy": {"managedToolPolicy": {"excludeServers": [CORE]}},
    "excluded server": {"excludedTools": [f"@{CORE}"]},
    "excluded tools": {"excludedTools": [f"@{CORE}/*"]},
    "deny rule": {
        "permissions": {"rules": [{"capability": "mcp", "effect": "deny", "match": [f"{CORE}/*"]}]}
    },
    "own entry off": {"mcpServers": {CORE: {"command": "kirocrew", "disabled": True}}},
    "empty tool list": {"tools": []},
    "no tool list": {"tools": None},
}
KEEPS = {
    "nothing": {},
    "another server": {"excludedTools": ["@kirocrew-cron"]},
    "one other tool": {"excludedTools": [f"@{CORE}/learn_add"]},
    "a deny rule for other servers": {
        "permissions": {
            "rules": [{"capability": "mcp", "effect": "deny", "match": ["team[ab]-*/*"]}]
        }
    },
    "own entry on": {"mcpServers": {CORE: {"command": "kirocrew"}}},
    "every tool": {"tools": "*"},
    "a narrow tool list": {"tools": ["read", f"@{CORE}/wait"]},
}


def _spec(name: str, more: dict[str, Any], file: str = "") -> None:
    folder = kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    spec = {"name": name, "description": name, "prompt": "Work.", "tools": ["read"], **more}
    spec = {key: value for key, value in spec.items() if value is not None}
    (folder / f"{file or name}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.fixture
def config(monkeypatch) -> KiroCrewConfig:
    """The configuration the agents are read from, with no Bot."""
    config = KiroCrewConfig()
    config.agents.clear()
    monkeypatch.setattr(result_agents.KiroCrewConfig, "load", lambda: config)
    monkeypatch.setattr(
        result_agents,
        "resolve_agent_identity",
        lambda cfg, name: (
            (name, cfg.agents[name].kiro_agent, "") if name in cfg.agents else ("", name, "")
        ),
    )
    monkeypatch.setattr(result_agents, "member_chat_agent", lambda agent: agent)
    return config


@pytest.mark.parametrize("more", WITHHOLDS.values(), ids=WITHHOLDS)
def test_a_spec_that_withholds_core_whole_can_hand_nothing_in(config, more) -> None:
    _spec("closed", more)
    assert result_agents.without_result_tool(["closed"]) == {"closed"}


@pytest.mark.parametrize("more", KEEPS.values(), ids=KEEPS)
def test_any_other_spec_can_hand_a_result_in(config, more) -> None:
    _spec("open", more)
    assert result_agents.without_result_tool(["open"]) == frozenset()


def test_an_empty_tool_list_with_a_server_the_owner_approved_can_hand_a_result_in(config) -> None:
    """The approved server is a tool, so a spawn gives the agent ``kirocrew-core`` too."""
    for name in ("asked", "bare"):
        _spec(name, {"tools": []})
    entry = {"command": "/opt/fetch/bin/mcp-fetch", "args": []}
    template_mcp_additions.add_addition("asked", "fetch", entry, approved_by="owner", card_id="c1")
    assert result_agents.without_result_tool(["asked", "bare"]) == {"bare"}


def test_a_spec_that_cannot_be_read_withholds_nothing(config) -> None:
    kiro_agents_dir().mkdir(parents=True, exist_ok=True)
    (kiro_agents_dir() / "broken.json").write_text("{", encoding="utf-8")
    assert result_agents.without_result_tool(["broken", "absent"]) == frozenset()


def test_a_spec_nested_too_deep_to_copy_leaves_the_other_agents_judged(config) -> None:
    deep = json.loads("[" * 900 + "]" * 900)
    _spec("deep", {"tools": [], "metadata": deep})
    _spec("bare", {"tools": []})
    entry = {"command": "/opt/fetch/bin/mcp-fetch", "args": []}
    template_mcp_additions.add_addition("deep", "fetch", entry, approved_by="owner", card_id="c1")
    assert result_agents.without_result_tool(["deep", "bare"]) == {"bare"}


def test_the_spec_that_declares_the_name_is_the_one_judged(config) -> None:
    """The file of that name may declare another agent."""
    _spec("open", {}, file="pkg-open")
    folder = kiro_agents_dir()
    closed = {"name": "other", "prompt": "Work.", **WITHHOLDS["excluded server"]}
    (folder / "open.json").write_text(json.dumps(closed), encoding="utf-8")
    (folder / "nameless.json").write_text(
        json.dumps({"prompt": "Work.", **WITHHOLDS["excluded server"]}), encoding="utf-8"
    )
    asked = ["open", "other", "nameless"]
    assert result_agents.without_result_tool(asked) == {"other", "nameless"}


def test_two_specs_that_declare_one_name_are_left_to_the_turn(config) -> None:
    """No session starts on such a name, so nothing is said about it here."""
    _spec("twice", WITHHOLDS["excluded server"])
    folder = kiro_agents_dir()
    (folder / "pkg-twice.json").write_text(json.dumps({"name": "twice"}), encoding="utf-8")
    assert result_agents.without_result_tool(["twice"]) == frozenset()


def test_many_agents_are_judged_with_one_read_of_each_spec(config, monkeypatch) -> None:
    from kiro_crew.agent_discovery_parts import spec_reads, spec_snapshot

    names = [f"agent-{n}" for n in range(20)]
    for name in names:
        _spec(name, WITHHOLDS["excluded server"] if name == "agent-7" else {})
    reads: list[str] = []
    real = spec_reads._read_agent_spec

    def _counted(path, **labels):
        reads.append(path.name)
        return real(path, **labels)

    for module in (spec_reads, spec_snapshot):
        monkeypatch.setattr(module, "_read_agent_spec", _counted)
    assert result_agents.without_result_tool(names) == {"agent-7"}
    assert sorted(reads) == sorted(f"{name}.json" for name in names)


def test_a_bot_is_judged_by_the_agent_its_chat_runs_on(config) -> None:
    _spec("closed", WITHHOLDS["excluded server"])
    _spec("open", {})
    config.agents["Scout"] = KiroCrewAgentConfig(kiro_agent="closed")
    config.agents["Ranger"] = KiroCrewAgentConfig(kiro_agent="open")
    assert result_agents.without_result_tool(["Scout", "Ranger", "open"]) == {"Scout"}


@pytest.mark.asyncio
async def test_capabilities_say_it_for_each_agent(config, monkeypatch) -> None:
    _spec("closed", WITHHOLDS["server policy"])
    _spec("open", {})
    _catalog(monkeypatch, ["closed", "open"])
    agents = json.loads((await instance.api_capabilities(_request())).body)["agents"]
    assert {name: row["structured_output"] for name, row in agents.items()} == {
        "closed": False,
        "open": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("more", [{}, {"stream": True}, {"background": True}])
async def test_a_request_it_cannot_answer_is_refused_before_a_turn(
    client, config, monkeypatch, more
) -> None:
    _spec(MODEL, WITHHOLDS["excluded server"])
    turn = _turn(client, monkeypatch, [GOOD])
    response, body = await _ask(client, {**ASKED, **more})
    _contract_error(response, body, 422, "capability_unavailable")
    assert turn.entered == []
    _no_slot_left(client)


@pytest.mark.asyncio
async def test_the_same_agent_still_answers_in_text(client, config, monkeypatch) -> None:
    _spec(MODEL, WITHHOLDS["excluded server"])
    response, body = await _ask(client)
    assert (response.status, body["status"]) == (200, "completed")
