"""A run with no whitespace in it: minified JSON or code, base64, a long log line.

Each chunk is formatted into one entity-extraction prompt, so a run the chunker
cannot split makes one chunk and one prompt the size of the file. Whitespace costs
nothing in the chunk size, so a long whitespace run reaches the prompt collapsed.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from kiro_crew.knowledge import chunker as chunker_mod
from kiro_crew.knowledge import extractor as extractor_mod
from kiro_crew.knowledge import ingestion
from kiro_crew.knowledge.chunker import CHUNK_OVERLAP, CHUNK_TOKEN_SIZE, HeadingAwareChunker


def _minified() -> str:
    """About 118,000 characters and no whitespace: fewer pieces than MAX_CHUNKS_PER_FILE,
    so no stored chunk is a merge of several."""
    return json.dumps(
        [{"id": i, "name": f"item-{i}", "tags": ["a", "b"]} for i in range(2500)],
        separators=(",", ":"),
    )


_BLOB = "QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo" * 400  # 14,000 characters, no space

#: Characters at about 4 per token: a piece's budget, and the overlap in front of it.
_PIECE_CHARS = 4 * CHUNK_TOKEN_SIZE
_OVERLAP_CHARS = 4 * CHUNK_OVERLAP

#: (text before the run, the run, text after it), one file per chunker the ingest
#: dispatches to: plain text, code and markdown. Each payload in this module is built by
#: the test that reads it, never at import.
_FILES = {
    "data.json": lambda: ("", _minified(), ""),
    "app.log": lambda: ("", _minified(), ""),
    "bundle.js": lambda: ("", _minified(), "\n"),
    "module.ts": lambda: ("export const a = 1;\n", _minified(), "\nexport const b = 2;\n"),
    "pieces.js": lambda: ("", "x" * (3 * _PIECE_CHARS), "\n\n"),  # three full pieces
    "notes.md": lambda: ("# Data\n\n", _minified(), ""),
    "blob.txt": lambda: ("intro\n", _BLOB, "\noutro"),
}


def _squeeze(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize("name", sorted(_FILES))
def test_a_long_run_is_cut_into_pieces_within_the_chunk_size(name):
    before, run, after = _FILES[name]()
    text, ext = before + run + after, os.path.splitext(name)[1]
    bound = _PIECE_CHARS + len(before) + len(after)
    chunks = ingestion._run_chunker(HeadingAwareChunker(), ext, text, name)
    assert len(chunks) > 1
    assert all(c["content"].strip() for c in chunks)
    assert max(len(c["content"]) for c in chunks) <= _OVERLAP_CHARS + 1 + bound
    whole = ingestion._run_chunker(HeadingAwareChunker(overlap=0), ext, text, name)
    assert max(len(c["content"]) for c in whole) <= bound
    assert _squeeze("".join(c["content"] for c in whole)) == _squeeze(text)


@pytest.mark.parametrize(
    "target, overlap, text",
    [
        (CHUNK_TOKEN_SIZE, CHUNK_OVERLAP, "x" * 4100 + "\ndone"),
        (200, 20, "x" * 2400),
        (100, 20, "a" * 900 + "漢"),  # cut at the chunk size: its slices are words
    ],
)
def test_the_overlap_taken_from_a_piece_of_a_long_run_stays_within_its_budget(
    target, overlap, text
):
    chunks = HeadingAwareChunker(target_size=target, overlap=overlap).chunk(text)
    assert len(chunks) > 1
    assert all(len(c["content"].split("\n", 1)[0]) <= 4 * overlap for c in chunks[1:])


def test_a_cut_code_line_keeps_every_character_when_its_slices_are_merged():
    line = "    payload = '" + "Zm9v" * 45_000 + "' + suffix"
    chunks = HeadingAwareChunker().chunk_code(line)
    assert 1 < len(chunks) <= chunker_mod.MAX_CHUNKS_PER_FILE
    assert {(c["line_start"], c["line_end"]) for c in chunks} == {(1, 1)}
    assert "".join(c["content"] for c in chunks) == line


def test_code_lines_around_a_cut_line_cite_their_own_lines():
    chunks = HeadingAwareChunker().chunk_code("a = 1\n" + _minified() + "\nb = 2\n")
    spans = [(c["line_start"], c["line_end"]) for c in chunks]
    assert spans == [(1, 2)] + [(2, 2)] * (len(chunks) - 2) + [(2, 4)]
    assert chunks[0]["content"].startswith("a = 1\n")
    assert chunks[-1]["content"].endswith("\nb = 2\n")


_URL = "https://example.com/docs/" + "a1b2c3d4" * 12  # 121 characters, no space
_SHA = "0123456789abcdef" * 4

#: Ordinary text whose longest runs are URLs and hashes: (chunker method, its text).
_ORDINARY = {
    "prose": (
        "chunk",
        lambda: "\n\n".join(
            " ".join(f"Step {p}.{s} reads {_URL} and checks {_SHA}." for s in range(12))
            for p in range(30)
        ),
    ),
    "log": (
        "chunk",
        lambda: "\n".join(
            f"2026-12-30T10:{i // 60:02d}:{i % 60:02d}Z INFO job={i:05d} sha={_SHA} url={_URL} done"
            for i in range(500)
        ),
    ),
    "markdown": (
        "chunk_markdown",
        lambda: "\n\n".join(
            f"## Part {h}\n\n"
            + "\n\n".join(f"Paragraph {p} links {_URL} and names {_SHA}." for p in range(n))
            for h, n in enumerate((3, 12, 90, 6))
        ),
    ),
    "code": (
        "chunk_code",
        lambda: "\n\n".join(
            f"def handler_{f}(event):\n"
            + "\n".join(
                f"    value_{k} = fetch('{_URL}', digest='{_SHA}', step={k})" for k in range(n)
            )
            + "\n    return event"
            for f, n in enumerate((4, 30, 300, 8))
        ),
    ),
}

#: (line_start, line_end, len(content)) of each chunk, taken from main before the
#: change: nothing may move.
_ORDINARY_EXPECTED = {
    "prose": [(1, 13, 17995), (15, 27, 22750), (29, 41, 22808), (43, 55, 22808), (57, 59, 9893)],
    "log": [
        (1, 102, 24071),
        (103, 204, 30171),
        (205, 306, 30171),
        (307, 408, 30171),
        (409, 500, 27811),
    ],
    "markdown": [(1, 33, 3278), (35, 209, 18965), (211, 215, 652), (217, 229, 1311)],
    "code": [(1, 40, 7871), (41, 164, 28337), (165, 288, 28767), (289, 353, 14176)],
}


@pytest.mark.parametrize("name", sorted(_ORDINARY))
def test_ordinary_text_keeps_the_chunks_it_had(name):
    method, text = _ORDINARY[name]
    chunks = getattr(HeadingAwareChunker(), method)(text())
    got = [(c["line_start"], c["line_end"], len(c["content"])) for c in chunks]
    assert got == _ORDINARY_EXPECTED[name]


def test_an_overlap_of_whole_words_keeps_a_url_that_fits_its_budget():
    text = "word " * 600 + _URL + "\n\n" + "more " * 600
    chunks = HeadingAwareChunker(overlap=10).chunk(text)
    assert len(chunks) == 2
    assert chunks[1]["content"].split("\n", 1)[0] == " ".join(["word"] * 6 + [_URL])


def test_a_tiny_chunk_size_cuts_a_run_into_a_bounded_number_of_slices():
    run, cap = "x" * 1_000_000, chunker_mod.MAX_CHUNKS_PER_FILE * chunker_mod.MAX_MERGE_WIDTH
    tiny = HeadingAwareChunker(target_size=1, overlap=0)
    slices = tiny._cut_run(run, [0])
    assert len(slices) == cap + 1 and "".join(slices) == run
    # Below the cap a run is cut at the chunk size, as an unspaced one is on main.
    assert tiny._cut_run("漢字" * 3, [0]) == list("漢字" * 3)
    assert len(HeadingAwareChunker(target_size=100)._cut_run("a" * 900 + "漢", [0])) == 3
    assert len(HeadingAwareChunker(target_size=100)._cut_run("Zm9v" * 1_000, [0])) == 10
    chunks = tiny.chunk(run)
    assert len(chunks) == chunker_mod.MAX_CHUNKS_PER_FILE
    assert chunks[0]["partial"] == (0, 1)


def test_cutting_stops_past_the_pieces_a_document_keeps(monkeypatch):
    cap = chunker_mod.MAX_CHUNKS_PER_FILE * chunker_mod.MAX_MERGE_WIDTH
    text = "\n".join(["Zm9v" * 500] * 300)  # 300 lines of 2,000 characters
    tiny = HeadingAwareChunker(target_size=1, overlap=0)
    # The first line is cut into the cap's slices and the rest of it; no other line is.
    assert len(tiny._recursive_split(text, chunker_mod._SEPARATORS)) == cap + 300
    seen, real = [], chunker_mod._fit_cap
    monkeypatch.setattr(
        chunker_mod,
        "_fit_cap",
        lambda chunks, joins=None: seen.append(len(chunks)) or real(chunks, joins),
    )
    assert len(tiny.chunk_code(text)) == chunker_mod.MAX_CHUNKS_PER_FILE
    assert seen == [cap + 300]


def test_a_cut_code_line_of_many_words_stops_at_the_pieces_a_document_keeps():
    cap = chunker_mod.MAX_CHUNKS_PER_FILE * chunker_mod.MAX_MERGE_WIDTH
    line = "f(); " * 100_000 + "'" + "Zm9v" * 2_000 + "'"
    slices = HeadingAwareChunker(target_size=1, overlap=0)._cut_line(line, [0])
    assert len(slices) == cap + 1 and "".join(slices) == line
    assert set(slices[:-1]) == {"f(); "}  # its words count toward the chunk size
    # At the default size the words before the long run are cut every chunk too.
    pieces = HeadingAwareChunker()._cut_line(line, [0])
    assert max(len(s) for s in pieces) <= _PIECE_CHARS and "".join(pieces) == line


def test_a_code_line_of_runs_that_each_fit_is_cut_between_them():
    line = "x = [" + ", ".join(["'" + "Zm9v" * 500 + "'"] * 30) + "]"
    chunks = HeadingAwareChunker().chunk_code(line)
    assert len(chunks) > 1 and max(len(c["content"]) for c in chunks) <= _PIECE_CHARS
    assert "".join(c["content"] for c in chunks) == line
    # The end of a cut run is still priced by its characters: 800 + 3,000 do not fit.
    slices = HeadingAwareChunker()._cut_line("a" * 4_000 + " " + "b" * 3_000, [0])
    assert [len(s) for s in slices] == [_PIECE_CHARS, 801, 3_000]


def test_an_overlap_after_the_end_of_a_cut_run_keeps_the_whole_words():
    # More pieces than MAX_CHUNKS_PER_FILE, so one chunk holds the run's end and the URL.
    text = "y" * 160_100 + "\n" + _URL + "\n" + "z" * 6_400
    chunks = HeadingAwareChunker(overlap=20).chunk(text)
    assert any(c["content"].startswith(_URL + "\nz") for c in chunks)


def _spaces() -> str:
    return " " * 100_000


_FULL_LINE = "f(); " * 616  # a line of one chunk's tokens
_CJK_LINE = ("漢字 " * 900).rstrip()  # 1,800 tokens of two-character labels

_BLANK_TAILS = {
    "after-the-last-chunk": lambda: "\n".join([_FULL_LINE] * 3 + [_spaces()]),
    "before-the-first-boundary": lambda: (
        _spaces() + "\nfunction f() { return '" + "Zm9v" * 2_500 + "'; }\n"
    ),
}


@pytest.mark.parametrize("case", sorted(_BLANK_TAILS))
def test_blank_lines_too_many_for_one_chunk_stay_out_of_every_prompt(case):
    # 100,000 spaces stay a chunk of their own, as on main: extraction skips it.
    text = _BLANK_TAILS[case]()
    chunks = HeadingAwareChunker().chunk_code(text)
    assert max(len(c["content"]) for c in chunks if c["content"].strip()) <= _PIECE_CHARS + 22
    assert _squeeze("".join(c["content"] for c in chunks)) == _squeeze(text)


#: Whitespace costs nothing in the chunk size, so padding of any length rides in a chunk:
#: on a cut line, between lines, before a small block, in text, or past the per-file cap.
_PADDED = {
    "spaces-after-a-cut-literal.js": lambda: "const s = '" + "Zm9v" * 2_500 + "';" + _spaces(),
    "spaces-before-a-cut-literal.js": lambda: "const s =" + _spaces() + "'" + "Zm9v" * 2_500 + "';",
    "a-space-line-in-a-cut-block.js": lambda: "// header\n" + _spaces() + "\nx = " + "Zm9v" * 2_500,
    "spaces-after-a-short-last-slice.js": lambda: "x" * 6_404 + "\n" + _spaces(),
    "spaces-before-a-small-function.js": lambda: _spaces() + "\nfunction f() { return 1; }\n",
    "spaces-in-text.txt": lambda: "intro" + _spaces() + "outro\n",
    "spaces-then-a-small-function.js": lambda: "\n".join(
        [_FULL_LINE] * 3 + [_spaces(), "function g() {}"]
    ),
    "spaces-after-51-full-lines.js": lambda: "\n".join([_FULL_LINE] * 51 + [_spaces()]),
    "spaces-past-the-cap-after-a-run.js": lambda: "\n".join(
        ["Zm9v" * 15_000, *[_FULL_LINE] * 41, _spaces()]
    ),
    "spaces-after-cut-cjk-lines.js": lambda: "\n".join([_CJK_LINE] * 14 + [_spaces()]),
    "spaces-past-the-cap-after-cjk-lines.js": lambda: "\n".join([_CJK_LINE] * 25 + [_spaces()]),
}

#: Every fixture here with a long run or a long whitespace run, as a file the ingest
#: dispatches by its extension.
_BOUNDED = {
    **{name: lambda parts=parts: "".join(parts()) for name, parts in _FILES.items()},
    **{f"{case}.js": text for case, text in _BLANK_TAILS.items()},
    **_PADDED,
}


class _Pool:
    """Records each extraction prompt; every reply names nothing."""

    def __init__(self):
        self.prompts: list[str] = []

    async def send_batch(self, prompts, timeout=None):
        self.prompts += prompts
        return ['{"category": "document", "summary": "", "entities": []}'] * len(prompts)


def _prompts(name: str, text: str) -> tuple[list[dict], list[str]]:
    """The chunks extraction sends for *name*, and the prompts it sends them in."""
    ext = os.path.splitext(name)[1]
    chunks = ingestion._run_chunker(HeadingAwareChunker(), ext, text, name)
    pool = _Pool()
    asyncio.run(
        extractor_mod.EntityExtractor(pool=pool).extract_batch([c["content"] for c in chunks])
    )
    return [c for c in chunks if c["content"].strip()], pool.prompts


@pytest.mark.parametrize("name", sorted(_BOUNDED))
def test_every_extraction_prompt_stays_within_the_merged_chunk_bound(name):
    # A prompt carries one chunk, so none may pass MAX_MERGE_WIDTH full pieces, each with
    # its overlap; a long whitespace run reaches it collapsed and every other character stays.
    sent, prompts = _prompts(name, _BOUNDED[name]())
    bound = chunker_mod.MAX_MERGE_WIDTH * (_PIECE_CHARS + _OVERLAP_CHARS)
    assert prompts and max(map(len, prompts)) <= bound
    assert all(_squeeze(c["content"]) in _squeeze(p) for c, p in zip(sent, prompts))


def test_indented_code_reaches_the_prompt_unchanged():
    # Its last whitespace run is 1,000 characters, the longest a prompt carries as written.
    code = "class A:\n" + "\n".join(f"    def f{i}(self):\n\t\treturn {i}\n" for i in range(40))
    sent, prompts = _prompts("a.py", code + " " * 999 + "end\n")
    assert sent and all(c["content"] in p for c, p in zip(sent, prompts))


def test_code_after_a_padded_blank_line_reaches_the_prompt_with_its_indent():
    code = "def f(x):\n    if x:\n" + " " * 1_000 + "\n        return 1\n    return 0\n"
    _, prompts = _prompts("f.py", code)
    assert "    if x:\n        return 1\n    return 0" in prompts[0]


def test_a_longer_whitespace_run_reaches_the_prompt_as_a_space_or_a_newline_and_indent():
    collapse = extractor_mod._prompt_chunk
    assert collapse("a" + " " * 1_001 + "b") == "a b"
    assert collapse("a" + "\n" * 1_001 + "\tb") == "a\n\tb"
    assert collapse("a\n" + " " * 2_000 + "b") == "a\nb"  # padding, not an indent


def test_a_blank_line_before_a_function_too_large_to_join_leads_its_first_chunk():
    text = "\nfunction f() { return '" + "Zm9v" * 2_500 + "'; }\n"
    chunks = HeadingAwareChunker().chunk_code(text)
    assert all(c["content"].strip() for c in chunks)
    assert chunks[0]["line_start"] == 1 and chunks[0]["content"].startswith("\nfunction")
    assert _squeeze("".join(c["content"] for c in chunks)) == _squeeze(text)


def test_slices_of_a_markdown_run_merged_by_the_cap_rejoin_with_nothing():
    run = "Zm9v" * 45_000  # more slices than MAX_CHUNKS_PER_FILE
    text = "# Intro\n\nHello.\n\n## Data\n\n" + run + "\n\nThe end.\n"
    chunks = HeadingAwareChunker().chunk_markdown(text)
    assert any(len(c["content"]) > _PIECE_CHARS for c in chunks)  # merged by the cap
    assert run in "".join(c["content"] for c in chunks)


def test_a_heading_too_long_for_a_title_leaves_its_section_untitled():
    heading = "# ![chart](data:image/png;base64," + "iVBORw0K" * 25_000 + ")"
    text = "# Intro\n\nSome words.\n\n" + heading + "\n\nAfter the chart.\n"
    chunks = HeadingAwareChunker().chunk_markdown(text)
    assert chunks[0]["section_title"] == "Intro"
    assert all(c["section_title"] is None for c in chunks[1:])
    assert _squeeze("".join(c["content"] for c in chunks)) == _squeeze(text)
