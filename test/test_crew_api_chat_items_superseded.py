"""``GET /v1/crew/chats/{chat_id}/items`` shows a requeued steer's text once.

A steer the running turn never confirmed runs as a turn of its own, which writes a
fresh row with the same text; the old row is then ``superseded``
(``superseded_steer_rows``). The dashboard draws the text once, and so do the items,
while a cursor that named the old row still reads on without losing or repeating an
item.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_crew_api_chat_items import _msg, _read, _texts, _valid, world  # noqa: F401

from kiro_crew import session_summary


def _held_turn() -> list[dict[str, Any]]:
    """A turn a steer was sent into while it ran, before the turn ended."""
    return [
        _msg("user", "hold", "m-10"),
        _msg("assistant", "chunk 0", "m-11"),
        _msg("user", "also this", "m-12", steer=True, steerState="requeued"),
        _msg("assistant", "chunks 1 to 5", "m-13"),
    ]


def _requeued_ran() -> list[dict[str, Any]]:
    """The same chat once the steer ran as its own turn and superseded its old row."""
    rows = _held_turn()
    rows[2]["meta"].update(steerState="superseded", supersededBy="m-14")
    return [*rows, _msg("user", "also this", "m-14"), _msg("assistant", "pong", "m-15")]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_a_requeued_steer_is_listed_once(world, order) -> None:  # noqa: F811
    world.slots["c1"].messages = _requeued_ran()
    status, body = await _read(world, world.chat, f"order={order}")
    assert status == 200
    _valid(body)
    texts = ["hold", "chunk 0", "chunks 1 to 5", "also this", "pong"]
    assert _texts(body) == (texts if order == "asc" else texts[::-1])


@pytest.mark.asyncio
async def test_a_superseded_row_with_no_successor_is_still_listed(world) -> None:  # noqa: F811
    rows = _held_turn()
    rows[2]["meta"].update(steerState="superseded", supersededBy="m-14")
    world.slots["c1"].messages = rows
    _, body = await _read(world, world.chat, "order=asc")
    assert _texts(body) == ["hold", "chunk 0", "also this", "chunks 1 to 5"]


@pytest.mark.asyncio
async def test_the_same_text_sent_twice_is_two_items(world) -> None:  # noqa: F811
    world.slots["c1"].messages = [
        _msg("user", "again", "m-20"),
        _msg("assistant", "one", "m-21"),
        _msg("user", "again", "m-22"),
        _msg("assistant", "two", "m-23"),
    ]
    _, body = await _read(world, world.chat, "order=asc")
    assert _texts(body) == ["again", "one", "again", "two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_a_cursor_on_the_old_row_reads_on(world, order) -> None:  # noqa: F811
    world.slots["c1"].messages = _held_turn()
    _, before = await _read(world, world.chat, f"order={order}")
    (old,) = [
        i["id"]
        for i in before["data"]
        if i.get("role") == "user" and i["content"][0]["text"] == "also this"
    ]
    world.slots["c1"].messages = _requeued_ran()
    _, whole = await _read(world, world.chat, f"order={order}")
    # The page that ended on the old row read on from the item after it.
    ids = [i["id"] for i in before["data"]]
    following = ids[ids.index(old) + 1]
    status, page = await _read(world, world.chat, f"order={order}&after={old}")
    assert status == 200
    shown = [i["id"] for i in whole["data"]]
    assert page["data"] == whole["data"][shown.index(following) :]


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["asc", "desc"])
async def test_pages_of_one_join_to_the_whole_list(world, order) -> None:  # noqa: F811
    world.slots["c1"].messages = _requeued_ran()
    _, whole = await _read(world, world.chat, f"order={order}")
    joined, after = [], None
    while True:
        query = f"order={order}&limit=1" + (f"&after={after}" if after else "")
        status, page = await _read(world, world.chat, query)
        assert status == 200 and len(page["data"]) == 1
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    assert joined == whole["data"]


def _cursor_cases() -> dict[str, list[dict[str, Any]]]:
    """Chats whose pages end on each kind of cursor: a listed item, a mark only, a mark
    and a listed item that share an id (a later send reused the steer's mid), and two
    listed items that share one. shortcut: ``twins`` ends on its second copy, because
    an item after it repeats pages: the shared pager resumes after the first copy."""
    reused = [*_requeued_ran(), _msg("user", "later", "m-12"), _msg("assistant", "ok", "m-16")]
    twins = [_msg("user", "a", "m-30"), _msg("assistant", "b", "m-31"), _msg("user", "c", "m-30")]
    return {"listed": _held_turn(), "mark": _requeued_ran(), "both": reused, "twins": twins}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["listed", "mark", "both", "twins"])
@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("limit", ["&limit=1", ""])
async def test_every_cursor_reads_on_once(world, case, order, limit) -> None:  # noqa: F811
    world.slots["c1"].messages = _cursor_cases()[case]
    _, whole = await _read(world, world.chat, f"order={order}")
    joined, after = [], None
    for _ in range(len(whole["data"]) + 1):
        query = f"order={order}{limit}" + (f"&after={after}" if after else "")
        status, page = await _read(world, world.chat, query)
        assert status == 200
        joined += page["data"]
        if not page["has_more"]:
            break
        after = page["last_id"]
    assert joined == whole["data"]


@pytest.mark.asyncio
async def test_a_cursor_of_no_item_is_refused(world) -> None:  # noqa: F811
    world.slots["c1"].messages = _requeued_ran()
    status, _ = await _read(world, world.chat, "order=asc&after=msg_none")
    assert status == 400


def test_the_summary_and_the_items_read_one_rule() -> None:
    from kiro_crew.superseded_steer_rows import hidden_superseded_steers

    assert session_summary._hidden_superseded_steers is hidden_superseded_steers
    assert hidden_superseded_steers(_requeued_ran()) == {2}
