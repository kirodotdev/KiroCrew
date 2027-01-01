"""A chat opened from an old file name says when it cannot save, and a start adds none of
its rows to an open tab.

Every save of a chat goes to ``dashboard_<tab name>.jsonl``. A chat whose only file has
another name is read from that file, and each later message is dropped, because the save
finds no file of its own and takes the chat for deleted.
"""

import asyncio
import json
import os
import threading
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import history_patience
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.dashboard import chat_handlers, chat_persistence, chat_runner
from kiro_crew.dashboard import slot_window_tail as _window_tail
from kiro_crew.dashboard import unsaved_notice
from kiro_crew.dashboard.chat_persistence import (
    restore_recent_sessions_async,
    save_slot_off_loop,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.relay_archive import relay_archive_refusal
from kiro_crew.dashboard.slot_persistence import write_guards
from kiro_crew.dashboard.state import load_window_off_loop
from kiro_crew.dashboard.system_notices import SESSION_RELOAD_KIND, TRUST_KEPT_NOTICE_KIND
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
)
from kiro_crew.history import _archive_dir
from kiro_crew.members import member_slot_key, write_dm_binding
from kiro_crew.testing.wait import LoopHop

NAME = "chat-7-1700000000"
OLD = f"dashboard_dashboard_{NAME}"
PLAIN = f"dashboard_{NAME}"
LINK = "slack:1700000000.000100"
# Written out, not imported: the words are what the person reads.
UNSAVED_TEXT = (
    "New messages in this chat are not saved. Start a new chat to write messages that are saved."
)
UNSAVED_BOT_TEXT = "New messages in this chat are not saved. Copy what you want to keep."


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


def _write(log, stem=OLD, **meta):
    log.append(stem, "user", "blue door")
    log.append(stem, "assistant", "noted")
    log.update_metadata(stem, {"title": "Doors", "pinned": True, **meta})
    return log._path(stem)


def _write_older_plain(log):
    """Another chat under the plain name. The start opens the newer of the two files."""
    path = _write(log, PLAIN, pinned=False, created_at="2020-01-01T00:00:00Z")
    older = log._path(OLD).stat().st_mtime - 60
    os.utime(path, (older, older))


async def _reopen(state, stem):
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/{stem}/resume", json={"key": stem})
        return resp.status, await resp.json()


async def _open(state, door, stem=OLD):
    """The one tab that *door* opens, and the texts it shows."""
    if door == "start":
        await restore_recent_sessions_async(state)
    else:
        status, body = await _reopen(state, stem)
        assert status == 200, body
        assert body["next_before"] == 0 and body["total"] == len(body["messages"])
    (slot,) = state._slots.values()
    return slot, [m["content"] for m in slot.messages]


async def _is_saved(state, slot):
    slot.append("user", "after the open", "msg msg-u")
    return await save_slot_off_loop(state, slot, best_effort=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
@pytest.mark.parametrize(
    "case, lost",
    [
        ("old file only", True),
        ("schedule", True),
        ("channel", True),
        ("letters the tab name drops", True),
        ("such letters and one prefix", True),
        ("linked to another session", True),
        ("another chat has the plain name", True),
        ("the same chat has the plain name", False),
        ("plain name only", False),
    ],
)
async def test_a_chat_says_it_is_not_saved_exactly_when_it_is_not(state, door, case, lost):
    log = state.conversation_log
    stem = {
        "schedule": "dashboard_dashboard_cron-0123abcd",
        "channel": "dashboard_dashboard_slack_1700000000.000100",
        "letters the tab name drops": "dashboard_dashboard_café",
        "such letters and one prefix": "dashboard_café",
        "plain name only": PLAIN,
    }.get(case, OLD)
    link = {"linked_session_key": LINK} if case == "linked to another session" else {}
    path = await asyncio.to_thread(_write, log, stem, **link)
    if case == "another chat has the plain name":
        await asyncio.to_thread(_write_older_plain, log)
    elif case == "the same chat has the plain name":
        log._path(PLAIN).write_bytes(path.read_bytes())

    slot, texts = await _open(state, door, stem)
    saved = await _is_saved(state, slot)

    assert (texts.count(UNSAVED_TEXT), saved) == ((1, False) if lost else (0, True))


@pytest.mark.asyncio
async def test_a_chat_whose_delete_failed_beside_the_start_says_it_is_not_saved(state):
    log = state.conversation_log
    path = await asyncio.to_thread(_write, log)

    with log.delete_in_flight_window(OLD):
        await restore_recent_sessions_async(state)
    assert not state._slots
    slot, texts = await _open(state, "reopen")

    assert path.exists()
    assert texts[-1] == UNSAVED_TEXT and not await _is_saved(state, slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
async def test_an_open_changes_no_file_of_the_chat(state, door):
    log = state.conversation_log
    path = await asyncio.to_thread(_write, log, tab_id="tab-1")
    archive = _archive_dir(log._dir)
    for beside in (
        archive / f"{OLD}__20260101-000000.jsonl",
        attachments_dir(log._dir, OLD) / "a.png",
        log.threads_sidecar_path(OLD),
    ):
        beside.parent.mkdir(parents=True, exist_ok=True)
        beside.write_text("{}\n", encoding="utf-8")

    def files():
        return {
            str(p.relative_to(log._dir)): p.read_bytes()
            for p in log._dir.rglob("*")
            if p.is_file() and NAME in str(p) and p.suffix != ".lock"
        }

    before = files()
    assert len(before) == 4

    slot, _texts = await _open(state, door)
    assert not await _is_saved(state, slot)

    after = files()
    assert {name: after.get(name) for name in before} == before
    assert path.exists() and not log._path(PLAIN).exists()


@pytest.mark.asyncio
async def test_a_second_click_adds_no_second_line(state):
    await asyncio.to_thread(_write, state.conversation_log)

    await _open(state, "reopen")
    assert (await _reopen(state, OLD))[0] == 200

    (slot,) = state._slots.values()
    assert [m["content"] for m in slot.messages].count(UNSAVED_TEXT) == 1


@pytest.mark.asyncio
async def test_a_bots_thread_under_an_old_name_never_opens_so_it_never_says_new_chat(state):
    log = state.conversation_log
    slot_key = member_slot_key("ada")
    old = f"dashboard_dashboard_{slot_key}"
    await asyncio.to_thread(write_dm_binding, "ada", member="ada", slot_key=slot_key)
    path = await asyncio.to_thread(_write, log, old, mode="member", agent="ada")
    content = path.read_bytes()

    assert await restore_recent_sessions_async(state) == 0
    status, answer = await _reopen(state, old)

    assert (status, answer["code"]) == (409, "member_thread_agent_pinned")
    assert not state._slots and path.read_bytes() == content


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
@pytest.mark.parametrize(
    "created_at, mode, lost",
    [("", "persistent", False), ("", "incognito", True), ("2026-01-01", "persistent", True)],
)
async def test_the_line_is_still_true_after_a_turn(
    state, monkeypatch, door, created_at, mode, lost
):
    """A turn records its session before the save, which can create the plain file."""
    log = state.conversation_log
    path = await asyncio.to_thread(_write, log, memory_mode=mode, created_at=created_at)
    head, *rows = path.read_text(encoding="utf-8").splitlines(keepends=True)
    meta = json.loads(head)
    if not created_at:
        del meta["created_at"]
    path.write_text(json.dumps(meta) + "\n" + "".join(rows), encoding="utf-8")

    slot, texts = await _open(state, door)
    turn = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "kirocrew", slot.memory_mode, "", "kirocrew"
    )
    with monkeypatch.context() as patch:
        patch.setattr("kiro_crew.history.ConversationLog", lambda: log)
        await asyncio.to_thread(bind_session_execution, slot_history_key(slot), turn)

    assert log._path(PLAIN).exists() is (mode == "persistent")
    assert (UNSAVED_TEXT in texts, await _is_saved(state, slot)) == (lost, not lost)


def _count(slot):
    return [m["content"] for m in slot.messages].count(UNSAVED_TEXT)


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
async def test_the_line_moves_no_sidebar_time(state, door):
    """An old chat nobody wrote in stays read and keeps its place after a start."""
    log = state.conversation_log
    path = await asyncio.to_thread(_write, log)
    last = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["ts"]

    slot, texts = await _open(state, door)
    row = slot.to_dict()

    assert texts[-1] == UNSAVED_TEXT
    times = {k: row[k] for k in ("last_ts", "unread_ts", "last_activity_ts") if row.get(k)}
    assert times and set(times.values()) == {last}


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
@pytest.mark.parametrize(
    "role, kind", [("assistant", SESSION_RELOAD_KIND), ("system", TRUST_KEPT_NOTICE_KIND)]
)
async def test_the_line_after_a_row_nobody_wrote_moves_no_activity_time(state, door, role, kind):
    """The line takes the time of the row before it, which the activity time may skip."""
    path = await asyncio.to_thread(_write, state.conversation_log)
    last = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
    added = {
        **last,
        "role": role,
        "content": "by the gateway",
        "ts": "2099-01-01T00:00:00+00:00",
        "meta": {"kind": kind},
    }
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(added) + "\n")

    slot, texts = await _open(state, door)
    row = slot.to_dict()

    assert texts[-2:] == ["by the gateway", UNSAVED_TEXT]
    assert row["last_ts"] == added["ts"] and row["last_activity_ts"] == last["ts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
async def test_the_line_gives_an_empty_chat_no_time(state, door):
    log = state.conversation_log
    meta = {"title": "Doors", "pinned": True, "created_at": "2026-01-01T00:00:00Z"}
    await asyncio.to_thread(log.update_metadata, OLD, meta)

    slot, texts = await _open(state, door)
    row = slot.to_dict()

    assert texts == [UNSAVED_TEXT]
    assert not any(row.get(k) for k in ("last_ts", "unread_ts", "last_activity_ts"))


@pytest.mark.asyncio
@pytest.mark.parametrize("plain", ["none", "another chat"])
async def test_the_page_shows_the_line_when_a_waiting_tab_opens(state, plain):
    """The page asks for the newest rows only, which leaves a waiting tab's rows on disk."""
    log = state.conversation_log
    await asyncio.to_thread(_write, log)
    if plain == "another chat":
        await asyncio.to_thread(_write_older_plain, log)
    await restore_recent_sessions_async(state)
    (slot,) = state._slots.values()
    assert slot.window_pending

    async with TestClient(TestServer(_make_app(state))) as client:
        for _open_again in range(2):
            resp = await client.get(f"/api/chat/slots/{slot.key}", params={"limit": "50"})
            body = await resp.json()
            assert resp.status == 200, body
            texts = [m["content"] for m in body["messages"]]
            assert texts[-1] == UNSAVED_TEXT and texts.count(UNSAVED_TEXT) == 1
            assert "blue door" in texts and body["total"] == len(texts)


@pytest.mark.asyncio
async def test_a_waiting_tab_whose_rows_fail_to_load_says_so_on_the_next_try(state, monkeypatch):
    await asyncio.to_thread(_write, state.conversation_log)
    await restore_recent_sessions_async(state)
    (slot,) = state._slots.values()
    assert slot.window_pending
    real = _window_tail.read_window_tail
    failed = []

    def _busy(*args):
        if not failed:
            failed.append(True)
            raise PermissionError("busy")
        return real(*args)

    monkeypatch.setattr(_window_tail, "read_window_tail", _busy)
    with pytest.raises(PermissionError):
        await load_window_off_loop(slot)
    await load_window_off_loop(slot)

    assert [m["content"] for m in slot.messages] == ["blue door", "noted", UNSAVED_TEXT]


@pytest.mark.asyncio
async def test_a_turn_that_started_during_the_check_keeps_its_queued_rows(state, monkeypatch):
    await asyncio.to_thread(_write, state.conversation_log)
    real = write_guards.delete_won
    hop = LoopHop(asyncio.get_running_loop())

    async def _speak():
        (slot,) = state._slots.values()
        slot.append("user", "typed during the check", "msg msg-u")

    def _typed(*args, **kwargs):
        hop.run(_speak(), "the message typed during the check")
        return real(*args, **kwargs)

    monkeypatch.setattr(write_guards, "delete_won", _typed)
    slot, texts = await _open(state, "start")
    hop.check()

    assert texts[-1] == UNSAVED_TEXT
    assert [m["content"] for m in slot.drain()] == ["typed during the check"]


@pytest.mark.asyncio
async def test_the_line_is_a_row_the_dashboard_draws_and_hides_no_failure(state):
    """The dashboard draws no plain ``system`` row, and draws this one from its token."""
    log = state.conversation_log
    path = await asyncio.to_thread(_write, log)
    failed = {"role": "error", "content": "It broke", "ts": "2026-01-02T00:00:00+00:00"}
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(failed) + "\n")

    slot, _texts = await _open(state, "start")

    row = slot.messages[-1]
    assert (row["role"], row["meta"]["notice"]) == ("notice", "chat_not_saved")
    assert slot.to_dict()["unread_failed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("same_chat", [True, False])
async def test_a_start_loads_a_waiting_tab_once_beside_an_old_copy(state, monkeypatch, same_chat):
    """A tab whose rows still wait on disk gets one file's rows, not both files' rows."""
    log = state.conversation_log
    plain = await asyncio.to_thread(_write, log, PLAIN, created_at="2026-01-01T00:00:00Z")
    newer = plain.stat().st_mtime + 60
    if same_chat:
        log._path(OLD).write_bytes(plain.read_bytes())
    else:
        await asyncio.to_thread(_write, log)
    os.utime(log._path(OLD), (newer, newer))
    monkeypatch.setenv("KIROCREW_HOME", str(log._dir.parent))
    (log._dir.parent / "open_slots.json").write_text(
        json.dumps({"keys": [NAME], "ts": 0.0}), encoding="utf-8"
    )
    monkeypatch.setattr(chat_persistence, "EAGER_WINDOW_RESTORES", 0)
    assert await chat_persistence.restore_open_slots_async(state) == 1
    (slot,) = state._slots.values()
    assert slot.window_pending

    await restore_recent_sessions_async(state)

    assert slot.window_pending
    await load_window_off_loop(slot)
    texts = [m["content"] for m in slot.messages]
    assert texts == ["blue door", "noted"]
    assert await _is_saved(state, slot)


@pytest.mark.asyncio
async def test_a_start_adds_no_second_line_to_an_open_tab(state):
    await asyncio.to_thread(_write, state.conversation_log)
    slot, _texts = await _open(state, "reopen")

    await restore_recent_sessions_async(state)

    assert list(state._slots.values()) == [slot] and _count(slot) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("same_chat", [True, False])
@pytest.mark.parametrize("old", ["dashboard_dashboard_{}", "dashboard_dashboard_dashboard_{}"])
@pytest.mark.parametrize("bot", [False, True])
async def test_a_start_adds_no_row_of_an_old_copy_to_an_open_tab(state, bot, old, same_chat):
    log = state.conversation_log
    name, meta = NAME, {}
    if bot:
        name, meta = member_slot_key("ada"), {"mode": "member", "agent": "ada"}
        await asyncio.to_thread(write_dm_binding, "ada", member="ada", slot_key=name)
    own = await asyncio.to_thread(_write, log, f"dashboard_{name}", **meta)
    slot, texts = await _open(state, "start")
    copy = log._path(old.format(name))
    if same_chat:
        copy.write_bytes(own.read_bytes())
    else:
        other = {**meta, "created_at": "2020-01-01T00:00:00Z"}
        await asyncio.to_thread(_write, log, copy.stem, **other)
    newer = own.stat().st_mtime + 60
    os.utime(copy, (newer, newer))
    content = copy.read_bytes()

    for _start in range(2):
        await restore_recent_sessions_async(state)

    assert list(state._slots.values()) == [slot]
    assert [m["content"] for m in slot.messages] == texts == ["blue door", "noted"]
    assert await _is_saved(state, slot)
    assert own.read_text(encoding="utf-8").count("blue door") == 1
    assert copy.read_bytes() == content


@pytest.mark.asyncio
@pytest.mark.parametrize("tab_is_open", [True, False])
async def test_a_start_builds_the_file_the_tab_saves_to(state, tab_is_open):
    """Both files open as the tab ``caf-``, which saves to ``dashboard_caf-.jsonl``."""
    log = state.conversation_log
    await asyncio.to_thread(log.append, "dashboard_caf-", "user", "own row")
    await asyncio.to_thread(log.update_metadata, "dashboard_caf-", {"pinned": True})
    own = log._path("dashboard_caf-")
    if tab_is_open:
        await _open(state, "start")
    other = await asyncio.to_thread(_write, log, "dashboard_café")
    newer = own.stat().st_mtime + 60
    os.utime(other, (newer, newer))
    content = other.read_bytes()

    slot, texts = await _open(state, "start")

    assert (slot.key, texts) == ("caf-", ["own row"])
    assert await _is_saved(state, slot)
    assert other.read_bytes() == content


@pytest.mark.asyncio
async def test_a_bots_thread_that_cannot_be_saved_names_no_new_chat(state):
    log = state.conversation_log
    name = member_slot_key("ada")
    await asyncio.to_thread(write_dm_binding, "ada", member="ada", slot_key=name)
    path = await asyncio.to_thread(_write, log, f"dashboard_{name}", mode="member", agent="ada")
    slot, _texts = await _open(state, "start")
    await asyncio.to_thread(rename_with_retry, path, log._path(f"dashboard_dashboard_{name}"))

    assert await unsaved_notice.note(state, slot, f"dashboard_dashboard_{name}")

    row = slot.messages[-1]
    assert (row["content"], row["meta"]["notice"]) == (UNSAVED_BOT_TEXT, "bot_chat_not_saved")


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
@pytest.mark.parametrize("failures, lines", [(1, 1), (2, 0)])
async def test_a_failed_read_is_tried_again_and_then_claims_nothing(
    state, monkeypatch, door, failures, lines
):
    await asyncio.to_thread(_write, state.conversation_log)
    real = write_guards.read_line_for_save
    asked = []

    def _busy(*args):
        asked.append(args)
        if len(asked) <= failures:
            raise PermissionError("busy")
        return real(*args)

    monkeypatch.setattr(write_guards, "read_line_for_save", _busy)
    slot, _texts = await _open(state, door)

    assert (len(asked), _count(slot)) == (2, lines)


@pytest.mark.asyncio
async def test_a_task_runs_transcript_that_cannot_be_saved_says_so(state):
    stem = "taskrunner_run_0a1b2c3d"
    path = await asyncio.to_thread(_write, state.conversation_log, stem)
    content = path.read_bytes()

    slot, texts = await _open(state, "reopen", stem)

    assert texts[-1] == UNSAVED_TEXT
    assert not await _is_saved(state, slot)
    assert path.read_bytes() == content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "door, stem, meta",
    [
        ("reopen", "cron_0a1b2c3d_writer", {"origin": "cron"}),
        ("start", OLD, {"executor": "remote", "instance_id": "peer", "remote_slot": "chat-1"}),
    ],
    ids=["cron run", "relay archive"],
)
async def test_a_read_only_chat_gets_no_line(state, door, stem, meta):
    await asyncio.to_thread(_write, state.conversation_log, stem, **meta)

    slot, texts = await _open(state, door, stem)

    assert relay_archive_refusal(slot) is not None
    assert UNSAVED_TEXT not in texts


@pytest.mark.asyncio
async def test_a_check_that_breaks_does_not_stop_the_start(state, monkeypatch):
    log = state.conversation_log
    await asyncio.to_thread(_write, log)
    await asyncio.to_thread(_write, log, f"{OLD}1")

    def _broken(*_args, **_kwargs):
        raise ValueError("broken")

    monkeypatch.setattr(write_guards, "delete_won", _broken)

    await restore_recent_sessions_async(state)

    assert [_count(slot) for slot in state._slots.values()] == [0, 0]


@pytest.mark.asyncio
async def test_a_check_whose_file_never_answers_is_given_up_once(state, monkeypatch):
    """The start reads it under its own time limit, and opens the chat without the line."""
    await asyncio.to_thread(_write, state.conversation_log)
    go = threading.Event()
    asked = []

    def _stuck(slot, *_args, **_kwargs):
        asked.append(slot.key)
        monkeypatch.setattr(history_patience, "ANSWER_LIMIT_S", 0)
        assert go.wait(timeout=60), "nobody let the stuck read go"
        return True

    monkeypatch.setattr(write_guards, "delete_won", _stuck)
    try:
        await asyncio.wait_for(restore_recent_sessions_async(state), timeout=30)
        (slot,) = state._slots.values()
        assert (asked, _count(slot)) == ([NAME], 0)
    finally:
        go.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("stem", [OLD, PLAIN])
async def test_the_line_is_not_a_row_that_waits_to_be_saved(state, stem):
    """Nobody wrote in the chat, so it owes the disk as little as a chat without the line."""
    await asyncio.to_thread(_write, state.conversation_log, stem)

    slot, texts = await _open(state, "start", stem)

    assert (UNSAVED_TEXT in texts) == (stem == OLD)
    assert not slot._dirty
    assert slot._disk_window_len == slot._resumed_count == len(slot.messages)


@pytest.mark.asyncio
async def test_a_close_that_a_message_interrupts_does_not_fail_over_the_line(state, monkeypatch):
    await asyncio.to_thread(_write, state.conversation_log)
    slot, texts = await _open(state, "start")
    assert texts[-1] == UNSAVED_TEXT
    settle, sent = chat_handlers._drain_file_changes_flush, []

    async with TestClient(TestServer(_make_app(state))) as client:

        async def _message_arrives(closing):
            await settle(closing)
            if closing is slot and not sent:
                resp = await client.post("/api/chat", json={"slot": NAME, "message": "hi"})
                await resp.read()
                sent.append(resp.status)

        monkeypatch.setattr(chat_handlers, "_drain_file_changes_flush", _message_arrives)
        resp = await client.delete(f"/api/chat/slots/{NAME}")

        assert (sent, resp.status, await resp.json()) == ([200], 200, {"ok": True})


@pytest.mark.asyncio
@pytest.mark.parametrize("door", ["start", "reopen"])
async def test_a_clear_keeps_the_line(state, monkeypatch, door):
    """The rows from disk leave the window; the line stays, as the saves are still refused."""
    await asyncio.to_thread(_write, state.conversation_log)
    slot, _texts = await _open(state, door)
    slot.append("user", "/clear", "msg msg-u")
    monkeypatch.setattr(chat_runner, "_drop_wire_tail", lambda _turn: None)
    monkeypatch.setattr(chat_runner, "_reset_segment_text", lambda _turn: None)

    await chat_runner._keep_cleared_turns(
        SimpleNamespace(state=state, slot=slot, _this_turn_is_clear=True)
    )

    assert [m["content"] for m in slot.messages][:2] == [UNSAVED_TEXT, "/clear"]
    assert not await _is_saved(state, slot)
