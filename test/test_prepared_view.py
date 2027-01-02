"""``dashboard.prepared_view``: a built answer is sent again only while it still stands."""

from __future__ import annotations

import asyncio
import os
import random
import string
import threading
from pathlib import Path

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import prepared_view, read_facts
from kiro_crew.dashboard.conditional_get import (
    GZIP_MIN_BYTES,
    conditional_json_response,
    gzip_bytes,
)
from kiro_crew.dashboard.handlers.crew_board_flight import BoardAnswer
from kiro_crew.dashboard.prepared_view import PreparedView
from kiro_crew.testing.wait import async_wait_until, finished

#: A modification time no write in a test can give a file again.
OLD_NS = 1_700_000_000_000_000_000
#: A step between two times that every file system keeps; NTFS counts in 100 ns.
STEP_NS = 1_000_000
#: The bound of a blocking stand-in: reached only by a test that hangs.
_LOST_S = 60.0


@pytest.fixture(autouse=True)
def _files_made_here_count_as_settled(_floor_monkeypatch):
    _floor_monkeypatch.setattr(read_facts, "SETTLE_NS", 0)


class _Notes:
    """A view over one file, with the questions and builds counted."""

    def __init__(self, tmp_path: Path, max_bytes: int = 1_000_000) -> None:
        self.file = tmp_path / "notes.txt"
        self.write("first")
        self.view: PreparedView[BoardAnswer] = PreparedView("notes", max_bytes=max_bytes)
        self.builds = 0
        #: Moved by a writer in this process, before its own answer.
        self.writes = 0
        #: What a source that must be awaited answers.
        self.packages = ["one"]
        self.status = 200
        self.error: Exception | None = None
        #: Cleared to hold a check at its first question, as a busy gateway does.
        self.checks = threading.Event()
        self.checks.set()
        self.asked = threading.Event()

    def write(self, text: str) -> None:
        self.file.write_text(text, encoding="utf-8")
        written = OLD_NS + STEP_NS * (len(text) + sum(map(ord, text)))
        os.utime(self.file, ns=(OLD_NS, written))

    def _ask(self) -> str:
        self.asked.set()
        assert self.checks.wait(_LOST_S), "nobody let the check go on"
        return "asked"

    async def _packages(self) -> list[str]:
        return list(self.packages)

    async def build(self, facts: read_facts.ReadFacts) -> BoardAnswer:
        self.builds += 1
        facts.value(self._ask, "asked")
        facts.live(lambda: self.writes, self.writes)
        facts.awaited(self._packages, await self._packages())
        facts.stat(str(self.file))
        body = self.file.read_bytes()
        if self.error is not None:
            raise self.error
        facts.seal()
        return BoardAnswer(self.status, body)

    async def get(self, *, owner: object = None, key: str = "all") -> bytes:
        kept = await finished(self.view.get(owner, key, self.build), "the view's answer")
        return kept.answer.body


@pytest.fixture
def notes(tmp_path):
    made = _Notes(tmp_path)
    yield made
    made.checks.set()


@pytest.mark.asyncio
async def test_a_change_from_outside_is_in_the_next_answer(notes):
    assert await notes.get() == b"first"
    notes.write("secnd")
    assert await notes.get() == b"secnd"
    notes.file.unlink()
    notes.write("third")
    assert await notes.get() == b"third"
    assert notes.builds == 3


@pytest.mark.asyncio
async def test_a_write_in_this_process_is_seen_without_asking_the_files(notes):
    await notes.get()
    notes.writes += 1
    notes.asked.clear()
    await notes.get()
    assert notes.builds == 2
    assert not notes.asked.is_set()


@pytest.mark.asyncio
async def test_a_source_that_must_be_awaited_is_asked_again(notes):
    await notes.get()
    await notes.get()
    assert notes.builds == 1
    notes.packages.append("two")
    await notes.get()
    assert notes.builds == 2


@pytest.mark.asyncio
async def test_a_failed_build_raises_and_keeps_nothing(notes):
    notes.error = OSError("disk")
    with pytest.raises(OSError, match="disk"):
        await notes.get()
    notes.error = None
    assert await notes.get() == b"first"
    assert notes.builds == 2


@pytest.mark.asyncio
async def test_only_a_200_is_kept(notes):
    notes.status = 503
    await notes.get()
    notes.status = 200
    await notes.get()
    await notes.get()
    assert notes.builds == 2


@pytest.mark.asyncio
async def test_a_build_that_cannot_be_proven_is_used_once(notes):
    async def unsure(facts):
        facts.unprovable()
        return await notes.build(facts)

    for _ in range(2):
        await notes.view.get(None, "all", unsure)
    assert notes.builds == 2


@pytest.mark.asyncio
async def test_a_request_never_joins_a_check_that_already_runs(notes):
    """That check may have read the file before this request's caller wrote it."""
    await notes.get()
    notes.asked.clear()
    notes.checks.clear()
    early = asyncio.ensure_future(notes.get())
    await async_wait_until(notes.asked.is_set)
    notes.write("secnd")
    late = asyncio.ensure_future(notes.get())
    await asyncio.sleep(0)
    notes.checks.set()
    await finished(early, "the request before the write")
    assert await finished(late, "the request after the write") == b"secnd"


@pytest.mark.asyncio
async def test_no_kept_answer_goes_out_before_its_check_has_ended(notes):
    """However busy the gateway is: a page that reads once would never hear a correction."""
    await notes.get()
    notes.asked.clear()
    notes.checks.clear()
    notes.write("secnd")
    waiting = asyncio.ensure_future(notes.get())
    await async_wait_until(notes.asked.is_set)
    assert not waiting.done()
    notes.checks.set()
    assert await finished(waiting, "the checked answer") == b"secnd"


@pytest.mark.asyncio
async def test_a_caller_that_leaves_does_not_stop_the_round(notes):
    await notes.get()
    notes.asked.clear()
    notes.checks.clear()
    notes.write("secnd")
    gone = asyncio.ensure_future(notes.get())
    await async_wait_until(notes.asked.is_set)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gone
    notes.checks.set()
    await async_wait_until(lambda: notes.builds == 2)
    assert await notes.get() == b"secnd"
    assert notes.builds == 2


@pytest.mark.asyncio
async def test_two_owners_and_two_keys_never_share(notes):
    one, two = object(), object()
    for owner, key in ((one, "a"), (two, "a"), (one, "b")):
        await notes.get(owner=owner, key=key)
    assert notes.builds == 3
    for owner, key in ((one, "a"), (two, "a"), (one, "b")):
        await notes.get(owner=owner, key=key)
    assert notes.builds == 3


@pytest.mark.asyncio
async def test_the_least_recently_used_answer_goes_first(tmp_path):
    notes = _Notes(tmp_path)
    await notes.get(key="a")
    await notes.get(key="b")
    notes.view._max_bytes = notes.view._weight(notes.view._kept)
    await notes.get(key="a")
    await notes.get(key="c")  # drops b
    assert notes.builds == 3
    await notes.get(key="a")
    await notes.get(key="c")
    assert notes.builds == 3
    await notes.get(key="b")
    assert notes.builds == 4


@pytest.mark.asyncio
async def test_an_answer_several_keys_share_is_held_and_weighed_once(tmp_path):
    """Many keys may lead to one answer."""
    notes = _Notes(tmp_path)
    shared = BoardAnswer(200, b"x" * 10_000)
    part = read_facts.ReadFacts()
    part.value(lambda: "x" * 10_000, "x" * 10_000)
    part.seal("x" * 10_000)

    async def build(facts):
        notes.builds += 1
        facts.include(part)
        facts.seal()
        return shared

    for key in ("a", "b", "c", "long" * 2_500) * 2:
        assert (await notes.view.get(None, key, build)).answer is shared
    assert notes.builds == 4
    kept = list(notes.view._kept.values())
    assert len(kept) == 4
    assert all(one.forms is kept[0].forms for one in kept)
    weight = notes.view._weight(notes.view._kept)
    assert 50_000 < weight < 60_000, "the answer in both forms, two things of the part, a key"


@pytest.mark.asyncio
async def test_what_an_answer_and_its_facts_hold_is_counted_off_the_event_loop(notes, monkeypatch):
    """A long list takes milliseconds to count, and every chat waits for the loop."""
    real, threads = read_facts.retained_bytes, []

    def counted(*kept: object) -> int:
        threads.append(threading.get_ident())
        return real(*kept)

    for module in (read_facts, prepared_view):
        monkeypatch.setattr(module, "retained_bytes", counted)
    await notes.get()
    assert len(threads) == 2, "the answer, then its facts"
    assert threading.get_ident() not in threads


@pytest.mark.asyncio
async def test_a_gzip_form_made_later_stays_within_the_limit(tmp_path):
    """It is made when its answer is first sent, after the answer was let in."""
    # Nothing in a JSON answer packs worse than random printable text.
    text = "".join(random.Random(7).choices(string.printable[:95], k=10 * GZIP_MIN_BYTES))
    assert len(gzip_bytes(text[:GZIP_MIN_BYTES].encode())) < GZIP_MIN_BYTES
    notes = _Notes(tmp_path, max_bytes=33 * GZIP_MIN_BYTES)
    notes.write(text)
    request = make_mocked_request("GET", "/", headers={"Accept-Encoding": "gzip"})
    for key in "ab":
        made = await notes.view.get(None, key, notes.build)
        await conditional_json_response(request, made.answer.body, made.forms)
        assert made.forms.packed
    kept = notes.view._kept.values()
    assert sum(len(one.answer.body) + len(one.forms.packed) for one in kept) < 33 * GZIP_MIN_BYTES


@pytest.mark.asyncio
async def test_a_view_keeps_a_bounded_number_of_keys(notes, monkeypatch):
    monkeypatch.setattr(prepared_view, "MAX_KEYS", 2)
    for key in "abc":
        await notes.get(key=key)
    assert len(notes.view._kept) == 2
