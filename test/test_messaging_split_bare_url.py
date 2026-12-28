"""A hard cut does not tear a bare url across two chunks.

Every chat platform links a bare ``https://...`` by itself. A cut inside one ends the
first post with a WORKING link to the wrong page (the url's head) and opens the next post
with the url's tail as plain text, so the cut moves back to the url's start the way it
does for a Markdown ``[label](url)``.
"""

from __future__ import annotations

import pytest

from kiro_crew.messaging.renderer import chunk_for_transport
from kiro_crew.messaging.split import split_markdown_safe, split_markdown_safe_with_tier
from kiro_crew.messaging.transport import TransportCapabilities

URL = "https://github.com/kirodotdev/KiroCrew/actions/runs/123456789/job/987654321"
WWW = "www.example.com/docs/design/section-44"

_ENTRIES = {
    "split_markdown_safe": split_markdown_safe,
    "split_markdown_safe_with_tier": lambda t, n: split_markdown_safe_with_tier(t, n)[0],
    "chunk_for_transport": lambda t, n: chunk_for_transport(
        t, TransportCapabilities(max_message_chars=n)
    ),
}


def _torn(chunks: list[str], url: str) -> list[str]:
    """Chunks that END in a proper head of *url*: a live link to the wrong page."""
    return [
        c for c in chunks if any(c.endswith(url[:k]) for k in range(len("https://x"), len(url)))
    ]


@pytest.mark.parametrize("entry", sorted(_ENTRIES))
@pytest.mark.parametrize("head", ["", "Summary\n"], ids=["long-line", "behind-heading"])
@pytest.mark.parametrize(
    "shape",
    [URL, f"({URL})", WWW],
    ids=["bare-url", "url-in-parentheses", "www-url"],
)
def test_no_budget_offset_tears_a_bare_url(shape, head, entry):
    """The budget falls on every character of the url, scheme to last digit."""
    url = shape.strip("()")
    for lead in range(30, 140 - len(shape) // 2):
        text = head + "x" * lead + " see " + shape + " ok"
        chunks = _ENTRIES[entry](text, 140)

        assert all(len(c) <= 140 for c in chunks), (lead, chunks)
        assert "".join("".join(chunks).split()) == "".join(text.split()), (lead, chunks)
        assert not _torn(chunks, url), (lead, chunks)
        assert any(url in c for c in chunks), (lead, chunks)


def test_a_discord_sized_paragraph_keeps_its_log_link_whole():
    """A 1,800-character Discord budget and one long paragraph naming a CI run."""
    prose = ("The build failed on the release branch, and the log is long. " * 40)[:1750]
    text = prose + " Full log: " + URL + " and then more words follow here."

    chunks = split_markdown_safe(text, 1800)

    assert len(chunks) == 2
    assert not _torn(chunks, URL), chunks
    assert URL in chunks[1]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("x" * 30 + " `see " + URL + "` ok", id="inside-a-code-span"),
        pytest.param(URL + "/" + "y" * 200, id="longer-than-a-chunk"),
        pytest.param("x" * 30 + " see [the run](" + URL + ") ok", id="markdown-link-url"),
    ],
)
def test_the_cut_stays_where_a_url_cannot_move(text):
    """No live link to move, or the url fills more than a chunk: the chunks still rejoin."""
    chunks = split_markdown_safe(text, 60)
    assert "".join("".join(chunks).split()) == "".join(text.split())
    assert all(len(c) <= 60 for c in chunks)


def test_the_url_inside_a_fence_is_code_and_is_cut_on_lines_only():
    text = "```\n" + "\n".join(f"{URL}?n={i}" for i in range(6)) + "\n```\n"
    for chunk in split_markdown_safe(text, 200):
        assert chunk.startswith("```") and chunk.rstrip().endswith("```")


def test_sealed_chunks_stay_stable_as_a_url_grows_across_the_budget():
    corpus = f"Runs: {URL} and ({URL}) then {WWW} done [x](y) awww.no"
    for limit in range(40, 101, 7):
        sealed: list[str] = []
        for end in range(1, len(corpus) + 1):
            chunks = split_markdown_safe(corpus[:end], limit)
            assert chunks[: len(sealed)] == sealed, (limit, end)
            assert all(len(c) <= limit for c in chunks), (limit, end)
            assert "".join("".join(chunks).split()) == "".join(corpus[:end].split())
            sealed = chunks[:-1]


@pytest.mark.parametrize(
    "shape",
    [URL, "HTTP://EXAMPLE.COM/A/B/C/D/E", WWW, f"<{URL}>"],
    ids=["https", "upper-case-http", "www", "angle-autolink"],
)
def test_a_cut_inside_the_scheme_moves_back_to_the_url(shape):
    """The budget lands on each character of ``https://`` or ``www.`` itself."""
    url = shape.strip("<>")
    lead = "x" * 60 + " see "
    for limit in range(len(lead) + 1, len(lead) + 10):
        chunks = split_markdown_safe(lead + shape + " ok", limit + len(url))
        assert any(shape in c for c in chunks), (limit, chunks)
        assert not any(c.endswith("<") for c in chunks), (limit, chunks)


@pytest.mark.parametrize(
    "prose",
    ["数据管道在发布分支上失败了，日志很长。" * 3, "build 🚀 failed 👩‍💻 on main ✅ " * 3],
    ids=["cjk", "emoji"],
)
def test_a_url_in_mixed_script_prose_stays_whole(prose):
    """CJK and emoji prose: the cut still leaves the url whole and every glyph intact."""
    for limit in range(len(URL) * 4 // 3 + 2, len(prose) + len(URL) + 4):
        text = prose + " " + URL + " 完成"
        chunks = split_markdown_safe(text, limit)
        assert all(len(c) <= limit for c in chunks), (limit, chunks)
        assert "".join("".join(chunks).split()) == "".join(text.split()), (limit, chunks)
        assert not _torn(chunks, URL), (limit, chunks)


@pytest.mark.parametrize("after", [0, 1, 2])
def test_a_url_ending_right_at_the_limit_stays_whole(after):
    """The budget falls on the url's last character or just past it."""
    text = "x" * 60 + " see " + URL + " and more words after it"
    limit = len("x" * 60 + " see " + URL) - 1 + after
    chunks = split_markdown_safe(text, limit)
    assert not _torn(chunks, URL), chunks
    assert any(URL in c for c in chunks), chunks


@pytest.mark.parametrize("glue", ["(", ","])
def test_a_scheme_cut_after_an_earlier_url_in_the_same_word_moves_back(glue):
    """``...aaaa(htt|ps://two...``: the earlier url sits below the quarter floor. (After a
    ``=`` the second scheme is part of the first url's query, so it starts nothing.)"""
    second = "https://two.example/" + "y" * 10
    text = "ab https://one.example/" + "a" * 16 + glue + second + " ok"
    start = text.index(second)
    for limit in range(start + 1, start + len("https://") + 1):
        chunks = split_markdown_safe(text, limit)
        assert any(second in c for c in chunks), (limit, chunks)


@pytest.mark.parametrize(
    "shape",
    [f"**{URL}**", f"_{URL}_", f"Log:{URL}", f"--{URL}"],
    ids=["bold", "underscore", "label-colon", "dashes"],
)
def test_a_url_glued_to_markup_or_a_label_is_kept_whole(shape):
    """Emphasis, a ``label:`` or ``--`` before the url: the url still starts there."""
    lead = "x" * 60 + " see "
    for limit in range(len(shape) + 4, len(lead) + len(shape)):
        chunks = split_markdown_safe(lead + shape + " ok", limit)
        assert not _torn(chunks, URL), (limit, chunks)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.example.com/docs/design/section-44/more/path",
        "https://web.archive.org/web/2020/https://example.com/docs/a/b/c/d",
        "https://a.example/r?to=https://b.example/docs/x/y/z",
    ],
    ids=["https-www", "url-in-a-path", "url-in-a-query"],
)
def test_a_scheme_inside_a_url_does_not_start_a_new_one(url):
    """``www.`` after ``https://``, or a url nested in a path or query, is part of the
    url already open: the cut moves back to the outer url's start."""
    lead = "x" * 60 + " see "
    for limit in range(len(lead) + 9, len(lead) + len(url)):
        chunks = split_markdown_safe(lead + url + " ok", limit)
        assert not _torn(chunks, url), (limit, chunks)


def test_a_url_right_after_cjk_prose_moves_back_from_inside_its_scheme():
    text = "说明" * 40 + "见" + URL + " 完成"
    at = text.index("https")
    for limit in range(at + 2, at + len("https://") + 1):
        chunks = split_markdown_safe(text, limit + len(URL))
        assert any(URL in c for c in chunks), (limit, chunks)


def test_a_cut_past_a_url_in_unspaced_cjk_prose_is_not_moved_back():
    """No whitespace ends the url in CJK prose; its first CJK character does."""
    text = "数" * 80 + "https://x.io/a，" + "中文" * 200
    assert split_markdown_safe(text, 200)[0] == text[:200]


def test_the_url_the_cut_is_inside_moves_back_not_an_earlier_one_in_the_same_word():
    """Two urls in one whitespace-free run: the earlier one sits below the quarter floor."""
    first = "https://one.example/aaaa)("
    limit = 80
    for tail in range(10, 40):
        second = "https://two.example/" + "y" * tail
        text = "x" * 30 + " " + first + second + " ok"
        if len(text) <= limit:
            continue
        chunks = split_markdown_safe(text, limit)
        assert not _torn(chunks, second), (tail, chunks)


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_a_message_at_the_limit_is_unchanged_and_one_over_keeps_the_url(delta):
    """One under and at the limit: one part, byte for byte. One over: the url stays whole."""
    text = "x" * 60 + " see " + URL + " ok"
    limit = len(text) - delta
    chunks = split_markdown_safe(text, limit)
    if delta <= 0:
        assert chunks == [text]
    else:
        assert len(chunks) == 2 and not _torn(chunks, URL), chunks
