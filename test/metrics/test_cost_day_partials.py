"""The spend breakdown adds up per-day tables and answers what one pass over the rows did.

``cost_breakdown`` keeps a closed day's rows, reduced to the values it adds, in a derived cache
and adds those columns up instead of parsing the shard again. These tests hold it to the
function it replaced (``cost_breakdown_reference``, a frozen copy) over varied synthetic
stores, cold (every file built) and warm (every file read), and pin what the cache may and may
not do: a bad or stale file is rebuilt from its own shard only, the open day's shard is never
kept, and a warm open parses only the open day's shard.

The tables are added row by row in the order the raw pass added them, so the two answers are
equal to the last bit, key order included, for any amounts.
"""

from __future__ import annotations

import json
import random
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers import usage_cost
from kiro_crew.dashboard.handlers.telemetry_spend_day_cache import derived_dir
from kiro_crew.testing.clock import ManualClock

from . import cost_breakdown_reference as reference

NOW = datetime(2027, 1, 1, 16, 30, tzinfo=timezone.utc)
DAY = 86400.0

_SESSION_SLOTS = (
    [f"chat-{i}-1700000000" for i in range(12)]
    + [f"telegram_{i}" for i in range(4)]
    + ["cron:nightly", "cron:nightly:run-a", "_hb", "member-ops.memory-member-ops-1a2b"]
)
_OTHER_SLOTS = ["", "subagent:worker-1", "subagent:worker-2"]
_MODELS = [("kiro-auto", "acp"), ("claude-sonnet", "acp"), ("opus", "claude_code")]


def _amount(rng: random.Random, style: str) -> float:
    """``dyadic``: sums are exact; ``cents``: two decimals, so many sums land on a rounding tie
    and the order of the additions decides it; ``float``: any double."""
    if style == "cents":
        return rng.randint(1, 900) / 100
    return rng.randint(1, 640) / 64 if style == "dyadic" else rng.uniform(0.01, 9.0)


def _rows(seed: int, *, kind: str, style: str, days: int = 20) -> list[dict[str, Any]]:
    """Token rows for ``days`` days ending at NOW, in stamp order, with growing sessions."""
    rng = random.Random(seed)
    occupancy: dict[str, float] = {}
    rows: list[dict[str, Any]] = []
    start = NOW - timedelta(days=days)
    t = start
    while t < NOW:
        t += timedelta(
            seconds=rng.randint(20, 400) if rng.random() < 0.8 else rng.randint(400, 9000)
        )
        if t >= NOW:
            break
        slot = rng.choice(_SESSION_SLOTS + _OTHER_SLOTS * 2)
        model, provider = rng.choice(_MODELS)
        row: dict[str, Any] = {
            "_type": "tokens",
            "ts": t.isoformat() if rng.random() < 0.9 else t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slot": slot,
            "model": model,
            "provider": provider,
            "agent": rng.choice(["kirocrew", "kirocrew-mate-worker", ""]),
            "surface": rng.choice(["dashboard", "bg:chat_title", "bg:session_summary", "bg:x", ""]),
        }
        roll = rng.random()
        # `kind` decides which unit a turn billed: credits, dollars, both, or (rarely) neither.
        if kind == "credits" or (kind == "harness_switch" and t < NOW - timedelta(days=9)):
            row["credits"] = _amount(rng, style)
        elif kind == "cost":
            row["cost"] = _amount(rng, style) / 8
        elif kind == "harness_switch":
            row["cost"] = _amount(rng, style) / 8
        else:  # mixed
            if roll < 0.55:
                row["credits"] = _amount(rng, style)
            elif roll < 0.85:
                row["cost"] = _amount(rng, style) / 8
            else:
                row["credits"] = _amount(rng, style)
                row["cost"] = _amount(rng, style) / 8
        if rng.random() < 0.04:
            row[rng.choice(["credits", "cost"])] = rng.choice([0, None, "x", -2.5, float("nan")])
        if rng.random() < 0.3:
            row["app"] = rng.choice(["notes", "board"])
        if rng.random() < 0.4:
            row["transcript"] = f"tr-{slot}-{rng.randint(0, 3)}"
        # Occupancy climbs turn by turn and falls back after a compaction.
        window = rng.choice([1_000_000, 1_000_000, 200_000, 0])
        pct = occupancy.get(slot, rng.uniform(0, 30))
        pct = rng.uniform(1, 20) if rng.random() < 0.05 else min(pct + rng.uniform(0, 4), 99.0)
        occupancy[slot] = pct
        row["context_window"] = window
        row["context_used"] = int(pct / 100 * window) if rng.random() < 0.9 else 0
        rows.append(row)
    return rows


def _write_store(
    root: Path,
    rows: list[dict[str, Any]],
    *,
    skew: bool = False,
    shuffle: bool = False,
    junk: bool = True,
) -> list[Path]:
    """Write the rows into daily shards named by UTC day; return the shards, oldest first.

    ``skew`` files some rows under the neighbouring day, as a zone change does, so the stamps
    of two shards interleave; ``shuffle`` writes a shard's rows out of order.
    """
    rng = random.Random(7)
    by_name: dict[str, list[str]] = {}
    for row in rows:
        ts = datetime.fromisoformat(str(row["ts"]).replace("Z", "+00:00"))
        day = ts.date()
        if skew and rng.random() < 0.03:
            day += timedelta(days=rng.choice([-1, 1]))
        by_name.setdefault(day.isoformat(), []).append(json.dumps(row))
    tokens = root / "usage" / "tokens"
    tokens.mkdir(parents=True)
    shards = []
    for name in sorted(by_name):
        lines = by_name[name]
        if shuffle:
            rng.shuffle(lines)
        if junk:
            lines[1:1] = [
                "not json",
                json.dumps({"_type": "other", "ts": lines and "2027-01-01"}),
                "[1]",
            ]
        path = tokens / f"{name}.jsonl"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        shards.append(path)
    return shards


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """A clock frozen at NOW, a fixed usage zone, and a sub-agent part that is a pure function."""
    clock = ManualClock(NOW.timestamp())
    clock.install(monkeypatch, usage_cost)
    clock.install(monkeypatch, reference)
    monkeypatch.setattr(usage_mod, "usage_zone", lambda: timezone.utc)
    _fresh_cache(monkeypatch)

    def parts(slots):
        ranked = list(slots)
        return {
            s: (None if i % 3 == 0 else round(len(s) / 7, 3)) for i, s in enumerate(ranked)
        }, False

    from kiro_crew.dashboard.handlers import telemetry_subagent_credits

    monkeypatch.setattr(telemetry_subagent_credits, "subagent_credit_parts", parts)
    return tmp_path


def _use(monkeypatch, shards: list[Path]) -> None:
    monkeypatch.setattr(usage_mod, "_shards_in_window", lambda days, until=None: list(shards))
    monkeypatch.setattr(reference, "SHARDS", list(shards))


def _fresh_cache(monkeypatch) -> None:
    """The 30 s answer memo would serve one call's result to the next."""
    monkeypatch.setattr(usage_mod, "_COST_CACHE", None)
    monkeypatch.setattr(usage_mod, "_COST_CACHE_KEY", None)


def _same(got: Any, want: Any, where: str = "") -> None:
    """Equal, type for type and in key order."""
    assert json.dumps(got) == json.dumps(want), where
    assert got == want, where


_WINDOWS = [
    (7, None),
    (3.5, None),
    (1, None),
    (30, None),
    (7, (NOW - timedelta(days=2.3)).timestamp()),
    (2, (NOW - timedelta(days=5)).timestamp()),
]

_SCENARIOS = {
    "credits": dict(kind="credits", style="dyadic"),
    "mixed": dict(kind="mixed", style="dyadic"),
    "cost_only": dict(kind="cost", style="dyadic"),
    "harness_switch": dict(kind="harness_switch", style="dyadic"),
    "random_floats": dict(kind="mixed", style="float"),
    "cents_on_rounding_ties": dict(kind="mixed", style="cents"),
    "cents_credits_only": dict(kind="credits", style="cents"),
    "out_of_order_rows": dict(kind="mixed", style="dyadic", shuffle=True),
    "interleaved_day_files": dict(kind="mixed", style="dyadic", skew=True),
}


@pytest.mark.parametrize("scenario", list(_SCENARIOS))
def test_the_merged_partials_answer_what_one_pass_over_the_rows_did(scenario, env, monkeypatch):
    spec = dict(_SCENARIOS[scenario])
    rows = _rows(11, kind=spec["kind"], style=spec["style"])
    shards = _write_store(
        env, rows, skew=spec.get("skew", False), shuffle=spec.get("shuffle", False)
    )
    _use(monkeypatch, shards)
    for days, until in _WINDOWS:
        want = reference.reference_cost_breakdown(days, until)
        assert want["turns"] or days < 3, (scenario, days, until)  # the window is not empty
        for _pass in ("cold", "warm"):  # the first call builds the day files, the second reads them
            _fresh_cache(monkeypatch)
            got = usage_mod.cost_breakdown(days, until)
            _same(got, want, f"{scenario} days={days} until={until} {_pass}")
            if "usd" in want:
                assert "usd" in got
        for field in ("credits", "cost"):  # a caller that names the unit reads only that unit
            _fresh_cache(monkeypatch)
            _same(
                usage_mod.cost_breakdown(days, until, field),
                reference.reference_cost_breakdown(days, until, field),
                f"{scenario} days={days} spend_field={field}",
            )
    assert any(derived_dir(shards[0]).glob("*.json.z")), "no day file was kept"


@pytest.mark.parametrize("zone", ["Pacific/Auckland", "America/Los_Angeles", "Asia/Kolkata"])
def test_the_day_boundary_in_another_zone_changes_what_is_kept_not_the_answer(
    zone, env, monkeypatch
):
    """Which shards are closed follows the usage zone's today; the numbers never do."""
    from zoneinfo import ZoneInfo

    shards = _write_store(env, _rows(13, kind="mixed", style="dyadic"))
    _use(monkeypatch, shards)
    monkeypatch.setattr(usage_mod, "usage_zone", lambda: ZoneInfo(zone))
    for _pass in ("cold", "warm"):
        for days, until in _WINDOWS:
            _fresh_cache(monkeypatch)
            _same(
                usage_mod.cost_breakdown(days, until),
                reference.reference_cost_breakdown(days, until),
                f"{zone} {days} {until} {_pass}",
            )
    kept = {p.name.removesuffix(".json.z") for p in derived_dir(shards[0]).glob("*.json.z")}
    # At 16:30 UTC the open day's name is the UTC date everywhere but Auckland (05:30 of the
    # next day); Kolkata is at 22:00 and Los Angeles at 08:30 of the same day.
    assert ("2027-01-01" in kept) == (zone == "Pacific/Auckland")


class _Reads:
    """Counts the shards parsed, by name."""

    def __init__(self, monkeypatch) -> None:
        self.names: list[str] = []
        real = usage_cost._shard_rows

        def spy(path, failed=None):
            self.names.append(path.name)
            return real(path, failed)

        monkeypatch.setattr(usage_mod, "_shard_rows", spy)


def test_a_warm_open_parses_only_the_open_days_shard(env, monkeypatch):
    shards = _write_store(env, _rows(3, kind="mixed", style="dyadic"))
    _use(monkeypatch, shards)
    reads = _Reads(monkeypatch)
    _fresh_cache(monkeypatch)
    usage_mod.cost_breakdown(7)
    cold = list(reads.names)
    assert len(set(cold)) == len(shards)  # every shard was read once to build its file
    reads.names.clear()
    _fresh_cache(monkeypatch)
    usage_mod.cost_breakdown(7)
    # The shard named for the frozen clock's day is the open one. The shards the window's
    # edges run through are read from their day files too: a table is cut by stamp, not by shard.
    assert reads.names == ["2027-01-01.jsonl"]


def test_both_views_of_a_mixed_window_come_from_one_pass(env, monkeypatch):
    shards = _write_store(env, _rows(3, kind="mixed", style="dyadic"))
    _use(monkeypatch, shards)
    usage_mod.cost_breakdown(7)  # builds the files
    reads = _Reads(monkeypatch)
    _fresh_cache(monkeypatch)
    out = usage_mod.cost_breakdown(7)
    assert "usd" in out and out["usd"]["unit"] == "usd"
    assert reads.names == ["2027-01-01.jsonl"]


def test_the_open_days_shard_is_never_kept(env, monkeypatch):
    shards = _write_store(env, _rows(3, kind="credits", style="dyadic"))
    _use(monkeypatch, shards)
    usage_mod.cost_breakdown(7)
    kept = {p.name.removesuffix(".json.z") for p in derived_dir(shards[0]).glob("*.json.z")}
    assert "2027-01-01" not in kept
    assert "2026-12-31" in kept


@pytest.mark.parametrize(
    "damage", ["garbage", "truncated", "old_version", "other_build", "appended"]
)
def test_a_file_that_cannot_be_used_is_rebuilt_from_its_own_shard_only(damage, env, monkeypatch):
    shards = _write_store(env, _rows(3, kind="mixed", style="dyadic"))
    _use(monkeypatch, shards)
    _fresh_cache(monkeypatch)
    want = reference.reference_cost_breakdown(7)
    usage_mod.cost_breakdown(7)
    victim = next(p for p in shards if p.stem == "2026-12-28")
    file = derived_dir(victim) / "2026-12-28.json.z"
    doc = zlib.decompress(file.read_bytes()).decode("utf-8")
    if damage == "garbage":
        file.write_bytes(b"not a cache file")
    elif damage == "truncated":
        file.write_bytes(zlib.compress(doc.encode("utf-8"))[: len(doc) // 8])
    elif damage == "old_version":
        file.write_bytes(zlib.compress(json.dumps({**json.loads(doc), "v": 0}).encode("utf-8")))
    elif damage == "other_build":
        file.write_bytes(
            zlib.compress(json.dumps({**json.loads(doc), "build": "older"}).encode("utf-8"))
        )
    elif damage == "bad_table":  # parses and is current, but its columns disagree
        payload = json.loads(doc)
        payload["payload"]["ts"] = payload["payload"]["ts"][:-1]
        file.write_bytes(zlib.compress(json.dumps(payload).encode("utf-8")))
    else:  # a late append to a closed day: its row is in the window and must show
        with victim.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    _rows(1, kind="credits", style="dyadic", days=1)[0]
                    | {"ts": "2026-12-28T10:00:00+00:00"}
                )
                + "\n"
            )
        reference.SHARDS = list(shards)
        want = reference.reference_cost_breakdown(7)
    reads = _Reads(monkeypatch)
    _fresh_cache(monkeypatch)
    got = usage_mod.cost_breakdown(7)
    _same(got, want)
    assert sorted(reads.names) == ["2026-12-28.jsonl", "2027-01-01.jsonl"]
    # and the file is whole again: the next open parses only the open day
    reads.names.clear()
    _fresh_cache(monkeypatch)
    usage_mod.cost_breakdown(7)
    assert reads.names == ["2027-01-01.jsonl"]


def test_a_day_file_built_under_other_classifier_answers_is_rebuilt(env, monkeypatch):
    """A release can change how a key is classified; the file records what the classifiers said."""
    shards = _write_store(env, _rows(3, kind="credits", style="dyadic"))
    _use(monkeypatch, shards)
    usage_mod.cost_breakdown(7)
    monkeypatch.setattr(usage_mod, "_BACKGROUND_CHANNELS", frozenset())
    _fresh_cache(monkeypatch)
    got = usage_mod.cost_breakdown(7)
    _same(got, reference.reference_cost_breakdown(7))
    assert "bg" not in {row["name"] for row in got["by_category"]}


def test_a_table_that_claims_a_huge_row_count_is_rebuilt_not_allocated(env, monkeypatch):
    shards = _write_store(env, _rows(3, kind="credits", style="dyadic"))
    _use(monkeypatch, shards)
    want = usage_mod.cost_breakdown(7)
    file = derived_dir(shards[0]) / "2026-12-28.json.z"
    doc = json.loads(zlib.decompress(file.read_bytes()))
    doc["payload"]["n"] = 10**12
    file.write_bytes(zlib.compress(json.dumps(doc).encode("utf-8")))
    _fresh_cache(monkeypatch)
    _same(usage_mod.cost_breakdown(7), want)


def test_an_unwritable_cache_leaves_the_answer_as_before(env, monkeypatch):
    shards = _write_store(env, _rows(3, kind="credits", style="dyadic"))
    _use(monkeypatch, shards)
    from kiro_crew.dashboard.handlers import telemetry_spend_day_cache as cache

    def refuse(*_a, **_k):
        raise PermissionError("read-only")

    monkeypatch.setattr(cache, "atomic_write", refuse)
    _fresh_cache(monkeypatch)
    _same(usage_mod.cost_breakdown(7), reference.reference_cost_breakdown(7))
    assert not any(derived_dir(shards[0]).glob("*.json.z"))


@pytest.mark.asyncio
async def test_the_startup_route_answers_what_it_did_before(env, monkeypatch, tmp_path):
    """Through the real handler: the route's ``cost`` block is the reference's, both views."""
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import telemetry as h
    from kiro_crew.history import ConversationLog

    shards = _write_store(env, _rows(21, kind="mixed", style="dyadic"))
    _use(monkeypatch, shards)
    state = h._TelemetryState(
        enabled=True,
        directory=tmp_path,
        env_pinned=False,
        env_var=h.TELEMETRY_ENV_VAR,
        otlp_configured=False,
        retention_days=0,
    )
    monkeypatch.setattr(h, "_telemetry_cfg", lambda: state)
    monkeypatch.setattr(h, "_parse_startup_metrics", lambda _w, **_kw: {"other": []})
    monkeypatch.setattr(h, "_context_block", lambda _w: None)

    async def ask(query: str) -> dict[str, Any]:
        _fresh_cache(monkeypatch)
        app = web.Application()
        app["state"] = SimpleNamespace(
            conversation_log=ConversationLog(tmp_path), get_slot=lambda key: None
        )
        request = make_mocked_request("GET", f"/api/telemetry/startup{query}", app=app)
        body = json.loads((await h.api_telemetry_startup(request)).body)
        for key in ("window_start", "window_end"):
            body.pop(key)
        return body

    real = usage_mod.cost_breakdown
    which = {"fn": real}
    monkeypatch.setattr(h, "cost_breakdown", lambda *a, **k: which["fn"](*a, **k))
    until = (NOW - timedelta(days=2)).timestamp()
    since = (NOW - timedelta(days=9)).timestamp()
    for query in ("", "?days=3", "?days=30", f"?since={since}&until={until}"):
        which["fn"] = real
        got_cold = await ask(query)
        got_warm = await ask(query)
        which["fn"] = reference.reference_cost_breakdown
        want = await ask(query)
        assert got_cold["cost"], query
        _same(got_cold, want, query)
        _same(got_warm, want, query)
