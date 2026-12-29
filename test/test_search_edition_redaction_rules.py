"""A search result is cut from its whole message under the rules an edition adds.

An edition adds rules through the credential policy of its platform context. The fake
one here hides a value by the label beside it, and the message keeps the two further
apart than any excerpt, so a rule that reads only a cut excerpt finds nothing. Held for
each path that shows an excerpt: the keyword search (by scan and by index),
the meaning search, the search in one chat (by scan and by cache), the message search
and the chat history tool. The meaning search and the search in one chat do not cut anew: they
show the excerpt main shows, or withhold it when the rules change the message or a string
the result names. Also: rules that change take effect in the next search, a
rule that fails withholds the text, a chat made anew under a key never lends its text to
an older hit, and a title passes through the added rules as it stands.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import time
from pathlib import Path

import pytest
import test_session_search_redaction_seam as seam

from kiro_crew import history_search, mcp_core, search_shown_text, security
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import chat_history_cached as cached
from kiro_crew.dashboard import chat_history_search as in_chat
from kiro_crew.dashboard.handlers.sessions_parts import history_reads, message_search
from kiro_crew.history import ConversationLog
from kiro_crew.history_vectors_search import MeaningHit, meaning_snippet
from kiro_crew.jsonl_util import OversizedRecord
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import set_context
from kiro_crew.platform.defaults import DefaultCredentialPolicy
from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    synth,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

needs_fts5 = pytest.mark.skipif(not fts5_available(), reason="SQLite built without FTS5")

KEY = "dashboard_badge"
VALUE = "tulip-orchard-quartz"
MESSAGE = f"office badge code {' ' * 300}{VALUE} opens the plum door"
WITHHELD = "[REDACTED]"


def _hide_badge(text: str) -> str:
    """The added rule: the word that follows the label, however far."""
    head, label, tail = text.partition("badge code ")
    if not label:
        return text
    words = tail.split(None, 1)
    return head + label + "[HIDDEN] " + (words[1] if len(words) > 1 else "")


class _Edition(DefaultCredentialPolicy):
    def redact(self, text: str) -> str:
        return _hide_badge(super().redact(text))


class _Failing(DefaultCredentialPolicy):
    def redact(self, text: str) -> str:
        raise RuntimeError("rule file gone")


def _install(policy: DefaultCredentialPolicy) -> None:
    set_context(dataclasses.replace(build_default_context(KiroCrewConfig()), credentials=policy))


def _write(sessions: Path, *texts: str, title: str = "") -> None:
    rows = [{"_type": "metadata", "created_at": "2026-11-20T10:00:00+00:00", "title": title}]
    for at, text in enumerate(texts or (MESSAGE,)):
        rows.append({"role": "user", "content": text, "ts": f"2026-11-20T10:00:{at:02}+00:00"})
    path = sessions / f"{KEY}.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))


def _keyword(log: ConversationLog) -> str:
    (row,) = log.search_sessions("plum")
    return row["snippet"]


def _indexed(log: ConversationLog) -> str:
    log._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    assert KEY in log._catalog_projection.search_index.indexed_keys()
    return _keyword(log)


def _remote_reader(log: ConversationLog) -> str:
    (row,) = history_reads._search_excluding_incognito(log, "plum", 50)
    return row["snippet"]


def _meaning(log: ConversationLog) -> str:
    (core,) = log._iter_message_texts(KEY)
    return meaning_snippet(log, KEY, MeaningHit(KEY, 1.0, 0, len(core) - 40, len(core))) or ""


_SEARCH = {
    "query": message_search.message_query("plum"),
    "kind": "",
    "since": None,
    "until": None,
    "before": None,
    "limit": 5,
}


def _decided(log: ConversationLog, reply: dict, query: object = _SEARCH["query"]) -> dict:
    (hit,) = in_chat.withhold_hits(log, KEY, None, query, reply)["hits"]
    return hit


def _one_chat(log: ConversationLog) -> str:
    return _decided(log, in_chat.search_history(log, KEY, **_SEARCH))["snippet"]


def _one_chat_cached(log: ConversationLog) -> str:
    cached._store_of(log).update(log, KEY, cached.cache_entry)
    reply = asyncio.run(cached.cached_search(log, KEY, **_SEARCH))
    assert reply is not None
    return _decided(log, reply)["snippet"]


def _messages(log: ConversationLog) -> str:
    (row,), _ranked, _agents = message_search._search(
        log, "plum", "", "", None, frozenset({"user"}), 5
    )
    return row["hits"][0]["snippet"]


def _tool_reply() -> str:
    return mcp_core._call_tool_inner(
        "search_chat_history", {"query": "plum", "all_workspaces": True}
    )


def _tool(_log: ConversationLog) -> str:
    reply = _tool_reply()
    assert f"`{KEY}`" in reply
    return reply.rpartition("\n\n")[2].replace("<<<", "").replace(">>>", "")


PATHS = [
    _keyword,
    pytest.param(_indexed, marks=needs_fts5),
    _remote_reader,
    _meaning,
    _one_chat,
    pytest.param(_one_chat_cached, marks=needs_fts5),
    _messages,
    _tool,
]

#: These show the excerpt main shows or none: they do not cut one anew.
_WHOLE_OR_NONE = (_meaning, _one_chat, _one_chat_cached)


def _hides_the_value(path, snippet: str) -> bool:
    if path in _WHOLE_OR_NONE:
        return snippet == WITHHELD
    return "plum door" in snippet and VALUE not in snippet


@pytest.fixture
def sessions(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:reader")
    (tmp_path / "sessions").mkdir()
    return tmp_path / "sessions"


@pytest.fixture
def log(sessions):
    made = ConversationLog(base_dir=sessions)
    yield made
    made._catalog_projection.search_index.close()


def test_the_value_is_only_known_to_the_added_rule():
    """The control: the core rules leave it, and so does the added rule on a cut."""
    assert VALUE in security.redact(MESSAGE)
    assert VALUE not in _hide_badge(MESSAGE)
    assert VALUE in _hide_badge(MESSAGE[-60:])


@pytest.mark.parametrize("path", PATHS)
def test_an_excerpt_hides_it(sessions, log, path):
    _install(_Edition())
    _write(sessions)

    assert _hides_the_value(path, path(log))


@pytest.mark.parametrize("path", PATHS)
def test_rules_that_change_hold_in_the_next_search(sessions, log, path):
    _write(sessions)
    assert VALUE in path(log)

    _install(_Edition())

    assert _hides_the_value(path, path(log))


@pytest.mark.parametrize("path", PATHS)
def test_a_rule_that_fails_withholds_the_text(sessions, log, path):
    _write(sessions)
    path(log)
    _install(_Failing())

    assert path(log).strip("*_ ") == WITHHELD


@pytest.mark.parametrize("path", PATHS)
def test_with_no_added_rules_a_result_is_made_as_before(sessions, log, path):
    _write(sessions, f"the plum door {SAMPLE_SLACK_BOT_TOKEN}")

    snippet = path(log)

    assert "the plum door" in snippet and "xoxb" not in snippet


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [_Edition, _Failing])
async def test_a_title_passes_through_the_added_rules_as_it_stands(monkeypatch, policy):
    rows = [{"key": KEY, "title": f"badge code {VALUE}", "snippet": "plum"}]
    seam._enable_instances(monkeypatch)
    _install(policy())

    for route in (seam.hs.api_sessions_search, seam.hi.api_instances_search_sessions):
        made = await route(seam._request(seam._state([dict(row) for row in rows])))
        (row,) = (await seam._json_of(made))["sessions"]
        assert VALUE not in row["title"] and "HIDDEN" in row["title"] + WITHHELD.replace(
            "REDACTED", "HIDDEN"
        )
    message_search._redacted(rows)
    assert VALUE not in rows[0]["title"]


@pytest.mark.parametrize("policy", [_Edition, _Failing])
def test_a_title_in_the_tools_reply_passes_through_them_too(sessions, policy):
    _write(sessions, "the plum report", title=f"badge code {VALUE}")
    _install(policy())

    reply = _tool_reply()

    assert f"`{KEY}`" in reply and VALUE not in reply


def test_the_tool_redacts_before_it_cuts_on_every_install(sessions):
    """The label sits further from the match than the excerpt keeps."""
    _write(sessions, "password: " + "hunter2hunter2" + " " * 200 + "opens the plum door")
    assert "hunter2" not in _tool_reply()

    _write(sessions, "x" * 130 + "\n  password: " + "k9" * 70 + " plum door")
    assert "k9k9" not in _tool_reply()


def _made_anew(sessions: Path, log: ConversationLog, *texts: str) -> None:
    """The chat is deleted, and another one is made under its key."""
    log._path(KEY).unlink()
    _write(sessions, *texts)
    os.utime(sessions / f"{KEY}.jsonl")


@pytest.mark.parametrize("cached_reply", [False, pytest.param(True, marks=needs_fts5)])
def test_a_hit_is_never_shown_from_a_chat_made_anew_under_its_key(sessions, log, cached_reply):
    _write(sessions, "the plum door")
    _install(_Edition())
    if cached_reply:
        cached._store_of(log).update(log, KEY, cached.cache_entry)
        reply = asyncio.run(cached.cached_search(log, KEY, **_SEARCH))
    else:
        reply = in_chat.search_history(log, KEY, **_SEARCH)
    _made_anew(sessions, log, "someone else's plum secret")

    hit = _decided(log, reply)

    assert hit["snippet"] == WITHHELD and "someone" not in str(hit)


def test_a_hit_is_withheld_when_the_row_layout_moved(sessions, log, monkeypatch):
    _write(sessions, "the plum door")
    _install(_Edition())
    reply = in_chat.search_history(log, KEY, **_SEARCH)
    monkeypatch.setattr(in_chat, "row_layout", lambda *_args: "another layout")

    assert _decided(log, dict(reply, hits=list(reply["hits"])))["snippet"] == WITHHELD

    def unreadable(*_args):
        raise OSError("archive gone")

    monkeypatch.setattr(in_chat, "row_layout", unreadable)

    assert _decided(log, reply)["snippet"] == WITHHELD


def test_a_cached_hit_whose_row_no_longer_matches_is_withheld(sessions, log):
    """Only a link's destination changed, which the hit does not show."""
    _write(sessions, "hello")
    _append(sessions, "assistant", "see [the paper](https://plum.example.com/a)")
    (stale,) = in_chat.search_history(log, KEY, **_SEARCH)["hits"]
    _write(sessions, "hello plum")
    _append(sessions, "assistant", "see [the paper](https://pear.example.com/a)")
    _install(_Edition())
    reply = {**in_chat.search_history(log, KEY, **_SEARCH), "hits": [stale]}

    assert _decided(log, reply)["snippet"] == WITHHELD


def test_the_row_layout_is_read_once_for_a_page_of_hits(sessions, log, monkeypatch):
    _write(sessions, *(f"the plum door {at}" for at in range(5)))
    _install(_Edition())
    reply = in_chat.search_history(log, KEY, **_SEARCH)
    reads = []
    layout = in_chat.row_layout
    monkeypatch.setattr(in_chat, "row_layout", lambda *a: reads.append(a) or layout(*a))

    hits = in_chat.withhold_hits(log, KEY, None, _SEARCH["query"], reply)["hits"]

    assert len(hits) == 5 and WITHHELD not in str(hits) and len(reads) == 1


@pytest.mark.parametrize(
    "old", [f"badge code {VALUE} the plum", f'the plum <mcwidget title="{VALUE}"></mcwidget>']
)
def test_a_cached_hit_older_than_its_row_is_withheld(sessions, log, old):
    """The row was edited in place where the cache does not look, and is clean now."""
    _write(sessions, "hello")
    _append(sessions, "assistant", old)
    (stale,) = in_chat.search_history(log, KEY, **_SEARCH)["hits"]
    assert VALUE in str(stale)
    _write(sessions, "hello")
    _append(sessions, "assistant", "the plum door")
    _install(_ByContext())
    reply = {**in_chat.search_history(log, KEY, **_SEARCH), "hits": [stale]}

    assert VALUE not in str(_decided(log, reply))


@pytest.mark.parametrize("path", PATHS)
def test_a_label_that_only_folded_white_space_joins_withholds_the_excerpt(sessions, log, path):
    _write(sessions, f"badge\ncode {VALUE} opens the plum door")
    _install(_Edition())

    assert path(log) == WITHHELD


def test_a_keyword_excerpt_is_never_cut_from_a_chat_made_anew(sessions, log, monkeypatch):
    _write(sessions)
    _install(_Edition())
    real = log._snippet_texts

    def then_made_anew(key: str):
        texts = list(real(key))
        _made_anew(sessions, log, "someone else's plum secret")
        return iter(texts)

    monkeypatch.setattr(log, "_snippet_texts", then_made_anew)

    assert log._content_snippet(KEY, "plum") == WITHHELD


def test_a_meaning_excerpt_reads_its_chat_once_under_the_privacy_check(sessions, log):
    """One read gives the offsets their text and the excerpt its message."""
    _write(sessions)
    _install(_Edition())
    hit = MeaningHit(KEY, 1.0, 0, 0, 40)
    reads = []
    real = log._iter_message_texts
    log._iter_message_texts = lambda *a, **k: reads.append(k) or real(*a, **k)

    assert VALUE not in (meaning_snippet(log, KEY, hit) or "")
    assert len(reads) == 1

    log._path(KEY).unlink()
    row = {"_type": "metadata", "memory_mode": "incognito"}
    text = json.dumps(row) + "\n" + json.dumps({"role": "user", "content": "private plum"}) + "\n"
    log._path(KEY).write_text(text, encoding="utf-8")
    assert meaning_snippet(log, KEY, hit) is None


@needs_fts5
def test_a_match_in_the_first_message_reads_no_further(sessions, log, monkeypatch):
    _write(sessions, MESSAGE, *(f"pear {n}" for n in range(50)))
    _install(_Edition())
    read = []
    real_stored, real_raw = log._snippet_texts, log._iter_message_texts

    def counted(name: str, texts):
        for text in texts:
            read.append(name)
            yield text

    monkeypatch.setattr(log, "_snippet_texts", lambda key: counted("stored", real_stored(key)))
    monkeypatch.setattr(
        log, "_iter_message_texts", lambda key, **k: counted("raw", real_raw(key, **k))
    )

    assert "plum door" in log._content_snippet(KEY, "plum")
    assert read.count("stored") == 1 and len(read) <= 3, "one text to match, one to cut"


def test_a_query_for_the_hidden_word_shows_the_start_of_its_message(sessions, log):
    """The stored rows hold it, as on an install without the edition, so the chat is found."""
    _install(_Edition())
    _write(sessions)

    (row,) = log.search_sessions("tulip-orchard")

    assert row["snippet"].startswith("office badge code") and VALUE not in row["snippet"]


@pytest.mark.parametrize("path", [_keyword, _one_chat, _messages, _tool])
def test_the_excerpt_comes_from_the_message_that_matched(sessions, log, path):
    _install(_Edition())
    _write(sessions, "a pear", MESSAGE, "a pear", "the pear door")

    assert _hides_the_value(path, path(log))


def test_a_meaning_excerpt_keeps_its_place_in_a_text_the_core_rules_changed(sessions, log):
    """The chunk's offsets are those of the text the core rules left."""
    text = f"key {SAMPLE_SLACK_BOT_TOKEN} and the {VALUE} opens the plum door today"
    _write(sessions, text)
    (core,) = log._iter_message_texts(KEY)
    start = core.index("opens")
    _install(_Edition())

    snippet = meaning_snippet(log, KEY, MeaningHit(KEY, 1.0, 0, start, start + 19))

    assert snippet == "…opens the plum door…"


class _ByContext(DefaultCredentialPolicy):
    """Hides the value only in a text that also says where it comes from."""

    def redact(self, text: str) -> str:
        text = super().redact(text)
        return text.replace(VALUE, "[HIDDEN]") if "badges" in text else text


def _append(sessions: Path, role: str, content: str, **more: object) -> None:
    row = {"role": role, "content": content, "ts": "2026-11-20T11:00:00+00:00", **more}
    with (sessions / f"{KEY}.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")


PICTURE = f"![plan](~/pics/{VALUE}.png)"


def _hit_before_and_after(sessions, log, role, content, policy, **search) -> tuple[dict, dict]:
    """The one hit of a search as main makes it, and as it is shown under *policy*."""
    _write(sessions, "hello")
    _append(sessions, role, content)
    reply = in_chat.search_history(log, KEY, **{**_SEARCH, **search})
    reply["hits"] = [hit for hit in reply["hits"] if VALUE in str(hit)]
    before = dict(reply["hits"][0])
    _install(policy)
    return before, _decided(log, reply, {**_SEARCH, **search}["query"])


def _withheld(before: dict) -> dict:
    """What is left of a withheld hit: where and what kind it is, and its counts."""
    kept = {k: v for k, v in before.items() if k in ("index", "role", "ts", "mid")}
    counts = {k: v for k, v in before.items() if k.endswith("_count")}
    return {**kept, **counts, "snippet": WITHHELD}


@pytest.mark.parametrize(
    ("role", "content"),
    [
        # A widget's title, whose label is in the widget's body.
        ("assistant", f'<mcwidget title="plum {VALUE}"><p>badges</p></mcwidget>'),
        # A widget's title beside prose that holds the label.
        ("assistant", f'the plum badges <mcwidget title="{VALUE}"><p>hi</p></mcwidget>'),
        # A sent file, named without the folder that holds the label.
        (
            "file",
            json.dumps({"filename": f"plum-{VALUE}.pdf", "path": f"/srv/badges/plum-{VALUE}.pdf"}),
        ),
        # A picture whose path is drawn expanded, so not as the message spells it.
        ("assistant", f"the plum badges {PICTURE}"),
    ],
)
def test_a_hit_whose_message_the_rules_change_is_withheld(sessions, log, role, content):
    before, hit = _hit_before_and_after(sessions, log, role, content, _ByContext())

    assert hit == _withheld(before)


def test_a_hit_the_rules_do_not_change_is_shown_as_it_was(sessions, log):
    """The core rules change its message, which counts for nothing here."""
    text = f'the plum {SAMPLE_SLACK_BOT_TOKEN} <mcwidget title="{VALUE}"><p>hi</p></mcwidget>'

    before, hit = _hit_before_and_after(sessions, log, "assistant", text, _ByContext())

    assert hit == before and hit["widget_titles"] == [VALUE]


class _ByStart(DefaultCredentialPolicy):
    """Hides a text that starts with *start*, so it does not read one inside a message."""

    def __init__(self, start: str) -> None:
        self.start = start

    def redact(self, text: str) -> str:
        text = super().redact(text)
        return "[HIDDEN]" if text.startswith(self.start) else text


LINKED = f"the plum [paper](/srv/{VALUE}.pdf)"


@pytest.mark.parametrize(
    ("role", "content", "start"),
    [
        ("assistant", LINKED, f"/srv/{VALUE}"),
        ("assistant", LINKED, VALUE),
        ("assistant", f'the plum <mcwidget title="{VALUE}"><p>hi</p></mcwidget>', VALUE),
        # The text a hit of a widget alone is cut from, which starts with a space here.
        ("assistant", f'<mcwidget title=" {VALUE}"><p>hi</p></mcwidget>', VALUE),
        # The row stores a file's name escaped, inside a record; the hit shows it stripped.
        ("file", json.dumps({"filename": f"plum-{VALUE}.pdf", "path": "/srv/1.pdf"}), "plum-"),
        ("file", json.dumps({"filename": f" plum-{VALUE}.pdf", "path": "/srv/1.pdf"}), "plum-"),
        (
            "file",
            json.dumps({"filename": f"\u5fbd\u7ae0-{VALUE}.pdf", "path": "/srv/1.pdf"}),
            "\u5fbd\u7ae0-",
        ),
    ],
)
def test_a_name_that_only_its_own_form_gives_away_withholds_the_hit(
    sessions, log, role, content, start
):
    before, hit = _hit_before_and_after(sessions, log, role, content, _ByStart(start), query=None)

    assert hit == _withheld(before)


@pytest.mark.parametrize("error", [OSError, OversizedRecord, IndexError])
def test_a_hit_whose_row_cannot_be_read_is_withheld(sessions, log, monkeypatch, error):
    _write(sessions, "the plum door")
    reply = in_chat.search_history(log, KEY, **_SEARCH)
    _install(_Edition())

    def fails(*_args, **_kwargs):
        raise error("gone")

    monkeypatch.setattr(log, "read_messages_chained_page", fails)

    assert _decided(log, reply)["snippet"] == WITHHELD


@pytest.mark.parametrize("path", PATHS)
def test_a_policy_that_leaves_the_core_rules_out_does_not_replace_them(sessions, log, path):
    class OwnRulesOnly(DefaultCredentialPolicy):
        def redact(self, text: str) -> str:
            return _hide_badge(text)

    _write(sessions, f"badge code {VALUE} my key {SAMPLE_SLACK_BOT_TOKEN} the plum door")
    _install(OwnRulesOnly())

    snippet = path(log)

    assert _hides_the_value(path, snippet) and "xoxb" not in snippet


@pytest.mark.asyncio
async def test_an_oversized_peer_text_is_withheld_under_added_rules(monkeypatch):
    """Only the start of it would be read, and the label can be past that."""
    monkeypatch.setattr(seam.hi, "_PEER_FIELD_MAX_CHARS", 100)
    seam._enable_instances(monkeypatch)
    row = {"key": "k", "title": f"{VALUE} {'x' * 100} badges", "agent": "a" * 200}

    async def shown() -> dict:
        mgr = seam._Mgr({"a": (True, {"sessions": [dict(row)]})})
        made = await seam.hi.api_instances_search_sessions(seam._request(seam._state([], mgr)))
        (peer,) = (await seam._json_of(made))["sessions"]
        return peer

    assert (await shown())["title"] == row["title"][:100], "with no added rules, as before"
    _install(_ByContext())
    peer = await shown()
    assert peer["title"] == WITHHELD and peer["agent"] == "a" * 100


def test_a_search_does_not_join_one_that_ran_under_other_rules(sessions, log, monkeypatch):
    _write(sessions)
    _install(_Edition())
    slot = (str(log._dir), "plum", 50, True, True)
    flight = history_search._Flight(log._dir_write_epoch())
    flight.result = [{"key": KEY, "title": "", "snippet": VALUE}]
    flight.done.set()
    monkeypatch.setitem(history_search._flights, slot, flight)

    (row,) = log.search_sessions("plum", 50)

    assert VALUE not in row["snippet"] and "plum door" in row["snippet"]


class _LoneCode(DefaultCredentialPolicy):
    """Hides a text that is a code and nothing else."""

    def redact(self, text: str) -> str:
        text = super().redact(text)
        return "[HIDDEN]" if text.strip().isdigit() else text


@pytest.mark.parametrize(
    ("policy", "text", "chunk", "shown"),
    [
        # The rules change the chunk alone, not the message.
        (_LoneCode, "the plum door opens with 482913", "482913", WITHHELD),
        # They change the message, not the chunk.
        (_ByContext, f"the badges say {VALUE} opens the plum door", "plum door", WITHHELD),
        # They change neither.
        (_LoneCode, "the plum door opens with 482913", "with 482913", "…with 482913"),
    ],
)
def test_a_meaning_excerpt_is_the_one_main_shows_or_none(sessions, log, policy, text, chunk, shown):
    _write(sessions, text)
    _install(policy())
    start = text.index(chunk)

    assert meaning_snippet(log, KEY, MeaningHit(KEY, 1.0, 0, start, start + len(chunk))) == shown


def test_a_match_at_the_end_keeps_none_of_the_messages_before_it(sessions, log, monkeypatch):
    _write(sessions, *(f"pear {n}" for n in range(200)), MESSAGE)
    _install(_Edition())

    class Text(str):
        alive = 0

        def __new__(cls, value: str):
            Text.alive += 1
            return super().__new__(cls, value)

        def __del__(self) -> None:
            Text.alive -= 1

    most = []

    def stored(_key: str):
        for n in range(200):
            most.append(Text.alive)
            yield Text(f"pear {n}")
        yield MESSAGE

    monkeypatch.setattr(log, "_snippet_texts", stored)

    assert "plum door" in log._content_snippet(KEY, "plum")
    assert max(most) < 5


@pytest.mark.parametrize("reader", [_keyword, _remote_reader])
def test_a_chat_made_anew_after_the_ranking_lends_no_excerpt(sessions, log, monkeypatch, reader):
    """The new chat holds the query too, so both reads of the excerpt agree on it."""
    _write(sessions)
    _install(_Edition())
    real = log._content_snippet

    def after_the_ranking(key: str, query: str) -> str:
        text = json.dumps({"_type": "metadata", "created_at": "2026-12-01T10:00:00+00:00"})
        other = json.dumps({"role": "user", "content": "someone else's plum"})
        log._path(KEY).unlink()
        log._path(KEY).write_text(f"{text}\n{other}\n", encoding="utf-8")
        return real(key, query)

    monkeypatch.setattr(log, "_content_snippet", after_the_ranking)

    assert reader(log) == WITHHELD


class _Rule(DefaultCredentialPolicy):
    """A policy of one rule of its own, which may run the core rules first."""

    def __init__(self, old: str, new: str, *, core_first: bool) -> None:
        self.old, self.new, self.core_first = old, new, core_first

    def redact(self, text: str) -> str:
        text = super().redact(text) if self.core_first else text
        return text.replace(self.old, self.new)


PASSWORD = "hunter2hunter2"
KEY_ID, KEY_SECRET = "AKIA" + synth(16, "ABCDEFGHJKLMNPQRSTUVWXYZ234567", seed=5), SAMPLE_AWS_SECRET
#: Both kinds of rule change it, in different places.
BOTH = f"password: {PASSWORD}\n{VALUE} plum"


@pytest.mark.parametrize(
    ("policy", "text", "shown"),
    [
        # The added rule takes the label the core rules need.
        (_Rule("password:", "[LABEL]", core_first=False), f"password: {PASSWORD} plum", False),
        # It takes the access key id that shows the core rules the secret beside it.
        (_Rule(KEY_ID, "[ID]", core_first=False), f"{KEY_ID} {KEY_SECRET} plum", False),
        # A policy that runs the core rules itself.
        (_Rule(VALUE, "[HIDDEN]", core_first=True), BOTH, True),
        # A policy of its own rule alone.
        (_Rule(VALUE, "[HIDDEN]", core_first=False), BOTH, True),
    ],
)
def test_a_text_is_shown_only_when_the_order_of_the_rules_does_not_matter(policy, text, shown):
    assert PASSWORD not in security.redact(text) and KEY_SECRET not in security.redact(text)
    _install(policy)

    made = search_shown_text.installed_text(text)

    if not shown:
        assert made == WITHHELD
        return
    assert PASSWORD not in made and "password:" in made
    assert made.endswith("[HIDDEN] plum")


def test_an_apps_search_compares_the_chat_with_the_one_that_was_ranked(sessions, log, monkeypatch):
    """The row an app gets is read again under the lock, from the new chat then."""
    _write(sessions)
    _install(_Edition())
    projection = log._catalog_projection
    real = projection._result_rows

    def after_the_ranking(*args, **kwargs):
        text = json.dumps({"_type": "metadata", "created_at": "2026-12-01T10:00:00+00:00"})
        other = json.dumps({"role": "user", "content": "someone else's plum"})
        log._path(KEY).unlink()
        log._path(KEY).write_text(f"{text}\n{other}\n", encoding="utf-8")
        return real(*args, **kwargs)

    monkeypatch.setattr(projection, "_result_rows", after_the_ranking)

    (row,) = log.search_sessions("plum", keys={KEY})

    assert row["snippet"] == WITHHELD


@pytest.mark.parametrize("policy", [DefaultCredentialPolicy, _Edition])
def test_a_title_that_is_no_text_does_not_end_the_tools_search(sessions, policy):
    _write(sessions, "the plum report")
    path = sessions / f"{KEY}.jsonl"
    head, row = path.read_text(encoding="utf-8").splitlines()
    path.write_text(json.dumps({**json.loads(head), "title": 42}) + f"\n{row}\n", encoding="utf-8")
    _install(policy())

    assert f"**42**  \u00b7  `{KEY}`" in _tool_reply()


def test_a_match_in_the_title_alone_reads_no_transcript(sessions, log, monkeypatch):
    _write(sessions, "a pear", title="the plum report")
    _install(_Edition())
    monkeypatch.setattr(log, "_content_snippet", lambda *_args: pytest.fail("read the chat"))

    (row,) = history_reads._search_excluding_incognito(log, "plum", 50)

    assert row["title"] == "the plum report" and "snippet" not in row
