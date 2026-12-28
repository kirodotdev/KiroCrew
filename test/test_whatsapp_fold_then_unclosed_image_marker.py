"""After a fold, a WhatsApp reply keeps the words after an image opener that never closes.

A frame hides an unclosed ``![`` (``Great news![1]``) and what follows; the finished
reply shows it again. Below a fold the last segment keeps those words unless the whole
turn keeps other words than its parts, so a seam that only changes how a line looks (a
heading or bullet marker, a link or table cut in two) keeps them too.
"""

from __future__ import annotations

import pytest
from test_whatsapp_fold_inside_table import RECEIPT
from test_whatsapp_fold_inside_table import _screen as _fold_screen

INTRO = "I checked the pipeline after your change and read the logs.\n\n"
TAIL = "\n\nGreat news![1] The migration finished and all 214 tests pass."


async def _screen(before: str, after: str) -> list[str]:
    """Stream *before*, fold, stream *after*, end the turn; the chat, top to bottom."""
    return await _fold_screen(before, reply=before + after)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "before,after",
    [
        pytest.param(INTRO + "## Res", "ults" + TAIL, id="heading-marker-at-the-seam"),
        pytest.param(INTRO + "- Upload fixed\n- Ex", "port fixed" + TAIL, id="bullet-at-the-seam"),
        pytest.param(
            INTRO + "See [the CI",
            " run](https://ci.example.com/4411) for details." + TAIL,
            id="link-cut-by-the-seam",
        ),
        pytest.param(
            INTRO + "| job | state |\n|---|---|\n| build | ok |\n",
            "| test | ok |" + TAIL,
            id="table-cut-by-the-seam",
        ),
    ],
)
async def test_words_after_an_unclosed_opener_below_a_fold_reach_the_chat(
    before: str, after: str
) -> None:
    screen = await _screen(before, after)
    text = "\n".join(screen)
    assert text.count("The migration finished and all 214 tests pass.") == 1, screen
    assert screen.index(RECEIPT) < len(screen) - 1, screen


@pytest.mark.asyncio
async def test_an_opener_that_starts_a_list_item_keeps_the_item_and_the_rest() -> None:
    """The fold lands after the opener, so the seal cuts before its word."""
    screen = await _screen(
        INTRO + "- Done![1] The migration fin",
        "ished and all 214 tests pass.\n- The flaky test is gone too.",
    )
    text = "\n".join(screen)
    assert text.count("The migration finished and all 214 tests pass.") == 1, screen
    assert text.count("The flaky test is gone too.") == 1, screen


@pytest.mark.asyncio
async def test_a_plain_seam_is_unchanged() -> None:
    """Unchanged: a seam inside a sentence already read the same apart."""
    screen = await _screen(INTRO + "The upload is fi", "xed now." + TAIL)
    assert screen[-1] == "fixed now." + TAIL, screen


@pytest.mark.asyncio
async def test_reasoning_whose_tag_a_colour_code_splits_stays_hidden_below_a_fold() -> None:
    """The check reads the text screened as the reply is, colour codes stripped first."""
    screen = await _screen(
        INTRO + "<think\x1b[0ming> plan ![x</thinking>",
        "](</data/p.png>) Answer text ![1] private reasoning here",
    )
    text = "\n".join(screen)
    assert "private reasoning" not in text and "Answer text" in text, screen
