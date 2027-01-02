"""The short session list: which chats it names, what a row may say, and where rows come from."""

from __future__ import annotations

import asyncio
import json
import os
import random
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from open_slots_persistence_helpers import _seed_session

from conftest import make_dir_link
from kiro_crew import history_turn_state
from kiro_crew.dashboard import boot_tabs, owed_tabs, short_list, short_list_boot, short_list_store
from kiro_crew.dashboard.chat_utils import slot_history_key, slot_transcript_key
from kiro_crew.dashboard.short_list_store import Saved, SavedRow
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic

RULES = "rules-in-force"
NAMES = ["chat-1-a", "chat-2-b", "chat-3-c"]
# A second more than the wait. A forced save sleeps on the clock, so its reading is not
# exact as a float, and the wait itself can come out one rounding step short.
DUE_S = short_list.SAVE_EVERY_S + 1
#: Long ago: the moment the aged transcripts and directories count back from. A whole even second
#: after 1980, which a volume keeping two-second stamps from 1980 on stores as set.
_PAST = 946_684_800


@pytest.fixture(autouse=True)
def _quiet_start(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    _floor_monkeypatch.setattr(short_list, "_rules", lambda: RULES)


def _home(tmp_path, monkeypatch, names=NAMES, *, closed=()):
    """A data home that holds *names* as open tabs, and the state of its next start."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    seed = _make_state(tmp_path / "sessions")
    for age, name in enumerate(names):
        _seed_session(seed, name, closed=name in closed)
        path = seed.conversation_log._path(slot_transcript_key(name))
        os.utime(path, (_PAST - 2 * age, _PAST - 2 * age))
    _write_registry(tmp_path, names)
    state = _make_state(tmp_path / "sessions")
    state.owner_id = "owner"
    return state


def _write_registry(home, names) -> None:
    (home / "open_slots.json").write_text(json.dumps({"keys": list(names)}), encoding="utf-8")


def _file(state):
    return short_list_store.path_in(state.conversation_log._dir)


def _save_rows(state, rows: dict[str, dict], *, vouched: bool = False) -> None:
    """Leave *rows* as the last gateway did, each describing its transcript as it is now.

    *vouched* also records the transcripts' directory, which answers for all of them. It
    was last changed long ago, so a change in the clock tick this runs in shows too.
    """
    log = state.conversation_log
    path = _file(state)
    short_list_store.make_room(path)
    if vouched:
        os.utime(log._dir, (_PAST, _PAST))
    entries = {
        name: SavedRow(log.file_identity(slot_transcript_key(name)), row)
        for name, row in rows.items()
    }
    directory = short_list_store.directory_identity(log._dir) if vouched else None
    short_list_store.write(path, RULES, Saved(entries, directory))


def _count_line_reads(state, monkeypatch) -> list[str]:
    """The transcripts whose first line is asked for from here on."""
    log = state.conversation_log
    real, asked = log.get_metadata_status, []

    def _spy(key):
        asked.append(key)
        return real(key)

    monkeypatch.setattr(log, "get_metadata_status", _spy)
    return asked


def _client(state, *, claims=None) -> TestClient:
    """The route behind a stand-in for token auth that hands out *claims*."""
    claims = {"app": "", "user": "owner", "is_dashboard_user": True} if claims is None else claims

    @web.middleware
    async def _auth(request, handler):
        for name, value in claims.items():
            request[name] = value
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app["state"] = state
    app.router.add_get("/api/chat/short-list", short_list.api_chat_short_list)
    return TestClient(TestServer(app))


async def _get(state, *, claims=None, headers=None):
    async with _client(state, claims=claims) as client:
        response = await client.get("/api/chat/short-list", headers=headers or {})
        text = await response.text()
        return response, json.loads(text) if text else None


async def _rewrite_line(state, key: str, line: dict) -> None:
    """Change *key*'s first line from a worker thread, where a Windows rename is retried."""
    await asyncio.to_thread(state.conversation_log.update_metadata, key, line)


async def _starting(state) -> None:
    """The tabs are read and owed, and the restore has built none of them."""
    state.begin_slot_list_rebuild()
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 30) is not None


def _rows(body) -> dict[str, dict]:
    return {row["key"]: row for row in body["rows"]}


def _listed(state, *names) -> None:
    """Open *names* as live chats and let one slot list go out for them."""
    for name in names:
        with owed_tabs.building(state, name):
            slot = state.get_or_create_slot(name)
        slot.title, slot._titled = f"title of {name}", True
        slot.append("user", f"ask {name}", "msg")
        slot.append("assistant", f"said in {name}", "msg")
    state._do_slots_broadcast()


# ── Who is answered ──


@pytest.mark.parametrize(
    "claims",
    [
        {"app": "some-app", "user": "owner", "is_dashboard_user": False},
        {"user": "", "internal_auth": True},
        {"app": "", "user": "owner", "is_dashboard_user": True, "internal_auth": True},
    ],
    ids=["app token", "bot or other internal caller", "internal caller for the person"],
)
@pytest.mark.asyncio
async def test_only_a_person_at_the_dashboard_is_answered(tmp_path, monkeypatch, claims):
    state = _home(tmp_path, monkeypatch)
    _listed(state, "chat-9-live")
    response, body = await _get(state, claims=claims)
    assert response.status == 404
    assert "rows" not in body


@pytest.mark.asyncio
async def test_a_dashboard_session_that_is_not_the_owners_is_refused(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _listed(state, "chat-9-live")
    guest = {"app": "", "user": "someone-else", "is_dashboard_user": True}
    response, body = await _get(state, claims=guest)
    assert response.status == 403
    assert "rows" not in body


# ── Rows while the restore owes every tab ──


@pytest.mark.asyncio
async def test_saved_rows_answer_before_any_tab_is_built(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}", "last_message": "hi"} for name in NAMES})
    asked = _count_line_reads(state, monkeypatch)
    await _starting(state)
    response, body = await _get(state)

    assert response.status == 200
    assert body["partial"] is False
    rows = _rows(body)
    assert list(rows) == NAMES
    assert rows["chat-1-a"] == {
        "key": "chat-1-a",
        "title": "saved chat-1-a",
        "last_message": "hi",
        "restoring": True,
    }
    # Nothing but the saved file was read for them.
    assert asked == []


@pytest.mark.asyncio
async def test_a_moved_transcript_is_read_again_and_the_others_are_not(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}", "crew_mode_root": True} for name in NAMES})
    changed = slot_transcript_key("chat-2-b")
    await _rewrite_line(state, changed, {"title": "renamed since", "folder_id": "f1"})
    asked = _count_line_reads(state, monkeypatch)
    await _starting(state)
    rows = _rows((await _get(state))[1])

    assert set(asked) == {changed}
    assert rows["chat-1-a"]["title"] == "saved chat-1-a"
    assert (rows["chat-2-b"]["title"], rows["chat-2-b"]["folder_id"]) == ("renamed since", "f1")
    # What only a slot list can know stays from the saved row.
    assert rows["chat-2-b"]["crew_mode_root"] is True


@pytest.mark.asyncio
async def test_with_no_file_each_row_is_read_from_its_transcript(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    log = state.conversation_log
    key = slot_transcript_key("chat-1-a")
    await _rewrite_line(state, key, {"title": "one", "pinned": True, "agent": "helper"})
    await _starting(state)
    body = (await _get(state))[1]
    row = _rows(body)["chat-1-a"]

    assert (row["title"], row["pinned"], row["agent"]) == ("one", True, "helper")
    assert row["history_key"] == slot_transcript_key("chat-1-a")
    # When and what was said last, from the last message and not from the file's own time.
    said = await asyncio.to_thread(log.read_messages, key)
    assert row["last_turn_ts"] == row["last_activity_ts"] == said[-1]["ts"]
    assert row["last_message"] == said[-1]["content"]
    assert body["partial"] is False


@pytest.mark.asyncio
async def test_a_tab_a_list_has_shown_is_not_read_again(tmp_path, monkeypatch):
    """The restore and this read go through the same tabs, from the two ends."""
    state = _home(tmp_path, monkeypatch)
    log, read = state.conversation_log, []
    real, loop = log.read_messages_chained_tail, asyncio.get_running_loop()

    async def _first_is_back() -> None:
        _listed(state, "chat-1-a")

    def _tail(key, count):
        if key == slot_transcript_key("chat-3-c"):
            # A list with the first tab goes out while the last one is read.
            asyncio.run_coroutine_threadsafe(_first_is_back(), loop).result(30)
        read.append(key)
        return real(key, count)

    monkeypatch.setattr(log, "read_messages_chained_tail", _tail)
    await _starting(state)
    answer = _rows((await _get(state))[1])
    assert read == [slot_transcript_key("chat-3-c"), slot_transcript_key("chat-2-b")]
    assert set(answer) == set(NAMES) and "restoring" not in answer["chat-1-a"]


@pytest.mark.asyncio
async def test_a_row_made_from_a_transcript_says_what_the_live_row_will(tmp_path, monkeypatch):
    """Else the list is drawn in one order, at one height, and again in another."""
    from kiro_crew.dashboard import chat_persistence

    state = _home(tmp_path, monkeypatch, ["chat-1-a"])
    log, key = state.conversation_log, slot_transcript_key("chat-1-a")
    secret = github_classic()
    rows = [
        ("user", "please look", "2026-01-02T08:00:00+00:00"),
        ("assistant", f"It is **{secret}** there.", "2026-01-02T08:00:09+00:00"),
        # More tool calls than are read at first.
        *(("tool", f"ran {n}", f"2026-01-02T08:01:{n:02}+00:00") for n in range(20)),
    ]
    with log._path(key).open("a", encoding="utf-8") as transcript:
        for role, content, ts in rows:
            transcript.write(json.dumps({"role": role, "content": content, "ts": ts}) + "\n")
    await _starting(state)
    short = _rows((await _get(state))[1])["chat-1-a"]
    await chat_persistence.restore_open_slots_async(state)
    live = state.serialize_slots()[0]

    said = ("last_message", "last_turn_ts", "last_activity_ts", "last_agent_ts", "unread_ts")
    assert {field: short.get(field) for field in said} == {field: live[field] for field in said}
    assert short["last_message"].startswith("It is ") and secret not in json.dumps(short)


@pytest.mark.asyncio
async def test_a_row_says_which_reply_is_unread_and_what_was_read(tmp_path, monkeypatch):
    from kiro_crew.dashboard.slot_read_state import read_state_of

    state = _home(tmp_path, monkeypatch)
    unread = "2026-01-02T08:00:09+00:00"
    _save_rows(state, {name: {"title": name, "unread_ts": unread} for name in NAMES}, vouched=True)
    reads = read_state_of(state)
    reads.epoch = reads.written_epoch = "2026-01-01T00:00:00+00:00"
    reads.persisted, reads.loaded = {"chat-2-b": "2026-01-02T09:00:00+00:00"}, True
    await _starting(state)
    rows = _rows((await _get(state))[1])
    assert {row["unread_ts"] for row in rows.values()} == {unread}
    assert {row["read_epoch"] for row in rows.values()} == {"2026-01-01T00:00:00+00:00"}
    assert [name for name, row in rows.items() if "last_read_ts" in row] == ["chat-2-b"]


@pytest.mark.parametrize(
    "line",
    [{"closed": True}, {"memory_mode": "incognito"}, {"memory_mode": "temporary"}],
    ids=["closed", "incognito", "temporary"],
)
@pytest.mark.asyncio
async def test_a_chat_the_restart_does_not_bring_back_has_no_row(tmp_path, monkeypatch, line):
    state = _home(tmp_path, monkeypatch)
    # The saved row is from before the change, so its stamp does not fit.
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    await _rewrite_line(state, slot_transcript_key("chat-2-b"), line)
    await _starting(state)
    assert set(_rows((await _get(state))[1])) == {"chat-1-a", "chat-3-c"}


@pytest.mark.asyncio
async def test_a_deleted_transcript_has_no_row(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    state.conversation_log._path(slot_transcript_key("chat-1-a")).unlink()
    await _starting(state)
    assert set(_rows((await _get(state))[1])) == {"chat-2-b", "chat-3-c"}


@pytest.mark.asyncio
async def test_a_tab_past_the_restore_budget_has_no_row(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
    await _starting(state)
    assert set(_rows((await _get(state))[1])) == {"chat-1-a"}


@pytest.mark.asyncio
async def test_a_tab_closed_since_the_start_has_no_row(tmp_path, monkeypatch):
    from kiro_crew.dashboard.channel_slots import note_slot_closed

    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    await _starting(state)
    note_slot_closed(state, "chat-1-a")
    assert set(_rows((await _get(state))[1])) == {"chat-2-b", "chat-3-c"}


@pytest.mark.asyncio
async def test_a_tab_the_restore_found_gone_has_no_row(tmp_path, monkeypatch):
    from kiro_crew.dashboard import owed_tabs

    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES}, vouched=True)
    await _starting(state)
    # The restore read the tab's line and built nothing: the chat is not coming back.
    owed_tabs.settle(state, "chat-2-b", owed_tabs.ABSENT)
    assert set(_rows((await _get(state))[1])) == {"chat-1-a", "chat-3-c"}


@pytest.mark.asyncio
async def test_a_tab_that_was_live_and_is_not_now_does_not_come_back(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    await _starting(state)
    _listed(state, "chat-1-a")
    state._slots.pop("chat-1-a")
    assert set(_rows((await _get(state))[1])) == {"chat-2-b", "chat-3-c"}


@pytest.mark.asyncio
async def test_a_session_another_session_opened_waits_for_the_live_list(tmp_path, monkeypatch):
    """Its line names a creator and nothing says which list it belongs in."""
    state = _home(tmp_path, monkeypatch)
    await _rewrite_line(state, slot_transcript_key("chat-2-b"), {"created_by": "chat-1-a"})
    await _starting(state)
    body = (await _get(state))[1]
    assert set(_rows(body)) == {"chat-1-a", "chat-3-c"}
    assert body["partial"] is True


@pytest.mark.asyncio
async def test_an_unreadable_line_leaves_the_answer_partial(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    await _starting(state)
    real = state.conversation_log.get_metadata_status
    lost = slot_transcript_key("chat-2-b")
    monkeypatch.setattr(
        state.conversation_log,
        "get_metadata_status",
        lambda key: ({}, False) if key == lost else real(key),
    )
    body = (await _get(state))[1]
    assert (set(_rows(body)), body["partial"]) == ({"chat-1-a", "chat-3-c"}, True)


@pytest.mark.asyncio
async def test_a_registry_nobody_could_read_leaves_the_answer_partial(tmp_path, monkeypatch):
    """Which chats are open is not known, so an empty list must not say there are none."""
    from kiro_crew.dashboard.slot_persistence import restore_inputs

    state = _home(tmp_path, monkeypatch)

    def _refused(_path):
        raise restore_inputs.OpenSlotsUnreadable("held")

    monkeypatch.setattr(restore_inputs, "open_slot_snapshot_in", _refused)
    await _starting(state)
    body = (await _get(state))[1]
    assert (body["rows"], body["partial"]) == ([], True)


@pytest.mark.asyncio
async def test_tabs_not_read_in_time_leave_the_answer_partial(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    monkeypatch.setattr(short_list, "WAIT_FOR_OWED_S", 0)
    # The listener is up and nothing has started the read yet.
    state.begin_slot_list_rebuild()
    body = (await _get(state))[1]
    assert (body["rows"], body["partial"]) == ([], True)


@pytest.mark.asyncio
async def test_requests_share_one_read_of_the_saved_rows(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    reads = []
    real = short_list_store.read
    monkeypatch.setattr(short_list_store, "read", lambda *a: reads.append(1) or real(*a))
    await _starting(state)
    async with _client(state) as client:
        answers = await asyncio.gather(*[client.get("/api/chat/short-list") for _ in range(4)])
        assert {answer.status for answer in answers} == {200}
    assert reads == [1]


# ── The one look that answers for every saved row ──


def _no_look_at_the_tabs(monkeypatch) -> None:
    async def _refused(*_args):
        raise AssertionError("the open tabs were waited for")

    monkeypatch.setattr(boot_tabs, "boot_tabs_of", _refused)


@pytest.mark.parametrize("what", ["a file", "a link"])
def test_no_directory_is_vouched_for_where_no_turn_state_can_be_stored(tmp_path, what):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    assert short_list_store.directory_identity(sessions) is not None
    turns = sessions / history_turn_state.TURN_STATE_DIR
    if what == "a file":
        turns.write_text("", encoding="utf-8")
    else:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        make_dir_link(turns, elsewhere)
    assert short_list_store.directory_identity(sessions) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("turns_before", [False, True], ids=["no turn yet", "after a turn"])
async def test_while_no_transcript_moved_the_saved_rows_stand_without_a_look_at_any(
    tmp_path, monkeypatch, turns_before
):
    state = _home(tmp_path, monkeypatch)
    if turns_before:
        (state.conversation_log._dir / history_turn_state.TURN_STATE_DIR).mkdir()
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES}, vouched=True)
    # A message appended since moves its transcript and leaves the chat open.
    key = slot_transcript_key("chat-2-b")
    with state.conversation_log._path(key).open("a", encoding="utf-8") as transcript:
        transcript.write(json.dumps({"role": "user", "content": "later"}) + "\n")
    asked = _count_line_reads(state, monkeypatch)
    await _starting(state)
    asked.clear()
    _no_look_at_the_tabs(monkeypatch)
    body = (await _get(state))[1]
    assert [row["title"] for row in body["rows"]] == [
        "saved chat-1-a",
        "saved chat-2-b",
        "saved chat-3-c",
    ]
    assert (body["partial"], asked) == (False, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("turns_before", [False, True], ids=["first turn", "later turn"])
async def test_a_turn_since_the_save_shows_its_reply_after_a_kill(
    tmp_path, monkeypatch, turns_before
):
    """A turn appends to its transcript and leaves the directory as it was: what tells the
    next start of it is the small file it keeps. Only that chat is read again."""
    state = _home(tmp_path, monkeypatch)
    log = state.conversation_log
    if turns_before:
        turns = log._dir / history_turn_state.TURN_STATE_DIR
        turns.mkdir()
        os.utime(turns, (_PAST - 1_000_000, _PAST - 1_000_000))
    _save_rows(
        state,
        {name: {"title": f"saved {name}", "last_message": "old"} for name in NAMES},
        vouched=True,
    )
    transcripts = os.stat(log._dir).st_mtime_ns
    key = slot_transcript_key("chat-2-b")
    path = log._path(key)
    line = path.read_text(encoding="utf-8").splitlines()[0]
    history_turn_state.record(path, line, line, 1, {"mid": "m-1"})
    with path.open("a", encoding="utf-8") as transcript:
        transcript.write(json.dumps({"role": "assistant", "content": "the new reply"}) + "\n")
    history_turn_state.forget(path)
    if turns_before:
        assert os.stat(log._dir).st_mtime_ns == transcripts

    asked = _count_line_reads(state, monkeypatch)
    await _starting(state)
    asked.clear()
    rows = _rows((await _get(state))[1])
    assert {name: row["last_message"] for name, row in rows.items()} == {
        "chat-1-a": "old",
        "chat-2-b": "the new reply",
        "chat-3-c": "old",
    }
    assert set(asked) <= {key}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["closed", "incognito", "deleted"])
async def test_a_chat_closed_hidden_or_deleted_ends_what_the_directory_vouches_for(
    tmp_path, monkeypatch, change
):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES}, vouched=True)
    key = slot_transcript_key("chat-2-b")
    if change == "deleted":
        await asyncio.to_thread(state.conversation_log.delete_session, key)
    else:
        line = {"closed": True} if change == "closed" else {"memory_mode": change}
        await _rewrite_line(state, key, line)
    await _starting(state)
    body = (await _get(state))[1]
    assert set(_rows(body)) == {"chat-1-a", "chat-3-c"}


@pytest.mark.asyncio
async def test_the_one_look_leaves_out_what_the_restore_budget_could(tmp_path, monkeypatch):
    names = [f"chat-{n}-x" for n in range(1, 9)]
    state = _home(tmp_path, monkeypatch, names)
    rows = {name: {"title": name} for name in names}
    rows["chat-8-x"]["folder_id"] = "f1"
    # Filed in its transcript too, which is what the restore reads.
    await _rewrite_line(state, slot_transcript_key("chat-8-x"), {"folder_id": "f1"})
    _save_rows(state, rows, vouched=True)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 5)
    monkeypatch.setattr(short_list_boot, "_SEATED_FIRST", 2)
    await _starting(state)
    _no_look_at_the_tabs(monkeypatch)
    body = (await _get(state))[1]
    # Three of the five places are sure; a filed chat comes back whatever its age.
    assert set(_rows(body)) == {"chat-1-x", "chat-2-x", "chat-3-x", "chat-8-x"}
    assert body["partial"] is True


@pytest.mark.asyncio
async def test_a_tab_the_saved_rows_do_not_name_leaves_the_answer_partial(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": name} for name in NAMES[:2]}, vouched=True)
    await _starting(state)
    body = (await _get(state))[1]
    assert (set(_rows(body)), body["partial"]) == (set(NAMES[:2]), True)


@pytest.mark.asyncio
async def test_a_large_home_shows_its_newest_chats_first_and_then_every_one(tmp_path, monkeypatch):
    """No saved row stands, as after an update: each chat costs a read of its transcript."""
    monkeypatch.setattr(short_list_boot, "FIRST_ROWS", 1)
    state = _home(tmp_path, monkeypatch)
    # Another build's rows: of use only to say which chats stand above the others.
    entries = {NAMES[2]: SavedRow((1, 2, 3, 4), {"title": "as it was", "pinned": True})}
    short_list_store.make_room(_file(state))
    short_list_store.write(_file(state), "another build's", Saved(entries))
    await _starting(state)
    body = (await _get(state))[1]
    assert set(_rows(body)) == {NAMES[0], NAMES[2]}
    assert (body["partial"], body["more"]) == (True, True)
    # What the page asks once its socket is open. That read began behind the first answer.
    reads = _count_line_reads(state, monkeypatch)
    asked = len(reads)
    body = (await _get(state))[1]
    assert set(_rows(body)) == set(NAMES)
    assert (body["partial"], body["more"]) == (False, False)
    body = (await _get(state))[1]
    assert set(_rows(body)) == set(NAMES) and len(reads) - asked <= len(NAMES)


@pytest.mark.asyncio
async def test_a_list_short_of_a_chat_nobody_may_see_has_no_more_to_give(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    await _rewrite_line(state, slot_transcript_key(NAMES[1]), {"memory_mode": "incognito"})
    await _starting(state)
    body = (await _get(state))[1]
    assert (body["partial"], body["more"]) == (True, False)


@pytest.mark.asyncio
async def test_a_tab_with_no_transcript_is_accounted_for(tmp_path, monkeypatch):
    """An unstarted chat comes back with no start, so no row is missing for it."""
    state = _home(tmp_path, monkeypatch)
    _write_registry(tmp_path, [*NAMES, "chat-9-unstarted"])
    entries = {name: {"title": name} for name in [*NAMES, "chat-9-unstarted"]}
    _save_rows(state, entries, vouched=True)
    await _starting(state)
    body = (await _get(state))[1]
    assert (set(_rows(body)), body["partial"]) == (set(NAMES), False)


@pytest.mark.parametrize(
    ("changed_at", "still_for"),
    [(10_000_000_001, 50_000_000), (10_000_000_000, 2_500_000_000)],
    ids=["fine clock", "whole seconds"],
)
def test_a_directory_vouches_only_once_its_times_can_move_again(monkeypatch, changed_at, still_for):
    here = (changed_at, 2, 3, 4)
    nows = iter([changed_at + still_for - 1, changed_at + still_for])
    monkeypatch.setattr(short_list_store, "time", SimpleNamespace(time_ns=lambda: next(nows)))
    settled = short_list_store.settled
    assert settled(here, here) is None
    assert settled(here, here) == here
    assert settled((1, 2, 3, 4), here) is None
    assert settled(None, None) is None
    # The later change of the two directories counts, whichever has it.
    for both in ((1, 2, 3, 4, *here), (*here, 1, 2, 3, 4)):
        nows = iter([changed_at + still_for - 1, changed_at + still_for])
        assert (settled(both, both), settled(both, both)) == (None, both)


def test_the_shutdown_save_records_the_directory_it_left(tmp_path, monkeypatch):
    state = _live_home(tmp_path, monkeypatch, "chat-1-a")
    sessions = state.conversation_log._dir
    os.utime(sessions, (_PAST - 1_000_000, _PAST - 1_000_000))
    short_list.save(state, force=True)
    saved = short_list_store.read(_file(state), RULES)
    assert saved.directory == short_list_store.directory_identity(sessions)
    # A chat that closes while the rows are collected is one the file must not vouch for.
    real = state.conversation_log.file_identity

    def _closes_meanwhile(key):
        stamp = real(key)
        state.conversation_log.update_metadata(key, {"title": "again"})
        return stamp

    monkeypatch.setattr(state.conversation_log, "file_identity", _closes_meanwhile)
    state._slots["chat-1-a"].title = "changed"
    short_list.save(state, force=True)
    assert short_list_store.read(_file(state), RULES).directory is None


# ── Rows of live chats ──


@pytest.mark.asyncio
async def test_a_built_tab_answers_from_its_slot_and_the_rest_from_the_file(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    await _starting(state)
    _listed(state, "chat-2-b")
    rows = _rows((await _get(state))[1])

    assert set(rows) == set(NAMES)
    assert rows["chat-2-b"]["title"] == "title of chat-2-b"
    assert rows["chat-2-b"]["last_message"] == "said in chat-2-b"
    assert "restoring" not in rows["chat-2-b"]
    assert rows["chat-1-a"]["restoring"] is True


@pytest.mark.asyncio
async def test_a_tab_built_since_the_last_list_keeps_its_saved_row(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}", "last_message": "hi"} for name in NAMES})
    await _starting(state)
    with state.suspend_slots_push():
        with owed_tabs.building(state, "chat-1-a"):
            slot = state.get_or_create_slot("chat-1-a")
        slot.title, slot._titled = "live title", True
        row = _rows((await _get(state))[1])["chat-1-a"]
    assert row == {"key": "chat-1-a", "title": "live title", "last_message": "hi"}


@pytest.mark.asyncio
async def test_a_rename_a_move_and_a_pin_show_without_another_list(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _listed(state, "chat-9-live")
    slot = state._slots["chat-9-live"]
    slot.title, slot.folder_id, slot.pinned = "renamed", "f2", True
    state._pinned_session_order = ["chat-8-x", "chat-9-live"]
    row = _rows((await _get(state))[1])["chat-9-live"]
    assert (row["title"], row["folder_id"], row["pinned"], row["pin_rank"]) == (
        "renamed",
        "f2",
        True,
        1,
    )


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
@pytest.mark.asyncio
async def test_a_live_chat_that_keeps_nothing_is_not_listed(tmp_path, monkeypatch, mode):
    state = _home(tmp_path, monkeypatch)
    _listed(state, "chat-9-live", "chat-8-off-record")
    body = (await _get(state))[1]
    assert (set(_rows(body)), body["partial"]) == ({"chat-9-live", "chat-8-off-record"}, False)
    # The page waits for the live list to show the chat that has no row here.
    state._slots["chat-8-off-record"].memory_mode = mode
    body = (await _get(state))[1]
    assert (set(_rows(body)), body["partial"]) == ({"chat-9-live"}, True)
    # Nor one whose session was just found off the record, before its slot follows.
    state._slots["chat-8-off-record"].memory_mode = "persistent"
    state._slots["chat-8-off-record"]._pending_memory_mode = mode
    assert set(_rows((await _get(state))[1])) == {"chat-9-live"}


@pytest.mark.asyncio
async def test_a_row_never_says_what_a_chat_is_doing_or_was_granted(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _listed(state, "chat-9-live")
    slot = state._slots["chat-9-live"]
    slot._trust = True
    slot._trust_reads = True
    slot._question_pending = True
    slot.append("assistant", "see https://github.com/acme/repo/pull/1 [OPTIONS: yes | no]", "msg")
    state._do_slots_broadcast()
    row = _rows((await _get(state))[1])["chat-9-live"]
    live_only = {"manual_rank", "pin_rank", "last_read_ts", "read_epoch", "code_channel"}
    live_only |= {"restoring", "key"}
    assert row.keys() <= short_list_store.FIELDS.keys() | live_only
    for field in short_list_store.FIELDS:
        for word in ("run", "queue", "approv", "trust", "yolo", "option", "source", "needs"):
            assert word not in field


@pytest.mark.asyncio
async def test_the_folders_come_with_the_rows(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    state._folders = [{"id": "f1", "name": "Work", "order": 0}, "not a folder"]
    body = (await _get(state))[1]
    assert body["folders"] == [{"id": "f1", "name": "Work", "order": 0}]
    assert body["foldersGeneration"] == state.folders_generation()


@pytest.mark.asyncio
async def test_an_unchanged_list_is_answered_from_the_browsers_copy(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _listed(state, "chat-9-live")
    first, _ = await _get(state)
    again, body = await _get(state, headers={"If-None-Match": first.headers["ETag"]})
    assert (again.status, body) == (304, None)


@pytest.mark.asyncio
async def test_text_is_redacted_while_the_owner_has_redaction_off(tmp_path, monkeypatch):
    from kiro_crew import redaction_seams

    secret = github_classic()
    redaction_seams.publish(True)
    state = _home(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("chat-9-live")
    slot.title, slot._titled = f"key {secret}", True
    slot.append("assistant", f"use {secret}", "msg")
    state._do_slots_broadcast()
    assert secret in json.dumps(short_list._book_of(state).seen[0])

    _, body = await _get(state)
    assert secret not in json.dumps(body)
    state.open_slots_restored = True
    slot._dirty = True
    state._flush_dirty_slots()
    short_list.save(state, force=True)
    assert "chat-9-live" in _file(state).read_text()
    assert secret not in _file(state).read_text()


# ── The file ──


def _through_the_restore(state) -> None:
    state.open_slots_restored = True


def _saved(state) -> dict[str, SavedRow]:
    return short_list_store.read(_file(state), RULES).rows


def _live_home(tmp_path, monkeypatch, *names):
    state = _home(tmp_path, monkeypatch, [])
    _through_the_restore(state)
    _listed(state, *names)
    state._flush_dirty_slots()
    short_list.save(state, force=True)
    return state


def test_a_saved_row_describes_its_transcript_and_the_file_is_the_owners(tmp_path, monkeypatch):
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b")
    saved = _saved(state)
    assert set(saved) == {"chat-1-a", "chat-2-b"}
    key = slot_transcript_key("chat-1-a")
    assert saved["chat-1-a"].stamp == state.conversation_log.file_identity(key)
    assert saved["chat-1-a"].row["last_message"] == "said in chat-1-a"
    if os.name == "posix":
        assert _file(state).stat().st_mode & 0o777 == 0o600


def test_nothing_is_written_until_the_restore_is_through(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch, [])
    _listed(state, "chat-1-a")
    for field, value in (
        ("open_slots_restored", False),
        ("restoring_open_slots", True),
        ("restoring_open_slot_keys", frozenset({"chat-1-a"})),
    ):
        _through_the_restore(state)
        before = getattr(state, field)
        setattr(state, field, value)
        short_list.save(state, force=True)
        assert not _file(state).exists(), field
        setattr(state, field, before)


def test_the_periodic_flush_writes_at_most_every_half_minute(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, "chat-1-a")
    slot = state._slots["chat-1-a"]

    def _title_after(seconds: float) -> str:
        clock.advance(seconds)
        short_list.save(state)
        return _saved(state)["chat-1-a"].row["title"]

    slot.title = "renamed"
    assert _title_after(short_list.SAVE_EVERY_S - 1) == "title of chat-1-a"
    assert _title_after(DUE_S - short_list.SAVE_EVERY_S + 1) == "renamed"


def test_a_closed_or_no_longer_persistent_tab_leaves_with_the_next_flush(tmp_path, monkeypatch):
    ManualClock().install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b", "chat-3-c")
    state._slots.pop("chat-1-a")
    short_list.save(state)
    assert set(_saved(state)) == {"chat-2-b", "chat-3-c"}
    state._slots["chat-2-b"]._pending_memory_mode = "incognito"
    short_list.save(state)
    assert set(_saved(state)) == {"chat-3-c"}


def _pretend_quiet(state) -> None:
    """The transcripts' directory last moved long enough ago for its times to say so."""
    os.utime(state.conversation_log._dir, (_PAST - 1_000_000, _PAST - 1_000_000))


@pytest.mark.parametrize("force", [False, True], ids=["the next flush", "a clean shutdown"])
@pytest.mark.asyncio
async def test_a_channel_chat_taken_off_the_record_leaves_the_file(tmp_path, monkeypatch, force):
    """``!incognito`` in the channel stamps the transcript; the open tab does not know."""
    from kiro_crew import session_map

    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _home(tmp_path, monkeypatch, [])
    _through_the_restore(state)
    name = state.get_or_create_slot("telegram:99").key
    state._slots[name].channel_origin = True
    _listed(state, name, "chat-1-a")
    await asyncio.to_thread(state._flush_dirty_slots)
    await asyncio.to_thread(short_list.save, state, force=True)
    assert set(_saved(state)) == {name, "chat-1-a"}
    key = slot_history_key(state._slots[name])
    stamped = await asyncio.to_thread(session_map._header_records_privacy_mode, key, ["incognito"])
    assert stamped and state._slots[name].memory_mode == "persistent"
    clock.advance(DUE_S)
    await asyncio.to_thread(short_list.save, state, force=force)
    assert set(_saved(state)) == {"chat-1-a"}
    assert f"said in {name}" not in _file(state).read_text()

    _write_registry(tmp_path, [name, "chat-1-a"])
    following = _make_state(tmp_path / "sessions")
    following.owner_id = "owner"
    await _starting(following)
    body = (await _get(following))[1]
    assert (set(_rows(body)), body["partial"]) == ({"chat-1-a"}, True)


@pytest.mark.parametrize("moment", ["before the tabs are looked at", "chat-1-a", "chat-3-c"])
@pytest.mark.asyncio
async def test_a_chat_closed_during_the_save_is_not_vouched_for(tmp_path, monkeypatch, moment):
    """*moment*: the tab whose row is about to be made, or before any is."""
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    names = ["chat-1-a", "chat-2-b", "chat-3-c"]
    state = await asyncio.to_thread(_live_home, tmp_path, monkeypatch, *names)
    state._slots["chat-2-b"].append("user", "more", "msg")
    await asyncio.to_thread(state._flush_dirty_slots)
    state._do_slots_broadcast()
    _write_registry(tmp_path, names)
    closed: list[str] = []

    def _close() -> None:
        if closed:
            return
        closed.append("chat-2-b")
        state._slots.pop("chat-2-b")
        state.conversation_log.update_metadata(slot_transcript_key("chat-2-b"), {"closed": True})
        _pretend_quiet(state)

    if moment.startswith("before"):
        real_identity = short_list_store.directory_identity
        monkeypatch.setattr(
            short_list_store,
            "directory_identity",
            lambda where: (real_identity(where), _close())[0],
        )
    else:
        real_keep = short_list._keep

        def _keep(log, book, name, slot, **rest):
            if name == moment:
                _close()
            return real_keep(log, book, name, slot, **rest)

        monkeypatch.setattr(short_list, "_keep", _keep)
    clock.advance(DUE_S)
    await asyncio.to_thread(short_list.save, state)
    assert closed == ["chat-2-b"] and "chat-2-b" not in _saved(state)

    # Killed here. The registry still lists the tab.
    following = _make_state(tmp_path / "sessions")
    following.owner_id = "owner"
    await _starting(following)
    assert set(_rows((await _get(following))[1])) == {"chat-1-a", "chat-3-c"}


@pytest.mark.parametrize("force", [False, True], ids=["the next flush", "a clean shutdown"])
def test_the_last_save_waits_out_the_write_right_before_it(tmp_path, monkeypatch, force):
    """A chat used until the end is written as the gateway stops, just before the rows are."""
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b")
    short_list_store.make_room(_file(state))
    written_at = 1_700_000_000_500_000_000
    os.utime(state.conversation_log._dir, ns=(written_at, written_at))
    clock = {"monotonic": 1000.0, "now": written_at + 10_000_000}
    slept: list[float] = []

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["now"] += int(seconds * 1e9) + 1

    fake = SimpleNamespace(
        monotonic=lambda: clock["monotonic"], time_ns=lambda: clock["now"], sleep=_sleep
    )
    monkeypatch.setattr(short_list, "time", fake)
    monkeypatch.setattr(short_list_store, "time", fake)
    short_list.save(state)
    clock["monotonic"] += short_list.SAVE_EVERY_S
    short_list.save(state, force=force)
    vouched = short_list_store.read(_file(state), RULES).directory
    now = short_list_store.directory_identity(state.conversation_log._dir)
    assert (vouched == now, slept) == (force, [pytest.approx(0.04)] if force else [])


def test_an_unchanged_tab_is_not_looked_at_again(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b")
    _pretend_quiet(state)
    short_list.save(state, force=True)
    looked = []
    real = state.conversation_log.file_identity
    monkeypatch.setattr(
        state.conversation_log, "file_identity", lambda key: looked.append(key) or real(key)
    )
    state._slots["chat-2-b"].title = "renamed"
    clock.advance(DUE_S)
    short_list.save(state)
    assert looked == [slot_transcript_key("chat-2-b")]
    # A transcript replaced or removed since can be any tab's.
    state.conversation_log.update_metadata(slot_transcript_key("chat-9-other"), {"title": "x"})
    looked.clear()
    clock.advance(DUE_S)
    short_list.save(state)
    assert set(looked) == {slot_transcript_key("chat-1-a"), slot_transcript_key("chat-2-b")}


def test_a_save_reads_the_lines_of_the_transcripts_that_changed(tmp_path, monkeypatch):
    """A turn of any chat moves the directory, so it seldom stands from one save to the next."""
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, *NAMES)
    log = state.conversation_log
    changed = slot_transcript_key("chat-2-b")
    log.update_metadata(changed, {"folder_id": "f1"})
    asked = _count_line_reads(state, monkeypatch)
    clock.advance(DUE_S)
    short_list.save(state)
    assert asked == [changed]
    now = {name: log.file_identity(slot_transcript_key(name)) for name in NAMES}
    assert {name: entry.stamp for name, entry in _saved(state).items()} == now
    # The last save looks at every file, and finds each one to be the one it knows.
    asked.clear()
    short_list.save(state, force=True)
    assert asked == []


def test_a_slot_list_is_cut_down_for_a_save_that_is_due(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, *NAMES)
    real, picked = short_list_store.pick, []
    monkeypatch.setattr(short_list_store, "pick", lambda row: picked.append(row) or real(row))
    for _ in range(3):
        state._do_slots_broadcast()
        short_list.save(state)
    assert picked == []
    clock.advance(DUE_S)
    short_list.save(state)
    # Once for its row in the newest list, and once for what its slot says now.
    assert len(picked) == 2 * len(NAMES)


@pytest.mark.parametrize("seed", range(6))
def test_a_save_keeps_what_a_save_from_nothing_would(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, *[f"chat-{n}-x" for n in range(6)])
    log = state.conversation_log
    short_list_store.make_room(_file(state))

    def change(name: str, step: int) -> None:
        slot, key = state._slots[name], slot_transcript_key(name)
        what = rng.randrange(8)
        if what == 0:
            slot.append(rng.choice(["user", "assistant"]), f"said {step}", "msg")
            state._flush_dirty_slots()
        elif what == 1:
            slot.title = f"title {step}"
        elif what == 2:
            slot.pinned = not slot.pinned
        elif what == 3:
            log.update_metadata(key, {"closed": rng.random() < 0.5})
        elif what == 4:
            log.update_metadata(key, {"memory_mode": rng.choice(["persistent", "incognito"])})
        elif what == 5:
            log._path(key).unlink(missing_ok=True)
        elif what == 6:
            (log._dir / history_turn_state.TURN_STATE_DIR).mkdir(exist_ok=True)
            history_turn_state.state_file(log._dir, log._path(key).stem).write_text("{}")
        else:
            state._do_slots_broadcast()

    for step in range(40):
        for name in rng.sample(list(state._slots), rng.randint(0, 2)):
            change(name, step)
        clock.advance(DUE_S)
        short_list.save(state, force=rng.random() < 0.2)
        book, fresh = short_list._book_of(state), short_list._Book()
        fresh.rows, fresh.clean = dict(book.rows), book.clean
        wanted, _directory = short_list._collect(state, log, fresh, last=False)
        assert _saved(state) == {name: entry.saved for name, entry in wanted.items()}, step


def _fail_the_next_write(monkeypatch) -> None:
    real, failed = short_list_store.write, []

    def _write(*args):
        if not failed:
            failed.append(1)
            raise OSError(28, "No space left on device")
        real(*args)

    monkeypatch.setattr(short_list_store, "write", _write)


def test_a_close_whose_write_failed_is_written_by_the_next_flush(tmp_path, monkeypatch):
    ManualClock().install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b")
    _fail_the_next_write(monkeypatch)
    state._slots.pop("chat-2-b")
    short_list.save(state)
    assert set(_saved(state)) == {"chat-1-a", "chat-2-b"}
    short_list.save(state)
    assert set(_saved(state)) == {"chat-1-a"}


def test_a_delete_whose_write_failed_takes_the_file_with_it(tmp_path, monkeypatch):
    ManualClock().install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b")
    _fail_the_next_write(monkeypatch)
    short_list.forget(state, {slot_transcript_key("chat-2-b")})
    assert not _file(state).exists()
    state._slots.pop("chat-2-b")
    # The next save makes it anew.
    short_list.save(state, force=True)
    assert set(_saved(state)) == {"chat-1-a"}


def _scheduled_job_home(tmp_path, monkeypatch):
    """An open tab on another session than its own: a job's, whose transcript its key does
    not name. Returns the state and the key Older Sessions deletes it by."""
    state = _home(tmp_path, monkeypatch, [])
    _through_the_restore(state)
    slot = state.get_or_create_slot("cron-abcdef12")
    slot.linked_session_key = "cron:abcdef12"
    slot.title, slot._titled = "Nightly report", True
    _listed(state, "cron-abcdef12", "chat-1-a")
    state._flush_dirty_slots()
    _pretend_quiet(state)
    short_list.save(state, force=True)
    assert set(_saved(state)) == {"cron-abcdef12", "chat-1-a"}
    return state, "cron_abcdef12"


@pytest.mark.asyncio
async def test_a_deleted_job_chat_leaves_the_file_and_the_list(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers.sessions_parts.delete_routes import _forget_saved_copies

    _state, key = await asyncio.to_thread(_scheduled_job_home, tmp_path, monkeypatch)
    _write_registry(tmp_path, ["cron-abcdef12", "chat-1-a"])
    following = _make_state(tmp_path / "sessions")
    following.owner_id = "owner"
    await _starting(following)
    assert set(_rows((await _get(following))[1])) == {"cron-abcdef12", "chat-1-a"}
    await _forget_saved_copies(following, (key,))
    assert set(_rows((await _get(following))[1])) == {"chat-1-a"}
    assert "cron-abcdef12" not in _file(following).read_text()


def test_a_deleted_chat_whose_tab_stays_open_has_no_text_in_the_file(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state, key = _scheduled_job_home(tmp_path, monkeypatch)
    assert state.conversation_log.delete_session(key)
    clock.advance(DUE_S)
    short_list.save(state)
    assert "Nightly report" not in _file(state).read_text()
    assert "said in cron-abcdef12" not in _file(state).read_text()


def test_a_permanent_delete_takes_the_text_out_at_once(tmp_path, monkeypatch):
    state = _live_home(tmp_path, monkeypatch, "chat-1-a", "chat-2-b")
    short_list.forget(state, {slot_transcript_key("chat-1-a")})
    assert "chat-1-a" not in _file(state).read_text()
    assert set(_saved(state)) == {"chat-2-b"}
    short_list.forget(state, {"chat-2-b"})
    assert not _file(state).exists()


@pytest.mark.asyncio
async def test_a_chat_deleted_before_it_was_built_has_no_row_left(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    _save_rows(state, {name: {"title": f"saved {name}"} for name in NAMES})
    await _starting(state)
    assert set(_rows((await _get(state))[1])) == set(NAMES)
    await asyncio.to_thread(short_list.forget, state, {"chat-1-a"})
    assert set(_rows((await _get(state))[1])) == {"chat-2-b", "chat-3-c"}
    assert "chat-1-a" not in _file(state).read_text()


def _delete_unusable(state) -> None:
    short_list.forget(state, {"chat-0-any"})


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        json.dumps({"v": 2, "rules": RULES, "rows": {}}),
        json.dumps({"v": 1, "rules": "other", "rows": {"chat-1-a": {"s": [1, 2, 3, 4], "r": {}}}}),
        json.dumps({"v": 1, "rules": RULES, "rows": []}),
        " " * (short_list_store.MAX_BYTES + 1),
        "[" * 100_000,
    ],
    ids=["bad json", "not an object", "version", "rules", "rows", "too long", "too deep"],
)
@pytest.mark.asyncio
async def test_a_file_that_cannot_be_used_falls_back_to_the_transcripts(
    tmp_path, monkeypatch, text
):
    state = _home(tmp_path, monkeypatch)
    _file(state).parent.mkdir(parents=True, exist_ok=True)
    _file(state).write_text(text, encoding="utf-8")
    await _starting(state)
    body = (await _get(state))[1]
    assert (set(_rows(body)), body["partial"]) == (set(NAMES), False)
    # A delete leaves no copy in a file nobody can read either.
    await asyncio.to_thread(_delete_unusable, state)
    assert not _file(state).exists()


@pytest.mark.asyncio
async def test_a_forged_row_shows_only_what_a_list_draws(tmp_path, monkeypatch):
    state = _home(tmp_path, monkeypatch)
    forged = {
        "title": ["not", "text"],
        "agent": "a" * 10_000,
        "color_hex": "url(https://evil.example/x)",
        "pinned": "yes",
        "messages": -4,
        "running": True,
        "pending_approval": True,
        "pending_approval_info": {"tool": "shell"},
        "trust": True,
        "chat_yolo_remaining_secs": -1,
        "options": ["yes"],
        "source_links": [{"url": "https://github.com/acme/private/pull/1"}],
        "code_channel": {"web_url": "https://evil.example"},
        "last_message": "kept",
        "parent": {"slot": "chat-1-a", "key": 7, "run": "me"},
    }
    log = state.conversation_log
    entry = {"s": list(log.file_identity(slot_transcript_key("chat-1-a"))), "r": forged}
    unlisted = {"s": [1, 2, 3, 4], "r": {"title": "never open"}}
    _file(state).parent.mkdir(parents=True, exist_ok=True)
    _file(state).write_text(
        json.dumps(
            {"v": 1, "rules": RULES, "rows": {"chat-1-a": entry, "chat-7-unlisted": unlisted}}
        ),
        encoding="utf-8",
    )
    await _starting(state)
    rows = _rows((await _get(state))[1])
    assert "chat-7-unlisted" not in rows
    assert rows["chat-1-a"] == {
        "key": "chat-1-a",
        "last_message": "kept",
        "parent": {"slot": "chat-1-a", "key": None},
        "restoring": True,
    }


def test_rows_past_the_size_bound_are_left_out_oldest_first(tmp_path, monkeypatch):
    monkeypatch.setattr(short_list_store, "MAX_BYTES", 400)
    path = tmp_path / "open_rows.json"
    rows = {
        f"chat-{n}": SavedRow((1, 2, 3, 4), {"last_turn_ts": f"2026-01-0{n}", "title": "x" * 40})
        for n in range(1, 9)
    }
    short_list_store.write(path, RULES, Saved(rows))
    assert path.stat().st_size <= 400
    kept = set(short_list_store.read(path, RULES).rows)
    assert kept and kept == set(sorted(rows)[-len(kept) :])


def test_unknown_redaction_rules_keep_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(short_list, "_rules", lambda: "unknown")
    state = _live_home(tmp_path, monkeypatch, "chat-1-a")
    assert not _file(state).exists()
    assert short_list_store.read(_file(state), "unknown") == Saved({})


def test_who_started_a_chat_is_kept_only_while_shared_crew_is_on(tmp_path, monkeypatch):
    monkeypatch.setattr(short_list_boot, "shared_crew_on", lambda: True)
    state = _live_home(tmp_path, monkeypatch, "chat-1-a")
    assert "creator" in _saved(state)["chat-1-a"].row["attribution"]
    monkeypatch.setattr(short_list_boot, "shared_crew_on", lambda: False)
    state._do_slots_broadcast()
    short_list.save(state, force=True)
    assert "attribution" not in _saved(state)["chat-1-a"].row
