"""The shadow trace: session tags, control samples, outcome receipts and the scorecard.

Every piece is additive. These tests pin that it writes ids, tags and counts only,
writes nothing while every stage flag is off or for an incognito session, keeps
within its caps, and that the report joins drops with later outcomes the way its
docstring says.
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import cli_commands_memory as cm
from kiro_crew import injection_receipts as ir
from kiro_crew import memory_kind_routing as mkr
from kiro_crew import memory_pref_kind_routing as mpk
from kiro_crew import memory_shadow_report as msr
from kiro_crew import memory_shadow_trace as trace
from kiro_crew.config.loader import update_config_locked
from kiro_crew.memory_stores import owned_store_path
from kiro_crew.vector_memory import VectorMemoryStore

SECRET = "the person's private rule text"
QUERY = "where does the signer deploy"
SESSION = "dashboard:chat-trace"
_T0 = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
_NO_RECEIPT = (
    "memory shadow trace: no receipt recorded; this config load could not read a "
    "config file or the memory section"
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def _config(home: Path, **flags: str) -> None:
    # Under the config lock, like every product writer: a config load on another
    # thread (the telemetry consent recheck) may be migrating this file, and a plain
    # write landing inside its read-modify-write is overwritten. Taken on a worker
    # thread, because on an event loop's thread the lock refuses instead of waiting.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(
            update_config_locked,
            home / "config.json",
            mutate=lambda _doc: {"memory": flags},
            stamp_meta=False,
        ).result()


def _shards(home: Path) -> list[dict]:
    folder = home / "usage" / "injections"
    return [
        json.loads(raw)
        for path in sorted(folder.glob("*.jsonl"))
        for raw in path.read_text(encoding="utf-8").splitlines()
    ]


# ── The shared pieces ──────────────────────────────────────────────────────


def test_a_session_tag_is_a_short_hash_and_never_the_key() -> None:
    tag = trace.session_tag(SESSION)
    assert len(tag) == trace.TAG_CHARS and int(tag, 16) >= 0
    assert tag == trace.session_tag(SESSION) != trace.session_tag(SESSION + "x")
    assert trace.session_tag("") == "" and trace.session_tag(None) == ""
    assert trace.stamp("", _T0) == {"at": _T0.isoformat()}
    assert trace.stamp(SESSION, _T0) == {"at": _T0.isoformat(), "sk": tag}


def test_the_control_sample_is_a_stable_capped_subset_of_kept_keys() -> None:
    kept = [f"lesson.{i:04d}" for i in range(2_000)]
    picked = trace.control_keys(SESSION, kept)
    assert len(picked) == trace.CONTROL_PER_ENTRY
    assert set(picked) <= set(kept)
    assert picked == trace.control_keys(SESSION, kept), "a re-render picks the same rows"
    share = sum(trace.in_control(trace.session_tag(SESSION), k) for k in kept) / len(kept)
    assert 0.05 < share < 0.15


def test_observing_is_false_only_when_every_stage_is_off() -> None:
    assert trace.observing(SimpleNamespace()) is False, "every listed stage defaults to off"
    off = SimpleNamespace(**{stage.name: "off" for stage in msr.STAGES})
    assert trace.observing(off) is False
    # Default-on stages without a shadow mode are not observed.
    on = {
        name: "enforce"
        for name in (
            "kind_routing",
            "lesson_fold",
            "rule_authority_order",
            "relevance_rule",
            "lesson_origin_gate",
        )
    }
    assert trace.observing(SimpleNamespace(**vars(off), **on)) is False
    # Per-message lessons under enforce (a stored true) asked for no outcome lines.
    enforced = {**vars(off), "inject_lessons_per_turn": "enforce"}
    assert trace.observing(SimpleNamespace(**enforced)) is False
    for stage in msr.STAGES:
        mode = "propose" if stage.name == "dream" else "shadow"
        flags = {**vars(off), stage.name: mode}
        assert trace.observing(SimpleNamespace(**flags)) is True, stage.name


def test_a_fact_keeps_the_rank_it_had_beside_keyless_rows() -> None:
    facts = [{"id": "markdown:a"}, {"key": "pref.x"}, {"id": "markdown:b"}, {"key": "pref.y"}]
    payload = {"retrieval": {"facts": facts}}
    assert trace.recall_ranks(payload, ["lesson.a", "lesson.a"]) == (
        ["lesson.a", "pref.x", "pref.y"],
        1,
        [1, 3],
    )
    line = ir.build_outcome_line(
        ir.RECALL,
        session_key=SESSION,
        store="",
        ids=["lesson.a", "pref.x", "pref.y"],
        lessons=1,
        fact_ranks=[1, 3],
        now=_T0,
    )
    assert line is not None and line["recall"]["fact_ranks"] == [1, 3]
    assert msr._used_keys("recall", line["recall"]) == ["lesson.a", "pref.x"]
    without = {k: v for k, v in line["recall"].items() if k != "fact_ranks"}
    assert msr._used_keys("recall", without) == ["lesson.a", "pref.x", "pref.y"]


def test_recall_ranks_reads_keys_only_and_caps_them() -> None:
    facts = [{"key": f"project.k{i}", "snippet": SECRET} for i in range(30)]
    payload = {"retrieval": {"facts": facts + [{"id": "markdown:x"}], "episodes": []}}
    ids, lessons, ranks = trace.recall_ranks(payload)
    assert ids == [f"project.k{i}" for i in range(trace.OUTCOME_IDS_CAP)]
    assert (lessons, ranks) == (0, list(range(trace.OUTCOME_IDS_CAP)))
    assert trace.recall_ranks({}) == ([], 0, []) and trace.recall_ranks(None) == ([], 0, [])


def test_an_outcome_line_carries_a_tag_and_keys_and_no_text() -> None:
    line = ir.build_outcome_line(
        ir.RECALL, session_key=SESSION, store="mate", ids=["project.a", "project.a", 7], now=_T0
    )
    assert line == {
        "ts": "2026-11-01T12:00:00.000Z",
        "sk": trace.session_tag(SESSION),
        "phase": "recall",
        "memory_store": "mate",
        "recall": {"mode": "trace", "policy": 2, "ids": ["project.a"], "lessons": 0},
    }
    assert ir.build_outcome_line(ir.LEARN_ADD, session_key=SESSION, store="", ids=[]) is None
    with pytest.raises(ValueError):
        ir.build_outcome_line("lessons", session_key=SESSION, store="", ids=["x"])


def test_outcome_lines_have_their_own_daily_budget(home: Path, monkeypatch) -> None:
    monkeypatch.setattr(mkr, "SAMPLES_PER_DAY", 2)
    for _ in range(3):
        ir.write_line(
            ir.build_outcome_line(
                ir.RECALL, session_key=SESSION, store="", ids=["project.a"], now=_T0
            )
        )
    ir.write_line(
        ir.build_outcome_line(
            ir.LEARN_ADD, session_key=SESSION, store="", ids=["lesson.a"], now=_T0
        )
    )
    phases = [line["phase"] for line in _shards(home)]
    assert phases == ["recall", "recall", "learn_add"], "a capped outcome line is not written"
    log = json.loads((home / "usage" / "injections" / "stage-log.json").read_text())
    assert log["counts"]["2026-11-01"]["recall"]["trace"] == {"lines": 3, "ids": 3}


@pytest.mark.parametrize(
    ("held", "warning"),
    [
        ("stage-log", "injection receipt: could not read or rewrite the stage log; dropped recall"),
        ("shard", "injection receipt: could not append the recall line"),
    ],
    ids=["stage-log", "shard"],
)
def test_a_lost_outcome_line_is_one_warning_naming_what_failed_and_its_kind(
    home: Path, monkeypatch, caplog, held: str, warning: str
) -> None:
    folder = home / "usage" / "injections"
    if held == "stage-log":

        def refuse(*_args, **_kwargs):
            raise PermissionError("held by a reader")

        monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", refuse)
    else:
        (folder / f"{_T0.astimezone().strftime('%Y-%m-%d')}.jsonl").mkdir(parents=True)
    line = ir.build_outcome_line(
        ir.RECALL, session_key=SESSION, store="", ids=["project.a"], now=_T0
    )
    with caplog.at_level(logging.WARNING, logger=ir.__name__):
        ir.write_line(line)
    assert [r.getMessage() for r in caplog.records if r.name == ir.__name__] == [warning]
    assert not [p for p in folder.glob("*.jsonl") if p.is_file()], "the line is not written"


@pytest.mark.parametrize(
    ("flags", "unreadable", "observed"),
    [
        ({"pref_kind_routing": "shadow"}, "memory section", False),
        ({"pref_kind_routing": "shadow"}, "config.json", False),
        ({}, "config.local.json", False),
        ({"pref_kind_routing": "shadow"}, "config.local.json", True),
    ],
    ids=["memory-section", "config-json", "overlay", "overlay-over-a-stage-on"],
)
def test_a_load_that_could_not_read_the_flags_says_it_recorded_no_receipt(
    home: Path, caplog, flags: dict, unreadable: str, observed: bool
) -> None:
    _config(home, **flags)
    assert trace.observing() is bool(flags)
    if unreadable == "memory section":
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(
                update_config_locked,
                home / "config.json",
                mutate=lambda _doc: {"memory": "mid-replace"},
                stamp_meta=False,
            ).result()
    else:
        (home / unreadable).write_text('{"memory": ', encoding="utf-8")
    with caplog.at_level(logging.INFO, logger=trace.__name__):
        assert trace.observing() is observed, "the answer is the flags the load could read"
    said = [r.getMessage() for r in caplog.records if r.name == trace.__name__]
    assert said == ([] if observed else [_NO_RECEIPT])
    for name in ("config.json", "config.local.json"):
        (home / name).unlink(missing_ok=True)
    _config(home)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=trace.__name__):
        assert trace.observing() is False
    assert not [r for r in caplog.records if r.name == trace.__name__], "a good load is quiet"


def test_a_stage_field_names_a_control_sample_of_the_rows_it_keeps() -> None:
    lessons = [f"lesson.{i:03d}" for i in range(200)]
    receipts = {
        ir.LESSONS: {"ids": lessons, "omitted": 0},
        ir.RULE_AUTHORITY_ORDER: ir._stage_entry("shadow", 1, [], lessons[:100]),
    }
    line = ir.build_line(
        receipts,
        session_key=SESSION,
        turn_index=1,
        user_msg_id="",
        model="",
        agent="",
        phase="session_start",
        store="",
        now=_T0,
    )
    assert line is not None
    control = line[ir.RULE_AUTHORITY_ORDER]["control"]
    assert control and set(control) <= set(lessons[100:]), "only rows the stage keeps"
    assert control == trace.control_keys(SESSION, lessons[100:])


def test_recalled_lessons_cross_the_recall_child_boundary_but_never_a_line() -> None:
    with ir.collect() as child:
        ir.note_recalled_lessons([({"key": "lesson.a"}, "text"), ({"key": "lesson.b"}, "t")])
    frame = json.loads(json.dumps(child))
    with ir.collect() as parent:
        ir.replay(frame)
    assert parent[ir.RECALLED_LESSONS] == {"ids": ["lesson.a", "lesson.b"]}
    assert ir.RECALLED_LESSONS not in ir.KINDS
    line = ir.build_line(
        parent,
        session_key=SESSION,
        turn_index=1,
        user_msg_id="",
        model="",
        agent="",
        phase="session_start",
        store="",
        now=_T0,
    )
    assert line is None, "a recall's lesson names alone write no receipt line"


def test_a_line_without_a_stage_names_no_control() -> None:
    receipts = {ir.LESSONS: {"ids": [f"lesson.{i}" for i in range(100)], "omitted": 0}}
    line = ir.build_line(
        receipts,
        session_key=SESSION,
        turn_index=1,
        user_msg_id="",
        model="",
        agent="",
        phase="session_start",
        store="",
        now=_T0,
    )
    assert line is not None and "control" not in json.dumps(line)


# ── Write stages: tag, time and control rows ───────────────────────────────


@pytest.fixture
def store(tmp_path: Path, opened):
    vs = opened(VectorMemoryStore(db_path=tmp_path / "mem.db"))
    vs.init()
    return vs


def _meta(vs: VectorMemoryStore) -> dict:
    rows = vs.db.execute("SELECT key, value FROM memory_meta").fetchall()
    return {
        str(k): mkr._decode(v) if str(v)[:1] in "[{" else v
        for k, v in rows
        if str(k).startswith("memory_pref_kind_log:")
    }


def _routing(mode: str, *, drop: bool, prefix: str = "pref.check") -> mpk.PrefRouting:
    """Forty ``pref.*`` items the label call named ``state`` (*drop*) or ``fact``."""
    label = "state" if drop else "fact"
    return mpk.PrefRouting({}, mode, tuple(("pref", f"{prefix}_{i}", label) for i in range(40)))


@pytest.mark.parametrize("mode", ["shadow", "enforce", "off"])
def test_write_stage_ids_carry_tag_and_time_and_shadow_keeps_every_kept_key(store, mode) -> None:
    holding = _routing(mode, drop=True)
    keeping = _routing(mode, drop=False)
    session = SESSION
    mpk.record_pref_kind_routing(store, holding, now=_T0, session_key=session)
    assert not any(":control:" in k for k in _meta(store)), "a pass that keeps nothing"
    mpk.record_pref_kind_routing(store, keeping, now=_T0, session_key=session)
    meta = _meta(store)
    ids = meta.get(mpk.IDS_PREFIX + "2026-11-01", [])
    control = meta.get("memory_pref_kind_log:control:2026-11-01", [])
    if mode != "shadow":
        assert ids == [] and control == []
        return
    tag = trace.session_tag(session)
    assert ids and all(i["sk"] == tag and i["at"] == _T0.isoformat() for i in ids)
    assert len(keeping.kept_keys) == 40, "the span with a person keeps its facts"
    assert [c["key"] for c in control] == list(keeping.kept_keys), "every kept key, not a sample"
    assert all(set(c) == {"key", "rules", "trace", "sk", "at"} for c in control)
    assert {c["trace"] for c in control} == {trace.TRACE_VERSION}
    mpk.record_pref_kind_routing(store, keeping, now=_T0, session_key=session)
    again = _meta(store)["memory_pref_kind_log:control:2026-11-01"]
    assert again == control, "a key already in today's row is not added again"
    assert session not in json.dumps(meta) and "check number" not in json.dumps(meta)


def test_control_rows_stop_with_the_shadow_window_and_keep_the_window_key(store) -> None:
    keeping = _routing("shadow", drop=False)
    session = SESSION
    late = _T0 + timedelta(seconds=mkr.SHADOW_SAMPLE_WINDOW_SECS + 1)
    with store._db_lock:
        mkr._upsert(store.db, mpk.SHADOW_STARTED_KEY, _T0.isoformat(), _T0.isoformat())
        mkr._upsert(store.db, mpk.RULES_VERSION_KEY, str(mpk.RULES_VERSION), _T0.isoformat())
        trace.open_window(store.db, "memory_pref_kind_log:", _T0.isoformat())
        store.db.commit()
    mpk.record_pref_kind_routing(store, keeping, now=late, session_key=session)
    meta = _meta(store)
    assert not any(":control:" in k for k in meta)
    assert meta[mpk.SHADOW_STARTED_KEY] == _T0.isoformat()


def test_a_new_trace_version_reopens_a_closed_window(store) -> None:
    """A window that closed under the older trace records again once: the report
    scores only entries written since this version's first outcome line."""
    keeping = _routing("shadow", drop=True)
    late = _T0 + timedelta(seconds=mkr.SHADOW_SAMPLE_WINDOW_SECS + 1)
    with store._db_lock:
        mkr._upsert(store.db, mpk.SHADOW_STARTED_KEY, _T0.isoformat(), _T0.isoformat())
        mkr._upsert(store.db, mpk.RULES_VERSION_KEY, str(mpk.RULES_VERSION), _T0.isoformat())
        store.db.commit()
    mpk.record_pref_kind_routing(store, keeping, now=late, session_key=SESSION)
    meta = _meta(store)
    assert meta[mpk.SHADOW_STARTED_KEY] == late.isoformat()
    assert meta["memory_pref_kind_log:trace_version"] == str(trace.TRACE_VERSION)
    assert meta["memory_pref_kind_log:trace_started_at"] == late.isoformat()
    assert meta[mpk.IDS_PREFIX + late.date().isoformat()], "the held-back keys record again"
    again = late + timedelta(seconds=mkr.SHADOW_SAMPLE_WINDOW_SECS + 1)
    mpk.record_pref_kind_routing(store, keeping, now=again, session_key=SESSION)
    assert mpk.IDS_PREFIX + again.date().isoformat() not in _meta(store), "only once"


def test_a_new_trace_version_reopens_a_receipt_stage_window(home: Path) -> None:
    folder = home / "usage" / "injections"
    folder.mkdir(parents=True)
    old = {"policy": ir.INJECT_LESSONS_PER_TURN_POLICY, "started_at": "2026-01-01T00:00:00+00:00"}
    (folder / "stage-log.json").write_text(
        json.dumps({"counts": {}, "stages": {ir.INJECT_LESSONS_PER_TURN: old}})
    )

    def turn() -> dict:
        with ir.collect() as sink:
            ir.record_stage(
                ir.INJECT_LESSONS_PER_TURN,
                mode="shadow",
                policy=ir.INJECT_LESSONS_PER_TURN_POLICY,
                would_add=["lesson.a"],
                chars=10,
                lessons=[],
            )
        line = ir.build_line(
            sink,
            session_key=SESSION,
            turn_index=2,
            user_msg_id="",
            model="m",
            agent="a",
            phase="turn",
            store="",
            now=_T0,
        )
        assert line is not None
        return line

    ir.write_line(turn())
    (line,) = _shards(home)
    assert ir.INJECT_LESSONS_PER_TURN in line, "the closed window reopened for this version"
    stage = json.loads((folder / "stage-log.json").read_text())["stages"]
    assert stage[ir.INJECT_LESSONS_PER_TURN]["trace"] == trace.TRACE_VERSION
    assert stage[ir.INJECT_LESSONS_PER_TURN]["started_at"] == _T0.isoformat()


def test_control_rows_hold_their_daily_cap(store) -> None:
    for n in range(10):
        gate = _routing("shadow", drop=False, prefix=f"pref.pass{n}")
        mpk.record_pref_kind_routing(store, gate, now=_T0, session_key=f"{SESSION}{n}")
    control = _meta(store)["memory_pref_kind_log:control:2026-11-01"]
    assert len(control) == trace.CONTROL_PER_DAY


# ── Re-teach neighbours ─────────────────────────────────────────────────────


def test_reteach_neighbours_names_lessons_above_the_bar_closest_first(store) -> None:
    import struct

    for key, vector in (
        ("lesson.near", [1.0, 0.1]),
        ("lesson.far", [0.0, 1.0]),
        ("lesson.same", [1.0, 0.0]),
        ("project.fact", [1.0, 0.0]),
    ):
        store.set_semantic(key, {"rule": key}, 1.0, "user_explicit")
        store.db.execute(
            "UPDATE semantic_memory SET embedding = ? WHERE key = ?",
            (struct.pack("2f", *vector), key),
        )
        store.db.commit()
    assert trace.reteach_neighbours(store, [1.0, 0.0]) == ["lesson.same", "lesson.near"]
    assert trace.reteach_neighbours(store, None) == []


# ── The recall route ────────────────────────────────────────────────────────


def _recall_request():
    request = MagicMock()
    request.path = "/api/memory/recall"
    flags = {"internal_auth": True}
    request.get = lambda key, default=None: flags.get(key, default)
    request.query = {"q": QUERY}
    request.headers = {"X-Session-Key": SESSION}
    request.app["state"]._owner_ws_clients = set()
    return request


async def _recall(vs: VectorMemoryStore, memory_mode: str, monkeypatch) -> str:
    from kiro_crew.dashboard.handlers import memory_member as mm

    monkeypatch.setattr(mm, "_recognize_session", AsyncMock(return_value=None))
    monkeypatch.setattr(mm, "_blocks_reads_session", lambda *_a, **_kw: False)
    monkeypatch.setattr(mm, "resolve_lesson_memory_store", AsyncMock(return_value=("", None)))
    monkeypatch.setattr(mm, "vector_memory_for_store", AsyncMock(return_value=vs))
    monkeypatch.setattr(mm, "markdown_memory_for_store", AsyncMock(return_value=None))
    monkeypatch.setattr(mm, "requesting_slot_project", lambda *_a, **_kw: None)
    monkeypatch.setattr(mm, "resolve_session_memory_mode", AsyncMock(return_value=memory_mode))
    monkeypatch.setattr(ir, "schedule_write", lambda line: line and ir.write_line(line))
    response = await mm.api_memory_recall(_recall_request())
    assert response.status == 200, response.text
    return response.text


@pytest.mark.asyncio
async def test_a_recall_answers_the_same_bytes_and_shadow_adds_only_its_receipt(
    home: Path, store, monkeypatch
) -> None:
    store.embed_fn = None
    store.set_semantic(
        "project.signer_region", "the signer deploys to us-west-2", 1.0, "user_explicit"
    )
    _config(home)
    off = await _recall(store, "persistent", monkeypatch)
    assert not (home / "usage" / "injections").exists(), "off writes nothing"
    assert "project.signer_region" in off
    _config(home, pref_kind_routing="shadow")
    shadow = await _recall(store, "persistent", monkeypatch)
    assert shadow == off
    (line,) = _shards(home)
    assert line["phase"] == "recall"
    assert line["recall"]["ids"] == ["project.signer_region"]
    assert line["recall"]["lessons"] == 0 and line["recall"]["policy"] == trace.TRACE_VERSION
    assert line["recall"]["fact_ranks"] == [0]
    assert line["sk"] == trace.session_tag(SESSION)
    text = json.dumps(line)
    assert SESSION not in text and "signer deploys" not in text and QUERY not in text


@pytest.mark.asyncio
async def test_a_recall_names_the_lessons_it_rendered(home: Path, store, monkeypatch) -> None:
    store.embed_fn = None
    store.write_lesson("Always deploy the signer to us-west-2", "knowledge", None, "user_explicit")
    (lesson,) = [r["key"] for r in store.get_lessons()] or [None]
    _config(home)
    off = await _recall(store, "persistent", monkeypatch)
    _config(home, pref_kind_routing="shadow")
    assert await _recall(store, "persistent", monkeypatch) == off
    (line,) = _shards(home)
    assert lesson and line["recall"]["ids"] == [lesson]
    assert line["recall"]["lessons"] == 1, "the report ranks the lesson block apart"
    assert "us-west-2" not in json.dumps(line)


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_mode", ["incognito", "temporary"])
async def test_a_private_session_recall_writes_nothing(
    home: Path, store, monkeypatch, memory_mode
) -> None:
    store.embed_fn = None
    store.set_semantic(
        "project.signer_region", "the signer deploys to us-west-2", 1.0, "user_explicit"
    )
    _config(home, pref_kind_routing="shadow")
    await _recall(store, memory_mode, monkeypatch)
    assert not (home / "usage" / "injections").exists()


# ── The scorecard ───────────────────────────────────────────────────────────


def _at(day: int, hour: int = 10) -> str:
    return f"2026-10-{day:02d}T{hour:02d}:00:00.000Z"


def _start(day: int, session: str, **stages) -> dict:
    return {
        "ts": _at(day),
        "session_key": session,
        "phase": "session_start",
        "memory_store": "default",
        "lessons": [],
        **stages,
    }


def _outcome(kind: str, day: int, session: str, ids: list[str], hour: int = 11) -> dict:
    return {
        "ts": _at(day, hour),
        "sk": trace.session_tag(session),
        "phase": kind,
        "memory_store": "default",
        kind: {"mode": "trace", "policy": trace.TRACE_VERSION, "ids": ids},
    }


#: The stage log's record of the current trace version's first outcome line,
#: before every scorecard fixture below.
_TRACED = {"policy": trace.TRACE_VERSION, "started_at": "2026-09-01T00:00:00+00:00"}


def _write_receipts(home: Path, lines: list[dict], stage_log: dict) -> None:
    stage_log = {**stage_log, "stages": {"recall": _TRACED, **stage_log.get("stages", {})}}
    folder = home / "usage" / "injections"
    folder.mkdir(parents=True, exist_ok=True)
    by_day: dict[str, list[str]] = {}
    for line in lines:
        by_day.setdefault(line["ts"][:10], []).append(json.dumps(line))
    for day, rows in by_day.items():
        (folder / f"{day}.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (folder / "stage-log.json").write_text(json.dumps(stage_log), encoding="utf-8")


def _write_meta(rows: dict[str, object]) -> None:
    path = owned_store_path("default")
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    for key, value in rows.items():
        text = value if isinstance(value, str) else json.dumps(value)
        conn.execute("INSERT INTO memory_meta VALUES (?, ?, ?)", (key, text, "x"))
    conn.commit()
    conn.close()


def _report(capsys, **kw) -> dict:
    ns = argparse.Namespace(
        mem_action="shadow", shadow_action="report", stage=None, since=None, store=None, json=True
    )
    for k, v in kw.items():
        setattr(ns, k, v)
    cm._memory_cmd(ns)
    return json.loads(capsys.readouterr().out)


def _card(data: dict, stage: str) -> dict:
    return next(c for c in data["stages"] if c["stage"] == stage)


#: The write stage that drops pref.* / user.* facts: its log prefix and one day's counters.
_PERSON_FACT_STAGES = {
    "pref_kind_routing": ("memory_pref_kind_log:", {"pref": {"facts": 20, "state": 15}}),
}


def _bar_met(
    home: Path,
    drop_misses: int,
    control_misses: int,
    *,
    control: int = 100,
    stage: str = "pref_kind_routing",
) -> None:
    """14 days, 200 session starts, 200 drops of *stage* and *control* control rows."""
    prefix, counts = _PERSON_FACT_STAGES[stage]
    lines = []
    meta: dict[str, object] = {}
    for d in range(1, 15):
        day = f"2026-10-{d:02d}"
        meta[f"{prefix}counts:{day}"] = {"shadow": counts}
        meta[f"{prefix}ids:{day}"] = []
        meta[f"{prefix}control:{day}"] = []
    for i in range(200):
        d = 1 + i % 14
        day = f"2026-10-{d:02d}"
        session = f"dashboard:s{i}"
        lines.append(_start(d, session))
        at = _at(d).replace("Z", "+00:00")
        drop, kept = f"lesson.d{i}", f"lesson.c{i}"
        meta[f"{prefix}ids:{day}"].append(  # type: ignore[union-attr]
            {"key": drop, "path": "consolidation", "rules": 1, "at": at}
        )
        if i < control:
            meta[f"{prefix}control:{day}"].append(  # type: ignore[union-attr]
                {"key": kept, "rules": 1, "trace": trace.TRACE_VERSION, "at": at}
            )
        if i < drop_misses:
            lines.append(_outcome("recall", d, session, [drop]))
        if i < control_misses:
            lines.append(_outcome("recall", d, session, [kept]))
    # An outcome that names nothing scored, so the window has an observed trace.
    lines.append(_outcome("recall", 3, "dashboard:other", ["project.unrelated"]))
    _write_receipts(home, lines, {"counts": {}, "stages": {}})
    _write_meta(meta)


@pytest.mark.parametrize(
    "drop_misses, control_misses, verdict",
    [
        (0, 0, msr.VERDICT_PASS),
        (2, 2, msr.VERDICT_PASS),  # 1/100 drops, 2/100 control
        (3, 5, msr.VERDICT_FAIL),  # 1.5% is over the 1/100 bar
        (2, 0, msr.VERDICT_FAIL),  # 1/100 drops but worse than the control
    ],
)
@pytest.mark.parametrize("stage", sorted(_PERSON_FACT_STAGES))
def test_the_verdict_needs_the_bar_and_a_miss_rate_within_both_limits(
    home: Path, capsys, drop_misses, control_misses, verdict, stage
) -> None:
    _config(home, **{stage: "shadow"})
    _bar_met(home, drop_misses, control_misses, stage=stage)
    card = _card(_report(capsys), stage)
    assert (card["days"], card["sessions"]) == (14, 200)
    assert card["miss"]["items"] == 200 and card["control"]["items"] == 100
    assert card["verdict"] == verdict, card


def test_the_bar_is_compared_without_rounding() -> None:
    """3 of 299 is 1.003%: over the bar, though it rounds to 1.00%."""
    card = {
        "mode": "shadow",
        "stage": "pref_kind_routing",
        "days": 14,
        "sessions": 200,
        "miss": {"items": 299, "missed": 3, "rate": 0.01},
        "control": {"items": 100, "missed": 5, "rate": 0.05},
    }
    assert msr._verdict(card, 1)[0] == msr.VERDICT_FAIL
    card["miss"] = {"items": 300, "missed": 3, "rate": 0.01}
    assert msr._verdict(card, 1)[0] == msr.VERDICT_PASS
    assert msr._verdict(card, 0) == (msr.VERDICT_WAIT, "no outcome trace in window")


def test_a_dropped_key_leaves_the_control(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_receipts(home, [_start(1, "dashboard:a")], {"counts": {}, "stages": {}})
    _write_meta(
        {
            "memory_pref_kind_log:counts:2026-10-01": {"shadow": {"pref": {"facts": 2}}},
            "memory_pref_kind_log:ids:2026-10-01": [
                {
                    "key": "pref.n",
                    "path": "consolidation",
                    "rules": 1,
                    "at": "2026-10-01T09:00:00+00:00",
                }
            ],
            "memory_pref_kind_log:control:2026-10-01": [
                {"key": "pref.n", "rules": 1, "trace": 2, "at": "2026-10-01T08:00:00+00:00"},
                {"key": "pref.k", "rules": 1, "trace": 2, "at": "2026-10-01T08:00:00+00:00"},
            ],
        }
    )
    card = _card(_report(capsys), "pref_kind_routing")
    assert (card["miss"]["items"], card["control"]["items"]) == (1, 1)


def test_outcome_lines_keep_flowing_after_their_first_window(home: Path) -> None:
    late = _T0 + timedelta(seconds=mkr.SHADOW_SAMPLE_WINDOW_SECS * 3)
    for now in (_T0, late):
        ir.write_line(
            ir.build_outcome_line(
                ir.RECALL, session_key=SESSION, store="", ids=["project.a"], now=now
            )
        )
    assert [line["phase"] for line in _shards(home)] == ["recall", "recall"]
    log = json.loads((home / "usage" / "injections" / "stage-log.json").read_text())
    assert list(log["stages"]["recall"]["samples"]) == [late.date().isoformat()]


def test_no_control_sample_waits(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _bar_met(home, 0, 0, control=0)
    card = _card(_report(capsys), "pref_kind_routing")
    assert (card["verdict"], card["verdict_reason"]) == (msr.VERDICT_WAIT, "no control sample")


def test_write_stage_trace_reads_new_and_old_entries_and_never_text(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow", lesson_tier_policy="shadow")
    tag = trace.session_tag("dashboard:a")
    _write_meta(
        {
            "memory_pref_kind_log:counts:2026-10-01": {"shadow": {"pref": {"facts": 3}}},
            "memory_pref_kind_log:ids:2026-10-01": [
                {
                    "key": "lesson.new",
                    "path": "consolidation",
                    "rules": 1,
                    "sk": tag,
                    "at": "2026-10-01T08:00:00+00:00",
                },
                # Written before entries carried a time: placed at the end of its day.
                {"key": "lesson.old", "path": "consolidation", "rules": 1},
            ],
            "memory_pref_kind_log:control:2026-10-01": [
                {
                    "key": "lesson.kept",
                    "rules": 1,
                    "trace": 2,
                    "sk": tag,
                    "at": "2026-10-01T08:00:00+00:00",
                },
                # A sampled entry of the older trace: never counted beside these.
                {"key": "lesson.sampled", "rules": 1, "sk": tag, "at": "2026-10-01T08:00:00+00:00"},
            ],
            "memory_tier_log:counts:2026-10-01": {"shadow": {"consolidation": {"lessons": 1}}},
            "memory_tier_log:ids:2026-10-01": [
                {"key": "lesson.t", "path": "consolidation", "rules": 1},
                {"key": "lesson.r", "path": "reteach", "rules": 1},
            ],
        }
    )
    lines = [
        _start(1, "dashboard:z"),
        # Later the same day in any session: names new, old (still earlier than the
        # end of day) and the kept control row.
        _outcome("recall", 1, "dashboard:z", ["lesson.new", "lesson.old"]),
        _outcome("recall", 1, "dashboard:z", ["lesson.kept", "lesson.sampled"]),
        _outcome("learn_add", 2, "dashboard:z", ["project.s"]),
    ]
    _write_receipts(home, lines, {"counts": {}, "stages": {}})
    data = _report(capsys)
    origin = _card(data, "pref_kind_routing")
    assert origin["miss"] == {"items": 2, "missed": 1, "rate": 0.5}
    assert origin["control"] == {"items": 1, "missed": 1, "rate": 1.0}
    tier = _card(data, "lesson_tier_policy")
    assert tier["miss"]["items"] == 1, "a re-teach entry is an outcome, not a drop"
    assert data["outcomes"] == {"recall": 2, "learn_add": 1}
    assert SECRET not in json.dumps(data)


def test_outcome_totals_count_only_the_reported_store(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    other = {**_outcome("recall", 1, "dashboard:a", ["lesson.x"]), "memory_store": "mate"}
    _write_receipts(home, [_start(1, "dashboard:a"), other], {"counts": {}, "stages": {}})
    assert _report(capsys)["outcomes"] == {"recall": 0, "learn_add": 0}


def test_read_trace_never_selects_a_value_field(home: Path) -> None:
    _write_meta(
        {
            "memory_pref_kind_log:ids:2026-10-01": [{"key": "project.s", "value": SECRET}],
            "memory_tier_log:ids:2026-10-01": "not json [",
        }
    )
    rows = msr.read_trace(owned_store_path("default"))
    assert rows == [("memory_pref_kind_log:ids:2026-10-01", "ids", {"key": "project.s"})]


def _ranked_recall(day: int, ids: list[str], lessons: int, *, policy: int = 2) -> dict:
    line = _outcome("recall", day, "dashboard:z", ids)
    line["recall"].update(policy=policy, lessons=lessons)
    return line


def test_a_recall_counts_only_the_top_of_each_block(home: Path, capsys) -> None:
    """Lessons and facts are ranked apart; a key below the first two of its block is
    a keyword tail the answer did not use, for the drops and the control alike."""
    _config(home, pref_kind_routing="shadow")
    at = "2026-10-01T08:00:00+00:00"
    _write_meta(
        {
            "memory_pref_kind_log:counts:2026-10-01": {"shadow": {"pref": {"facts": 8}}},
            "memory_pref_kind_log:ids:2026-10-01": [
                {"key": k, "path": "consolidation", "rules": 1, "at": at}
                for k in ("lesson.b", "lesson.c", "pref.f1", "pref.f2")
            ],
            "memory_pref_kind_log:control:2026-10-01": [
                {"key": k, "rules": 1, "trace": 2, "at": at}
                for k in ("lesson.a", "pref.f0", "pref.f3", "pref.unseen")
            ],
        }
    )
    lessons = ["lesson.a", "lesson.b", "lesson.c"]
    facts = ["pref.f0", "pref.f1", "pref.f2", "pref.f3"]
    _write_receipts(
        home,
        [_start(1, "dashboard:z"), _ranked_recall(1, lessons + facts, len(lessons))],
        {"counts": {}, "stages": {}},
    )
    card = _card(_report(capsys), "pref_kind_routing")
    # lesson.b is lesson rank 1 and pref.f1 fact rank 1; lesson.c and pref.f2 are rank 2.
    assert card["miss"] == {"items": 4, "missed": 2, "rate": 0.5}
    # lesson.a and pref.f0 rank 0; pref.f3 rank 3; pref.unseen was never recalled.
    assert card["control"] == {"items": 4, "missed": 2, "rate": 0.5}
    assert msr.USED_RANK == 2


def test_an_older_trace_is_never_scored_beside_this_one(home: Path, capsys) -> None:
    """A policy-1 outcome line and a sampled control entry are not counted, and the
    window opens on the current trace version's first line, not before."""
    _config(home, pref_kind_routing="shadow")
    meta: dict[str, object] = {}
    for d in (1, 2, 3):
        day = f"2026-10-{d:02d}"
        at = f"{day}T08:00:00+00:00"
        meta[f"memory_pref_kind_log:counts:{day}"] = {"shadow": {"pref": {"facts": 2}}}
        meta[f"memory_pref_kind_log:ids:{day}"] = [
            {"key": f"pref.d{d}", "path": "consolidation", "rules": 1, "at": at}
        ]
        meta[f"memory_pref_kind_log:control:{day}"] = [
            {"key": f"pref.k{d}", "rules": 1, "trace": 2, "at": at},
            {"key": f"pref.s{d}", "rules": 1, "at": at},
        ]
    _write_meta(meta)
    traced = {"policy": 2, "started_at": "2026-10-01T15:00:00+00:00"}
    lines = [
        _start(1, "dashboard:z"),
        _start(2, "dashboard:z"),
        # Before the trace start, and of the older trace: neither is scored.
        _ranked_recall(1, ["pref.d1", "pref.k1"], 0, policy=1),
        _ranked_recall(3, ["pref.d2", "pref.d3"], 0, policy=1),
        _ranked_recall(3, ["pref.d3", "pref.k3", "pref.s3"], 0),
    ]
    _write_receipts(home, lines, {"counts": {}, "stages": {"recall": traced}})
    data = _report(capsys)
    card = _card(data, "pref_kind_routing")
    assert data["trace_start"] == "2026-10-01T15:00:00+00:00"
    assert card["window_start"] == "2026-10-02T00:00:00+00:00", "rounds up to a whole day"
    assert card["days"] == 2 and card["sessions"] == 1
    assert card["miss"] == {"items": 2, "missed": 1, "rate": 0.5}, "pref.d3 only"
    assert card["control"] == {"items": 2, "missed": 1, "rate": 0.5}, "pref.k3; never pref.s3"
    assert data["outcomes"] == {"recall": 1, "learn_add": 0}


def test_a_stage_window_opens_at_its_own_trace_start_before_any_outcome(home: Path, capsys) -> None:
    """Samples a stage wrote under this version before the first outcome line still
    count: its collection window may have closed by the time a recall arrives."""
    _config(home, pref_kind_routing="shadow")
    meta: dict[str, object] = {
        "memory_pref_kind_log:trace_started_at": "2026-10-01T06:00:00+00:00",
    }
    for d in (1, 2):
        day = f"2026-10-{d:02d}"
        at = f"{day}T08:00:00+00:00"
        meta[f"memory_pref_kind_log:counts:{day}"] = {"shadow": {"pref": {"facts": 2}}}
        meta[f"memory_pref_kind_log:ids:{day}"] = [
            {"key": f"pref.d{d}", "path": "consolidation", "rules": 1, "at": at}
        ]
        meta[f"memory_pref_kind_log:control:{day}"] = [
            {"key": f"pref.k{d}", "rules": 1, "trace": 2, "at": at}
        ]
    _write_meta(meta)
    first = {"policy": 2, "started_at": "2026-10-20T09:00:00+00:00"}
    lines = [_start(2, "dashboard:z"), _ranked_recall(20, ["pref.d1", "pref.k2"], 0)]
    _write_receipts(home, lines, {"counts": {}, "stages": {"recall": first}})
    data = _report(capsys)
    card = _card(data, "pref_kind_routing")
    assert data["trace_start"] == "2026-10-20T09:00:00+00:00"
    assert card["window_start"] == "2026-10-02T00:00:00+00:00", "the stage's own start"
    assert card["miss"] == {"items": 1, "missed": 0, "rate": 0.0}, "pref.d2 only"
    assert card["control"] == {"items": 1, "missed": 1, "rate": 1.0}, "pref.k2"


def test_no_outcome_line_of_this_trace_version_scores_nothing(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _bar_met(home, 3, 0)
    folder = home / "usage" / "injections"
    for shard in folder.glob("*.jsonl"):
        shard.write_text(shard.read_text().replace('"policy": 2', '"policy": 1'))
    (folder / "stage-log.json").write_text(json.dumps({"counts": {}, "stages": {}}))
    data = _report(capsys)
    card = _card(data, "pref_kind_routing")
    assert data["trace_start"] is None
    assert card["miss"]["items"] == 0 and card["control"]["items"] == 0
    assert (card["verdict"], card["verdict_reason"]) == (
        msr.VERDICT_WAIT,
        "no outcome trace of this version",
    )


def _rows(vs: VectorMemoryStore) -> dict:
    """Every table's rows, except the preference kind routing's own log in ``memory_meta``."""
    tables = [
        name
        for (name,) in vs.db.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    out = {}
    for name in tables:
        rows = vs.db.execute(f"SELECT * FROM {name}").fetchall()  # nosec B608: own names
        if name == "memory_meta":
            rows = [r for r in rows if not str(r[0]).startswith("memory_pref_kind_log:")]
        out[name] = sorted(
            repr(tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)) for row in rows
        )
    return out


@pytest.mark.parametrize("mode", ["shadow", "off"])
def test_shadow_and_off_write_what_they_did_and_only_the_log_differs(store, mode) -> None:
    """The trace change is confined to the stage's own log rows: every other row of
    the store is untouched."""
    store.set_semantic("pref.kept", "keep the review short", 1.0, "user_explicit")
    before = _rows(store)
    mpk.record_pref_kind_routing(store, _routing(mode, drop=False), now=_T0, session_key=SESSION)
    assert _rows(store) == before
    log = [k for k in _meta(store) if ":control:" in k]
    assert log == ([] if mode == "off" else ["memory_pref_kind_log:control:2026-11-01"])


# ── The learn_add route ─────────────────────────────────────────────────────


async def _learn_add(monkeypatch, *, observing: bool) -> list:
    from body_stream_helpers import attach_body

    from kiro_crew import memory_shadow_trace
    from kiro_crew.dashboard.handlers import cron
    from kiro_crew.history import ConversationLog
    from kiro_crew.vector_memory import LessonWriteOutcome, LessonWriteResult

    state = MagicMock()
    state._background_tasks = set()
    state.conversation_log = ConversationLog()
    vs = MagicMock()
    vs.algorithm_version = "v2"
    vs.embed_lesson.return_value = [0.1] * 4
    vs.write_lesson.return_value = LessonWriteResult(LessonWriteOutcome.INSERTED)
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    attach_body(request, {"rule": SECRET, "category": "knowledge"})
    written: list = []
    monkeypatch.setattr(memory_shadow_trace, "observing", lambda *_a: observing)
    monkeypatch.setattr(
        memory_shadow_trace, "reteach_neighbours", lambda _vs, emb: ["lesson.old"] if emb else []
    )
    monkeypatch.setattr(ir, "schedule_write", written.append)
    monkeypatch.setattr(cron, "_get_memory", lambda *_a, **_k: MagicMock(vector_store=vs))
    monkeypatch.setattr(cron, "_is_restricted_session", lambda *_a, **_k: False)
    monkeypatch.setattr(cron, "_sel", MagicMock())
    resp = await cron.api_lessons_create(request)
    assert resp.status == 200
    return written


@pytest.mark.asyncio
async def test_a_learn_add_records_its_neighbours_only_while_a_stage_is_on(monkeypatch) -> None:
    assert await _learn_add(monkeypatch, observing=False) == []
    (line,) = await _learn_add(monkeypatch, observing=True)
    assert line["phase"] == "learn_add"
    assert line["learn_add"]["ids"] == ["lesson.old"]
    assert line["sk"] == trace.session_tag("dashboard:ui")
    assert SECRET not in json.dumps(line)
