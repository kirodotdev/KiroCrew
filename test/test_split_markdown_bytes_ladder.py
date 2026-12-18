"""``split_markdown_bytes`` cuts multi-byte text over its byte cap at line boundaries.

In each shape below, every line the cap holds arrives whole, a fence that is cut
is sealed and reopened, and nothing is byte-sliced mid-line.
"""

from __future__ import annotations

import pytest

from kiro_crew.messaging import split
from kiro_crew.messaging.renderer import chunk_for_transport
from kiro_crew.webex.client import WEBEX_MAX_TEXT
from kiro_crew.webex.renderer import _bounded_chunks
from kiro_crew.wecom.client import WECOM_MAX_REPLY_BYTES
from kiro_crew.wecom.transport import WECOM_CAPABILITIES

_PARA = "这个函数读取配置文件，然后检查每一项设置是否有效。如果发现错误，它会记录日志并返回默认值。"
_CODE = '    value = settings.get("超时", 默认值)  # 读取超时设置'


def _answer(code_lines: int) -> str:
    prose = "\n\n".join(["## 配置检查说明", *[_PARA] * 20])
    code = "\n".join(["```python", "def 检查():", *[_CODE] * code_lines, "```"])
    return f"{prose}\n\n{code}\n\n完成。\n"


@pytest.fixture
def byte_sliced(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = split.chunk_utf8_bytes

    def recording(text: str, max_bytes: int) -> list[str]:
        seen.append(text)
        return real(text, max_bytes)

    monkeypatch.setattr(split, "chunk_utf8_bytes", recording)
    return seen


def _read(part: str) -> tuple[list[tuple[str, bool]], bool]:
    """Each line of *part* that is neither blank nor a fence line, with whether a
    fence holds it, and whether *part* ends inside a fence. The texts in this
    file use bare ``` fences only."""
    lines: list[tuple[str, bool]] = []
    inside = False
    for line in part.split("\n"):
        if line.startswith("```"):
            inside = not inside
        elif line:
            lines.append((line, inside))
    return lines, inside


def _assert_cut_at_lines(text: str, chunks: list[str], budget: int) -> None:
    assert len(chunks) > 1
    assert all(len(chunk.encode("utf-8")) <= budget for chunk in chunks)
    read = [_read(chunk) for chunk in chunks]
    whole, ends_open = _read(text)
    ends = [open_at_end for _, open_at_end in read]
    assert ends == [False] * (len(chunks) - 1) + [ends_open], "a cut fence was not sealed"
    shown = [line for lines, _ in read for line in lines]
    assert shown == whole, "a line was cut, lost or repeated, or moved in or out of a code block"


def test_the_reported_answer_splits_at_a_line_with_its_fence_reopened(byte_sliced) -> None:
    text = _answer(70)
    assert (len(text.encode("utf-8")), len(text)) == (7562, 4200)
    chunks = split.split_markdown_bytes(text, 7000)
    _assert_cut_at_lines(text, chunks, 7000)
    assert chunks[1].startswith("```python\n")
    assert byte_sliced == []


def test_no_text_of_short_lines_reaches_the_byte_slicer_from_one_to_three_caps(
    byte_sliced,
) -> None:
    sizes = []
    for code_lines in range(62, 280, 6):
        text = _answer(code_lines)
        sizes.append(len(text.encode("utf-8")))
        _assert_cut_at_lines(text, split.split_markdown_bytes(text, 7000), 7000)
    assert min(sizes) <= 7_100 and max(sizes) >= 21_000
    assert byte_sliced == []


@pytest.mark.parametrize("reserve", [0, 9])
@pytest.mark.parametrize("unit", ["中", "🦞"], ids=["three-byte", "four-byte"])
def test_text_at_the_cap_is_whole_and_a_byte_over_cuts_at_a_line(
    unit, reserve, byte_sliced
) -> None:
    text = "\n".join(unit * 40 + f" {i}" for i in range(60))
    cap = len(text.encode("utf-8"))
    assert split.split_markdown_bytes(text, cap + reserve, reserve=reserve) == [text]
    chunks = split.split_markdown_bytes(text, cap - 1 + reserve, reserve=reserve)
    _assert_cut_at_lines(text, chunks, cap - 1)
    assert "\n".join(chunks) == text
    assert byte_sliced == []


@pytest.mark.parametrize(
    ("text", "cap"),
    [
        ("intro\n" + "x" * 5_000 + "\n" + "\n".join(["中" * 50] * 30) + "\nend", 7_000),
        ("\n".join(["中" * 20] * 30), 61),
        ("中" * 2_300 + "\n" + "🎉" * 110, 7_000),
        ("中" * 100 + "\n" + "🦞" * 3, 300),
        ("A:" + "é" * 1_775 + "\nB:" + "🦞" * 525 + "\nC:" + "🦞" * 1_400, 7_000),
        ("中" * 2_200 + "\n" + "a" * 2_700, 7_000),
        ("```\n" + "中" * 2_200 + "\n" + "a" * 2_700 + "\n```", 7_000),
    ],
    ids=[
        "a-long-ascii-line",
        "a-line-a-chunk",
        "a-line-before-a-denser-one",
        "a-line-filling-the-cap",
        "a-line-before-two-denser-ones",
        "a-long-line-after-a-denser-one",
        "a-long-code-line-after-a-denser-one",
    ],
)
def test_a_line_the_cap_holds_stays_whole(text: str, cap: int, byte_sliced) -> None:
    _assert_cut_at_lines(text, split.split_markdown_bytes(text, cap), cap)
    assert byte_sliced == []


def test_a_line_over_the_cap_is_cut_and_the_line_before_it_is_not(byte_sliced) -> None:
    fits, over = "L0:" + "A" * 5_301, "L1:" + "中" * 2_438
    chunks = split.split_markdown_bytes(fits + "\n" + over, 7_000)
    assert chunks[0] == fits
    assert "".join(chunks[1:]) == over
    assert all(len(chunk.encode("utf-8")) <= 7_000 for chunk in chunks)
    assert byte_sliced == []


def test_a_webex_answer_and_a_wecom_send_cut_at_lines() -> None:
    webex = _answer(70)
    chunks = _bounded_chunks(webex)
    _assert_cut_at_lines(webex, chunks, WEBEX_MAX_TEXT)
    assert chunks[1].startswith("```python\n")
    wecom = _answer(265)
    assert len(wecom.encode("utf-8")) > WECOM_MAX_REPLY_BYTES
    chunks = chunk_for_transport(wecom, WECOM_CAPABILITIES)
    _assert_cut_at_lines(wecom, chunks, WECOM_MAX_REPLY_BYTES)
    assert chunks[1].startswith("```python\n")
