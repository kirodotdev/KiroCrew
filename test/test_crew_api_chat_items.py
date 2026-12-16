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
import yaml
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from jsonschema import Draft202012Validator
from test_crew_api_chats import _grant, _row, _slot
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_chat_items as items_mod
from kiro_crew.dashboard import crew_api_chat_names as names
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard import crew_api_conversations, route_access, slot_list_pass
from kiro_crew.dashboard.crew_api_scopes import ROUTES
from kiro_crew.testing.synthetic_credentials import github_classic

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
ROUTE_KEY = ("GET", names.ITEMS_PATH)
_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_COMPONENTS = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"]
_PUBLIC = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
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
    """One finished turn: its messages, its tool calls and approval (not listed yet), and
    rows that have no item type."""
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

    monkeypatch.setattr(slot_list_pass, "shared_slot_list", _shared)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: _SECRET)
    seen.audit = Mock(spec=["log_api_access"])
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: seen.audit)
    seen.state = SimpleNamespace(owner_id=OWNER, _slots=seen.slots, conversation_log=None)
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


def _audit_rows(world) -> list[dict[str, Any]]:
    return [c.kwargs for c in world.audit.log_api_access.call_args_list]


# ── the route's rows in the tables ───────────────────────────────────────────


def test_the_route_is_owner_only_in_every_table() -> None:
    assert ROUTE_KEY not in crew_api_auth.APP_SERVED_ROUTES
    assert names.ITEMS_PATH in crew_api_auth.app_owner_only_routes()
    assert ROUTES[ROUTE_KEY].scopes == frozenset()
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[names.ITEMS_PATH] == items_mod.OPERATION
    assert route_access.ROUTES[ROUTE_KEY].action == items_mod.OPERATION
    op = _PUBLIC["paths"][names.ITEMS_PATH]["get"]
    assert op["operationId"] == names.ITEMS_OPERATION_ID
    assert (op["x-crew-tier"], op["x-crew-available-to"]) == ("public", ["owner"])


# ── what the owner reads ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_reads_the_chats_messages_in_order(world) -> None:
    status, body = await _read(world, world.chat, "order=asc")
    assert status == 200
    _valid(body)
    # The tool calls and the approval of the turn are not listed yet.
    assert [(item["type"], item["role"]) for item in body["data"]] == [
        ("message", "user"),
        ("message", "assistant"),
    ]
    user, reply = body["data"]
    assert user["content"] == [{"type": "input_text", "text": "run the checks"}]
    assert reply["content"][0]["text"] == "all green"
    assert user["id"].startswith("msg_") and reply["id"].startswith("msg_")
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
            tool_call_id="call-9",
            tool_name="fetch",
            mcp_server="web",
            input=f"use {token}",
            output=f"got {token}",
        ),
    ]
    status, body = await _read(world, world.chat)
    assert status == 200
    assert token not in json.dumps(body)
    assert [i["role"] for i in body["data"]] == ["assistant", "user"]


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
    texts = [i["content"][0]["text"] for i in body["data"]]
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
    assert status == 200 and len(body["data"]) == 2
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
async def test_rows_behind_a_cron_tabs_display_floor_are_not_listed(world, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_utils_slots

    monkeypatch.setattr(chat_utils_slots, "slot_history_key", lambda slot: "cron:job-1")
    world.state.conversation_log = SimpleNamespace(
        get_metadata_status=lambda key: ({"display_floor": "2026-12-15T10:00:08"}, True),
        derive_messages_chained_full_with_keys=lambda key: ([], (key,)),
    )
    slot = world.slots["c1"]
    slot.messages = [*_transcript(), _msg("user", "fresh", "m-20"), _msg("assistant", "ok", "m-21")]
    _, body = await _read(world, world.chat, "order=asc")
    assert [i["content"][0]["text"] for i in body["data"]] == ["fresh", "ok"]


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


#: Each way work holds a chat, as the slot shows it.
_BUSY = {
    "turn": {"running": True, "turn_running": True},
    "reserved": {"running": True},
    "linked cron run": {"linked_turn_running": True},
    "queued send": {"_queue": [{"content": "later"}]},
}


def _kind_row(role: str, meta: dict[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {"role": role, "content": "k", "meta": {"mid": "m-k1", **meta}}
    if role == "tool":
        row["meta"].update(tool_call_id="call-k", kind="execute", done=True)
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize(("role", "meta"), _row_kinds())
@pytest.mark.parametrize("busy", sorted(_BUSY))
async def test_a_busy_chat_lists_nothing_and_an_idle_one_lists_every_row(
    world, role: str, meta: dict[str, Any], busy: str
) -> None:
    from kiro_crew.dashboard.system_notices import SPEECH_ROLES, is_speech_row

    slot = world.slots["c1"]
    finished = [_msg("user", "a", "m-a1"), _msg("assistant", "A", "m-a2")]
    row = _kind_row(role, meta)
    slot.messages = [*finished, row, _msg("assistant", "after", "m-z1")]
    for name, value in _BUSY[busy].items():
        setattr(slot, name, value)
    world.audit.reset_mock()
    request = _request(world, world.chat, "order=asc")
    request["user"] = OWNER
    response = await items_mod.api_chat_items(request)
    body = json.loads(response.body)
    assert (response.status, body["error"]["code"]) == (409, "chat_busy")
    assert response.headers["Retry-After"] == "5"
    assert _audit_rows(world)[0]["resources"] == f"chat={world.chat} found=busy"
    for name in _BUSY[busy]:
        setattr(slot, name, [] if name == "_queue" else False)
    _, idle = await _read(world, world.chat, "order=asc")
    speech = role in SPEECH_ROLES and is_speech_row(role, row["content"], row["meta"])
    types = [i["type"] for i in idle["data"]]
    assert types == ["message", "message", *(["message"] if speech else []), "message"]
    first = idle["data"][0]["id"]
    _, rest = await _read(world, world.chat, f"order=asc&after={first}")
    assert rest["data"] == idle["data"][1:]
    _valid(idle)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "timing", ["busy before", "starts during", "starts and ends during", "idle"]
)
async def test_a_turn_during_the_read_invalidates_the_transcript(
    world, monkeypatch, timing
) -> None:
    slot = world.slots["c1"]
    slot._turn_generation = 7
    slot.running = timing == "busy before"
    reads = []

    async def transcript(state, target):
        assert target is slot
        reads.append(target)
        rows = list(target.messages)
        if timing == "busy before":
            target.running = False
        elif timing in ("starts during", "starts and ends during"):
            target._turn_generation += 1
            target.running = timing == "starts during"
        return rows

    monkeypatch.setattr(items_mod, "_transcript", transcript)
    status, body = await _read(world, world.chat)
    if timing == "idle":
        assert status == 200
        assert len(body["data"]) == 2
    else:
        assert (status, body["error"]["code"]) == (409, "chat_busy")
    assert len(reads) == (0 if timing == "busy before" else 1)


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
