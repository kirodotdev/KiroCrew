"""The Discord and Telegram renderers strip an unclosed steer marker in linear time.

Each renderer removes a trailing ``[STEERING …`` fragment that is still streaming.
The original tail literals, kept below as the oracle and run on the whole text as
before, define the result; the renderers must return the same text for every input,
and a text with many openers and a closing bracket at the end must cost them linear
time, because the render runs on every streamed frame.
"""

from __future__ import annotations

import random
import re

import pytest

from conftest import assert_rejected_without_backtracking
from kiro_crew.discord import renderer_text as discord_text
from kiro_crew.messaging.steer_ack import strip_steering_acks
from kiro_crew.telegram import renderer_display as telegram_display

#: Each renderer's unclosed-frame literal before the tail was bounded, oracle only.
OLD_DISCORD_TAIL = re.compile(r"\[STEERING\b[^\]\r\n]*$")
OLD_TELEGRAM_TAIL = re.compile(r"\[STEERING\b[^\]]*$")


def oracle_discord(text: str) -> str:
    cleaned = OLD_DISCORD_TAIL.sub("", strip_steering_acks(text))
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def oracle_telegram(text: str) -> str:
    cleaned = OLD_TELEGRAM_TAIL.sub("", strip_steering_acks(text))
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


RENDERERS = [
    pytest.param(discord_text._strip_steering, oracle_discord, id="discord"),
    pytest.param(telegram_display._strip_steering, oracle_telegram, id="telegram"),
]

PINNED = [
    "",
    "plain text",
    "hello [STEERING pause the plan",
    "hello [STEERING pause the plan\n",
    "hello [STEERING pause the plan\n\n",
    "hello [STEERING pause the plan\r\n",
    "hello [STEERING pause the plan\r",
    "hello [STEERING pause\nthe plan",
    "hello [STEERING",
    "hello [STEERING\n",
    "[STEERINGX tail",
    "[STEERING_ tail",
    "[STEERING\u00e9 tail",
    "[STEERING steer-4a2f: x] then [STEERING steer-9b1c: y",
    "[STEERING steer-4a2f: x]\n\n\n\nafter",
    "[STEERING a [STEERING b] c",
    "[STEERING a [STEERING b",
    "[STEERING a [STEERING b] [STEERING c",
    "[STEERING a [STEERING b\n[STEERING c]",
    "[STEERING a\n[STEERING b",
    "[STEERING a\n[STEERING b\n",
    "[STEERING a\r[STEERING b\r\n",
    "[STEERING a]\n",
    "[STEERING a\n]\n",
    "x\n\n\n\n[STEERING a",
    "[STEERING a" * 5 + "]",
    "[STEERING a" * 5 + "\n",
    "[STEERING a" * 5 + "]\n",
]

TOKENS = [
    "[STEERING",
    "[STEERING ",
    "[STEERING a",
    "[STEERINGX",
    "[STEERING_",
    "[STEERING\u00e9",
    "[STEERING steer-4a2f: x]",
    "[STEERING steer-4a2f: x",
    "]",
    "[",
    "\n",
    "\n\n",
    "\r",
    "\r\n",
    " ",
    "text",
    "a b",
]


def _random_texts(count: int) -> list[str]:
    rng = random.Random(20261128)
    return ["".join(rng.choice(TOKENS) for _ in range(rng.randint(0, 9))) for _ in range(count)]


@pytest.mark.parametrize(("renderer", "oracle"), RENDERERS)
@pytest.mark.parametrize("text", PINNED)
def test_a_pinned_input_renders_as_the_original_tail_did(renderer, oracle, text):
    assert renderer(text) == oracle(text)


@pytest.mark.parametrize(("renderer", "oracle"), RENDERERS)
def test_seeded_random_inputs_render_as_the_original_tail_did(renderer, oracle):
    texts = _random_texts(3000)
    assert len(texts) >= 3000
    for text in texts:
        assert renderer(text) == oracle(text), repr(text)


@pytest.mark.parametrize(("renderer", "oracle"), RENDERERS)
def test_a_text_with_many_unclosed_openers_and_a_final_bracket_renders_in_linear_time(
    renderer, oracle
):
    assert oracle("[STEERING a" * 5 + "]") == "[STEERING a" * 5 + "]"

    def reject(text: str) -> None:
        assert renderer(text) == text

    assert_rejected_without_backtracking(reject, lambda n: "[STEERING a" * n + "]")
