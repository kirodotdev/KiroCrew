"""A consolidation prompt quotes history, so it must not re-inline the pictures.

``build_prompt_blocks`` turns every readable image path in a prompt into a real
image block. A consolidation prompt is built from transcript rows, and a row
that pasted a screenshot names that file by absolute path, so an unstripped
prompt carried one full-size attachment per screenshot the session ever took
(83 of them, 67 MB, on one measured span). These tests pin the boundary where
that reference is replaced: :func:`kiro_crew.history_consolidation._fmt_message`.
"""

from __future__ import annotations

import base64
import os

import pytest
from image_destination_helpers import md_image_dest

from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.history_consolidation import _fmt_message
from kiro_crew.image_refs import STRIPPED_IMAGE_MARKER

# A 1x1 PNG: enough bytes to pass the raster sniff so the builder would inline it.
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@pytest.fixture
def screenshot(tmp_path):
    path = tmp_path / "shot.png"
    path.write_bytes(_PNG_1X1)
    return path


def test_fmt_message_replaces_bare_image_path_with_marker():
    # The scrub reads no file, and a bare path holding a space is kept as prose, so
    # this is a fixed path rather than one under the temp folder.
    screenshot = os.path.abspath(os.path.join(os.sep, "tmp", "shot.png"))
    row = {
        "ts": "2026-09-29T05:12:00",
        "role": "tool",
        "content": f"screenshot saved to {screenshot}",
    }
    rendered = _fmt_message(row)
    assert screenshot not in rendered
    assert STRIPPED_IMAGE_MARKER in rendered
    assert rendered.startswith("[2026-09-29T05:12] TOOL: screenshot saved to ")


def test_fmt_message_replaces_markdown_image_with_marker(screenshot):
    row = {
        "ts": "2026-09-29T05:12:00",
        "role": "assistant",
        "content": f"here it is ![the login error]({md_image_dest(screenshot)}) as requested",
    }
    rendered = _fmt_message(row)
    assert md_image_dest(screenshot, angle_wrapped=True) not in rendered
    assert "the login error" not in rendered
    assert STRIPPED_IMAGE_MARKER in rendered


def test_fmt_message_keeps_tools_suffix_and_plain_text():
    row = {
        "ts": "2026-09-29T05:12:00",
        "role": "user",
        "tools": ["execute_bash"],
        "content": "no pictures here, just words",
    }
    assert _fmt_message(row) == (
        "[2026-09-29T05:12] USER [tools: execute_bash]: no pictures here, just words"
    )


def test_rendered_row_yields_no_image_block_even_when_file_is_readable(tmp_path):
    """The end-to-end property: the prompt builder finds nothing to inline."""
    # The channel writer's mkstemp name on a line of its own, which the scrub strips
    # even when the temp folder holds a space.
    screenshot = tmp_path / "tmpab12cd34.png"
    screenshot.write_bytes(_PNG_1X1)
    row = {"ts": "2026-09-29T05:12:00", "role": "tool", "content": f"see\n{screenshot}"}
    blocks = build_prompt_blocks(_fmt_message(row), allow_image=True)
    assert [b["type"] for b in blocks] == ["text"]
    # Control: the unstripped row WOULD carry the picture, which the
    # consolidation path must not do.
    control = build_prompt_blocks(row["content"], allow_image=True)
    assert [b["type"] for b in control] == ["text", "image"]


# ── The consolidator's turns go out text-only ───────────────────────────────
#
# The scrub keeps a spaced path a person typed (``Screen Shot 2024.png``), since
# no lexical rule tells it from prose. A consolidation prompt quotes such a row
# verbatim, so the turn itself must not inline the file: every turn the
# consolidator sends -- the consolidation, the dedupe judge, the skill merge --
# asks for a text-only prompt.


class _RecordingProvider:
    """A background provider that records how each turn asked to be sent."""

    def __init__(self, reply: str) -> None:
        self.allow_image: list[bool] = []
        self._reply = reply

    async def stream(self, message, *, allow_image=True):
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        self.allow_image.append(allow_image)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=self._reply)
        yield LLMEvent(kind=EVENT_COMPLETE)


def _consolidator_on(provider, monkeypatch):
    import contextlib
    from unittest.mock import MagicMock

    from kiro_crew import history_consolidation
    from kiro_crew.history import HistoryConsolidator

    @contextlib.asynccontextmanager
    async def _turn(*_a, **_kw):
        yield provider

    monkeypatch.setattr(history_consolidation, "background_turn", _turn)
    return HistoryConsolidator(log=MagicMock(), memory=MagicMock(), sessions=MagicMock())


@pytest.mark.asyncio
async def test_the_consolidation_turn_is_text_only(monkeypatch):
    provider = _RecordingProvider('{"facts": []}')
    consolidator = _consolidator_on(provider, monkeypatch)

    await consolidator._call_llm("history quoting /Users/me/Screen Shot 2024.png")

    assert provider.allow_image == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize("judge", ["dedupe", "merge"])
async def test_the_skill_judge_turns_are_text_only(monkeypatch, judge):
    provider = _RecordingProvider("ok")
    consolidator = _consolidator_on(provider, monkeypatch)

    if judge == "dedupe":
        await consolidator._dedupe_judge("compare these skills")
    else:
        await consolidator._merge_skill_update("body", "desc", "triggers", "steps")

    assert provider.allow_image == [False]
