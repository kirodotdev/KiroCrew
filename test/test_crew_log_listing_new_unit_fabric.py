"""A strict slot listing that meets a session just being created, with the fabric on.

``create`` makes a unit's directory and publishes the header in it as a second step. A
listing that reads the directory in between cannot prove the unit, and its strict caller's
check then finds a header there. Nothing is wrong with the store: the listing is taken again.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_crew_log_slot_index_listing_cache import (  # noqa: F401 -- fixtures register by import
    _create,
    _forget_the_map,
    _root,
    clock,
    listings,
)

from kiro_crew import work_ledger
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.crew_log import late_writes, projection, store, store_units


def _being_created(unit_id: str, slot: str) -> "Callable[[], None]":
    """A unit as ``create`` leaves it before its second step; the answer is that step."""
    _create(unit_id, slot)
    header = _root() / store_units._store_name(unit_id) / "log.jsonl"
    unpublished = header.with_name("unpublished")
    rename_with_retry(header, unpublished)
    return lambda: rename_with_retry(unpublished, header)


def _unprovable(name: str) -> None:
    """A unit that holds content and whose header reads and proves nothing."""
    (_root() / name).mkdir()
    (_root() / name / "log.jsonl").write_text("not a header\n", encoding="utf-8")


@pytest.fixture
def at_the_check(monkeypatch: pytest.MonkeyPatch) -> "list[Callable[[], None]]":
    """What happens between a listing and its strict caller's check of it, a step a check."""
    steps: "list[Callable[[], None]]" = []
    check = store_units._refuse_unprovable_unit

    def checking(*args: Any, **kwargs: Any) -> None:
        if steps:
            steps.pop(0)()
        check(*args, **kwargs)

    monkeypatch.setattr(store, "_refuse_unprovable_unit", checking)
    return steps


def test_a_record_is_not_refused_for_another_chat_that_just_opened(
    fabric_off_and_on: bool, at_the_check: "list[Callable[[], None]]"
) -> None:
    _create("acp-board", "chat-board")
    at_the_check.append(_being_created("acp-new", "chat-new"))
    _forget_the_map()

    if fabric_off_and_on:
        assert late_writes.carrier_after("chat-board", "acp-board", "work") == ""
    else:
        with pytest.raises(late_writes.CarrierUnreadable):
            late_writes.carrier_after("chat-board", "acp-board", "work")


def test_a_rebuild_need_not_run_again_for_another_chat_that_just_opened(
    fabric_off_and_on: bool, at_the_check: "list[Callable[[], None]]"
) -> None:
    _create("acp-board", "chat-board")
    created = {"slot": "chat-board", "actor": "conductor", "by": "chat-board", "action": "create"}
    projection.open_session_log("acp-board").append(
        "work/recorded", {**created, "item_id": "it_00000001", "title": "one"}, src="gateway"
    )
    at_the_check.append(_being_created("acp-new", "chat-new"))
    _forget_the_map()

    if fabric_off_and_on:
        assert work_ledger.rebuild_from_projection("chat-board")["items"] == 1
    else:
        with pytest.raises(work_ledger.WorkLedgerError, match="rebuild again"):
            work_ledger.rebuild_from_projection("chat-board")


def test_each_session_published_meanwhile_is_listed_and_costs_one_listing(
    runtime_fabric_on: None,
    at_the_check: "list[Callable[[], None]]",
    listings: "list[str]",  # noqa: F811
) -> None:
    _create("acp-here", "chat-here")
    _unprovable("acp-stray-0")  # a held listing leaves it out, in every round
    at_the_check += [_being_created(f"acp-new-{n}", f"chat-new-{n}") for n in range(3)]
    _forget_the_map()
    listings.clear()

    with store.held_listing() as by_slot:
        assert by_slot == {
            "chat-here": ("acp-here",),
            **{f"chat-new-{n}": (f"acp-new-{n}",) for n in range(3)},
        }

    assert at_the_check == []
    assert len(listings) == 4


def test_a_session_being_removed_is_refused_as_before(
    fabric_off_and_on: bool,
    listings: "list[str]",  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its header is not there at the second look."""
    _create("acp-here", "chat-here")
    _unprovable("acp-going-0")
    _forget_the_map()
    listings.clear()
    real = store_units._unit_segments

    def removed_meanwhile(directory: Path) -> Any:
        found = real(directory)
        shutil.rmtree(directory, ignore_errors=True)
        return found

    monkeypatch.setattr(store, "_unit_segments", removed_meanwhile)

    with pytest.raises(store.ListedUnitUnreadable):
        store.session_units_by_slot(strict=True)

    assert len(listings) == 1
