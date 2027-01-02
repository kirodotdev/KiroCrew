"""A blank document yields no chunks from any chunker, not one empty chunk."""

from __future__ import annotations

import pytest

from kiro_crew.knowledge.chunker import HeadingAwareChunker


@pytest.mark.parametrize("method", ["chunk", "chunk_markdown", "chunk_code", "chunk_slides"])
@pytest.mark.parametrize("text", ["", "   \n\t\n"])
def test_blank_text_yields_no_chunks(method, text):
    assert getattr(HeadingAwareChunker(), method)(text) == []
