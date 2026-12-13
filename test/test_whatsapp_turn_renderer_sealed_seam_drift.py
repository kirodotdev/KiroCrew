"""A WhatsApp reply streamed across a message seam shows what the one-piece send shows.

Markup converts line by line, and a span still open on the line being written
converts once its closer arrives (``**b`` is shown as typed, ``**b**`` as ``*b*``).
A frame that sealed the first message while the span was open left the final text
one character longer there, so the character that moved across the seam reached no
message. A link whose label is its address shrinks the same way once its ``)``
arrives, and a table or a diagram once its first row or edge does. These drive the
real renderer with the fake transport and compare what ends up on screen with the
same reply sent in one piece; a message that cannot seal yet keeps what it shows
unless a key completing below it needs the screen back.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from redaction_structured_cases import github_classic
from test_whatsapp_turn_renderer import _pair, settle

from kiro_crew.whatsapp.transport import WHATSAPP_CAPABILITIES
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

#: An unbroken line that crosses the 4,096-character seam with a span still open.
HEAD = "a" * 4086 + "{mark}" + "b" * 50
#: Finished lines with no blank line, so the live split cuts at their last line break.
LINES = ("x" * 99 + "\n") * 38
#: A link whose label is its address: shown as typed until ``)``, then as the bare address.
LINK = "https://example.com/" + "a" * 180
#: Two paragraphs, the second's last line still being written: one message's worth so far.
PARAGRAPHS = ("p" * 99 + "\n") * 25 + "\n" + ("q" * 99 + "\n") * 15 + "r" * 50
#: A table header: shown as typed until a data row makes the table bullets.
HEADER = "| Name | Description of what changed in this release |"
#: Finished lines, then that header on a finished line of its own.
TABLE_HEAD = ("x" * 99 + "\n") * 40 + "x" * 49 + f"\n{HEADER}\n"
#: Finished lines, then an open diagram fence: its source shows as code until an edge arrives.
DIAGRAM_HEAD = ("x" * 99 + "\n") * 40 + "x" * 74 + "\n```mermaid\ngraph TD\n"
KEY = github_classic(seed=143)


def _helper(module: str, name: str) -> Any:
    """A function this change adds, read at call time.

    Not imported at the top: prove.py runs these tests on a tree without the
    change, where the import would stop the whole session at collection rather
    than fail the tests that need it.
    """
    found = getattr(importlib.import_module(module), name, None)
    assert found is not None, f"{module}.{name} is missing"
    return found


def _screen(transport, client) -> list[str]:
    """Every bubble as it reads now, each edit applied to the message it targets."""
    bubbles = {f"ID{i}": text for i, (_jid, text) in enumerate(transport.sent, start=1)}
    for message_id, text in client.edits:
        if message_id in bubbles:
            bubbles[message_id] = text
    return list(bubbles.values())


async def _reply(parts: list[str]):
    transport, client = _pair()
    r = WhatsAppRenderer(transport, client, "c@s.whatsapp.net", WHATSAPP_CAPABILITIES)
    await r.on_turn_start()
    frames = []
    for part in parts:
        r._last_edit_at = 0.0  # skip the 2.5 s throttle; the flush itself is awaited
        await r.on_text_chunk(part)
        await settle(r)
        frames.append(_screen(transport, client))
    await r.on_done("end_turn")
    return _screen(transport, client), frames


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", ["**", "__", "~~"])
async def test_a_span_closing_after_the_seam_loses_nothing(mark: str) -> None:
    head = HEAD.format(mark=mark)
    tail = f" y{mark} tail words here."
    streamed, _frames = await _reply([head, tail])
    whole, _ = await _reply([head + tail])
    assert sum(text.count("b") for text in streamed) == 50
    assert streamed == whole


@pytest.mark.asyncio
async def test_the_message_seals_mid_reply_once_its_line_is_finished() -> None:
    head = HEAD.format(mark="**")
    tail = " y** done.\nNext line."
    streamed, frames = await _reply([head, tail])
    whole, _ = await _reply([head + tail])
    assert len(frames[0]) == 1, "the first message stays editable while its line is open"
    assert len(frames[1]) == 2, "the finished line seals the first message mid-reply"
    assert streamed == whole


@pytest.mark.asyncio
async def test_a_line_that_shrinks_back_under_the_seam_is_not_lost() -> None:
    head = LINES + f"- [{LINK}]({LINK}"
    streamed, frames = await _reply([head, ") done."])
    whole, _ = await _reply([head + ") done."])
    assert sum(text.count(LINK) for text in streamed) == 1
    assert streamed == whole
    assert len(frames[0]) == 1, "the finished lines alone fit one message, so none seals"


@pytest.mark.asyncio
async def test_a_message_that_cannot_seal_yet_keeps_the_text_on_screen() -> None:
    parts = [PARAGRAPHS, "r" * 100, " end.\nNext line."]
    streamed, frames = await _reply(parts)
    whole, _ = await _reply(["".join(parts)])
    assert len(frames[0]) == 1
    for frame in frames[1:]:
        shown = sum(text.count("q") for text in frame)
        assert shown == PARAGRAPHS.count("q"), "text already shown left the screen"
    assert len(frames[2]) == 2, "the finished line seals the first message mid-reply"
    assert streamed == whole


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("head", "tail"),
    [(TABLE_HEAD, "|---|---|\n| a | |\n"), (DIAGRAM_HEAD, "A --> B\n```\n")],
    ids=["table", "diagram"],
)
async def test_a_block_that_converts_after_the_seam_loses_nothing(head: str, tail: str) -> None:
    streamed, _frames = await _reply([head, tail])
    whole, _ = await _reply([head + tail])
    assert streamed == whole


@pytest.mark.asyncio
async def test_a_message_that_cannot_seal_yet_gives_way_to_a_key_completing() -> None:
    head = PARAGRAPHS[:-50] + "token " + KEY[:30]
    parts = [head, KEY[30:] + " " + "r" * 100, " end.\nNext line."]
    streamed, frames = await _reply(parts)
    whole, _ = await _reply(["".join(parts)])
    assert any(KEY[:30] in text for text in frames[0]), "the unfinished key shows as it streams"
    stale = any(KEY[:30] in text for text in frames[1])
    assert not stale, "the prefix stayed after the key completed"
    assert not any(KEY in text for frame in frames for text in frame)
    assert streamed == whole


@pytest.mark.parametrize(
    ("text", "start"),
    [
        ("intro\n| a | b |", 6),
        ("intro\n| a | b |\n|---|---|", 6),
        ("intro\n| a | b |\n|---|---|\n| | |", 6),
        ("intro\n| a | b |\n|---|---|\n| 1 | 2 |", None),
        ("| x |\n| a | b |", 6),
        ("intro\nplain", None),
    ],
    ids=["header", "separator", "empty-row", "flattened", "last-row", "no-table"],
)
def test_a_table_a_later_line_still_rewrites_is_found_where_it_starts(
    text: str, start: int | None
) -> None:
    assert _helper("kiro_crew.messaging.markup", "open_table_start")(text) == start


@pytest.mark.parametrize(
    ("text", "start"),
    [
        ("a\n```mermaid\ngraph TD", 2),
        ("a\n```mermaid\ngraph TD\n```", None),
        ("a\n```python\nx = 1", None),
    ],
    ids=["open-diagram", "closed-diagram", "open-code"],
)
def test_an_open_diagram_is_found_where_its_fence_starts(text: str, start: int | None) -> None:
    assert _helper("kiro_crew.whatsapp.renderer", "open_diagram_start")(text) == start
