"""A restore seed that runs before the session tree is seeded still queues the open sessions.

``seed_open_sessions`` is the one event that queues a card for a restored session. On a
fresh gateway the session tree is often not seeded yet when it runs, and ``is_root_session``
then answers "not root yet" and asks for a seed. Nothing called ``seed_open_sessions`` again
once that seed landed, so every restored root session stayed without a card until a new
event of its own arrived. Counted here: entries queued and model calls made, never time.
"""

import asyncio

import pytest
from dynamic_dashboard_cards_helpers import _seeded_session_tree  # noqa: F401
from dynamic_dashboard_cards_helpers import lifecycle_fixture  # noqa: F401
from dynamic_dashboard_cards_helpers import _worker_done

from kiro_crew.crew_log import bus
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def _drop_the_owed_seed(lifecycle):
    """A case that fails before its shutdown must not leave a bus subscriber behind."""
    yield
    owed = getattr(lifecycle[0], "_owed_seed", None)
    if owed is not None:
        owed.drop()


def _wire(lifecycle, monkeypatch):
    """The card service on an UNSEEDED tree, with the model and the seed asks counted."""
    from kiro_crew.crew_log import session_tree_projection
    from kiro_crew.dashboard import card_lifecycle

    service, slot, state = lifecycle
    calls: list[str] = []

    async def generate(*args, **kwargs):
        calls.append(kwargs["crew_log_session_key"])
        return '{"html":"<p>restored session</p>","data":{}}'

    monkeypatch.setattr(card_lifecycle, "run_bg_oneliner", generate)
    asks: list = []
    monkeypatch.setattr(
        card_lifecycle, "_ask_for_lineage_seed", lambda roster=None: asks.append(roster)
    )
    # A fresh gateway: the tree has not been folded yet when the restore seed runs.
    session_tree_projection.reset_for_tests()
    assert not session_tree_projection.projection().seeded_for_current_store
    return service, slot, state, calls, asks


def _land_the_tree_seed() -> None:
    """What the dashboard's own seeder does when its seed lands: fold, then announce."""
    from kiro_crew.crew_log import session_tree_projection

    session_tree_projection.projection().ensure_seeded()


async def _after_queued_hops() -> None:
    """Return once every callback already handed to the loop has run (FIFO)."""
    done = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(done.set_result, None)
    await done


@pytest.mark.asyncio
async def test_a_restore_seed_before_the_tree_is_seeded_still_queues_the_session(
    lifecycle, monkeypatch
):
    service, slot, state, calls, asks = _wire(lifecycle, monkeypatch)
    listeners = bus.subscriber_count(bus.TREE_ADVANCED)
    service.seed_open_sessions()
    # A second seed while the first is owed shares its one subscription.
    service.seed_open_sessions()
    await _after_queued_hops()
    assert service.publisher.entries == {}, "queued on a tree the root test cannot read"
    assert len(asks) == 2

    await asyncio.to_thread(_land_the_tree_seed)
    await async_wait_until(
        lambda: slot.key in service.publisher.entries,
        describe=lambda: f"restored root session never queued for a card (asks: {len(asks)})",
    )
    await _worker_done(service)
    assert calls == ["dashboard:one"]
    assert (await service.read(slot))["status"] == "published"
    assert not service._owed_seed.owed
    assert bus.subscriber_count(bus.TREE_ADVANCED) == listeners
    await service.shutdown()


@pytest.mark.asyncio
async def test_a_live_event_that_queued_first_is_not_queued_again(lifecycle, monkeypatch):
    service, slot, state, calls, asks = _wire(lifecycle, monkeypatch)
    service.seed_open_sessions()
    _land_the_tree_seed()
    # The tree is readable now, so a live event queues before the owed seed's hop runs.
    service.notify(slot, "user")
    await _after_queued_hops()

    assert service.publisher.entries[slot.key].reason == "user"
    assert not service._owed_seed.owed
    await _worker_done(service)
    assert calls == ["dashboard:one"]
    await service.shutdown()


@pytest.mark.asyncio
async def test_a_given_up_tree_seed_keeps_the_seed_owed(lifecycle, monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    service, slot, state, calls, asks = _wire(lifecycle, monkeypatch)
    given_up = {"now": True}
    monkeypatch.setattr(
        session_tree_projection.SessionTreeProjection,
        "seed_given_up",
        property(lambda self: given_up["now"]),
    )
    service.seed_open_sessions()
    await asyncio.to_thread(_land_the_tree_seed)
    await _after_queued_hops()
    # A failed seed's empty stand-in calls every session a root: nothing is queued on it.
    assert service.publisher.entries == {}
    assert service._owed_seed.owed

    given_up["now"] = False
    session_tree_projection.projection()._announce()
    await async_wait_until(
        lambda: slot.key in service.publisher.entries,
        describe=lambda: "the retried seed never queued the restored session",
    )
    await service.shutdown()


@pytest.mark.asyncio
async def test_a_seed_disabled_while_it_is_owed_queues_nothing(lifecycle, monkeypatch):
    from types import SimpleNamespace

    class Owner:
        sessions = SimpleNamespace(mapped_sid=lambda key: f"sid-{key}")

        def spend_slot_by_session(self):
            return ["one"]

    service, slot, state, calls, asks = _wire(lifecycle, monkeypatch)
    # The real state's own bound method, whose owner holds the session registry.
    state.spend_slot_by_session = Owner().spend_slot_by_session
    listeners = bus.subscriber_count(bus.TREE_ADVANCED)
    service.seed_open_sessions()
    service.seed_open_sessions()
    # Two owed seeds share one subscription, and each ask carries the live roster.
    assert bus.subscriber_count(bus.TREE_ADVANCED) == listeners + 1
    assert [roster() for roster in asks] == [("sid-one",), ("sid-one",)]
    service.set_enabled(False)
    assert bus.subscriber_count(bus.TREE_ADVANCED) == listeners
    await asyncio.to_thread(_land_the_tree_seed)
    await _after_queued_hops()

    assert service.publisher.entries == {}
    assert calls == []
    await service.shutdown()


@pytest.mark.asyncio
async def test_an_unreadable_tree_seeds_at_once_without_waiting(lifecycle, monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    service, slot, state = lifecycle

    def unreadable():
        raise OSError("tree store unreadable")

    monkeypatch.setattr(session_tree_projection, "projection", unreadable)
    service.seed_open_sessions()

    assert not service._owed_seed.owed
    assert slot.key in service.publisher.entries
    await service.shutdown()
