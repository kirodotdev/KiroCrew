"""A decision card's answer pressed while its Bot is busy: steered or queued, never refused.

Asserted on the real ``POST /api/chat`` route. The answer takes the composer's busy
path under the owner's busy-send choice (the body's ``steer`` flag); whatever arm it
takes, its row carries the card it answers, the card stays ``sending`` until that row
is on disk, and nothing open on the thread (a tool approval, a question) can take it
for its answer. A Dashboard page's card keeps its busy refusal.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` is a fixture
    _answer,
    _open,
    _user_rows,
    env,
)

from kiro_crew.dashboard import card_send, chat_runner, decision_cards, decision_cards_busy
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND, _dequeue_next_message
from kiro_crew.history_schema import HUMAN_TURN_META_KEY, PERSON_AUTHORITY_WITHHELD_META_KEY
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout

TEXT = "[Decision card: Which page?] Go with B"


@web.middleware
async def _from_the_dashboard(request, handler):
    """The owner's own dashboard, as the token check marks it."""
    request["is_dashboard_user"] = True
    return await handler(request)


def _busy(slot, *, steers=True):
    """The slot looks mid-turn, on an engine that takes a steer (or not)."""
    task = MagicMock()
    task.done.return_value = False
    slot.task = task
    client = MagicMock()
    client.supports_steer = steers
    client.awaiting_permission = False
    client.has_active_turn = lambda: True
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client
    return client


def _sending(state):
    return [r["card_id"] for r in decision_cards.store_for(state).sending()]


def _answers_in_queue(slot, rec):
    return [
        e
        for e in slot._queue
        if (e.get("meta") or {}).get(decision_cards.CARD_ID_META_KEY) == rec["card_id"]
    ]


@pytest.mark.asyncio
async def test_a_busy_answer_with_steer_on_goes_into_the_running_turn(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
        assert (await resp.json()).get("steered") is True
    client.steer.assert_awaited_once_with(TEXT)
    (row,) = _user_rows(slot)
    assert row["content"] == TEXT
    assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    assert row["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    assert turns == [] and slot._queue == []
    # Received: not open again, and settled only by its row on disk.
    assert decision_cards.open_cards(state) == []
    assert _sending(state) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True], ids=["card", "typed"])
async def test_a_steered_answer_is_not_the_person_typing_or_coming_back(
    env,  # noqa: F811
    monkeypatch,
    typed,
):
    """The words are the Bot's: no typed mark, and a loop waiting for the person still waits.

    A typed steer on the same route keeps both.
    """
    from kiro_crew import autonudge

    released: list[str] = []
    monkeypatch.setattr(
        autonudge, "release_approval_hold_for", lambda key, **_: released.append(key)
    )
    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    _busy(slot)
    body = (
        {"slot": slot.key, "message": "Go with B", "steer": True}
        if typed
        else _answer(slot, rec, steer=True)
    )
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=body)
        assert (await resp.json()).get("steered") is True
    (row,) = _user_rows(slot)
    assert (row["meta"].get(HUMAN_TURN_META_KEY) is True) is typed
    # As an idle answer's row does, so a Regenerate of it lends no person's authority.
    assert (row["meta"].get(PERSON_AUTHORITY_WITHHELD_META_KEY) is True) is not typed
    assert released == ([slot.key] if typed else [])


#: Who the running turn is, by the marks its start leaves on the slot.
_RUNNING_TURNS = {
    "owner": {"_turn_user_sent": True, "_turn_owner_sent": True, "_turn_mode_opener": True},
    "own-crew": {"_turn_mode_opener": True},
    "channel": {"_turn_channel_origin": True},
    "outside": {"_turn_foreign_steered": True},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", list(_RUNNING_TURNS))
async def test_a_steered_answer_leaves_the_turns_approvals_as_they_were(env, turn):  # noqa: F811
    """What the turn may do without asking is the same after the answer: no more, no less."""
    from kiro_crew.dashboard import approval_opener, deny_override, grant_answers
    from kiro_crew.dashboard.chat_turn import kas_step_mode

    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    _busy(slot)
    marks = dict.fromkeys(
        (
            "_turn_user_sent",
            "_turn_owner_sent",
            "_turn_mode_opener",
            "_turn_channel_origin",
            "_turn_channel_narrowed",
            "_turn_foreign_steered",
        ),
        False,
    )
    for name, value in {**marks, **_RUNNING_TURNS[turn]}.items():
        setattr(slot, name, value)
    running = SimpleNamespace(_approval_opener="opener", session_key=f"dashboard:{slot.key}")

    def approvals():
        return {
            **{name: getattr(slot, name) for name in marks},
            "owners": deny_override.turn_is_owners(slot),
            "mode": deny_override.turn_follows_chat_mode(slot),
            "for another": kas_step_mode._turn_works_for_another(slot),
            "late yes": grant_answers.takes_answers(slot, running),
        }

    before = approvals()
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert (await resp.json()).get("steered") is True
    assert approvals() == before
    # Whose late yes the turn's cards wait for: any steered text, a typed one too, ends that
    # for a turn that was not the owner's, so a stranger never approves what the owner shaped.
    kept = turn in ("owner", "own-crew")
    assert (approval_opener.opener_of(slot, running) is not None) is kept


@pytest.mark.asyncio
async def test_a_busy_answer_with_steer_off_is_queued_for_the_next_turn(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 200
        assert (await resp.json())["queued"] is True
    client.steer.assert_not_awaited()
    (entry,) = _answers_in_queue(slot, rec)
    assert entry["content"] == TEXT
    assert entry["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    # Its own turn later is a card's turn, as an idle answer's is.
    assert not entry.get("_directive_user_origin")
    assert not entry.get("_directive_owner_origin")
    assert turns == [] and _user_rows(slot) == []
    assert _sending(state) == [rec["card_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("steer", [True, False])
async def test_a_busy_answer_sent_again_is_told_it_is_in(env, steer):  # noqa: F811
    """Its response was lost: the same answer is not steered or queued a second time."""
    state, slot, _, _, _, app = env
    client = _busy(slot)
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as http:
        for already in (False, True):
            resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=steer))
            assert resp.status == 200
            assert ((await resp.json()).get("already") is True) is already
        other = await http.post("/api/chat?ws=1", json=_answer(slot, rec, "a", steer=steer))
        assert (await other.json())["code"] == "decision_card_answered"
    assert client.steer.await_count == (1 if steer else 0)
    assert len(_answers_in_queue(slot, rec)) == (0 if steer else 1)


@pytest.mark.asyncio
async def test_a_queued_answer_cannot_be_edited_in_place(env):  # noqa: F811
    """Its row would settle the card with words the card never offered."""
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_delivery import queue_entry_view

    state, slot, _, _, _, app = env
    app.router.add_patch(
        "/api/chat/slots/{slot}/queue/{queue_id}", chat_handlers.api_chat_slot_queue_edit
    )
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        (entry,) = _answers_in_queue(slot, rec)
        resp = await http.patch(
            f"/api/chat/slots/{slot.key}/queue/{entry['id']}", json={"content": "Go with C"}
        )
        assert resp.status == 409
        assert (await resp.json())["code"] == "queue_item_card_answer"
    assert slot.queue_edit_by_id(entry["id"], "Go with C") is False
    (entry,) = _answers_in_queue(slot, rec)
    assert entry["content"] == TEXT
    # The queue card is told, so it offers no pencil.
    assert queue_entry_view(entry)["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    assert _sending(state) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_engine_that_cannot_steer_queues_the_answer(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot, steers=False)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    assert len(_answers_in_queue(slot, rec)) == 1
    assert _sending(state) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_steer_the_engine_refuses_is_queued_instead(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    client.steer = AsyncMock(return_value=False)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    assert len(_answers_in_queue(slot, rec)) == 1
    assert _user_rows(slot) == []
    assert _sending(state) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_busy_answer_never_answers_an_open_tool_approval(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    future = asyncio.get_running_loop().create_future()
    slot._approval_futures["req-1"] = future
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    # Queued behind the approval, never steered into the turn that waits on it.
    client.steer.assert_not_awaited()
    assert not future.done()
    assert len(_answers_in_queue(slot, rec)) == 1
    future.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [True, False])
async def test_a_busy_answer_never_answers_an_open_question(env, blocking):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    slot._question_pending = {"q-1": {"blocking": blocking, "questions": [{"question": "?"}]}}
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    assert set(slot._question_pending) == {"q-1"}
    assert len(_answers_in_queue(slot, rec)) == 1


@pytest.mark.asyncio
async def test_a_question_that_opens_while_the_steer_waits_keeps_the_answer_out(
    env, monkeypatch  # noqa: F811
):
    """The steer waits for a retract to clear; what opened meanwhile is asked about again."""
    from kiro_crew.dashboard import steer_retract

    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)

    async def opens(waiting):
        waiting._question_pending = {"q-1": {"blocking": True, "questions": [{"question": "?"}]}}

    monkeypatch.setattr(steer_retract, "wait_for_clear", opens)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    assert set(slot._question_pending) == {"q-1"}
    assert len(_answers_in_queue(slot, rec)) == 1


@pytest.mark.asyncio
async def test_a_busy_answer_never_answers_a_question_parked_in_the_gateway(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    state._pending_questions["ask-1"] = {"slot": slot.key, "questions": [], "ts": 0}
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    assert set(state._pending_questions) == {"ask-1"}
    assert len(_answers_in_queue(slot, rec)) == 1


@pytest.mark.asyncio
async def test_a_busy_answer_goes_behind_messages_already_queued(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    slot.queue_append("typed earlier")
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    assert [e["content"] for e in slot._queue] == ["typed earlier", TEXT]


@pytest.mark.asyncio
async def test_a_busy_answer_while_a_stop_is_under_way_is_queued(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    client = _busy(slot)
    slot._stop_state = "soft_pending"
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    assert len(_answers_in_queue(slot, rec)) == 1
    slot._stop_state = "idle"


@pytest.mark.asyncio
async def test_a_busy_answer_waits_for_running_sub_agents(env):  # noqa: F811
    """Queued behind the turn without the composer's mark, so the wave still holds it."""
    from kiro_crew.dashboard.chat_utils import COMPOSER_SEND_META

    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    client = _busy(slot)
    subs = MagicMock()
    subs.running_agents_for.return_value = [{"id": "child-1"}]
    state.subagents = subs
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    client.steer.assert_not_awaited()
    (entry,) = _answers_in_queue(slot, rec)
    assert COMPOSER_SEND_META not in entry["meta"]


@pytest.mark.asyncio
async def test_an_idle_answer_waits_for_running_sub_agents_like_a_held_send(env):  # noqa: F811
    """Delivered as the next turn after the wave, not between its completion events."""
    from kiro_crew.dashboard.chat_utils import COMPOSER_SEND_META

    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    subs = MagicMock()
    subs.running_agents_for.return_value = [{"id": "child-1"}]
    state.subagents = subs
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
        assert (await resp.json())["queued"] is True
    assert turns == []
    (entry,) = _answers_in_queue(slot, rec)
    assert entry["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    assert COMPOSER_SEND_META not in entry["meta"]
    assert not entry.get("_directive_user_origin")
    assert _sending(state) == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_answer_waits_behind_the_turn_a_resume_still_owes(env, monkeypatch):  # noqa: F811
    """Resume all goes on with the turn that Pause all stopped first; the answer follows it."""
    from kiro_crew import crew_pause

    state, slot, _, turns, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    state.subagents = None
    owed = [True]
    monkeypatch.setattr(crew_pause, "resume_owes", lambda _slot: owed[0])
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert (await resp.json())["queued"] is True
    assert turns == [] and len(_answers_in_queue(slot, rec)) == 1
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()) as run_chat,
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is False
        owed[0] = False
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    assert run_chat.call_args.args[2] == TEXT
    assert not slot._queue


@pytest.mark.asyncio
@pytest.mark.parametrize("ahead", ["nothing", "a-retry", "a-retry-then-stopped"])
async def test_an_answer_waits_behind_a_finished_jobs_turn(
    env, monkeypatch, ahead: str  # noqa: F811
):
    """A job's turn runs before the queue. The answer stays saved through it and goes out once,
    after the failed message that waits to be sent again; a Stop there ends only that message.
    """
    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    client = _busy(slot)
    if ahead != "nothing":
        slot.queue_insert(
            0,
            "the message",
            kind=SYNTHETIC_RECOVERY_KIND,
            meta={TURN_ACTOR_META_KEY: "user", chat_runner._RECOVERY_TURN_META_KEY: "t1"},
        )
    async with TestClient(TestServer(app)) as http:
        # Steered when it can be: never into the job's turn past a message that waits.
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=ahead != "nothing"))
        assert (await resp.json())["queued"] is True
    client.steer.assert_not_awaited()
    slot.task = slot._acp_client = state.subagents = None
    waiting = [entry["content"] for entry in slot._queue]
    assert waiting == (["the message"] if ahead != "nothing" else []) + [TEXT]

    wake, job = object(), MagicMock()
    monkeypatch.setattr(chat_runner, "_waiting_job_wake", lambda *_a: wake)
    monkeypatch.setattr(chat_runner, "_spawn_agent_turn", job)
    ended = {"predecessor_actor": "user", "predecessor_turn_id": "t1"}
    assert await chat_runner._start_next_queued_turn(state, slot, **ended) is True
    job.assert_called_once()
    assert [entry["content"] for entry in slot._queue] == waiting
    assert _sending(state) == [rec["card_id"]] and not decision_cards.open_cards(state)
    assert decision_cards.store_for(state).keeps(rec["card_id"], rec["open_id"])

    if ahead == "a-retry-then-stopped":
        slot._stopping = True
        slot._stopping = False
        waiting.remove("the message")
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()) as run_chat,
    ):
        for _ in waiting:
            slot.task = None
            assert await chat_runner._start_next_queued_turn(state, slot, **ended) is True
    assert [call.args[2] for call in run_chat.call_args_list] == waiting
    assert run_chat.call_args.kwargs.get("_card_origin") is True
    assert not slot._queue
    job.assert_called_once()
    answers = [
        row
        for row in _user_rows(slot)
        if row["meta"].get(decision_cards.CARD_ID_META_KEY) == rec["card_id"]
    ]
    assert len(answers) == 1
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_a_steer_the_turn_ends_before_taking_is_requeued_as_a_cards_turn(
    env,  # noqa: F811
):
    from kiro_crew.dashboard.chat_utils import COMPOSER_SEND_META

    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    assert slot._pending_steers == [TEXT]
    chat_runner._requeue_unconsumed_steers(state, slot)
    head = slot._queue[0]
    assert head["content"] == TEXT
    assert head["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    assert head["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    # It waits for a sub-agent wave as a queued answer does.
    assert COMPOSER_SEND_META not in head["meta"]
    assert not head.get("_directive_user_origin")
    assert not head.get("_directive_owner_origin")
    # Still received once: the card is not open again for a second press.
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_a_queued_answer_drains_as_a_cards_turn_with_its_card_on_the_row(
    env,  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    slot.task = None
    slot._acp_client = None
    state.subagents = None
    sent: list[tuple] = []
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()) as run_chat,
        patch.object(state, "broadcast_ws", lambda kind, *a, **k: sent.append((kind, a, k))),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    # A tab draws the row from this frame, so its pencil, pin and menu know it is a card's.
    (pop,) = [s for s in sent if s[0] == "queue_pop"]
    assert rec["card_id"] in repr(pop)
    assert run_chat.call_args.args[2] == TEXT
    assert run_chat.call_args.kwargs.get("_card_origin") is True
    assert not run_chat.call_args.kwargs.get("_directive_user_origin")
    (row,) = _user_rows(slot)
    assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]


def test_queued_answers_never_merge_into_one_row(env):  # noqa: F811
    _, slot, _, _, _, _ = env
    slot.queue_append("typed earlier")
    slot.queue_append("first answer", meta={decision_cards.CARD_ID_META_KEY: "a" * 32})
    slot.queue_append("second answer", meta={decision_cards.CARD_ID_META_KEY: "b" * 32})
    drained = [_dequeue_next_message(slot, merge_enabled=True)[0] for _ in range(3)]
    assert drained == ["typed earlier", "first answer", "second answer"]


@pytest.mark.asyncio
async def test_several_busy_answers_are_each_sent_in_order(env):  # noqa: F811
    state, slot, _, _, _, app = env
    first = await _open(state, slot)
    second = await _open(state, slot, title="Which name?")
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, first))).status == 200
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, second))).status == 200
    assert [e["content"] for e in slot._queue] == [
        TEXT,
        "[Decision card: Which name?] Go with B",
    ]
    assert sorted(_sending(state)) == sorted([first["card_id"], second["card_id"]])


@pytest.mark.asyncio
async def test_an_idle_answer_retires_no_open_question(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    slot._question_pending = {"q-1": {"blocking": False, "questions": [{"question": "?"}]}}
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    assert set(slot._question_pending) == {"q-1"}


@pytest.mark.asyncio
async def test_a_hard_stop_that_discards_a_queued_answer_opens_its_card_again(
    env,  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    discarded = [e.get("meta") for e in slot._queue]
    slot._queue.clear()
    decision_cards_busy.reopen_discarded(state, discarded)
    await asyncio.wait_for(asyncio.gather(*decision_cards_busy._keep), timeout=default_timeout())
    (card,) = decision_cards.open_cards(state)
    assert card["card_id"] == rec["card_id"]
    assert _sending(state) == []


@pytest.mark.asyncio
async def test_a_queued_answer_the_owner_cancels_opens_its_card_again(env):  # noqa: F811
    """The queue card's Cancel discards the answer before any turn read it."""
    from kiro_crew.dashboard import chat_handlers

    state, slot, _, _, _, app = env
    app.router.add_delete(
        "/api/chat/slots/{slot}/queue/{queue_id}", chat_handlers.api_chat_slot_queue_cancel
    )
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        (entry,) = _answers_in_queue(slot, rec)
        resp = await http.delete(f"/api/chat/slots/{slot.key}/queue/{entry['id']}")
        assert resp.status == 200, await resp.text()
    assert _answers_in_queue(slot, rec) == []
    await asyncio.wait_for(asyncio.gather(*decision_cards_busy._keep), timeout=default_timeout())
    (card,) = decision_cards.open_cards(state)
    assert card["card_id"] == rec["card_id"]
    assert _sending(state) == []


@pytest.mark.asyncio
async def test_a_queued_answer_an_edit_cuts_as_a_put_back_opens_its_card_again(
    env,  # noqa: F811
):
    from kiro_crew.dashboard import responsive_chat

    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    (entry,) = _answers_in_queue(slot, rec)
    row = {"role": "user", "content": entry["content"]}
    entry[responsive_chat.PUT_BACK_KEY] = "group-1"
    entry["_responsive_row"] = row
    responsive_chat.withdraw_put_backs(state, slot, {id(row)})
    assert _answers_in_queue(slot, rec) == []
    await asyncio.wait_for(asyncio.gather(*decision_cards_busy._keep), timeout=default_timeout())
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    assert _sending(state) == []


def test_only_a_discarded_answer_opens_a_card():
    assert decision_cards_busy._discarded_cards([None, {}, {"sendId": "x"}]) == []
    meta = {decision_cards.CARD_ID_META_KEY: "c" * 32, "decisionCardOpen": "o"}
    assert decision_cards_busy._discarded_cards([meta]) == [("c" * 32, "o")]
    # A requeued steer the turn may have read is never offered for a second answer.
    maybe_read = {**meta, "steer_possibly_delivered": True}
    assert decision_cards_busy._discarded_cards([maybe_read]) == []


@pytest.mark.asyncio
async def test_a_refused_busy_answer_opens_its_card_again(env, monkeypatch):  # noqa: F811
    """A refusal before the answer was steered or queued: nothing was received."""
    from aiohttp import web

    from kiro_crew.shared_crew import admission_entry as sc_entry

    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)

    async def closed(*_args, **_kwargs):
        return web.json_response({"code": "slot_closed"}, status=409)

    monkeypatch.setattr(sc_entry, "refuse_if_slot_closed", closed)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 409
    assert slot._queue == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_dashboard_card_busy_refusal_is_unchanged(env, monkeypatch):  # noqa: F811
    """A Dashboard page's card on a busy thread is refused as before, never queued."""
    state, slot, _, turns, _, app = env
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.sections import KiroCrewAgentConfig

    # The page's own switch is on for this Bot; the decision answers above never read it.
    cfg = KiroCrewConfig.load()
    cfg.agents = {"ada": KiroCrewAgentConfig(dashboard_card_send=True)}
    page = {"slot": slot.key, "message": "Approve", "origin": card_send.CARD_ORIGIN}
    client = _busy(slot)
    async with TestClient(TestServer(app)) as http:
        busy = await http.post("/api/chat?ws=1", json=page)
        assert busy.status == 409
        assert (await busy.json())["code"] == "card_send_slot_busy"
        steered = await http.post("/api/chat?ws=1", json={**page, "steer": True})
        assert steered.status == 409
        assert (await steered.json())["code"] == "card_send_slot_busy"
        slot.task = None
        slot._acp_client = None
        future = asyncio.get_running_loop().create_future()
        slot._approval_futures["req-1"] = future
        pending = await http.post("/api/chat?ws=1", json=page)
        assert pending.status == 409
        assert (await pending.json())["code"] == "card_send_pending_decision"
        del slot._approval_futures["req-1"]
        future.cancel()
        clock = ManualClock(monotonic_start=1000.0)
        clock.install(monkeypatch, card_send)
        card_send._reset_rate_limit_for_tests()
        assert (await http.post("/api/chat?ws=1", json=page)).status == 200
        again = await http.post("/api/chat?ws=1", json=page)
        assert again.status == 429
        assert (await again.json())["code"] == "card_send_rate_limited"
    client.steer.assert_not_awaited()
    assert slot._queue == []
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_steer_settles_its_card_only_once_a_turn_reads_it(env):  # noqa: F811
    """A ``written`` or ``requeued`` row is not delivery: a Cancel opens the card again."""
    from kiro_crew.dashboard import chat_handlers

    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    app.router.add_delete(
        "/api/chat/slots/{slot}/queue/{queue_id}", chat_handlers.api_chat_slot_queue_cancel
    )
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (
            await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        ).status == 200
        assert state.flush_slot_now(slot)
        assert await decision_cards.settle_sending(state) is True
        chat_runner._requeue_unconsumed_steers(state, slot)
        assert state.flush_slot_now(slot)
        assert await decision_cards.settle_sending(state) is True
        assert _sending(state) == [rec["card_id"]]
        (entry,) = _answers_in_queue(slot, rec)
        resp = await http.delete(f"/api/chat/slots/{slot.key}/queue/{entry['id']}")
        assert resp.status == 200, await resp.text()
    await asyncio.wait_for(asyncio.gather(*decision_cards_busy._keep), timeout=default_timeout())
    (card,) = decision_cards.open_cards(state)
    assert card["card_id"] == rec["card_id"]


@pytest.mark.asyncio
async def test_a_steered_answer_offers_no_take_back(env):  # noqa: F811
    """A taken-back row reaches no turn, and nothing would open its card again."""
    from kiro_crew.dashboard.chat_delivery import STEER_RETRACTABLE_META

    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    _busy(slot).supports_steer_retract = True
    async with TestClient(TestServer(app)) as http:
        assert (
            await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        ).status == 200
    (row,) = _user_rows(slot)
    assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    assert STEER_RETRACTABLE_META not in row["meta"]


#: What each engine's consumed event carries for a steer, as its own tests pin it:
#: KAS echoes the wrapped text (``test_steer_text_only_turn.py``) and may echo it bare
#: (``steer_settle.py``); claude's receipt is the client's own wrap of the text
#: (``test_claude_steer_read_mark.py``).
_ENGINE_ECHOES = {
    "kas-wrapped": f"<user_message>\n{TEXT}\n</user_message>",
    "kas-bare": TEXT,
    "claude": f"<user_message>\n{TEXT}\n</user_message>",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("echo", list(_ENGINE_ECHOES.values()), ids=list(_ENGINE_ECHOES))
async def test_a_steered_answer_the_engine_reports_read_settles_its_card(env, echo):  # noqa: F811
    """The engine's consumed event marks the row ``consumed``, and that row settles the card."""
    from kiro_crew.acp.types import wrap_user_message
    from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers

    assert _ENGINE_ECHOES["claude"] == wrap_user_message(TEXT)
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (
            await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        ).status == 200
    assert state.flush_slot_now(slot)
    assert await decision_cards.settle_sending(state) is True
    _settle_consumed_steers(slot, echo, state)
    (row,) = _user_rows(slot)
    assert row["meta"]["steerState"] == "consumed"
    assert state.flush_slot_now(slot)
    assert await decision_cards.settle_sending(state) is False
    assert _sending(state) == [] and decision_cards.open_cards(state) == []


def _pushes(monkeypatch, state):
    frames: list[dict] = []
    monkeypatch.setattr(
        state,
        "broadcast_ws",
        lambda kind, data, *a, **k: frames.append(data) if kind == "queue_push" else None,
        raising=False,
    )
    return frames


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["queued", "held", "requeued"])
async def test_every_queue_push_of_an_answer_names_its_card(env, monkeypatch, arm):  # noqa: F811
    """The tab hides the pencil from the frame alone, before any listing refresh."""
    state, slot, _, _, _, app = env
    frames = _pushes(monkeypatch, state)
    rec = await _open(state, slot)
    if arm == "held":
        subs = MagicMock()
        subs.running_agents_for.return_value = [{"id": "child-1"}]
        state.subagents = subs
    else:
        _busy(slot)
    if arm == "requeued":
        app.middlewares.append(_from_the_dashboard)
    steer = arm != "queued"
    async with TestClient(TestServer(app)) as http:
        assert (
            await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=steer))
        ).status == 200
    if arm == "requeued":
        assert frames == []
        chat_runner._requeue_unconsumed_steers(state, slot)
    (push,) = frames
    assert push["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]


@pytest.mark.asyncio
async def test_a_queued_answer_whose_words_the_drain_redacts_again_still_settles(
    env,  # noqa: F811
):
    """The drain redacts a card's turn a second time; the row must still read as an
    answer the card offered."""
    from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

    state, slot, _, _, _, app = env
    rec = await _open(state, slot, title=f"Key {SAMPLE_SLACK_BOT_TOKEN}?")
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    slot.task = None
    slot._acp_client = None
    state.subagents = None
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", return_value=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    (row,) = _user_rows(slot)
    assert SAMPLE_SLACK_BOT_TOKEN not in row["content"]
    assert state.flush_slot_now(slot)
    await decision_cards.settle_sending(state)
    assert _sending(state) == [] and decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_a_requeued_or_restored_answer_cannot_be_edited_either(env):  # noqa: F811
    from kiro_crew.dashboard.slot_queue_repository import sanitize_restored_queue

    state, slot, _, _, _, app = env
    app.middlewares.append(_from_the_dashboard)
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    chat_runner._requeue_unconsumed_steers(state, slot)
    head = slot._queue[0]
    assert slot.queue_edit_by_id(head["id"], "Go with C") is False
    (restored,) = sanitize_restored_queue([dict(head)])
    assert restored["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
    slot._queue[:] = [restored]
    assert slot.queue_edit_by_id(restored["id"], "Go with C") is False
    assert slot._queue[0]["content"] == TEXT


@pytest.mark.asyncio
async def test_send_now_moves_the_answer_itself_with_its_words_and_card(env):  # noqa: F811
    """Send now and a reorder move the one entry; nothing rebuilds its text."""
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    slot.queue_append("typed earlier")
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    (entry,) = _answers_in_queue(slot, rec)
    assert slot.queue_promote_by_id(entry["id"]) is True
    assert slot._queue[0] is entry and entry["content"] == TEXT
    assert entry["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]


@pytest.mark.asyncio
async def test_a_steered_answer_the_engine_reads_retires_no_question_asked_after_it(
    env,  # noqa: F811
):
    """The turn asks a question between the steer and its read echo: the echo of a
    card's answer leaves that question open, as a typed steer's would not."""
    from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers

    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    _busy(slot)
    async with TestClient(TestServer(app)) as http:
        assert (
            await http.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        ).status == 200
    slot._question_pending = {"q-1": {"blocking": False, "questions": [{"question": "?"}]}}
    _settle_consumed_steers(slot, TEXT, state)
    (row,) = _user_rows(slot)
    assert row["meta"]["steerState"] == "consumed"
    assert set(slot._question_pending) == {"q-1"}
