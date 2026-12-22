"""Every steer a Discord or Telegram turn reads keeps its ``> ↪️`` chip, also two read in one step.

A steer rotation seals the pre-steer segment and holds a chip for the segment it
opens; the chip lands once real text follows (``_materialize_chip``). When a second
rotation comes before any text (the model read two follow-ups at once, or a tool ran
between them), the first chip must still head the segment that answers both, above
the second one. A steer at the very end of the stream still posts no chip-only
message.

Each case drives the real ``TurnDriver`` into the channel's real renderer with the
shared fake platform client and reads every message text it was asked to show.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest
from discord_helpers import FakeClient as DiscordFakeClient
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeClient as TelegramFakeClient

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    AcpEvent,
)
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging import TurnDriver
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

CHIP = "> \u21aa\ufe0f "

Step = Callable[[Any], Any]


def _text(t: str) -> Step:
    return lambda _r: AcpEvent(kind=EVENT_TEXT_CHUNK, text=t)


def _consumed() -> Step:
    """kiro-cli's or KAS's typed consumption event: no summary reaches the renderer."""
    return lambda _r: AcpEvent(kind=EVENT_STEER_CONSUMED)


def _tool(n: int) -> Step:
    return lambda _r: AcpEvent(
        kind=EVENT_TOOL_CALL, tool_call_id=f"t{n}", title=f"Run ls {n}", tool_kind="execute"
    )


def _person_steers(words: str) -> Step:
    """What the dispatcher does once ``steer`` accepted the person's message."""

    def step(r: Any) -> None:
        r.note_steer(words)

    return step


class _Provider:
    def __init__(self, renderer: Any, steps: list[Step]) -> None:
        self._renderer = renderer
        self._steps = steps

    async def stream(self, message: str, **_kw: Any) -> Any:
        for step in self._steps:
            event = step(self._renderer)
            if event is not None:
                yield event
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id: Any, *, always: bool = False) -> None:
        return None

    async def reject_tool(self, request_id: Any) -> None:
        return None


def _discord() -> tuple[Any, Callable[[], list[str]]]:
    client = DiscordFakeClient()
    renderer = DiscordRenderer(client, "chan1", DISCORD_CAPABILITIES, session_key="sk")  # type: ignore[arg-type]
    return renderer, lambda: [str(t) for t, _ in client.sent] + [str(t) for _, t, _ in client.edits]


def _telegram() -> tuple[Any, Callable[[], list[str]]]:
    client = TelegramFakeClient()
    renderer = TelegramRenderer(client, 55, TELEGRAM_CAPABILITIES, session_key="telegram:1:0")  # type: ignore[arg-type]

    def shown() -> list[str]:
        texts = [str(t) for t, _ in client.sent] + [str(t) for _, t, _ in client.edits]
        texts += [str(t) for _, t in client.drafts]
        return texts + [str(t) for t, _, _ in client.rich_sent]

    return renderer, shown


CHANNELS = {"discord": _discord, "telegram": _telegram}


async def _shown(channel: str, steps: list[Step]) -> list[str]:
    renderer, shown = CHANNELS[channel]()
    await TurnDriver(_Provider(renderer, steps), renderer, approval_mode="auto").run("hi")
    return shown()


_TELEGRAM_QUOTE = re.compile(r"<blockquote>(.*?)</blockquote>", re.S)


def _chip_lines(channel: str, texts: list[str]) -> list[str]:
    """The words of each chip line once, in the order first shown (a live frame and
    its seal repeat it). Discord shows ``> ↪️ <words>`` lines as sent; Telegram's
    sealed message turns its ``> <words>`` lines into one HTML blockquote."""
    seen: list[str] = []
    for t in texts:
        if channel == "discord":
            lines = [ln[len(CHIP) :] for ln in t.splitlines() if ln.startswith(CHIP)]
        else:
            lines = [ln for q in _TELEGRAM_QUOTE.findall(t) for ln in q.splitlines()]
            lines = [ln.removeprefix("\u21aa\ufe0f ") for ln in lines]
        seen += [ln for ln in lines if ln not in seen]
    return seen


def _answers(texts: list[str], words: str) -> list[str]:
    return [t for t in texts if words in t]


channels = pytest.mark.parametrize("channel", sorted(CHANNELS))


# ── The stacked kinds: two rotations with no text between them ────────────


@channels
@pytest.mark.asyncio
async def test_two_typed_steers_read_in_one_step_keep_both_chips(channel: str) -> None:
    texts = await _shown(
        channel,
        [
            _text("Here is the first part.\n"),
            _person_steers("also check the staging logs"),
            _person_steers("and the prod ones"),
            _consumed(),
            _consumed(),
            _text("Both logs are clean.\n"),
        ],
    )
    assert _chip_lines(channel, texts) == [
        "also check the staging logs",
        "and the prod ones",
    ], texts
    answer = next(t for t in texts if "Both logs are clean." in t)
    assert answer.index("staging logs") < answer.index("prod ones") < answer.index("Both logs")


@channels
@pytest.mark.asyncio
async def test_two_steer_markers_back_to_back_keep_both_summaries(channel: str) -> None:
    """kiro-cli's inline frames, each with the model's own summary."""
    texts = await _shown(
        channel,
        [
            _text("Here is the first part.\n"),
            _person_steers("also check the staging logs"),
            _person_steers("and the prod ones"),
            _text("[STEERING steer-a1: checking staging logs]"),
            _text("[STEERING steer-b2: checking prod logs]"),
            _text("Both logs are clean.\n"),
        ],
    )
    assert _chip_lines(channel, texts) == [
        "checking staging logs",
        "checking prod logs",
    ], texts


@channels
@pytest.mark.asyncio
async def test_a_steer_then_a_tool_then_a_steer_keeps_both_chips(channel: str) -> None:
    texts = await _shown(
        channel,
        [
            _text("Here is the first part.\n"),
            _person_steers("also check the staging logs"),
            _consumed(),
            _tool(1),
            _person_steers("and the prod ones"),
            _consumed(),
            _text("Both logs are clean.\n"),
        ],
    )
    assert _chip_lines(channel, texts) == [
        "also check the staging logs",
        "and the prod ones",
    ], texts


# ── Kinds that keep their single-chip shape ───────────────────────────────


@channels
@pytest.mark.asyncio
async def test_each_steer_answered_on_its_own_keeps_its_own_chip(channel: str) -> None:
    texts = await _shown(
        channel,
        [
            _text("Here is the first part.\n"),
            _person_steers("also check the staging logs"),
            _consumed(),
            _text("Staging is clean.\n"),
            _person_steers("and the prod ones"),
            _consumed(),
            _text("Prod is clean.\n"),
        ],
    )
    staging = _answers(texts, "Staging is clean.")
    prod = _answers(texts, "Prod is clean.")
    assert staging and prod, texts
    assert _chip_lines(channel, staging) == ["also check the staging logs"], texts
    assert _chip_lines(channel, prod) == ["and the prod ones"], texts
    for t in staging:
        assert t.index("staging logs") < t.index("Staging is clean."), texts


@channels
@pytest.mark.asyncio
async def test_steers_at_the_end_of_the_stream_post_no_chip_message(channel: str) -> None:
    texts = await _shown(
        channel,
        [
            _text("Everything is done.\n"),
            _person_steers("also check the staging logs"),
            _person_steers("and the prod ones"),
            _consumed(),
            _consumed(),
        ],
    )
    assert _chip_lines(channel, texts) == [], texts
    assert any("Everything is done." in t for t in texts), texts


@channels
@pytest.mark.asyncio
async def test_one_steer_keeps_one_chip_above_its_answer(channel: str) -> None:
    texts = await _shown(
        channel,
        [
            _text("Here is the first part.\n"),
            _person_steers("also check the staging logs"),
            _consumed(),
            _text("Staging is clean.\n"),
        ],
    )
    assert _chip_lines(channel, texts) == ["also check the staging logs"], texts
