"""An untitled session lists one title, whether or not a full read left its parse behind:
``_cached_head`` (the kept ``_msg_cache`` parse) agrees with the 21-line head scan."""

from __future__ import annotations

import builtins
import json
import os
from collections import Counter
from pathlib import Path

import pytest

from kiro_crew import history_listing_memo, history_search, history_search_listing
from kiro_crew.history import ConversationLog

_KEY = "dashboard_chat-7-1790874605"
_META = {"_type": "metadata", "created_at": "2026-01-01T00:00:00"}


def _write(directory: Path, rows: list[dict]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_KEY}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    os.utime(path, ns=(1_700_000_000 * 10**9, 1_700_000_000 * 10**9))


def _late_user_rows() -> list[dict]:
    """A turn opened by a picture alone (no text), 20 tool rows, then the first typed message."""
    tools = [
        {"role": "tool", "content": f"Read file {i}", "meta": {"tool_call_id": f"call-{i}"}}
        for i in range(20)
    ]
    return [
        _META,
        _user(""),
        *tools,
        {"role": "assistant", "content": "Done."},
        _user("Deploy the staging stack"),
    ]


def _assistant_rows(n: int) -> list[dict]:
    return [{"role": "assistant", "content": f"step {i}"} for i in range(n)]


def _user(text: str) -> dict:
    return {"role": "user", "content": text}


@pytest.fixture(autouse=True)
def _no_listing_memo(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)


def _titles(rows: list[dict]) -> list[str]:
    return [r["title"] for r in rows if r["key"] == _KEY]


def test_full_read_does_not_retitle_a_session_whose_first_message_is_past_the_head(
    tmp_path: Path,
) -> None:
    sessions = tmp_path / "sessions"
    _write(sessions, _late_user_rows())
    log = ConversationLog(sessions)

    cold = _titles(log.list_sessions())
    # The read a tool_call_id lookup makes on the MCP process's kept log.
    rows, _keys = log.derive_messages_chained_full_with_keys(_KEY)
    assert len(rows) == 23
    warm = _titles(log.list_sessions())
    other_log = _titles(ConversationLog(sessions).list_sessions_indexed())

    assert cold == other_log == [_KEY]
    assert warm == cold, f"{cold} before a full read, {warm} after it (another log: {other_log})"


@pytest.mark.parametrize(
    ("rows", "title"),
    [
        pytest.param([_META, *_assistant_rows(22), _user("late")], _KEY, id="user-on-parse-row-23"),
        pytest.param([*_assistant_rows(20), _user("go")], "go", id="no-metadata-user-on-row-21"),
        pytest.param([_META, *_assistant_rows(19), _user("go")], "go", id="user-on-parse-row-20"),
        pytest.param([_META, *_assistant_rows(20), _user("go")], _KEY, id="user-on-parse-row-21"),
        pytest.param([_META], _KEY, id="metadata-only"),
        pytest.param([_META, *_assistant_rows(20)], _KEY, id="20-rows-no-user-text"),
    ],
)
def test_nearby_shapes_list_the_same_title_cold_and_after_a_full_read(
    tmp_path: Path, rows: list[dict], title: str
) -> None:
    sessions = tmp_path / "sessions"
    _write(sessions, rows)
    log = ConversationLog(sessions)

    cold = _titles(log.list_sessions())
    log.derive_messages_chained_full_with_keys(_KEY)
    warm = _titles(log.list_sessions())
    # The listing index built after a full read, against one built cold.
    read_first = ConversationLog(sessions)
    read_first.derive_messages_chained_full_with_keys(_KEY)
    indexed_after_read = _titles(read_first.list_sessions_indexed())
    indexed_cold = _titles(ConversationLog(sessions).list_sessions_indexed())

    assert cold == warm == indexed_after_read == indexed_cold == [title]


@pytest.mark.parametrize(("assistant_rows", "titled"), [(19, True), (20, False)])
def test_the_head_scan_reads_the_metadata_line_and_20_message_rows(
    tmp_path: Path, assistant_rows: int, titled: bool
) -> None:
    """The head scan's bound, which ``_cached_head``'s 20-row cut of the kept parse repeats."""
    sessions = tmp_path / "sessions"
    _write(sessions, [_META, *_assistant_rows(assistant_rows), _user("go")])

    with open(sessions / f"{_KEY}.jsonl", encoding="utf-8") as f:
        title, _has_messages = history_search.SessionCatalogProjection._scan_head_lines(f)

    assert (title == "go") is titled


def test_a_short_parse_with_no_user_text_still_answers_from_the_cache(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    _write(sessions, [_META, *_assistant_rows(20)])
    log = ConversationLog(sessions)
    log.derive_messages_chained_full_with_keys(_KEY)
    stat = (sessions / f"{_KEY}.jsonl").stat()

    answer = history_search_listing._cached_head(log, _KEY, log._cache_identity(stat), stat)

    assert answer == (None, True)


def test_kept_parse_still_answers_a_head_title_without_opening_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tmp_path / "sessions"
    _write(sessions, [_META, _user("Plan the launch")])
    log = ConversationLog(sessions)
    assert _titles(log.list_sessions()) == ["Plan the launch"]
    log.derive_messages_chained_full_with_keys(_KEY)
    log._title_scan_cache.clear()

    opened: Counter = Counter()
    real_open = builtins.open

    def counting_open(file, *args, **kwargs):  # type: ignore[no-untyped-def]
        opened[Path(os.fspath(file)).name] += 1
        return real_open(file, *args, **kwargs)

    # The head read (``history_search``) and the metadata read (``listing_row``).
    monkeypatch.setattr(history_search, "open", counting_open, raising=False)
    monkeypatch.setattr(history_search_listing, "open", counting_open, raising=False)
    assert _titles(log.list_sessions()) == ["Plan the launch"]
    assert opened[f"{_KEY}.jsonl"] == 0, opened
