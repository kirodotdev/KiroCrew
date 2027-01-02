"""The dashboard reads gzip metric shards, whole members only, beside plain ones.

The local exporter appends one gzip member per export cycle to
``metrics-<day>-<pid>.jsonl.gz``. A dashboard read can land while the writer is
mid-append, and a killed process leaves a short last member, so the reader
must keep every complete member ahead of a short or damaged one.
"""

import gzip
import io
import json
import random
import struct
import time
import types
import zlib

import pytest

from kiro_crew.dashboard.handlers.telemetry import _iter_export_cycles, _shards_in_window
from kiro_crew.metrics import gzip_records


def _member(n: int) -> bytes:
    return gzip.compress((json.dumps({"resource_metrics": [], "n": n}) + "\n").encode(), mtime=0)


def _cycles(path):
    return [(obj["n"], day, pid) for obj, day, pid in _iter_export_cycles([path])]


def _day() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _counted_zlib(monkeypatch) -> "tuple[list[int], list[int]]":
    """Count the bytes gzip_records feeds zlib and the bytes zlib inflates for it."""
    fed: "list[int]" = []
    made: "list[int]" = []

    class _Counted:
        def __init__(self, wbits):
            self._member = zlib.decompressobj(wbits)

        def decompress(self, data, max_length=0):
            fed.append(len(data))
            out = self._member.decompress(data, max_length)
            made.append(len(out))
            return out

        def __getattr__(self, name):
            return getattr(self._member, name)

    # Only gzip_records' own binding: every other zlib caller keeps the real module.
    monkeypatch.setattr(
        gzip_records, "zlib", types.SimpleNamespace(decompressobj=_Counted, error=zlib.error)
    )
    return fed, made


def test_a_short_last_member_keeps_every_complete_one(tmp_path):
    """A read during an append, or a torn tail, must not blank the shard."""
    day = _day()
    shard = tmp_path / f"metrics-{day}-77.jsonl.gz"
    torn = _member(3)
    shard.write_bytes(_member(0) + _member(1) + _member(2) + torn[: len(torn) // 2])
    assert _cycles(shard) == [(0, day, "77"), (1, day, "77"), (2, day, "77")]


@pytest.mark.parametrize(
    "planted",
    [
        # A header with a file name that never ends: zlib reads it without output.
        b"\x1f\x8b\x08\x08\x01\x01\x01\x01\x01\x01" + b"\x01" * (1 << 20),
        # The same header 100,000 times: one resume point every 10 bytes.
        b"\x1f\x8b\x08\x08\x01\x01\x01\x01\x01\x01" * 100_000,
        # Empty stored blocks without end: input, never output.
        b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff" + b"\x00\x00\x00\xff\xff" * 200_000,
    ],
    ids=["endless-name", "repeated-headers", "empty-blocks"],
)
def test_a_planted_tail_costs_bounded_work(tmp_path, monkeypatch, planted):
    """A crafted tail must not make one read decode the file once per header."""
    fed, _ = _counted_zlib(monkeypatch)
    good = _member(0) + _member(1)
    shard = tmp_path / f"metrics-{_day()}-82.jsonl.gz"
    shard.write_bytes(good + planted)
    assert [n for n, _, _ in _cycles(shard)] == [0, 1]
    # Two good members, then at most _GZIP_MAX_SKIPS + 1 attempts, each fed no
    # more than the lead plus one slice. An unbounded reader feeds gigabytes.
    per_attempt = gzip_records._GZIP_INPUT_LEAD + gzip_records._GZIP_FEED
    assert sum(fed) <= (2 + gzip_records._GZIP_MAX_SKIPS + 1) * per_attempt


def test_a_damaged_member_mid_file_costs_only_itself(tmp_path):
    """A short member followed by more appends (a failed write, then success)."""
    shard = tmp_path / f"metrics-{_day()}-78.jsonl.gz"
    broken = _member(9)
    shard.write_bytes(_member(0) + broken[: len(broken) - 5] + _member(1) + _member(2))
    assert [n for n, _, _ in _cycles(shard)] == [0, 1, 2]


def test_garbage_bytes_between_members_are_skipped(tmp_path):
    shard = tmp_path / f"metrics-{_day()}-79.jsonl.gz"
    shard.write_bytes(_member(0) + b"\x1f\x8b\x08not deflate at all" + _member(1))
    assert [n for n, _, _ in _cycles(shard)] == [0, 1]


def test_a_member_is_one_record_even_with_many_lines(tmp_path):
    """The writer puts one line in each member; a member of many is not split.

    Splitting would build a list holding every line of a 128 MiB member at once.
    """
    shard = tmp_path / f"metrics-{_day()}-87.jsonl.gz"
    many = gzip.compress(b"{}\n" * 10_000, mtime=0)
    shard.write_bytes(_member(0) + many + _member(2))
    with shard.open("rb") as fh:
        records = list(gzip_records.gzip_member_records(fh, shard))
    assert len(records) == 3
    assert json.loads(records[0])["n"] == 0 and json.loads(records[2])["n"] == 2
    assert records[1] == "{}\n" * 9_999 + "{}"  # one record, its last newline dropped


def test_a_record_exactly_at_the_cap_reads_as_in_a_plain_shard(tmp_path):
    """The cap is on the record, not on the record and its newline."""
    shard = tmp_path / f"metrics-{_day()}-88.jsonl.gz"
    record = b'{"pad": "' + b"y" * 989 + b'"}'
    assert len(record) == 1000
    shard.write_bytes(gzip.compress(record + b"\n", mtime=0) + _member(1))
    with shard.open("rb") as fh:
        records = list(gzip_records.gzip_member_records(fh, shard, cap=1000))
    assert records[0] == record.decode()
    assert json.loads(records[1])["n"] == 1


def test_skipped_members_spend_the_same_budget_as_kept_ones(tmp_path, monkeypatch):
    """Output a skip throws away still counts, so retries cannot each spend the budget again."""
    _, made = _counted_zlib(monkeypatch)
    shard = tmp_path / f"metrics-{_day()}-89.jsonl.gz"
    # A barely compressible good record earns the read a large budget it hardly uses.
    noise = json.dumps({"n": 0, "pad": random.Random(118).randbytes(48_000).hex()})
    bomb = gzip.compress(b'{"n": 9, "pad": "' + b"x" * (16 << 20) + b'"}\n', mtime=0)
    shard.write_bytes(gzip.compress(noise.encode() + b"\n", mtime=0) + bomb * 20)
    with shard.open("rb") as fh:
        records = list(gzip_records.gzip_member_records(fh, shard))
    assert [json.loads(r)["n"] for r in records] == [0]
    budget = shard.stat().st_size * gzip_records._GZIP_MAX_RATIO + gzip_records._GZIP_INPUT_LEAD
    assert sum(made) <= budget + gzip_records._GZIP_MAX_SKIPS + 1


def test_a_member_that_fails_its_crc_still_spends_what_it_inflated(tmp_path, monkeypatch):
    """zlib inflates a bad-CRC member's body, then raises with none of it returned."""
    asked_on_error: "list[int]" = []
    _, made = _counted_zlib(monkeypatch)
    counted = gzip_records.zlib.decompressobj

    def _noting_errors(wbits):
        member = counted(wbits)
        decompress = member.decompress

        def _decompress(data, max_length=0):
            try:
                return decompress(data, max_length)
            except zlib.error:
                asked_on_error.append(max_length)
                raise

        member.decompress = _decompress
        return member

    monkeypatch.setattr(gzip_records.zlib, "decompressobj", _noting_errors)
    shard = tmp_path / f"metrics-{_day()}-91.jsonl.gz"
    # A long file-name field earns the member budget with no output; the body is
    # small enough to inflate in one call, and its trailer's CRC is wrong.
    body = b'{"n": 9, "pad": "' + b"x" * (3 << 20) + b'"}\n'
    raw = zlib.compressobj(9, zlib.DEFLATED, -15)
    deflated = raw.compress(body) + raw.flush()
    trailer = struct.pack("<II", (zlib.crc32(body) ^ 1) & 0xFFFFFFFF, len(body))
    header = b"\x1f\x8b\x08\x08" + b"\x00" * 4 + b"\x00\xff" + b"n" * 60_000 + b"\x00"
    bomb = header + deflated + trailer
    shard.write_bytes(_member(0) + bomb * 20)
    with shard.open("rb") as fh:
        records = list(gzip_records.gzip_member_records(fh, shard))
    assert [json.loads(r)["n"] for r in records] == [0]
    budget = shard.stat().st_size * gzip_records._GZIP_MAX_RATIO + gzip_records._GZIP_INPUT_LEAD
    assert sum(made) + sum(asked_on_error) <= budget + 2 * (gzip_records._GZIP_MAX_SKIPS + 1)


def test_a_torn_member_mid_shard_leaves_the_budget_for_the_members_after_it(tmp_path):
    """A failed write followed by more appends costs that member, not the rest of the shard.

    zlib reads on past the tear into the next members before it raises, so those
    earn no new credit; the failed call's charge must leave them the budget.
    """
    shard = tmp_path / f"metrics-{_day()}-92.jsonl.gz"
    members = [_member(n) for n in range(300)]
    members[150] = members[150][: len(members[150]) // 2]  # torn, then the next append
    shard.write_bytes(b"".join(members))
    assert [n for n, _, _ in _cycles(shard)] == [n for n in range(300) if n != 150]


def test_a_torn_large_member_loses_only_itself_at_any_tear(tmp_path):
    """Tear a member of several KB at many offsets ahead of small members."""
    rng = random.Random(118)
    words = ["route", "phase", "ready", "spawn", "turn", "model", "ok", "error"]
    pad = [{rng.choice(words): rng.randrange(10_000)} for _ in range(1_500)]
    big = gzip.compress((json.dumps({"n": 1, "pad": pad}) + "\n").encode(), mtime=0)
    tail = b"".join(_member(n) for n in range(2, 14))
    lost = []
    for cut in range(200, len(big) - 20, 97):
        shard = tmp_path / f"metrics-{_day()}-{cut}.jsonl.gz"
        shard.write_bytes(_member(0) + big[:cut] + tail)
        got = [n for n, _, _ in _cycles(shard)]
        if got != [0, *range(2, 14)]:
            lost.append((cut, got))
    assert not lost


def test_short_members_are_not_each_fed_a_whole_slice(tmp_path, monkeypatch):
    """Each call's slice is copied, so a fixed 64 KiB one costs that per short member."""
    fed, _ = _counted_zlib(monkeypatch)
    shard = tmp_path / f"metrics-{_day()}-90.jsonl.gz"
    shard.write_bytes(b"".join(_member(n) for n in range(2_000)))
    assert len(_cycles(shard)) == 2_000
    assert sum(fed) <= 8 * shard.stat().st_size


@pytest.mark.parametrize(("chunk", "feed"), [(7, 5), (64, 3), (1 << 20, 1 << 16)])
def test_members_split_across_reads_are_whole(tmp_path, monkeypatch, chunk, feed):
    """Read and feed sizes far below one member must not change what is read."""
    monkeypatch.setattr(gzip_records, "_READ_CHUNK", chunk)
    monkeypatch.setattr(gzip_records, "_GZIP_FIRST_FEED", min(feed, 256))
    monkeypatch.setattr(gzip_records, "_GZIP_FEED", feed)
    shard = tmp_path / f"metrics-{_day()}-80.jsonl.gz"
    members = [_member(n) for n in range(40)]
    half = len(members[7]) // 2
    members[7] = members[7][:half] + b"\x1f\x8b\x08junk" + members[7][half:]  # damaged
    torn = _member(50)
    shard.write_bytes(b"".join(members) + torn[:-3])
    assert [n for n, _, _ in _cycles(shard)] == [n for n in range(40) if n != 7]


def test_a_planted_high_ratio_member_is_skipped_and_named_once(tmp_path, caplog):
    """A member inflating far past real cycles (8.5x median, 13.1x worst) costs only itself."""
    shard = tmp_path / f"metrics-{_day()}-83.jsonl.gz"
    bomb = gzip.compress(b'{"n": 1, "pad": "' + b"x" * (16 << 20) + b'"}\n', mtime=0)
    assert len(bomb) * gzip_records._GZIP_MAX_RATIO < 16 << 20  # far past the ratio
    shard.write_bytes(_member(0) + bomb + _member(2) + bomb + _member(3))
    with caplog.at_level("WARNING", logger="kiro_crew.metrics.gzip_records"):
        assert [n for n, _, _ in _cycles(shard)] == [0, 2, 3]
    (record,) = [r for r in caplog.records if r.name == "kiro_crew.metrics.gzip_records"]
    assert record.levelname == "WARNING"
    assert shard.name in record.getMessage()
    assert "2 over the inflate ratio" in record.getMessage()


def test_many_small_high_ratio_members_count_against_one_read(tmp_path):
    """The lead is granted once per read, so small members cannot add up past the ratio."""
    shard = tmp_path / f"metrics-{_day()}-85.jsonl.gz"
    small = gzip.compress(b"{}\n" * 23_000, mtime=0)  # about 69 KB from about 100 bytes
    assert len(small) * gzip_records._GZIP_MAX_RATIO < 23_000 * 3
    shard.write_bytes(_member(0) + _member(1) + small * 1_000)
    size = shard.stat().st_size
    with shard.open("rb") as fh:
        lines = list(gzip_records.gzip_member_records(fh, shard))
    assert [json.loads(line).get("n") for line in lines[:2]] == [0, 1]
    decoded = sum(len(line) + 1 for line in lines)
    assert decoded <= size * gzip_records._GZIP_MAX_RATIO + gzip_records._GZIP_INPUT_LEAD


def test_a_short_live_tail_is_not_a_warning(tmp_path, caplog):
    shard = tmp_path / f"metrics-{_day()}-84.jsonl.gz"
    shard.write_bytes(_member(0) + _member(1)[:-4])
    with caplog.at_level("WARNING", logger="kiro_crew.metrics.gzip_records"):
        assert [n for n, _, _ in _cycles(shard)] == [0]
    assert not [r for r in caplog.records if r.name == "kiro_crew.metrics.gzip_records"]


def test_the_skip_limit_stops_the_read_before_the_rest_of_the_file(tmp_path):
    """After the last allowed skip nothing more is read, not even a header search."""
    shard = tmp_path / f"metrics-{_day()}-86.jsonl.gz"
    bad = b"\x1f\x8b\x08\x00garbage!"
    tail = b"\x00" * (8 << 20)  # no header anywhere in it
    shard.write_bytes(_member(0) + bad * (gzip_records._GZIP_MAX_SKIPS + 1) + tail)

    class _Counted(io.BufferedReader):
        taken = 0

        def read(self, size=-1):
            data = super().read(size)
            _Counted.taken += len(data)
            return data

    with _Counted(io.FileIO(shard)) as fh:
        lines = list(gzip_records.gzip_member_records(fh, shard))
    assert [json.loads(line)["n"] for line in lines] == [0]
    assert _Counted.taken <= 2 * gzip_records._READ_CHUNK  # not the 8 MiB tail


def test_a_member_over_the_cap_is_skipped(tmp_path):
    shard = tmp_path / "metrics-2026-01-01-81.jsonl.gz"
    big = gzip.compress(b'{"n": 1, "pad": "' + b"x" * 5000 + b'"}\n', mtime=0)
    shard.write_bytes(_member(0) + big + _member(2))
    with shard.open("rb") as fh:
        records = gzip_records.gzip_member_records(fh, shard, cap=1000)
        got = [json.loads(line)["n"] for line in records]
    assert got == [0, 2]


def test_the_window_reads_gzip_shards_and_plain_ones_left_by_an_older_build(tmp_path):
    day = _day()
    (tmp_path / f"metrics-{day}-10.jsonl").write_text(
        json.dumps({"resource_metrics": [], "n": 1}) + "\n", encoding="utf-8"
    )
    (tmp_path / f"metrics-{day}-11.jsonl.gz").write_bytes(_member(2))
    (tmp_path / f"metrics-{day}-12-1798000000000000000.jsonl.gz").write_bytes(_member(3))
    # Lookalikes the glob ``metrics-*.jsonl*`` matches: only the suffix check drops them.
    (tmp_path / f"metrics-{day}-13.jsonl.bak").write_bytes(b"{}\n")
    (tmp_path / f"metrics-{day}-14.jsonl.gzip").write_bytes(_member(4))
    shards = sorted(_shards_in_window(tmp_path, 1.0), key=lambda p: p.name)
    assert [p.name.split("-")[4].split(".")[0] for p in shards] == ["10", "11", "12"]
    got = sorted((obj["n"], pid) for obj, _, pid in _iter_export_cycles(shards))
    assert got == [(1, "10"), (2, "11"), (3, "12")]
