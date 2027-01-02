"""A context budget cut never leaves a code fence open around what follows it.

Each startup budget that slices a block by character count -- the memory caps, the
thread history tail and the folder steering section -- must end (or, for the thread
tail, start) outside a fenced block, and must keep no more text than a bare slice.
"""

from __future__ import annotations

import dataclasses

import pytest

from kiro_crew import memory
from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.folder_steering import _render_bounded
from kiro_crew.messaging import split
from kiro_crew.messaging.split import close_open_fence, iter_fence_spans

FENCED = "intro line\n```python\n" + "x = 1\n" * 12 + "```\nafter the block\n"


def _inside_a_fence(text: str, needle: str) -> bool:
    at = text.index(needle)
    return any(start <= at < end for start, end in iter_fence_spans(text))


def _starts_with_a_closer(text: str) -> bool:
    """True when the first fence line of *text* closes a block it never opened."""
    for line in text.split("\n"):
        if line.startswith("```"):
            return line.strip() == "```"
    return False


@pytest.mark.parametrize("limit", range(len(FENCED)))
def test_a_memory_cap_closes_the_block_it_cut_and_keeps_no_more_text(limit):
    capped = memory._cap_text(FENCED, limit)
    kept, _marker = capped.split("\n…[truncated]")
    assert len(kept) <= limit
    assert not _inside_a_fence(capped, "…[truncated]")
    omitted = int(capped.rsplit("(", 1)[1].split()[0])
    # Every source character is either kept or counted as omitted.
    assert kept == close_open_fence(FENCED[: len(FENCED) - omitted])


@pytest.mark.parametrize("trim", range(1, 52, 5))
def test_the_thread_tail_starts_outside_a_block_and_keeps_no_more_text(trim):
    caps = _budgets._resolve_caps_cached(_budgets._effective_window(None))
    rows = "".join(
        f"[user] ask {i}\n```python\nprint({i})\n```\n[assistant] reply {i}\n" for i in range(60)
    )
    thread = "[THREAD CONVERSATION HISTORY]\n" + rows + "[End of thread history]\n\n"
    cap = len(thread) - trim
    caps = dataclasses.replace(caps, history_fallback=cap)
    blocks = _budgets.ContextParts()
    blocks.parts.append(thread)
    out = _budgets.admit_background(
        blocks, protected_chars=0, max_context_chars=10**6, caps=caps, compressed_history=None
    )
    thread_part = out.split("[Context budget:")[0]
    tail = thread_part.split("[Older thread history omitted]\n", 1)[1]
    assert len(thread_part) <= cap
    assert not _starts_with_a_closer(tail)
    assert not _inside_a_fence(out, "[Context budget: omitted")
    assert tail.endswith("[End of thread history]\n\n")


@pytest.mark.parametrize("cut_in", range(0, 40, 3))
def test_a_thread_tail_cut_inside_a_block_reopens_it(cut_in):
    body = "[user] q\n```text\n" + "line\n" * 10 + "```\n[assistant] done\n"
    limit = len(body) - 17 - cut_in
    tail = split.cut_tail_fence_safe(body, limit)
    assert len(tail) <= limit
    assert not _starts_with_a_closer(tail)
    assert not _inside_a_fence(tail + "NOTICE", "NOTICE")
    assert body.endswith(tail.removeprefix("```text\n"))


@pytest.mark.parametrize("max_chars", range(300, 420, 7))
def test_a_steering_document_cut_closes_its_block_before_the_notices(max_chars):
    document = "Rules\n```text\n" + "keep this rule\n" * 80 + "```\nlast line\n"
    section = _render_bounded([("a/STEERING.md", document)], [], max_chars)
    assert len(section) <= max_chars
    if "[END FOLDER STEERING]" in section:
        assert not _inside_a_fence(section, "[END FOLDER STEERING]")


def test_a_cut_outside_any_block_keeps_what_a_bare_slice_keeps():
    """A long line with no fence (an LLM-compressed thread summary, say) keeps its
    cut-off part on both ends, as the bare slices did."""
    text = "head " + "s" * 200 + " tail"
    assert split.cut_tail_fence_safe(text, 50) == text[-50:]
    assert memory._cap_text(text, 50).startswith(text[:50] + "\n…[truncated] (160 chars")


@pytest.mark.parametrize("extra", range(0, 12))
def test_a_tail_that_cannot_pay_for_an_opener_starts_after_the_closer(extra):
    """Paying for a reopened fence never eats into the prose after that fence."""
    text = "intro\n```python\nprint(1)\n```\nDo not deploy.\n"
    closer_at = text.index("```\nDo")
    limit = len(text) - closer_at - extra
    tail = split.cut_tail_fence_safe(text, limit)
    assert len(tail) <= limit
    if limit >= len("Do not deploy.\n"):
        assert tail.endswith("Do not deploy.\n")
        assert "Do not deploy." in tail
    assert not _starts_with_a_closer(tail)


@pytest.mark.parametrize("trim", range(3, 30, 4))
def test_a_tail_inside_a_block_that_never_closes_is_not_reopened(trim):
    """Reopening a block whose closer is not in the text would turn the rest into code."""
    text = "intro\n```python\n" + "print(1)\n" * 5 + "[End of thread history]\n"
    limit = len(text) - len("intro\n```python\n") - trim
    tail = split.cut_tail_fence_safe(text, limit)
    assert not tail.startswith("```")
    assert not _inside_a_fence(tail + "NOTICE", "NOTICE")


@pytest.mark.parametrize("limit", range(7, 40))
def test_a_head_cut_through_inline_code_keeps_what_a_bare_slice_keeps(limit):
    """A line that starts with inline code is not a fence line, so the cut stays put."""
    text = "intro\n`pytest` must run before release.\nmore\n"
    kept, carried = split.cut_head_fence_safe(text, limit)
    assert (kept, carried) == (text[:limit], limit)


@pytest.mark.parametrize("trim", range(1, 12))
def test_a_head_cut_through_a_triple_backtick_inline_span_keeps_the_line(trim):
    """A line the fence reader reads as prose stays, even when it starts with three
    backticks: only a line part that would open or close a block is dropped."""
    text = "intro\n```use `main` here``` only after approval.\nmore\n"
    limit = text.index("\nmore") - trim
    kept, carried = split.cut_head_fence_safe(text, limit)
    assert (kept, carried) == (text[:limit], limit)


@pytest.mark.parametrize("cut", [9, 10, 12])
def test_a_head_cut_through_an_opener_line_drops_that_line_part(cut):
    text = "intro\n```python\nx = 1\n```\n"
    kept, carried = split.cut_head_fence_safe(text, cut)
    assert (kept, carried) == ("intro\n", len("intro\n"))
