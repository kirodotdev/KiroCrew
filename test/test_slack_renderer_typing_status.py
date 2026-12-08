"""The Slack reasoning status goes out once per refresh window, not once per chunk.

Slack budgets ``assistant.threads.setStatus`` per app and workspace, so a turn that
sent it for every reasoning chunk could spend that budget on its own and leave the
working and tool statuses refused.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.messaging.renderer import COMPACTION, TEXT_CHUNK, THINKING, OutputEvent
from kiro_crew.slack.renderer import SlackRenderer
from kiro_crew.slack.renderer_typing_status import _TYPING_REFRESH_S


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _StatusSlack:
    """Records each thread status; answers as Slack would, or raises like a dead socket.

    ``takes`` is how far the clock moves while one call is in flight.
    """

    def __init__(
        self,
        accepts: bool = True,
        raises: bool = False,
        clock: _Clock | None = None,
        takes: float = 0.0,
    ) -> None:
        self.accepts = accepts
        self.raises = raises
        self.clock = clock
        self.takes = takes
        self.statuses: list[str] = []

    async def set_thread_status(self, channel: str, thread_ts: str, status: str) -> bool:
        self.statuses.append(status)
        if self.clock is not None:
            self.clock.now += self.takes
        if self.raises:
            raise ConnectionError("socket closed")
        return self.accepts


def _renderer(slack: _StatusSlack, clock: _Clock, show_thinking: bool = False) -> SlackRenderer:
    return SlackRenderer(slack, "C1", "1.1", show_thinking=show_thinking, now=clock)


def _reason(renderer: SlackRenderer, chunks: int, text: str = "x") -> None:
    async def run() -> None:
        for _ in range(chunks):
            await renderer.dispatch(OutputEvent(kind=THINKING, text=text))

    asyncio.run(run())


class TestReasoningStatusWindow:
    def test_a_run_of_reasoning_sends_the_status_once_per_window(self) -> None:
        clock, slack = _Clock(), _StatusSlack()
        renderer = _renderer(slack, clock)
        _reason(renderer, 400)
        assert slack.statuses == ["is_typing"], (
            f"{len(slack.statuses)} setStatus calls for 400 reasoning chunks at one "
            "instant; one per refresh window answers it"
        )
        clock.now = _TYPING_REFRESH_S / 2
        _reason(renderer, 1)
        assert slack.statuses == ["is_typing"]
        clock.now = _TYPING_REFRESH_S
        _reason(renderer, 1)
        assert slack.statuses == ["is_typing", "is_typing"]

    def test_the_window_opens_when_slack_accepted_the_status(self) -> None:
        clock = _Clock()
        slack = _StatusSlack(clock=clock, takes=_TYPING_REFRESH_S)
        renderer = _renderer(slack, clock)
        _reason(renderer, 2)
        assert slack.statuses == ["is_typing"]

    @pytest.mark.parametrize(
        "event",
        [
            # Compaction shows its own status, which the reasoning status must replace.
            OutputEvent(kind=COMPACTION, context_usage_pct=80.0),
            # Reply text may post the Thinking reply, and a reply clears the status.
            OutputEvent(kind=TEXT_CHUNK, text="the answer "),
        ],
        ids=lambda event: event.kind,
    )
    def test_another_event_ends_the_run_so_the_next_chunk_sends_at_once(
        self, event: OutputEvent
    ) -> None:
        clock, slack = _Clock(), _StatusSlack()
        renderer = _renderer(slack, clock)
        _reason(renderer, 3)
        asyncio.run(renderer.dispatch(event))
        other = slack.statuses[1:]
        assert "is_typing" not in other, slack.statuses
        _reason(renderer, 3)
        assert slack.statuses == ["is_typing", *other, "is_typing"]

    def test_a_refused_status_is_sent_again_with_the_next_chunk(self) -> None:
        for slack in (_StatusSlack(accepts=False), _StatusSlack(raises=True)):
            _reason(_renderer(slack, _Clock()), 3)
            assert slack.statuses == ["is_typing"] * 3

    def test_every_chunk_still_reaches_the_thinking_reply(self) -> None:
        renderer = _renderer(_StatusSlack(), _Clock(), show_thinking=True)
        _reason(renderer, 5, text="ab")
        assert renderer._thinking_text() == "ab" * 5
