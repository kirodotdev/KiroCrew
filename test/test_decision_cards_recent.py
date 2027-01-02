"""``GET /api/decision-cards/recent``: the cards answered last, read from the Bots' chats."""

from __future__ import annotations

import io
import itertools
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import _answer, _open, env  # noqa: F401

from kiro_crew import history
from kiro_crew.dashboard import decision_cards_recent as recent
from kiro_crew.dashboard.decision_cards_gate import DECLINED_ANSWER_ID, TYPED_ANSWER_ID
from kiro_crew.testing.synthetic_credentials import github_classic

RECENT = "/api/decision-cards/recent"


@pytest.fixture(autouse=True)
def bots(_floor_monkeypatch):
    """The Bots whose own chats these are; a test takes one away."""
    names = {"dashboard:member-ada": "ada", "dashboard:member-bob": "bob"}
    _floor_monkeypatch.setattr(recent, "member_identity_for_session", names.get)
    return names


@pytest.fixture(autouse=True)
def answer_times(_floor_monkeypatch):
    """Each answer given here is one second after the last one, in any chat."""
    stamp, start = history.monotonic_transcript_ts, datetime(2099, 1, 1, tzinfo=timezone.utc)
    ticks = itertools.count()
    _floor_monkeypatch.setattr(
        history,
        "monotonic_transcript_ts",
        lambda last, _now: stamp(last, start + timedelta(seconds=next(ticks))),
    )


async def _send(client, slot, rec, answer_id="b", **extra):
    resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, answer_id, **extra))
    assert resp.status == 200, await resp.text()


async def _list(client):
    resp = await client.get(RECENT)
    assert resp.status == 200
    return (await resp.json())["answers"]


def _row(n, *, mid="", **face):
    answers = [{"id": "x", "label": "Go"}]
    face = {"title": f"Q{n}", "owner_name": "ada", "answers": answers, "chosen": "x", **face}
    return {
        "role": "user",
        "content": "x",
        "ts": f"2026-12-01T00:00:{n:02d}+00:00",
        "meta": {"mid": mid or f"m{n}", "decisionCardFace": face},
    }


def _titles(folder, waiting=()):
    return [a["title"] for a in recent.recent_answers(list(waiting), folder)]


def _waits(n, at, *, slot="member-ada", answer=None):
    line = recent._line(_row(n)["meta"], slot, "", True)
    return recent._Found(at, answer or (f"c{n}", f"o{n}"), line)


def _in_state(slot, key="member-ada"):
    slot._pending_steers = []
    return SimpleNamespace(_slots={key: slot})


def _chat(folder, name, rows, *, mode=None, written=None):
    head = {"_type": "metadata", "created_at": "2026-12-01", "memory_mode": mode}
    path = folder / f"dashboard_member-{name}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in [head, *rows]), encoding="utf-8")
    if written is not None:
        os.utime(path, (written, written))
    return path


@pytest.mark.asyncio
async def test_each_way_to_answer_is_listed_from_every_bot_as_soon_as_it_is_taken(
    env,  # noqa: F811
):
    state, ada, bob, _, _, app = env
    first = await _open(state, ada, title="Keep it?")
    second = await _open(state, bob, title="Which name?")
    third = await _open(state, ada, title="Send it?")
    async with TestClient(TestServer(app)) as client:
        assert await _list(client) == []
        await _send(client, ada, first)
        (one,), row = await _list(client), ada.messages[-1]
        assert one == {
            "slot": ada.key,
            "owner_name": "ada",
            "title": "Keep it?",
            "how": "picked",
            "answer": "Go with B",
            "ts": row["ts"],
            "mid": row["meta"]["mid"],
            "waiting": False,
        }
        await _send(client, bob, second, TYPED_ANSWER_ID, message="my own secret words")
        await _send(client, ada, third, DECLINED_ANSWER_ID)
        told = await (await client.get(RECENT)).text()
    assert "my own secret words" not in told
    assert [
        (a["title"], a["how"], a["answer"], a["slot"]) for a in json.loads(told)["answers"]
    ] == [
        ("Send it?", "declined", "", ada.key),
        ("Which name?", "typed", "", bob.key),
        ("Keep it?", "picked", "Go with B", ada.key),
    ]


@pytest.mark.asyncio
async def test_an_answer_that_waits_for_its_bot_is_listed_as_waiting(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    slot.task = MagicMock()
    slot.task.done.return_value = False
    async with TestClient(TestServer(app)) as client:
        await _send(client, slot, rec, steer=False)
        (line,) = await _list(client)
    assert (line["title"], line["answer"], line["waiting"], line["ts"]) == (
        "Which page?",
        "Go with B",
        True,
        "",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("known_by", ["memory_mode", "_pending_memory_mode"])
async def test_an_open_chat_that_turned_private_is_left_out_before_its_file_says_so(
    env,  # noqa: F811
    known_by,
    monkeypatch,
):
    state, ada, bob, _, _, app = env
    async with TestClient(TestServer(app)) as client:
        await _send(client, bob, await _open(state, bob, title="Which name?"))
        await _send(client, ada, await _open(state, ada, title="Keep it?"))
        monkeypatch.setattr(recent, "RECENT_MAX", 1)
        assert [a["title"] for a in await _list(client)] == ["Keep it?"]
        setattr(ada, known_by, "incognito")
        # Its answer takes no place of another Bot's.
        assert [a["title"] for a in await _list(client)] == ["Which name?"]


@pytest.mark.asyncio
async def test_a_chat_that_turns_private_while_the_list_is_read_takes_no_place(
    env, monkeypatch  # noqa: F811
):
    state, ada, bob, _, _, app = env
    read = recent.recent_answers

    def then_private(*args):
        got = read(*args)
        ada._pending_memory_mode = "incognito"
        return got

    async with TestClient(TestServer(app)) as client:
        await _send(client, bob, await _open(state, bob, title="Which name?"))
        await _send(client, ada, await _open(state, ada, title="Keep it?"))
        monkeypatch.setattr(recent, "RECENT_MAX", 1)
        monkeypatch.setattr(recent, "recent_answers", then_private)
        assert [a["title"] for a in await _list(client)] == ["Which name?"]


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{"X-Test-User": "someone-else"}, {"X-Test-App": "some-app"}])
async def test_only_the_owners_dashboard_reads_it(env, headers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(recent, "recent_in_chats", MagicMock(side_effect=AssertionError("read")))
    async with TestClient(TestServer(env[-1])) as client:
        assert (await client.get(RECENT, headers=headers)).status == 403


def test_five_at_most_the_newest_first_over_all_chats(tmp_path):
    _chat(tmp_path, "ada", [_row(n) for n in (1, 3, 5, 7)])
    _chat(tmp_path, "bob", [_row(n) for n in (2, 4, 6)])
    assert _titles(tmp_path) == ["Q7", "Q6", "Q5", "Q4", "Q3"]


@pytest.mark.parametrize("ada,bob,first", [(200, 100, "ada"), (100, 200, "bob"), (100, 100, "bob")])
def test_of_two_answers_of_one_moment_the_chat_written_last_is_first(tmp_path, ada, bob, first):
    _chat(tmp_path, "ada", [_row(1, title="ada")], written=ada)
    _chat(tmp_path, "bob", [_row(1, title="bob")], written=bob)
    assert _titles(tmp_path)[0] == first and len(_titles(tmp_path)) == 2


def test_five_newest_in_a_chat_known_as_private_leave_the_places_to_another_bot(tmp_path):
    _chat(tmp_path, "ada", [_row(n) for n in range(2, 7)], written=NEWER)
    _chat(tmp_path, "bob", [_row(1)], written=5)
    waiting = [_waits(7, NEWER)]
    got = recent.recent_answers(waiting, tmp_path, {"member-ada"})
    assert [a["title"] for a in got] == ["Q1"]


@pytest.mark.parametrize("mode", ["incognito", "temporary", "junk"])
def test_a_private_chat_is_left_out(tmp_path, mode):
    _chat(tmp_path, "ada", [_row(1)], mode=mode)
    assert _titles(tmp_path) == []


@pytest.mark.parametrize("state", ["written", "requeued", "superseded", "retracted"])
def test_a_chat_no_bot_has_now_and_an_answer_no_turn_took_are_left_out(tmp_path, bots, state):
    _chat(tmp_path, "ada", [_row(1)])
    dropped = _row(2)
    dropped["meta"].update(steer=True, steerState=state)
    _chat(tmp_path, "bob", [dropped])
    del bots["dashboard:member-ada"]
    assert _titles(tmp_path) == []


def test_it_reads_one_chats_end_and_no_chat_too_old_to_matter(tmp_path, monkeypatch):
    filler = {"role": "assistant", "content": "w" * 1000, "ts": "2026-12-01T00:00:01+00:00"}
    monkeypatch.setattr(recent, "CHAT_READ_MAX", 20_000)
    monkeypatch.setattr(recent, "_BLOCK", 700)
    _chat(tmp_path, "ada", [_row(1), *[filler] * 30, *[_row(n) for n in range(2, 6)]])
    # Q1 stands before the part that is read.
    assert _titles(tmp_path) == ["Q5", "Q4", "Q3", "Q2"]

    _chat(tmp_path, "ada", [_row(n) for n in range(10, 15)])
    _chat(tmp_path, "bob", [_row(1)], written=1)
    read = MagicMock(side_effect=recent._in_chat)
    monkeypatch.setattr(recent, "_in_chat", read)
    assert len(_titles(tmp_path)) == 5
    assert [c.args[1] for c in read.call_args_list] == ["member-ada"]


def test_one_opening_reads_so_much_over_all_chats_the_chat_written_last_first(
    tmp_path, monkeypatch, bots
):
    filler = {"role": "assistant", "content": "w" * 1000, "ts": "2026-12-01T00:00:01+00:00"}
    monkeypatch.setattr(recent, "CHAT_READ_MAX", 20_000)
    monkeypatch.setattr(recent, "ALL_READ_MAX", 25_000)
    bots["dashboard:member-cat"] = "cat"
    monkeypatch.setattr(recent, "_BLOCK", 700)
    _chat(tmp_path, "ada", [filler] * 30, written=9e9)
    # Bob's chat gets the 5,000 bytes that are left: Q1 stands before them.
    _chat(tmp_path, "bob", [_row(1), *[filler] * 10, _row(2)], written=8e9)
    _chat(tmp_path, "cat", [_row(3)], written=7e9)
    read = MagicMock(side_effect=recent._in_chat)
    monkeypatch.setattr(recent, "_in_chat", read)
    assert _titles(tmp_path) == ["Q2"]
    assert [c.args[1] for c in read.call_args_list] == ["member-ada", "member-bob"]

    monkeypatch.setattr(recent, "ALL_READ_MAX", 60_000)
    assert _titles(tmp_path) == ["Q3", "Q2", "Q1"]


def test_a_chat_that_cannot_be_read_costs_its_own_lines_only(tmp_path):
    _chat(tmp_path, "ada", [_row(1)])
    (tmp_path / "dashboard_member-bob.jsonl").mkdir()
    assert _titles(tmp_path) == ["Q1"]


@pytest.mark.parametrize(
    "bad",
    [
        _row(9, chosen=[]),
        _row(9, chosen="gone"),
        {**_row(9), "ts": "soon"},
        {**_row(9), "meta": {**_row(9)["meta"], "steer": True, "steerState": {}}},
        '{"decisionCardFace": ' + "[" * 200_000,
    ],
    ids=["chosen", "no-such-answer", "no-date", "steer", "too-deep"],
)
def test_a_row_with_a_bad_shape_costs_that_row_only(tmp_path, bad):
    path = _chat(tmp_path, "ada", [_row(1)])
    with path.open("a", encoding="utf-8") as fh:
        fh.write((bad if isinstance(bad, str) else json.dumps(bad)) + "\n")
    assert _titles(tmp_path) == ["Q1"]


@pytest.mark.parametrize("bad", [{"chosen": []}, {"title": {"a": 1}, "chosen": {}}])
def test_a_waiting_answer_with_a_bad_shape_costs_that_answer_only(bad):
    slot = MagicMock(memory_mode="persistent", _queue=[_row(1), _row(2, **bad)])
    assert [f.line["title"] for f in recent.waiting_answers(_in_state(slot))] == ["Q1"]


@pytest.mark.parametrize("more, lines", [(0, [b"", b"CCCC"]), (1, [b"", b"CCCC", b"BBBB"])])
def test_a_line_that_starts_where_the_read_stops_is_whole(tmp_path, more, lines):
    path = tmp_path / "chat.jsonl"
    path.write_bytes(b"AAAA\nBBBB\nCCCC\n")
    with path.open("rb") as fh:
        assert list(recent._lines_from_the_end(fh, recent._Room(10 + more))) == lines


def test_a_message_id_with_a_secret_in_it_is_not_sent(tmp_path):
    secret = github_classic()
    _chat(tmp_path, "ada", [_row(1, mid=secret), _row(2)])
    got = recent.recent_answers([], tmp_path)
    assert [a["mid"] for a in got] == ["m2", ""]
    assert secret not in json.dumps(got)


def test_a_chat_replaced_by_a_private_one_while_it_is_read_shows_what_was_checked(
    tmp_path,
):
    kept = _chat(tmp_path, "ada", [_row(1)]).read_bytes()
    private = _chat(tmp_path, "new", [_row(2)], mode="incognito").read_bytes()
    path = MagicMock()
    path.open.side_effect = [io.BytesIO(kept), io.BytesIO(private)]
    room = recent._Room(recent.ALL_READ_MAX)
    assert [f.line["title"] for f in recent._in_chat(path, "member-ada", room)] == ["Q1"]


def test_a_deleted_bots_waiting_answer_is_left_out(tmp_path, bots):
    _chat(tmp_path, "bob", [_row(1)])
    assert _titles(tmp_path, [_waits(2, NEWER)]) == ["Q2", "Q1"]
    del bots["dashboard:member-ada"]
    assert _titles(tmp_path, [_waits(2, NEWER)]) == ["Q1"]


#: After every dated row of these tests.
NEWER = 4e9


def test_what_waits_and_what_was_read_are_one_list_the_newest_first(tmp_path):
    _chat(tmp_path, "bob", [_row(3)])
    early = recent._row_epoch(_row(1))
    assert _titles(tmp_path, [_waits(1, early), _waits(5, NEWER)]) == ["Q5", "Q3", "Q1"]


def test_an_answer_a_turn_reads_during_the_look_is_listed_once_and_keeps_no_place(tmp_path):
    row = _row(7)
    row["meta"].update(decisionCardId="c7", decisionCardOpen="o7")
    assert recent.open_of(row) == ("c7", "o7")
    _chat(tmp_path, "ada", [_row(1), row], written=NEWER)
    early = recent._row_epoch(_row(2))
    waiting = [_waits(7, early), *[_waits(n, early + n) for n in range(2, 5)]]
    got = recent.recent_answers(waiting, tmp_path)
    assert [a["title"] for a in got] == ["Q7", "Q4", "Q3", "Q2", "Q1"]
    assert not got[0]["waiting"] and got[0]["ts"]


def test_five_that_wait_and_are_newer_than_every_chat_need_no_look_in_one(tmp_path, monkeypatch):
    _chat(tmp_path, "bob", [_row(1)], written=5)
    monkeypatch.setattr(recent, "_in_chat", MagicMock(side_effect=AssertionError("read")))
    assert _titles(tmp_path, [_waits(n, NEWER + n) for n in range(6)]) == [
        f"Q{n}" for n in (5, 4, 3, 2, 1)
    ]


def test_a_chat_with_newer_rows_than_its_file_says_is_read(tmp_path):
    """The clock was set back: a row is dated after the one above it all the same."""
    _chat(tmp_path, "ada", [_row(n) for n in range(1, 6)], written=NEWER)
    _chat(tmp_path, "bob", [_row(9)], written=5)
    assert _titles(tmp_path) == ["Q9", "Q5", "Q4", "Q3", "Q2"]


def test_every_look_in_a_chat_counts_against_what_one_opening_reads(tmp_path, monkeypatch, bots):
    bots["dashboard:member-cat"] = "cat"
    for at, name in enumerate(("cat", "bob", "ada"), 1):
        path = _chat(tmp_path, name, [_row(at)], mode="incognito", written=at)
    head = len(path.read_bytes().split(b"\n")[0]) + 1
    monkeypatch.setattr(recent, "ALL_READ_MAX", 2 * head)
    read = MagicMock(side_effect=recent._in_chat)
    monkeypatch.setattr(recent, "_in_chat", read)
    assert _titles(tmp_path) == []
    assert [c.args[1] for c in read.call_args_list] == ["member-ada", "member-bob"]

    room = recent._Room(10_000, 400)
    recent._in_chat(_chat(tmp_path, "ada", [_row(n) for n in range(9)]), "member-ada", room)
    assert (room.left, room.chat) == (9_600, 0)
    recent._may_hold_newer(path, 0, recent._Room(0))


class _Grows(io.BytesIO):
    """A chat that gets a row right after the look has gone to its last rows."""

    def seek(self, at, whence=0):
        place = super().seek(at, whence)
        if at < 0:
            super().seek(0, os.SEEK_END)
            self.write(json.dumps(_row(9)).encode() + b"\n")
            super().seek(place)
        return place


def test_a_row_added_during_the_look_at_a_chats_end_is_not_read():
    path = MagicMock()
    path.open.return_value = _Grows(json.dumps(_row(1)).encode() + b"\n")
    assert not recent._may_hold_newer(path, recent._row_epoch(_row(5)), recent._Room(10_000))


def _busy(slot):
    slot.task = MagicMock()
    slot.task.done.return_value = False
    slot._acp_client = MagicMock(
        supports_steer=True, awaiting_permission=False, steer=AsyncMock(return_value=True)
    )


@pytest.mark.asyncio
async def test_a_steered_answer_waits_until_its_turn_has_read_it(env):  # noqa: F811
    from kiro_crew.dashboard.chat_turn.steer_queue import _mark_steer_row_state

    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as client:
        await _send(client, slot, rec, steer=True)
        assert state.flush_slot_now(slot)
        assert slot.messages[-1]["meta"]["steerState"] == "written"
        (line,) = await _list(client)
        assert (line["waiting"], line["ts"], line["mid"]) == (True, "", "")

        # Not open any more: the answer that still waited is not listed.
        del state._slots[slot.key]
        assert await _list(client) == []
        state._slots[slot.key] = slot

        (text,) = slot._pending_steers
        assert _mark_steer_row_state(state, slot, text, "consumed")
        slot._pending_steers.clear()
        assert state.flush_slot_now(slot)
        (line,) = await _list(client)
        assert (line["waiting"], line["ts"]) == (False, slot.messages[-1]["ts"])


@pytest.mark.asyncio
async def test_what_waits_in_two_chats_is_listed_by_when_it_was_given(env):  # noqa: F811
    state, ada, bob, _, _, app = env
    cards = [
        (slot, await _open(state, slot, title=title))
        for slot, title in ((bob, "First?"), (ada, "Second?"), (bob, "Third?"))
    ]
    now = iter(range(100, 200))
    async with TestClient(TestServer(app)) as client:
        for slot, rec in cards:
            slot.task = MagicMock()
            slot.task.done.return_value = False
            await _send(client, slot, rec, steer=False)
            store = state._decision_card_store
            store._cards[rec["card_id"]]["waiting_answer"]["at"] = next(now)
        assert [a["title"] for a in await _list(client)] == ["Third?", "Second?", "First?"]


def test_a_forged_open_costs_no_other_line(tmp_path):
    bad = _row(2)
    bad["meta"].update(decisionCardId="c2", decisionCardOpen=[])
    _chat(tmp_path, "ada", [_row(1), bad])
    assert _titles(tmp_path) == ["Q2", "Q1"]
