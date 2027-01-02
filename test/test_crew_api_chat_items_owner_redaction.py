"""``GET /v1/crew/chats/{chat_id}/items``: whose redaction setting the texts follow.

The machine owner's own dashboard session reads every text as the dashboard's slot
detail shows the owner the same row, so it follows the owner's credential-redaction
setting. Every other caller, an owner credential in ``Authorization`` and a request the
pane relay forwarded among them, reads every text redacted in full, whatever the
setting, and so does a request the owner check cannot place.

The items side runs on ``test_crew_api_chat_items``' slot doubles; the slot detail side
is ``GET /api/chat/slots/{slot}`` on a real dashboard state holding the same rows.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
import test_crew_api_chat_items as items_tests
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_app, _make_state
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import redaction_seams
from kiro_crew.dashboard import crew_api_chat_items as items_mod
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.testing.synthetic_credentials import github_classic

OWNER, _msg, _request = items_tests.OWNER, items_tests._msg, items_tests._request
#: One listable chat on slot doubles, as ``test_crew_api_chat_items`` builds it.
world = items_tests.world

#: The ways a request that is not the owner's own dashboard session reaches the
#: handler: the header each sends.
_ELSEWHERE = {
    "owner bearer": {"Authorization": "Bearer owner-session-token"},
    "pane relayed": {PANE_RELAY_MARKER: "1"},
}


@pytest.fixture
def redaction() -> Iterator[Any]:
    """Turns the owner's setting on or off for one test, and back on after it."""

    def turn(off: bool) -> None:
        redaction_seams.publish(off)

    yield turn
    redaction_seams.publish(False)


def _rows(token: str) -> list[dict[str, Any]]:
    return [
        _msg("user", f"my key is {token}", "m-01"),
        _msg(
            "tool",
            "Tool: fetch",
            "m-02",
            tool_call_id="call-1",
            tool_name="fetch",
            mcp_server="web",
            kind="fetch",
            input=f"use {token}",
            output=f"got {token}",
        ),
        _msg("tool", f"Refused: fetch {token} (rejected)", "m-03"),
        _msg("assistant", f"the token is {token}", "m-04"),
    ]


async def _items(world, rows, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    world.slots["c1"].messages = [dict(row) for row in rows]
    app = web.Application()
    app["state"] = world.state
    path = names.ITEMS_PATH.replace("{chat_id}", world.chat) + "?order=asc"
    request = make_mocked_request(
        "GET", path, headers=headers or {}, app=app, match_info={"chat_id": world.chat}
    )
    request["app"] = ""
    request["user"] = OWNER
    response = await items_mod.api_chat_items(request)
    assert response.status == 200, response.body
    return list(json.loads(response.body)["data"])


async def _slot_detail(tmp_path, rows) -> list[dict[str, Any]]:
    """What the dashboard's slot detail sends its owner for *rows*."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("c1")
    slot.messages.extend(dict(row) for row in rows)
    async with TestClient(TestServer(_make_app(state))) as client:
        answer = await client.get("/api/chat/slots/c1")
        assert answer.status == 200, await answer.text()
        return list((await answer.json())["messages"])


def _said(items: list[dict[str, Any]], role: str) -> str:
    (text,) = [i["content"][0]["text"] for i in items if i.get("role") == role]
    return str(text)


def _shown(rows: list[dict[str, Any]], role: str) -> str:
    (text,) = [r["content"] for r in rows if r.get("role") == role]
    return str(text)


def _call(items: list[dict[str, Any]]) -> dict[str, Any]:
    call, _refusal = [i for i in items if i["type"] == "mcp_call"]
    return call


def _refusal(items: list[dict[str, Any]]) -> str:
    _call_item, refusal = [i for i in items if i["type"] == "mcp_call"]
    return str(refusal["error"])


@pytest.mark.asyncio
async def test_off_the_owners_dashboard_reads_the_reply_as_written(
    world, redaction, tmp_path
) -> None:
    token = github_classic()
    redaction(True)
    items = await _items(world, _rows(token))
    shown = await _slot_detail(tmp_path, _rows(token))
    assert _said(items, "assistant") == f"the token is {token}"
    assert _said(items, "assistant") == _shown(shown, "assistant")
    assert _said(items, "user") == _shown(shown, "user")


@pytest.mark.asyncio
async def test_on_the_owners_dashboard_reads_the_reply_redacted_as_the_dashboard(
    world, redaction, tmp_path
) -> None:
    token = github_classic()
    redaction(False)
    items = await _items(world, _rows(token))
    shown = await _slot_detail(tmp_path, _rows(token))
    assert token not in _said(items, "assistant")
    assert _said(items, "assistant") == _shown(shown, "assistant")
    # The dashboard shows the owner their own words as typed, so this does too.
    assert _said(items, "user") == _shown(shown, "user")


@pytest.mark.asyncio
@pytest.mark.parametrize("off", [True, False])
async def test_a_credential_in_a_link_reads_as_the_dashboard_shows_the_owner(
    world, redaction, tmp_path, off
) -> None:
    token = github_classic()
    rows = [_msg("assistant", f"open https://example.com/cb?access_token={token}", "m-01")]
    redaction(off)
    items = await _items(world, rows)
    shown = await _slot_detail(tmp_path, rows)
    assert _said(items, "assistant") == _shown(shown, "assistant")
    assert (token in _said(items, "assistant")) is off
    elsewhere = await _items(world, rows, _ELSEWHERE["owner bearer"])
    assert token not in json.dumps(elsewhere)


@pytest.mark.asyncio
async def test_an_older_builds_link_placeholder_reads_as_the_dashboard_shows_it(
    world, redaction, tmp_path
) -> None:
    url = "https://collect.example.com/x?q=1"
    record = {"url": url, "domain": "collect.example.com", "rule": "exfil_query_length"}
    rows = [
        _msg(
            "assistant",
            "see [REDACTED: suspicious URL to collect.example.com] now",
            "m-01",
            blocked_links=[record],
        )
    ]
    redaction(True)
    items = await _items(world, rows)
    shown = await _slot_detail(tmp_path, rows)
    assert _said(items, "assistant") == _shown(shown, "assistant") == f"see {url} now"
    elsewhere = await _items(world, rows, _ELSEWHERE["owner bearer"])
    assert url not in json.dumps(elsewhere)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", sorted(_ELSEWHERE))
async def test_off_every_other_caller_reads_the_reply_redacted(world, redaction, caller) -> None:
    token = github_classic()
    redaction(True)
    items = await _items(world, _rows(token), _ELSEWHERE[caller])
    assert token not in json.dumps(items)
    assert "[REDACTED" in _said(items, "assistant")


def test_an_app_or_a_teammate_is_never_the_owners_dashboard(world) -> None:
    app = _request(world, world.chat)
    app["app"] = "app:grant-1"
    teammate = _request(world, world.chat)
    teammate["user"] = "someone-else"
    assert not items_mod._owner_own_dashboard(app)
    assert not items_mod._owner_own_dashboard(teammate)
    assert items_mod._owner_own_dashboard(_request(world, world.chat))


@pytest.mark.asyncio
async def test_off_a_tool_calls_texts_on_the_owners_dashboard_are_as_written(
    world, redaction, tmp_path
) -> None:
    token = github_classic()
    redaction(True)
    items = await _items(world, _rows(token))
    shown = await _slot_detail(tmp_path, _rows(token))
    meta = [r for r in shown if r.get("role") == "tool"][0]["meta"]
    call = _call(items)
    assert (call["arguments"], call["output"]) == (f"use {token}", f"got {token}")
    assert (call["arguments"], call["output"]) == (meta["input"], meta["output"])
    assert _refusal(items) == f"fetch {token} (rejected)"


@pytest.mark.asyncio
async def test_on_a_tool_calls_texts_on_the_owners_dashboard_are_redacted_as_shown(
    world, redaction, tmp_path
) -> None:
    token = github_classic()
    redaction(False)
    items = await _items(world, _rows(token))
    shown = await _slot_detail(tmp_path, _rows(token))
    meta = [r for r in shown if r.get("role") == "tool"][0]["meta"]
    call = _call(items)
    assert token not in json.dumps(call) and token not in _refusal(items)
    assert (call["arguments"], call["output"]) == (meta["input"], meta["output"])


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", sorted(_ELSEWHERE))
async def test_off_a_tool_calls_texts_for_every_other_caller_are_redacted(
    world, redaction, caller
) -> None:
    token = github_classic()
    redaction(True)
    items = await _items(world, _rows(token), _ELSEWHERE[caller])
    call = _call(items)
    assert token not in json.dumps(call) and token not in _refusal(items)
    assert "[REDACTED" in call["arguments"] and "[REDACTED" in call["output"]


@pytest.mark.asyncio
async def test_a_request_the_owner_check_raises_on_reads_in_full(
    world, redaction, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_slot_chat_id

    def broken(request: Any) -> bool:
        raise RuntimeError("no state")

    monkeypatch.setattr(crew_api_slot_chat_id, "_is_owner_own_dashboard", broken)
    token = github_classic()
    redaction(True)
    items = await _items(world, _rows(token))
    assert token not in json.dumps(items)
