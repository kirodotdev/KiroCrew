"""A follow-up folded in while a WhatsApp reply writes a table keeps the table whole.

WhatsApp shows a pipe table as one labelled bullet per row (``flatten_pipe_tables``).
A fold's seal cut inside a table converted each half apart: the header above the
receipt and the rest as raw ``| a | b |`` rows with no column names. So the cut moves
to the table's first line and the whole table goes below the receipt.
"""

from __future__ import annotations

import pytest
from test_whatsapp_turn_renderer import make, settle

INTRO = "Here is what I found after reading the build log carefully.\n\n"
TABLE = "| test | result |\n|---|---|\n| alpha | passed |\n| beta | failed |\n| gamma | passed |\n"
FIRST_ROW = "| test | result |\n|---|---|\n| alpha | passed |\n"
OUTRO = "\nOnly beta needs a look: its fixture path changed."
REPLY = INTRO + TABLE + OUTRO
RECEIPT = "Got it, adding that to this reply."


async def _screen(fold_after: str, reply: str = REPLY, steps: tuple[str, ...] = ()) -> list[str]:
    """Stream *reply* to *fold_after*, fold, then to each of *steps*; the chat, top to bottom."""
    r, transport, client = make()
    shown: dict[str, str] = {}
    order: list[str] = []
    send = transport.send_message

    async def _send(jid: str, content: str) -> str:
        message_id = await send(jid, content)
        shown[message_id] = content
        order.append(message_id)
        return message_id

    async def _edit(jid: str, message_id: str, text: str) -> bool:
        shown[message_id] = text
        return True

    transport.send_message = transport.send_rendered = _send  # type: ignore[method-assign]
    client.edit_text = _edit  # type: ignore[method-assign]
    await r.on_turn_start()
    ends, above = [fold_after, *steps, reply], dict(shown)
    for index, end in enumerate(ends):
        assert reply.startswith(end)
        r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
        await r.on_text_chunk(end[len(ends[index - 1]) :] if index else end)
        await settle(r)
        if index and index < len(ends) - 1:  # nothing streamed after the fold goes above it
            assert all(len(shown[i]) <= len(above[i]) + 3 for i in above), (above, shown)
        if index == 0:
            assert order, "the first bubble opened before the follow-up"
            above = dict(shown)
            r.note_message_below()
            order.append("receipt")
            shown["receipt"] = RECEIPT
    await r.on_done("end_turn")
    return [shown[message_id] for message_id in order]


def _raw_rows(screen: list[str]) -> list[str]:
    return [line for text in screen for line in text.split("\n") if line.lstrip().startswith("|")]


TABLE_ROWS = [row.split("|")[1].strip() for row in TABLE.splitlines()[2:]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fold_after",
    [
        pytest.param(INTRO + "| test | res", id="mid-header"),
        pytest.param(INTRO + "| test | result |", id="end-of-header"),
        pytest.param(INTRO + "| test | result |\n|---|---|\n", id="after-header"),
        pytest.param(INTRO + FIRST_ROW, id="after-a-row"),
        pytest.param(INTRO + FIRST_ROW + "| beta | fa", id="mid-row"),
    ],
)
async def test_a_fold_inside_a_table_keeps_the_table_whole_below(fold_after: str) -> None:
    screen = await _screen(fold_after)
    assert _raw_rows(screen) == [], screen
    below = "\n".join(screen[screen.index(RECEIPT) + 1 :])
    assert all(f"*test:* {name}" in below for name in TABLE_ROWS), screen
    assert "Only beta needs a look" in below, screen
    assert screen[0].startswith("Here is what I found") and "test:" not in screen[0], screen


@pytest.mark.asyncio
async def test_a_fold_after_the_table_ended_keeps_it_above() -> None:
    """Unchanged: the table finished before the fold, so it stays sealed above."""
    screen = await _screen(INTRO + TABLE + "\nOnly beta ")
    assert _raw_rows(screen) == [], screen
    receipt = screen.index(RECEIPT)
    above = "\n".join(screen[:receipt])
    assert all(f"*test:* {name}" in above for name in TABLE_ROWS), screen
    assert "needs a look" in "\n".join(screen[receipt + 1 :]), screen


@pytest.mark.asyncio
async def test_a_fold_in_prose_before_a_table_is_unchanged() -> None:
    """Unchanged: a fold in the prose seals the prose; the table streams below."""
    lead = "The results of the last run, one row per test, are in this table:\n\n"
    reply = INTRO + lead + TABLE + OUTRO
    screen = await _screen(INTRO + "The results of the last run, one row ", reply=reply)
    receipt = screen.index(RECEIPT)
    assert screen[:receipt] == [INTRO + "The results of the last run, one row..."], screen
    assert _raw_rows(screen) == [], screen
    assert all(f"*test:* {name}" in screen[receipt + 1] for name in TABLE_ROWS), screen


@pytest.mark.asyncio
async def test_a_reply_ending_in_a_table_with_the_fold_at_its_end_sends_nothing_more() -> None:
    """Unchanged: a fold after the last row, with nothing after it, adds no message."""
    reply = INTRO + TABLE.rstrip("\n")
    screen = await _screen(reply, reply=reply)
    assert screen[-1] == RECEIPT, screen
    assert _raw_rows(screen) == [], screen


@pytest.mark.asyncio
async def test_prose_that_opens_with_a_pipe_is_not_a_table() -> None:
    """Unchanged: with no separator row the line is prose, cut at the word."""
    reply = INTRO + "| This is ordinary prose that continues here.\nAfter."
    screen = await _screen(INTRO + "| This is ordinary prose that cont", reply=reply)
    receipt = screen.index(RECEIPT)
    assert screen[:receipt] == [INTRO + "| This is ordinary prose that..."], screen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(("| test | res", "| test | result |"), id="rest-of-header"),
        pytest.param(("| test | res", "| test | result |", "| test | result |\n|"), id="a-pipe"),
        pytest.param(("| test | res", "| test | result |\n|", TABLE[:27]), id="the-separator"),
        pytest.param(("| test | result |\n", "| test | result |\n|"), id="fold-after-header"),
    ],
)
async def test_a_fold_in_a_header_waits_for_its_separator_row(steps: tuple[str, ...]) -> None:
    """A flush that sees the header but not its separator row yet seals nothing."""
    screen = await _screen(INTRO + steps[0], steps=tuple(INTRO + step for step in steps[1:]))
    assert _raw_rows(screen) == [], screen
    below = "\n".join(screen[screen.index(RECEIPT) + 1 :])
    assert all(f"*test:* {name}" in below for name in TABLE_ROWS), screen


ROWS = "".join(f"| case_number_{n:03} | passed in {n} ms |\n" for n in range(120))
LONG = INTRO + "| case | result |\n|---|---|\n" + ROWS + OUTRO
NOTE = INTRO + "| note | here |\nMore prose follows. Only beta needs a look."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fold_after,reply,steps,receipt_at",
    [
        # No text precedes the table, or none that shows: it seals inside the table.
        pytest.param(FIRST_ROW, TABLE + OUTRO, (), 1, id="table-opens-the-reply"),
        pytest.param("\n\n" + FIRST_ROW, "\n\n" + TABLE + OUTRO, (), 0, id="blank-lines"),
        pytest.param(
            "<thinking>I will tabulate.</thinking>\n\n" + FIRST_ROW,
            "<thinking>I will tabulate.</thinking>\n\n" + TABLE + OUTRO,
            (),
            0,
            id="hidden-reasoning",
        ),
        # The header is in a message already sent: it seals at the row.
        pytest.param(LONG[: LONG.index("| case_number_110 |") + 10], LONG, (), 2, id="long-table"),
        # A header-like row that gets no separator row: the wait ends and it seals.
        pytest.param(
            INTRO + "| note | he", NOTE, (INTRO + "| note | here |",), 1, id="no-separator"
        ),
    ],
)
async def test_the_answer_still_goes_below_the_receipt(
    fold_after: str, reply: str, steps: tuple[str, ...], receipt_at: int
) -> None:
    """As on main; *receipt_at* is the least index of the receipt, exact when 1."""
    screen = await _screen(fold_after, reply=reply, steps=steps)
    receipt = screen.index(RECEIPT)
    assert receipt == 1 if receipt_at == 1 else receipt >= receipt_at, screen
    assert "Only beta needs a look" in screen[-1] and receipt < len(screen) - 1, screen


@pytest.mark.asyncio
async def test_a_pipe_line_right_above_the_header_is_not_the_header() -> None:
    lead = INTRO + "| ordinary pipe-led prose |\n"
    screen = await _screen(lead + FIRST_ROW, reply=lead + TABLE + OUTRO)
    assert _raw_rows(screen[screen.index(RECEIPT) :]) == [], screen
