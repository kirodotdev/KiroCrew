"""A finished workflow's completion message shows its result as written.

The `[Workflow completion event]` row is what the person reads in the chat (the
WorkflowCompletionCard renders its body as markdown) and what the launching
agent reads first. A result holding any non-ASCII text (an accented word, a
Japanese or Chinese answer, an em dash, an emoji) must appear as that text, not
as ``\\uXXXX`` escapes, and the 4,000-character cut must count the result's own
characters, so a 1,000-character answer in Japanese is not cut and labelled
"truncated".
"""

from __future__ import annotations

import json
import re

import pytest

from kiro_crew.dashboard.workflow_inject import _MAX_RESULT_CHARS, _summarize

_ESCAPE = re.compile(r"\\u[0-9a-fA-F]{4}")


def _snapshot(result: object) -> dict:
    return {"run_id": "wf_000042", "name": "report", "status": "finished", "result": result}


@pytest.mark.parametrize(
    "text",
    [
        "Résumé prêt pour la réunion",
        "日本語のレポートを作成しました",
        "Q3 revenue rose 12% — see the table",
        "All checks green ✅",
    ],
    ids=["accented", "japanese", "em-dash", "emoji"],
)
def test_a_non_ascii_result_reads_as_written(text: str) -> None:
    msg = _summarize(_snapshot({"summary": text}))
    assert text in msg, msg
    assert not _ESCAPE.search(msg), msg
    # The block is still labelled json and still parses to the result.
    block = msg.split("```json\n", 1)[1].split("\n```", 1)[0]
    assert json.loads(block) == {"summary": text}


@pytest.mark.parametrize("chars", [700, 1000, 3000])
def test_a_short_cjk_result_is_not_cut(chars: int) -> None:
    text = "東" * chars
    msg = _summarize(_snapshot(text))
    assert len(json.dumps(text, ensure_ascii=False)) <= _MAX_RESULT_CHARS
    assert "truncated" not in msg, msg[:300]
    assert text in msg


def test_a_long_cjk_result_counts_its_own_characters() -> None:
    text = "東" * 5000
    msg = _summarize(_snapshot(text))
    assert f"first {_MAX_RESULT_CHARS} of {len(text) + 2} characters" in msg, msg[:300]
    assert not _ESCAPE.search(msg)


def test_an_ascii_result_is_unchanged() -> None:
    result = {"files": ["/tmp/out/report.md"], "n": 3}
    msg = _summarize(_snapshot(result))
    assert json.dumps(result, indent=2) in msg
