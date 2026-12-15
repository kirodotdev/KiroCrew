"""A reply's pipe table reaches an iMessage chat as readable rows.

iMessage renders no markup, so a GFM table would arrive as literal pipes with a
``|---|---|`` separator row. WhatsApp, which has the same limits, reduces each
table to one labelled line per row with ``messaging.markup.flatten_pipe_tables``;
``IMessageRenderer`` flattens through ``to_plaintext`` and should do the same.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.imessage.renderer import IMessageRenderer
from kiro_crew.imessage.transport import IMESSAGE_CAPABILITIES

HANDLE = "+15551234567"
SELECTOR = {"chat_guid": "iMessage;-;+15551234567"}

TABLE = "| Name | Size | Owner |\n|---|---|---|\n| a.py | 10 | ann |\n| b.py | 20 | bob |"


class FakeClient:
    """Records the text each send hands the bridge, in order."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, to: str, text: str) -> str:
        assert to == HANDLE
        self.sent.append(text)
        return f"GUID-{len(self.sent)}"

    async def send_typing(self, selector: dict[str, Any]) -> None:
        return None

    async def mark_read(self, selector: dict[str, Any]) -> None:
        return None


async def _delivered(reply: str) -> list[str]:
    client = FakeClient()
    renderer = IMessageRenderer(
        client, HANDLE, IMESSAGE_CAPABILITIES, chat_selector=SELECTOR  # type: ignore[arg-type]
    )
    await renderer.on_text_chunk(reply)
    await renderer.on_done()
    return client.sent


@pytest.mark.asyncio
async def test_a_table_is_sent_as_one_labelled_line_per_row() -> None:
    sent = await _delivered(f"Here are the files:\n\n{TABLE}\n\nDone.")
    assert sent == [
        "Here are the files:\n\n"
        "• Name: a.py | Size: 10 | Owner: ann\n"
        "• Name: b.py | Size: 20 | Owner: bob\n\n"
        "Done."
    ]


@pytest.mark.asyncio
async def test_cell_markup_is_flattened_too() -> None:
    sent = await _delivered(
        "| Tool | Link |\n|---|---|\n| **ruff** | [docs](https://e.com/r) |\n| `a_b` | x |"
    )
    assert sent == ["• Tool: ruff | Link: docs (https://e.com/r)\n• Tool: a_b | Link: x"]


@pytest.mark.asyncio
async def test_a_table_inside_a_code_fence_is_left_alone() -> None:
    sent = await _delivered(f"```\n{TABLE}\n```")
    assert sent == [TABLE]


@pytest.mark.asyncio
async def test_a_table_inside_a_tilde_fence_is_left_alone() -> None:
    sent = await _delivered(f"~~~\n{TABLE}\n~~~")
    assert sent == [TABLE]


@pytest.mark.asyncio
async def test_a_cjk_table_is_flattened() -> None:
    sent = await _delivered("| 名前 | 大きさ |\n|---|---|\n| 東京 | 大 |")
    assert sent == ["• 名前: 東京 | 大きさ: 大"]


@pytest.mark.asyncio
async def test_choices_under_a_table_stay_choices() -> None:
    choices = await _delivered("[OPTIONS: Keep | Drop]")
    sent = await _delivered(f"{TABLE}\n[OPTIONS: Keep | Drop]")
    assert sent == [
        "• Name: a.py | Size: 10 | Owner: ann\n• Name: b.py | Size: 20 | Owner: bob\n\n"
        + choices[0]
    ]


@pytest.mark.asyncio
async def test_prose_with_pipes_is_left_alone() -> None:
    reply = "Use a | b to pipe, or\n| not | a table |\nat all."
    sent = await _delivered(reply)
    assert sent == [reply]
