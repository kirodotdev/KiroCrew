"""The Playwright retry count is pinned: a flaky spec gets fixed, never more retries.

website/AGENTS.md (Frontend tests are deterministic): "A Playwright spec that passes
only on a retry is flaky: fix it." This test is what keeps ``retries`` from
being raised instead. The E2E gate's
``MAX_FLAKY_SPECS`` ceiling (test_playwright_e2e.py) fails a spec that needed a
retry, but only in CI against a live gateway. This pins the setting itself, so a
raised count fails on every machine: the config value, plus any ``retries:`` key a
spec sets for itself (``test.describe.configure({ retries: 3 })``).
"""

from __future__ import annotations

import re

import source_corpus

#: The one retry setting the suite runs with. Retries DETECT a flaky spec in CI.
PINNED_RETRIES = "process.env.CI ? 2 : 0"

_CONFIG = "website/playwright.config.ts"
_SPEC_DIR = "website/playwright/"
_RETRIES_KEY = re.compile(r"\bretries\s*:\s*([^,\n}]+)")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"(?<![:'\"])//.*")


def _code(text: str) -> str:
    """*text* with its comments blanked, line numbers kept."""
    text = _BLOCK_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return _LINE_COMMENT.sub("", text)


def _retry_values(text: str) -> list[str]:
    return [m.group(1).strip() for m in _RETRIES_KEY.finditer(_code(text))]


def _read(rel: str) -> str:
    return (source_corpus.repo_root() / rel).read_text(encoding="utf-8")


def test_the_config_keeps_the_pinned_retry_count() -> None:
    assert _retry_values(_read(_CONFIG)) == [PINNED_RETRIES], (
        f"{_CONFIG} must set exactly `retries: {PINNED_RETRIES}`. A spec that passes "
        "only on a retry is flaky: fix it, never raise retries (website/AGENTS.md)."
    )


def test_no_spec_sets_its_own_retry_count() -> None:
    root = source_corpus.repo_root()
    found = []
    for path in source_corpus.repo_files():
        rel = path.relative_to(root).as_posix()
        if rel.startswith(_SPEC_DIR) and rel.endswith((".ts", ".tsx")):
            found += [f"{rel}: retries: {v}" for v in _retry_values(_read(rel))]
    assert found == [], (
        "A spec may not set its own retry count; fix the flaky spec instead "
        "(website/AGENTS.md):\n" + "\n".join(found)
    )


def test_the_scan_reads_code_not_comments() -> None:
    source = "\n".join(
        [
            "test.describe.configure({ mode: 'serial', retries: 3 })",
            "// across retries:2 the slots add up",
            "/* retries: 5 */",
            "const url = 'http://x'  // retries: 4",
        ]
    )
    assert _retry_values(source) == ["3"]
