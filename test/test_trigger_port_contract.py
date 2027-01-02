"""One contract suite for listing and cancelling, run against every trigger port.

Each case runs once per factory in :data:`IMPLEMENTATIONS`: today the Scheduling port in
process (``scheduling.local_port.LocalScheduling``) and the Event port's one form
(``events.local.LocalEvents``). A later implementation joins by one more factory; no case is
copied.

The cases test only what both ports document for list and cancel. Where they differ today,
no case looks, and these stay to settle before a second implementation:

- Cancel scope. Scheduling's ``delete`` takes ``to`` and leaves another address's schedule
  alone; Event's ``delete`` takes only ``id`` and ends any row. That promise is Scheduling's
  alone (``test_scheduling_port.py``).
- Cancel's answer: ``bool`` (Scheduling) or ``None`` (Event). Not read here.
- Listing key: ``to`` (Scheduling), or the maker ``owner`` filtered by ``to`` (Event).
- An unknown ``after``: ``Refused(NOT_FOUND)`` (Scheduling), or the rows past it by id (Event).
- Row order (next time first, or by id) and row fields beyond ``id``: ids are compared as sets.
- Call style: Scheduling is ``async``, Event is not; the factories await as needed.
"""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.testing.clock import ManualClock

#: 2100-01-01 UTC: one-time schedules that never come due while a case runs.
LATER = 4_102_444_800
#: Ids in the shape Scheduling gives. More than the rows a case makes, so one is always free.
_CANDIDATE_IDS = ("ffffffff", "fffffffe", "fffffffd")


def _unknown_id(made: set[str]) -> str:
    """An id none of *made* has: an assigned id can be any of the candidates."""
    return next(candidate for candidate in _CANDIDATE_IDS if candidate not in made)


@dataclass
class Subject:
    """One implementation, seen only through what the cases need.

    *add* makes one row for an address with the implementation's own store (setup, not the
    port); *page* and *delete* are the port's list and cancel calls."""

    address: Callable[[str], str]
    add: Callable[[str], Awaitable[str]]
    page: Callable[[str, str | None], Awaitable[dict[str, Any]]]
    delete: Callable[[str, str], Awaitable[Any]]


Factory = Callable[..., contextlib.AbstractAsyncContextManager[Subject]]


@contextlib.asynccontextmanager
async def local_scheduling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, page_rows: int | None = None
) -> AsyncIterator[Subject]:
    from kiro_crew.channel_host import wake_receiver
    from kiro_crew.cron_service import model, schedule
    from kiro_crew.scheduling import api, chat_wakes
    from kiro_crew.scheduling.local_port import LocalScheduling

    clock = ManualClock()
    for module in (chat_wakes, wake_receiver, schedule, model):
        clock.install(monkeypatch, module)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    if page_rows is not None:
        monkeypatch.setattr(api, "PAGE_ROWS", page_rows)
    bell = SimpleNamespace(push=lambda note: None)
    state = SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell)
    wakes = wake_receiver.build(
        SimpleNamespace(dashboard_state=state), {"path": "wakes.db", "account": "crew"}
    )
    await wakes.start()
    port = LocalScheduling(wakes)
    made = itertools.count(1)

    def address(name: str) -> str:
        return chat_wakes.Conversation(name, f"dashboard_{name}", "2026-12-26T00:00:00").inbox

    async def add(to: str) -> str:
        chat = chat_wakes.conversation_in(to)
        assert chat is not None
        row = await wakes.schedule(chat, "row", {"at_ts": float(LATER + next(made))}, follows=True)
        return str(row["id"])

    async def page(to: str, after: str | None) -> dict[str, Any]:
        return await port.list_page(to=to, after=after)

    async def delete(to: str, id: str) -> Any:
        return await port.delete(to=to, id=id)

    try:
        yield Subject(address=address, add=add, page=page, delete=delete)
    finally:
        await wakes.stop()


@contextlib.asynccontextmanager
async def local_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, page_rows: int | None = None
) -> AsyncIterator[Subject]:
    from kiro_crew.events import local
    from kiro_crew.events.local import LocalEvents

    if page_rows is not None:
        monkeypatch.setattr(local, "PAGE_ROWS", page_rows)
    sender = SimpleNamespace(send=lambda *, address, event: {})
    events = LocalEvents(tmp_path / "events.db", sender, clock=ManualClock().time)
    owner = "chat-1"
    made = itertools.count(1)

    async def add(to: str) -> str:
        n = next(made)
        row = {
            "id": f"sub{n:04d}",
            "made_by": owner,
            "to": to,
            "source": {"kind": "resource", "server": "files", "uri": f"file:///{n}"},
        }
        return str(events.put(subscription=row)["id"])

    async def page(to: str, after: str | None) -> dict[str, Any]:
        return events.page(owner=owner, to=to, after=after)

    async def delete(to: str, id: str) -> Any:
        return events.delete(id=id)

    yield Subject(address=lambda name: f"inbox:{name}", add=add, page=page, delete=delete)


IMPLEMENTATIONS: list[Factory] = [local_scheduling, local_events]

pytestmark = pytest.mark.parametrize(
    "factory", IMPLEMENTATIONS, ids=[factory.__name__ for factory in IMPLEMENTATIONS]
)


def _ids(page: dict[str, Any]) -> list[str]:
    return [row["id"] for row in page["rows"]]


@pytest.mark.asyncio
async def test_an_address_with_no_rows_lists_nothing(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with factory(tmp_path, monkeypatch) as subject:
        await subject.add(subject.address("tab-1"))
        assert await subject.page(subject.address("tab-2"), None) == {"rows": [], "next": None}
        assert await subject.page("not an address", None) == {"rows": [], "next": None}


@pytest.mark.asyncio
async def test_rows_of_another_address_are_never_listed(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with factory(tmp_path, monkeypatch) as subject:
        mine, theirs = subject.address("tab-1"), subject.address("tab-2")
        made = {await subject.add(mine) for _ in range(2)}
        their_ids = {await subject.add(theirs) for _ in range(2)}
        assert set(_ids(await subject.page(mine, None))) == made
        assert set(_ids(await subject.page(theirs, None))) == their_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [2, 3])
async def test_up_to_a_page_of_rows_is_one_page_with_no_next(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    async with factory(tmp_path, monkeypatch, page_rows=3) as subject:
        to = subject.address("tab-1")
        made = [await subject.add(to) for _ in range(count)]
        page = await subject.page(to, None)
        assert page["next"] is None
        assert sorted(_ids(page)) == sorted(made)


@pytest.mark.asyncio
async def test_following_next_reads_each_row_once(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size, count = 2, 5
    async with factory(tmp_path, monkeypatch, page_rows=size) as subject:
        to, other = subject.address("tab-1"), subject.address("tab-2")
        made: set[str] = set()
        for _ in range(count):
            # Made in turn, so the other address's rows sit inside every later page in
            # either order (next time, or id): the scope holds past the first page too.
            made.add(await subject.add(to))
            await subject.add(other)
        read: list[str] = []
        pages, after = 0, None
        while True:
            # A next that never ends would read forever: stop past every page there can be.
            assert pages < count + 1, f"still paging after {pages} pages"
            page = await subject.page(to, after)
            pages += 1
            assert len(page["rows"]) <= size
            read.extend(_ids(page))
            after = page["next"]
            if after is None:
                break
        assert pages > 1
        assert len(read) == len(set(read)) and set(read) == made


@pytest.mark.asyncio
async def test_a_cancelled_row_is_no_longer_listed_and_the_others_are(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with factory(tmp_path, monkeypatch) as subject:
        to = subject.address("tab-1")
        first, gone, last = [await subject.add(to) for _ in range(3)]
        await subject.delete(to, gone)
        assert set(_ids(await subject.page(to, None))) == {first, last}


@pytest.mark.asyncio
async def test_cancelling_an_unknown_id_changes_nothing(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with factory(tmp_path, monkeypatch) as subject:
        to = subject.address("tab-1")
        made = {await subject.add(to) for _ in range(2)}
        await subject.delete(to, _unknown_id(made))
        assert set(_ids(await subject.page(to, None))) == made
