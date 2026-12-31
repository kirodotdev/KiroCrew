"""A tool's result saved on a later row leaves the gateway only as part of its own tool row.

One chat is saved twice: with the result on the tool row, and with it on a later row
(``history_late_results``). Everything that gives rows away must give the same for both.
The places that hand out the saved file itself are run too: what they give reads back as
the same chat, and no more of a credential leaves than before.
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_crew_api_chat_items as items_kit
import test_crew_api_teammate_chats as mate_kit
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_app_host_exports import _PINNED_WALK, _members, _sdk, granted, homes, rows  # noqa: F401
from test_crew_api_chat_events import _get, _one_turn, _settle, log  # noqa: F401
from test_crew_api_chat_list_events import _chat, _World
from test_crew_api_chats import _row as _listed
from test_crew_api_responses import client  # noqa: F401
from test_crew_api_teammate_chats import _fresh, reading  # noqa: F401
from test_crew_api_tool_details import _call, _end, _Turn, _update
from test_portability_sessions import _import
from token_auth_helpers import clear_nonces  # noqa: F401

from kiro_crew.context_assembly.replay import REPLAY_ROLES
from kiro_crew.dashboard import crew_api_chat_events as chat_events
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.history import ConversationLog
from kiro_crew.history_late_results import carrying, settled
from kiro_crew.testing.synthetic_credentials import github_classic

TOKEN = github_classic(seed=91)
KEY = "dashboard_c1"
TITLE = "Tool: titleneedle"
#: A word every answer of ``_routes`` has.
_routes_end = "end"
GAINED = {
    "done": True,
    "output": f"outneedle {TOKEN}",
    "input": "titleneedle -v",
    "crew_tool": {"kind": "execute", "status": "completed"},
}
CARRIERS = ("user", "assistant", "tool")


def _rows(late: bool, carrier: str) -> list[dict]:
    msg, tool = items_kit._msg, items_kit._tool
    said, slow = msg("assistant", "Looking at ", "m-02"), tool("m-03", "call-1")
    slow["meta"].pop("input", None)
    slow["content"] = "Tool: Terminal"
    after = tool("m-04", "call-2", input="pwd") if carrier == "tool" else msg(carrier, "x", "m-04")
    if late:
        text = {"role": "tool", "at": 0, "text": TITLE, "was": "Tool: Terminal"}
        word = {"role": "assistant", "at": len(said["content"]), "text": "wordneedle."}
        carried = [
            {"mid": "m-03", "meta": {**GAINED, "row_text": text}},
            {"mid": "m-02", "meta": {"row_text": word}},
        ]
        after["meta"]["crew_tool"] = {**(after["meta"].get("crew_tool") or {}), "late": carried}
    else:
        slow["meta"].update(GAINED)
        slow["content"] = TITLE
        said["content"] += "wordneedle."
    return [msg("user", "go", "m-01"), said, slow, after, msg("assistant", "end", "m-05")]


def _file(folder: Path, late: bool, carrier: str) -> ConversationLog:
    folder.mkdir(parents=True, exist_ok=True)
    head = {"_type": "metadata", "key": KEY, "app": "", "memory_mode": "persistent"}
    lines = [json.dumps(row) + "\n" for row in [head, *_rows(late, carrier)]]
    (folder / f"{KEY}.jsonl").write_text("".join(lines))
    return ConversationLog(folder)


def _nothing_carried(value: Any) -> None:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    for word in ('"late"', "'late'", "row_text", "crew_tool"):
        assert word not in text, word


async def _routes(
    log: ConversationLog, monkeypatch, folder: Path, app: str = ""  # noqa: F811
) -> list[str]:
    from kiro_crew.dashboard.handlers import api_session_archive_read, api_session_detail
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    archive = folder / "kept"
    archive.mkdir(exist_ok=True)
    lines = (folder / f"{KEY}.jsonl").read_text().splitlines(keepends=True)
    (archive / "a.jsonl").write_text("".join(settled(lines)))  # as a rotation writes it
    monkeypatch.setattr(history_reads, "_archive_dir", lambda: archive)

    @web.middleware
    async def _who(request, handler):
        request["app"], request["user"] = app, items_kit.OWNER
        return await handler(request)

    server = web.Application(middlewares=[_who])
    server["state"] = SimpleNamespace(
        conversation_log=log, owner_id=items_kit.OWNER, _slots={}, get_slot=lambda key: None
    )
    server.router.add_get("/s/{key}", api_session_detail)
    server.router.add_get("/a/{name}", api_session_archive_read)
    paths = [f"/s/{KEY}"]
    if not app:
        paths += [f"/s/{KEY}?exclude_incognito=1", f"/s/{KEY}?exclude_incognito=1&max_messages=20"]
    got = []
    async with TestClient(TestServer(server)) as asked:
        for path in paths:
            reply = await asked.get(path)
            text = await reply.text()
            assert reply.status == 200 and _routes_end in text, (path, text[:200])
            got.append(text.replace(str(folder), ""))
        if not app:
            reply = await asked.get("/a/a.jsonl")
            assert reply.status == 200
            text = await reply.text()
            _nothing_carried(text)
            saved = [json.loads(line) for line in text.splitlines()]
            got.append(json.dumps(saved, sort_keys=True))
    return got


async def _everything(
    late: bool, carrier: str, tmp_path, monkeypatch, reading  # noqa: F811
) -> dict[str, Any]:
    """What each place that gives a chat's rows away gives of it."""
    from kiro_crew import mcp_core
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK
    from kiro_crew.dashboard.chat_utils import _prepare_messages
    from kiro_crew.dashboard.session_transfer import _assemble_bundle
    from kiro_crew.dashboard.state_parts.transcript_rows import chat_message_note
    from kiro_crew.mcp_tools import sessions

    folder = tmp_path / ("late" if late else "own") / carrier
    log = _file(folder, late, carrier)  # noqa: F811
    read = log.read_messages(KEY)
    got: dict[str, Any] = {
        "page": _prepare_messages([dict(r) for r in read], False, live_child=""),
        "live frame": [chat_message_note("c1", r) for r in read],
        "app": ChatSlotSDK._app_rows(read),
        "transfer": _assemble_bundle(read, "t", "a", "o"),
        "another machine": log.derive_recent(KEY, 20, REPLAY_ROLES),
        "routes": await _routes(log, monkeypatch, folder),
    }
    monkeypatch.setattr(mcp_core, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **k: 0))
    for call in ("call-1", "call-2"):
        got[f"agent asks {call}"] = sessions._get_tool_call_output(log, KEY, call, "s")
    for word in ("outneedle", "titleneedle", "wordneedle"):
        found = log.search_sessions(word, by_meaning=False)
        got[f"search {word}"] = [(hit["key"], hit.get("snippet")) for hit in found]
    reading.slots["c1"].messages = read
    mine = reading.slots["c1"]._attribution
    for who in ("owner", *mate_kit.EVERY_TEAMMATE):
        shared = who != "owner"
        monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda s=shared: s)
        if shared:
            mate_kit._by(reading, "c1")
        status, body = await mate_kit._items(reading, who, reading.chat)
        assert status == 200, (who, body)
        got[f"v1 items {who}"] = body
    reading.slots["c1"]._attribution = mine
    path = folder / f"{KEY}.jsonl"
    path.write_text(path.read_text().replace('"app": ""', '"app": "probe-app"', 1))
    got["app routes"] = await _routes(ConversationLog(folder), monkeypatch, folder, "probe-app")
    return got


@pytest.mark.asyncio
@pytest.mark.parametrize("carrier", CARRIERS)
async def test_every_reader_gives_what_it_gives_for_an_ordinary_row(
    carrier, tmp_path, monkeypatch, reading  # noqa: F811
) -> None:
    own = await _everything(False, carrier, tmp_path, monkeypatch, reading)
    late = await _everything(True, carrier, tmp_path, monkeypatch, reading)
    for place, given in own.items():
        assert late[place] == given, place
        if not place.startswith("v1 items"):  # its own field is called ``crew``
            _nothing_carried(late[place])
        assert "row_text" not in json.dumps(late[place], default=str), place
    # Control: the result does reach the places that show one.
    assert "outneedle" in json.dumps(late["page"], default=str)
    assert "titleneedle" in json.dumps(late["page"], default=str)
    assert late["search titleneedle"] and late["search wordneedle"]


@pytest.mark.asyncio
@pytest.mark.parametrize("carrier", CARRIERS)
async def test_a_chats_event_stream_holds_nothing_of_it(
    carrier, log, client, tmp_path, monkeypatch  # noqa: F811
) -> None:
    """``GET /v1/crew/events?chat=`` served over HTTP, for a chat that holds such rows."""
    pages = []
    for late in (False, True):
        world = _World(_listed("c1", 1))
        saved = _file(tmp_path / str(late), late, carrier)
        world.slots["c1"].messages = saved.read_messages(KEY)
        monkeypatch.setattr(client.state, "_slots", world.slots, raising=False)
        monkeypatch.setattr(
            client.state,
            "serialize_slots",
            lambda world=world: [dict(r) for r in world.rows],
            raising=False,
        )
        monkeypatch.setattr(
            client.state,
            "serialize_slot",
            lambda slot, world=world: dict(world.rows[0]),
            raising=False,
        )
        list_events.serve(client.state)
        chat_events._chats(client.state).loaded = True
        response, first = await _get(client, chat=_chat("c1"))
        assert response.status == 200, first
        _one_turn(client.state, world.slots["c1"])
        await _settle(client.state)
        response, page = await _get(client, chat=_chat("c1"), since=first["latest_seq"])
        assert response.status == 200 and page["events"], page
        _nothing_carried(page)
        assert "needle" not in json.dumps(page) and TOKEN not in json.dumps(page)
        pages.append([(e["type"], e["data"]) for e in page["events"]])
    assert pages[0] == pages[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("carrier", CARRIERS)
async def test_a_turns_own_stream_holds_nothing_of_it(carrier, tmp_path, monkeypatch) -> None:
    """The response stream and the dashboard's frames of a turn run after such rows."""
    turn = _Turn(tmp_path, monkeypatch)
    saved = _file(tmp_path / "saved", True, carrier)
    turn.slot.messages.extend(saved.read_messages(KEY))
    assert any("late" in ((m["meta"] or {}).get("crew_tool") or {}) for m in turn.slot.messages)
    await turn.run([_call(), _update(status="completed", rawOutput={"stdout": "ok"}), _end()])
    assert turn.live
    sent = [c.args for c in turn.state.broadcast_ws.call_args_list]
    text = json.dumps([turn.live, turn.replay(), sent], default=str)
    for word in ('"late"', "row_text", "needle", TOKEN):
        assert word not in text, word


@pytest.mark.parametrize("carrier", CARRIERS)
def test_a_whole_backup_reads_back_as_the_same_chat(carrier, tmp_path, monkeypatch) -> None:
    from kiro_crew.portability import create_export_zip

    read = []
    for late in (False, True):
        home = tmp_path / f"home-{late}"
        home.mkdir()
        (home / "config.json").write_text("{}")
        _file(home / "sessions", late, carrier)
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        packed, *_ = create_export_zip(include_sessions=True)
        with zipfile.ZipFile(io.BytesIO(packed)) as zf:
            [name] = [n for n in zf.namelist() if n.endswith(f"/{KEY}.jsonl")]
            assert zf.read(name) == (home / "sessions" / f"{KEY}.jsonl").read_bytes()
        target = tmp_path / f"target-{late}"
        target.mkdir()
        _import(packed, target, tmp_path, monkeypatch)
        rows = ConversationLog(target / "sessions").read_messages(KEY)  # noqa: F811
        read.append([_without_late(row) for row in rows])
    assert read[0] == read[1]
    assert "outneedle" in json.dumps(read[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [True, False])
async def test_an_archive_cut_at_the_read_limit_ends_with_a_whole_line(
    late, tmp_path, monkeypatch
) -> None:
    """The read stops inside a long row. The rows before it have what it carries for them."""
    chat = _file(tmp_path / "a", True, "user")
    path = tmp_path / "a" / f"{KEY}.jsonl"
    saved = [json.loads(line) for line in path.read_text().splitlines()]
    big = "z" * 600_000
    if late:
        saved[4]["meta"]["crew_tool"]["late"][0]["meta"]["output"] = big
    else:
        saved[4]["content"] = big
    path.write_text("".join(json.dumps(row) + "\n" for row in saved))
    monkeypatch.setattr(f"{__name__}._routes_end", "go")
    given = await _routes(chat, monkeypatch, tmp_path / "a")
    want = [None, "go", "Looking at wordneedle.", TITLE]
    # A result too long for the page ends it at its own row, as if it were saved there.
    assert [row.get("content") for row in json.loads(given[-1])] == want[: 3 if late else 4]


def test_a_preview_has_the_last_word_of_the_reply(tmp_path) -> None:
    chat = _file(tmp_path, True, "user")
    path = tmp_path / f"{KEY}.jsonl"
    head, _go, reply, _tool, carrier, _end = path.read_text().splitlines()
    carrier = json.dumps({**json.loads(carrier), "content": ""})  # a row with nothing to show
    path.write_text("\n".join([head, reply, carrier]) + "\n")
    assert chat.last_message_preview(KEY) == "Looking at wordneedle."


def _without_late(row: dict) -> dict:
    from kiro_crew.history_late_results import without_carried

    return {**row, "meta": without_carried(row["meta"])}


@_PINNED_WALK
@pytest.mark.parametrize("carrier", CARRIERS)
def test_an_apps_copy_of_the_sessions_masks_a_credential_in_it(
    carrier, granted, homes  # noqa: F811
) -> None:
    _file(homes["data"] / "sessions", True, carrier)
    [body] = _members(_sdk(homes).sessions()["path"]).values()
    assert b"outneedle" in body
    assert TOKEN.encode() not in body


@pytest.mark.parametrize("carrier_in", ["the same segment", "the live file"])
@pytest.mark.parametrize("first", ["Tool: Terminal", "Tool: cat ~/.aws/config"])
def test_a_title_saved_late_still_marks_a_sensitive_session(first, carrier_in, tmp_path) -> None:
    """Retention removes the tool row. Its first title or the late one says what it touched."""
    from kiro_crew.history_archive_text import remove_expired_segments
    from kiro_crew.history_consolidation_skills import (
        _rotated_session_touched_sensitive,
        _session_touched_sensitive,
    )
    from kiro_crew.history_files import _archive_lines

    late = "Tool: cat ~/.aws/config" if first == "Tool: Terminal" else "Tool: Show the settings"
    tool = {"role": "tool", "content": first, "meta": {"mid": "m-1"}}
    title = {"role": "tool", "at": 0, "text": late, "was": first}
    said = {"role": "user", "content": "newer", "meta": {"mid": "m-2"}}
    said = carrying(said, {"m-1": {"done": True, "row_text": title}})
    lines = [json.dumps(row) + "\n" for row in (tool, said)]
    gone = settled(lines) if carrier_in == "the same segment" else lines[:1]
    chat = ConversationLog(tmp_path)
    chat.append(KEY, "user", "the newest")
    with chat._path(KEY).open("a") as saved:
        saved.writelines(lines[len(gone) :])
    segment = _archive_lines(KEY, gone, "rotate", tmp_path)
    os.utime(segment, (0, 0))
    assert remove_expired_segments(tmp_path, {KEY: [segment]}, 1.0) == 1
    live = ConversationLog(tmp_path).read_messages(KEY)
    assert _session_touched_sensitive(live) or _rotated_session_touched_sensitive(chat, KEY)


@pytest.mark.parametrize("archived", [False, True])
def test_search_finds_a_title_that_a_refusal_row_carries(archived, tmp_path) -> None:
    """The refusal's own text stays out of search."""
    from kiro_crew.dashboard.host_sandbox_refusal import HOST_SANDBOX_UNAVAILABLE
    from kiro_crew.history_files import _archive_lines

    tool = {"role": "tool", "content": "Tool: Terminal", "meta": {"mid": "m-1"}}
    refusal = {
        "role": "error",
        "content": "ownneedle",
        "meta": {"mid": "m-2", "code": HOST_SANDBOX_UNAVAILABLE},
    }
    gained = {"done": True, "row_text": {"role": "tool", "at": 0, "text": TITLE}}
    lines = [json.dumps(row) + "\n" for row in (tool, carrying(refusal, {"m-1": gained}))]
    chat = ConversationLog(tmp_path)
    chat.append(KEY, "user", "hello")
    if archived:
        _archive_lines(KEY, settled(lines), "rotate", tmp_path)
    else:
        with chat._path(KEY).open("a") as saved:
            saved.writelines(lines)
    chats = ConversationLog(tmp_path)
    found = [row["key"] for row in chats.search_sessions("titleneedle", by_meaning=False)]
    assert found == [KEY]
    assert chats.search_sessions("ownneedle", by_meaning=False) == []
