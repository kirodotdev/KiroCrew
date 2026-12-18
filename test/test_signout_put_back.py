"""A turn that hits a signed-out CLI puts the person's input back on the queue."""

from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_resume_all
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import queue_edit_hold as qeh
from kiro_crew.dashboard import responsive_chat as rc
from kiro_crew.dashboard.chat_handlers import api_chat_slot_continue
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY, RUN_NOW_CHOSEN_KEY

start, run_chat = cr._start_next_queued_turn, cr._run_chat
_CHANNEL = {"_directive_channel_origin": True, "_directive_source_channels": ("C1",)}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


@pytest.fixture
def slot(state):
    return state.get_or_create_slot("s1")


def _signed_out(state, monkeypatch, *, consumed: bool = False) -> None:
    from kiro_crew.acp.client import AcpAuthRequired
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    state.broadcast_ws = state.push_slots_update = MagicMock()
    state.context_builder = state.consolidator = state._hook_store = state._yolo = None
    acp = MagicMock(context_usage_pct=MagicMock(return_value=10.0), shutdown=AsyncMock())

    async def _needs_login(_msg):
        if consumed:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial answer")
        raise AcpAuthRequired("kiro-cli is not logged in.")

    acp.stream = acp.stream_command = _needs_login
    state.sessions.get_or_create = AsyncMock(return_value=(acp, True, False))
    state.sessions.reset = AsyncMock()
    monkeypatch.setattr(cr, "_start_next_queued_turn", AsyncMock(return_value=False))


async def _run_from_queue(state, slot, msg, row, *queued):
    await cr._run_chat(
        state, slot, msg, _directive_user_origin=True, _current_message=row, _queued_entries=queued
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["first", "/prompts get checklist"])
async def test_a_drained_person_entry_goes_back_as_the_same_entry(state, slot, monkeypatch, text):
    entry = {"id": "q1", "content": text, "kind": "", "_directive_user_origin": True}
    slot.queue_append("waiting behind it")
    row = slot.append("user", text, "msg msg-u")
    _signed_out(state, monkeypatch)
    _expands_prompts(monkeypatch)
    await _run_from_queue(state, slot, text, row, entry)
    assert slot._queue[0] is entry and entry["_responsive_row"] is row
    assert entry["meta"]["promptOnChannel"] is True
    assert [item["content"] for item in slot._queue] == [text, "waiting behind it"]
    assert slot._last_turn_auth_required is True


@pytest.mark.asyncio
async def test_a_merged_run_goes_back_as_its_own_entries_under_one_row(state, slot, monkeypatch):
    from kiro_crew.dashboard.slot_queue_repository import SOURCE_CHANNELS_KEY

    origin = {"_directive_user_origin": True, "_directive_channel_origin": True}
    first, second = (
        {"id": t, "content": t, "kind": "", **origin, SOURCE_CHANNELS_KEY: ("C1",)}
        for t in ("first", "second")
    )
    joined = "[2 queued messages merged]\n\nfirst\n\nsecond"
    row = slot.append("user", joined, "msg msg-u")
    _signed_out(state, monkeypatch)
    await _run_from_queue(state, slot, joined, row, first, second)
    assert slot._queue == [first, second]
    assert first["_directive_channel_origin"] is True and first[SOURCE_CHANNELS_KEY] == ("C1",)
    assert first["_responsive_row"] is row and second["_responsive_row"] is row
    assert first["_signout_put_back"] == second["_signout_put_back"]
    assert rc.reusable_row(slot, [first, second], joined) is row
    assert rc.reusable_row(slot, [first], "first") is None


def test_a_put_back_entry_reuses_its_row_when_the_drain_redacted_it(state, slot):
    row = slot.append("user", "token [REDACTED]", "msg msg-u")
    entry = {"id": "q1", "content": "token sk-raw", "kind": "", "_signout_put_back": "g1"}
    rc.remember_row(slot, entry, row)
    assert rc.reusable_row(slot, [entry], "token [REDACTED]") is row


@pytest.mark.asyncio
async def test_tagged_drained_entries_are_left_to_the_kind_restore(state, slot, monkeypatch):
    cron = {"id": "q1", "content": "[Cron notification] digest", "kind": "cron_notification"}
    _signed_out(state, monkeypatch)
    await cr._run_chat(state, slot, cron["content"], _queued_entries=(cron,))
    assert all(entry is not cron for entry in slot._queue)


def test_restore_skips_an_entry_already_queued(state, slot):
    qid = slot.queue_append("already there")
    again = {"id": qid, "content": "already there", "kind": ""}
    fresh = {"id": "new", "content": "back", "kind": ""}
    assert slot.queue_restore([again, fresh]) == 1
    assert [e["content"] for e in slot._queue] == ["back", "already there"]


def _user_rows(slot) -> list[str]:
    return [row["content"] for row in slot.messages if row.get("role") == "user"]


async def _drain_capturing(state, slot, monkeypatch, start) -> list[tuple[str, dict]]:
    slot._last_turn_auth_required = False
    ran: list[tuple[str, dict]] = []
    run = AsyncMock(side_effect=lambda _st, _sl, msg, **kwargs: ran.append((msg, kwargs)))
    monkeypatch.setattr(cr, "_run_chat", run)
    real_config = cr.KiroCrewConfig
    cfg = MagicMock(**{"load.return_value.dashboard.merge_queued_messages": True})
    monkeypatch.setattr(cr, "KiroCrewConfig", cfg)
    try:
        await start(state, slot)
    finally:
        monkeypatch.setattr(cr, "KiroCrewConfig", real_config)
    if slot.task is not None:
        await slot.task
    return ran


async def _fail_then_redrain(state, slot, monkeypatch, pick) -> tuple[list[str], list[str]]:
    ((msg, kwargs),) = await _drain_capturing(state, slot, monkeypatch, pick)
    after_first = _user_rows(slot)
    monkeypatch.setattr(cr, "_run_chat", run_chat)
    _signed_out(state, monkeypatch)
    await run_chat(state, slot, msg, **kwargs)
    assert slot._queue, "nothing was put back"
    ran = await _drain_capturing(state, slot, monkeypatch, start)
    assert [m for m, _ in ran] == [msg], "the second drain did not run what failed"
    return after_first, _user_rows(slot)


def _expands_prompts(monkeypatch) -> None:
    expand = AsyncMock(return_value=("The expanded checklist prompt.", "ok"))
    monkeypatch.setattr(cr, "_expand_prompt_mention_off_loop", expand)


@pytest.mark.asyncio
@pytest.mark.parametrize("texts", [["only one"], ["one", "two"], ["/prompts get checklist"], []])
async def test_a_put_back_queued_send_writes_no_second_row(state, slot, monkeypatch, texts):
    for text in texts or ["a restored card sent with Run now"]:
        slot.queue_append(text, directive_user_origin=True)
        slot._queue[-1][RESTORED_QUEUE_KEY] = not texts
    _expands_prompts(monkeypatch)
    pick = {} if texts else {"required_queue_id": slot._queue[0]["id"]}
    first, second = await _fail_then_redrain(state, slot, monkeypatch, lambda *a: start(*a, **pick))
    assert len(first) == 1 and all(text in first[0] for text in texts)
    assert second == first


def test_a_put_back_group_drains_whole_with_merging_off(slot):
    from kiro_crew.dashboard.chat_utils_injected_rows import _dequeue_next_message

    for text in ("one", "two", "later"):
        slot.queue_append(text, directive_user_origin=True)
    slot._queue[0]["_signout_put_back"] = slot._queue[1]["_signout_put_back"] = "g1"
    msg, items = _dequeue_next_message(slot, merge_enabled=False)
    assert [i["content"] for i in items] == ["one", "two"] and "later" not in msg


@pytest.mark.asyncio
@pytest.mark.parametrize("marked", [False, True])
async def test_run_now_on_one_card_of_a_put_back_group_runs_only_that_card(
    state, slot, monkeypatch, marked
):
    for text in ("one", "two"):
        slot.queue_append(text, directive_user_origin=not marked)
        slot._queue[-1]["_signout_put_back"] = "g1"
    slot._queue[1][RUN_NOW_CHOSEN_KEY] = marked
    pick = {} if marked else {"required_queue_id": slot._queue[1]["id"]}
    ran = await _drain_capturing(state, slot, monkeypatch, lambda st, sl: start(st, sl, **pick))
    assert [m for m, _ in ran] == ["two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("person, edit, ran_now", [(1, 0, ["held"]), (0, 0, ["new"]), (1, 1, [])])
async def test_only_a_persons_held_send_passes_a_running_child(
    state, slot, monkeypatch, person, edit, ran_now
):
    slot.queue_append("held", directive_user_origin=bool(person))
    slot._queue[0].update({"_signout_put_back": "g1", "_signout_retained": True})
    slot._queue[0][RESTORED_QUEUE_KEY] = not person
    slot._queue[0][qeh.EDIT_HOLD_KEY] = edit and {"tab": qeh._clock() + 60.0}
    slot.queue_append("new", directive_user_origin=True)
    slot._queue[1][rc.RESPONSIVE_KEY] = True
    slot._subagent_deliveries_inflight = 1
    ran = await _drain_capturing(state, slot, monkeypatch, lambda *a: start(*a, signout_drain=edit))
    assert [m for m, _ in ran] == ran_now


@pytest.mark.asyncio
async def test_held_prompts_stay_ahead_of_the_release_send(state, slot, monkeypatch):
    for group, text in (("g1", "A"), ("g2", "B")):
        slot.queue_append(text, directive_user_origin=True)
        slot._queue[-1].update({"_signout_put_back": group, "_signout_retained": True})
    slot.queue_append("C", meta={"composer_send": True}, directive_user_origin=True)
    slot._subagent_deliveries_inflight = 1
    ran = await _drain_capturing(state, slot, monkeypatch, lambda *a: start(*a, signout_drain=True))
    for _ in range(2):
        ran += await _drain_capturing(state, slot, monkeypatch, start)
    assert [m for m, _ in ran] == ["A", "B", "C"]


@pytest.mark.asyncio
async def test_a_put_back_entry_does_not_merge_with_a_later_send(state, slot, monkeypatch):
    slot.queue_insert(0, "earlier", directive_user_origin=True)
    slot._queue[0]["_signout_put_back"] = True
    slot.queue_append("later", directive_user_origin=True)
    ran = await _drain_capturing(state, slot, monkeypatch, cr._start_next_queued_turn)
    assert [m for m, _ in ran] == ["earlier"]
    assert [entry["content"] for entry in slot._queue] == ["later"]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["from the composer", "/prompts get checklist", "launch"])
async def test_a_put_back_composer_send_goes_back_as_typed_with_no_second_row(
    state, slot, monkeypatch, text
):
    slot.append("user", text, "msg msg-u")
    _signed_out(state, monkeypatch)
    _expands_prompts(monkeypatch)
    await run_chat(state, slot, text, _directive_user_origin=True, _text_injected=text == "launch")
    ran = await _drain_capturing(state, slot, monkeypatch, start)
    assert [m for m, _ in ran] == [text]
    got = [(kw.get("_prompt_on_channel"), kw.get("_text_injected", False)) for _, kw in ran]
    assert got == [(True, text == "launch")]
    assert _user_rows(slot) == [text]


@pytest.mark.asyncio
async def test_a_restart_keeps_a_put_back_under_its_one_row_until_a_person_sends_it(
    state, slot, monkeypatch
):
    """The restore keeps the group and the row link and drops the sign-in hold, so
    the entry waits as a restored card and its send writes no second row."""
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        _save_slot_to_history,
    )

    slot.queue_append("hello", directive_user_origin=True)
    ((msg, kwargs),) = await _drain_capturing(state, slot, monkeypatch, start)
    monkeypatch.setattr(cr, "_run_chat", run_chat)
    _signed_out(state, monkeypatch)
    await run_chat(state, slot, msg, **kwargs)
    assert slot._queue and slot._last_turn_auth_required
    _save_slot_to_history(state, slot, closed=False)
    del state._slots["s1"]
    restored = _rehydrate_slot_from_history(state, "s1")
    (entry,) = restored._queue
    assert entry.get("_signout_put_back") and rc.row_already_written(restored, entry)
    assert not restored._last_turn_auth_required and not entry.get("_signout_retained")
    assert await _drain_capturing(state, restored, monkeypatch, start) == []
    send = partial(start, required_queue_id=entry["id"])
    ran = await _drain_capturing(state, restored, monkeypatch, send)
    assert [m for m, _ in ran] == ["hello"] and _user_rows(restored) == ["hello"]


def test_a_merged_put_back_group_restores_as_plain_cards(state, slot):
    """A restored card is sent on its own, so a group sharing one row keeps no link to it."""
    from kiro_crew.dashboard import slot_queue_repository as sqr

    row = slot.append("user", "[2 queued messages merged]\n\nfirst\n\nsecond", "msg msg-u")
    first, second = ({"id": t, "content": t, "kind": "", "_signout_put_back": "g1"} for t in "ab")
    for entry in (first, second):
        rc.remember_row(slot, entry, row)
        entry[rc.SHARED_ROW_KEY] = 2
    restored = sqr.sanitize_restored_queue(sqr.durable_queue_entries([first, second]))
    assert [e["content"] for e in restored] == ["a", "b"]
    assert not any("put_back" in e or "_signout_put_back" in e for e in restored)


def test_each_member_of_a_merged_put_back_counts_as_already_written(state, slot):
    row = slot.append("user", "[2 queued messages merged]\n\nfirst\n\nsecond", "msg msg-u")
    first, second = ({"id": t, "content": t, "kind": "", "_signout_put_back": "g1"} for t in "ab")
    for entry in (first, second):
        rc.remember_row(slot, entry, row)
        entry[rc.SHARED_ROW_KEY] = 2
    slot._queue[:] = [first, second]
    assert rc.row_already_written(slot, first) and rc.row_already_written(slot, second)


@pytest.mark.asyncio
@pytest.mark.parametrize("row_cut", [False, True])
async def test_a_thread_put_back_replays_redacted(state, slot, monkeypatch, tmp_path, row_cut):
    from kiro_crew.dashboard.slot_queue_repository import source_channels_of
    from kiro_crew.security import redact_credentials, redaction_switch
    from kiro_crew.testing.synthetic_credentials import github_classic

    monkeypatch.setattr(redaction_switch, "_path", lambda: tmp_path / "redaction.json")
    monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)
    raw = "token " + github_classic()
    shown, _ = redact_credentials(raw)
    assert shown != raw
    row = slot.append("user", shown, "msg msg-u")
    _signed_out(state, monkeypatch)
    await run_chat(state, slot, raw, _directive_user_origin=True, _current_message=row, **_CHANNEL)
    (entry,) = slot._queue
    assert entry["content"] == raw and source_channels_of(entry) == ("C1",)
    if row_cut:
        slot.messages.clear()
    ran = await _drain_capturing(state, slot, monkeypatch, start)
    assert [m for m, _ in ran] == [shown] and _user_rows(slot) == [shown]


@pytest.mark.asyncio
async def test_a_composer_send_goes_back_charged_to_its_author(state, slot, monkeypatch):
    from kiro_crew.shared_crew import turn_gate
    from kiro_crew.shared_crew.attribution import author_meta
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
    from kiro_crew.shared_crew.identity import (
        ActorContext,
        Provenance,
        Transport,
        tailnet_principal,
    )

    alice = tailnet_principal("alice@example.com", "laptop.tail.ts.net", Provenance.TAILSCALE_SERVE)
    author = author_meta(ActorContext(principal=alice, request_id="r", transport=Transport.HTTP))
    slot.append("user", "from alice", "msg msg-u", meta={MESSAGE_AUTHOR_META_KEY: author})
    _signed_out(state, monkeypatch)
    await cr._run_chat(state, slot, "from alice", _directive_user_origin=True)
    assert turn_gate.queued_initiator(slot._queue) == alice.id


@pytest.mark.asyncio
async def test_drained_entries_go_back_without_their_ended_admission_work(state, slot, monkeypatch):
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY, queued_work_ids

    first = {"id": "q1", "content": "one", "kind": "", "meta": {QUEUED_WORK_META_KEY: "w1"}}
    second = {"id": "q2", "content": "two", "kind": "", "meta": {QUEUED_WORK_META_KEY: "w2"}}
    joined = "[2 queued messages merged]\n\none\n\ntwo"
    row = slot.append("user", joined, "msg msg-u")
    _signed_out(state, monkeypatch)
    await _run_from_queue(state, slot, joined, row, first, second)
    assert [entry["id"] for entry in slot._queue] == ["q1", "q2"]
    assert queued_work_ids(slot._queue) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row_text, kwargs",
    [("same", {"_turn_actor": "app"}), ("same", {"_message_is_typed": False}), ("another row", {})]
    + [("same", {"consumed": True})],
    ids=["app_send", "composed_prompt", "no_row_of_its_own", "model_reported_it_used"],
)
async def test_input_that_must_not_run_again_is_not_put_back(
    state, slot, monkeypatch, row_text, kwargs
):
    slot.append("user", row_text, "msg msg-u")
    _signed_out(state, monkeypatch, consumed=kwargs.pop("consumed", False))
    await cr._run_chat(state, slot, "same", _directive_user_origin=True, **kwargs)
    assert slot._queue == []


@pytest.mark.asyncio
async def test_a_queued_sends_row_stays_out_of_an_earlier_turns_replay(state, slot):
    """Its own turn delivers it, so replaying it first would hand the model it twice."""
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    for text in ("earlier q", "held A", "queued B", "plain C"):
        slot.append("user", text)
    slot.drain()
    _save_slot_to_history(state, slot)
    held, queued, plain = slot.messages[-3:]
    for qid, row, extra in (("b", queued, {"_signout_put_back": "g1"}), ("c", plain, {})):
        slot._queue.append({"id": qid, "content": row["content"], **extra})
        rc.remember_row(slot, slot._queue[-1], row)
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    kw = {"_context_is_new": True, "_provider_has_history": False, "_current_replay_message": held}
    replay = partial(cr._session_replay_history, state, state, slot, None, _history_key_for("s1"))
    text = await replay(**kw)
    assert "earlier q" in text and "plain C" in text and "queued B" not in text
    slot._queue.clear()
    assert "queued B" in await replay(**kw)


@pytest.mark.asyncio
async def test_a_put_back_retry_tells_its_prompt_hooks_it_is_a_replay(state, slot, monkeypatch):
    from kiro_crew.dashboard.chat_turn import turn_dispatch_gates as gates

    got: list = []
    fire = AsyncMock(side_effect=lambda _t, e, *_, replay=0, **__: got.append((e, replay)) or [])
    monkeypatch.setitem(gates._turn_dispatch_gates.__globals__, "_fire", fire)
    entry = {"id": "q1", "content": "first", "kind": "", "_directive_user_origin": True}
    row, _ = slot.append("user", "first", "msg msg-u"), _signed_out(state, monkeypatch)
    for _ in range(2):
        await _run_from_queue(state, slot, "first", row, *(slot._queue or [entry]))
    assert [r for e, r in got if e == gates.HOOK_EVENT_USER_PROMPT_SUBMIT] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("every_session", [False, True], ids=["resume", "resume_all"])
async def test_resume_sends_a_composer_send_that_hit_a_signed_out_cli(
    state, slot, monkeypatch, every_session
):
    slot.append("user", "hi", "msg msg-u")
    _signed_out(state, monkeypatch)
    await run_chat(state, slot, "hi", _directive_user_origin=True)
    (q,) = slot._queue
    assert (q["content"], q["_directive_user_origin"], q["kind"]) == ("hi", True, "")
    monkeypatch.setattr(cr, "_run_chat", ran := AsyncMock())
    if every_session:
        assert chat_resume_all.start_resume_all(state, {})[0] == 202
        await asyncio.gather(*state._background_tasks)
    else:
        (app := web.Application())["state"] = state
        app.router.add_post("/api/chat/slots/{slot}/continue", api_chat_slot_continue)
        async with TestClient(TestServer(app)) as client:
            assert (await client.post("/api/chat/slots/s1/continue")).status == 200
    await (slot.task or asyncio.sleep(0))
    assert [c.args[2] for c in ran.await_args_list] == ["hi"] and slot._queue == []
