"""Codex's 5-hour and weekly windows, read from the rollout logs under ``CODEX_HOME``."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.dashboard.handlers.usage as usage_mod
from conftest import requires_symlinks
from kiro_crew.dashboard.handlers.codex_usage import read_codex_rate_limits

#: 2100-01-01, a reset time that has not passed.
_FUTURE = 4102444800

#: The moment every log's write time counts from. A volume that stores no date before 1980
#: (FAT) keeps stamps counted from it apart.
_EPOCH = 1_700_000_000


def _token_count(stamp: str, primary: float, secondary: float, *, resets_at: int = _FUTURE) -> dict:
    return {
        "timestamp": stamp,
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": primary, "window_minutes": 300, "resets_at": resets_at},
                "secondary": {
                    "used_percent": secondary,
                    "window_minutes": 10080,
                    "resets_at": _FUTURE,
                },
            },
        },
    }


def _rollout(home: Path, day: str, name: str, lines: list[object], mtime: float) -> Path:
    """Write one log, last written *mtime* seconds after ``_EPOCH``."""
    path = home / "sessions" / day / f"rollout-{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines),
        encoding="utf-8",
    )
    os.utime(path, (_EPOCH + mtime, _EPOCH + mtime))
    return path


@pytest.fixture(autouse=True)
def _no_kept_reading(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no reading that an earlier test kept in the module."""
    import kiro_crew.dashboard.handlers.codex_usage as codex_usage

    _floor_monkeypatch.setattr(codex_usage, "_last_reading", None)


@pytest.fixture
def codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    return home


def test_the_newest_block_wins_and_bad_lines_are_skipped(codex_home: Path) -> None:
    _rollout(codex_home, "2026/11/05", "old", [_token_count("2026-11-05T10:00:00Z", 90, 95)], 1000)
    newest = _rollout(
        codex_home,
        "2026/11/06",
        "new",
        [
            _token_count("2026-11-06T09:00:00Z", 20, 60),
            _token_count("2026-11-06T10:00:00Z", 30, 63),
            '{"payload": {"rate_limits": ',
            {"timestamp": "2026-11-06T10:00:01Z", "type": "event_msg", "payload": {}},
        ],
        2000,
    )

    reading = read_codex_rate_limits()

    assert reading == {
        "five_hour": {
            "used_percent": 30,
            "resets_at": _FUTURE,
            "window_minutes": 300,
            "stale": False,
        },
        "weekly": {
            "used_percent": 63,
            "resets_at": _FUTURE,
            "window_minutes": 10080,
            "stale": False,
        },
        "captured_at": "2026-11-06T10:00:00Z",
        "source_mtime": newest.lstat().st_mtime,
    }


def test_a_resumed_session_in_an_older_day_directory_wins(codex_home: Path) -> None:
    for index in range(5):
        stamp = f"2026-11-07T0{index}:00:00Z"
        _rollout(codex_home, "2026/11/07", f"new-{index}", [_token_count(stamp, 1, 1)], 100 + index)
    _rollout(
        codex_home, "2026/11/01", "resumed", [_token_count("2026-11-07T09:00:00Z", 90, 95)], 200
    )

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["five_hour"]["used_percent"] == 90


def test_no_logs_is_no_data(codex_home: Path) -> None:
    assert read_codex_rate_limits() is None


def test_a_reading_outlives_the_deleted_log_for_the_same_store_only(
    codex_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disposable Codex session deletes its rollout; the meter keeps the last reading."""
    import kiro_crew.dashboard.handlers.codex_usage as codex_usage

    monkeypatch.setattr(codex_usage, "time", SimpleNamespace(time=lambda: 1000.0))
    log = _rollout(
        codex_home,
        "2026/11/06",
        "incognito",
        [_token_count("2026-11-06T10:00:00Z", 10, 63, resets_at=2000)],
        1,
    )
    first = read_codex_rate_limits()
    assert first is not None and first["five_hour"]["stale"] is False
    log.unlink()
    monkeypatch.setattr(codex_usage, "time", SimpleNamespace(time=lambda: _FUTURE - 1))

    kept = read_codex_rate_limits()

    assert kept is not None
    assert kept["five_hour"]["used_percent"] == 10
    assert kept["five_hour"]["stale"] is True
    assert kept["weekly"]["stale"] is False
    other = tmp_path / "other-codex"
    other.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(other))
    assert read_codex_rate_limits() is None


def test_an_older_block_in_a_kept_log_does_not_replace_a_newer_reading(codex_home: Path) -> None:
    """After the disposable log goes, a persistent log's older block loses to the kept one."""
    persistent = _rollout(
        codex_home,
        "2026/11/05",
        "persistent",
        [_token_count("2026-11-05T09:00:00Z", 10, 20)],
        1,
    )
    disposable = _rollout(
        codex_home,
        "2026/11/06",
        "incognito",
        [_token_count("2026-11-06T10:00:00Z", 90, 63)],
        2,
    )
    assert read_codex_rate_limits()["five_hour"]["used_percent"] == 90
    disposable.unlink()
    # A line with no block still moves the persistent log's modification time past the kept one.
    with persistent.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"timestamp": "2026-11-06T11:00:00Z", "type": "x"}) + "\n")
    os.utime(persistent, (_EPOCH + 3, _EPOCH + 3))

    kept = read_codex_rate_limits()

    assert kept is not None
    assert kept["five_hour"]["used_percent"] == 90
    assert kept["captured_at"] == "2026-11-06T10:00:00Z"
    # A log that was written before the persistent one can still hold a newer block.
    _rollout(
        codex_home, "2026/11/06", "older-log", [_token_count("2026-11-06T11:00:00Z", 50, 60)], 2.5
    )
    assert read_codex_rate_limits()["five_hour"]["used_percent"] == 50
    _rollout(
        codex_home,
        "2026/11/05",
        "persistent",
        [
            _token_count("2026-11-05T09:00:00Z", 10, 20),
            _token_count("2026-11-06T12:00:00Z", 95, 64),
        ],
        4,
    )
    assert read_codex_rate_limits()["five_hour"]["used_percent"] == 95


def _two_codex_sessions(home: Path) -> None:
    """Chat B ended a turn at 10:05; chat A, whose newest block is from 09:00, wrote last.

    A was resumed at 10:06 after its 5-hour window reset and is mid-turn: its user message
    and tool call carry no block, but they make A's log the most recently written one.
    """
    _rollout(
        home,
        "2026/11/06",
        "chat-a",
        [
            _token_count("2026-11-06T09:00:00Z", 97, 40, resets_at=1),
            {"timestamp": "2026-11-06T10:06:00Z", "type": "event_msg", "payload": {}},
            {"timestamp": "2026-11-06T10:06:05Z", "type": "response_item", "payload": {}},
        ],
        3000,
    )
    _rollout(home, "2026/11/06", "chat-b", [_token_count("2026-11-06T10:05:00Z", 12, 41)], 2000)


@pytest.mark.parametrize("kept", [False, True], ids=["nothing-kept", "an-older-reading-kept"])
def test_the_newest_block_wins_over_the_most_recently_written_log(
    codex_home: Path, kept: bool
) -> None:
    if kept:
        # A reading kept from a log since deleted, older than both sessions' blocks.
        gone = _rollout(
            codex_home,
            "2026/11/06",
            "incognito",
            [_token_count("2026-11-06T08:00:00Z", 50, 39)],
            1000,
        )
        assert read_codex_rate_limits()["captured_at"] == "2026-11-06T08:00:00Z"
        gone.unlink()
    _two_codex_sessions(codex_home)

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["captured_at"] == "2026-11-06T10:05:00Z"
    assert reading["five_hour"] == {
        "used_percent": 12,
        "resets_at": _FUTURE,
        "window_minutes": 300,
        "stale": False,
    }


def test_a_tie_between_two_logs_goes_to_the_most_recently_written_one(codex_home: Path) -> None:
    stamp = "2026-11-06T10:05:00Z"
    _rollout(codex_home, "2026/11/06", "older", [_token_count(stamp, 30, 50)], 2000)
    _rollout(codex_home, "2026/11/06", "newer", [_token_count(stamp, 31, 51)], 3000)

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["five_hour"]["used_percent"] == 31


def test_the_newest_block_wins_past_a_log_with_no_block_or_an_unreadable_tail(
    codex_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.dashboard.handlers.codex_usage as codex_usage

    _two_codex_sessions(codex_home)
    no_block = {"timestamp": "2026-11-06T10:07:00Z", "type": "event_msg", "payload": {}}
    _rollout(codex_home, "2026/11/06", "no-block", [no_block], 4000)
    unreadable = _rollout(
        codex_home, "2026/11/06", "unreadable", [_token_count("2026-11-06T11:00:00Z", 99, 99)], 5000
    )
    tail_lines = codex_usage._tail_lines

    def _tail_or_refuse(path: Path) -> list[bytes]:
        if path == unreadable:
            raise PermissionError(str(path))
        return tail_lines(path)

    monkeypatch.setattr(codex_usage, "_tail_lines", _tail_or_refuse)

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["captured_at"] == "2026-11-06T10:05:00Z"


def _clock(monkeypatch: pytest.MonkeyPatch, stamp: str) -> None:
    """Set the reader's wall clock to *stamp*."""
    import kiro_crew.dashboard.handlers.codex_usage as codex_usage

    now = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    monkeypatch.setattr(codex_usage, "time", SimpleNamespace(time=lambda: now))


def _undated(primary: float, secondary: float) -> dict:
    """A block line with no ``timestamp``, so when it was recorded is unknown."""
    line = _token_count("", primary, secondary)
    del line["timestamp"]
    return line


def _append(log: Path, line: dict, mtime: float) -> None:
    """Append *line*; the log is then last written *mtime* seconds after ``_EPOCH``."""
    with log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")
    os.utime(log, (_EPOCH + mtime, _EPOCH + mtime))


@pytest.mark.parametrize(
    ("chat_a", "chat_b"), [(3000, 2000), (2000, 3000)], ids=["a-written-last", "b-written-last"]
)
def test_the_newest_dated_reading_wins_over_an_undated_kept_one_in_either_order(
    codex_home: Path, monkeypatch: pytest.MonkeyPatch, chat_a: float, chat_b: float
) -> None:
    """A reading kept from a deleted log has no timestamp; two surviving logs have one each."""
    _clock(monkeypatch, "2026-11-06T10:06:00Z")
    gone = _rollout(codex_home, "2026/11/06", "incognito", [_undated(50, 39)], 2500)
    assert read_codex_rate_limits()["captured_at"] is None
    gone.unlink()
    a_block = _token_count("2026-11-06T09:00:00Z", 97, 40)
    _rollout(codex_home, "2026/11/06", "chat-a", [a_block], chat_a)
    b_block = _token_count("2026-11-06T10:05:00Z", 12, 41)
    _rollout(codex_home, "2026/11/06", "chat-b", [b_block], chat_b)

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["captured_at"] == "2026-11-06T10:05:00Z"
    assert reading["five_hour"]["used_percent"] == 12


@pytest.mark.parametrize("pick_last", [True, False], ids=["pick-written-last", "other-last"])
@pytest.mark.parametrize(
    "case",
    ["a-tie", "undated", "a-second-later", "its-log-gone", "far-future", "far-future-shown"],
)
def test_the_pick_gives_way_only_to_a_later_block_not_past_the_clock(
    codex_home: Path, monkeypatch: pytest.MonkeyPatch, case: str, pick_last: bool
) -> None:
    """The most recently written log's block shows unless the other's is certainly newer.

    A tie, a block with no timestamp and one dated past the clock (a clock set forward, then
    corrected) are not. A block a second later, and not past the clock, is, and it still
    shows once its log is deleted. Only a block taking the pick's place is held to the clock:
    one dated past it that is itself the pick, or kept as the pick, still shows.
    """
    stamps = {"a-tie": "2026-11-06T10:00:00Z", "far-future": "2099-01-01T00:00:00Z"}
    stamp = stamps.get(case.replace("-shown", ""), "2026-11-06T10:00:01Z")
    block = _undated(12, 41) if case == "undated" else _token_count(stamp, 12, 41)
    pick = _token_count("2026-11-06T10:00:00Z", 9, 40)
    _rollout(codex_home, "2026/11/06", "pick", [pick], 3000 if pick_last else 2000)
    other = _rollout(codex_home, "2026/11/06", "other", [block], 2500)
    if case in ("its-log-gone", "far-future-shown"):
        # Shown (the second while the clock was set forward), then its log is deleted.
        _clock(monkeypatch, "2099-01-01T00:00:01Z" if case == "far-future-shown" else stamp)
        assert read_codex_rate_limits()["five_hour"]["used_percent"] == 12
        other.unlink()
    _clock(monkeypatch, "2026-11-06T10:00:01Z")

    reading = read_codex_rate_limits()

    assert reading is not None
    certainly_newer = case in ("a-second-later", "its-log-gone")
    assert reading["five_hour"]["used_percent"] == (12 if certainly_newer or not pick_last else 9)


@pytest.mark.parametrize("chat_last", [True, False], ids=["chat-written-last", "other-last"])
@pytest.mark.parametrize(
    "other_at", ["09:00", "10:30", "08:30"], ids=["older", "newer", "after-a-clock-set-back"]
)
@pytest.mark.parametrize(
    "case", ["nothing-kept", "its-earlier-block-kept", "its-log-deleted", "tail-past-the-10:00"]
)
def test_an_undated_block_keeps_the_write_order_pick_or_a_later_dated_block_wins(
    codex_home: Path, monkeypatch: pytest.MonkeyPatch, case: str, other_at: str, chat_last: bool
) -> None:
    """chat's newest block, after its 10:00 one, has no timestamp; the other log's has one.

    Read in either order, the card shows the most recently written log's block, a dated block
    whose timestamp is strictly later than that one's and not past the clock, or the block
    chat wrote after its 10:00 one when that one was shown. A clock set back to 08:45 after
    chat's 10:00 line gives the same logs with the other block at 08:30.
    """
    import kiro_crew.dashboard.handlers.codex_usage as codex_usage

    _clock(monkeypatch, "2026-11-06T08:45:00Z" if other_at == "08:30" else "2026-11-06T11:00:00Z")
    other = _token_count(f"2026-11-06T{other_at}:00Z", 9, 40)
    _rollout(codex_home, "2026/11/06", "other", [other], 2000 if chat_last else 4000)
    log = _rollout(
        codex_home, "2026/11/06", "chat", [_token_count("2026-11-06T10:00:00Z", 10, 40)], 2500
    )
    if case == "its-earlier-block-kept":
        # While the clock is behind chat's 10:00, that block cannot replace the other's.
        behind = other_at == "08:30" and not chat_last
        newer = other["timestamp"] if behind else max(other["timestamp"], "2026-11-06T10:00:00Z")
        assert read_codex_rate_limits()["captured_at"] == newer
    _append(log, _undated(11, 41), 3000)
    if case in ("its-log-deleted", "tail-past-the-10:00"):
        assert read_codex_rate_limits()["five_hour"]["used_percent"] == (11 if chat_last else 9)
    if case == "its-log-deleted":
        log.unlink()
    if case == "tail-past-the-10:00":
        # The log outgrows the tail, which now starts inside the 10:00 line and drops it.
        _append(log, {"type": "event_msg", "payload": {}}, 3500)
        monkeypatch.setattr(codex_usage, "_TAIL_BYTES", log.stat().st_size - 20)

    reading = read_codex_rate_limits()

    assert reading is not None
    after_shown = case == "its-earlier-block-kept" and other_at == "09:00"
    assert reading["five_hour"]["used_percent"] == (11 if chat_last or after_shown else 9)


@pytest.mark.parametrize("other_last", [True, False], ids=["other-written-last", "chat-last"])
@pytest.mark.parametrize(
    "later",
    [None, "2026-11-06T09:30:00Z", "2099-01-01T00:00:00Z"],
    ids=["undated", "dated-before-it", "dated-past-the-clock"],
)
def test_the_block_shown_gives_way_to_the_next_one_its_log_writes(
    codex_home: Path, monkeypatch: pytest.MonkeyPatch, later: str | None, other_last: bool
) -> None:
    """chat's 10:00 block shows over the other log's 09:00 one, and then chat writes another.

    With the other log written last, the 10:00 block took the pick's place, and chat's next
    block takes its place whatever its timestamp says, since a log's lines are in the order
    they were recorded; a later block in the other log, not past the clock, then wins. With
    chat written last, the 10:00 block is the pick and the kept reading, and the next one is
    judged against it as before: one dated before it loses, and one dated past the clock is
    the pick and stays the kept reading.
    """
    _clock(monkeypatch, "2026-11-06T11:00:00Z")
    other = _rollout(
        codex_home,
        "2026/11/06",
        "other",
        [_token_count("2026-11-06T09:00:00Z", 9, 40)],
        4000 if other_last else 2000,
    )
    chat = _rollout(
        codex_home, "2026/11/06", "chat", [_token_count("2026-11-06T10:00:00Z", 10, 40)], 2500
    )
    assert read_codex_rate_limits()["five_hour"]["used_percent"] == 10
    _append(chat, _undated(11, 41) if later is None else _token_count(later, 11, 41), 3000)
    second = read_codex_rate_limits()
    _append(other, _token_count("2026-11-06T10:30:00Z", 13, 42), 5000)

    third = read_codex_rate_limits()

    assert second is not None and third is not None
    dated_before = later is not None and later < "2026-11-06T10:00:00Z"
    assert second["five_hour"]["used_percent"] == (10 if dated_before and not other_last else 11)
    stays = later is not None and later > "2026-11-06T11:00:00Z" and not other_last
    assert third["five_hour"]["used_percent"] == (11 if stays else 13)


def test_a_windowless_block_that_names_a_plan_does_not_hide_an_older_reading(
    codex_home: Path,
) -> None:
    _rollout(codex_home, "2026/11/05", "old", [_token_count("2026-11-05T10:00:00Z", 30, 40)], 1000)
    gap = _token_count("2026-11-06T10:00:00Z", 0, 0)
    gap["payload"]["rate_limits"].update({"primary": None, "secondary": None, "plan_type": "plus"})
    _rollout(codex_home, "2026/11/06", "new", [gap], 2000)

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["five_hour"]["used_percent"] == 30
    assert reading["captured_at"] == "2026-11-05T10:00:00Z"


def test_a_newest_block_with_no_windows_is_not_replaced_by_an_older_one(
    codex_home: Path,
) -> None:
    _rollout(codex_home, "2026/11/05", "old", [_token_count("2026-11-05T10:00:00Z", 90, 95)], 1000)
    no_plan = _token_count("2026-11-06T10:00:00Z", 0, 0)
    no_plan["payload"]["rate_limits"].update({"primary": None, "secondary": None})
    newest = _rollout(codex_home, "2026/11/06", "new", [no_plan], 2000)

    assert read_codex_rate_limits() == {
        "five_hour": None,
        "weekly": None,
        "captured_at": "2026-11-06T10:00:00Z",
        "source_mtime": newest.lstat().st_mtime,
    }


#: A real ``token_count`` line from Codex CLI 0.164.0 on the amazon-bedrock model
#: provider. That sign-in writes ``rate_limits`` with no windows and no plan.
_LIVE_NO_WINDOWS = (
    Path(__file__).parent / "fixtures/codex_rollout/token-count-no-windows-live.jsonl"
)


def test_a_live_block_from_another_provider_reads_as_no_windows(codex_home: Path) -> None:
    _rollout(codex_home, "2026/10/23", "old", [_token_count("2026-10-23T10:00:00Z", 90, 95)], 1000)
    line = _LIVE_NO_WINDOWS.read_text(encoding="utf-8").strip()
    newest = _rollout(codex_home, "2026/10/24", "live", [line], 2000)

    assert read_codex_rate_limits() == {
        "five_hour": None,
        "weekly": None,
        "captured_at": "2026-10-24T23:09:08.881Z",
        "source_mtime": newest.lstat().st_mtime,
    }


def test_a_window_past_its_reset_is_stale(codex_home: Path) -> None:
    _rollout(
        codex_home,
        "2026/11/06",
        "a",
        [_token_count("2026-11-06T10:00:00Z", 10, 63, resets_at=1)],
        1,
    )

    reading = read_codex_rate_limits()

    assert reading is not None
    assert reading["five_hour"]["stale"] is True
    assert reading["weekly"]["stale"] is False


@requires_symlinks
def test_a_log_linked_to_the_credential_file_is_not_read(codex_home: Path) -> None:
    credential = codex_home / "auth.json"
    credential.write_text(json.dumps(_token_count("2026-11-06T10:00:00Z", 10, 63)) + "\n")
    link = codex_home / "sessions" / "2026" / "11" / "06" / "rollout-link.jsonl"
    link.parent.mkdir(parents=True)
    link.symlink_to(credential)

    assert read_codex_rate_limits() is None


@pytest.mark.asyncio
async def test_the_usage_route_carries_the_reading(
    codex_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rollout(codex_home, "2026/11/06", "a", [_token_count("2026-11-06T10:00:00Z", 10, 63)], 1)

    async def _snapshot() -> tuple[dict, bool]:
        return usage_mod._empty_session_summary(), False

    monkeypatch.setattr(usage_mod, "_CACHE", {})
    monkeypatch.setattr(usage_mod, "_CACHE_TS", 0.0)
    monkeypatch.setattr(usage_mod, "_usage_sessions_snapshot", _snapshot)
    monkeypatch.setattr(usage_mod, "get_usage_cache", lambda: {})
    app = web.Application()
    app.router.add_get("/api/usage/kiro", usage_mod.api_kiro_usage)
    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/usage/kiro")
        data = await response.json()

    assert response.status == 200
    assert data["codex"]["five_hour"]["used_percent"] == 10
    assert data["codex"]["weekly"]["used_percent"] == 63
