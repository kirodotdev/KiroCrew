"""What a webhook connection may still do once it ended, and what each refusal leaves behind.

Removing, pausing and expiry of a connection, and the switch for all of them, drop the
messages it still has queued. An app's connection takes neither Trust nor YOLO and ends
with the app's grant. Every refused call leaves an audit row and a recent call. The routes,
the chat, its queue and its turns are real (``webhook_connection_helpers``).
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from webhook_connection_helpers import (
    CHAT,
    SESSION,
    add_bot,
    desk_fixture,
    injected,
    retry_at_once,
    stored,
    wired_fixture,
)

from kiro_crew import webhooks
from kiro_crew.apps import webhook_connections_sdk
from kiro_crew.dashboard import create_rate_limit, gateway_notice, webhook_queue
from kiro_crew.dashboard.chat_runner import _start_next_queued_turn, chat_done_payload
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.dashboard.handlers import members_thread
from kiro_crew.dashboard.session_control import containment_meta
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY, RESTORED_SEND_CHOSEN_KEY
from kiro_crew.shared_crew import admission_entry, admission_gate
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

__all__ = ["desk_fixture", "wired_fixture"]

pytestmark = pytest.mark.asyncio

APP = "wired-app"
BOT = "app-bot"


@pytest.fixture(name="grant")
def grant_fixture(monkeypatch) -> dict[str, str]:
    """The app's grant and its Bot as the seam reads them; a code takes one away."""
    state = {"refusal": "", "bot": ""}
    monkeypatch.setattr(webhook_connections_sdk, "grant_refusal", lambda _app: state["refusal"])
    monkeypatch.setattr(webhook_connections_sdk, "bot_refusal", lambda _app, _bot: state["bot"])
    return state


@pytest.fixture(name="audit")
def audit_fixture(monkeypatch, wired) -> list[dict[str, Any]]:  # noqa: ARG001
    rows: list[dict[str, Any]] = []
    sink = MagicMock()
    sink.log_api_access.side_effect = lambda **row: rows.append(row)
    monkeypatch.setattr(H, "_sel", lambda: sink)
    return rows


def _connection(
    created_by: str = "", target: str = CHAT, *, kind: str = "chat", **fields: Any
) -> tuple[str, str]:
    """A connection made straight in the store: ``(token, id)``."""
    raw, _signing, entry = webhooks.token_store().create(
        "CI",
        require_signature=False,
        target={"kind": kind, "id": target, "label": ""},
        created_by=created_by,
        **fields,
    )
    return raw, entry["id"]


async def _busy(desk) -> tuple[Any, str, str]:
    """A chat running a turn, with one message of each of two connections queued behind it."""
    slot = desk.open_chat()
    ending, ending_id = _connection()
    staying, _ = _connection()
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    assert (await desk.send(ending, "leaked text"))[1]["status"] == "queued"
    assert (await desk.send(staying, "kept text"))[1]["status"] == "queued"
    return slot, ending, ending_id


def _queued_text(slot) -> str:
    return "".join(
        [str(entry["content"]) for entry in slot._queue]
        + [str(row["content"]) for row in slot.messages if row["role"] == "queued"]
    )


async def _finish(desk, slot) -> str:
    """Let the held turn and the queue end; what the agent was sent."""
    desk.agent.release.set()
    await desk.quiet(slot)
    return "\n".join(desk.agent.prompts)


# ── What is still queued ──


@pytest.mark.parametrize("change", ["remove", "pause"])
async def test_ending_a_connection_drops_its_queued_messages_at_once(desk, change):
    slot, _, ending_id = await _busy(desk)
    url = f"/api/webhooks/tokens/{ending_id}"
    if change == "remove":
        resp = await desk.client.delete(url)
    else:
        resp = await desk.client.patch(url, json={"enabled": False})
    assert resp.status == 200

    assert "leaked text" not in _queued_text(slot)
    # ``queue_pop`` would draw the dropped card as an empty message of the owner's.
    names = [call.args[0] for call in desk.state.broadcast_ws.call_args_list]
    assert ("queue_cancel" in names, "queue_pop" in names) == (True, False)
    assert _queued_text(slot).count("kept text") == 2
    ran = await _finish(desk, slot)
    assert "kept text" in ran
    assert "leaked text" not in ran


@pytest.mark.parametrize("overlap", [0, 60])
@pytest.mark.parametrize("maker", ["", SESSION, f"app:{APP}"])
async def test_stopping_the_old_token_now_drops_what_it_has_queued(desk, grant, maker, overlap):
    slot = desk.open_chat()
    slot._app = APP if maker == f"app:{APP}" else ""
    raw, token_id = _connection(maker)
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "leaked text")
    if maker == SESSION:
        body = {"id": token_id, "overlap_seconds": overlap}
        answer = (await desk.as_session("POST", "/api/webhook-connections/rotate", body))[1]
        assert answer["ok"] is True
    elif maker:
        sdk = webhook_connections_sdk.AppWebhookConnectionsSDK(APP, http_app={"state": desk.state})
        await sdk.rotate(token_id, overlap_seconds=overlap)
    else:
        url = f"/api/webhooks/tokens/{token_id}/rotate"
        assert (await desk.client.post(url, json={"overlap_seconds": overlap})).status == 200
    assert ("leaked text" in _queued_text(slot)) is bool(overlap)
    await _finish(desk, slot)


@pytest.mark.parametrize("overlap", [0, 60])
async def test_a_rotation_by_another_gateway_stops_what_the_old_token_queued(desk, overlap):
    """The other gateway shares the store and cannot reach this one's queues."""
    slot = desk.open_chat()
    raw, token_id = _connection()
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "old token text")
    new_raw, _, _ = webhooks.token_store().rotate(token_id, overlap_seconds=overlap)
    assert (await desk.send(new_raw, "new token text"))[1]["status"] == "queued"

    ran = await _finish(desk, slot)
    assert "new token text" in ran
    assert ("old token text" in ran) is bool(overlap)


@pytest.mark.parametrize("cut", ["pause", "switch"])
async def test_access_cut_and_given_back_by_another_gateway_revives_nothing(desk, cut):
    slot = desk.open_chat()
    raw, token_id = _connection()
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "before the cut")
    store = webhooks.token_store()
    for on in (False, True):
        store.update(token_id, enabled=on) if cut == "pause" else store.set_switch(on)
    assert (await desk.send(raw, "after it"))[1]["status"] == "queued"

    ran = await _finish(desk, slot)
    assert "after it" in ran
    assert "before the cut" not in ran


async def test_a_token_stopped_while_its_call_is_checked_starts_nothing(desk, monkeypatch):
    slot = desk.open_chat()
    raw, token_id = _connection()
    store_class = webhooks.WebhookTokenStore
    read = store_class.entry_for

    def rotated_first(self, wanted):
        monkeypatch.setattr(store_class, "entry_for", read)
        self.rotate(token_id, overlap_seconds=0)
        return read(self, wanted)

    monkeypatch.setattr(store_class, "entry_for", rotated_first)
    status, body = await desk.send(raw, "leaked text")
    assert (status, body["code"]) == (503, "try_again")
    await desk.quiet(slot)
    assert "leaked text" not in "".join(desk.agent.prompts)
    assert _queued_text(slot) == ""


async def test_access_cut_while_the_drain_reads_parked_work_starts_nothing(desk, monkeypatch):
    slot = desk.open_chat()
    _, token_id = _connection()
    names = {
        webhook_queue.CONNECTION_META_KEY: token_id,
        webhook_queue.CUT_META_KEY: webhooks.cut_mark(0.0, 0.0),
    }
    slot.queue_append("leaked text", kind="webhook_message", meta=names)

    async def cut(_ids):
        webhooks.token_store().update(token_id, enabled=False)

    service = SimpleNamespace(_cancelled_parked=cut)
    monkeypatch.setattr(admission_gate, "installed_service", lambda: service)
    monkeypatch.setattr(admission_entry, "queued_work_ids", lambda _items: ["work-1"])
    assert await _start_next_queued_turn(desk.state, slot) is False
    assert slot._queue == []


@pytest.mark.parametrize("maker", [SESSION, f"app:{APP}"])
async def test_a_session_and_an_app_end_what_theirs_still_has_queued(desk, grant, maker):
    slot = desk.open_chat()
    slot._app = APP if maker == f"app:{APP}" else ""
    raw, token_id = _connection(maker)
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "leaked text")
    assert "leaked text" in _queued_text(slot)
    if maker == SESSION:
        path = "/api/webhook-connections/remove"
        assert (await desk.as_session("POST", path, {"id": token_id}))[1] == {"ok": True}
    else:
        sdk = webhook_connections_sdk.AppWebhookConnectionsSDK(APP, http_app={"state": desk.state})
        await sdk.remove(token_id)
    assert _queued_text(slot) == ""
    await _finish(desk, slot)


async def test_the_switch_for_all_drops_every_queued_message_and_no_other_entry(desk):
    slot, _, _ = await _busy(desk)
    slot.queue_append("typed by the owner")
    resp = await desk.client.post("/api/webhooks/switch", json={"enabled": False})
    assert resp.status == 200
    assert [entry["content"] for entry in slot._queue] == ["typed by the owner"]
    assert "typed by the owner" in await _finish(desk, slot)


@pytest.mark.parametrize("cut", ["pause", "rotate", "switch"])
@pytest.mark.parametrize("before", [0, 1])
async def test_a_cut_holds_when_the_clock_steps_back(desk, monkeypatch, cut, before):
    """*before*: cuts made earlier, by the clock that ran ahead."""
    slot = desk.open_chat()
    raw, token_id = _connection()
    store = webhooks.token_store()

    def cut_off() -> None:
        if cut == "rotate":
            store.rotate(token_id, overlap_seconds=0)
            return
        for on in (False, True):
            store.update(token_id, enabled=on) if cut == "pause" else store.set_switch(on)

    for _ in range(before):
        if cut == "rotate":
            raw, _, _ = store.rotate(token_id, overlap_seconds=0)
        else:
            cut_off()
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    assert (await desk.send(raw, "before the cut"))[1]["status"] == "queued"
    earlier = time.time() - 7200
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: earlier))
    cut_off()
    assert "before the cut" not in await _finish(desk, slot)
    assert slot._queue == []


@pytest.mark.parametrize("unread", ["store", "roster"])
async def test_a_message_waits_while_its_connection_cannot_be_read(
    desk, grant, monkeypatch, unread
):
    retry_at_once(monkeypatch)
    if unread == "roster":
        add_bot(BOT)
        raw, _ = _connection(f"app:{APP}", BOT, kind="bot")
        assert (await desk.send(raw, "first"))[0] == 202
        slot = desk.state.get_slot(f"member-{BOT}")
        await desk.quiet(slot)
    else:
        slot = desk.open_chat()
        raw, _ = _connection()
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: "work" in str(desk.agent.prompts[-1:]))
    assert (await desk.send(raw, "held text"))[1]["status"] == "queued"
    slot.queue_append("typed by the owner")
    path = webhooks.token_store().path
    stored_text = path.read_text(encoding="utf-8")
    if unread == "roster":
        grant["bot"] = webhook_connections_sdk.UNAVAILABLE
    else:
        path.write_text("{broken", encoding="utf-8")

    desk.agent.release.set()
    # It delays nothing that came after it, and the chat says once that it waits.
    await async_wait_until(lambda: "typed by the owner" in str(desk.agent.prompts))
    await async_wait_until(lambda: not slot.running)
    assert ["held text" in str(entry["content"]) for entry in slot._queue] == [True]
    # The chat has nothing left to do, so the page says the turn is done.
    done = await chat_done_payload(desk.state, slot)
    assert done["continuing"] is False
    assert "held text" not in str(desk.agent.prompts)
    said = [
        row
        for row in slot.messages
        if (row.get("meta") or {}).get("notice")
        == gateway_notice.GATEWAY_NOTICE_WEBHOOK_MESSAGE_WAITING
    ]
    assert len(said) == 1

    if unread == "roster":
        grant["bot"] = ""
    else:
        path.write_text(stored_text, encoding="utf-8")
    await desk.quiet(slot)
    assert str(desk.agent.prompts).count("held text") == 1
    # What only the drain needs is not on the transcript's row.
    [row] = [row for row in injected(slot) if "held text" in str(row["content"])]
    assert webhook_queue.CUT_META_KEY not in row["meta"]


LINK = "C0LINKED|1700000000.000100"


@pytest.mark.parametrize("at_boot", [True, False])
async def test_a_card_that_falls_away_does_not_let_a_held_message_run(desk, monkeypatch, at_boot):
    """The drain picks the person's restored card, drops it and picks again: what is held
    is not next."""
    slot = desk.open_chat()
    _, token_id = _connection()
    # The message was let in with the link, the card was not.
    slot.linked_session_key = LINK
    meta = {webhook_queue.CONNECTION_META_KEY: token_id, **containment_meta(desk.state, slot)}
    slot.linked_session_key = ""
    held = slot.queue_append("held text", kind="webhook_message", meta=meta)
    card = slot.queue_append("the card")
    slot._queue[1].update({RESTORED_QUEUE_KEY: True, RESTORED_SEND_CHOSEN_KEY: not at_boot})
    for queue_id in (held, card):
        slot.append("queued", "x", "msg msg-queued", meta={"queueId": queue_id})
    webhooks.token_store().path.write_text("{broken", encoding="utf-8")
    hold_unread = webhook_queue.hold_unread

    def then_linked(*args):
        starts = hold_unread(*args)
        assert starts and [entry["id"] for entry in slot._queue] == [card, held]
        slot.linked_session_key = LINK
        return starts

    monkeypatch.setattr(webhook_queue, "hold_unread", then_linked)
    previous = queue_drain._RESTORED_DRAIN_IDS.get()
    queue_drain._RESTORED_DRAIN_IDS.set({slot.key: frozenset({card})} if at_boot else {})
    try:
        assert await _start_next_queued_turn(desk.state, slot) is False
    finally:
        queue_drain._RESTORED_DRAIN_IDS.set(previous)
    assert [entry["id"] for entry in slot._queue] == [held] and desk.agent.prompts == []
    slot._queue.clear()


async def test_a_held_message_shows_in_the_order_it_waits_in(desk):
    slot = desk.open_chat()
    ids = [
        slot.queue_append("x", kind="webhook_message", meta={"webhookConnection": "wht_1"}),
        slot.queue_append("typed"),
    ]
    for queue_id in ids:
        slot.append("queued", "x", "msg msg-queued", meta={"queueId": queue_id})
    webhook_queue.hold_unread(desk.state, slot, {ids[0]: webhook_queue.UNREAD})
    rows = [row["meta"]["queueId"] for row in slot.messages if row["role"] == "queued"]
    assert rows == [entry["id"] for entry in slot._queue] == ids[::-1]
    slot._queue.clear()


async def test_a_message_that_waited_unread_is_dropped_once_its_end_is_read(desk, monkeypatch):
    retry_at_once(monkeypatch)
    slot = desk.open_chat()
    raw, token_id = _connection()
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "leaked text")
    store = webhooks.token_store()
    store.update(token_id, enabled=False)
    paused = store.path.read_text(encoding="utf-8")
    store.path.write_text("{broken", encoding="utf-8")
    desk.agent.release.set()
    await async_wait_until(lambda: slot in webhook_queue._retrying)
    store.path.write_text(paused, encoding="utf-8")
    assert "leaked text" not in await _finish(desk, slot)


@pytest.mark.parametrize("ended_by", ["removed", "paused", "switch", "expired"])
async def test_the_drain_asks_the_store_before_a_queued_message_runs(desk, monkeypatch, ended_by):
    """Changes no route of this process made: an uninstall, another process, the clock."""
    slot = desk.open_chat()
    raw, token_id = _connection(expires_at=time.time() + 3600)
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "leaked text")
    store = webhooks.token_store()
    if ended_by == "removed":
        store.delete(token_id)
    elif ended_by == "paused":
        store.update(token_id, enabled=False)
    elif ended_by == "switch":
        store.set_switch(False)
    else:
        later = SimpleNamespace(time=lambda: 1e11)
        monkeypatch.setattr(webhook_queue, "time", later)

    assert "leaked text" not in await _finish(desk, slot)
    assert _queued_text(slot) == ""
    assert injected(slot) == []


async def test_a_connection_that_ends_after_the_first_sweep_is_caught_by_the_second(desk):
    slot = desk.open_chat()
    queued = slot.queue_append(
        "x", kind="webhook_message", meta={webhook_queue.CONNECTION_META_KEY: "wht_1"}
    )
    webhook_queue.drop_ended(desk.state, slot, {queued: {"expires_at": time.time() + 3600}})
    webhook_queue.drop_ended(desk.state, slot, {})
    assert len(slot._queue) == 1
    webhook_queue.drop_ended(desk.state, slot, {queued: {"expires_at": time.time() - 1}})
    assert slot._queue == []


async def test_the_chat_counts_as_taken_while_the_drain_reads_the_store(desk, monkeypatch):
    slot = desk.open_chat()
    _, token_id = _connection()
    slot.queue_append(
        "x", kind="webhook_message", meta={webhook_queue.CONNECTION_META_KEY: token_id}
    )
    seen: list[bool] = []
    monkeypatch.setattr(
        webhook_queue, "_read", lambda ids, _app: seen.append(slot.running) or dict.fromkeys(ids)
    )
    await webhook_queue.read_connections(slot)
    assert (seen, slot.running) == ([True], False)
    slot._queue.clear()


async def test_a_queue_with_no_webhook_message_reads_no_store(desk, monkeypatch):
    monkeypatch.setattr(webhooks, "token_store", MagicMock(side_effect=AssertionError))
    slot = desk.open_chat()
    slot.queue_append("typed")
    assert await webhook_queue.read_connections(slot) == {}
    slot._queue.clear()


async def test_a_queued_message_shows_its_connection_in_the_chats_queue(desk):
    slot, _, _ = await _busy(desk)
    resp = await desk.client.get(f"/api/chat/slots/{CHAT}")
    body = await resp.json()
    assert [entry["meta"]["webhookLabel"] for entry in body["queue"]] == ["CI", "CI"]
    await _finish(desk, slot)


# ── An app's connection ──


@pytest.mark.parametrize("busy", [False, True])
async def test_an_apps_message_takes_no_trust_and_an_owners_does(desk, grant, busy):
    add_bot(BOT)
    owners, _ = _connection("", BOT, kind="bot")
    apps, _ = _connection(f"app:{APP}", BOT, kind="bot")
    assert (await desk.send(owners, "hello"))[0] == 202
    slot = desk.state.get_slot(f"member-{BOT}")
    await desk.quiet(slot)
    slot._trust = True
    if busy:
        desk.agent.hold = True
        await desk.say(slot, "work")
        await async_wait_until(lambda: "work" in str(desk.agent.prompts[-1]))
    desk.agent.edits = True
    first = f"req-{len(desk.agent.prompts) + 1}"
    second = f"req-{len(desk.agent.prompts) + 2}"
    for token in (owners, apps):
        assert (await desk.send(token, "edit it"))[0] == 202
        desk.agent.release.set()
        if token == owners:
            await desk.quiet(slot)

    await async_wait_until(lambda: slot._approval_futures.get(second) is not None)
    assert [c.args[0] for c in desk.provider.approve_tool.await_args_list] == [first]
    slot._approval_futures[second].set_result("rejected")
    await desk.quiet(slot)
    assert [c.args[0] for c in desk.provider.approve_tool.await_args_list] == [first]


async def test_an_apps_message_never_reaches_a_bot_that_took_its_bots_id(desk, grant):
    """A Bot made from a removed Bot's memory keeps its id, and can be a person's."""
    add_bot(BOT)
    raw, _ = _connection(f"app:{APP}", BOT, kind="bot")
    assert (await desk.send(raw, "first"))[0] == 202
    slot = desk.state.get_slot(f"member-{BOT}")
    await desk.quiet(slot)
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: "work" in str(desk.agent.prompts[-1]))
    assert (await desk.send(raw, "app text"))[1]["status"] == "queued"

    grant["bot"] = "not_owned"

    status, body = await desk.send(raw, "more app text")
    assert (status, body["code"]) == (410, "target_unavailable")
    assert "app text" not in await _finish(desk, slot)


async def test_an_apps_message_never_reaches_a_chat_that_took_its_chats_key(desk, grant):
    slot = desk.open_chat()
    slot._app = APP
    raw, _ = _connection(f"app:{APP}")
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    assert (await desk.send(raw, "app text"))[1]["status"] == "queued"
    slot._app = ""
    status, body = await desk.send(raw, "more app text")
    assert (status, body["code"]) == (410, "target_unavailable")
    assert "app text" not in await _finish(desk, slot)


async def test_an_app_without_its_grant_sends_nothing(desk, grant, audit):
    desk.open_chat()
    raw, token_id = _connection(f"app:{APP}")
    grant["refusal"] = "not_enabled"
    status, body = await desk.send(raw, "x")
    assert (status, body["code"]) == (403, "app_not_allowed")
    assert desk.agent.prompts == []
    assert [(r["outcome"], r["error"]) for r in audit] == [("denied", "app_not_allowed")]
    [run] = webhooks.run_store().list_runs()
    assert (run["outcome"], run["token_id"]) == ("undelivered", token_id)


async def test_a_queued_app_message_ends_with_the_apps_grant(desk, grant):
    slot = desk.open_chat()
    slot._app = APP
    raw, _ = _connection(f"app:{APP}")
    desk.agent.hold = True
    await desk.say(slot, "work")
    await async_wait_until(lambda: desk.agent.prompts)
    await desk.send(raw, "app text")
    grant["refusal"] = "not_enabled"
    assert "app text" not in await _finish(desk, slot)


# ── What a refused call leaves ──


JSON = {"Content-Type": "application/json"}


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"\xff", "invalid_encoding"),
        (b"{", "invalid_json"),
        (b'{"message": "x", "chat": "y"}', "unknown_field"),
        (b'{"message": 7}', "message_not_a_string"),
        (b"{}", "message_required"),
        (b'{"message": "%s"}' % (b"x" * (H._HOOK_MESSAGE_MAX_LEN + 1)), "message_too_long"),
        (b"x" * (H._HOOK_BODY_MAX_BYTES + 1), "body_too_large"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
async def test_a_refused_body_is_in_the_log_and_in_recent_calls(desk, audit, data, code):
    desk.open_chat()
    raw, token_id = _connection()
    _, body = await desk.send(raw, data=data, headers=JSON)
    assert body["code"] == code
    [row] = audit
    assert (row["operation"], row["outcome"], row["error"]) == ("hooks.send", "denied", code)
    assert token_id in row["resources"]
    [run] = webhooks.run_store().list_runs()
    assert (run["outcome"], run["name"], run["token_id"]) == ("undelivered", "CI", token_id)
    assert run["detail"]


async def test_a_body_that_cannot_be_read_is_in_the_log(desk, audit, monkeypatch):
    async def _broken(_request):
        raise ConnectionResetError

    monkeypatch.setattr(H, "_read_hook_body", _broken)
    desk.open_chat()
    raw, _ = _connection()
    assert (await desk.send(raw, "x"))[1]["code"] == "body_unreadable"
    assert [row["error"] for row in audit] == ["body_unreadable"]
    assert len(webhooks.run_store().list_runs()) == 1


async def test_json_nested_too_deep_is_invalid_json_on_the_agent_route_too(desk):
    runs_agents, _, _ = webhooks.token_store().create("old", require_signature=False)
    resp = await desk.client.post(
        "/api/hooks/agent",
        data="[" * 200_000,
        headers={"Authorization": f"Bearer {runs_agents}"},
    )
    assert (resp.status, (await resp.json())["code"]) == (400, "invalid_json")


async def test_a_token_on_the_wrong_route_is_in_the_log(desk, audit):
    desk.open_chat()
    bound, _ = _connection()
    runs_agents, _, _ = webhooks.token_store().create("old", require_signature=False)
    assert (await desk.send(runs_agents, "x"))[1]["code"] == "token_has_no_target"
    resp = await desk.client.post(
        "/api/hooks/agent", json={"message": "x"}, headers={"Authorization": f"Bearer {bound}"}
    )
    assert (await resp.json())["code"] == "token_has_a_target"
    assert [(row["operation"], row["error"]) for row in audit] == [
        ("hooks.send", "token_has_no_target"),
        ("hooks.agent", "token_has_a_target"),
    ]
    [run] = webhooks.run_store().list_runs()
    assert (run["outcome"], run["name"]) == ("undelivered", "CI")


async def test_a_loop_past_the_limit_leaves_one_row(desk, audit, monkeypatch):
    monkeypatch.setitem(create_rate_limit._BUDGETS, create_rate_limit.WEBHOOK_SEND, 0)
    desk.open_chat()
    raw, _ = _connection()
    other, _ = _connection()
    for _ in range(5):
        assert (await desk.send(raw, "x"))[1]["code"] == "rate_limited"
    await desk.send(other, "x")
    assert [row["error"] for row in audit] == ["rate_limited"] * 2
    assert [run["outcome"] for run in webhooks.run_store().list_runs()] == ["undelivered"] * 2


# ── The owner's page ──


async def test_an_expired_connection_is_neither_rotated_nor_resumed(desk, monkeypatch):
    desk.open_chat()
    _, token_id = _connection(expires_at=time.time() + 60)
    later = time.time() + 61
    monkeypatch.setattr(webhooks, "time", SimpleNamespace(time=lambda: later))
    before = stored(token_id)
    url = f"/api/webhooks/tokens/{token_id}"
    for resp in (
        await desk.client.post(f"{url}/rotate"),
        await desk.client.patch(url, json={"enabled": True}),
    ):
        assert (resp.status, (await resp.json())["code"]) == (409, "expired")
    assert stored(token_id) == before


async def test_the_first_messages_at_once_to_a_new_bot_are_all_taken(desk, monkeypatch):
    """The first open writes the thread's record before its binding: a message that looks
    in between waits for that open, and is not told that the Bot is gone."""
    add_bot("code-reviewer")
    made = await desk.connect("bot", "code-reviewer")
    recorded, looked = asyncio.Event(), asyncio.Event()
    real_bind = members_thread._bind_thread
    real_read = members_thread.members_mod.read_dm_binding
    loop = asyncio.get_running_loop()
    release = threading.Event()

    def held_bind(slug, member, previous, slot_key, store):
        desk.state.conversation_log.update_metadata(f"dashboard:{slot_key}", {"title": "new"})
        loop.call_soon_threadsafe(recorded.set)
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        real_bind(slug, member, previous, slot_key, store)

    def seen_read(slug):
        binding = real_read(slug)
        if recorded.is_set():
            loop.call_soon_threadsafe(looked.set)
        return binding

    monkeypatch.setattr(members_thread, "_bind_thread", held_bind)
    monkeypatch.setattr(members_thread.members_mod, "read_dm_binding", seen_read)
    first = asyncio.ensure_future(desk.send(made["token"], "one"))
    try:
        await await_until(recorded, what="the first open's record")
        second = asyncio.ensure_future(desk.send(made["token"], "two"))
        await await_until(looked, what="the second message's look for the binding")
    finally:
        release.set()
    answers = [await await_until(task, what="the answer") for task in (first, second)]
    assert [status for status, _ in answers] == [202, 202], answers


async def test_the_list_gives_a_bot_the_name_people_see(desk):
    add_bot("crew-1f2e", display_name="Release helper")
    add_bot("code-reviewer")
    for slug in ("crew-1f2e", "code-reviewer"):
        await desk.connect("bot", slug)
    resp = await desk.client.get("/api/webhooks")
    targets = [token["target"] for token in (await resp.json())["tokens"]]
    assert [(t["id"], t["label"], t["display_name"]) for t in targets] == [
        ("crew-1f2e", "crew-1f2e", "Release helper"),
        ("code-reviewer", "code-reviewer", "code-reviewer"),
    ]


async def test_a_message_on_the_new_token_outlives_a_read_from_before_the_rotation(desk):
    slot = desk.open_chat()
    _, token_id = _connection()
    store = webhooks.token_store()

    def queue(text: str) -> str:
        off_at, cuts = store.cut_marks()
        meta = {
            webhook_queue.CONNECTION_META_KEY: token_id,
            webhook_queue.CUT_META_KEY: webhooks.cut_mark(off_at, cuts[token_id]),
        }
        return slot.queue_append(text, kind="webhook_message", meta=meta)

    queue("on the old token")
    read = await webhook_queue.read_connections(slot)
    store.rotate(token_id, overlap_seconds=0)
    kept = queue("on the new token")
    webhook_queue.drop_ended(desk.state, slot, read)
    assert kept in [entry["id"] for entry in slot._queue]
    webhook_queue.drop_ended(desk.state, slot, await webhook_queue.read_connections(slot))
    assert [entry["id"] for entry in slot._queue] == [kept]
    slot._queue.clear()


async def test_one_long_wait_is_said_once(desk, monkeypatch):
    monkeypatch.setattr(webhook_queue, "RETRY_SECONDS", ())  # flake-ok: no retry, no wait
    slot = desk.open_chat()
    held = slot.queue_append("x", kind="webhook_message", meta={"webhookConnection": "wht_1"})
    for _ in range(2):
        webhook_queue.hold_unread(desk.state, slot, {held: webhook_queue.UNREAD})
        await async_wait_until(lambda: slot not in webhook_queue._retrying)
    notices = [(row.get("meta") or {}).get("notice") for row in slot.messages]
    assert notices.count(gateway_notice.GATEWAY_NOTICE_WEBHOOK_MESSAGE_WAITING) == 1
    slot._queue.clear()
