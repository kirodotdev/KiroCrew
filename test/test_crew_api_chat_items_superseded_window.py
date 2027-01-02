"""A superseded steer's mark and the newest-rows window of ``GET .../items``.

The newest page of a chat is read from its newest rows first (``_window_items``).
Every page a window gives must be the page the whole read gives, also when a hidden
mark (a superseded steer row) and a listed item share one id. Small windows stand in
for the real sizes (``_WINDOW_ROWS``), so no chat needs thousands of rows.
"""

from __future__ import annotations

import itertools
import random
from typing import Any

import pytest
from test_crew_api_chat_items import _close, _msg, _open, _read, world  # noqa: F401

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


def _orphan(n: int) -> list[dict[str, Any]]:
    """A turn a steer was sent into, copied by a fork made above the successor it names."""
    return [
        _msg("user", f"hold{n}", f"m-{4000 + n}"),
        _msg(
            "user",
            f"s{n}",
            f"m-{8000 + n}",
            steer=True,
            steerState="superseded",
            supersededBy="m-gone",
        ),
        _msg("assistant", f"held{n}", f"m-{5000 + n}"),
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

    async def newest(state: Any, slot: Any, want: int, **_: Any) -> Any:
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
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_random_chats_page_as_the_whole_read(windowed, monkeypatch, order) -> None:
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
            elif rng.random() < 0.15:
                rows += _orphan(n)
            elif marks and rng.random() < 0.3:
                rows += [
                    _msg("user", f"r{n}", marks.pop()),
                    _msg("assistant", f"o{n}", f"m-{7100 + n}"),
                ]
            else:
                rows += _filler(n)
        monkeypatch.setattr(items_mod, "_WINDOW_ROWS", tuple(sorted(rng.sample(range(2, 30), 2))))
        windowed.slots["c1"].messages = rows
        await _same_as_whole(windowed, monkeypatch, f"order={order}&limit={rng.randint(1, 3)}")


@pytest.mark.asyncio
async def test_a_forks_steer_without_its_successor_does_not_widen_a_newest_page(
    windowed, monkeypatch
) -> None:
    # Whether a steer is hidden depends on the rows after it only, which every newest
    # window holding it holds: a steer a fork cut from its successor shows in both.
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", (8,))
    windowed.slots["c1"].messages = [row for n in range(0, 20) for row in _filler(n)] + (
        _orphan(20) + _filler(21)
    )
    wants: list[int] = []
    window = items_mod._newest_rows

    async def counted(*args: Any, **kw: Any) -> Any:
        wants.append(args[2])
        return await window(*args, **kw)

    monkeypatch.setattr(items_mod, "_newest_rows", counted)
    status, page = await _read(windowed, windowed.chat, "limit=3")
    assert status == 200 and page["has_more"]
    assert wants == [8]
    await _same_as_whole(windowed, monkeypatch, "order=desc&limit=3")


def _arranged(kinds: str) -> list[dict[str, Any]]:
    """A chat of one turn per letter: F a plain turn, S a steer and its successor in the
    next turn, D a steer whose successor runs one turn later, N a steer whose successor
    runs after another steer's turn, O a fork's steer whose successor was never copied,
    L a superseded steer that names no successor."""
    rows: list[dict[str, Any]] = []
    for n, kind in enumerate(kinds):
        steer = _steer(n, f"m-{800 + n}")
        inner = _steer(50 + n, f"m-{850 + n}")
        rows += {
            "F": _filler(n),
            "S": steer,
            "D": steer[:3] + _filler(50 + n) + steer[3:],
            "N": steer[:3] + inner[:3] + steer[3:] + inner[3:],
            "O": _orphan(n),
            "L": [_msg("user", f"s{n}", f"m-{8000 + n}", steer=True, steerState="superseded")]
            + _filler(n)[1:],
        }[kind]
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("tiers", [(2,), (3,), (5,), (2, 7), (4, 9)])
@pytest.mark.parametrize("first", list("FSDNOL"))
async def test_every_small_chat_pages_as_the_whole_read(
    windowed, monkeypatch, order, tiers, first
) -> None:
    # Every arrangement of up to three turns: the pages put together are the whole read's
    # items, none missing and none twice.
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", tiers)
    for size in range(3):
        for kinds in itertools.product("FSDNOL", repeat=size):
            windowed.slots["c1"].messages = _arranged(first + "".join(kinds))
            for limit in (1, 2):
                await _same_as_whole(windowed, monkeypatch, f"order={order}&limit={limit}")


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("tiers", [(2,), (3,), (5,), (2, 7), (4, 9)])
@pytest.mark.parametrize("opens", ["plain", "successor", "no mid", "missing"])
async def test_every_small_chat_with_a_running_turn_pages_as_the_whole_read(
    windowed, monkeypatch, order, tiers, opens
) -> None:
    # The running turn's rows are left out of both reads; its opening row may be the
    # successor of the steer before it, or have no mid, when the whole read is busy.
    monkeypatch.setattr(items_mod, "_WINDOW_ROWS", tiers)
    slot = windowed.slots["c1"]
    steer = _steer(90, "m-890")
    running = {
        "plain": [_msg("user", "next", "m-run")],
        "successor": steer[:4],
        "no mid": [_msg("user", "next", "m-run")],
        "missing": [_msg("user", "next", "m-run")],
    }[opens] + [_msg("assistant", "partial", "m-run2")]
    mid = {
        "plain": "m-run",
        "successor": "m-3090",
        "no mid": "",
        "missing": "m-absent",
    }[opens]
    busy = opens in ("no mid", "missing")
    for size in range(3):
        for kinds in itertools.product("FSDNOL", repeat=size):
            slot.messages = _arranged("".join(kinds)) + running
            _open(windowed, slot, 7, mid)
            for limit in (1, 2):
                if not busy:
                    await _same_as_whole(windowed, monkeypatch, f"order={order}&limit={limit}")
                else:
                    query = f"order={order}&limit={limit}"
                    status, _page = await _read(windowed, windowed.chat, query)
                    assert status == 409, (kinds, query)
            _close(windowed, slot, 7)
