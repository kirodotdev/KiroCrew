"""``GET /v1/crew/chats/{chat_id}/items``: one listed chat's finished turns, to the owner.

The handler is called with what token auth publishes for the machine owner, on live
slot doubles that hold this test's own transcript rows, with the sidebar's slot rows
replaced as in ``test_crew_api_chats.py``. Token auth is driven with a real app
credential to show that no app reaches the handler.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from jsonschema import Draft202012Validator
from test_crew_api_chats import _grant, _row, _slot
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture
from yaml_helpers import load_yaml_file

from kiro_crew.dashboard import chat_handlers, crew_api_auth
from kiro_crew.dashboard import crew_api_chat_items as items_mod
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import crew_api_conversations, route_access, slot_list_pass
from kiro_crew.dashboard.crew_api_scopes import ROUTES
from kiro_crew.dashboard.crew_tool_data import FIELDS
from kiro_crew.testing.synthetic_credentials import github_classic

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
#: What ``crew`` of a call holds when its row keeps nothing the engine said.
UNSAID = {name: None for name in FIELDS}
ROUTE_KEY = ("GET", names.ITEMS_PATH)
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = load_yaml_file(_SPEC / "components.yaml")["components"]
_PUBLIC = load_yaml_file(_SPEC / "crew-public.yaml")
_SECRET = b"s" * 32


def _msg(role: str, content: str, mid: str, **meta: Any) -> dict[str, Any]:
    return {
        "role": role,
        "content": content,
        "ts": f"2026-12-15T10:00:{mid[-2:]}",
        "meta": {"mid": mid, **meta},
    }


def _tool(mid: str, call: str, **meta: Any) -> dict[str, Any]:
    return _msg("tool", "Tool: run", mid, tool_call_id=call, kind="execute", **meta)


def _permission(mid: str) -> dict[str, Any]:
    cls = {"request_id": "9001", "tool_name": "shell", "tool_input": "ls", "resolved": "approved"}
    return {"role": "permission", "content": "shell", "cls": json.dumps(cls), "meta": {"mid": mid}}


def _transcript() -> list[dict[str, Any]]:
    """One finished turn: its messages, its tool calls and approval, and rows that have
    no item type."""
    return [
        _msg("user", "run the checks", "m-01"),
        _tool("m-02", "call-1", input="ls"),
        _permission("m-03"),
        # The same call again once it ran: one item.
        _tool("m-04", "call-1", input="ls", done=True),
        _msg(
            "tool",
            "Tool: browser",
            "m-05",
            tool_call_id="call-2",
            tool_name="browser",
            mcp_server="kirocrew-core",
            input='{"op": "navigate"}',
            output="opened",
            done=True,
        ),
        _msg("assistant", "", "m-06", kind="compaction"),
        {"role": "notice", "content": "note", "meta": {"mid": "m-07"}},
        {"role": "queued", "content": "later", "meta": {}},
        {"role": "streaming", "content": "par", "cls": "msg msg-a"},
        _msg("assistant", "all green", "m-08"),
    ]


class _State:
    """A dashboard state double the running turn records can be kept against."""

    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)


@pytest.fixture
def world(monkeypatch) -> SimpleNamespace:
    """One listable chat with a finished turn, and one incognito chat."""
    seen = SimpleNamespace(rows=[_row("c1", 1), _row("secret", 2, memory_mode="incognito")])
    seen.slots = {
        row["key"]: _slot(
            key=row["key"],
            messages=_transcript(),
            _disk_older_count=0,
            running=False,
            turn_running=False,
            window_pending=False,
        )
        for row in seen.rows
    }

    async def _shared(state, *, include_check_status=False, dashboard_user=False):
        return [dict(row) for row in seen.rows]

    def _serialize(slot, **_: Any) -> dict[str, Any]:
        return dict(next(row for row in seen.rows if row["key"] == slot.key))

    # The chat list's rows; one chat's read judges each slot and builds its own.
    monkeypatch.setattr(slot_list_pass, "shared_slot_list", _shared)
    monkeypatch.setattr(
        rows_mod, "visibility_fields", lambda _state, slots: [_serialize(slot) for slot in slots]
    )
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: _SECRET)
    seen.audit = Mock(spec=["log_api_access"])
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: seen.audit)
    seen.state = _State(
        owner_id=OWNER,
        _slots=seen.slots,
        conversation_log=None,
        serialize_slot=_serialize,
        _drop_orphaned_mcp_report=lambda _slot: None,
    )
    seen.chat = rows_mod.chat_id(rows_mod.id_key(_SECRET), "dashboard:c1")
    seen.hidden = rows_mod.chat_id(rows_mod.id_key(_SECRET), "dashboard:secret")
    return seen


def _request(world, chat: str, query: str = "") -> web.Request:
    app = web.Application()
    app["state"] = world.state
    path = names.ITEMS_PATH.replace("{chat_id}", chat) + (f"?{query}" if query else "")
    request = make_mocked_request("GET", path, app=app, match_info={"chat_id": chat})
    request["app"] = ""
    request["user"] = OWNER
    return request


async def _read(world, chat: str, query: str = "", user: str = OWNER) -> tuple[int, Any]:
    request = _request(world, chat, query)
    request["user"] = user
    response = await items_mod.api_chat_items(request)
    assert response.headers["X-Request-Id"].startswith("req_")
    return response.status, json.loads(response.body)


def _valid(body: Any) -> None:
    schema = {"$ref": "#/components/schemas/ChatItemList", "components": _COMPONENTS}
    Draft202012Validator(schema).validate(body)


def _texts(body: Any) -> list[str]:
    return [i["content"][0]["text"] for i in body["data"] if i["type"] == "message"]


def _audit_rows(world) -> list[dict[str, Any]]:
    return [c.kwargs for c in world.audit.log_api_access.call_args_list]


# ── the route's rows in the tables ───────────────────────────────────────────


def test_the_route_is_one_row_in_every_table() -> None:
    # Served to an app with ``chats:write`` on its own chats (``crew_api_app_chats``).
    assert ROUTE_KEY in crew_api_auth.APP_SERVED_ROUTES
    assert names.ITEMS_PATH not in crew_api_auth.app_owner_only_routes()
    assert ROUTES[ROUTE_KEY].scopes == frozenset({"chats:write"})
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[names.ITEMS_PATH] == items_mod.OPERATION
    assert route_access.ROUTES[ROUTE_KEY].action == items_mod.OPERATION
    op = _PUBLIC["paths"][names.ITEMS_PATH]["get"]
    assert op["operationId"] == names.ITEMS_OPERATION_ID
    assert (op["x-crew-tier"], op["x-crew-available-to"]) == ("public", ["owner", "teammate"])


# ── what the owner reads ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_reads_the_chats_messages_in_order(world) -> None:
    status, body = await _read(world, world.chat, "order=asc")
    assert status == 200
    _valid(body)
    assert [item["type"] for item in body["data"]] == [
        "message",
        "mcp_call",
        "mcp_call",
        "message",
    ]
    user, shell, browser, reply = body["data"]
    assert user["content"] == [{"type": "input_text", "text": "run the checks"}]
    assert reply["content"][0]["text"] == "all green"
    assert user["id"].startswith("msg_") and reply["id"].startswith("msg_")
    # Two rows of one call are one item; the approval adds none.
    assert {k: v for k, v in shell.items() if k != "id"} == {
        "type": "mcp_call",
        "server_label": "builtin",
        "name": "run",
        "arguments": "ls",
        "output": None,
        "error": None,
        "crew": {"ts": "2026-12-15T10:00:02", "tool_call_id": "call-1", **UNSAID},
    }
    assert {k: v for k, v in browser.items() if k != "id"} == {
        "type": "mcp_call",
        "server_label": "kirocrew-core",
        "name": "browser",
        "arguments": '{"op": "navigate"}',
        "output": "opened",
        "error": None,
        "crew": {"ts": "2026-12-15T10:00:05", "tool_call_id": "call-2", **UNSAID},
    }
    assert shell["id"].startswith("mcp_") and shell["id"] != browser["id"]
    assert (body["has_more"], body["first_id"], body["last_id"]) == (False, user["id"], reply["id"])


@pytest.mark.asyncio
async def test_desc_is_the_default_and_reverses_asc(world) -> None:
    _, asc = await _read(world, world.chat, "order=asc")
    _, default = await _read(world, world.chat)
    assert [i["id"] for i in default["data"]] == [i["id"] for i in reversed(asc["data"])]


@pytest.mark.asyncio
async def test_an_item_id_stays_when_an_earlier_row_leaves_the_window(world) -> None:
    _, first = await _read(world, world.chat, "order=asc")
    world.slots["c1"].messages = world.slots["c1"].messages[1:]
    _, later = await _read(world, world.chat, "order=asc")
    assert [i["id"] for i in later["data"]] == [i["id"] for i in first["data"][1:]]


def test_the_id_of_a_sent_message_is_not_its_items_id() -> None:
    """Both read ``msg_`` and 32 hex digits, and the contract says that they differ."""
    sent = "msg_" + "0" * 32  # what ``POST .../messages`` answers and stores as ``sendId``
    (item,) = items_mod._items([_msg("user", "hello", "m-01", sendId=sent)], b"k", "h")
    assert re.fullmatch(r"msg_[0-9a-f]{32}", item["id"]) and item["id"] != sent


@pytest.mark.asyncio
async def test_a_non_ascii_id_is_not_found_and_audited(world) -> None:
    status, body = await _read(world, "chat_" + "\u00e9" * 32)
    assert (status, body["error"]["code"]) == (404, "not_found")
    (row,) = _audit_rows(world)
    assert row["resources"] == "chat=invalid found=no"


@pytest.mark.asyncio
async def test_unknown_and_unlisted_ids_get_one_answer_and_one_audit_row(world) -> None:
    nobody = "chat_" + "0" * 32
    answers = []
    for chat in (nobody, world.hidden):
        world.audit.reset_mock()
        status, body = await _read(world, chat)
        del body["error"]["request_id"]
        (row,) = _audit_rows(world)
        answers.append((status, body, {**row, "resources": row["resources"].replace(chat, "<id>")}))
    assert answers[0] == answers[1]
    assert answers[0][0] == 404 and answers[0][1]["error"]["code"] == "not_found"
    assert answers[0][2]["resources"] == "chat=<id> found=no"


@pytest.mark.asyncio
async def test_a_chat_switched_to_incognito_is_not_found(world) -> None:
    assert (await _read(world, world.chat))[0] == 200
    world.rows[0]["memory_mode"] = "incognito"
    status, body = await _read(world, world.chat)
    assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
async def test_a_found_read_is_audited_with_ids_and_no_text(world) -> None:
    await _read(world, world.chat)
    (row,) = _audit_rows(world)
    assert (row["outcome"], row["resources"]) == ("allowed", f"chat={world.chat} found=yes")
    assert "run the checks" not in json.dumps(row)


@pytest.mark.asyncio
async def test_a_teammate_is_403_owner_only(world) -> None:
    status, body = await _read(world, world.chat, user="someone-else")
    assert (status, body["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope", ["chats:list", "conversations:read", "chats:list responses:write"]
)
async def test_an_app_credential_is_403_before_the_handler(store, clock, scope) -> None:
    # No scope a grant can hold now opens it: ``chats:write`` is not one yet.
    tokens = _grant(store, clock, scope)
    path = names.ITEMS_PATH.replace("{chat_id}", "chat_" + "0" * 32)
    resp, _, ran = await kit._send(path=path, headers=kit._bearer(tokens["access_token"]))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "owner_only")


# ── paging ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_pages_join_to_the_whole_list(world, order) -> None:
    _, whole = await _read(world, world.chat, f"order={order}")
    joined, after = [], None
    while True:
        query = f"order={order}&limit=2" + (f"&after={after}" if after else "")
        status, page = await _read(world, world.chat, query)
        assert status == 200 and len(page["data"]) <= 2
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    assert joined == whole["data"]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_a_page_stops_at_the_byte_budget_and_pages_on(world, order) -> None:
    # 60 finished calls of about 40 KB of output each: about 2.4 MB in all.
    output = "a line of output\n" * 2_400
    world.slots["c1"].messages = [_msg("user", "run them", "m-0000")] + [
        _tool(f"m-{n:04d}", f"call-{n}", output=output, done=True) for n in range(1, 61)
    ]
    joined, after = [], None
    while True:
        query = f"order={order}&limit=100" + (f"&after={after}" if after else "")
        response = await items_mod.api_chat_items(_request(world, world.chat, query))
        page = json.loads(response.body)
        # The items, and the envelope's own few fields.
        assert response.status == 200
        assert len(response.body) < chat_handlers.SLOT_DETAIL_PAGE_BYTE_BUDGET + 500
        assert page["last_id"] == page["data"][-1]["id"]
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    # Every item once, in order: nothing left out between two pages, nothing repeated.
    oldest_first = joined if order == "asc" else joined[::-1]
    calls = [f"call-{n}" for n in range(1, 61)]
    assert [i["crew"].get("tool_call_id") for i in oldest_first] == [None, *calls]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_a_byte_cut_never_ends_a_page_on_a_repeated_id(world, order) -> None:
    # Two sends that kept one client mid are two items with one id, between two calls
    # that are each over the budget alone.
    output = "a line of output\n" * (chat_handlers.SLOT_DETAIL_PAGE_BYTE_BUDGET // 16)
    world.slots["c1"].messages = [
        _msg("user", "start", "m-0000"),
        _tool("m-0001", "call-1", output=output, done=True),
        _msg("user", "send it", "m-0002"),
        _msg("user", "send it again", "m-0002"),
        _tool("m-0003", "call-2", output=output, done=True),
        _msg("assistant", "sent", "m-0004"),
        _msg("user", "thanks", "m-0005"),
    ]
    joined, after = [], None
    for _ in range(20):
        query = f"order={order}&limit=100" + (f"&after={after}" if after else "")
        response = await items_mod.api_chat_items(_request(world, world.chat, query))
        page = json.loads(response.body)
        assert response.status == 200
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    assert not page["has_more"]
    # Every item once, in order.
    oldest_first = joined if order == "asc" else joined[::-1]
    shown = [i["crew"].get("tool_call_id") or i["content"][0]["text"] for i in oldest_first]
    assert shown == ["start", "call-1", "send it", "send it again", "call-2", "sent", "thanks"]
    assert oldest_first[2]["id"] == oldest_first[3]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_a_page_with_more_never_ends_on_a_repeated_id(world, order) -> None:
    # Two calls of a bit over half the budget each, between two sends that kept one
    # client mid. The byte cut shifts the count pages, so in either order a full page of
    # three ends on the second send in page order, and after=last_id names the first.
    output = "a line of output\n" * (chat_handlers.SLOT_DETAIL_PAGE_BYTE_BUDGET // 32)
    world.slots["c1"].messages = [
        _msg("user", "start", "m-0000"),
        _msg("user", "send", "m-0001"),
        _msg("assistant", "sending", "m-0002"),
        _tool("m-0003", "call-1", output=output, done=True),
        _tool("m-0004", "call-2", output=output, done=True),
        _msg("assistant", "sent", "m-0005"),
        _msg("user", "send again", "m-0001"),
        _msg("assistant", "done", "m-0006"),
    ]
    joined, after = [], None
    for _ in range(20):
        query = f"order={order}&limit=3" + (f"&after={after}" if after else "")
        response = await items_mod.api_chat_items(_request(world, world.chat, query))
        page = json.loads(response.body)
        assert response.status == 200
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    assert not page["has_more"]
    # Every item once, in order.
    oldest_first = joined if order == "asc" else joined[::-1]
    shown = [i["crew"].get("tool_call_id") or i["content"][0]["text"] for i in oldest_first]
    assert shown == ["start", "send", "sending", "call-1", "call-2", "sent", "send again", "done"]
    assert oldest_first[1]["id"] == oldest_first[6]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_a_page_of_repeated_ids_alone_is_not_cut(world, order) -> None:
    # Four sends that kept one client mid, each a bit over half the budget, around one
    # reply. Read past the reply, the last two sends are a page whose every id an item
    # before it has: it goes whole, over the budget, and the reading ends.
    big = "word " * (chat_handlers.SLOT_DETAIL_PAGE_BYTE_BUDGET // 8)
    world.slots["c1"].messages = [
        _msg("user", big, "m-0001"),
        _msg("user", big + " again", "m-0001"),
        _msg("assistant", "on it", "m-0002"),
        _msg("user", big + " once more", "m-0001"),
        _msg("user", big + " and again", "m-0001"),
    ]
    joined, after = [], None
    for _ in range(20):
        query = f"order={order}&limit=100" + (f"&after={after}" if after else "")
        response = await items_mod.api_chat_items(_request(world, world.chat, query))
        page = json.loads(response.body)
        assert response.status == 200
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    assert not page["has_more"]
    # Every item once, in order.
    oldest_first = joined if order == "asc" else joined[::-1]
    shown = [i["content"][0]["text"].removeprefix(big) for i in oldest_first]
    assert shown == ["", " again", "on it", " once more", " and again"]
    assert len({oldest_first[n]["id"] for n in (0, 1, 3, 4)}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=101", "limit=x", "order=up", "after=msg_" + "0" * 32],
)
async def test_the_query_is_checked(world, query) -> None:
    status, body = await _read(world, world.chat, query)
    assert (status, body["error"]["code"]) == (400, "invalid_request")


# ── text and loading ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_credential_in_a_message_is_redacted(world) -> None:
    token = github_classic()
    world.slots["c1"].messages = [
        _msg("user", "hi", "m-01"),
        _msg("assistant", f"the token is {token}", "m-02"),
        _msg(
            "tool",
            "Tool: fetch",
            "m-03",
            # A stored call id is redacted like every other meta string.
            tool_call_id=f"call-{token}",
            tool_name="fetch",
            mcp_server="web",
            input=f"use {token}",
            output=f"got {token}",
        ),
    ]
    status, body = await _read(world, world.chat)
    assert status == 200
    assert token not in json.dumps(body)
    assert [i.get("role", i["type"]) for i in body["data"]] == ["mcp_call", "assistant", "user"]


@pytest.mark.asyncio
async def test_archived_and_older_rows_come_first_and_unsaved_rows_last(world) -> None:
    # A size rotation archived the first turn; the full read puts it first.
    archived = [_msg("user", "first question", "m-90"), _msg("assistant", "first answer", "m-91")]
    reads: list[str] = []

    def derive_full(history_key: str) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
        reads.append(history_key)
        return [*archived, *_transcript()], (history_key,)

    world.state.conversation_log = SimpleNamespace(
        derive_messages_chained_full_with_keys=derive_full
    )
    slot = world.slots["c1"]
    slot._disk_older_count = len(archived)
    # A reply the window holds that no save has written yet.
    slot.messages = [*_transcript(), _msg("assistant", "not saved yet", "m-99")]
    _, body = await _read(world, world.chat, "order=asc")
    texts = _texts(body)
    assert texts == [
        "first question",
        "first answer",
        "run the checks",
        "all green",
        "not saved yet",
    ]
    assert reads == ["dashboard:c1"]


@pytest.mark.asyncio
async def test_the_window_load_never_runs_on_the_loop_thread(world) -> None:
    loop_thread = threading.get_ident()
    threads: list[int] = []
    slot = world.slots["c1"]
    full = slot.messages
    slot.messages = []
    slot.window_pending = True

    def read(target):
        threads.append(threading.get_ident())
        return (full,)

    def load_window(rows):
        slot.messages, slot.window_pending = rows, False

    slot._lazy_window = SimpleNamespace(read=read)
    slot.load_window = load_window
    status, body = await _read(world, world.chat)
    assert status == 200 and len(body["data"]) == 4
    assert threads and loop_thread not in threads
    assert asyncio.get_running_loop()


def _written_roles() -> set[str]:
    """Every role the dashboard writes a row with: the literal roles of its appends
    and row dicts, and the roles its own tables declare."""
    from kiro_crew.dashboard.state_parts.transcript_rows import _TRANSIENT_ROLES
    from kiro_crew.dashboard.system_notices import TURN_ROW_ROLES

    patterns = (
        re.compile(r'\bslot\.append\(\s*"([a-z_]+)"'),
        re.compile(r'append_and_surface\(\s*\w+,\s*\w+,\s*"([a-z_]+)"'),
        re.compile(r'"role":\s*"([a-z_]+)"'),
    )
    root = Path(__file__).resolve().parents[1] / "src/kiro_crew/dashboard"
    found = set(TURN_ROW_ROLES) | set(_TRANSIENT_ROLES)
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        found.update(m.group(1) for pattern in patterns for m in pattern.finditer(text))
    return found


@pytest.mark.asyncio
async def test_rows_behind_a_cron_tabs_display_floor_are_not_listed(world) -> None:
    world.slots["c1"].linked_session_key = world.rows[0]["history_key"] = "cron:job-1"
    chat = rows_mod.chat_id(rows_mod.id_key(_SECRET), "cron:job-1")
    world.state.conversation_log = SimpleNamespace(
        get_metadata_status=lambda key: ({"display_floor": "2026-12-15T10:00:08"}, True),
        derive_messages_chained_full_with_keys=lambda key: ([], (key,)),
    )
    slot = world.slots["c1"]
    slot.messages = [*_transcript(), _msg("user", "fresh", "m-20"), _msg("assistant", "ok", "m-21")]
    _, body = await _read(world, chat, "order=asc")
    assert _texts(body) == ["fresh", "ok"]


def _row_kinds() -> list[tuple[str, dict[str, Any]]]:
    """Every row kind: each role, each ``inject`` kind, and the steer and parked-send
    variants, the ways a turn starts or waits."""
    from kiro_crew.dashboard.state_parts.transcript_rows import _TURN_INJECT_KINDS

    roles = _written_roles()
    assert roles
    assert {"user", "assistant"} <= roles
    kinds: list[tuple[str, dict[str, Any]]] = [(role, {}) for role in sorted(roles)]
    kinds += [("inject", {"injectKind": kind}) for kind in sorted(_TURN_INJECT_KINDS)]
    kinds += [("user", {"steer": True}), ("nudge", {"steer": True})]
    kinds += [("user", {"queuedEntryId": "q-1"})]
    return kinds


#: Each way work holds a chat with no running turn record, as the slot shows it.
_HELD = {
    "reserved": {"running": True},
    "queued send": {"_queue": [{"content": "later"}]},
}


def _kind_row(role: str, meta: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {"role": role, "content": "k", "meta": {"mid": "m-k1", **meta}}
    if role == "tool":
        row["content"] = "Tool: k"
        row["meta"].update(tool_call_id="call-k", kind="execute", done=True)
    return row


def _open(world, slot: Any, turn: int, mid: str) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream

    slot.running = True
    crew_api_chat_stream.open_turn(world.state, slot, turn, mid)


def _close(world, slot: Any, turn: int) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream

    crew_api_chat_stream.close_turn(world.state, slot.key, turn, "completed")
    slot.running = False


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "meta"), _row_kinds())
async def test_a_running_turns_rows_are_left_out_until_it_ends(
    world, role: str, meta: dict[str, Any]
) -> None:
    from kiro_crew.dashboard.system_notices import SPEECH_ROLES, is_speech_row

    slot = world.slots["c1"]
    finished = [_msg("user", "a", "m-a1"), _msg("assistant", "A", "m-a2")]
    prompt = _msg("user", "next", "m-b1")
    row = _kind_row(role, meta)
    slot.messages = [*finished, prompt]
    _open(world, slot, 2, "m-b1")
    slot.messages += [row, _msg("assistant", "after", "m-z1")]
    world.audit.reset_mock()
    status, running = await _read(world, world.chat, "order=asc")
    assert status == 200
    assert _texts(running) == ["a", "A", "next"]
    assert _audit_rows(world)[0]["resources"] == f"chat={world.chat} found=yes"
    _close(world, slot, 2)
    _, idle = await _read(world, world.chat, "order=asc")
    speech = role in SPEECH_ROLES and is_speech_row(role, row["content"], row["meta"])
    types = [i["type"] for i in idle["data"]]
    middle = ["message"] if speech else (["mcp_call"] if role == "tool" else [])
    assert types == ["message", "message", "message", *middle, "message"]
    # The ids of the rows listed while the turn ran stay the same.
    assert [i["id"] for i in idle["data"][:3]] == [i["id"] for i in running["data"]]
    _valid(running)
    _valid(idle)


@pytest.mark.asyncio
@pytest.mark.parametrize("held", sorted(_HELD))
async def test_work_with_no_turn_open_yet_lists_every_row(world, held: str) -> None:
    slot = world.slots["c1"]
    for name, value in _HELD[held].items():
        setattr(slot, name, value)
    status, body = await _read(world, world.chat, "order=asc")
    assert status == 200
    assert _texts(body) == ["run the checks", "all green"]


@pytest.mark.asyncio
async def test_a_turn_past_its_stream_text_bound_still_hides_its_rows(world, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream

    monkeypatch.setattr(crew_api_chat_stream, "MAX_TEXT_CHARS", 4)
    slot = world.slots["c1"]
    slot.messages = [_msg("user", "go", "m-01")]
    _open(world, slot, 1, "m-01")
    crew_api_chat_stream.note_text(world.state, slot.key, "far too long")
    assert crew_api_chat_stream.running(world.state, slot.key) is None
    slot.messages.append(_msg("assistant", "partial", "m-02"))
    _, body = await _read(world, world.chat, "order=asc")
    assert _texts(body) == ["go"]


@pytest.mark.asyncio
@pytest.mark.parametrize("opened_at", ["", "m-gone"])
async def test_a_turn_whose_opening_row_cannot_be_placed_is_busy(world, opened_at: str) -> None:
    slot = world.slots["c1"]
    _open(world, slot, 1, opened_at)
    world.audit.reset_mock()
    request = _request(world, world.chat)
    response = await items_mod.api_chat_items(request)
    body = json.loads(response.body)
    assert (response.status, body["error"]["code"]) == (409, "chat_busy")
    assert response.headers["Retry-After"] == "5"
    assert _audit_rows(world)[0]["resources"] == f"chat={world.chat} found=busy"
    assert "run the checks" not in json.dumps(body)


@pytest.mark.asyncio
async def test_a_cron_run_on_the_linked_session_is_busy(world) -> None:
    world.slots["c1"].linked_turn_running = True
    status, body = await _read(world, world.chat)
    assert (status, body["error"]["code"]) == (409, "chat_busy")
    world.slots["c1"].linked_turn_running = False
    assert (await _read(world, world.chat))[0] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "timing", ["turn opens during", "starts and ends during", "turn ends during", "idle"]
)
async def test_a_turn_starting_or_ending_during_the_read_is_busy(
    world, monkeypatch, timing
) -> None:
    from kiro_crew.dashboard import crew_api_chat_stream

    slot = world.slots["c1"]
    slot._turn_generation = 7
    if timing == "turn ends during":
        _open(world, slot, 3, "m-01")
    reads = []

    async def transcript(state, target):
        assert target is slot
        reads.append(target)
        rows = list(target.messages)
        if timing == "turn opens during":
            _open(world, target, 4, "m-08")
        elif timing == "starts and ends during":
            target._turn_generation += 1
        elif timing == "turn ends during":
            crew_api_chat_stream.close_turn(world.state, target.key, 3, "completed")
            target.running = False
        return rows

    monkeypatch.setattr(items_mod, "_transcript", transcript)
    status, body = await _read(world, world.chat)
    if timing == "idle":
        assert status == 200
        assert len(body["data"]) == 4
    else:
        assert (status, body["error"]["code"]) == (409, "chat_busy")
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_approvals_are_listed_on_their_calls(world) -> None:
    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "go", "m-01"),
        _tool("m-02", "call-1", input="rm -rf build"),
        _msg("tool", "Approved: run", "m-03", tool_call_id="call-1"),
        _tool("m-04", "call-2", input="push"),
        _msg("tool", "Refused: run (rejected)", "m-05", tool_call_id="call-2"),
        # A refusal that names no call is a call of its own.
        _msg("tool", "Refused: deploy (rejected)", "m-06"),
        _msg("assistant", "stopped", "m-07"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    calls = [i for i in body["data"] if i["type"] == "mcp_call"]
    assert [(c["name"], c["arguments"], c["error"]) for c in calls] == [
        ("run", "rm -rf build", None),
        ("run", "push", "run (rejected)"),
        ("deploy (rejected)", "", "deploy (rejected)"),
    ]
    assert not any(i["type"] == "mcp_approval_request" for i in body["data"])
    _valid(body)


@pytest.mark.asyncio
async def test_an_id_a_later_turn_reuses_is_another_call(world) -> None:
    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "one", "m-01"),
        _tool("m-02", "fake-tool-1", input="first"),
        _msg("assistant", "ok", "m-03"),
        _msg("user", "steer", "m-04", steer=True),
        _tool("m-05", "fake-tool-1", input="first again"),
        _msg("user", "two", "m-06"),
        _tool("m-07", "fake-tool-1", input="second"),
        _msg("assistant", "ok", "m-08"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    calls = [i["arguments"] for i in body["data"] if i["type"] == "mcp_call"]
    assert calls == ["first again", "second"]


@pytest.mark.asyncio
async def test_a_refusal_notice_inside_the_turn_keeps_the_call_whole(world) -> None:
    from kiro_crew.dashboard.state_parts.injected_turns import REFUSAL_INBAND_RECOVERY_PREFIX

    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "deploy it", "m-01"),
        _tool("m-02", "call-1", input="deploy"),
        # As ``deny_chokepoints._steer_policy_notice`` writes it: an ``inject`` row
        # with no ``injectKind``, between the call and its refusal.
        _msg("inject", f"{REFUSAL_INBAND_RECOVERY_PREFIX} policy\nblocked", "m-03"),
        _msg("tool", "Refused: run (rejected)", "m-04", tool_call_id="call-1"),
        _msg("assistant", "it was blocked", "m-05"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    calls = [i for i in body["data"] if i["type"] == "mcp_call"]
    assert len(calls) == 1
    assert calls[0]["arguments"] == "deploy"
    assert calls[0]["error"] == "run (rejected)"


@pytest.mark.asyncio
async def test_a_queued_send_inside_the_turn_keeps_the_call_whole(world) -> None:
    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "deploy it", "m-01"),
        _tool("m-02", "call-1", input="deploy"),
        _msg("user", "next task", "m-03", queuedEntryId="queued-1"),
        _msg("tool", "Refused: run (rejected)", "m-04", tool_call_id="call-1"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    calls = [i for i in body["data"] if i["type"] == "mcp_call"]
    assert len(calls) == 1
    assert calls[0]["arguments"] == "deploy"
    assert calls[0]["error"] == "run (rejected)"


@pytest.mark.asyncio
async def test_rows_the_chat_does_not_draw_as_speech_are_not_listed(world) -> None:
    from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY, SUBAGENT_COMPLETION_PREFIX

    facts = {"kind": "single", "agentId": "a1", "outcome": "ok"}
    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "go", "m-01"),
        _msg(
            "user",
            SUBAGENT_COMPLETION_PREFIX + " task finished",
            "m-02",
            **{SUBAGENT_COMPLETION_META_KEY: facts},
        ),
        _msg("assistant", "\u200b", "m-03"),
        _msg("assistant", "done", "m-04"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    assert [i["content"][0]["text"] for i in body["data"]] == ["go", "done"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("raised", "status"), [("withheld", 404), ("busy", 409)])
async def test_a_transcript_the_derivation_seam_refuses_is_not_listed(
    world, raised: str, status: int
) -> None:
    from kiro_crew.history import TranscriptBusy, TranscriptWithheld

    error = TranscriptBusy("locked") if raised == "busy" else TranscriptWithheld("restricted")

    def derive_full(history_key: str) -> tuple[list[dict[str, Any]], tuple[str, ...]]:
        raise error

    world.state.conversation_log = SimpleNamespace(
        derive_messages_chained_full_with_keys=derive_full
    )
    got, body = await _read(world, world.chat)
    assert got == status
    assert body["error"]["code"] == ("chat_busy" if raised == "busy" else "not_found")
    assert "run the checks" not in json.dumps(body)


# ── row times and tool call ids ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_message_carries_its_rows_time_unchanged(world) -> None:
    slot = world.slots["c1"]
    slot.messages = [
        {**_msg("user", "go", "m-01"), "ts": "2026-12-15T10:00:01.123456+00:00"},
        _msg("assistant", "done", "m-02"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    assert [i["crew"] for i in body["data"]] == [
        {"ts": "2026-12-15T10:00:01.123456+00:00"},
        {"ts": "2026-12-15T10:00:02"},
    ]
    _valid(body)


@pytest.mark.asyncio
async def test_a_call_carries_its_opening_rows_time_and_its_id(world) -> None:
    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "go", "m-01"),
        _tool("m-02", "call-7", input="push"),
        _tool("m-03", "call-7", input="push", output="denied", done=True),
        _msg("tool", "Refused: run (rejected)", "m-04", tool_call_id="call-7"),
        _msg("assistant", "stopped", "m-05"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    (call,) = [i for i in body["data"] if i["type"] == "mcp_call"]
    assert call["crew"] == {"ts": "2026-12-15T10:00:02", "tool_call_id": "call-7", **UNSAID}
    assert (call["output"], call["error"]) == ("denied", "run (rejected)")
    _valid(body)


@pytest.mark.asyncio
async def test_a_call_that_names_no_id_carries_null(world) -> None:
    slot = world.slots["c1"]
    slot.messages = [
        _msg("user", "go", "m-01"),
        _msg("tool", "Tool: run", "m-02", kind="execute", input="ls"),
        _msg("tool", "Tool: run", "m-03", tool_call_id="", kind="execute", input="pwd"),
        _msg("tool", "Refused: deploy (rejected)", "m-04"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    calls = [i["crew"] for i in body["data"] if i["type"] == "mcp_call"]
    assert calls == [
        {"ts": "2026-12-15T10:00:02", "tool_call_id": None, **UNSAID},
        {"ts": "2026-12-15T10:00:03", "tool_call_id": None, **UNSAID},
        {"ts": "2026-12-15T10:00:04", "tool_call_id": None, **UNSAID},
    ]
    _valid(body)


@pytest.mark.asyncio
async def test_a_row_with_no_time_carries_null(world) -> None:
    def untimed(row: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in row.items() if k != "ts"}

    slot = world.slots["c1"]
    slot.messages = [
        untimed(_msg("user", "go", "m-01")),
        untimed(_tool("m-02", "call-1", input="ls")),
        {**_msg("assistant", "done", "m-03"), "ts": ""},
    ]
    _, body = await _read(world, world.chat, "order=asc")
    assert [i["crew"] for i in body["data"]] == [
        {"ts": None},
        {"ts": None, "tool_call_id": "call-1", **UNSAID},
        {"ts": None},
    ]
    _valid(body)


@pytest.mark.asyncio
async def test_a_stored_time_is_redacted(world) -> None:
    token = github_classic()
    world.slots["c1"].messages = [{**_msg("user", "go", "m-01"), "ts": f"at {token}"}]
    _, body = await _read(world, world.chat)
    assert token not in json.dumps(body)
    assert body["data"][0]["crew"]["ts"]
