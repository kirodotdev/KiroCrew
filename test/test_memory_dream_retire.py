"""Dreaming's ``retire_unused`` proposals and the trace the shadow report replays.

``retire_unused`` lists an experience no receipt named over the idle span, never
a user-taught row or a safety rule, and like every Dreaming kind it changes no
memory row.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew import memory_dream as md
from kiro_crew import memory_dream_retire as mr
from kiro_crew.vector_memory import VectorMemoryStore

_T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
_OLD = (_T0 - timedelta(days=90)).isoformat()


@pytest.fixture
def store(tmp_path):
    opened = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=4)
    opened.init()
    yield opened
    opened.close()


def _put(store, key: str, value: object, *, source="consolidation", stamp=_OLD) -> None:
    with store._db_lock:
        store.db.execute(
            "INSERT INTO semantic_memory (key, value_json, confidence, source, created_at, "
            "updated_at, is_deleted) VALUES (?, ?, 0.5, ?, ?, ?, 0)",
            (key, json.dumps(value), source, stamp, stamp),
        )
        store.db.commit()


def _receipts(folder: Path, lines: list[dict], day: str = "2026-11-25") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    # The oldest shard is what says the receipts reach back far enough.
    (folder / "2026-10-01.jsonl").write_text("", encoding="utf-8")
    (folder / f"{day}.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    return folder


def _line(**fields) -> dict:
    return {"ts": "2026-11-25T10:00:00.000Z", "memory_store": "", **fields}


def _semantic(store) -> list[tuple]:
    with store._db_lock:
        return [tuple(r) for r in store.db.execute("SELECT * FROM semantic_memory ORDER BY key")]


def _run(store, folder: Path | None, observed_days: int | None = 60) -> md.Receipt:
    """A run at ``_T0`` over the receipts in *folder*, Dreaming on without a break
    for *observed_days* (no observation file when ``None``)."""
    usage = (lambda at: mr.read_usage(folder, "default", at)) if folder is not None else None
    home = folder.parent / "home" if folder is not None else None
    if home is not None:
        home.mkdir(exist_ok=True)
        (home / md.OBSERVING_FILE).unlink(missing_ok=True)
        if observed_days is not None:
            start = (_T0 - timedelta(days=observed_days)).isoformat()
            (home / md.OBSERVING_FILE).write_text(start, encoding="utf-8")
    return asyncio.run(
        md.run_store(
            store,
            store_name="default",
            trigger="manual",
            should_stop=lambda: False,
            merge=None,
            now=lambda: _T0,
            usage=usage,
            data_home=home,
        )
    )


def _retired(store) -> list[str]:
    with store._db_lock:
        listing = md.read_list(store.db)
    return sorted(p["keys"][0] for p in listing["proposals"] if p["kind"] == md.KIND_RETIRE)


def _seed(store) -> None:
    exp = {"applies": "on_topic", "category": "x", "negative": ""}
    _put(store, "lesson.idle", {**exp, "rule": "Prefer a grid of dots for drag handles."})
    _put(store, "lesson.legacy", "Split patch hunks on newlines only.")
    _put(store, "lesson.injected", {**exp, "rule": "Group crowded controls apart."})
    _put(store, "lesson.recalled", {**exp, "rule": "Measure the noise floor twice."})
    _put(store, "lesson.retaught", {**exp, "rule": "Keep parametrize ids stable."})
    _put(store, "lesson.safety", {**exp, "rule": "Never push before the guard says safe."})
    _put(store, "lesson.secret", {**exp, "rule": "Read the token from the vault."})
    _put(store, "lesson.taught", {**exp, "rule": "Use tables for results."}, source="user_explicit")
    _put(store, "lesson.quoted", {**exp, "rule": "Ship skills built in.", "user_quote": "ship it"})
    _put(store, "lesson.standing", {"category": "x", "negative": "", "rule": "Run tests -n 2."})
    young = (_T0 - timedelta(days=5)).isoformat()
    _put(store, "lesson.young", {**exp, "rule": "Draw the chart as SVG."}, stamp=young)


def _usage_lines() -> list[dict]:
    return [
        _line(phase="session_start", lessons=[], findings=["lesson.injected"], turn_lessons=[]),
        _line(phase="recall", sk="abc", recall={"mode": "trace", "ids": ["lesson.recalled"]}),
        _line(phase="learn_add", sk="abc", learn_add={"mode": "trace", "ids": ["lesson.retaught"]}),
        # Another store's use says nothing about this one.
        _line(phase="session_start", memory_store="member-x", findings=["lesson.idle"]),
    ]


def test_only_unused_unprotected_non_safety_experiences_are_proposed(store, tmp_path) -> None:
    _seed(store)
    receipt = _run(store, _receipts(tmp_path / "inj", _usage_lines()))
    assert _retired(store) == ["lesson.idle", "lesson.legacy"]
    assert receipt.held == {"used": 3, "safety_rule": 2, "young": 1}
    assert receipt.proposed[md.KIND_RETIRE] == 2


def test_a_retire_run_leaves_every_memory_row_byte_identical(store, tmp_path) -> None:
    _seed(store)
    before = _semantic(store)
    _run(store, _receipts(tmp_path / "inj", _usage_lines()))
    assert _retired(store)
    assert _semantic(store) == before


def test_receipts_that_do_not_reach_back_hold_everything(store, tmp_path) -> None:
    _seed(store)
    folder = tmp_path / "inj"
    folder.mkdir()
    (folder / "2026-11-25.jsonl").write_text("", encoding="utf-8")
    receipt = _run(store, folder)
    assert _retired(store) == []
    assert receipt.held == {"no_coverage": 8}


@pytest.mark.parametrize("observed_days", [10, None])
def test_dreaming_on_for_less_than_the_span_holds_everything(
    store, tmp_path, observed_days
) -> None:
    # Recall lines are written only while a stage is on: a shorter unbroken run, no trust.
    _seed(store)
    receipt = _run(store, _receipts(tmp_path / "inj", _usage_lines()), observed_days)
    assert _retired(store) == [] and receipt.held == {"no_coverage": 8}


def test_observed_since_reads_the_stamp_or_none(tmp_path) -> None:
    assert mr.observed_since(tmp_path) is None
    (tmp_path / md.OBSERVING_FILE).write_text("not a date", encoding="utf-8")
    assert mr.observed_since(tmp_path) is None
    (tmp_path / md.OBSERVING_FILE).write_text(_T0.isoformat() + "\n", encoding="utf-8")
    assert mr.observed_since(tmp_path) == _T0


def _unreceipted(folder: Path, stamps: dict[str, datetime]) -> None:
    (folder / "unreceipted").mkdir(exist_ok=True)
    for name, at in stamps.items():
        (folder / "unreceipted" / name).write_text(at.isoformat(), encoding="utf-8")


def test_an_unreceipted_stamp_inside_the_span_holds_everything(store, tmp_path) -> None:
    # A channel, cron, heartbeat or incognito turn served lessons no receipt names.
    _seed(store)
    folder = _receipts(tmp_path / "inj", _usage_lines())
    _unreceipted(folder, {"default": _T0 - timedelta(days=3)})
    receipt = _run(store, folder)
    assert _retired(store) == [] and receipt.held == {"no_coverage": 8}


def test_an_older_or_other_store_stamp_leaves_proposals_unchanged(store, tmp_path) -> None:
    _seed(store)
    folder = _receipts(tmp_path / "inj", _usage_lines())
    _unreceipted(
        folder,
        {"default": _T0 - timedelta(days=mr.RETIRE_IDLE_DAYS + 1), "crew-a": _T0},
    )
    receipt = _run(store, folder)
    assert _retired(store) == ["lesson.idle", "lesson.legacy"]
    assert receipt.held == {"used": 3, "safety_rule": 2, "young": 1}


def test_an_unreadable_stamp_file_holds_everything(tmp_path) -> None:
    folder = _receipts(tmp_path / "inj", _usage_lines())
    assert mr.read_usage(folder, "default", _T0).covered
    (folder / "unreceipted").mkdir()
    (folder / "unreceipted" / "default").write_text("not json", encoding="utf-8")
    assert not mr.read_usage(folder, "default", _T0).covered


def test_outcome_lines_the_caps_dropped_hold_everything(tmp_path) -> None:
    folder = _receipts(tmp_path / "inj", _usage_lines())
    assert mr.read_usage(folder, "default", _T0).covered
    log = {"counts": {"2026-11-25": {"recall": {"trace": {"lines": 1, "ids": 1}}}}}
    (folder / "stage-log.json").write_text(json.dumps(log), encoding="utf-8")
    assert mr.read_usage(folder, "default", _T0).covered
    log["counts"]["2026-11-25"]["recall"]["trace"]["lines"] = 2
    (folder / "stage-log.json").write_text(json.dumps(log), encoding="utf-8")
    assert not mr.read_usage(folder, "default", _T0).covered
    (folder / "stage-log.json").write_text("not json", encoding="utf-8")
    assert not mr.read_usage(folder, "default", _T0).covered


@pytest.mark.parametrize("phase", ["recall", "learn_add"])
@pytest.mark.parametrize(
    "extra_ids, memory_store, stamp, covered",
    [
        (-1, "", "2026-11-25T10:00:00.000Z", True),
        (0, "", "2026-11-25T10:00:00.000Z", False),
        (1, "default", "2026-11-25T10:00:00.000Z", False),
        (0, "member-x", "2026-11-25T10:00:00.000Z", True),
        (0, "", "2026-10-20T10:00:00.000Z", True),
    ],
)
def test_outcome_id_cap_holds_only_this_store_inside_the_span(
    store, tmp_path, phase, extra_ids, memory_store, stamp, covered
) -> None:
    from kiro_crew.memory_shadow_trace import OUTCOME_IDS_CAP

    _seed(store)
    ids = [f"lesson.other{i}" for i in range(OUTCOME_IDS_CAP + extra_ids)]
    line = _line(phase=phase, memory_store=memory_store, ts=stamp)
    line[phase] = {"mode": "trace", "ids": ids}
    folder = _receipts(tmp_path / "inj", _usage_lines() + [line])
    assert mr.read_usage(folder, "default", _T0).covered is covered
    before = _semantic(store)
    receipt = _run(store, folder)
    if covered:
        assert _retired(store) == ["lesson.idle", "lesson.legacy"]
    else:
        assert _retired(store) == []
        assert receipt.held == {"no_coverage": 8}
    assert _semantic(store) == before


def test_no_usage_reader_makes_no_retire_proposal(store) -> None:
    _seed(store)
    receipt = _run(store, None)
    assert md.KIND_RETIRE not in receipt.proposed and receipt.held == {}


def test_a_listed_retire_proposal_drops_once_the_row_is_used(store, tmp_path) -> None:
    _seed(store)
    folder = _receipts(tmp_path / "inj", _usage_lines())
    _run(store, folder)
    assert "lesson.idle" in _retired(store)
    used = _usage_lines() + [_line(phase="session_start", findings=["lesson.idle"])]
    receipt = _run(store, _receipts(folder, used))
    assert receipt.dropped == {md.DROP_RULES: 1}
    assert "lesson.idle" not in _retired(store)


@pytest.mark.parametrize("rule", ["Do not force-push.", "Don\u2019t delete the release branch."])
def test_the_gate_refuses_to_retire_a_safety_rule(store, rule) -> None:
    _put(store, "lesson.safety", {"applies": "on_topic", "rule": rule})
    with store._db_lock:
        live = md._live_rows(store.db, ["lesson.safety"])
    proposal = md.Proposal(md.KIND_RETIRE, ["lesson.safety"], ["lesson.safety"])
    assert md.gate(proposal, read={"lesson.safety"}, live=live, claimed=set()) == md.REFUSE_SAFETY


@pytest.mark.parametrize(
    "value, safety",
    [
        ("Never use git stash in a worktree.", True),
        ("run_amend_guard_push_sequentially", True),
        ({"rule": "Keep the owner gate in the handler."}, True),
        ({"rule": "Use a grid icon.", "negative": "Do not git push --force here."}, True),
        ({"rule": "Use a grid icon.", "negative": "A line of dots looks like a menu."}, False),
        ("Prefer a defect matrix when comparing papers.", False),
        # A typographic apostrophe spells the same word as the straight one.
        ("Don\u2019t delete the release branch.", True),
        ({"rule": "DON\u2019T reformat vendored code."}, True),
        ("Mustn\u2019t rename files the installer ships.", True),
        ("Don\u2018t delete the release branch.", True),
        ("Don\u02bct delete the release branch.", True),
        ("Use the team\u2019s grid icon.", False),
    ],
)
def test_safety_rules_are_recognised(value, safety) -> None:
    assert mr.is_safety_rule(value) is safety


def test_a_typographic_apostrophe_safety_rule_is_held_like_the_straight_one(
    store, tmp_path
) -> None:
    exp = {"applies": "on_topic", "category": "x", "negative": ""}
    _put(store, "lesson.curly", {**exp, "rule": "Don\u2019t delete the release branch."})
    _put(store, "lesson.straight", {**exp, "rule": "Don't delete the release branch."})
    _put(store, "lesson.idle", {**exp, "rule": "Prefer a grid of dots for drag handles."})
    receipt = _run(store, _receipts(tmp_path / "inj", []))
    assert _retired(store) == ["lesson.idle"]
    assert receipt.held == {mr.HOLD_SAFETY: 2}


def test_a_safety_rule_listed_by_an_older_check_drops_on_the_next_run(
    store, tmp_path, monkeypatch
) -> None:
    exp = {"applies": "on_topic", "category": "x", "negative": ""}
    _put(store, "lesson.curly", {**exp, "rule": "Don\u2019t delete the release branch."})
    folder = _receipts(tmp_path / "inj", [])
    with monkeypatch.context() as patched:
        # A build whose check did not read this spelling listed the rule.
        patched.setattr(mr, "is_safety_rule", lambda value: False)
        _run(store, folder)
    assert _retired(store) == ["lesson.curly"]
    receipt = _run(store, folder)
    assert receipt.dropped == {md.DROP_RULES: 1}
    assert _retired(store) == []


def test_read_usage_keeps_only_the_store_and_the_span(tmp_path) -> None:
    old = _line(phase="session_start", findings=["lesson.old"])
    old["ts"] = "2026-10-20T10:00:00.000Z"
    folder = _receipts(tmp_path / "inj", _usage_lines() + [old])
    usage = mr.read_usage(folder, "default", _T0)
    assert usage.covered
    assert usage.used == {"lesson.injected", "lesson.recalled", "lesson.retaught"}
    assert mr.read_usage(folder, "member-x", _T0).used == {"lesson.idle"}
    assert mr.read_usage(tmp_path / "missing", "default", _T0) == mr.Usage(False, frozenset())


def test_each_listed_change_is_traced_by_kind(store, tmp_path) -> None:
    _seed(store)
    _run(store, _receipts(tmp_path / "inj", _usage_lines()))
    with store._db_lock:
        raw = store.db.execute(
            "SELECT value FROM memory_meta WHERE key = ?", (md.IDS_PREFIX + _T0.date().isoformat(),)
        ).fetchone()
    traced = {(e["key"], e["path"]) for e in json.loads(raw[0])}
    assert {("lesson.idle", md.KIND_RETIRE), ("lesson.legacy", md.KIND_RETIRE)} <= traced
    assert all(set(e) == {"key", "path", "at"} for e in json.loads(raw[0]))


def test_retire_proposals_stop_at_the_run_cap_and_batch_kinds_still_list(
    store, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(mr, "RETIRE_PER_RUN", 2)
    _seed(store)
    exp = {"applies": "on_topic", "category": "x", "negative": ""}
    for n in range(4):
        _put(store, f"lesson.extra{n}", {**exp, "rule": f"Label chart axis {n} clearly."})
    receipt = _run(store, _receipts(tmp_path / "inj", _usage_lines()))
    assert receipt.proposed[md.KIND_RETIRE] == 2
    assert len(_retired(store)) == 2
    assert receipt.held[mr.HOLD_RUN_CAP] == 4
    with store._db_lock:
        listed = md.read_list(store.db)["proposals"]
    assert (md.KIND_TIER, ["lesson.standing"]) in [(p["kind"], p["keys"]) for p in listed]
    assert receipt.stopped == "done"
