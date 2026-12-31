"""A chat's own YOLO reaches the chats its agent created, and nothing else.

Driven through the real ``create_session``, linked as its route links it: the grant is read live from the creator,
so an end, an expiry and a mode picked in the created chat all apply at once.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, call

import pytest
import test_session_control_routes as routes
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from slot_close_recreation_race_helpers import _Req
from test_chat_yolo import _boot, _new_process, home  # noqa: F401 -- home is a fixture

from kiro_crew.dashboard import chat_handlers, chat_yolo, effective_mode
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import yolo_lineage
from kiro_crew.dashboard.handlers import session_control as handlers_sc


@pytest.fixture
def state(tmp_path: Path, home: Path):  # noqa: F811
    made = _make_state(tmp_path)
    _boot()
    chat_yolo.set_available(True)
    return made


def _create(state, caller, *, turn: bool = True, follows: bool = True):
    """What the create route does for *caller*, by default with the owner's turn running."""
    caller._turn_admission_reserved = turn
    caller._turn_mode_opener = turn and follows
    asked = None

    async def _route():
        nonlocal asked
        asked = yolo_lineage.ask(state, _key(caller))
        out = await sc.create_session(state, caller_session_key=_key(caller))
        yolo_lineage.opened(state.get_slot(out["target"]))
        return out

    created = asyncio.run(_route())
    yolo_lineage.note_created(state, created["target"], asked, _key(caller))
    caller._turn_admission_reserved = False
    return state.get_slot(created["target"])


def _arm(slot) -> None:
    assert chat_yolo.arm(_key(slot), slot.key)


def _covered(slot) -> bool:
    return effective_mode.chat_yolo_reaches(slot)


def test_off_takes_it_away_from_the_created_chats_at_once(state):
    creator = _slot(state, "chat-1")
    early = _create(state, creator)
    _arm(creator)
    late = _create(state, creator)
    grandchild = _create(state, late)

    assert _covered(early) and _covered(late) and _covered(grandchild)

    chat_yolo.end(_key(creator))
    for slot in (early, late, grandchild):
        assert not _covered(slot)
        assert not chat_yolo.live(_key(slot))


def test_the_created_chats_stored_auto_ends_with_the_creators_yolo(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    assert chat_yolo.live(_key(child))  # what a stored "auto" is derived from
    assert not chat_yolo.refuses_auto(_key(child))

    chat_yolo.end(_key(creator))

    assert chat_yolo.refuses_auto(_key(child))
    assert chat_yolo.ended_unsynced(_key(child))


def test_no_chat_the_owner_did_not_get_through_this_one_gains_anything(state):
    creator = _slot(state, "chat-1")
    stranger = _slot(state, "chat-2")
    theirs = _create(state, stranger)
    made_before_it = _slot(state, "chat-3")
    _arm(creator)

    for slot in (stranger, theirs, made_before_it):
        assert not _covered(slot)


def test_creating_a_chat_does_not_cover_the_creator(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(child)

    assert not _covered(creator)


@pytest.mark.parametrize(
    "mark, value",
    [
        ("_app", "some-app"),
        ("_origin", "cron"),
        ("linked_session_key", "channel:1786300000.000100"),
    ],
)
def test_a_created_chat_that_is_not_the_owners_takes_nothing(state, mark, value):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)

    setattr(child, mark, value)

    assert not _covered(child)


def test_a_mode_picked_in_the_created_chat_stands_for_it_and_below(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    grandchild = _create(state, child)
    _arm(creator)
    assert not child._mode_own_pick  # a new chat has picked nothing

    child._mode_own_pick = True

    assert not _covered(child) and not _covered(grandchild)
    assert _covered(creator)


def test_a_turn_that_is_not_the_crews_creates_a_chat_yolo_never_reaches(state):
    creator = _slot(state, "chat-1")
    creator._turn_channel_origin = True
    from_channel = _create(state, creator)
    _arm(creator)

    assert not _covered(from_channel)


@pytest.mark.parametrize("shared_crew", [False, True])
def test_a_cards_turn_creates_a_chat_yolo_never_reaches(state, monkeypatch, shared_crew):
    from kiro_crew.dashboard import deny_override

    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: not shared_crew)
    creator = _slot(state, "chat-1")
    child = _create(state, creator, follows=False)  # what a card's turn carries
    _arm(creator)

    assert not _covered(child)


def test_a_teammates_turn_creates_a_chat_yolo_never_reaches(state):
    creator = _slot(state, "chat-1")
    creator._turn_teammate_sent = True
    child = _create(state, creator)
    _arm(creator)

    assert not _covered(child)


def test_an_ask_does_not_carry_over_to_the_next_turn(state):
    creator = _slot(state, "chat-1")
    child = _slot(state, "chat-2")
    creator._turn_admission_reserved = creator._turn_mode_opener = True
    asked = yolo_lineage.ask(state, _key(creator))
    asked.opened = child
    creator._turn_generation += 1

    yolo_lineage.note_created(state, child.key, asked, _key(creator))
    _arm(creator)

    assert asked is not None
    assert not _covered(child)


def test_a_chat_opened_again_under_the_creators_name_lends_nothing(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    del state._slots[creator.key]
    again = _slot(state, "chat-1")
    _arm(again)

    assert again is not creator
    assert not _covered(child)


def test_a_mode_picked_after_borrowing_withdraws_the_stored_auto(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    assert chat_yolo.live(_key(child))
    heard = []
    chat_yolo.set_change_callback(lambda: heard.append(chat_yolo.live(_key(child))))

    child._mode_own_pick = True
    chat_yolo.unlinked(_key(child))

    assert heard == [False]  # what stops a timed background job
    assert chat_yolo.refuses_auto(_key(child))


def test_a_create_with_no_turn_running_records_nothing(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator, turn=False)
    _arm(creator)

    assert not _covered(child)


def test_a_restart_drops_the_link(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    assert _covered(child)

    _new_process()
    _boot()

    assert chat_yolo.live(_key(creator))  # the creator's own grant is kept
    assert not _covered(child)


def test_a_turn_holding_a_teammates_words_creates_a_chat_yolo_never_reaches(state):
    creator = _slot(state, "chat-1")
    creator._turn_contributors = ("teammate",)
    child = _create(state, creator)
    _arm(creator)

    assert not _covered(child)


def test_a_chat_that_took_the_created_ones_name_gets_nothing(state):
    creator = _slot(state, "chat-1")
    made = _slot(state, "chat-2")
    creator._turn_admission_reserved = creator._turn_mode_opener = True
    asked = yolo_lineage.ask(state, _key(creator))
    asked.opened = made
    del state._slots[made.key]
    again = _slot(state, "chat-2")

    yolo_lineage.note_created(state, "chat-2", asked, _key(creator))
    _arm(creator)

    assert not _covered(again)


def test_closing_the_creator_tells_the_listeners_the_borrowing_ended(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    assert chat_yolo.live(_key(child))
    heard = []
    chat_yolo.set_change_callback(lambda: heard.append(chat_yolo.live(_key(child))))

    del state._slots[creator.key]
    yolo_lineage.note_closed(state, creator)

    assert heard and not any(heard)


@pytest.mark.parametrize("verb", ["create", "create/temporary", "fork"])
def test_the_route_links_what_it_opens(state, tmp_path, verb):
    route = routes.TestTheRoutesRequireTheInternalSecret()
    request = route._request(tmp_path, internal=True, path=f"/api/session-control/{verb}")
    state = request.app["state"]
    creator = _slot(state, "chat-1")
    creator.append("user", "hello", "msg msg-u")
    creator._turn_admission_reserved = creator._turn_mode_opener = True
    request.headers = {**request.headers, "X-Session-Key": _key(creator)}

    async def _json():
        task = {"message": "Judge it.", "bind_item": "it_0000abcd"} if "/" in verb else {}
        return {"title": "worker", "source": creator.key, **task}

    request.json = _json
    handler = getattr(handlers_sc, f"api_session_control_{verb.split('/')[0]}")
    response = asyncio.run(handler(request))
    _arm(creator)

    assert response.status == 200, response.text
    assert _covered(state.get_slot(json.loads(response.text)["target"]))


def test_only_the_chats_own_agent_asks_for_it(state):
    creator = _slot(state, "chat-1")
    creator._turn_admission_reserved = creator._turn_mode_opener = True

    assert yolo_lineage.ask(state, _key(creator)) is not None
    assert yolo_lineage.ask(state, "subagent:run-1") is None


def test_every_way_the_owner_closes_a_chat_tells_yolo():
    root = Path(chat_yolo.__file__).parent
    for name in ("chat_api/slot_lifecycle.py", "handlers/sessions_parts/slot_teardown.py"):
        source = (root / name).read_text(encoding="utf-8")
        told = source.count("yolo_lineage.note_closed(") + source.count(
            "yolo_lineage.note_close_ended("
        )
        assert source.count("chat_closed(state, ") == told > 0


def _close(state, slot, monkeypatch, *, saved: bool = True):
    """Close *slot* through the dashboard's delete route, its archive saved or failing."""
    save = AsyncMock(return_value=True) if saved else AsyncMock(side_effect=OSError("disk full"))
    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", save)
    return asyncio.run(chat_handlers.api_chat_slot_delete(_Req(state, slot.key)))


def test_closing_a_borrowing_chat_revokes_the_auto_its_sub_agents_inherit(state, monkeypatch):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    chat_handlers.sync_session_policies(state)
    writes = state.sessions.set_approval_policy
    assert call(_key(child), "auto") in writes.call_args_list
    writes.reset_mock()

    assert _close(state, child, monkeypatch).status == 200
    chat_handlers.sync_session_policies(state)

    # The write that stamps the revocation a running sub-agent reads per call.
    assert call(_key(child), "") in writes.call_args_list


def test_a_close_that_fails_stops_nothing_in_the_chats_it_created(state, monkeypatch):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    heard: list[bool] = []
    chat_yolo.add_change_listener(lambda: heard.append(chat_yolo.live(_key(child))))

    assert _close(state, creator, monkeypatch, saved=False).status != 200

    assert state.get_slot(creator.key) is creator, "the failed close put the tab back"
    assert heard == [], "a job stop cannot be undone, so nothing is told yet"
    assert chat_yolo.live(_key(child))

    assert _close(state, creator, monkeypatch).status == 200
    assert heard and not any(heard)


@pytest.mark.parametrize("through", ["creator", "child"])
@pytest.mark.parametrize("how", ["steer", "turn"])
def test_someone_elses_words_on_the_link_tell_the_listeners(state, monkeypatch, through, how):
    from kiro_crew.dashboard import deny_override

    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: False)
    assert chat_yolo.live(_key(child))
    heard: list[bool] = []
    chat_yolo.add_change_listener(lambda: heard.append(chat_yolo.live(_key(child))))

    reached = creator if through == "creator" else child
    if how == "steer":
        deny_override.note_steer(reached, loop_wake=False, outside_text=True)
    else:
        deny_override.note_turn_opener(reached, "app", False, outside_text=True)

    assert heard and not any(heard)  # what stops a job only the link approved


def test_a_grant_that_ends_while_a_borrowing_chat_closes_is_still_revoked(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)
    chat_handlers.sync_session_policies(state)
    writes = state.sessions.set_approval_policy
    writes.reset_mock()

    del state._slots[child.key]  # popped, its archive still saving
    chat_yolo.end(_key(creator))
    chat_handlers.sync_session_policies(state)
    assert chat_yolo.ended_unsynced(_key(child)), "the absent chat's auto stays refused"

    yolo_lineage.note_close_ended(state, child.key, child, True)

    assert call(_key(child), "") in writes.call_args_list
    assert _key(child) not in chat_yolo.take_unsynced()
