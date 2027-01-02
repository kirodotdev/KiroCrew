"""Chat titles redacted once by the gateway and reused by every process that searches.

The gateway saves each title's redacted form beside its listing row
(``history_listing_store``); a process that loads the rows puts those forms in its
search memo (``search_shown_text.seed``) only under the same redaction marker, and only
for the exact title each was made from. Everything else is redacted when it is used.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import history_listing_memo, redaction_seams, search_shown_text
from kiro_crew.history import ConversationLog
from kiro_crew.history_listing_store import heads_path
from kiro_crew.search_shown_text import WITHHELD, shown_title
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic

_BASE_NS = 1_700_000_000 * 10**9
SECRET = github_classic()
SECRET_TITLE = f"deploy with {SECRET}"


@pytest.fixture(autouse=True)
def _no_listing_memo(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)


def _write(path: Path, seconds: int, title: str) -> None:
    line = {"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00", "title": title}
    said = {"role": "user", "content": "a question", "ts": "2026-01-01T00:00:01+00:00"}
    path.write_text(json.dumps(line) + "\n" + json.dumps(said) + "\n", encoding="utf-8")
    stamp = _BASE_NS + seconds * 10**9
    os.utime(path, ns=(stamp, stamp))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "sessions"
    d.mkdir()
    _write(d / "dashboard_chat-1-1.jsonl", 1, "Plain title")
    _write(d / "dashboard_chat-2-2.jsonl", 2, SECRET_TITLE)
    return d


@pytest.fixture
def redactions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every text the search memo handed to ``redact``."""
    seen: list[str] = []

    def counted(text: str) -> str:
        seen.append(text)
        return redact(text)

    monkeypatch.setattr(search_shown_text, "redact", counted)
    return seen


def _new_process() -> None:
    """Empty the search memo, as a process that just started has it."""
    with search_shown_text._lock:
        search_shown_text._align(("a new process",))


def _gateway_saves(home: Path) -> None:
    log = ConversationLog(base_dir=home)
    log.list_sessions_indexed()
    log.fill_listing_titles(lambda: False)
    assert log.save_listing_index() is True


def _reader_lists(home: Path) -> list[dict]:
    """A new process's first listing, which loads the saved rows."""
    _new_process()
    return ConversationLog(base_dir=home).list_sessions_indexed()


def _file(home: Path) -> tuple[dict, list[list[Any]]]:
    lines = heads_path(home).read_text(encoding="ascii").splitlines()
    return json.loads(lines[0]), [json.loads(line) for line in lines[1:] if line.strip()]


def _rewrite(home: Path, header: dict, entries: list[list[Any]]) -> None:
    lines = [json.dumps(header), *(json.dumps(e, separators=(",", ":")) for e in entries)]
    heads_path(home).write_text("\n".join(lines) + "\n", encoding="ascii")


def test_a_new_process_shows_the_saved_redacted_titles_without_redacting(home, redactions):
    _gateway_saves(home)
    rows = _reader_lists(home)
    redactions.clear()
    titles = sorted(shown_title(row.get("title")) for row in rows)
    assert redactions == []
    assert titles == sorted([redact(SECRET_TITLE), "Plain title"])
    assert SECRET not in " ".join(titles)


def test_a_marker_that_is_not_the_readers_redacts_live(home, redactions):
    _gateway_saves(home)
    header, entries = _file(home)
    _rewrite(home, {**header, "shown": "0" * 64}, entries)
    rows = _reader_lists(home)
    assert len(rows) == 2  # the rows stay; only the redacted titles are not used
    redactions.clear()
    assert shown_title(SECRET_TITLE) == redact(SECRET_TITLE)
    assert redactions == [SECRET_TITLE]


def test_with_redaction_off_in_the_reader_nothing_saved_is_used(home, monkeypatch):
    _gateway_saves(home)
    monkeypatch.setattr(redaction_seams, "published_off", lambda: True)
    _new_process()
    assert search_shown_text.title_marker() is None
    header, _ = _file(home)
    assert search_shown_text.seed(header["shown"], [("t", "d", "t")]) == 0


def test_the_file_holds_no_raw_title_beyond_the_row_it_already_held(home):
    _gateway_saves(home)
    header, entries = _file(home)
    assert header["shown"] == search_shown_text.title_marker()
    secret = next(e for e in entries if e[5].get("title") == SECRET_TITLE)
    digest, stored = secret[6]
    assert SECRET not in stored and stored == redact(SECRET_TITLE)
    assert digest == search_shown_text.title_digest(SECRET_TITLE)
    # The row's own title is the one place the raw title was already, as on main.
    assert heads_path(home).read_text(encoding="ascii").count(SECRET) == 1


def test_a_withheld_title_stays_withheld(home, monkeypatch):
    real = redact
    monkeypatch.setattr(
        search_shown_text, "redact", lambda text: WITHHELD if text == SECRET_TITLE else real(text)
    )
    _gateway_saves(home)
    monkeypatch.setattr(search_shown_text, "redact", real)
    _reader_lists(home)
    assert shown_title(SECRET_TITLE) == WITHHELD


def test_a_renamed_chat_shows_its_new_title_redacted_never_the_old_form(home, redactions):
    _gateway_saves(home)
    renamed = f"now {github_classic(seed=7)}"
    _write(home / "dashboard_chat-2-2.jsonl", 9, renamed)
    rows = _reader_lists(home)
    assert renamed in {row.get("title") for row in rows}
    redactions.clear()
    assert shown_title(renamed) == redact(renamed)
    assert redactions == [renamed]


def test_a_form_saved_for_another_title_is_not_used(home, redactions):
    _gateway_saves(home)
    header, entries = _file(home)
    for entry in entries:
        entry[6][0] = search_shown_text.title_digest("some other title")
    _rewrite(home, header, entries)
    _reader_lists(home)
    redactions.clear()
    assert shown_title(SECRET_TITLE) == redact(SECRET_TITLE)
    assert redactions == [SECRET_TITLE]


def test_an_older_file_without_redacted_titles_lists_and_redacts_live(home, redactions):
    _gateway_saves(home)
    header, entries = _file(home)
    del header["shown"]
    _rewrite(home, header, [entry[:6] for entry in entries])
    rows = _reader_lists(home)
    assert len(rows) == 2
    redactions.clear()
    assert shown_title(SECRET_TITLE) == redact(SECRET_TITLE)
    assert redactions == [SECRET_TITLE]


def test_a_gateway_started_on_an_older_file_writes_the_forms_with_no_row_changed(home):
    _gateway_saves(home)
    header, entries = _file(home)
    del header["shown"]
    _rewrite(home, header, [entry[:6] for entry in entries])
    _new_process()
    _gateway_saves(home)
    header, entries = _file(home)
    assert header["shown"] == search_shown_text.title_marker()
    assert all(len(entry) == 7 for entry in entries)


def test_an_entry_whose_redacted_title_has_another_shape_keeps_its_row(home, redactions):
    _gateway_saves(home)
    header, entries = _file(home)
    for entry in entries:
        entry[6] = {"newer": "shape"}
    _rewrite(home, header, entries)
    rows = _reader_lists(home)
    assert len(rows) == 2
    redactions.clear()
    assert shown_title(SECRET_TITLE) == redact(SECRET_TITLE)
    assert redactions == [SECRET_TITLE]
