"""The saved chats of a staged start: read before the rest of the gateway is loaded.

A page of a chat reads the same before and after ``start_dashboard`` took the listener over,
each chat is built once and stays the same object, and a session list the saved rows cannot
give comes from the transcripts. The homes are ``restore_window_helpers``': three open chats,
the first one on screen.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import FunctionType

import pytest
from first_stage_helpers import body_of, home_of, opened, whole_answers
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    end_background_tasks,
    next_start,
    open_also,
    open_bot_thread,
    saved_home,
    write_chat,
)
from test_first_stage import _global_names
from test_short_list import _get

from kiro_crew import redaction_seams
from kiro_crew.dashboard import (
    boot_tabs,
    chat_persistence,
    first_stage,
    first_stage_chat,
    first_stage_list,
    owed_tabs,
    screen_restore,
    short_list,
    short_list_boot,
    short_list_store,
    start_announcement,
)
from kiro_crew.dashboard.chat_utils import _history_key_for, slot_transcript_key
from kiro_crew.dashboard.short_list_store import Saved, SavedRow
from kiro_crew.history import ConversationLog
from kiro_crew.history_index import loaded_rules_marker
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, await_until, finished

#: As the dashboard asks for a chat it holds nothing of (``website/src/api/earlyChat.ts``).
AS_THE_PAGE = "?limit=100&cursor=1&page_bytes=1&prompt_above=1"


def _chat(key: str, query: str = AS_THE_PAGE) -> str:
    return f"/api/chat/slots/{key}{query}"


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    return saved_home(home_of(tmp_path, monkeypatch), monkeypatch)


def _reads(monkeypatch) -> list[str]:
    """The chats whose file is read to build them, in order."""
    read: list[str] = []
    real = chat_persistence._prefetch_open_slot_inputs

    def _noted(log, history_key, **kwargs):
        read.append(history_key.removeprefix("dashboard:"))
        return real(log, history_key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _noted)
    return read


def _fill(home: Path, key: str) -> str:
    """Rows and a first line with what a chat can hold; the credential one of them shows."""
    secret = github_classic()
    log, name = ConversationLog(home / "sessions"), _history_key_for(key)
    for at in range(12):
        log.append(name, "user", f"question {at}", mid=f"q{at}")
        log.append(
            name,
            "tool",
            "ran it",
            mid=f"t{at}",
            extra_meta={"tool_name": "shell", "tool_input": f"export TOKEN={secret}"},
        )
        log.append(name, "assistant", f"answer {at}, the token is {secret}", mid=f"a{at}")
    log.update_metadata(
        name,
        {
            "title": f"about {secret}",
            "agent": "kirocrew",
            "project": str(home),
            "tags": ["todo", "no-such-tag"],
            "folder_id": "f1",
            "created_by": "chat-0-1600000000",
            "queued_prompts": [{"id": "e1", "content": "ask this next"}],
        },
    )
    snapshot = {key: {"pct": 41.0, "used_tokens": 82, "window_tokens": 200, "model": ""}}
    (home / "context_snapshots.json").write_text(json.dumps(snapshot), encoding="utf-8")
    return secret


def _set_redaction(home: Path, enabled: bool) -> None:
    text = json.dumps({"enabled": enabled, "changed_at": ""})
    (home / "credential_redaction.json").write_text(text, encoding="utf-8")


def _seen(answer, *, of_the_moment: tuple[str, ...] = ()) -> tuple:
    left_out = ("date", *of_the_moment)
    headers = {k: v for k, v in answer.headers.items() if k not in left_out}
    said = body_of(answer)
    if of_the_moment and "cursor" in said:
        said["cursor"].pop("digest")
    return answer.status, headers, said if of_the_moment else answer.body


# ── the same page ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("redacted", [True, False])
async def test_a_chat_reads_the_same_before_and_after_the_takeover(
    tmp_path, monkeypatch, home, redacted
) -> None:
    secret = await asyncio.to_thread(_fill, home, B)
    _set_redaction(home, redacted)
    paths = [_chat(A), _chat(B), _chat(C), _chat(B, "?limit=5"), _chat(B, "?limit=5&before=20")]
    paths += [_chat(B, "?limit=5&cursor=1&prompt_above=1"), _chat(B, "?limit=4&before=0")]
    paths += [_chat(A, "?limit=0"), _chat(A, "?limit=x"), _chat(A, "?limit=5&cursor=1&before=3")]
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        cookie = at.cookie()
        first = {path: await at.ask(path, cookie=cookie) for path in paths}
        assert not at.stage.runner._whole_answers
        async with whole_answers(at, monkeypatch) as state:
            state.sessions.get_provider.return_value = None  # no session runs
            whole = {path: await at.ask(path, cookie=cookie) for path in paths}
            tag = first[_chat(B)].headers["etag"]
            again = await at.ask(_chat(B), cookie=cookie, headers={"If-None-Match": tag})
            slot = state._slots[B]
            assert slot._queue and slot.project == str(home) and slot.tags == ["todo"]
    # With redaction on, what stands for a row names the store of verdicts too, which every
    # start opens once its chats are back.
    moving = ("etag", "content-length") if redacted else ()
    assert {path: _seen(a, of_the_moment=moving) for path, a in first.items()} == {
        path: _seen(a, of_the_moment=moving) for path, a in whole.items()
    }
    assert [first[path].status for path in paths] == [200] * 7 + [400] * 3
    if not redacted:  # so the page's second read, once its socket is open, costs it nothing
        assert again.status == 304
    said = body_of(first[_chat(B)])
    assert said["total"] == 38 and said["context_pct"] == 41.0 and len(said["queue"]) == 1
    # The setting this process was started with decided, not the one of a fresh process.
    assert redaction_seams.published_off() is not redacted
    assert (secret in first[_chat(B)].body.decode()) is not redacted


@pytest.mark.asyncio
async def test_who_may_not_read_a_chat_is_told_so_at_once(tmp_path, monkeypatch, home) -> None:
    async with opened(tmp_path, monkeypatch) as at:
        good = at.cookie()
        forged = good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB")
        asks = {"nobody": "", "forged": forged, "garbled": f"mc_token_{at.stage.served_port}=x.y"}
        # Before a chat can be read, and after.
        first = {who: await at.ask(_chat(A), cookie=c) for who, c in asks.items()}
        await finished(at.stage.open_chats(), "the first chats")
        then = {who: await at.ask(_chat(A), cookie=c) for who, c in asks.items()}
        async with whole_answers(at, monkeypatch):
            whole = {who: await at.ask(_chat(A), cookie=c) for who, c in asks.items()}
    assert {who: a.status for who, a in first.items()} == dict.fromkeys(asks, 403)
    for said in (first, then):
        assert {w: _seen(a) for w, a in said.items()} == {w: _seen(a) for w, a in whole.items()}


@pytest.mark.asyncio
async def test_what_only_the_whole_application_can_say_waits_for_it(
    tmp_path, monkeypatch, home
) -> None:
    thread, channel = open_bot_thread(home, "helper"), "slack_1700000000.000100"
    write_chat(home, channel)
    open_also(home, channel)
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        good = at.cookie()
        asks = {
            "a chat that is gone": {"path": _chat("chat-9-1700000009"), "cookie": good},
            "a Bot's chat": {"path": _chat(thread), "cookie": good},
            "a channel's chat": {"path": _chat(channel), "cookie": good},
            "a whole history": {"path": _chat(A, ""), "cookie": good},
            "a name of the Crew API's": {
                "path": _chat(A, "?limit=1&crew_chat_id=1"),
                "cookie": good,
            },
            "a route beside the chats": {"path": _chat("unrestored", "?limit=1"), "cookie": good},
            "a route below a chat": {"path": _chat(A, "/summary"), "cookie": good},
            "another user": {"path": _chat(A), "cookie": at.cookie("U123", extra={})},
            "an app": {"path": _chat(A), "cookie": at.cookie(app="some-app", extra={})},
            "a pane relay": {
                "path": _chat(A),
                "cookie": good,
                "headers": {"X-Kirocrew-Pane-Relay": "1"},
            },
        }
        waiting = {name: await at.waits(**ask) for name, ask in asks.items()}
        async with whole_answers(at, monkeypatch):
            waited = {name: await await_until(asked) for name, asked in waiting.items()}
            again = {name: await at.ask(**ask) for name, ask in asks.items()}
    status = {name: answer.status for name, answer in waited.items()}
    assert status == {name: answer.status for name, answer in again.items()}
    assert status["a chat that is gone"] == 404 and status["another user"] == 403
    assert status["a Bot's chat"] == 200


# ── one state, each chat once ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_each_chat_is_built_once_and_stays_the_same(tmp_path, monkeypatch, home) -> None:
    read = _reads(monkeypatch)
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        state = at.stage.dashboard_state
        await async_wait_until(lambda: A in state._slots)
        # The one on screen by itself, the next one when somebody opens it.
        assert read == [A]
        assert (await at.ask(_chat(C), cookie=at.cookie())).status == 200
        assert read == [A, C]
        shown = dict(state._slots)
        async with whole_answers(at, monkeypatch) as whole:
            assert whole is state
            assert whole.sessions is not None and whole.crons is not None
            assert all(whole._slots[key] is slot for key, slot in shown.items())
            assert sorted(whole._slots) == [A, B, C]
            assert sorted(read) == [A, B, C]


@pytest.mark.asyncio
async def test_a_page_asked_for_at_the_start_reads_no_whole_transcript(
    tmp_path, monkeypatch, home
) -> None:
    await asyncio.to_thread(_fill, home, B)
    whole: list[str] = []
    monkeypatch.setattr(
        ConversationLog, "read_messages_chained_full", lambda _log, key: whole.append(key)
    )
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        answer = await at.ask(_chat(B, "?limit=5"), cookie=at.cookie())
        assert not at.stage.runner._whole_answers
    assert answer.status == 200
    assert len(body_of(answer)["messages"]) == 5 and whole == []


@pytest.mark.asyncio
async def test_a_filed_chat_no_registry_lists_is_read_too(tmp_path, monkeypatch, home) -> None:
    write_chat(home, FILED, folder_id="f1")
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        assert (await at.ask(_chat(FILED), cookie=at.cookie())).status == 200


@pytest.mark.asyncio
async def test_a_chat_asked_for_too_early_is_answered_once_it_can_be_read(
    tmp_path, monkeypatch, home
) -> None:
    async with opened(tmp_path, monkeypatch) as at:
        asked = asyncio.create_task(at.ask(_chat(B), cookie=at.cookie()))
        await async_wait_until(lambda: len(at.stage._chats_open._waiters) == 2)  # and the list
        # It waits for the imports, so they do not step aside for it.
        assert await at.stage.give_way(3600.0) == 0.0
        await finished(at.stage.open_chats(), "the first chats")
        assert (await await_until(asked)).status == 200


@pytest.mark.asyncio
async def test_a_chat_still_coming_at_the_takeover_is_the_whole_applications(
    tmp_path, monkeypatch, home
) -> None:
    began = asyncio.Event()

    async def _never_back(_state, _key) -> bool:
        began.set()
        await asyncio.Event().wait()
        return True

    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        monkeypatch.setattr(first_stage_chat, "is_back", _never_back)
        asked = asyncio.create_task(at.ask(_chat(B), cookie=at.cookie()))
        await await_until(began)
        async with whole_answers(at, monkeypatch):
            assert (await await_until(asked)).status == 200


@pytest.mark.asyncio
async def test_a_start_that_hangs_still_reads_the_chats_it_has(tmp_path, monkeypatch, home) -> None:
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        cookie = at.cookie()
        assert (await at.ask(_chat(A), cookie=cookie)).status == 200
        at.stage._give_up()
        assert (await at.ask(_chat(A), cookie=cookie)).status == 200
        refused = await at.ask(_chat("chat-9-1700000009"), cookie=cookie)
        assert (refused.status, body_of(refused)["code"]) == (503, "start_stalled")


@pytest.mark.asyncio
async def test_a_stop_before_there_is_a_gateway_ends_what_reads_the_chats(
    tmp_path, monkeypatch, home
) -> None:
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        state = at.stage.dashboard_state
        await async_wait_until(lambda: A in state._slots)
        [building] = [t for t in state._background_tasks if t.get_name() == "first-chats"]
    await finished(asyncio.wait({building}), "the end of what reads the chats")
    assert building.cancelled() and not state.restoring_open_slots


# ── the list, when the saved rows cannot give it ────────────────────────────


@pytest.mark.asyncio
async def test_the_list_comes_from_the_transcripts_when_no_saved_row_stands(
    tmp_path, monkeypatch, home
) -> None:
    write_chat(home, B, title="A chat with a name", folder_id="f1", pinned=True)
    assert first_stage_list.read() is None  # as after an update that changed the redaction
    announced: list[object] = []

    async def _announce(where, _keep, *_open) -> None:
        announced.append(where.port)

    monkeypatch.setattr(start_announcement, "announce", _announce)
    monkeypatch.setattr(first_stage.page_files, "_DIST_INDEX", home / "open_slots.json")
    async with opened(tmp_path, monkeypatch) as at:
        asked = asyncio.create_task(at.ask("/api/chat/short-list", cookie=at.cookie()))
        await async_wait_until(lambda: at.stage._chats_open._waiters)
        assert "page_ready" not in body_of(await at.ask("/api/ready"))
        await finished(at.stage.open_chats(), "the first chats")
        answer = await await_until(asked)
        await async_wait_until(lambda: announced)
        # Only now is there a list for a page to show.
        assert body_of(await at.ask("/api/ready"))["page_ready"] is True
        assert announced == [at.stage.served_port]
    assert (answer.status, answer.headers["x-crew-start"]) == (200, "1")
    assert answer.headers["cache-control"] == "no-store"
    said = body_of(answer)
    assert {row["key"] for row in said["rows"]} == {A, B, C}
    # The whole application's own answer at that moment of a start.
    state = next_start(home)
    state.owner_id = "owner"
    boot_tabs.kick(state)
    assert await boot_tabs.boot_tabs_of(state, 60) is not None
    whole = (await _get(state))[1]
    by_key = {row["key"]: row for row in whole["rows"]}
    assert {row["key"]: row for row in said["rows"]} == by_key
    assert (said["partial"], by_key[B]["title"]) == (whole["partial"], "A chat with a name")


@pytest.mark.asyncio
async def test_a_large_home_gets_its_newest_chats_first(monkeypatch, home) -> None:
    """Every chat at once would hold the rest of the start for seconds."""
    monkeypatch.setattr(short_list_boot, "FIRST_ROWS", 2)
    state = next_start(home)
    boot_tabs.kick(state)
    found = await finished(first_stage_chat.list_from_transcripts(state), "the list")
    said = json.loads(found.body)
    assert [row["key"] for row in said["rows"]] == [A, B] and said["partial"] is True
    # A row that was saved and still stands takes no reading, so it takes no place either.
    log = state.conversation_log
    saved = {C: SavedRow(log.file_identity(slot_transcript_key(C)), {"title": "saved"})}
    path = short_list_store.path_in(log._dir)
    short_list_store.make_room(path)
    short_list_store.write(path, loaded_rules_marker(), Saved(saved))
    found = await finished(first_stage_chat.list_from_transcripts(state), "the list")
    said = json.loads(found.body)
    assert [row["key"] for row in said["rows"]] == [A, B, C] and said["partial"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("place", [{"pinned": True}, {"folder_id": "f1"}])
async def test_a_large_homes_pinned_and_filed_chats_come_with_the_newest(
    monkeypatch, home, place
) -> None:
    """They stand above the others, which would move when they came later. The saved rows say
    which they are, also the ones another build's redaction rules made of no other use."""
    monkeypatch.setattr(short_list_boot, "FIRST_ROWS", 1)
    state = next_start(home)
    log = state.conversation_log
    saved = {
        B: SavedRow(log.file_identity(slot_transcript_key(B)), {"title": "B as it was"}),
        C: SavedRow(log.file_identity(slot_transcript_key(C)), {"title": "C as it was", **place}),
    }
    path = short_list_store.path_in(log._dir)
    short_list_store.make_room(path)
    short_list_store.write(path, "another build's", Saved(saved))
    boot_tabs.kick(state)
    found = await finished(first_stage_chat.list_from_transcripts(state), "the list")
    said = json.loads(found.body)
    assert [row["key"] for row in said["rows"]] == [A, C] and said["partial"] is True
    assert "as it was" not in found.body.decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", [True, False])
async def test_what_a_pages_list_lacks_is_read_before_the_takeover(
    tmp_path, monkeypatch, home, asks
) -> None:
    """The page asks for it when its socket opens. A start with no page reads nothing twice."""
    monkeypatch.setattr(short_list_boot, "FIRST_ROWS", 1)
    began: list[bool] = []
    real = short_list._read_last_rows

    async def _noted(*args):
        began.append(at.stage.runner._whole_answers)
        return await real(*args)

    monkeypatch.setattr(short_list, "_read_last_rows", _noted)
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        if asks:
            first = body_of(await at.ask("/api/chat/short-list", cookie=at.cookie()))
            assert ([row["key"] for row in first["rows"]], first["partial"]) == ([A], True)
        async with whole_answers(at, monkeypatch, restore_in_background=True):
            assert began == ([False] if asks else [])
            again = body_of(await at.ask("/api/chat/short-list", cookie=at.cookie()))
            assert again["more"] is not asks, "a first list is short, whoever gives it"
            if not asks:
                again = body_of(await at.ask("/api/chat/short-list", cookie=at.cookie()))
    assert {row["key"] for row in again["rows"]} == {A, B, C}
    assert len(began) == (1 if asks else 2)


@pytest.mark.asyncio
async def test_the_list_is_read_before_the_chats_but_does_not_hold_them_for_long(
    tmp_path, monkeypatch, home
) -> None:
    listed, steps = asyncio.Event(), []

    async def _held(_state) -> None:
        steps.append("list")
        await listed.wait()

    real = screen_restore.begin
    monkeypatch.setattr(first_stage_chat, "list_from_transcripts", _held)
    monkeypatch.setattr(
        screen_restore, "begin", lambda *args: (steps.append("chats"), real(*args))[1]
    )
    async with opened(tmp_path, monkeypatch) as at:
        monkeypatch.setattr(first_stage, "_LIST_FIRST_SECS", 3600.0)  # flake-ok: never runs out
        await finished(at.stage.open_chats(), "the first chats")
        await async_wait_until(lambda: steps == ["list"])
        assert at.stage._computing == 1  # the imports step aside for it
        listed.set()
        await async_wait_until(lambda: steps == ["list", "chats"])
    listed.clear()
    steps.clear()
    monkeypatch.setattr(first_stage, "_LIST_FIRST_SECS", 0.0)
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        await async_wait_until(lambda: sorted(steps) == ["chats", "list"])


@pytest.mark.asyncio
async def test_a_list_that_cannot_be_read_is_the_whole_applications(
    tmp_path, monkeypatch, home
) -> None:
    async def _broken(_state) -> None:
        raise OSError("the disk")

    monkeypatch.setattr(first_stage_chat, "list_from_transcripts", _broken)
    async with opened(tmp_path, monkeypatch) as at:
        await finished(at.stage.open_chats(), "the first chats")
        asked = await at.waits("/api/chat/short-list", cookie=at.cookie())
        async with whole_answers(at, monkeypatch):
            answer = await await_until(asked)
    assert answer.status == 200 and "x-crew-start" not in answer.headers


@pytest.mark.asyncio
async def test_the_open_tabs_that_are_not_known_in_time_give_no_list(monkeypatch, home) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.short_list_boot.WAIT_FOR_TABS_S", 0.0)
    state = next_start(home)
    state.owed_slot_keys_known.set()
    assert await first_stage_chat.list_from_transcripts(state) is None


# ── this module ─────────────────────────────────────────────────────────────


def test_every_name_a_borrowed_function_reads_is_here() -> None:
    """The handler's functions run on this module's names, and it imports each one."""
    names = vars(first_stage_chat)
    functions = [
        v for v in names.values() if isinstance(v, FunctionType) and v.__globals__ is names
    ]
    borrowed = [f for f in functions if "slot_detail" in f.__code__.co_filename]
    assert "_slot_detail" in {f.__name__ for f in borrowed} and len(borrowed) > 10
    missing = {
        (function.__name__, name)
        for function in borrowed
        for name in _global_names(function)
        if name not in names
    }
    assert missing == set()


@pytest.mark.asyncio
async def test_the_notifications_are_read_off_the_event_loop(monkeypatch, home) -> None:
    """A file a damaged line kept from being trimmed can be far past its cap."""
    rows, read_on = [{"title": "kept", "ts": "1"}], []

    def _load() -> list[dict]:
        read_on.append(threading.get_ident())
        return rows

    monkeypatch.setattr(first_stage_chat, "_load_notifications", _load)
    state = await first_stage_chat.open_state("")
    try:
        assert state._notification_log is rows
        assert len(read_on) == 1 and read_on[0] != threading.get_ident()
    finally:
        await end_background_tasks(state)


@pytest.mark.asyncio
async def test_a_chat_with_no_slot_after_all_is_not_back(home) -> None:
    write_chat(home, B, closed=True)
    state = next_start(home)
    boot_tabs.kick(state)
    screen_restore.begin(state, first_stage.contextlib.nullcontext)
    assert await finished(first_stage_chat.is_back(state, B), "the answer") is False
    assert await owed_tabs.wait_for_tab(state, B, 0.0) == owed_tabs.ABSENT
