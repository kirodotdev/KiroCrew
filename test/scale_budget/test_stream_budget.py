"""A queued burst of reply text costs one live-stream feed and one frame, not one per delta.

What this covers: the real ``_run_chat`` (``turn_harness.run_turn``) streaming one
2,000-token reply as 2,000 one-token deltas that the provider yields with no wait
between them, as KAS reads a queued burst. The counts are taken on the turn's own
live-stream redactor (``turn._wsred``): its feeds of text, so the thinking redactor and
the empty feed a display boundary makes are not counted; and the ``chat_chunk`` frames
the turn sends, each of which is also a window row and one send per open tab. Each
delta still gets its own per-delta redaction and its place in the segment's raw copy;
only the wire half is counted here.
"""

from __future__ import annotations

import pytest
from turn_harness import Do, TurnContext, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.security import StreamRedactor

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

_DELTAS = 2_000
_TOKENS = (
    "The",
    " gateway",
    " streams",
    " each",
    " delta",
    " as",
    " one",
    " frame",
    ",",
    " so",
    " a",
    " long",
    " reply",
    " costs",
    " many",
    " small",
    " sends",
    ".",
    "\n\n",
    " Then",
)
#: Feeds of text, and frames, one queued burst may cost: the burst's own, and the
#: flush of the run the redactor still withholds at the turn's end. Main: 2,000 feeds
#: and 1,801 frames.
_BURST_BUDGET = 8


@pytest.mark.asyncio
async def test_a_queued_burst_of_text_deltas_is_one_feed_and_one_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deltas = [_TOKENS[i % len(_TOKENS)] for i in range(_DELTAS)]
    watched: dict[str, StreamRedactor] = {}
    feeds = 0
    real_feed = StreamRedactor.feed

    def _counted_feed(self: StreamRedactor, chunk: str) -> str:
        nonlocal feeds
        if chunk and self is watched.get("wire"):
            feeds += 1
        return real_feed(self, chunk)

    def _watch(ctx: TurnContext) -> None:
        # The slot publishes the steer cut bound to the running turn.
        watched["wire"] = ctx.slot._steer_segment_cut.args[0]._wsred

    monkeypatch.setattr(StreamRedactor, "feed", _counted_feed)
    record = await run_turn(
        TurnScript(
            events=[
                Do(_watch),
                *(AcpEvent(kind=EVENT_TEXT_CHUNK, text=delta) for delta in deltas),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
    )

    if "wire" not in watched:
        harness_fail("the turn's live-stream redactor was never reached")
    frames = record.frames("chat_chunk")
    seqs = [frame.payload["seq"] for frame in frames]
    assert record.stop_reason == STOP_REASON_END_TURN
    assert "".join(frame.payload["content"] for frame in frames) == "".join(deltas)
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    assert feeds <= _BURST_BUDGET, f"one burst cost {feeds} live-stream feeds"
    assert len(frames) <= _BURST_BUDGET, f"one burst cost {len(frames)} chat_chunk frames"
