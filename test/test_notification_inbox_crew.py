"""``GET /api/notifications/inbox``: a conductor's waiting workers are one item.

Pinned here: the unit and its count, for every case of the table the dashboard's bell
reads too, who gets the item, its chat context, and that a dismissal names the requests
it counts, so a worker's next one lists the conductor again.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_notification_inbox_dismiss import _dismiss, _own_file  # noqa: F401
from test_notification_inbox_route import (  # noqa: F401
    _APP,
    PATH,
    _caller,
    _coordinator,
    _inbox,
    _native,
    _q,
    _serve,
    _settle,
    _settle_writes,
    smart,
    state,
)

from kiro_crew.dashboard.state import SlotOrigin

_CREW_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "inbox_crew_cases.json").read_text(encoding="utf-8")
)["cases"]


def _crew_case(state, monkeypatch, case: dict[str, Any]) -> None:  # noqa: F811
    """Make *state* hold what *case* of the shared table says, as the route reads it."""

    async def rows(_state):
        return case["slots"]

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    for record in case.get("approvals", []):
        state._pending_approvals[record["id"]] = record
        state._approval_futures[record["id"]] = asyncio.get_running_loop().create_future()
    state.inbox_dismissed = MagicMock()
    state.inbox_dismissed.ids.return_value = case.get("dismissed", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _CREW_CASES, ids=[c["name"] for c in _CREW_CASES])
async def test_a_conductors_workers_give_every_case_of_the_shared_table(
    state, smart, monkeypatch, case  # noqa: F811
):
    """The bell must give the same cases (``notificationInboxModel.test.ts``)."""
    _crew_case(state, monkeypatch, case)
    async with _serve(state) as client:
        if not case.get("conductor_mode", True):
            # Once the routes are up: registering them composes this build's own edition.
            monkeypatch.setattr("kiro_crew.edition.is_lts", lambda: True)
        body = await _inbox(client)
    given = {}
    for item in body["items"]:
        given[item["id"]] = {
            "workers": item.get("crew_count"),
            "answerable": item["answer"] is not None,
            "open": item["open"],
            "flagged": item.get("safety_flagged") == "1",
        }
    want = {
        item["id"]: {
            "workers": item.get("workers"),
            "answerable": item["answerable"],
            "open": item.get("open", given.get(item["id"], {}).get("open")),
            "flagged": item.get("flagged", False),
        }
        for item in case["items"]
    }
    assert given == want
    assert body["count"] == len(case["items"])
    if "dismisses" in case:
        (crew,) = [i for i in body["items"] if "crew_count" in i]
        assert sorted(crew["dismiss_ids"]) == sorted(case["dismisses"])


@pytest.mark.asyncio
@pytest.mark.parametrize("needs_full_chat, kind", [(True, "question"), (False, "approval")])
async def test_a_chat_only_card_is_a_question_not_a_tool_approval(
    state, smart, monkeypatch, needs_full_chat, kind  # noqa: F811
):
    _crew_case(
        state,
        monkeypatch,
        {
            "slots": [
                {
                    "key": "w1",
                    "crew_root": "lead",
                    "pending_approval": True,
                    "needs_full_chat": needs_full_chat,
                }
            ]
        },
    )
    async with _serve(state) as client:
        (item,) = (await _inbox(client))["items"]
    assert item["kind"] == kind
    assert item["open"] == ("w1" if needs_full_chat else "lead")


@pytest.mark.asyncio
async def test_a_crews_age_is_its_oldest_counted_workers_fallback_stamp(
    state, smart, monkeypatch  # noqa: F811
):
    lead, first, second = _CREW_CASES[0]["slots"]
    _crew_case(
        state,
        monkeypatch,
        {
            "slots": [
                {**lead, "last_activity_ts": "2026-12-16T09:00:00Z"},
                {
                    **first,
                    "last_activity_ts": "2026-12-16T09:30:00Z",
                    "last_turn_ts": "2026-12-16T08:00:00Z",
                },
                {
                    **second,
                    "last_turn_ts": "2026-12-16T09:20:00Z",
                    "last_ts": "2026-12-16T09:10:00Z",
                },
            ]
        },
    )
    async with _serve(state) as client:
        (item,) = (await _inbox(client))["items"]
    assert item["ts"] == datetime.fromisoformat("2026-12-16T09:20:00+00:00").timestamp()


@pytest.mark.asyncio
async def test_a_conductors_item_is_the_owners_alone_and_names_no_request(
    state, smart, monkeypatch  # noqa: F811
):
    """Its count says nothing of a worker to a caller who may not read the approvals."""
    _crew_case(state, monkeypatch, _CREW_CASES[0])
    _caller(monkeypatch, owner=False, collaborator=True)
    async with _serve(state) as client:
        assert (await _inbox(client))["items"] == []
        assert (await client.get(PATH, params=_q(_APP))).status == 403
        _caller(monkeypatch, owner=True, collaborator=False)
        (item,) = (await _inbox(client))["items"]
    assert (item["answer"], item["payload"], item["summary"]) == (None, {}, "")


@pytest.mark.asyncio
async def test_a_real_crews_requests_are_one_item_with_its_conductors_chat(
    state,  # noqa: F811
    smart,  # noqa: F811
):
    """Through the live registries, a coordinator request and a native one alike."""
    first = await _coordinator(state, "cron:w1", slot="chat-w1")
    second = _native(state, "chat-w2", "req-2")
    root = state.get_or_create_slot("chat-root", origin=SlotOrigin.USER)
    root.append("user", "Ship the release", "msg msg-u", meta={"human": True})
    state.get_or_create_slot("chat-w1", origin=SlotOrigin.USER)
    real = state.serialize_slots

    def _stamped(**kwargs):
        rows = real(**kwargs)
        for row in rows:
            if row.get("key") in ("chat-w1", "chat-w2"):
                row["crew_root"] = "chat-root"
        return rows

    state.serialize_slots = _stamped
    try:
        async with _serve(state) as client:
            body = await _inbox(client)
        (item,) = body["items"]
        assert (item["id"], item["crew_count"], body["count"]) == ("crew-approval:chat-root", 2, 1)
        assert item["context"]["request"]["text"] == "Ship the release"
        assert len(item["dismiss_ids"]) == 2
    finally:
        second.cancel()
        await _settle(first)


@pytest.mark.asyncio
@pytest.mark.parametrize("by_id_alone", [True, False])
async def test_a_conductors_item_leaves_until_another_of_its_workers_asks(
    state, smart, monkeypatch, by_id_alone  # noqa: F811
):
    """A device that knows only ``dismiss_id`` takes off the same requests."""

    def worker(key: str) -> dict:
        info = {"origin": "native", "request_id": "r", "request_mid": "m", "tool": "shell"}
        return {
            "key": key,
            "crew_root": "lead",
            "pending_approval": True,
            "pending_approval_info": info,
        }

    listed = [{"key": "lead"}, worker("w1"), worker("w2")]

    async def rows(_state):
        return listed

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    async with _serve(state) as client:
        (item,) = (await _inbox(client))["items"]
        ids = [item["dismiss_id"]] if by_id_alone else item["dismiss_ids"]
        body = await (await _dismiss(client, {"ids": ids})).json()
        assert {"native:w1:r:m", "native:w2:r:m", *ids} == set(body["dismissed"])
        assert body["refused"] == 0
        assert (await _inbox(client))["items"] == []
        # One was answered: nothing new waits.
        listed.pop()
        assert (await _inbox(client))["items"] == []
        listed.append(worker("w3"))
        (item,) = (await _inbox(client))["items"]
        assert (item["id"], item["crew_count"]) == ("crew-approval:lead", 2)
        # Another asks after this read: the item's name must not take it off unseen.
        listed.append(worker("w4"))
        body = await (await _dismiss(client, {"ids": [item["dismiss_id"]]})).json()
        assert (body["dismissed"], body["refused"]) == ([], 1)
        (item,) = (await _inbox(client))["items"]
        assert item["crew_count"] == 3


@pytest.mark.asyncio
async def test_the_last_free_place_holds_the_request_and_not_the_items_name(
    state, smart, monkeypatch  # noqa: F811
):
    info = {"origin": "native", "request_id": "r", "request_mid": "m", "tool": "shell"}
    worker = {"crew_root": "lead", "pending_approval": True, "pending_approval_info": info}

    async def rows(_state):
        return [{"key": "lead"}, {"key": "w1", **worker}]

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    monkeypatch.setattr("kiro_crew.notifications.inbox_dismissed.MAX_IDS", 1)
    async with _serve(state) as client:
        (item,) = (await _inbox(client))["items"]
        body = await (await _dismiss(client, {"ids": [item["dismiss_id"]]})).json()
        assert body["dismissed"] == ["native:w1:r:m", item["dismiss_id"]]
        assert (await _inbox(client))["items"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("room", [0, 1, 2])
async def test_a_conductor_dismissal_is_refused_once_unless_all_requests_fit(
    state, smart, monkeypatch, room  # noqa: F811
):
    info = {"origin": "native", "request_id": "r", "request_mid": "m", "tool": "shell"}
    worker = {"crew_root": "lead", "pending_approval": True, "pending_approval_info": info}

    async def rows(_state):
        return [
            {"key": "lead"},
            {"key": "w1", **worker},
            {"key": "w2", **worker},
            {"key": "plain", "pending_approval": True, "pending_approval_info": info},
        ]

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    monkeypatch.setattr("kiro_crew.notifications.inbox_dismissed.MAX_IDS", 1 + room)
    async with _serve(state) as client:
        await _dismiss(client, {"ids": ["native:plain:r:m"]})
        (item,) = (await _inbox(client))["items"]
        body = await (await _dismiss(client, {"ids": [item["dismiss_id"]]})).json()
    assert body["refused"] == (0 if room == 2 else 1)
    assert len(set(body["dismissed"]) & set(item["dismiss_ids"])) == room
    assert (item["dismiss_id"] in body["dismissed"]) == (room == 2)


@pytest.mark.asyncio
async def test_a_full_record_keeps_the_requests_a_conductors_item_counts(
    state, smart, monkeypatch  # noqa: F811
):
    from kiro_crew.dashboard.handlers.notification_inbox import live_wait_ids

    info = {"origin": "native", "request_id": "r", "request_mid": "m", "tool": "shell"}
    worker = {"crew_root": "lead", "pending_approval": True, "pending_approval_info": info}

    async def rows(_state):
        return [{"key": "lead"}, {"key": "w1", **worker}]

    monkeypatch.setattr("kiro_crew.dashboard.slot_list_pass.shared_slot_list", rows)
    _caller(monkeypatch, owner=True, collaborator=False)
    assert "native:w1:r:m" in await live_wait_ids(state, MagicMock())
