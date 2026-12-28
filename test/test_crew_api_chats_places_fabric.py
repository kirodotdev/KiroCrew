"""With the runtime fabric on, a chat list longer than ``PLACES_MAX`` keeps each chat's
place.

``crew_api_chats._served_places`` holds where the list last served each chat, so a
pager's ``after`` still works once that chat has closed. Main bounds it at
``PLACES_MAX``, twice main's live-chat cap, so a closed chat's place outlives a whole
list of newer chats. On, the live-chat cap is lifted and one list can hold more chats
than that bound: ``crew_api_chats_fabric.remember`` bounds the map by twice the list
served instead, and an empty page trims nothing.
"""

from __future__ import annotations

import pytest
from test_crew_api_chats import _close, _id_of, _list, _request, _row, _slot, world  # noqa: F401

from kiro_crew.dashboard import crew_api_chats as chats

#: More live chats than main's place bound holds.
_OVER = chats.PLACES_MAX + 200


def _created(i: int) -> str:
    return f"2026-12-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00"


def _many(world, n: int) -> None:  # noqa: F811
    world.rows = [_row(f"c{i}", 0, created=_created(i)) for i in range(n)]
    world.slots = {row["key"]: _slot() for row in world.rows}


async def _page_after_a_closed_chat_and_a_whole_list(world) -> tuple[int, dict]:  # noqa: F811
    """Reader A pages two chats, its last chat closes, reader B lists every chat once,
    then A asks for the page after its last chat."""
    _many(world, _OVER)
    status, first, _ = await _list(_request(world, "order=asc&limit=2"))
    assert status == 200 and first["has_more"] and first["last_id"] == _id_of("c1")
    _close(world, "c1")
    status, whole, _ = await _list(_request(world, "order=asc"))
    assert status == 200 and len(whole["data"]) == _OVER - 1
    status, second, _ = await _list(_request(world, f"order=asc&limit=2&after={_id_of('c1')}"))
    return status, second


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.asyncio
async def test_a_pager_keeps_its_place_past_a_whole_list_longer_than_places_max(
    world,  # noqa: F811
) -> None:
    status, second = await _page_after_a_closed_chat_and_a_whole_list(world)
    assert status == 200, second
    assert [row["id"] for row in second["data"]] == [_id_of("c2"), _id_of("c3")]
    assert len(chats._served_places) == _OVER


@pytest.mark.asyncio
async def test_off_the_place_map_keeps_mains_bound(world, monkeypatch) -> None:  # noqa: F811
    # Off by name, so the switch-on lane's plugin does not turn this pin on.
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    _many(world, _OVER)
    status, whole, _ = await _list(_request(world, "order=asc"))
    assert status == 200 and len(whole["data"]) == _OVER
    assert len(chats._served_places) == chats.PLACES_MAX


def _places(n: int) -> dict[str, tuple[int, str]]:
    return {f"chat_{i:06d}": (i, f"chat_{i:06d}") for i in range(n)}


def _served(i: int) -> dict[str, object]:
    return {"id": f"new_{i:06d}", "created_at": 10_000_000 + i}


def test_an_empty_page_trims_no_place() -> None:
    from kiro_crew.dashboard import crew_api_chats_fabric

    places = _places(3 * chats.PLACES_MAX)
    crew_api_chats_fabric.remember(places, [], 0)
    assert len(places) == 3 * chats.PLACES_MAX


@pytest.mark.parametrize(
    ("held", "listed", "kept"),
    [
        (chats.PLACES_MAX, 1, chats.PLACES_MAX),
        (2 * chats.PLACES_MAX, chats.PLACES_MAX, 2 * chats.PLACES_MAX),
        (3 * chats.PLACES_MAX, 1, 3 * chats.PLACES_MAX),
    ],
    ids=["mains-bound", "twice-the-list", "a-shorter-list-shrinks-nothing"],
)
def test_the_map_keeps_twice_the_longest_list_served_and_at_least_mains_bound(
    held: int, listed: int, kept: int
) -> None:
    from kiro_crew.dashboard import crew_api_chats_fabric

    places = _places(held)
    page = [_served(0)]
    crew_api_chats_fabric.remember(places, page, listed)
    assert len(places) == kept
    # The least recently served go first, and the page just served is the newest.
    assert next(reversed(places)) == "new_000000"
    assert f"chat_{held - 1:06d}" in places


def test_a_chat_the_restore_still_brings_back_counts_as_its_published_slot_will(
    monkeypatch, runtime_fabric_on
) -> None:
    from types import SimpleNamespace

    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    monkeypatch.setattr(
        sel, "slots_counted_by_main", lambda slots: {k: s for k, s in slots.items() if "main" in k}
    )
    keys = ("main-1", "main-2", "kas-1", "kas-2")
    monkeypatch.setattr(
        owed_tabs, "coming", lambda owner: tuple(k for k in keys if k not in owner._slots)
    )
    monkeypatch.setattr(owed_tabs, "coming_count", lambda owner: len(owed_tabs.coming(owner)))
    owner = SimpleNamespace(_slots={}, _slots_under_construction=set())
    counted = [SlotRegistry.live_slot_count(owner)]
    for key in keys:
        owner._slots[key] = object()
        counted.append(SlotRegistry.live_slot_count(owner))
    assert counted == [2] * 5


def test_an_unpublished_reservation_counts_as_its_published_slot_will(
    monkeypatch, runtime_fabric_on
) -> None:
    """An import takes its slot out of the table for its save: the live count must not move."""
    from types import SimpleNamespace

    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    monkeypatch.setattr(
        sel, "slots_counted_by_main", lambda slots: {k: s for k, s in slots.items() if "main" in k}
    )
    slots = {"main-1": object(), "kas-1": object()}
    for building in ({"kas-1"}, {"main-1"}, {"kas-1", "main-1"}):
        owner = SimpleNamespace(_slots=dict(slots), _slots_under_construction=building)
        published = SlotRegistry.live_slot_count(owner)
        for key in building:
            del owner._slots[key]
        assert SlotRegistry.live_slot_count(owner) == published == 1
