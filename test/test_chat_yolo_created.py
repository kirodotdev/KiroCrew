"""A chat's own YOLO reaches the chats its agent created, and nothing else.

Driven through the real ``create_session``: the grant is read live from the creator,
so an end, an expiry and a mode picked in the created chat all apply at once.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_chat_yolo import _boot, _new_process, home  # noqa: F401 -- home is a fixture

from kiro_crew.dashboard import chat_yolo, effective_mode
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import yolo_lineage


def _install(state) -> None:
    """The reader the dashboard installs at boot."""
    chat_yolo.set_borrow_reader(lambda s, c: yolo_lineage.may_borrow(state, s, c))


@pytest.fixture
def state(tmp_path: Path, home: Path):  # noqa: F811
    made = _make_state(tmp_path)
    _boot()
    chat_yolo.set_available(True)
    _install(made)
    return made


def _create(state, caller, *, turn: bool = True):
    """``create_session`` from *caller*, by default with its turn running."""
    caller._turn_admission_reserved = turn
    caller._turn_mode_opener = turn
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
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
    creator._turn_admission_reserved = True
    creator._turn_mode_opener = False  # what a card's turn carries
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(creator)))
    creator._turn_admission_reserved = False
    _arm(creator)

    assert not _covered(state.get_slot(created["target"]))


def test_a_create_with_no_turn_running_records_nothing(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator, turn=False)
    _arm(creator)

    assert not _covered(child)


def test_no_call_is_covered_without_the_dashboards_reader(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)

    chat_yolo.set_borrow_reader(None)

    assert not chat_yolo.live(_key(child))


def test_who_created_whom_survives_a_restart(state):
    creator = _slot(state, "chat-1")
    child = _create(state, creator)
    _arm(creator)

    _new_process()
    _boot()
    _install(state)

    assert _covered(child)
