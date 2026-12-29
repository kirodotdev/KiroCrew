"""A chat history search hit ends a link at a fullwidth mark that follows it.

CJK prose puts a mark such as 。 or （ right after a URL, with no space between.
The search counts a reply's links and shortens a long link in its snippet to
the host, so it must read where each link ends: a link that runs on into the
sentence after it counts two links as one and drops that sentence from the
snippet.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import chat_history_search as search

PR = "https://github.com/acme/widgets/pull/57"
ISSUE = "https://github.com/acme/widgets/issues/58"
LONG = "https://docs.example.com/guides/install/linux?step=3#verify"

MARKS = {
    "ideographic-full-stop": "。",
    "ideographic-comma": "、",
    "fullwidth-comma": "，",
    "fullwidth-paren": "（",
    "fullwidth-colon": "：",
    "corner-bracket": "」",
}


def _reply(mark: str) -> str:
    return f"已提交 {PR}{mark}已合并，请查看{ISSUE}（已关闭）"


@pytest.mark.parametrize("mark", list(MARKS.values()), ids=list(MARKS))
def test_two_links_in_one_cjk_reply_stay_two(mark):
    msg = {"role": "assistant", "content": _reply(mark)}

    row = search._read_row(msg)

    assert row is not None
    assert row.links == [PR, ISSUE]
    assert search.static_hit(msg, 0, row)["link_count"] == 2


@pytest.mark.parametrize("mark", list(MARKS.values()), ids=list(MARKS))
def test_the_snippet_keeps_the_sentence_after_the_link(mark):
    # PR fits the snippet whole; ISSUE is longer than URL_SNIPPET_MAX.
    assert (
        search.snippet_text(_reply(mark))
        == f"已提交 {PR}{mark}已合并，请查看github.com/…（已关闭）"
    )


def test_a_markdown_link_label_that_is_a_url_keeps_the_sentence_after_it():
    text = f"见 [PR]({PR})。已合并，[{ISSUE}]({ISSUE})（已关闭）"

    assert search.snippet_text(text) == "见 PR。已合并，github.com/…（已关闭）"
    assert search.row_links(text) == [PR, ISSUE, ISSUE]


def test_an_ellipsis_after_a_cut_link_does_not_end_it():
    cut = "https://github.com/acme/widgets/pull/43"
    assert search.row_links(f"见 {cut}…") == [cut + "…"]


#: What the search readers give for ASCII text, read from the unchanged rule.
_ASCII = [
    (
        f"opened {PR}. merged, see {ISSUE} (closed)",
        [PR + ".", ISSUE],
        f"opened {PR}. merged, see github.com/… (closed)",
    ),
    (
        f"| col | [the guide]({LONG}) |\n**done** at {LONG}, then `x`",
        [LONG, LONG + ","],
        "  col   the guide  \n done  at docs.example.com/… then  x ",
    ),
    (
        f"({PR}) and <{ISSUE}> or {LONG}|next",
        [PR, ISSUE, LONG],
        f"({PR}) and <github.com/…> or docs.example.com/… next",
    ),
]


@pytest.mark.parametrize(("text", "links", "snippet"), _ASCII)
def test_ascii_text_reads_as_before(text, links, snippet):
    assert search.row_links(text) == links
    assert search.snippet_text(text) == snippet


class _RecordingPattern:
    """The search's own link pattern, recording how much text each scan covers."""

    def __init__(self, pattern):
        self.pattern = pattern
        self.scanned = 0

    def finditer(self, text, pos=0, endpos=None):
        end = len(text) if endpos is None else endpos
        self.scanned += end - pos
        return self.pattern.finditer(text, pos, end)

    def findall(self, text):
        self.scanned += len(text)
        return self.pattern.findall(text)


@pytest.mark.parametrize("unit", ["https://a。", "https://。", "已https://a，b"])
def test_a_long_glued_run_is_read_once(monkeypatch, unit):
    # Imported here so the tests above still reach their assertions without it.
    from kiro_crew import url_token_end

    text = unit * 4000
    recorder = _RecordingPattern(search._URL_RE)
    calls = []
    real = url_token_end.ends_url_at
    monkeypatch.setattr(search, "_URL_RE", recorder)
    monkeypatch.setattr(url_token_end, "ends_url_at", lambda ch: calls.append(ch) or real(ch))

    links = search.row_links(text)

    assert len(links) == (0 if unit == "https://。" else 4000)
    # One whole-text scan, then each stretch of each run once.
    assert recorder.scanned <= 2 * len(text)
    assert len(calls) <= len(text)


def test_a_search_cache_stored_with_the_longer_link_is_rebuilt(tmp_path):
    """Format 4 stored a snippet and a link count cut by the longer link, and a
    cached hit is served as stored, so a format-4 cache is dropped and rebuilt."""
    import sqlite3

    from kiro_crew import chat_search_cache as csc
    from kiro_crew._sqlite_compat import fts5_available
    from kiro_crew.dashboard import chat_history_cached as chc
    from kiro_crew.history import ConversationLog

    if not fts5_available():
        pytest.skip("SQLite has no FTS5")
    log = ConversationLog(base_dir=tmp_path)
    key = "dashboard:chat-1"
    log.append(key, "assistant", _reply(MARKS["ideographic-full-stop"]))
    store = csc.store_for(log._dir)
    store.update(log, key, chc.cache_entry)
    store.close_all()
    conn = sqlite3.connect(store.path(key))
    conn.execute("PRAGMA user_version=4")
    conn.close()
    with store._use(key, 0) as reopened:
        assert reopened.execute("SELECT count(*) FROM rows").fetchone()[0] == 0
    store.close_all()
