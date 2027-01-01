"""The top of a segment read in one small block, with the fabric on.

Line 1 of a segment is asked for far more often than anything else in it, and it is a few
hundred bytes long: it must not cost a read of the segment's first mebibyte.
"""

from __future__ import annotations

import io
import json
import random

import pytest

from kiro_crew.crew_log import store_segment_reads as reads
from kiro_crew.crew_log.schema import MAX_ENTRY_BYTES
from kiro_crew.crew_log.segment_head_fabric import HEAD_BYTES

READERS = {
    "header": reads._read_header_line,
    "first seq": reads._read_first_entry_seq,
    "head": reads.read_head,
}

HEADER = json.dumps({"kind": "session", "id": "u", "slot": "chat-1"}).encode()


def _entry(seq: int, size: int = 0) -> bytes:
    """One entry line, *size* bytes long when that is more than it needs."""
    row = {"seq": seq, "time": 1, "type": "t", "src": "s", "data": {}}
    row["data"] = {"text": "x" * max(0, size - len(json.dumps(row)) - len('"text": ""'))}
    return json.dumps(row).encode()


@pytest.fixture
def read_bytes(monkeypatch):
    """The bytes the module took from the files it opened, as the system returned them."""
    taken: "list[int]" = []

    class Counted(io.FileIO):
        def readinto(self, into) -> int:
            got = super().readinto(into) or 0
            taken.append(got)
            return got

    def opened(path, mode):
        assert mode == "rb"
        return io.BufferedReader(Counted(path))

    monkeypatch.setattr(reads, "open", opened, raising=False)
    return taken


@pytest.mark.parametrize("name", READERS)
def test_the_top_of_a_long_segment_costs_one_small_read(
    runtime_fabric_on, tmp_path, read_bytes, name
):
    path = tmp_path / "log.jsonl"
    path.write_bytes(b"\n".join([HEADER, *(_entry(n + 1, 2_000) for n in range(2_000)), b""]))
    assert READERS[name](path)
    assert sum(read_bytes) == 4096


def test_a_long_first_entry_is_read_to_its_end_and_no_further(
    runtime_fabric_on, tmp_path, read_bytes
):
    path = tmp_path / "log.jsonl"
    path.write_bytes(b"\n".join([HEADER, _entry(7, 30_000), *([_entry(8, 2_000)] * 2_000), b""]))
    assert reads._read_first_entry_seq(path) == 7
    assert 30_000 < sum(read_bytes) <= 30_000 + len(HEADER) + 2 * HEAD_BYTES


def _shapes():
    """Segment tops a reader can meet: whole, cut, damaged, and split across two blocks."""
    whole = [HEADER, _entry(1), _entry(2)]
    yield from (b"", b"\n", b"\r\n", HEADER, HEADER + b"\n", HEADER + b"\n" + _entry(1))
    for end in (b"\n", b"\r\n", b"\r"):
        yield end.join([*whole, b""])
        yield end.join([b"", *whole, b""])
        yield end.join([HEADER, _entry(1)[:-9]])
        yield end.join([HEADER, b"{not json", _entry(2), b""])
        yield end.join([b"{not json", _entry(1), b""])
        yield end.join([b'\xff\xfe{"id": 1}', _entry(1), b""])
        for over in (-1, 0, 1, 2):
            # The first line, then the second, ends around the edge of a block.
            edge = HEADER[:-1] + b', "cwd": "' + b"d" * (HEAD_BYTES - len(HEADER) - 11 + over)
            yield end.join([edge + b'"}', _entry(1), b""])
            yield end.join([HEADER, _entry(1, HEAD_BYTES - len(HEADER) - 1 + over), _entry(2), b""])
            # A line at the format's own limit, and one past it.
            yield end.join([HEADER, _entry(1, MAX_ENTRY_BYTES + over), _entry(2), b""])
            yield end.join([_entry(1, MAX_ENTRY_BYTES + over), _entry(2), b""])
    chance = random.Random(20)
    lines = [
        HEADER,
        _entry(1),
        _entry(2, 5_000),
        _entry(3, MAX_ENTRY_BYTES + 9),
        b"",
        b"{",
        b"\xff",
    ]
    for _ in range(150):
        picked = [chance.choice(lines) for _ in range(chance.randint(1, 4))]
        text = b"".join(line + chance.choice([b"\n", b"\r\n", b"\r"]) for line in picked)
        yield text[: chance.randint(0, len(text))] if chance.random() < 0.5 else text


def test_every_top_of_a_segment_reads_the_same_with_the_switch_off(monkeypatch, tmp_path):
    def answers(switch: str) -> list:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
        return [read(path) for path in paths for read in READERS.values()]

    paths = []
    for at, content in enumerate(_shapes()):
        paths.append(tmp_path / f"log.{at}.jsonl")
        paths[-1].write_bytes(content)
    assert answers("1") == answers("0")


@pytest.mark.parametrize("name", ["header", "first seq"])
def test_a_segment_that_is_gone_has_no_top(runtime_fabric_on, tmp_path, name):
    assert READERS[name](tmp_path / "log.jsonl") is None


def test_a_head_that_cannot_be_opened_is_the_callers_to_judge(runtime_fabric_on, tmp_path):
    with pytest.raises(FileNotFoundError):
        reads.read_head(tmp_path / "log.jsonl")
