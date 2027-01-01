"""``POST /api/notifications/inbox/dismiss``: waits taken off the Smart notification inbox.

Pinned here: a dismissed wait leaves the route's list and answers nothing, the record
survives a restart and a failed write lists everything still, the next wait of the same
chat is listed again, and only the owner's dashboard dismisses or reads the record.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from test_notification_inbox_route import (  # noqa: F401
    _caller,
    _choice,
    _inbox,
    _native,
    _q,
    _question,
    _serve,
    _settle_writes,
    smart,
    state,
)

DISMISS = "/api/notifications/inbox/dismiss"
#: ``inbox_dismissed.MAX_IDS`` and ``MAX_ID_LEN``: the route's bounds.
MAX_IDS, MAX_ID_LEN = 500, 512
_RECORD = "kiro_crew.notifications.inbox_dismissed"


def _record():
    """The record as a gateway that starts now reads it."""
    from kiro_crew.notifications.inbox_dismissed import InboxDismissed

    return InboxDismissed()


@pytest.fixture(autouse=True)
def _own_file(state, tmp_path, _floor_monkeypatch):  # noqa: F811
    _floor_monkeypatch.setattr(f"{_RECORD}.config_dir", lambda: tmp_path)
    state.inbox_dismissed = _record()
    state.broadcast_ws_owners = MagicMock()


async def _dismiss(client, body, app_name: str = ""):
    return await client.post(DISMISS, params=_q(app_name), json=body)


@pytest.mark.asyncio
async def test_each_open_approval_of_a_chat_is_its_own_wait(state, smart):  # noqa: F811
    """Two at once in one chat: dismissing the first leaves the second listed."""
    futures = [_native(state, "chat-two", f"req-{n}", f"echo {n}") for n in (1, 2)]
    try:
        async with _serve(state) as client:
            items = (await _inbox(client))["items"]
            assert [i["request_id"] for i in items] == ["req-1", "req-2"]
            assert [i["payload"]["approval"]["tool_input"] for i in items] == ["echo 1", "echo 2"]
            assert all("more" not in i["payload"]["approval"] for i in items)
            for item in items:
                bodies = [action["body"] for action in item["answer"]]
                assert [b["request_mid"] for b in bodies] == [item["request_mid"]] * 2
            resp = await _dismiss(client, {"ids": [items[0]["id"]]})
            assert resp.status == 200, await resp.text()
            left = await _inbox(client)
        assert ([i["id"] for i in left["items"]], left["count"]) == ([items[1]["id"]], 1)
        assert not any(future.done() for future in futures)
    finally:
        for future in futures:
            future.cancel()


@pytest.mark.asyncio
async def test_what_only_the_chat_shows_is_not_relayed(state, smart):  # noqa: F811
    """The row of a card that outlives its turn is copied whole for the chat's own page."""
    future = _native(state, "chat-one", "req-1", "echo 1")
    [row] = state.get_or_create_slot("chat-one").messages
    why = {"safety_flagged": "1", "safety_flag_reason": "It quotes the call.", "outlives_turn": "1"}
    row["cls"] = json.dumps({**json.loads(row["cls"]), **why})
    try:
        async with _serve(state) as client:
            [item] = (await _inbox(client))["items"]
        assert item["payload"]["approval"]["safety_flagged"] == "1"
        assert why["safety_flag_reason"] not in json.dumps(item)
    finally:
        future.cancel()


@pytest.mark.asyncio
async def test_a_dismissed_wait_leaves_the_list_and_stays_unanswered(state, smart):  # noqa: F811
    future = _native(state, "chat-native", "req-1")
    _choice(state, "chat-choice")
    try:
        async with _serve(state) as client:
            ids = [i["id"] for i in (await _inbox(client))["items"]]
            assert len(ids) == 2
            native = next(i for i in ids if i.startswith("native:"))
            resp = await _dismiss(client, {"ids": [native]})
            assert resp.status == 200, await resp.text()
            body = await _inbox(client)
            feed = await (await client.get("/api/notifications", params=_q())).json()
        assert [i["id"] for i in body["items"]] == [i for i in ids if i != native]
        assert body["count"] == 1
        assert feed["inbox_dismissed"] == [native]
        assert not future.done()
        state.broadcast_ws_owners.assert_called_once_with(
            "notification_inbox_dismissed", {"ids": [native]}
        )
        # The next gateway reads the same record.
        assert _record().ids() == [native]
    finally:
        future.cancel()


@pytest.mark.asyncio
async def test_a_chat_that_waits_again_is_listed_again(state, smart, monkeypatch):  # noqa: F811
    row = {"key": "c1", "title": "Paused", "needs_input": True, "last_activity_ts": "t1"}

    async def rows(_state):
        return [row]

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    async with _serve(state) as client:
        assert [i["id"] for i in (await _inbox(client))["items"]] == ["chat:c1"]
        assert (await _dismiss(client, {"ids": ["chat:c1@t1"]})).status == 200
        assert (await _inbox(client))["items"] == []
        row["last_activity_ts"] = "t2"
        assert [i["id"] for i in (await _inbox(client))["items"]] == ["chat:c1"]


@pytest.mark.asyncio
async def test_a_recorded_question_leaves_with_the_reply_it_is_listed_with(
    state, smart, monkeypatch  # noqa: F811
):
    """The id the list gives is enough; the next reply is listed, unless the caller said
    which reply it saw and another came since."""
    option = [{"label": label, "outcome": ""} for label in ("Yes", "No")]
    ask = {"item_id": "it", "worker": "", "title": "Ship", "what": "Ship?", "why": ""}
    row = {
        "key": "c1",
        "person_asks": [{**ask, "options": option, "written_at": "t0"}],
        "has_options": True,
        "options": ["Yes", "No"],
        "options_ts": "2",
    }

    async def rows(_state):
        return [row]

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    async with _serve(state) as client:

        async def listed():
            return [i["id"] for i in (await _inbox(client))["items"]]

        assert await listed() == ["ledger-ask:c1:it:t0"]
        resp = await _dismiss(client, {"ids": ["ledger-ask:c1:it:t0"]})
        assert (await resp.json())["dismissed"] == ["ledger-ask:c1:it:t0", "options:c1:2"]
        assert await listed() == []
        row["options_ts"] = "3"
        assert await listed() == ["options:c1:3"]
        row["person_asks"][0]["written_at"] = "t1"
        await _dismiss(client, {"ids": ["ledger-ask:c1:it:t1", "options:c1:2"]})
        assert await listed() == ["options:c1:3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        [],
        {},
        {"ids": []},
        {"ids": "note:1"},
        {"ids": [1]},
        {"ids": [""]},
        {"ids": ["x" * (MAX_ID_LEN + 1)]},
        {"ids": ["x"] * (MAX_IDS + 1)},
    ],
)
async def test_a_body_that_is_no_id_list_is_refused(state, smart, body):  # noqa: F811
    async with _serve(state) as client:
        resp = await _dismiss(client, body)
        assert resp.status == 400
        assert (await resp.json())["code"] == "invalid_ids"
    assert state.inbox_dismissed.ids() == []


@pytest.mark.asyncio
async def test_a_failed_write_dismisses_nothing(state, smart, monkeypatch):  # noqa: F811
    monkeypatch.setattr(f"{_RECORD}.atomic_write", MagicMock(side_effect=OSError("full")))
    async with _serve(state) as client:
        resp = await _dismiss(client, {"ids": ["native:a:b:c"]})
        assert resp.status == 500
        assert (await resp.json())["code"] == "persist_failed"
    assert state.inbox_dismissed.ids() == []
    state.broadcast_ws_owners.assert_not_called()


@pytest.mark.asyncio
async def test_a_collaborator_neither_dismisses_nor_loses_what_the_owner_dismissed(
    state, smart, monkeypatch  # noqa: F811
):
    _question(state, "ask-1", "chat-q", 3.0)
    state.inbox_dismissed.add(["question:chat-q:ask-1"])
    _caller(monkeypatch, owner=False, collaborator=True)
    async with _serve(state) as client:
        assert (await _dismiss(client, {"ids": ["native:x:y:z"]})).status == 403
        feed = await (await client.get("/api/notifications", params=_q())).json()
        assert [i["id"] for i in (await _inbox(client))["items"]] == ["question:chat-q:ask-1"]
    assert "inbox_dismissed" not in feed
    assert state.inbox_dismissed.ids() == ["question:chat-q:ask-1"]


def test_only_ended_waits_make_room_and_a_full_record_takes_what_fits(tmp_path):
    kept = _record()
    old = [f"id{i}" for i in range(MAX_IDS)]
    kept.add(old)
    assert not kept.needs_room(["id0"]) and kept.needs_room(["new"])
    # The oldest still waits, so the one after it goes.
    assert kept.add(["new"], live={"id0"}) == ["new"]
    assert kept.ids() == ["id0", *old[2:], "new"]
    # One ended, so one of the two fits; one already held is held still.
    live = set(kept.ids()) - {"id2"}
    assert kept.add(["new", "a", "b"], live=live) == ["new", "a"]
    assert kept.add(["b"], live=set(kept.ids())) == []
    assert kept.ids() == _record().ids() == ["id0", *old[3:], "new", "a"]


@pytest.mark.asyncio
async def test_a_full_record_keeps_the_waits_that_go_on(state, smart, monkeypatch):  # noqa: F811
    _question(state, "ask-1", "chat-q", 3.0)
    live = "question:chat-q:ask-1"
    state.inbox_dismissed.add([live, *(f"options:gone:{i}" for i in range(MAX_IDS - 1))])
    async with _serve(state) as client:
        assert (await _dismiss(client, {"ids": ["native:a:b:c"]})).status == 200
        assert (await _inbox(client))["items"] == []
        ids = state.inbox_dismissed.ids()
        assert len(ids) == MAX_IDS and ids[0] == live and ids[1] == "options:gone:1"

        async def all_live(_state, _request):
            return set(ids)

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.notification_inbox.live_wait_ids", all_live
        )
        state.broadcast_ws_owners.reset_mock()
        resp = await _dismiss(client, {"ids": ["native:d:e:f"]})
        assert await resp.json() == {"ok": True, "dismissed": [], "refused": 1}
        state.broadcast_ws_owners.assert_not_called()
    assert state.inbox_dismissed.ids() == ids


def test_a_record_that_cannot_be_read_is_not_written_over(tmp_path, monkeypatch):
    from pathlib import Path

    _record().add(["a"])
    reads = MagicMock(side_effect=OSError("busy"))
    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", reads)
        held = _record()
        # Nothing is read before the first use, so a gateway start waits for no disk.
        reads.assert_not_called()
        assert held.ids() == []
        with pytest.raises(OSError):
            held.add(["b"])
    held.add(["b"])
    assert held.ids() == _record().ids() == ["a", "b"]


def test_a_damaged_file_reads_empty(tmp_path):
    (tmp_path / "notification_inbox_dismissed.json").write_text("{", encoding="utf-8")
    assert _record().ids() == []
