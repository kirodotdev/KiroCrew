"""``GET /api/chat/slots/{slot}/pinned-memory``: the side panel's read of a chat's pins.

Only a dashboard person reads it; it lists this chat's live pins whole, newest
first, and nothing while the preview is off. A pin or unpin row carries the pin's
ref, so the chat line can open the panel at it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from aiohttp.test_utils import make_mocked_request
from test_pinned_memory import _KEY, _fact, _pin_now, world  # noqa: F401  (fixture)

from kiro_crew import pinned_memory as pm

_SLOT = _KEY.removeprefix("dashboard:")
_LONG = ("every command a person has to run by hand goes in a run card. " * 10).strip()


def _get(
    world,  # noqa: F811
    monkeypatch,
    *,
    person=True,
    internal=False,
    slot=_SLOT,
    store_down=False,
    swap=False,
):
    from kiro_crew.dashboard.handlers import pinned_memory as route
    from kiro_crew.dashboard.handlers import pinned_memory_panel as panel

    async def _open(state, name):
        if swap:
            # A same-name chat takes the slot while the store opens.
            slots[_SLOT] = SimpleNamespace(key=_SLOT, linked_session_key="")
        return None if store_down else world.stores.get(name)

    monkeypatch.setattr(route, "_open", _open)
    slots = {_SLOT: SimpleNamespace(key=_SLOT, linked_session_key="")}
    state = SimpleNamespace(conversation_log=world.log, get_slot=slots.get)
    request = make_mocked_request(
        "GET",
        f"/api/chat/slots/{slot}/pinned-memory",
        match_info={"slot": slot},
        app={"state": state},
    )
    request["is_dashboard_user"] = person
    request["internal_auth"] = internal
    response = asyncio.run(panel.api_chat_slot_pinned_memory(request))
    return response.status, json.loads(response.text)


def test_lists_this_chats_pins_whole_and_newest_first(world, monkeypatch):  # noqa: F811
    store = world.store("")
    _fact(store, "user.first", "staging-2")
    _fact(store, "user.second", _LONG)
    _pin_now(world, "fact", "user.first")
    before = pm.load(_KEY)
    record = pm.read_record(store, "fact", "user.second")
    after = pm.Pins("", (*before.pins, pm.Pin("fact", "user.second", record.incarnation, 2.0)))
    assert pm.save(_KEY, before, after)
    status, body = _get(world, monkeypatch)
    assert status == 200 and body["enabled"] is True
    assert [(p["id"], p["text"]) for p in body["pins"]] == [
        ("user.second", _LONG),
        ("user.first", "staging-2"),
    ]


def test_only_a_dashboard_person_reads_it(world, monkeypatch):  # noqa: F811
    _pin_now(world, "fact", _fact(world.store("")))
    assert _get(world, monkeypatch, person=False)[0] == 403
    assert _get(world, monkeypatch, internal=True)[0] == 403
    assert _get(world, monkeypatch, slot="someone-else")[0] == 404


def test_says_off_while_the_preview_is_off(world, monkeypatch):  # noqa: F811
    _pin_now(world, "fact", _fact(world.store("")))
    monkeypatch.setattr(pm, "configured_mode", lambda: pm.MODE_OFF)
    assert _get(world, monkeypatch) == (200, {"enabled": False, "pins": []})


def test_a_pin_row_names_the_pin_it_changed(world, monkeypatch):  # noqa: F811
    meta = pm.row_meta(_KEY, "pinned", text="staging-2", pin=pm.Pin("fact", "user.target", "", 1.0))
    assert meta["card"]["memory"] == {"kind": "fact", "id": "user.target"}
    assert "memory" not in pm.row_meta(_KEY, "deleted")["card"]


def test_a_store_that_cannot_open_is_a_failed_read(world, monkeypatch):  # noqa: F811
    _pin_now(world, "fact", _fact(world.store("")))
    status, body = _get(world, monkeypatch, store_down=True)
    assert status == 503 and body["code"] == "read_failed"


def test_a_slot_taken_by_another_chat_mid_read_gets_no_text(world, monkeypatch):  # noqa: F811
    _pin_now(world, "fact", _fact(world.store("")))
    assert _get(world, monkeypatch, swap=True) == (200, {"enabled": True, "pins": []})


def test_the_per_slot_owner_checkpoint_decides_the_route():
    from kiro_crew.dashboard.slot_ownership import SlotRoutePolicy, slot_route_policy

    assert slot_route_policy("GET", "/api/chat/slots/{slot}/pinned-memory") is SlotRoutePolicy.OWNER


def test_pins_taken_under_another_store_show_nothing(world, monkeypatch):  # noqa: F811
    _pin_now(world, "fact", _fact(world.store("")))
    world.chat_stores[_KEY] = "other"
    assert _get(world, monkeypatch) == (200, {"enabled": True, "pins": []})


def test_a_chat_that_turned_temporary_mid_read_gets_no_text(world, monkeypatch):  # noqa: F811
    _pin_now(world, "fact", _fact(world.store("")))
    monkeypatch.setattr(pm, "still_bound", lambda binding, metadata=None: False)
    assert _get(world, monkeypatch) == (200, {"enabled": True, "pins": []})
