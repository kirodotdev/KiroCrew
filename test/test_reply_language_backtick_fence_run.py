"""A pasted fence of four or more backticks is left out of the person's typed words.

The chat draws a four-backtick fence that holds a three-backtick block as one code
block. The reply-language judgement (``reply_language.detect``) and the session
card's sample of what the person typed (``card_lifecycle._card_language``) drop it
whole, so the inner block's commands are not read as the person's own words.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.card_lifecycle import _card_language
from kiro_crew.reply_language import FOLLOW_USER, detect

README = (
    "Here's the README:\n\n"
    "````markdown\n# Project\n```bash\nnpm install\nnpm run build\nnpm test\n```\n````\n"
)
SNIPPET = "```sh\nnpm install\nnpm run build\nnpm test\n```"
TYPED = "帮我保存一下"
LEAKED = "sh npm install npm run build npm test `"


def _sample(text: str) -> str | None:
    language = _card_language([{"role": "user", "text": text}], "")
    return None if language is None else language["user_wrote"]


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("帮我把这个保存一下", "zh"),
        ("これを保存してください", "ja"),
        ("이것을 저장해 주세요", "ko"),
    ],
    ids=["chinese", "japanese", "korean"],
)
def test_a_readme_holding_a_snippet_is_judged_on_the_typed_words(typed, expected):
    assert detect(README + typed) == expected


def test_the_card_sample_leaves_the_readme_out():
    assert _sample(README + "帮我把这个保存一下") == "Here's the README: 帮我把这个保存一下"


# Each request is judged Chinese, and its card sample holds only what was typed,
# once the whole four-backtick block is dropped. Read as typed words, as on main,
# the inner block's commands judge it FOLLOW_USER.
DROPPED = [
    pytest.param(f"````md\n{SNIPPET}\n````\n{TYPED}", TYPED, id="nested"),
    pytest.param(f"````md\n{SNIPPET}\n``````\n{TYPED}", TYPED, id="longer-closer"),
    pytest.param(
        f"````md\n````sh\nnpm install npm run build\n````\n{TYPED}",
        TYPED,
        id="info-after-a-long-run",
    ),
    pytest.param(f" ````md\n{SNIPPET}\n ````\n{TYPED}", TYPED, id="one-space-indent"),
    pytest.param(f"   ````md\n{SNIPPET}\n   ````\n{TYPED}", TYPED, id="three-space-indent"),
    pytest.param(
        f"````md\n{SNIPPET}\n````\n先看这个\n````md\n{SNIPPET}\n````\n{TYPED}",
        f"先看这个 {TYPED}",
        id="two-blocks",
    ),
    pytest.param(
        f"````md\r\n```sh\r\nnpm install\r\nnpm run build\r\n```\r\n````\r\n{TYPED}",
        TYPED,
        id="crlf",
    ),
    # The chat closes on a run followed by any white space, an ideographic space too.
    pytest.param(
        f"````md\n{SNIPPET}\n````\u3000\n{TYPED}", TYPED, id="ideographic-space-after-the-closer"
    ),
    # A fence that never closes runs to the end, as a three-backtick one does, one
    # opened on the last line too.
    pytest.param(f"{TYPED}\n````md\n{SNIPPET}\n", TYPED, id="never-closes"),
    pytest.param(
        f"{TYPED}\n``````sh npm install npm run build npm test", TYPED, id="opened-on-the-last-line"
    ),
]


@pytest.mark.parametrize(("text", "sample"), DROPPED)
def test_a_long_fence_is_dropped_whole_from_the_judgement(text, sample):
    assert detect(text) == "zh"


@pytest.mark.parametrize(("text", "sample"), DROPPED)
def test_a_long_fence_is_dropped_whole_from_the_card_sample(text, sample):
    assert _sample(text) == sample


def test_an_empty_long_fence_is_dropped_from_the_card_sample():
    assert _sample(f"````\n````\n{TYPED}") == TYPED


# These read as before at both readers: three-backtick runs, runs inside a line, an
# unpaired one before a four-backtick fence, a four-backtick fence after four spaces,
# a tab or a quote marker (the shortcuts on ``CODE_SPANS``), and a ~~~ block, which
# is not code to either reader.
KEPT = [
    pytest.param(
        f"{TYPED}\n{SNIPPET}\nnpm run lint please",
        f"{TYPED} npm run lint please",
        FOLLOW_USER,
        id="three-backtick-block",
    ),
    pytest.param(f"{TYPED}\n```sh\nnpm test", TYPED, "zh", id="three-backtick-never-closes"),
    pytest.param(
        f"运行 ```npm test``` 之后{TYPED}", f"运行 之后{TYPED}", "zh", id="runs-in-a-line"
    ),
    pytest.param(
        f"{TYPED}，用 ```` 包住 ``` 就行", f"{TYPED}，用 就行", "zh", id="long-run-in-a-line"
    ),
    pytest.param(
        f"先用 ``` 包住代码。\n\n````md\n{SNIPPET}\n````\n{TYPED}",
        "先用 `md",
        "zh",
        id="unpaired-run-before-a-long-fence",
    ),
    pytest.param(
        f"    ````md\n{SNIPPET}\n    ````\n{TYPED}",
        f"{LEAKED} {TYPED}",
        FOLLOW_USER,
        id="four-space-indent",
    ),
    pytest.param(f"\t````md\n{SNIPPET}\n````\n{TYPED}", f"{LEAKED} {TYPED}", FOLLOW_USER, id="tab"),
    pytest.param(
        f"> ````md\n> ```sh\n> npm install\n> npm run build\n> npm test\n> ```\n> ````\n{TYPED}",
        f"> sh > npm install > npm run build > npm test > ` {TYPED}",
        FOLLOW_USER,
        id="in-a-quote",
    ),
    pytest.param(
        f"~~~~md\n~~~sh\nnpm install\nnpm run build\n~~~\n~~~~\n{TYPED}",
        f"~~~~md ~~~sh npm install npm run build ~~~ ~~~~ {TYPED}",
        FOLLOW_USER,
        id="tildes",
    ),
]


@pytest.mark.parametrize(("text", "sample", "judged"), KEPT)
def test_other_runs_are_judged_as_before(text, sample, judged):
    assert detect(text) == judged


@pytest.mark.parametrize(("text", "sample", "judged"), KEPT)
def test_other_runs_keep_their_card_sample(text, sample, judged):
    assert _sample(text) == sample
