"""The Discord and Telegram steer strips keep the blank lines inside a code block.

Both ``_strip_steering`` functions cap a run of three or more newlines at two. That
cap is for prose: inside a fenced block a blank line separates two functions, and a
reply that loses one shows code that differs from what the model wrote. The cap reads
only the text outside fences, and there the result is the whole-text cap's, the ends
of the text included.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew.discord import renderer_text as discord_text
from kiro_crew.messaging.steer_ack import strip_steering_acks
from kiro_crew.telegram import renderer_display as telegram_display

CODE = "```py\ndef a():\n    pass\n\n\ndef b():\n    pass\n```"
MARKER = "[STEERING steer-ab12: switched plan]"


def oracle_discord(text: str) -> str:
    """The whole-text cap, which is the Discord strip for text that holds no fence."""
    return re.sub(r"\n{3,}", "\n\n", strip_steering_acks(text))


def oracle_telegram(text: str) -> str:
    """The whole-text cap and trim, which is the Telegram strip for text with no fence."""
    return oracle_discord(text).strip()


RENDERERS = [
    pytest.param(discord_text._strip_steering, oracle_discord, id="discord"),
    pytest.param(telegram_display._strip_steering, oracle_telegram, id="telegram"),
]


@pytest.mark.parametrize(("strip", "oracle"), RENDERERS)
@pytest.mark.parametrize(
    "text",
    [
        pytest.param(f"Here:\n\n{CODE}\n\nDone.", id="no-marker"),
        pytest.param(f"Before\n\n{MARKER}\n\nHere:\n\n{CODE}\n\nDone.", id="marker-before"),
        pytest.param(f"Here:\n\n{CODE}\n\nDone.\n\n{MARKER}", id="marker-after"),
    ],
)
def test_the_blank_lines_inside_a_code_block_are_kept(strip, oracle, text: str) -> None:
    out = strip(text)
    assert "    pass\n\n\ndef b():" in out
    assert CODE in out
    assert "STEERING" not in out


@pytest.mark.parametrize(("strip", "oracle"), RENDERERS)
@pytest.mark.parametrize(
    "block",
    [
        pytest.param("~~~py\na\n\n\n\nb\n~~~", id="tilde"),
        pytest.param("````md\n```\n\n\n\n```\n````", id="four-backticks-around-three"),
    ],
)
def test_every_kind_of_fence_is_read(strip, oracle, block: str) -> None:
    assert strip(f"Here:\n\n{block}\n\nDone.") == f"Here:\n\n{block}\n\nDone."


@pytest.mark.parametrize(("strip", "oracle"), RENDERERS)
def test_a_prose_blank_run_still_collapses(strip, oracle) -> None:
    assert strip("a\n\n\n\nb") == "a\n\nb"
    assert strip(f"a\n\n\n\nb\n\n\n\n{CODE}\n\n\n\nc") == f"a\n\nb\n\n{CODE}\n\nc"


@pytest.mark.parametrize(("strip", "oracle"), RENDERERS)
def test_a_run_that_touches_a_fence_collapses_as_it_does_without_one(strip, oracle) -> None:
    text = "a\n\n\n\n```\nx\n```\n\n\n\nb"
    assert strip(text) == "a\n\n```\nx\n```\n\nb"
    # The closer's own line end counts toward the run after it.
    assert strip("```\nx\n```\n\n\nb") == "```\nx\n```\n\nb"
    assert strip("```\nx\n```\n\nb") == "```\nx\n```\n\nb"


@pytest.mark.parametrize(("strip", "oracle"), RENDERERS)
def test_a_fence_still_streaming_keeps_its_blank_lines(strip, oracle) -> None:
    text = "Here:\n\n```py\ndef a():\n    pass\n\n\ndef b"
    assert strip(text) == text
    assert "    pass\n\n\ndef b" in strip(f"{MARKER}\n\n{text}")


@pytest.mark.parametrize(("strip", "oracle"), RENDERERS)
@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n\n\n",
        "a\n\n\n\nb\n\n\n",
        f"a\n\n\n{MARKER}\n\n\nb",
        "a \u00a0\n\n\n\r\n\n\nb",
        "x ``` y\n\n\n\nz",
        "``` a ` b\n\n\n\nz",
        "    ```\n\n\n\nz",
    ],
)
def test_text_without_a_fence_is_what_it_was(strip, oracle, text: str) -> None:
    assert strip(text) == oracle(text)


def test_the_edges_of_the_text_survive_each_way():
    text = "\n\n\n\n```\nx\n\n\n\ny\n```\n\n\n\n"
    assert discord_text._strip_steering(text) == "\n\n```\nx\n\n\n\ny\n```\n\n"
    assert telegram_display._strip_steering(text) == "```\nx\n\n\n\ny\n```"


def test_rewrite_outside_fences_leaves_fenced_text_to_its_owner():
    from kiro_crew.messaging.split import rewrite_outside_fences

    assert rewrite_outside_fences("a\nb", str.upper) == "A\nB"
    assert rewrite_outside_fences("a\n```\nb\n```\nc\n", str.upper) == "A\n```\nb\n```\nC\n"
    # A fence left open runs to the end: its last line is code, not prose.
    assert rewrite_outside_fences("a\n```\nb\nc", str.upper) == "A\n```\nb\nc"
