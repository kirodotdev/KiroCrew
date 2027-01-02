"""``command_picture`` is listed only in a chat whose harness runs it with no approval card."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import command_picture_grant as grant
from kiro_crew import decision_cards_note as note
from kiro_crew import mcp_mate_decision_cards as cards
from kiro_crew import mcp_shared
from kiro_crew import mcp_shared_listing as listing
from kiro_crew import mcp_shared_policy as shared
from kiro_crew.agent_sdk import backends as b
from kiro_crew.mcp_listing_gateway import _policy_of

CHAT = "dashboard:member-ada"
AGENT = "kirocrew-conductor"
OLD_GRANTS = ["@kirocrew-mate/decision_card", "@kirocrew-mate/decision_card_list"]


@pytest.fixture(name="spec")
def _spec(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "name": AGENT,
        "mcpServers": {"kirocrew-mate": {"command": "kirocrew", "args": ["mcp-mate"]}},
        "tools": ["@kirocrew-mate"],
        "allowedTools": [*OLD_GRANTS, grant.REF],
    }
    monkeypatch.setattr("kiro_crew.mcp_server_policy._agent_spec", lambda agent: spec)
    return spec


@pytest.mark.parametrize("backend", [b.ACP_BACKEND_KIRO, b.ACP_BACKEND_KAS])
def test_a_granted_chat_lists_it_on_a_harness_that_takes_the_grant(
    spec: dict[str, Any], backend: str
) -> None:
    assert grant.runs_unasked(CHAT, AGENT, backend)
    spec["allowedTools"] = ["@kirocrew-mate"]
    assert grant.runs_unasked(CHAT, AGENT, backend)


@pytest.mark.parametrize("backend", sorted(b.ACP_BACKENDS_KNOWN))
def test_no_grant_lists_nothing_on_any_harness(spec: dict[str, Any], backend: str) -> None:
    spec["allowedTools"] = OLD_GRANTS  # a private copy made before the tool
    assert not grant.runs_unasked(CHAT, AGENT, backend)
    del spec["allowedTools"]
    assert not grant.runs_unasked(CHAT, AGENT, backend)


@pytest.mark.parametrize(
    "backend", sorted(b.ACP_BACKENDS_KNOWN - {b.ACP_BACKEND_KIRO, b.ACP_BACKEND_KAS})
)
def test_a_harness_that_is_not_handed_the_grants_lists_nothing(
    spec: dict[str, Any], backend: str
) -> None:
    assert not grant.runs_unasked(CHAT, AGENT, backend)


@pytest.mark.parametrize("backend", [b.ACP_BACKEND_KIRO, b.ACP_BACKEND_KAS])
def test_what_cannot_be_read_or_is_held_back_lists_nothing(
    spec: dict[str, Any], backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as held:
        held.setattr("kiro_crew.platform.governance.may_skip_gate_now", lambda ref: False)
        assert not grant.runs_unasked(CHAT, AGENT, backend)
    with monkeypatch.context() as gone:
        gone.setattr("kiro_crew.mcp_server_policy._agent_spec", lambda agent: None)
        assert not grant.runs_unasked(CHAT, AGENT, backend)

    def torn(agent: str) -> None:
        raise OSError("torn")

    monkeypatch.setattr("kiro_crew.mcp_server_policy._agent_spec", torn)
    assert not grant.runs_unasked(CHAT, AGENT, backend)


def test_an_authored_ask_holds_the_grant_on_kas(spec: dict[str, Any]) -> None:
    ask = {"capability": "mcp", "match": ["kirocrew-mate/command_picture"], "effect": "ask"}
    spec["permissions"] = {"rules": [ask]}
    assert not grant.runs_unasked(CHAT, AGENT, b.ACP_BACKEND_KAS)


@pytest.mark.parametrize(
    ("chosen", "running", "listed"),
    [
        (b.ACP_BACKEND_KAS, None, True),
        (b.ACP_BACKEND_KAS, b.ACP_BACKEND_KIRO, True),
        (b.ACP_BACKEND_KAS, b.ACP_BACKEND_CLAUDE, False),
        (b.ACP_BACKEND_CLAUDE, b.ACP_BACKEND_KAS, False),
    ],
)
def test_the_running_and_the_chosen_harness_must_both_take_it(
    spec: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    chosen: str,
    running: str | None,
    listed: bool,
) -> None:
    monkeypatch.setattr(note, "bot_chat_agent", lambda key, cfg: AGENT if key == CHAT else "")
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers.configured_backend_for_session",
        lambda key, cfg: chosen,
    )
    assert grant.bot_chat_lists_it(CHAT, running) is listed
    assert not grant.bot_chat_lists_it("dashboard:chat-1", running)


def _names(policy: shared.ToolPolicy, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", lambda *a, **k: policy)
    told = listing.listable_tools(grant.SERVER, cards.definitions, None, applies_policy=True)
    return [tool["name"] for tool in told]


def test_only_a_policy_that_says_true_lists_it_and_no_other_tool_moves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    everything = [tool["name"] for tool in cards.definitions()]
    rest = [name for name in everything if name != grant.TOOL]
    assert len(rest) == len(everything) - 1
    for answer, want in (
        ({grant.POLICY_KEY: True}, everything),
        ({grant.POLICY_KEY: "true"}, rest),
        ({}, rest),
        (None, rest),
    ):
        policy = _policy_of(answer)
        assert policy is not None
        assert _names(policy, monkeypatch) == want
    # A policy nobody could read lists every tool but this one.
    assert _names(shared.ToolPolicy(frozenset(), "gateway_error"), monkeypatch) == rest
    # An exclusion still takes it off a chat that may use it.
    told = _policy_of({grant.POLICY_KEY: True, "exclude": [grant.TOOL]})
    assert told is not None and _names(told, monkeypatch) == rest
    other = [{"name": grant.TOOL}]
    assert listing.within_policy("someone-else", other, shared.ToolPolicy(frozenset(), "")) == other


def test_only_the_gateway_gives_it() -> None:
    assert grant.with_command_picture(None, True) == {grant.POLICY_KEY: True}
    assert grant.with_command_picture({"exclude": ["x"], grant.POLICY_KEY: True}, False) == {
        "exclude": ["x"]
    }
    assert grant.with_command_picture(None, False) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_the_policy_route_says_so_for_a_bots_own_chat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, listed: bool
) -> None:
    from kiro_crew.dashboard.handlers import sessions

    asked: list[tuple[str, str | None]] = []

    def lists(key: str, running: str | None) -> bool:
        asked.append((key, running))
        return listed

    monkeypatch.setattr(grant, "bot_chat_lists_it", lists)
    monkeypatch.setattr(sessions, "kiro_agents_dir", lambda: tmp_path)
    monkeypatch.setattr(sessions, "_sel", lambda: SimpleNamespace(log_api_access=lambda **_k: None))
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda *a, **k: None)

    class _Request(dict):  # type: ignore[type-arg]
        query: dict[str, str] = {}

    async def read(key: str) -> dict[str, Any]:
        request = _Request(internal_auth=True, peer_verified=True)
        request.headers = {"X-Session-Key": key}  # type: ignore[attr-defined]
        request.app = {  # type: ignore[attr-defined]
            "state": SimpleNamespace(
                get_slot=lambda _k: SimpleNamespace(agent="ada", _origin="user", _app="", key="x"),
                sessions=SimpleNamespace(get_provider=lambda _k: None, get_agent=lambda _k: "ada"),
                subagents=None,
            )
        }
        response = await sessions.api_session_tool_policy(request)  # type: ignore[arg-type]
        assert response.status == 200, response.body
        return dict(json.loads(response.body))  # type: ignore[arg-type]

    assert (await read(CHAT)).get(grant.POLICY_KEY) is (True if listed else None)
    assert asked == [(CHAT, None)]
    # No other session is asked about, and none is given it.
    assert grant.POLICY_KEY not in await read("dashboard:chat-1")
    assert asked == [(CHAT, None)]


def test_the_guidance_names_it_only_where_it_is_listed(
    spec: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.acp.types import PROVIDER_LABEL_BY_BACKEND

    monkeypatch.setattr(note, "_carries_note", lambda *a: True)

    def told(backend: str) -> str:
        return note.note_for(CHAT, AGENT, None, str(PROVIDER_LABEL_BY_BACKEND[backend]))

    for backend in (b.ACP_BACKEND_KIRO, b.ACP_BACKEND_KAS):
        assert told(backend).count(note.PICTURE_GUIDANCE) == 1
    assert grant.TOOL not in told(b.ACP_BACKEND_CLAUDE)
    assert grant.TOOL not in note.note_for(CHAT, AGENT, None, None)
    spec["allowedTools"] = OLD_GRANTS
    assert grant.TOOL not in told(b.ACP_BACKEND_KAS)
    # Without that sentence the paragraph is the same.
    spec["allowedTools"] = [grant.REF]
    assert told(b.ACP_BACKEND_KIRO).replace(note.PICTURE_GUIDANCE, "") == note.GUIDANCE


def test_a_list_reads_the_answer_again_and_a_failed_read_leaves_it_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chat keeps its key when its engine or its grants change, so a kept yes is old."""
    kept = shared.ToolPolicy(frozenset({"decision_card_list"}), "", command_picture=True)
    now = [shared.ToolPolicy(frozenset(), "")]

    def resolve(*_: Any, ignore_cached: bool = False, **__: Any) -> shared.ToolPolicy:
        return now[0] if ignore_cached else kept

    monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", resolve)

    def names() -> list[str]:
        told = listing.listable_tools(grant.SERVER, cards.definitions, None, applies_policy=True)
        return [tool["name"] for tool in told]

    rest = [tool["name"] for tool in cards.definitions() if tool["name"] != grant.TOOL]
    assert names() == rest
    now[0] = shared.ToolPolicy(frozenset(), "resolution_failed")
    assert names() == [name for name in rest if name != "decision_card_list"]


def test_asking_again_goes_past_the_kept_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(shared._excluded_tools_by_session, CHAT, frozenset({"kept"}))
    shared._command_picture_sessions.add(CHAT)
    monkeypatch.setattr(shared, "_last_failure_time", shared.time.monotonic())
    monkeypatch.setattr(shared, "_last_probe_time", shared.time.monotonic())
    assert shared._resolve_tool_policy(CHAT).command_picture
    again = shared._resolve_tool_policy(CHAT, ignore_cached=True)
    assert again.unresolved and not again.command_picture
    assert shared._resolve_tool_policy(CHAT).excluded == {"kept"}
