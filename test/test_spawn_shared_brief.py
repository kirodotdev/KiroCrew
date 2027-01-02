"""``shared_brief``: what every sub-agent of one call must know, written once by the caller.

Each sub-agent is sent its own part first and the shared text after it, so a run is still
named by what is its own wherever the start of its task is shown.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.mcp_tools.spawn import AGENT_NOT_FOUND_CODE, member_text, spawn_sub_agents
from kiro_crew.validation import MAX_LONG_STRING

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

SHARED = "Repo: /srv/app. Change no file. Report path:line for each finding."


@pytest.fixture
def lost() -> list[dict[str, Any]]:
    """Every ``POST /api/spawn/lost`` body: one task of a batch that is never sent."""
    return []


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch, lost: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every ``POST /api/spawn`` body a tool sends, each answered as accepted."""
    bodies: list[dict[str, Any]] = []

    def post(path: str, body: dict[str, Any], *_a: Any, **_k: Any) -> dict[str, Any]:
        if path == "/api/spawn":
            bodies.append(body)
            return {"id": f"a{len(bodies)}"}
        if path == "/api/spawn/lost":
            lost.append(body)
        return {}

    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:chat-1")
    return bodies


def _tasks(bodies: list[dict[str, Any]]) -> list[str]:
    return [body["task"] for body in bodies]


def _room(shared: str) -> int:
    """How long an own part may be beside *shared*."""
    return MAX_LONG_STRING - (len(member_text("x", shared)) - 1)


def test_each_sub_agent_gets_its_own_part_first_and_the_shared_text_once() -> None:
    text = member_text("Check auth.\n", f"\n{SHARED}\n")
    assert text.startswith("Check auth.\n\n")
    assert text.endswith(SHARED)
    assert text.count(SHARED) == 1


@pytest.mark.parametrize("shared", ["", " \n"])
def test_no_shared_text_leaves_a_task_byte_identical(shared: str) -> None:
    assert member_text(" Check auth. \n", shared) == " Check auth. \n"


def test_spawn_run_sends_it_with_every_task(sent: list[dict[str, Any]]) -> None:
    mcp_core._call_tool(
        "spawn_run",
        {"tasks": ["Check auth.", {"task": "Check billing.", "label": "billing"}, " "]}
        | {"shared_brief": SHARED},
    )
    assert _tasks(sent) == [
        member_text("Check auth.", SHARED),
        member_text("Check billing.", SHARED),
    ]
    # The gateway reads whole tasks: it has no second place to look for the rest of one.
    assert all("shared_brief" not in body for body in sent)


def test_one_task_takes_it_too(sent: list[dict[str, Any]]) -> None:
    mcp_core._call_tool("spawn_run", {"task": "Check auth.", "shared_brief": SHARED})
    assert _tasks(sent) == [member_text("Check auth.", SHARED)]


def test_the_reply_names_each_task_by_its_own_words_alone(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Started, refused by the gateway, or not posted because its agent was just refused."""
    accept = mcp_core._post

    def post(path: str, body: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        if path == "/api/spawn" and body["agent"] == "ghost":
            return {"error": "no such agent", "code": AGENT_NOT_FOUND_CODE}
        return accept(path, body, *args, **kwargs)

    monkeypatch.setattr(mcp_core, "_post", post)
    reply = mcp_core._call_tool(
        "spawn_run",
        {"tasks": ["Check auth.", "Check billing.", "Check search."]}
        | {"agents": ["reader", "ghost", "ghost"], "shared_brief": SHARED},
    )
    lines = reply.splitlines()
    assert "  a1 (reader): Check auth." in lines
    assert "  - Check billing.: no such agent" in lines
    assert "  - Check search.: not dispatched - agent 'ghost' refused above" in lines
    assert "was also told" not in reply


def test_a_shared_text_alone_starts_nothing(sent: list[dict[str, Any]]) -> None:
    reply = mcp_core._call_tool("spawn_run", {"shared_brief": SHARED})
    assert reply == "Error: task or tasks is required"
    assert sent == []


def test_the_refusal_of_task_beside_tasks_names_it(sent: list[dict[str, Any]]) -> None:
    reply = mcp_core._call_tool("spawn_run", {"task": SHARED, "tasks": ["Check auth."]})
    assert "into shared_brief" in reply
    assert sent == []


def _refusal(number: int) -> str:
    """What is said of task *number* when it is one character too long beside the brief."""
    return (
        f"task {number} and shared_brief together exceed max length {MAX_LONG_STRING} "
        f"(got {MAX_LONG_STRING + 1}, trim 1 chars)"
    )


@pytest.mark.parametrize("long_at", [0, 1, 2])
def test_spawn_run_refuses_only_the_task_that_is_too_long(
    sent: list[dict[str, Any]], lost: list[dict[str, Any]], long_at: int
) -> None:
    """Its siblings start with their own agents and overrides, wherever it stands."""
    tasks = [
        {"task": "Check auth.", "label": "auth"},
        {"task": "Check billing.", "label": "billing", "reasoning_effort": "high"},
        {"task": "Check search.", "label": "search"},
    ]
    agents = ["reader", "writer", "tester"]
    siblings = [
        (agents[i], task["label"], task.get("reasoning_effort"), member_text(task["task"], SHARED))
        for i, task in enumerate(tasks)
        if i != long_at
    ]
    tasks[long_at]["task"] = "a" * (_room(SHARED) + 1)
    reply = mcp_core._call_tool(
        "spawn_run", {"tasks": tasks, "agents": agents, "shared_brief": SHARED}
    )
    assert [
        (body["agent"], body["label"], body.get("reasoning_effort"), body["task"]) for body in sent
    ] == siblings
    # The batch counts the two that are sent, so nothing waits for the third or announces it.
    assert {body["batch_total"] for body in sent} == {2}
    assert len({body["batch_id"] for body in sent}) == 1
    assert lost == []
    assert "Spawned 2 subagent(s)." in reply
    assert f"Error: 1 task(s) failed to start:\n  - {_refusal(long_at + 1)}: aaa" in reply


def test_the_only_task_left_starts_as_a_run_of_its_own(
    sent: list[dict[str, Any]], lost: list[dict[str, Any]]
) -> None:
    """Ten refusals of a silent call tell its caller alone: the gateway sees one run."""
    long = "a" * (_room(SHARED) + 1)
    reply = mcp_core._call_tool(
        "spawn_run", {"tasks": [long] * 10 + ["ok"], "shared_brief": SHARED, "silent": True}
    )
    assert _tasks(sent) == [member_text("ok", SHARED)] and sent[0]["silent"] is True
    assert "batch_id" not in sent[0] and lost == []
    assert "Error: 10 task(s) failed to start:" in reply


@pytest.mark.parametrize("blank", ["", " "])
def test_a_refusal_counts_the_blank_entry_before_it(sent: list[dict[str, Any]], blank: str) -> None:
    """The number is the task's place in the call, as its writer sees it."""
    long = "a" * (_room(SHARED) + 1)
    reply = mcp_core._call_tool("spawn_run", {"tasks": [blank, "ok", long], "shared_brief": SHARED})
    assert _tasks(sent) == [member_text("ok", SHARED)]
    assert f"  - {_refusal(3)}: aaa" in reply


@pytest.mark.parametrize("count", [1, 3])
def test_spawn_run_with_no_task_left_is_an_error_and_posts_nothing(
    sent: list[dict[str, Any]], lost: list[dict[str, Any]], count: int
) -> None:
    """The gateway has seen no member of the batch, so a report would only announce failures."""
    long = "a" * (_room(SHARED) + 1)
    own = {"task": long} if count == 1 else {"tasks": [long] * count}
    reply = mcp_core._call_tool("spawn_run", own | {"shared_brief": SHARED})
    assert reply.splitlines() == [
        f"Error: {count} task(s) failed to start; none of the requested subagents were started:",
        *(f"  - {_refusal(number)}" for number in range(1, count + 1)),
    ]
    assert sent == [] and lost == []


def test_a_task_that_fills_the_bound_with_the_brief_is_sent_whole(
    sent: list[dict[str, Any]], lost: list[dict[str, Any]]
) -> None:
    fits = "a" * _room(SHARED)
    mcp_core._call_tool("spawn_run", {"tasks": ["ok", fits], "shared_brief": SHARED})
    assert _tasks(sent) == [member_text("ok", SHARED), member_text(fits, SHARED)]
    assert len(_tasks(sent)[1]) == MAX_LONG_STRING
    assert lost == []


def test_spawn_sub_agents_sends_it_with_every_prompt(sent: list[dict[str, Any]]) -> None:
    step = spawn_sub_agents(
        "spawn_sub_agents",
        {
            "agents": [{"prompt": "Check auth."}, {"prompt": " "}, {"prompt": "Check billing."}],
            "shared_brief": SHARED,
        },
    )
    assert isinstance(step, DeferredTool)
    assert step.step() is None and step.step() is None
    assert _tasks(sent) == [
        member_text("Check auth.", SHARED),
        member_text("Check billing.", SHARED),
    ]


def test_spawn_sub_agents_refuses_only_the_prompt_that_is_too_long(
    sent: list[dict[str, Any]],
) -> None:
    long = "a" * (_room(SHARED) + 1)
    step = spawn_sub_agents(
        "spawn_sub_agents",
        {"agents": [{"prompt": long}, {"prompt": "Check auth."}], "shared_brief": SHARED},
    )
    assert isinstance(step, DeferredTool)
    assert step.step() is None
    assert _tasks(sent) == [member_text("Check auth.", SHARED)]
    assert step.sa_errors == [
        f"agents[0].prompt with shared_brief: exceeds max length {MAX_LONG_STRING} "
        f"(got {MAX_LONG_STRING + 1}, trim 1 chars)"
    ]


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        ({"error": "no such agent"}, "Check auth.: no such agent"),
        ({"error": "reset", "transport_error": True}, "Check auth.: reset"),
        ({}, "Check auth.: spawn returned no agent id"),
    ],
    ids=["refused", "unknown", "no id"],
)
def test_spawn_sub_agents_names_a_prompt_by_its_own_words_alone(
    sent: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any], line: str
) -> None:
    monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_k: answer)
    step = spawn_sub_agents(
        "spawn_sub_agents", {"agents": [{"prompt": " Check auth.\n"}], "shared_brief": SHARED}
    )
    assert isinstance(step, DeferredTool)
    step.step()
    assert step.sa_errors + step.sa_unknown == [line]


def test_both_tools_describe_it_in_the_same_words() -> None:
    listed = {tool["name"]: tool["inputSchema"]["properties"] for tool in mcp_core._list_tools()}
    run, blocking = (listed[name]["shared_brief"] for name in ("spawn_run", "spawn_sub_agents"))
    assert run == blocking
    assert run["maxLength"] == MAX_LONG_STRING
    assert "`shared_brief`" in listed["spawn_run"]["tasks"]["description"]
