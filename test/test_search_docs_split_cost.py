"""search_docs splits only the pages it returns into lines.

A query is ranked over every page that holds one of its words, and the answer
carries the top pages with their titles and best lines. The title and the lines
are the only reason to split a page into lines, so a page the answer leaves out
needs neither.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import mcp_guide


@pytest.mark.parametrize("pages", [20, 60, 180])
def test_search_docs_splits_only_the_pages_it_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: int
) -> None:
    body = "\n".join(f"Line {j} says how the widget setting works." for j in range(40))
    for i in range(pages):
        (tmp_path / f"page-{i:03d}.md").write_text(f"# Page {i}\n{body}\n", encoding="utf-8")
    monkeypatch.setattr(mcp_guide, "_DOCS_DIR", tmp_path)
    splits: list[str] = []

    class _Page(str):
        def splitlines(self, keepends: bool = False) -> list[str]:
            splits.append(self[:12])
            return str.splitlines(self, keepends)

    def _read_doc(path: Path, mtime_ns: int, size: int) -> str:
        return _Page(path.read_text(encoding="utf-8", errors="replace"))

    monkeypatch.setattr(mcp_guide, "_read_doc", _read_doc)
    found = mcp_guide.search_docs("widget")
    returned = len(found["results"])
    assert returned == mcp_guide._DOCS_MAX_RESULTS
    # One split for the title and one for the lines of each returned page.
    assert len(splits) <= 2 * returned, (
        f"{len(splits)} page splits for one search over {pages} matching pages; "
        f"only the {returned} pages returned need their title and lines"
    )
