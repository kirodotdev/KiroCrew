"""Decision cards: the answer, on the real ``POST /api/chat`` route.

The answer is asserted on the real route, so the text, the tag and the row mark are what
the handler did. Every refusal also leaves the thread as it was: no row, no turn, and the
card still open. Covers who may answer, a second answer, tool approvals, other Bots'
threads, and a restart before or after the answer landed.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` and ``bot_session`` are fixtures
    _answer,
    _bot,
    _decision_rows,
    _locked,
    _open,
    _store,
    _stored_status,
    _tamper_with_malformed_records,
    _user_rows,
    bot_session,
    env,
)

from kiro_crew.dashboard import (
    card_send,
    chat_handlers,
    decision_cards,
    decision_cards_delivery,
)
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY
from kiro_crew.dashboard.handlers import decision_cards as routes
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.testing.clock import ManualClock


@pytest.mark.asyncio
async def test_an_answer_is_one_tagged_turn_with_the_cards_own_text(env):  # noqa: F811
    state, slot, _, turns, frames, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        # The body's own message is ignored: the words are the card's.
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, message="rm -rf"))
        assert resp.status == 200
        await asyncio.sleep(0)
    expected = "[Decision card: Which page?] Go with B"
    (row,) = _user_rows(slot)
    assert row["content"] == expected
    assert row["meta"][card_send.CARD_ORIGIN_META_KEY] is True
    assert HUMAN_TURN_META_KEY not in row["meta"]
    ((text, kwargs),) = turns
    assert text == expected
    assert kwargs["_card_origin"] is True
    assert kwargs["_directive_user_origin"] is False
    assert decision_cards.open_cards(state) == []
    kind, frame = frames[-1]
    assert kind == decision_cards.WS_EVENT and frame["cards"] == []


@pytest.mark.asyncio
async def test_a_signed_in_non_owner_is_refused_before_anything_is_read(
    env, monkeypatch  # noqa: F811
):
    """Every owner-side route checks the caller first, with main's card-send check."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    reads: list[str] = []
    transcript, ready, store_for = (
        decision_cards_delivery._answer_on_disk,
        decision_cards.ready,
        decision_cards.store_for,
    )

    def counted(name, fn):
        def wrapper(*a, **k):
            reads.append(name)
            return fn(*a, **k)

        return wrapper

    monkeypatch.setattr(
        decision_cards_delivery, "_answer_on_disk", counted("transcript", transcript)
    )
    monkeypatch.setattr(decision_cards, "ready", counted("ready", ready))
    monkeypatch.setattr(decision_cards, "store_for", counted("store_for", store_for))
    # The send's own reads of the named thread, which run before the card gate.
    monkeypatch.setattr(
        chat_handlers,
        "_loading_refusal",
        counted("_loading_refusal", chat_handlers._loading_refusal),
    )
    monkeypatch.setattr(
        chat_handlers,
        "load_window_off_loop",
        counted("load_window_off_loop", chat_handlers.load_window_off_loop),
    )
    stranger = {"X-Test-User": "someone-else"}
    unknown = "f" * 32
    async with TestClient(TestServer(app)) as client:

        async def both(send):
            real, missing = await send(rec["card_id"]), await send(unknown)
            return (real.status, await real.json()), (missing.status, await missing.json())

        for answer_id in ("b", "no-such-answer"):
            real, missing = await both(
                lambda cid, a=answer_id: client.post(
                    "/api/chat?ws=1",
                    json=_answer(slot, {"card_id": cid}, answer_id=a),
                    headers=stranger,
                )
            )
            assert real == missing
            assert real[0] == 403 and real[1]["code"] == "card_origin_not_allowed"
        real, missing = await both(
            lambda cid: client.get(f"/api/decision-cards/{cid}/frame", headers=stranger)
        )
        assert real == missing and real[0] == 403 and real[1]["code"] == "owner_only"
        listed = await client.get("/api/decision-cards", headers=stranger)
        assert listed.status == 403 and (await listed.json())["code"] == "owner_only"
    assert reads == []
    assert turns == [] and _user_rows(slot) == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_answer_with_a_send_id_echoes_its_row_to_the_tabs(env, monkeypatch):  # noqa: F811
    state, slot, _, _, _, app = env
    echoed: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        state, "broadcast_ws", lambda kind, data: echoed.append((kind, data)), raising=False
    )
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, meta={"sendId": "s-1"}))
        assert resp.status == 200
        await asyncio.sleep(0)
    rows = [data for kind, data in echoed if kind == "chat_message"]
    assert [r["content"] for r in rows] == ["[Decision card: Which page?] Go with B"]


@pytest.mark.parametrize(
    ("committed", "status", "body", "open_after"),
    [
        (True, 202, {"queued": True}, 0),
        (True, 200, {"ok": True}, 0),
        # Written, then the session closed: the row is in the thread.
        (True, 409, {"code": "slot_closed"}, 0),
        # A Stop or Pause all held the turn after the row was written.
        (True, 200, {"stopped": True}, 0),
        (False, 409, {"code": "x"}, 1),
        (False, 503, {"code": "x"}, 1),
    ],
)
@pytest.mark.asyncio
async def test_an_answer_is_open_again_only_on_a_refusal_before_its_row(
    env, committed, status, body, open_after  # noqa: F811
):
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    request = {
        decision_cards.ANSWER_REQUEST_KEY: rec["card_id"],
        decision_cards.ANSWER_OPEN_KEY: store.get(rec["card_id"])["open_id"],
    }
    if committed:
        request[decision_cards.ANSWER_COMMITTED_KEY] = True
    request_obj = type(
        "R", (), {"get": lambda self, k, d=None: request.get(k, d), "app": {"state": state}}
    )()
    await decision_cards.after_chat_send(request_obj, web.json_response(body, status=status))
    assert len(decision_cards.open_cards(state)) == open_after
    # Nothing finishes on the receipt: a card not open again waits for its row.
    assert [r["card_id"] for r in store.sending()] == ([] if open_after else [rec["card_id"]])


@pytest.mark.asyncio
async def test_a_card_is_listed_while_its_bots_tab_is_not_open(env):  # noqa: F811
    """After a restart a Bot's tab comes back only when someone opens it; its card shows first."""
    state, slot, _, _, _, _ = env
    rec = await _open(state, slot)
    del state._slots[slot.key]
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_card_never_answers_an_open_tool_approval(env):  # noqa: F811
    """Busy on an approval: the answer queues behind it and the approval stays open.

    Every busy arm is pinned in ``test_decision_cards_busy.py``.
    """
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    task = asyncio.get_running_loop().create_future()
    slot.task = task
    future = asyncio.get_running_loop().create_future()
    slot._approval_futures["req-1"] = future
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec, steer=True))
        assert resp.status == 200
    assert not future.done()
    assert turns == [] and _user_rows(slot) == []
    assert [e["content"] for e in slot._queue] == ["[Decision card: Which page?] Go with B"]
    assert decision_cards.open_cards(state) == []
    future.cancel()
    task.cancel()


@pytest.mark.asyncio
async def test_a_card_never_reaches_another_bots_thread(env):  # noqa: F811
    state, slot, other, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={**_answer(slot, rec), "slot": other.key})
        assert resp.status == 403
        assert (await resp.json())["code"] == "card_target_invalid"
        plain = state.get_or_create_slot("chat-1")
        resp = await client.post("/api/chat?ws=1", json={**_answer(slot, rec), "slot": plain.key})
        assert resp.status == 403
    assert turns == [] and _user_rows(other) == [] and _user_rows(slot) == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_second_tab_cannot_answer_the_same_card_again(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        second = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert second.status == 409
        assert (await second.json())["code"] == "decision_card_answered"
    assert len(turns) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("settled", [False, True])
async def test_the_same_answer_again_is_told_it_is_in_and_goes_out_once(env, settled):  # noqa: F811
    """The first send was taken and its response lost: the page sends it once more."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
        if settled:
            state.flush_slot_now(slot)
            assert await decision_cards.settle_sending(state) is False
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert again.status == 200
        assert await again.json() == {"ok": True, "already": True}
        # The caller is checked first, as for any answer.
        stranger = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-User": "someone-else"}
        )
        assert stranger.status == 403
    assert len(turns) == 1 and len(_decision_rows(slot)) == 1


@pytest.mark.asyncio
async def test_the_same_answer_while_its_first_send_runs_is_not_told_it_is_in(env):  # noqa: F811
    """That send may still be refused, so the page asks again a moment later."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        decision_cards.store_for(state).answering.add((rec["card_id"], rec["open_id"]))
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert again.status == 409
        assert (await again.json())["code"] == "decision_card_answering"
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_card_being_answered_refuses_a_second_answer(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await _locked(
        decision_cards.store_for(state), decision_cards.store_for(state).reserve, rec["card_id"]
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert resp.status == 409
        assert (await resp.json())["code"] == "decision_card_answering"
    assert turns == []


@pytest.mark.asyncio
async def test_an_unknown_answer_and_a_missing_card_are_refused(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        bad = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "zzz"))
        assert bad.status == 400
        gone = await client.post("/api/chat?ws=1", json=_answer(slot, {"card_id": "0" * 32}, "a"))
        assert gone.status == 404
        empty = await client.post(
            "/api/chat?ws=1",
            json={"slot": slot.key, "origin": decision_cards.ANSWER_ORIGIN},
        )
        assert empty.status == 404
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_only_the_owners_dashboard_may_answer(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        stranger = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-User": "someone-else"}
        )
        assert stranger.status == 403
        app_token = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-App": "some-app"}
        )
        assert app_token.status in (403, 404)
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_shared_crew_teammate_answers_like_the_owner(env, monkeypatch):  # noqa: F811
    """A teammate passes every owner gate on main, the card send's included."""
    from kiro_crew.dashboard.handlers import source_providers

    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    monkeypatch.setattr(
        source_providers,
        "is_owner_dashboard_request",
        lambda request: request.get("user") in ("local-app", "relay:teammate"),
    )
    monkeypatch.setattr(
        routes, "is_owner_dashboard_request", source_providers.is_owner_dashboard_request
    )
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards", headers={"X-Test-User": "relay:teammate"})
        assert listed.status == 200
        resp = await client.post(
            "/api/chat?ws=1", json=_answer(slot, rec), headers={"X-Test-User": "relay:teammate"}
        )
        assert resp.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_a_restart_after_the_answer_landed_never_offers_the_card_again(
    env, tmp_path, monkeypatch  # noqa: F811
):
    """The gateway stops before ``after_chat_send`` ran: the row in the thread settles it."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    async def stopped(request, resp):  # the process ended before the send settled
        return None

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "after_chat_send", stopped)
            assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
            await asyncio.sleep(0)
        (row,) = _decision_rows(slot)
        assert row["meta"][decision_cards.CARD_ID_META_KEY] == rec["card_id"]
        assert row["meta"][DECISION_CARD_FACE_META_KEY]["title"] == rec["title"]
        assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
        # The restart: a new store read from the file; the thread saved the row it wrote.
        state.flush_slot_now(slot)
        state._decision_card_store = _store(tmp_path)
        listed = await client.get("/api/decision-cards")
        assert (await listed.json())["cards"] == []
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
        assert await decision_cards.settle_sending(state) is False
        # Its chat still says what it was answered with.
        settled = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert (settled.status, (await settled.json())["code"]) == (409, "decision_card_answered")
    assert len(_decision_rows(slot)) == 1 and len(turns) == 1
    assert _stored_status(tmp_path) == {}


@pytest.mark.asyncio
async def test_a_restart_arms_the_expiry_of_the_open_cards_it_read_back(
    env, tmp_path  # noqa: F811
):
    """No card changes at startup, yet the tabs must still be told when one expires."""
    state, slot, _, _, frames, _ = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    await _open(state, slot)
    await decision_cards.store_for(state).flush()
    state._decision_card_store = _store(tmp_path, clock)
    state._decision_card_expiry_timer = None
    try:
        assert await decision_cards.settle_sending(state) is False
        timer = state._decision_card_expiry_timer
        assert timer is not None
        assert timer.when() - asyncio.get_running_loop().time() > decision_cards.CARD_TTL_SECS - 5
    finally:
        if state._decision_card_expiry_timer is not None:
            state._decision_card_expiry_timer.cancel()
    assert frames == []


@pytest.mark.asyncio
async def test_a_restart_before_the_answer_was_written_keeps_it_sending_until_it_expires(
    env, tmp_path  # noqa: F811
):
    """The gateway stops between the durable ``sending`` and the chat admission: no
    row says the answer landed and nothing says it was refused, so the card is not
    offered again, and it leaves at its expiry like any card."""
    state, slot, _, turns, _, app = env
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    state._decision_card_store = _store(tmp_path, clock)
    async with TestClient(TestServer(app)) as client:
        listed = await client.get("/api/decision-cards")
        assert (await listed.json())["cards"] == []
        assert await decision_cards.settle_sending(state) is True
        refused = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
        assert refused.status == 409
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_SENDING}
    clock.advance(decision_cards.CARD_TTL_SECS)
    assert await decision_cards.settle_sending(state) is False
    assert _stored_status(tmp_path) == {} and turns == []


@pytest.mark.asyncio
async def test_after_a_restart_the_bot_sees_a_card_left_sending_and_can_withdraw_it(
    env, tmp_path, bot_session  # noqa: F811
):
    """Not reopened: a Shared Crew restart note can still write the answer row later
    (``host_hooks._deliver``). The Bot lists it as ``sending`` and takes it back."""
    state, slot, _, turns, _, app = env
    app.middlewares.append(bot_session)
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    state._decision_card_store = _store(tmp_path, clock)
    async with TestClient(TestServer(app)) as client:
        assert await decision_cards.settle_sending(state) is True
        listed = await client.post("/api/agent-decision/list", headers=_bot())
        (card,) = (await listed.json())["cards"]
        assert card["card_id"] == rec["card_id"]
        assert card["status"] == decision_cards.STATUS_SENDING
        gone = await client.post(f"/api/agent-decision/{rec['card_id']}/withdraw", headers=_bot())
        assert (await gone.json())["withdrawn"] is True
        again = await client.post("/api/agent-decision/list", headers=_bot())
        assert (await again.json())["cards"] == []
    assert _stored_status(tmp_path) == {} and turns == []


@pytest.mark.asyncio
async def test_an_answer_that_cannot_be_saved_as_taken_is_refused(
    env, tmp_path, monkeypatch  # noqa: F811
):
    state, slot, _, turns, frames, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()

    def boom(*_a):
        raise OSError("disk full")

    async with TestClient(TestServer(app)) as client:
        with monkeypatch.context() as mp:
            mp.setattr(decision_cards, "_write_locked", boom)
            resp = await client.post("/api/chat?ws=1", json=_answer(slot, rec))
            assert resp.status == 503
            assert (await resp.json())["code"] == "checkpoint_failed"
    assert turns == [] and _user_rows(slot) == []
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    # A tab that listed the cards while it was reserved learns it is open again.
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_a_caller_cannot_name_a_decision_card_through_meta(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    assert decision_cards.CARD_ID_META_KEY in chat_handlers.RESERVED_ROW_META_KEYS
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={
                "slot": slot.key,
                "message": "B, thanks",
                "meta": {decision_cards.CARD_ID_META_KEY: rec["card_id"]},
            },
        )
        assert resp.status == 200
        await asyncio.sleep(0)
    (row,) = _user_rows(slot)
    assert decision_cards.CARD_ID_META_KEY not in (row.get("meta") or {})


@pytest.mark.asyncio
async def test_a_caller_cannot_draw_an_answered_card_through_meta(env):  # noqa: F811
    _, slot, _, _, _, app = env
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={
                "slot": slot.key,
                "message": "hello",
                "meta": {DECISION_CARD_FACE_META_KEY: {"title": "Pay?", "chosen": "a"}},
            },
        )
        assert resp.status == 200
        await asyncio.sleep(0)
    (row,) = _user_rows(slot)
    assert DECISION_CARD_FACE_META_KEY not in (row.get("meta") or {})


def test_an_answered_face_keeps_what_was_shown_and_not_what_is_sent():
    rec = {
        "title": "Ship it?",
        "subtitle": "",
        "owner_name": "Release-Bot",
        "answers": [
            {"id": "a", "label": "Ship", "send": "secret words", "recommended": True},
            {"id": "b", "label": "Wait", "send": "other words"},
        ],
        "later_send": "ask me later",
        "body_html": "<p>Green.</p>",
        "session_key": "k",
    }
    assert decision_cards.answered_face(rec, "b") == {
        "title": "Ship it?",
        "owner_name": "Release-Bot",
        "answers": [
            {"id": "a", "label": "Ship", "recommended": True},
            {"id": "b", "label": "Wait"},
        ],
        "chosen": "b",
        "body_html": "<p>Green.</p>",
    }


@pytest.mark.asyncio
async def test_a_refused_answer_leaves_the_card_open_on_disk(
    env, tmp_path, monkeypatch  # noqa: F811
):
    from kiro_crew.shared_crew import admission_entry

    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    task = asyncio.get_running_loop().create_future()
    slot.task = task

    async def closed(*_args, **_kwargs):
        return web.json_response({"code": "slot_closed"}, status=409)

    monkeypatch.setattr(admission_entry, "refuse_if_slot_closed", closed)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 409
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}
    task.cancel()


@pytest.mark.asyncio
async def test_a_send_refused_after_the_reserve_writes_the_card_open_again(
    env, tmp_path  # noqa: F811
):
    state, slot, _, _, _, _ = env
    rec = await _open(state, slot)
    store = decision_cards.store_for(state)
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush(strict=True)
    request = {
        decision_cards.ANSWER_REQUEST_KEY: rec["card_id"],
        decision_cards.ANSWER_OPEN_KEY: store.get(rec["card_id"])["open_id"],
    }
    request_obj = type(
        "R", (), {"get": lambda self, k, d=None: request.get(k, d), "app": {"state": state}}
    )()
    await decision_cards.after_chat_send(request_obj, web.json_response({"code": "x"}, status=409))
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
async def test_the_persons_own_message_in_the_thread_leaves_its_cards_open(
    env, tmp_path  # noqa: F811
):
    """Only the Bot, which reads the message, withdraws a card the message settles."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "B, thanks"})
        assert resp.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [rec["card_id"]]
    assert _stored_status(tmp_path) == {rec["card_id"]: decision_cards.STATUS_OPEN}


@pytest.mark.asyncio
async def test_a_tampered_store_never_breaks_a_persons_own_message(env, tmp_path):  # noqa: F811
    """Malformed records are dropped one by one on load; the send still goes through."""
    state, slot, _, turns, _, app = env
    await _open(state, slot)
    await decision_cards.store_for(state).flush()
    _tamper_with_malformed_records(tmp_path)
    state._decision_card_store = _store(tmp_path)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat?ws=1", json={"slot": slot.key, "message": "B, thanks"})
        assert resp.status == 200
        await asyncio.sleep(0)
    assert len(turns) == 1
    # The one card that loads is still open: the person's message answers no card.
    await decision_cards.ready(state)
    assert len(decision_cards.open_cards(state)) == 1


@pytest.mark.asyncio
async def test_a_dashboard_cards_own_send_is_unchanged_and_still_needs_its_switch(
    env,  # noqa: F811
):
    """The decision path skips the per-Bot switch; the Dashboard card path does not."""
    state, slot, _, turns, _, app = env
    await _open(state, slot)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat?ws=1",
            json={"slot": slot.key, "message": "hi", "origin": card_send.CARD_ORIGIN},
        )
        assert resp.status == 403
        assert (await resp.json())["code"] == "card_send_off"
    assert turns == []
    assert len(decision_cards.open_cards(state)) == 1
