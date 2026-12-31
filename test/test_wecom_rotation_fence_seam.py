"""A WeCom bubble rotation that lands inside a code fence reopens it.

WeCom rolls a long turn to a fresh stream bubble before the platform's
~10-minute stream lifetime (``_STREAM_MAX_AGE_S``). The frozen bubble keeps what
it shows, and the fresh bubble carries the rest of the answer. When the cut sits
inside a fenced code block, the fresh bubble has to open with that fence again:
otherwise its code lines render as prose and the block's own closing delimiter
OPENS a new block that turns the rest of the answer into code. The shared
splitter, Telegram, Discord and Webex all repair a cut this way
(``rebalance_fenced_cuts``).

The clock is the renderer module's own ``time.monotonic``, replaced by a counter
the test advances, so nothing here waits.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import kiro_crew.wecom.renderer as wecom_renderer
from kiro_crew.messaging.split import FENCE_BODY, FENCE_OUTSIDE, iter_fence_lines
from kiro_crew.wecom.renderer import WeComRenderer
from kiro_crew.wecom.transport import WECOM_CAPABILITIES


class _Client:
    """A WeCom client that records every stream frame and push."""

    def __init__(self) -> None:
        self.frames: list[dict] = []
        self.pushed: list[str] = []
        self.replies: list[str] = []

    async def send_stream(self, req_id, stream_id, content, *, finish) -> bool:
        self.frames.append({"stream_id": stream_id, "content": content, "finish": finish})
        return True

    def stream_is_dead(self, stream_id: str) -> bool:
        return False

    def stream_had_rejection(self, stream_id: str) -> bool:
        return False

    async def send_proactive(self, chat_id: str, content: str) -> bool:
        self.pushed.append(content)
        return True

    async def send_reply(self, url: str, content: str) -> bool:
        self.replies.append(content)
        return True


def _bubbles(c: _Client) -> list[str]:
    """What each bubble finally shows, in the order the bubbles opened."""
    order: list[str] = []
    shown: dict[str, str] = {}
    for f in c.frames:
        if f["stream_id"] not in shown:
            order.append(f["stream_id"])
        shown[f["stream_id"]] = f["content"]
    return [shown[s] for s in order]


def _role(text: str, needle: str) -> str:
    for line, role in iter_fence_lines(text):
        if needle in line:
            return role
    raise AssertionError(f"{needle!r} is not in {text!r}")


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(wecom_renderer, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


# The bubble age that forces a rotation, read from the renderer.
_AGE = wecom_renderer._STREAM_MAX_AGE_S

_INTRO = "Here is the script that lists the folder:\n\n```python\nimport os\n"
_CODE_REST = "# walk the tree\nfor name in os.listdir('.'):\n    print(name)\n```\n\n"
_SUMMARY = "After the code: run it from the project root."


@pytest.mark.asyncio
async def test_the_bubble_after_an_aged_rotation_reopens_the_cut_fence(clock) -> None:
    # The model is writing a code block when the bubble reaches its age limit.
    c = _Client()
    r = WeComRenderer(c, "rq1", "https://resp.url", WECOM_CAPABILITIES, chat_id="u1")
    await r.on_turn_start()
    clock[0] += _AGE - 10.0  # tools ran for most of the bubble's lifetime
    await r.on_text_chunk(_INTRO)  # frame: the bubble shows the block's first line
    clock[0] += 11.0  # past _STREAM_MAX_AGE_S since the bubble opened
    await r.on_text_chunk(_CODE_REST)  # this frame rolls to a fresh bubble
    await r.on_text_chunk(_SUMMARY)
    await r.on_done()
    await r.close()

    bubbles = _bubbles(c)
    assert len(bubbles) == 2, bubbles
    second = bubbles[1]
    assert c.frames[-1]["finish"] is True
    # The code after the cut is still code, and the prose after the block is prose.
    assert _role(second, "print(name)") == FENCE_BODY, second
    assert _role(second, "# walk the tree") == FENCE_BODY, second
    assert _role(second, "After the code") == FENCE_OUTSIDE, second


@pytest.mark.asyncio
async def test_a_capped_bubble_rotated_inside_a_fence_reopens_it(clock) -> None:
    # The answer outgrows one bubble (its char cap) while a long code block
    # streams: the live frame is cut at the cap, inside the block, and the bubble
    # then ages out, so the cut is frozen there.
    c = _Client()
    r = WeComRenderer(c, "rq1", "https://resp.url", WECOM_CAPABILITIES, chat_id="u1")
    await r.on_turn_start()
    clock[0] += 10.0
    rows = WECOM_CAPABILITIES.max_message_chars // len("rows.append(0)  # row 0\n") + 50
    lines = "".join(f"rows.append({i})  # row {i}\n" for i in range(rows))
    await r.on_text_chunk("The full table builder:\n\n```python\nrows = []\n" + lines)
    clock[0] += _AGE
    await r.on_text_chunk("```\n\n" + _SUMMARY)
    await r.on_done()
    await r.close()

    bubbles = _bubbles(c)
    assert len(bubbles) == 2, [b[:60] for b in bubbles]
    first, second = bubbles
    assert first.count("rows.append(") < rows  # the cap cut the first bubble
    assert _role(second, f"rows.append({rows - 1})") == FENCE_BODY, second[:200]
    assert _role(second, "After the code") == FENCE_OUTSIDE, second[-200:]


async def _rotate(clock: list[float], head: str, tail: str) -> list[str]:
    """Stream *head*, age the bubble past its limit, stream *tail*, finish."""
    c = _Client()
    r = WeComRenderer(c, "rq1", "https://resp.url", WECOM_CAPABILITIES, chat_id="u1")
    await r.on_turn_start()
    clock[0] += _AGE - 10.0
    await r.on_text_chunk(head)
    clock[0] += 11.0
    await r.on_text_chunk(tail)
    await r.on_done()
    await r.close()
    return _bubbles(c)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("opener", "closer", "inner"),
    [
        ("~~~bash", "~~~", "pwd"),
        ("````md", "````", "```text"),
        ("```", "```", "数据 = '构建 \U0001f680 完成 \U0001f469\u200d\U0001f4bb'"),
    ],
    ids=["tilde-fence", "four-backticks-holding-three", "cjk-and-emoji-code"],
)
async def test_each_fence_shape_is_reopened_with_its_own_opener(clock, opener, closer, inner):
    bubbles = await _rotate(
        clock, f"Run this:\n\n{opener}\nfirst_line\n", f"{inner}\n{closer}\n\nDone here."
    )
    assert len(bubbles) == 2, bubbles
    second = bubbles[1]
    assert second.startswith(opener + "\n"), second
    assert _role(second, inner) == FENCE_BODY, second
    assert _role(second, "Done here.") == FENCE_OUTSIDE, second


@pytest.mark.asyncio
async def test_a_cut_inside_the_opener_line_still_reopens_the_fence(clock):
    bubbles = await _rotate(clock, "Code:\n\n```py", "thon\nprint(1)\n```\n\nDone here.")
    assert len(bubbles) == 2, bubbles
    assert bubbles[1].startswith("```python\n"), bubbles[1]
    assert _role(bubbles[1], "print(1)") == FENCE_BODY, bubbles[1]
    assert _role(bubbles[1], "Done here.") == FENCE_OUTSIDE, bubbles[1]


@pytest.mark.asyncio
async def test_a_cut_inside_the_closer_line_does_not_reopen_the_fence(clock):
    bubbles = await _rotate(clock, "Code:\n\n```\nx = 1\n``", "`\n\nDone here.")
    assert len(bubbles) == 2, bubbles
    assert _role(bubbles[1], "Done here.") == FENCE_OUTSIDE, bubbles[1]


@pytest.mark.asyncio
async def test_a_cut_inside_a_final_closer_with_no_newline_does_not_reopen(clock):
    bubbles = await _rotate(clock, "Code:\n\n```\nx = 1\n``", "`")
    assert len(bubbles) == 2, bubbles
    assert "```" not in bubbles[1], bubbles[1]


@pytest.mark.asyncio
async def test_a_second_rotation_inside_the_same_fence_reopens_it_again(clock):
    c = _Client()
    r = WeComRenderer(c, "rq1", "https://resp.url", WECOM_CAPABILITIES, chat_id="u1")
    await r.on_turn_start()
    for text in ("Code:\n\n```python\nstep_1()\n", "step_2()\n", "step_3()\n"):
        clock[0] += _AGE - 10.0
        await r.on_text_chunk(text)
        clock[0] += 11.0
    await r.on_text_chunk("```\n\nDone here.")
    await r.on_done()
    await r.close()
    bubbles = _bubbles(c)
    assert len(bubbles) >= 3, bubbles
    for bubble in bubbles[1:]:
        assert bubble.startswith("```python\n"), bubble
    assert _role(bubbles[-1], "Done here.") == FENCE_OUTSIDE, bubbles[-1]


@pytest.mark.asyncio
async def test_a_cut_just_before_the_closer_leaves_the_summary_as_prose(clock):
    bubbles = await _rotate(clock, "Code:\n\n```\nx = 1\n", "```\n\nDone here.")
    assert len(bubbles) == 2, bubbles
    assert _role(bubbles[1], "Done here.") == FENCE_OUTSIDE, bubbles[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "head",
    ["Plain prose before the cut, no code at all.\n", "Code:\n\n```\nx = 1\n```\n\nThen prose.\n"],
    ids=["prose-only", "fence-closed-before-the-cut"],
)
async def test_a_cut_outside_any_fence_adds_no_opener(clock, head):
    tail = "More prose after the cut."
    bubbles = await _rotate(clock, head, tail)
    assert len(bubbles) == 2, bubbles
    assert "```" not in bubbles[1], bubbles[1]
    assert bubbles[1].strip() == tail
