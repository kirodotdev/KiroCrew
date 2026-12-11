"""A hard cut does not tear a Markdown link across two chunks.

Each chunk is posted on its own, so a cut inside ``[label](url)`` ends one post with a dead
``[label](https://exa`` and starts the next with the url's tail as plain text.
"""

from __future__ import annotations

import pytest

from kiro_crew.messaging import split as split_module
from kiro_crew.messaging.renderer import chunk_for_transport
from kiro_crew.messaging.split import _Fence, split_markdown_safe, split_markdown_safe_with_tier
from kiro_crew.messaging.transport import TransportCapabilities

LINK = "[the design doc](https://example.com/docs/design/section-44)"
# A url that holds a pair of parentheses of its own.
PAREN_LINK = "[wiki](https://en.wikipedia.org/wiki/Python_(programming_language))"

_ENTRIES = {
    "split_markdown_safe": split_markdown_safe,
    "split_markdown_safe_with_tier": lambda t, n: split_markdown_safe_with_tier(t, n)[0],
    "chunk_for_transport": lambda t, n: chunk_for_transport(
        t, TransportCapabilities(max_message_chars=n)
    ),
}


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
@pytest.mark.parametrize("head", ["", "Summary\n"], ids=["long-line", "behind-heading"])
@pytest.mark.parametrize("link", [LINK, PAREN_LINK], ids=["link", "paren-url"])
def test_no_budget_offset_tears_a_link(link, head, entry):
    """The budget falls on every character of the link: label, seam, url and closing paren.

    Behind a heading under a quarter of the budget, a paragraph that fits one post alone
    is still cut mid-line, which is the other way the budget lands inside a link.
    """
    for lead in range(25, 110):
        text = head + "x" * lead + " " + link + " ok"
        chunks = _ENTRIES[entry](text, 100)

        assert all(len(c) <= 100 for c in chunks), (lead, chunks)
        assert "".join("".join(chunks).split()) == "".join(text.split()), (lead, chunks)
        assert any(link in c for c in chunks), (lead, chunks)


@pytest.mark.parametrize(
    "marked,moves",
    [
        pytest.param("see [label te|xt", True, id="label-open"),
        pytest.param("see [REDACTED: cred|ential] x", True, id="credential-placeholder"),
        pytest.param("see [label]|(https://e.com) x", True, id="between-label-and-url"),
        pytest.param("see [w](https://e.com/a_(b)|) x", True, id="paren-pair-closed-link-open"),
        pytest.param("see [label](https://e.com)| x", False, id="link-closed"),
        pytest.param("see [w](https://e.com/a_(b))| x", False, id="paren-pair-link-closed"),
        pytest.param("see [1]| and more", False, id="bracket-pair-without-a-url"),
        pytest.param("see \\[label te|xt", False, id="escaped"),
        pytest.param("see ![alt](https://e.com/a|bc) x", False, id="image"),
        pytest.param("the `[` key te|xt", False, id="inside-a-code-span"),
        pytest.param("see\u200d[label te|xt", False, id="after-a-joiner"),
        pytest.param("````abc see [label](https://e.com/a`b|c", False, id="after-a-fence-opener"),
    ],
)
def test_a_cut_moves_back_to_the_link_it_would_tear(marked, moves):
    """The ``|`` marks the budget; the pull back lands on the ``[`` or the cut stays put."""
    width = marked.index("|")
    frag = marked.replace("|", "")

    pulled = split_module._before_an_open_link(None, frag, width, 1)
    assert pulled == (frag.index("[") if moves else width)


def test_the_cut_stays_inside_a_fence_and_under_the_floor():
    frag = "ab [label text"
    fence = _Fence(char="`", length=3, opener="```")

    pull_back = split_module._before_an_open_link
    assert pull_back(None, frag, 12, 3) == 3
    assert pull_back(None, frag, 12, 4) == 12
    assert pull_back(fence, frag, 12, 3) == 12


@pytest.mark.parametrize("lead", ["~~~", "````"])
def test_the_info_string_of_a_fence_opener_is_not_markdown(lead):
    text = lead + "x" * 40 + " [label](https://example.com/" + "u" * 120

    assert split_markdown_safe(text, 100)[0] == text[:100]


def test_sealed_chunks_stay_stable_as_a_link_grows_across_the_budget():
    corpus = f"Sources: {LINK} and {PAREN_LINK} then [x](y) [z] (w) ![i](https://i.example/a.png)"
    for limit in range(24, 61, 3):
        sealed: list[str] = []
        for end in range(1, len(corpus) + 1):
            chunks = split_markdown_safe(corpus[:end], limit)
            assert chunks[: len(sealed)] == sealed, (limit, end)
            assert all(len(c) <= limit for c in chunks), (limit, end)
            assert "".join("".join(chunks).split()) == "".join(corpus[:end].split())
            sealed = chunks[:-1]
