"""A run of empty separators costs the chunker linear work, not quadratic.

The merge loops in ``chunk()`` and ``chunk_code()`` once re-counted the whole
accumulated text for every empty piece or blank line, so one file with a long
blank run pinned an ingestion worker for seconds to minutes (#59681). The
work is measured as characters handed to the token counters, which is
deterministic, rather than as wall time.
"""

from __future__ import annotations

import pytest

from kiro_crew.knowledge import chunker as chunker_mod
from kiro_crew.knowledge.chunker import HeadingAwareChunker

_RUN = 4000


@pytest.fixture
def scanned(monkeypatch):
    """Total characters the counters read during the test."""
    total = [0]
    for name in ("_word_count", "_cost"):
        real = getattr(chunker_mod, name, None)
        if real is None:
            continue

        def counting(text, _real=real):
            total[0] += len(text)
            return _real(text)

        monkeypatch.setattr(chunker_mod, name, counting)
    return total


def test_chunk_reads_a_trailing_separator_run_a_bounded_number_of_times(scanned):
    text = "word " * 1000 + "\n\ntail" + "\n\n" * _RUN
    chunks = HeadingAwareChunker().chunk(text)
    assert chunks[-1]["content"].endswith("tail")
    assert scanned[0] <= 10 * len(text)


def test_chunk_code_reads_a_blank_line_run_a_bounded_number_of_times(scanned):
    text = "def f():\n    pass\n" + "word " * 2000 + "\n" + "\n" * _RUN
    chunks = HeadingAwareChunker().chunk_code(text)
    assert "\n".join(c["content"] for c in chunks) == text
    assert scanned[0] <= 10 * len(text)
