"""The fallback key scan of a Codex ``config.toml`` stays linear in a file's length."""

from __future__ import annotations

from kiro_crew.acp.harness import codex_key_scan


class _CountingText(str):
    """A ``str`` that counts its line-break lookups, the per-quote cost of the scan."""

    newline_finds = 0

    def find(self, sub, *args):  # type: ignore[override]
        if sub == "\n":
            type(self).newline_finds += 1
        return super().find(sub, *args)


def _newline_finds(pairs: int) -> int:
    _CountingText.newline_finds = 0
    text = _CountingText("x = [" + ",'" * pairs + "\n")  # one line, never lexes
    codex_key_scan._unmasked_candidates(text)
    return _CountingText.newline_finds


def test_a_long_line_of_quotes_looks_up_its_line_end_once():
    assert _newline_finds(2000) == _newline_finds(1000) <= 2
