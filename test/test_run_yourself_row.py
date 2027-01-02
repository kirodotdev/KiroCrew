"""The command a reply hands to the owner, on the owner's views of the slot list alone."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state, close_before_resume
from teammate_caller import enable_teammates, publish_relay_teammate, publish_teammate

from kiro_crew.dashboard import redaction_audience
from kiro_crew.dashboard import run_yourself_fence as fence
from kiro_crew.dashboard import slot_projection, ws_event_scope
from kiro_crew.dashboard.chat import api_chat_slot_create
from kiro_crew.dashboard.chat_handlers import close_slot
from kiro_crew.dashboard.chat_persistence import (
    rehydrate_slot_from_history_async,
    save_slot_off_loop,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.security import redact_credentials, redaction_switch
from kiro_crew.shared_crew.attribution import restore_from_metadata, stamp_creator
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, ActorContext, Transport
from kiro_crew.shared_crew.identity import local_operator_principal, unknown_actor
from kiro_crew.testing.synthetic_credentials import github_classic

REPLY = 'Yours to run.\n\n```run-yourself summary="Signs  you in."\naws sso login\n```\n'


OWNER = ActorContext(
    principal=local_operator_principal("local-app"), request_id="r-1", transport=Transport.HTTP
)


def _same(text: str) -> str:
    return text


def _slot(reply: str = REPLY, ts: str | None = None, **more: Any) -> SimpleNamespace:
    """A chat of the owner's that rests on *reply*."""
    ts = ts or datetime.now(UTC).isoformat()
    rows = [{"role": "assistant", "content": reply, "ts": ts}]
    slot = SimpleNamespace(messages=rows, _run_yourself_ts=ts, **more)
    stamp_creator(slot, OWNER)
    return slot


@pytest.fixture(name="preview")
def _preview(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    on = {"on": True}
    monkeypatch.setattr(
        "kiro_crew.dashboard.decision_cards_gate.enabled", lambda cfg=None: on["on"]
    )
    return on


@pytest.fixture(name="state")
def _state(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> DashboardState:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    monkeypatch.setattr(state, "is_yolo_active", lambda: False)
    slot = state.get_or_create_slot("chat-a", origin="user")
    stamp_creator(slot, OWNER)
    now = datetime.now(UTC).isoformat()
    slot.messages.append({"role": "user", "content": "go", "ts": now})
    slot.messages.append({"role": "assistant", "content": REPLY, "ts": now})
    return state


def _block(code: str) -> str:
    return f"```run-yourself\n{code}\n```\n"


def _codes(reply: str, redact: Any = _same) -> tuple[str, ...]:
    handed = fence.handed_commands(reply, redact)
    return handed.codes if handed else ()


def test_every_closed_fence_is_a_command_in_the_replys_order() -> None:
    assert fence.handed_commands(REPLY, _same) == (("aws sso login",), REPLY)
    two = f"First:\n{_block('git switch new')}\n```sh\nls\n```\n\nThen:\n{_block('./restart')}"
    assert _codes(two) == ("git switch new", "./restart")
    code = "cat > a.md <<EOF\n  ```\n  x\n  ```\nEOF"
    assert _codes(_block(code).replace("\n", "\r\n")) == (code,)
    long = "Words. " * 15_000 + "\n\n" + REPLY
    assert fence.handed_commands(long, _same) == (("aws sso login",), long)


@pytest.mark.parametrize(
    "reply",
    [
        "```run-yourself\nls\n",
        "```run-yourself\n\n```",
        "```sh\nls # run-yourself\n```",
        "1. Run:\n   ```run-yourself\n   ls\n   ```",
        "~~~run-yourself\nls\n~~~",
        "````md\n```run-yourself\nls\n```\n````",
        # The saved text of a command whose secret was taken out.
        _block("curl -H 'x: [REDACTED: credential]' y"),
        _block("x" * (fence.MAX_COMMAND_CHARS + 1)),
    ],
)
def test_a_block_that_is_no_command_here_stops_no_other(reply: str) -> None:
    assert _codes(reply) == ()
    assert _codes(_block("./first") + "\n" + reply) == ("./first",)


@pytest.mark.parametrize("switched_off", [False, True])
def test_a_secret_takes_away_its_own_command_alone(switched_off: bool) -> None:
    def redact(text: str) -> str:
        return redact_credentials(text)[0]

    secret = github_classic()
    with_it = _block(f"curl -H 'x: {secret}' https://example.com")
    reply = f"Key {secret}\n\n{_block('./first')}\n{with_it}\n{_block('./last')}"
    with redaction_switch.owner_view() if switched_off else nullcontext():
        assert (redact(secret) == secret) is switched_off
        handed = fence.handed_commands(reply, redact)
        assert fence.handed_commands(with_it, redact) is None
    assert handed is not None and handed.codes == ("./first", "./last")
    assert secret not in handed.reply and handed.reply.count("[REDACTED") == 2


def test_a_command_inside_a_longer_one_hides_no_secret_of_the_longer() -> None:
    def redact(text: str) -> str:
        # Each secret is seen in its command alone.
        alone = {"say ONE": "say [REDACTED]", "say ONE && say TWO": "say [REDACTED] && [REDACTED]"}
        return alone.get(text, text)

    handed = fence.handed_commands(
        _block("say ONE") + _block("say ONE && say TWO") + _block("./last"), redact
    )
    assert handed is not None and handed.codes == ("./last",)
    assert "ONE" not in handed.reply and "TWO" not in handed.reply


@pytest.mark.asyncio
@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
@pytest.mark.parametrize("words", [0, 60_000])
async def test_each_command_is_checked_alone_too(words: int, line_end: str) -> None:
    secret = "\\u0067" + github_classic()[1:]
    with_it = _block(f"""curl \\\n -d '{{"note": "{secret}"}}' https://example.com""")
    reply = "word " * words + f"\n\n{_block('./first')}\n{with_it}\n{_block('./last')}"
    reply = reply.replace("\n", line_end)
    handed = fence.handed_commands(reply, lambda text: redact_credentials(text)[0])
    assert handed is not None and handed.codes == ("./first", "./last")
    # The page is given that command redacted too, at its place among the others.
    assert secret not in handed.reply
    assert len(fence._fences(handed.reply)) == 3


def test_a_command_is_redacted_where_it_is_handed_over_whatever_the_line_ends() -> None:
    def redact(text: str) -> str:
        return text.replace("ONE", "[REDACTED]") if text == "say \\\n ONE" else text

    # The same words stand in the text before it with the other line end.
    block = _block("say \\\n ONE").replace("\n", "\r\n")
    handed = fence.handed_commands("say \\\n ONE\n\n" + block + _block("./last"), redact)
    assert handed is not None and handed.codes == ("./last",)
    assert "ONE" not in handed.reply


def test_a_workflows_report_hands_nothing_over(
    state: DashboardState, preview: dict[str, bool]
) -> None:
    report = f"[Workflow completion event]\nWorkflow `w` (wf_1) → **failed**\n\n{REPLY}"
    state._slots["chat-a"].messages.append(
        {"role": "assistant", "content": report, "ts": datetime.now(UTC).isoformat()}
    )
    assert "run_yourself" not in state.serialize_slots(include_check_status=True)[0]


def test_only_the_owners_view_carries_the_command(
    state: DashboardState, preview: dict[str, bool]
) -> None:
    bare, user, owner = state.serialize_slot_views(owner=True)
    assert owner is not None
    assert owner[0]["run_yourself"]["commands"] == [{"code": "aws sso login"}]
    assert "run_yourself" not in bare[0] and "run_yourself" not in user[0]
    assert "run_yourself" in state.serialize_slots(include_check_status=True)[0]
    assert "run_yourself" not in state.serialize_slots(dashboard_user=True)[0]
    # What an app or the Crew API reads: one row, and the list.
    assert "run_yourself" not in state.serialize_slot(state._slots["chat-a"])
    assert "run_yourself" not in state.serialize_slots()[0]


def test_an_app_never_gets_the_command(
    state: DashboardState, preview: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ws_event_scope, "_slot_visible", lambda *a: True)
    owner = state.serialize_slots(include_check_status=True)
    seen = ws_event_scope.filter_slots_for_app(owner, "an-app", frozenset({"slots:*"}), state)
    assert [row["key"] for row in seen] == ["chat-a"]
    assert "run_yourself" not in seen[0]


def test_with_the_preview_off_every_view_is_unchanged(
    state: DashboardState, preview: dict[str, bool]
) -> None:
    preview["on"] = False
    assert "aws sso login" not in json.dumps(
        [row.get("run_yourself") for view in state.serialize_slot_views(owner=True) for row in view]
    )
    assert slot_projection._tray_marks(1.0, {"tool_name": "fs_write"}, _same) == {}


def test_a_running_turn_or_a_later_message_takes_it_back(
    state: DashboardState, preview: dict[str, bool]
) -> None:
    slot = state._slots["chat-a"]
    slot.messages.append({"role": "user", "content": "done", "ts": datetime.now(UTC).isoformat()})
    assert "run_yourself" not in state.serialize_slots(include_check_status=True)[0]


@pytest.mark.parametrize(
    ("row", "slot", "given"),
    [
        ({"key": "member-ada", "origin": "system"}, {}, True),  # a Bot's main chat
        ({"key": "chat-a", "origin": "user"}, {}, True),  # an ordinary chat of the owner's
        ({"key": "chat-a", "origin": "user"}, {"channel_origin": True}, False),
        ({"key": "chat-a", "origin": "user"}, {"linked_session_key": "slack:1.2"}, False),
        ({"key": "slack_1.2", "origin": ""}, {"channel_origin": True}, False),
        ({"key": "chat-a", "origin": "app", "app": "notes"}, {}, False),
        ({"key": "member-ada", "origin": "app", "app": "notes"}, {}, False),
        ({"key": "chat-a", "origin": "user", "created_by": "chat-b"}, {}, False),
        # Reopened from History: the session that made it is in its saved line or its edge.
        ({"key": "chat-a", "origin": "user"}, {"_saved_created_by": "chat-b"}, False),
        ({"key": "chat-a", "origin": "user", "parent": {"slot": "chat-b"}}, {}, False),
        ({"key": "chat-a", "origin": "user", "parent": {"key": "b", "via": "nest"}}, {}, True),
        ({"key": "chat-a", "origin": "user", "crew_root": "chat-b"}, {}, False),
        ({"key": "chat-a", "origin": "user", "mate_root": "member-ada"}, {}, False),
        ({"key": "subagent-1", "origin": "system"}, {}, False),
        ({"key": "chat-a", "origin": "cron"}, {}, False),
        ({"key": "chat-a", "origin": ""}, {}, False),
    ],
)
def test_only_the_owners_bot_chat_and_ordinary_chat_give_the_card(
    preview: dict[str, bool], row: dict[str, Any], slot: dict[str, Any], given: bool
) -> None:
    slots = {row["key"]: _slot(**slot)}
    assert ("run_yourself" in fence.with_handed_commands([row], slots)[0]) is given


@pytest.mark.parametrize("owners", [True, False])
def test_a_teammates_own_chat_gives_the_owner_no_card(
    monkeypatch: pytest.MonkeyPatch, owners: bool
) -> None:
    from kiro_crew.shared_crew import attribution, owner

    person = SimpleNamespace(creator=SimpleNamespace(kind=attribution.PrincipalKind.HUMAN))
    monkeypatch.setattr(attribution, "slot_attribution", lambda slot: person)
    monkeypatch.setattr(owner, "is_owner_principal", lambda who: owners)
    row = {"key": "chat-a", "origin": "user"}
    assert fence.gives_the_card(row, SimpleNamespace()) is owners


@pytest.mark.asyncio
async def test_a_chat_a_session_opened_gives_no_card_after_reopens_and_saves(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reopen drops ``created_by`` from the chat; its saved line keeps it over each save."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    made = state.get_or_create_slot("made", origin="user")
    made._created_by = "chat-b"
    made.append("user", "go", "msg msg-u")
    async with TestClient(TestServer(_make_app(state))) as client:
        for turn in range(3):
            slot = state._slots["made"]
            slot.append("assistant", f"answer {turn}", "msg msg-a")
            await save_slot_off_loop(state, slot)
            await close_slot(state, slot, "made")
            await asyncio.to_thread(close_before_resume, state.conversation_log, "dashboard:made")
            response = await client.post(
                "/api/chat/slots/made/resume", json={"key": "dashboard:made"}
            )
            assert response.status == 200, await response.text()
            reopened = state._slots["made"]
            assert reopened is not slot and reopened._created_by == ""
            assert not fence.gives_the_card({"key": "made", "origin": "user"}, reopened)


@pytest.mark.asyncio
@pytest.mark.parametrize("made_by", ["new chat", "first message"])
async def test_the_owners_own_chat_keeps_the_card_over_a_reopen_and_a_restart(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, made_by: str
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", AsyncMock())
    state = _make_state(tmp_path)

    @web.middleware
    async def owner(request: web.Request, handler: Any) -> Any:
        request["user"], request["app"] = "local-app", ""
        request[ACTOR_REQUEST_KEY] = OWNER
        return await handler(request)

    def gives(live: DashboardState) -> bool:
        slot = live._slots["mine"]
        return fence.gives_the_card({"key": "mine", "origin": slot._origin}, slot)

    app = _make_app(state)
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    app.middlewares.insert(0, owner)
    async with TestClient(TestServer(app)) as client:
        if made_by == "new chat":
            response = await client.post("/api/chat/slots", json={"name": "mine"})
        else:
            response = await client.post("/api/chat?ws=1", json={"slot": "mine", "message": "go"})
        assert response.status == 200, await response.text()
        assert gives(state)
        slot = state._slots["mine"]
        slot.append("assistant", REPLY, "msg msg-a")
        await save_slot_off_loop(state, slot)
        await close_slot(state, slot, "mine")
        await asyncio.to_thread(close_before_resume, state.conversation_log, "dashboard:mine")
        response = await client.post("/api/chat/slots/mine/resume", json={"key": "dashboard:mine"})
        assert response.status == 200, await response.text()
        assert state._slots["mine"] is not slot and gives(state)
        await save_slot_off_loop(state, state._slots["mine"])
    after = _make_state(tmp_path)
    assert await rehydrate_slot_from_history_async(after, "mine") is not None
    assert gives(after)


@pytest.mark.asyncio
@pytest.mark.parametrize("forker", ["owner", "teammate"])
async def test_on_a_shared_crew_only_the_owners_fork_gives_the_card(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, forker: str
) -> None:
    enable_teammates(monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("parent", origin="user")
    parent.append("user", "hello", "msg msg-u")
    parent.append("assistant", "hi", "msg msg-a")

    @web.middleware
    async def caller(request: web.Request, handler: Any) -> Any:
        if forker == "teammate":
            publish_teammate(request)
        else:
            request["user"], request["app"] = "local-app", ""
            request[ACTOR_REQUEST_KEY] = OWNER
        return await handler(request)

    app = _make_app(state)
    app.middlewares.insert(0, caller)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots/parent/fork", json={})
        assert response.status == 200, await response.text()
        key = (await response.json())["key"]
    row = {"key": key, "origin": "user"}
    assert fence.gives_the_card(row, state._slots[key]) is (forker == "owner")
    saved = state.conversation_log.get_metadata(f"dashboard:{key}")
    assert saved["attribution"]["creator"]["kind"] == "human"


@pytest.mark.parametrize("shared", [True, False])
def test_a_chat_whose_opener_or_forker_is_not_known_gives_no_card(
    monkeypatch: pytest.MonkeyPatch, shared: bool
) -> None:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: shared)
    row = {"key": "chat-a", "origin": "user"}
    unknown, stored = SimpleNamespace(), SimpleNamespace(forked_from="dashboard:chat-b")
    stamp_creator(unknown, unknown_actor(None))
    restore_from_metadata(stored, {})
    for slot in (SimpleNamespace(forked_from="dashboard:chat-b"), stored, unknown):
        assert not fence.gives_the_card(row, slot)
    assert fence.gives_the_card(row, _slot(forked_from="dashboard:chat-b"))


def test_an_old_command_no_longer_waits(preview: dict[str, bool]) -> None:
    rows = [{"key": "a", "origin": "user"}]
    assert "run_yourself" in fence.with_handed_commands(rows, {"a": _slot()})[0]
    old = {"a": _slot(ts="2020-01-01T00:00:00+00:00")}
    assert fence.with_handed_commands(rows, old) == rows


def test_the_tray_marks_are_the_gateways_time_and_the_tools_trusted_name(
    preview: dict[str, bool],
) -> None:
    marks = slot_projection._tray_marks(0, {"tool_name": "send", "mcp_server": "mail"}, _same)
    assert marks == {
        "asked_at": "1970-01-01T00:00:00+00:00",
        "tool_name": "send",
        "mcp_server": "mail",
    }
    card = slot_projection._coordinator_card({"id": "a", "instance": "i", "ts": 0.0}, _same)
    assert card["asked_at"] == "1970-01-01T00:00:00+00:00"
    assert "tool_name" not in card


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["owner", "teammate", "relay-teammate"])
async def test_a_teammates_list_read_has_the_chat_and_not_the_command(
    state: DashboardState,
    preview: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    reader: str,
) -> None:
    enable_teammates(monkeypatch)

    @web.middleware
    async def caller(request: web.Request, handler: Any) -> Any:
        if reader == "teammate":
            publish_teammate(request)
        elif reader == "relay-teammate":
            publish_relay_teammate(request)
        else:
            request["user"], request["app"] = "local-app", ""
        return await handler(request)

    app = _make_app(state)
    app.middlewares.insert(0, caller)
    app.middlewares.insert(2, redaction_audience.redaction_audience_middleware)
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/chat/slots")
        assert response.status == 200
        body = await response.json()
    rows = body["slots"] if isinstance(body, dict) else body
    assert [row["key"] for row in rows] == ["chat-a"]
    assert ("run_yourself" in rows[0]) is (reader == "owner")


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["owner", "teammate"])
async def test_a_teammates_first_frame_has_the_chat_and_not_the_command(
    state: DashboardState,
    preview: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    reader: str,
) -> None:
    from kiro_crew.dashboard.ws import api_ws

    enable_teammates(monkeypatch)
    stopped = asyncio.Event()
    monkeypatch.setattr("kiro_crew.dashboard.ws.shutdown_event", stopped)
    monkeypatch.setattr(state, "status_snapshot", lambda **_kwargs: {})

    @web.middleware
    async def caller(request: web.Request, handler: Any) -> Any:
        request["user"], request["app"], request["is_dashboard_user"] = "local-app", "", True
        if reader == "teammate":
            publish_teammate(request)
        return await handler(request)

    app = _make_app(state)
    app.middlewares.append(caller)
    app["allowed_origins"] = set()
    app.router.add_get("/api/ws", api_ws)
    async with TestClient(TestServer(app)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        app["allowed_origins"].add(origin)
        socket = await client.ws_connect("/api/ws", headers={"Origin": origin})

        async def first_list() -> dict[str, Any]:
            while True:
                frame = await socket.receive_json()
                if frame.get("type") == "slots":
                    return frame

        frame = await asyncio.wait_for(first_list(), timeout=30)
        stopped.set()
        await socket.close()
    assert [row["key"] for row in frame["data"]] == ["chat-a"]
    assert ("run_yourself" in frame["data"][0]) is (reader == "owner")


ROW = {"key": "a", "title": "A", "run_yourself": {"commands": [{"code": "ls"}]}}


@pytest.mark.parametrize(
    "frame",
    [
        {"type": "slots", "data": [ROW, {"key": "b"}], "yolo": False},
        {"type": "slots_diff", "data": {"base": 1, "rows": [{"key": "a", "row": ROW}], "seq": 2}},
        {
            "type": "slots_diff",
            "data": {"base": 1, "rows": [], "added": [{"key": "a", "row": ROW}], "seq": 2},
        },
    ],
    ids=["list", "changed-row", "added-row"],
)
def test_a_teammates_socket_gets_the_row_and_not_the_command(frame: dict[str, Any]) -> None:
    text = json.dumps(frame)
    shown = redaction_audience.for_socket({}, text, owner=False)
    assert shown == text.replace(f', "run_yourself": {json.dumps(ROW["run_yourself"])}', "")
    assert redaction_audience.for_socket({}, text, owner=True) == text


def test_every_list_frame_the_gateway_builds_is_one_the_edge_reads(
    state: DashboardState, preview: dict[str, bool]
) -> None:
    from kiro_crew.dashboard.state_parts import slots_diff

    owner = state.serialize_slots(include_check_status=True)
    row = json.dumps(owner[0])
    delta = slots_diff.Delta(
        rows=[("chat-a", row)],
        removed=[],
        envelope=[],
        added=[("chat-b", row)],
        envelope_gone=[],
        envelope_grew=False,
    )
    for text in (
        slots_diff.slots_frame_text([row], {}, 1),
        slots_diff._diff_frame_text(1, 2, delta)[0],
        json.dumps({"type": "slots", "data": owner}),
    ):
        assert "aws sso login" in text
        shown = redaction_audience.for_socket({}, text, owner=False)
        assert shown is not None and "aws sso login" not in shown and '"chat-a"' in shown


@pytest.mark.parametrize("on", [True, False])
def test_every_other_frame_goes_out_as_it_is(preview: dict[str, bool], on: bool) -> None:
    preview["on"] = on
    for frame in (
        {"type": "slot_patch", "data": {"slots": [ROW]}},
        {"type": "tool_result", "data": {"slot": "a", "result": ROW}},
        {"type": "slots", "data": [{"key": "a", "title": 'the "run_yourself" field'}]},
    ):
        text = json.dumps(frame)
        assert redaction_audience.for_socket({}, text, owner=False) == text


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_a_teammates_download_keeps_every_byte(
    preview: dict[str, bool], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    """A file that has a field of this name is the person's own text, not a row of the list."""
    enable_teammates(monkeypatch)
    preview["on"] = on
    file = json.dumps([ROW], indent=2).encode()

    @web.middleware
    async def caller(request: web.Request, handler: Any) -> Any:
        publish_teammate(request)
        return await handler(request)

    async def download(request: web.Request) -> web.Response:
        return web.Response(body=file, content_type="application/json")

    app = web.Application(middlewares=[caller, redaction_audience.redaction_audience_middleware])
    app.router.add_get("/file", download)
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/file")
        assert await response.read() == file


def test_nothing_of_a_long_reply_stays_on_its_chat(
    state: DashboardState, preview: dict[str, bool]
) -> None:
    slot = state._slots["chat-a"]
    slot.messages[-1]["content"] = "Words. " * 30_000 + "\n\n" + REPLY
    owner = state.serialize_slots(include_check_status=True)
    assert len(owner[0]["run_yourself"]["reply"]) > 200_000
    assert slot._run_yourself_ts == slot.messages[-1]["ts"]
    assert slot._row_summary_memo is None


def test_no_reply_is_read_while_the_preview_is_off(
    state: DashboardState, preview: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    read = MagicMock(return_value=None)
    monkeypatch.setattr(fence, "handed_commands", read)
    preview["on"] = False
    state.serialize_slot_views(owner=True)
    read.assert_not_called()
    preview["on"] = True
    state.serialize_slot_views(owner=True)
    read.assert_called_once()
