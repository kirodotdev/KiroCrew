"""A superseded steer's mark and the newest-rows window of ``GET .../items``.

The newest page of a chat is read from its newest rows first (``_window_items``).
Every page a window gives must be the page the whole read gives, also when a hidden
mark (a superseded steer row) and a listed item share one id. Small windows stand in
for the real sizes (``_WINDOW_ROWS``), so no chat needs thousands of rows.
"""

from __future__ import annotations

import random
from typing import Any

import pytest
from test_crew_api_chat_items import _msg, _read, world  # noqa: F401

from kiro_crew.dashboard import crew_api_chat_items as items_mod


def _filler(n: int) -> list[dict[str, Any]]:
    return [
        _msg("user", f"q{n}", f"m-{1000 + 2 * n}"),
        _msg("assistant", f"a{n}", f"m-{1001 + 2 * n}"),
    ]


def _steer(n: int, mid: str) -> list[dict[str, Any]]:
    """A turn a steer *mid* was sent into, and the turn its text then ran as."""
    again = f"m-{3000 + n}"
    return [
        _msg("user", f"hold{n}", f"m-{4000 + n}"),
        _msg("user", f"s{n}", mid, steer=True, steerState="superseded", supersededBy=again),
        _msg("assistant", f"held{n}", f"m-{5000 + n}"),
        _msg("user", f"s{n}", again),
        _msg("assistant", f"ran{n}", f"m-{6000 + n}"),
    ]


def _reuse(mid: str) -> list[dict[str, Any]]:
    """A later send that reused the steer's *mid*: a listed item with the mark's id."""
    return [_msg("user", "later", mid), _msg("assistant", "ok", "m-7000")]


def _chat(mark: str, listed: str) -> list[dict[str, Any]]:
    """Ten turns, the steer's mark in the newest rows or not, and the listed item that
    shares its id in the newest rows, in the oldest ones, or nowhere."""
    rows: list[dict[str, Any]] = []
    for n in range(10):
        if n == 3 and listed == "out":
            rows += _reuse("m-90")
        if (n == 1 and mark == "out") or (n == 9 and mark == "in"):
            rows += _steer(n, "m-90")
        rows += _filler(n)
    return rows + (_reuse("m-90") if listed == "in" else [])


@pytest.fixture
def windowed(world, monkeypatch):  # noqa: F811
    """``world`` whose newest rows are its slot's own rows, so a window can be tried."""

    async def newest(state: Any, slot: Any, want: int) -> Any:
        rows = world.slots["c1"].messages
        return rows[-want:], len(rows) <= want

    async def loaded(slot: Any) -> None:
        return None

    monkeypatch.setattr(items_mod, "_newest_rows", newest)
    monkeypatch.setattr("kiro_crew.dashboard.state.load_window_off_loop", loaded)
    return world


async def _walk(world, query: str) -> list[dict[str, Any]]:  # noqa: F811
    """Every page from the first, following ``last_id``; at most one page per item."""
    pages, after = [], None
    for _ in range(len(world.slots["c1"].messages) + 2):
        status, page = await _read(world, world.chat, query + (f"&after={after}" if after else ""))
        assert status == 200, page
        pages.append(page)
        if not page["has_more"]:
            return pages
        after = page["last_id"]
    raise AssertionError("the pages never ended")


async def _same_as_whole(world, monkeypatch, query: str) -> None:  # noqa: F811
    got = await _walk(world, query)
    ids = [item["id"] for page in got for item in page["data"]]
    assert len(ids) == len(set(ids))

    async def none(*_args: Any, **_kw: Any) -> None:
        return None

    with monkeypatch.context() as m:
        m.setattr(items_mod, "_window_items", none)
        assert got == await _walk(world, query)


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", ["in", "out"])
@pytest.mark.parametrize("listed", ["in", "out", "none"])
@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("limit", ["&limit=1", ""])
@pytest.mark.parametrize("tiers", [(8,), (12,), (4, 12)])
async def test_a_window_pages_as_the_whole_read(
    windowed, monkeypatch, mark, listed, order, limit, tiers
) -> None:
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", tiers)
    windowed.slots["c1"].messages = _chat(mark, listed)
    await _same_as_whole(windowed, monkeypatch, f"order={order}{limit}")


@pytest.mark.asyncio
async def test_random_chats_page_as_the_whole_read(windowed, monkeypatch) -> None:
    # Two listed items with one id repeat pages on the whole read too, so every
    # reused mid here belongs to a mark.
    rng = random.Random(58477)
    for case in range(40):
        rows: list[dict[str, Any]] = []
        marks: list[str] = []
        for n in range(rng.randint(2, 12)):
            if rng.random() < 0.3:
                marks.append(f"m-{800 + n}")
                rows += _steer(n, marks[-1])
            elif marks and rng.random() < 0.3:
                rows += [
                    _msg("user", f"r{n}", marks.pop()),
                    _msg("assistant", f"o{n}", f"m-{7100 + n}"),
                ]
            else:
                rows += _filler(n)
        monkeypatch.setattr(items_mod, "_WINDOW_ROWS", tuple(sorted(rng.sample(range(2, 30), 2))))
        windowed.slots["c1"].messages = rows
        await _same_as_whole(windowed, monkeypatch, f"order=desc&limit={rng.randint(1, 3)}")
