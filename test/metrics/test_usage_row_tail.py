"""A chat's spend read on from its last read: the full read's answer, for the new bytes only.

Every case changes the shards between two reads and compares the second answer, field by
field, with :func:`_full`: the same function over ``usage_rows.slot_rows``, which keeps
nothing. Shards are synthetic rows in a temp directory, and the clock is pinned.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import session_surface, usage_row_tail
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard.handlers import telemetry_chat_spend as spend_mod
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers.telemetry_chat_spend import chat_spend
from kiro_crew.usage_rows import slot_rows

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
SLOT = f"chat-7-{int((NOW - timedelta(days=5)).timestamp())}"
#: Filler that no chat asked about here owns.
OTHER = "chat-9-1798000000"


class _Reads:
    """What the shard reads took: bytes read, and the files opened."""

    def __init__(self) -> None:
        self.bytes = 0
        self.opened: list[str] = []
        #: Runs once, inside the next open: what another reader or writer does meanwhile.
        self.during = None
        #: Bytes a handle gives before its next read fails.
        self.fail_after: int | None = None


class _Handle:
    def __init__(self, fh, reads: _Reads) -> None:
        self._fh, self._reads = fh, reads
        self.seek, self.tell, self.fileno = fh.seek, fh.tell, fh.fileno

    def read(self, size: int) -> bytes:
        if self._reads.fail_after is not None:
            size, self._reads.fail_after = self._reads.fail_after, 0
            if not size:
                raise OSError("the disk went away")
        data = self._fh.read(size)
        self._reads.bytes += len(data)
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self._fh.close()


@pytest.fixture(autouse=True)
def shards(tmp_path, _floor_monkeypatch):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is None else NOW.astimezone(tz)

    folder = tmp_path / "tokens"
    folder.mkdir()
    _floor_monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", folder)
    _floor_monkeypatch.setattr(usage_mod, "datetime", _Frozen)
    _floor_monkeypatch.setattr(spend_mod, "subagent_credit_parts", lambda slots: ({}, False))
    return folder


@pytest.fixture
def reads(monkeypatch):
    seen = _Reads()
    real = Path.open

    def opened(self, mode="r", *args, **kwargs):
        fh = real(self, mode, *args, **kwargs)
        if mode != "rb" or self.suffix != ".jsonl":
            return fh
        seen.opened.append(self.name)
        if seen.during is not None:
            during, seen.during = seen.during, None
            during()
        return _Handle(fh, seen)

    monkeypatch.setattr(Path, "open", opened)
    return seen


def _line(ago_hours: float, slot: str = SLOT, **extra) -> str:
    row = {
        "_type": "tokens",
        "ts": (NOW - timedelta(hours=ago_hours)).isoformat(),
        "slot": slot,
        "model": "model-a",
        "provider": "acp",
        "agent": "kirocrew",
        "input": 100,
        "output": 20,
        "cache_create": 5,
        "cache_read": 1000,
        "credits": 1.1,
        "tool_calls": {"read": 3},
    }
    return json.dumps({**row, **extra}) + "\n"


def _shard(folder: Path, ago_days: int = 0) -> Path:
    return folder / f"{(NOW - timedelta(days=ago_days)).strftime('%Y-%m-%d')}.jsonl"


def _append(path: Path, *lines: str) -> int:
    with open(path, "ab") as fh:
        return sum(fh.write(line.encode()) for line in lines)


def _ask(slot: str = SLOT, **kw):
    return chat_spend(slot, now=NOW.timestamp(), **kw)


def _full(slot: str = SLOT, **kw):
    """The answer with nothing kept: every shard of the window read whole."""
    tail = spend_mod.tail_slot_rows
    spend_mod.tail_slot_rows = lambda key, keep, fields, days, **walk: slot_rows(keep, days, **walk)
    try:
        return _ask(slot, **kw)
    finally:
        spend_mod.tail_slot_rows = tail


def _mixed(folder: Path) -> None:
    """Two days of one chat in every shape a row takes, beside another chat's rows."""
    _append(
        _shard(folder, 1),
        _line(26, credits=0.1),
        _line(25, credits=0.2, model="model-b", agent="other"),
        _line(25, slot=OTHER, credits=50),
        _line(24.5, credits=0, cost=0.07),
    )
    _append(
        _shard(folder),
        _line(3, credits=0.3, surface="bg:chat_title"),
        _line(2, credits=0, input=0, output=0, cache_create=0, cache_read=0),
        _line(2, credits=None, model=None, agent=None),
        "not json\n",
    )


def test_a_second_read_opens_nothing_and_answers_the_same(shards, reads):
    _mixed(shards)
    full = _full()
    first = _ask()
    reads.bytes, reads.opened = 0, []
    assert _ask() == first == full
    assert (reads.bytes, reads.opened) == (0, [])


def test_an_open_file_that_tells_another_time_costs_no_second_read(shards, reads, monkeypatch):
    """On Windows ``st_ctime`` is an open file's change time but a path's creation time."""
    real = os.fstat

    def later(fd: int) -> SimpleNamespace:
        st = real(fd)
        told = {name: getattr(st, name) for name in dir(st) if name.startswith("st_")}
        return SimpleNamespace(**{**told, "st_ctime_ns": st.st_ctime_ns + 1_000_000})

    _mixed(shards)
    monkeypatch.setattr(os, "fstat", later)
    first = _ask()
    reads.bytes, reads.opened = 0, []
    assert _ask() == first
    assert (reads.bytes, reads.opened) == (0, [])


def test_new_rows_cost_their_own_bytes_not_the_shards(shards, reads):
    _append(_shard(shards), *(_line(5, slot=OTHER) for _ in range(2000)), _line(4))
    _ask()
    last = len(_line(4))
    added = _append(_shard(shards), _line(1, credits=2.5), _line(0.5, slot=OTHER))
    reads.bytes = 0
    out = _ask()
    assert reads.bytes == last + added
    assert out == _full()
    assert (out["turns"], out["credits"]) == (2, 3.6)


def test_a_new_days_file_is_read_and_the_old_one_is_not(shards, reads):
    _append(_shard(shards, 1), _line(25))
    _ask()
    _append(_shard(shards), _line(1))
    reads.opened = []
    out = _ask()
    assert reads.opened == [_shard(shards).name]
    assert out == _full() and out["turns"] == 2


def test_a_row_added_to_an_old_day_is_counted(shards):
    _append(_shard(shards, 2), _line(50))
    _append(_shard(shards), _line(1))
    _ask()
    _append(_shard(shards, 2), _line(49, credits=7.0, model="model-b"))
    out = _ask()
    assert out == _full() and out["credits"] == 9.2


@pytest.mark.parametrize("cut", [30, -1], ids=["half a row", "all but the newline"])
def test_a_row_written_in_two_parts_counts_once(shards, cut):
    _append(_shard(shards), _line(3))
    _ask()
    line = _line(1, credits=4.0)
    _append(_shard(shards), line[:cut])
    for _ in range(2):
        out = _ask()
        assert out == _full()
        assert out["turns"] == (2 if cut == -1 else 1)
    _append(_shard(shards), line[cut:], _line(0.5))
    out = _ask()
    assert out == _full() and out["turns"] == 3


def _truncate(path: Path) -> None:
    os.truncate(path, len(_line(3)))


def _rewrite_longer(path: Path) -> None:
    with open(path, "r+b") as fh:
        fh.write(b"".join(_line(3, credits=9.0, agent="a-longer-name").encode() for _ in range(5)))


def _rewrite_same_size(path: Path) -> None:
    st = path.stat()
    with open(path, "r+b") as fh:
        fh.write(_line(3, credits=8.8).encode())
    # Whole seconds, so a filesystem that stores no finer time keeps the change.
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert path.stat().st_mtime_ns != st.st_mtime_ns


def _replace(path: Path) -> None:
    new = path.with_suffix(".new")
    new.write_text("".join(_line(3, credits=2.0) for _ in range(4)), encoding="utf-8")
    replace_with_retry(new, path)


@pytest.mark.parametrize("change", [_truncate, _rewrite_longer, _rewrite_same_size, _replace])
def test_a_file_that_is_not_the_one_read_is_read_whole(shards, change):
    _append(_shard(shards), _line(3), _line(2))
    _append(_shard(shards, 1), _line(25))
    before = _ask()
    change(_shard(shards))
    out = _ask()
    assert out == _full() and out != before
    _append(_shard(shards), _line(1))
    assert _ask() == _full()


@pytest.mark.parametrize("cut", [30, -1], ids=["half a row", "all but the newline"])
def test_an_edit_before_an_unfinished_last_row_is_seen(shards, reads, cut):
    """The unfinished row is kept with the file's own stat, so the edit changes it."""
    _append(_shard(shards), _line(3), _line(2), _line(1)[:cut])
    before = _ask()
    reads.opened = []
    assert _ask() == before and reads.opened == []
    _rewrite_same_size(_shard(shards))
    out = _ask()
    assert out == _full() and out["credits"] == round(before["credits"] + 7.7, 1)


def test_a_deleted_file_stops_counting(shards):
    _append(_shard(shards, 1), _line(25))
    _append(_shard(shards), _line(1))
    _ask()
    _shard(shards, 1).unlink()
    out = _ask()
    assert out == _full() and out["turns"] == 1


def test_a_reopened_or_renamed_chat_gets_its_own_rows(shards):
    """The start is in the key, and a new transcript or link makes another set of rows."""
    _append(
        _shard(shards),
        _line(4, slot="planning", transcript="dashboard:planning", credits=1.0),
        _line(3, slot="planning", transcript="dashboard:later", credits=2.0),
        _line(2, slot="other-name", transcript="dashboard:later", credits=4.0),
        _line(1, slot="chat-7-1798000000", credits=8.0),
    )
    asks = [
        ("planning", {"transcript": "dashboard:planning"}),
        ("planning", {"transcript": "dashboard:later"}),
        ("other-name", {"linked": "dashboard:later"}),
        ("planning", {"linked": "chat-7-1798000000"}),
    ]
    answers = [_ask(slot, **kw) for slot, kw in asks]
    assert [a["credits"] for a in answers] == [1.0, 6.0, 6.0, 9.0]
    assert answers == [_ask(slot, **kw) for slot, kw in asks]
    assert answers == [_full(slot, **kw) for slot, kw in asks]


@pytest.mark.parametrize("linked", ["cron:abcdef12", "cron-abcdef12"])
def test_a_cron_run_that_gets_its_own_tab_leaves_the_job(shards, monkeypatch, linked):
    """No row changes when a run gets a tab, so that is asked on every read."""
    run = "cron:abcdef12:run-a"
    _append(_shard(shards), _line(2, slot="cron:abcdef12"), _line(1, slot=run, credits=5.0))
    assert _ask("cron-abcdef12", linked=linked)["turns"] == 2
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset({run}))
    out = _ask("cron-abcdef12", linked=linked)
    assert out == _full("cron-abcdef12", linked=linked) and out["turns"] == 1


def test_the_sub_agent_part_is_read_every_time(shards, monkeypatch):
    _append(_shard(shards), _line(1))
    parts = {}
    monkeypatch.setattr(spend_mod, "subagent_credit_parts", lambda slots: (parts, False))
    assert _ask()["credits_subagents"] is None
    parts[SLOT] = 0.0
    assert _ask()["credits_subagents"] == 0.0


def test_a_read_that_overlaps_another_loses_nothing(shards, reads):
    """A second read, and a new row, land inside the first read; its older view is kept last."""
    _append(_shard(shards), _line(3))
    _ask()
    _append(_shard(shards), _line(2))
    inner = []

    def other_reader() -> None:
        _append(_shard(shards), _line(1, credits=6.0))
        inner.append(_ask())

    reads.during = other_reader
    _ask()
    assert inner[0]["turns"] == 3
    out = _ask()
    assert out == _full() and out["turns"] == 3


@pytest.mark.parametrize("read_before", [False, True])
def test_a_read_that_fails_half_way_leaves_nothing_behind(shards, reads, read_before):
    path = _shard(shards)
    _append(path, _line(4))
    if read_before:
        _ask()
    _append(path, _line(3), _line(2))
    reads.fail_after = len(_line(4)) + len(_line(3)) + 10
    _ask()
    assert reads.fail_after == 0, "the read did not fail"
    reads.fail_after = None
    out = _ask()
    assert out == _full() and out["turns"] == 3


def test_what_is_kept_is_bounded_and_the_oldest_goes_first(shards, monkeypatch):
    monkeypatch.setattr(usage_row_tail, "MAX_SESSIONS", 2)
    names = ["tab-a", "tab-b", "tab-c"]
    _append(_shard(shards), *(_line(1, slot=name) for name in names))
    for name in ["tab-a", "tab-b", "tab-a", "tab-c"]:
        _ask(name)
    assert [key[0] for key in usage_row_tail._KEPT] == ["tab-a", "tab-c"]

    one = sum(shard.weight for shard in usage_row_tail._KEPT[("tab-c", "", "")].values())
    monkeypatch.setattr(usage_row_tail, "MAX_KEPT_BYTES", one + 100)
    _ask("tab-b")
    assert [key[0] for key in usage_row_tail._KEPT] == ["tab-b"]
    _append(_shard(shards), _line(0.5, slot="tab-b", agent="x" * 500))
    out = _ask("tab-b")
    assert out == _full("tab-b") and out["turns"] == 2
    assert not usage_row_tail._KEPT, "a chat over the limit alone is not kept"


def test_only_the_fields_the_answer_needs_are_kept(shards):
    _append(_shard(shards), _line(1, note="z" * 5000))
    _ask()
    ((shard,),) = [tuple(kept.values()) for kept in usage_row_tail._KEPT.values()]
    ((_ts, row),) = shard.rows
    assert set(row) <= set(spend_mod._ROW_FIELDS)


@pytest.mark.asyncio
async def test_the_route_reads_the_shards_off_the_event_loop(shards, monkeypatch):
    ran_on = []
    real = usage_row_tail._read_shard

    def read(*args):
        ran_on.append(threading.get_ident())
        return real(*args)

    _append(_shard(shards), _line(1))
    monkeypatch.setattr(usage_row_tail, "_read_shard", read)
    monkeypatch.setattr(spend_mod, "time", SimpleNamespace(time=NOW.timestamp))

    class _Request(dict):
        query = {"slot": SLOT}
        app: dict = {}

    resp = await asyncio.wait_for(spend_mod.api_usage_chat_spend(_Request()), 30)
    assert json.loads(resp.body)["turns"] == 1
    assert ran_on and threading.get_ident() not in ran_on
