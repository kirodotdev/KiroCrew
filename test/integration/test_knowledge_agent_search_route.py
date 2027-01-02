"""``POST /api/knowledge/agent-search`` on the real boot: who reads what.

``local_knowledge_search`` asks this route, and the route reads the caller from the
session its signed token proves, never from the body. Each test drives the booted
gateway the way a managed MCP server does (``X-Internal-Secret`` plus a published
session token) against a library holding one Global document, one for bot A and one
for bot B.
"""

from __future__ import annotations

import asyncio

import pytest

pytestmark = pytest.mark.integration

WORD = "zephyrquartz"
SEARCH = "/api/knowledge/agent-search"


async def _bot(gw, name: str) -> str:
    created = await gw.post_json("/api/agents", {"name": name, "kiro_agent": "kirocrew"})
    assert created["member_id"], created
    return created["member_id"]


async def _session(gw, **body) -> str:
    slot = (await gw.post_json("/api/chat/slots", body))["key"]
    return f"dashboard:{slot}"


async def _library(gw, members: dict[str, str]) -> dict[str, str]:
    """One Global source and one per bot, each holding one matching document."""
    store = gw.state.knowledge_store

    def _fill() -> dict[str, str]:
        ids = {"global": store.add_source("Global docs", "local_folder", "/g")}
        for key, member_id in members.items():
            ids[key] = store.add_source(
                f"{key} docs", "local_folder", f"/{key}", audience=member_id
            )
        for key, sid in ids.items():
            store.add_item(f"{key} note", f"{WORD} lives in the {key} note", "chunk", sid)
        return ids

    return await asyncio.to_thread(_fill)


async def _search(gw, session: str | None, body: dict, *, signed: bool = True) -> tuple[int, dict]:
    if session is None:
        headers = {"X-Internal-Secret": gw.app["local_secret"]}
    elif signed:
        headers = gw.mcp_headers(session)
    else:
        headers = {"X-Internal-Secret": gw.app["local_secret"], "X-Session-Key": session}
    resp = await gw.post(SEARCH, body, headers=headers, auth=False)
    return resp.status, await resp.json()


def _found(answer: dict) -> set[str]:
    return {row["title"].removesuffix(" note") for row in answer["results"]}


@pytest.mark.asyncio
async def test_each_chat_reads_only_what_its_session_may(gateway_boot) -> None:
    async with gateway_boot() as gw:
        members = {"a": await _bot(gw, "ada"), "b": await _bot(gw, "bram")}
        await _library(gw, members)
        sessions = {
            "bot A": (await _session(gw, agent="ada"), {"global", "a"}),
            "bot B": (await _session(gw, agent="bram"), {"global", "b"}),
            "bot A incognito": (
                await _session(gw, agent="ada", memory_mode="incognito"),
                {"global", "a"},
            ),
            "plain chat": (await _session(gw), {"global"}),
        }
        body = {"query": WORD, "limit": 5}
        for label, (session, allowed) in sessions.items():
            status, answer = await _search(gw, session, body)
            assert status == 200, (label, answer)
            assert _found(answer) == allowed, label
        # A session the token does not prove, and no session at all, read Global.
        bot_a = sessions["bot A"][0]
        status, answer = await _search(gw, bot_a, body, signed=False)
        assert status == 200, answer
        assert _found(answer) == {"global"}
        status, answer = await _search(gw, None, body)
        assert status == 200, answer
        assert _found(answer) == {"global"}


@pytest.mark.asyncio
async def test_a_body_that_names_a_member_or_an_audience_changes_nothing(gateway_boot) -> None:
    async with gateway_boot() as gw:
        members = {"a": await _bot(gw, "ada"), "b": await _bot(gw, "bram")}
        await _library(gw, members)
        session = await _session(gw, agent="ada")
        plain = {"query": WORD, "limit": 5}
        _, expected = await _search(gw, session, plain)
        for extra in (
            {"member": members["b"]},
            {"member_id": members["b"]},
            {"audience": members["b"]},
            {"reader": "owner"},
        ):
            status, answer = await _search(gw, session, {**plain, **extra})
            assert status == 200, (extra, answer)
            assert answer == expected, extra
        assert _found(expected) == {"global", "a"}


@pytest.mark.asyncio
async def test_another_bots_source_id_reads_as_absent(gateway_boot) -> None:
    async with gateway_boot() as gw:
        members = {"a": await _bot(gw, "ada"), "b": await _bot(gw, "bram")}
        ids = await _library(gw, members)
        session = await _session(gw, agent="ada")
        _, hidden = await _search(gw, session, {"query": WORD, "source_id": ids["b"]})
        _, missing = await _search(gw, session, {"query": WORD, "source_id": "no-such-id"})
        assert hidden == missing == {"code": "unknown_source", "results": []}
        _, own = await _search(gw, session, {"query": WORD, "source_id": ids["a"]})
        assert _found(own) == {"a"}


@pytest.mark.asyncio
async def test_the_route_checks_the_tools_own_limits(gateway_boot) -> None:
    async with gateway_boot() as gw:
        session = await _session(gw)
        for body in (
            {"query": "x" * 501},
            {"query": "   "},
            {"query": WORD, "limit": 6},
            {"query": WORD, "limit": 0},
            {"query": WORD, "source_id": "x" * 65},
            {"query": WORD, "namespace": "x" * 65},
            {"limit": 3},
        ):
            status, answer = await _search(gw, session, body)
            assert status == 400, (body, answer)
            assert answer["code"] == "invalid_arguments", body


@pytest.mark.asyncio
async def test_a_caller_without_the_internal_secret_is_refused(gateway_boot) -> None:
    async with gateway_boot() as gw:
        session = await _session(gw)
        resp = await gw.post(SEARCH, {"query": WORD}, headers={"X-Session-Key": session})
        assert resp.status in (401, 403), await resp.text()
        resp = await gw.post(SEARCH, {"query": WORD}, auth=False)
        assert resp.status in (401, 403), await resp.text()
