"""Per-kind evaluation of Dreaming proposals: outcome replay and owner labels.

The shadow report gives each Dreaming kind its own card: the rows its proposals
would change are scored against later recalls and re-teaches, beside every kept
row of the same key family. ``kirocrew memory dream label`` stores the owner's
verdicts on a sample, and the card shows precision per kind.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew import cli_commands_memory as cm
from kiro_crew import memory_dream_eval as ev
from kiro_crew import memory_shadow_report as msr
from kiro_crew.memory_stores import owned_store_path
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

DAY = "2026-11-01"
SECRET = "merged sentence that must stay in the store"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps({"memory": {"dream": "propose"}}), encoding="utf-8"
    )
    return tmp_path


def _store(meta: dict[str, object], live: list[str]) -> Path:
    path = owned_store_path("default")
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE memory_meta (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute(
        "CREATE TABLE semantic_memory (key TEXT PRIMARY KEY, value_json TEXT, source TEXT, "
        "created_at TEXT, updated_at TEXT, is_deleted INTEGER DEFAULT 0)"
    )
    for key, value in meta.items():
        conn.execute("INSERT INTO memory_meta VALUES (?, ?, 'x')", (key, json.dumps(value)))
    for key in live:
        conn.execute(
            "INSERT INTO semantic_memory VALUES (?, ?, 'consolidation', 'x', 'x', 0)",
            (key, json.dumps({"rule": f"rule {key}"})),
        )
    conn.commit()
    conn.close()
    return path


#: The stage log's record of the current trace version's first outcome line.
_TRACED = {"recall": {"policy": 2, "started_at": "2026-09-01T00:00:00+00:00"}}


def _receipts(home: Path, lines: list[dict]) -> None:
    folder = home / "usage" / "injections"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{DAY}.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )
    (folder / "stage-log.json").write_text(json.dumps({"stages": _TRACED}), encoding="utf-8")


def _recall(at: str, *keys: str) -> dict:
    return {
        "ts": f"{DAY}T{at}.000Z",
        "sk": "abc",
        "phase": "recall",
        "memory_store": "",
        "recall": {"mode": "trace", "policy": 2, "ids": list(keys)},
    }


def _proposal(kind: str, keys: list[str], changes: list[str], **extra) -> dict:
    return {
        "run": "r1",
        "kind": kind,
        "keys": keys,
        "changes": changes,
        "seen": f"{DAY}T09:00:00+00:00",
        **extra,
    }


def _report(capsys, **kw) -> str:
    ns = argparse.Namespace(
        mem_action="shadow",
        shadow_action="report",
        stage="dream",
        since=None,
        store=None,
        json=True,
    )
    for k, v in kw.items():
        setattr(ns, k, v)
    cm._memory_cmd(ns)
    return capsys.readouterr().out


def _cards(out: str) -> dict[str, dict]:
    return {c["stage"]: c for c in json.loads(out)["stages"]}


def _label(capsys, **kw) -> str:
    ns = argparse.Namespace(
        mem_action="dream",
        dream_action="label",
        store=None,
        per_kind=10,
        kind=None,
        seed=0,
        list=False,
        mark=None,
        report=False,
        json=False,
    )
    for k, v in kw.items():
        setattr(ns, k, v)
    cm._memory_cmd(ns)
    return capsys.readouterr().out


KEPT = [f"lesson.k{i:02d}" for i in range(20)]


def _seed(home: Path) -> None:
    _store(
        {
            f"memory_dream:counts:{DAY}": {"runs": 1, "rows": 40, "proposed_retire_unused": 1},
            "memory_dream:proposals": [
                _proposal("retire_unused", ["lesson.gone_soon"], ["lesson.gone_soon"]),
                _proposal("near_duplicate", ["lesson.lead", "lesson.copy"], ["lesson.copy"]),
                _proposal(
                    "uncertain_merge", ["lesson.m1", "lesson.m2"], ["lesson.m2"], text=SECRET
                ),
                _proposal("topic_cluster", ["lesson.t1", "lesson.t2"], ["lesson.t1", "lesson.t2"]),
            ],
            f"memory_dream:ids:{DAY}": [
                {"key": "project.pr_1_status", "path": "work_state", "at": f"{DAY}T08:00:00+00:00"}
            ],
        },
        ["lesson.gone_soon", "lesson.lead", "lesson.copy", "lesson.m1", "lesson.m2"]
        + ["lesson.t1", "lesson.t2", "project.pr_1_status", "project.kept_fact"]
        + KEPT,
    )


def test_empty_dream_cards_only_include_implemented_kinds(home, capsys) -> None:
    from kiro_crew.memory_dream import KINDS

    _store({}, [])
    assert set(_cards(_report(capsys))) == {f"dream:{kind}" for kind in KINDS}


def test_a_kind_this_build_does_not_list_is_scored_by_name(home, capsys) -> None:
    _store(
        {"memory_dream:proposals": [_proposal("future_kind", ["lesson.f1"], ["lesson.f1"])]},
        ["lesson.f1"] + KEPT,
    )
    _receipts(home, [_recall("10:00:00", "lesson.f1")])
    card = _cards(_report(capsys))["dream:future_kind"]
    assert card["miss"] == {"items": 1, "missed": 1, "rate": 1.0}


def test_each_kind_replays_its_own_changes_against_every_kept_row(home, capsys) -> None:
    _seed(home)
    _receipts(
        home,
        [
            _recall("10:00:00", "lesson.gone_soon", "lesson.k03"),
            # Before the proposal was listed: not a miss.
            _recall("08:30:00", "lesson.copy"),
            _recall("11:00:00", "project.kept_fact"),
        ],
    )
    out = _report(capsys)
    assert SECRET not in out
    cards = _cards(out)
    retire = cards["dream:retire_unused"]
    assert retire["miss"] == {"items": 1, "missed": 1, "rate": 1.0}
    # Every kept lesson, none a proposal names: the 20 fillers.
    assert retire["control"] == {"items": 20, "missed": 1, "rate": 0.05}
    assert retire["changed"] == 1 and retire["detail"] == {"proposed_retire_unused": 1}
    assert cards["dream:near_duplicate"]["miss"] == {"items": 1, "missed": 0, "rate": 0.0}
    # The trace outlives the list: a rolled-off work_state proposal is still scored,
    # against the project family.
    state = cards["dream:work_state"]
    assert state["miss"]["items"] == 1
    assert state["control"] == {"items": 1, "missed": 1, "rate": 1.0}
    # The cluster kinds are scored by name like every other kind.
    assert cards["dream:topic_cluster"]["miss"]["items"] == 2
    assert cards["dream:skillify"]["data"] is False
    assert cards["dream:numbered_family"]["verdict_reason"] == "changes no row: labels only"


def test_a_row_listed_again_inside_the_window_is_scored_from_that_listing(home, capsys) -> None:
    _store(
        {
            f"memory_dream:counts:{DAY}": {"runs": 1, "held_no_coverage": 4},
            "memory_dream:ids:2026-10-01": [
                {"key": "lesson.back", "path": "retire_unused", "at": "2026-10-01T09:00:00+00:00"}
            ],
            "memory_dream:proposals": [
                _proposal("retire_unused", ["lesson.back"], ["lesson.back"])
            ],
        },
        ["lesson.back"] + KEPT,
    )
    _receipts(home, [_recall("10:00:00", "lesson.back")])
    retire = _cards(_report(capsys, since=DAY))["dream:retire_unused"]
    assert retire["miss"] == {"items": 1, "missed": 1, "rate": 1.0}


@pytest.mark.parametrize("mature_window", [False, True])
def test_a_kind_cannot_pass_using_history_before_its_first_listing(
    home, capsys, mature_window
) -> None:
    first = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)
    units = [f"lesson.retire{i}" for i in range(300)]
    controls = [f"lesson.keep{i}" for i in range(300)]
    days = [(first + timedelta(days=i)).date().isoformat() for i in range(-20, 14)]
    meta = {
        f"memory_dream:counts:{day}": {"runs": 1, "rows": 600}
        for day in (days if mature_window else days[:21])
    }
    meta[f"memory_dream:counts:{DAY}"]["proposed_retire_unused"] = 300
    meta["memory_dream:proposals"] = [_proposal("retire_unused", units, units)]
    _store(meta, units + controls)
    old_session = {"ts": "2026-10-20T12:00:00.000Z", "phase": "session_start"}
    lines = [dict(old_session, session_key=f"old{i}") for i in range(220)]
    lines.append(_recall("08:59:59", units[0]))
    # A different store cannot give this kind enough sessions.
    lines.extend(
        {"ts": first.isoformat(), "phase": "session_start", "memory_store": "member-x"}
        for _ in range(220)
    )
    if mature_window:
        lines.extend(
            {"ts": first.isoformat(), "phase": "session_start", "session_key": f"new{i}"}
            for i in range(200)
        )
    _receipts(home, lines)
    cards = _cards(_report(capsys))
    card = cards["dream:retire_unused"]
    assert card["window_start"] == first.isoformat()
    assert list(card["by_day"]) == (days[20:] if mature_window else [DAY])
    assert card["days"] == (14 if mature_window else 1)
    assert card["sessions"] == (200 if mature_window else 0)
    assert card["miss"] == {"items": 300, "missed": 0, "rate": 0.0}
    assert card["control"] == {"items": 300, "missed": 0, "rate": 0.0}
    assert card["verdict"] == msr.VERDICT_WAIT
    if mature_window:
        assert card["verdict_reason"] == "no outcome trace in window"
    else:
        assert card["verdict_reason"] == "1/14 days, 0/200 sessions"
    # A kind without units still uses the shared window.
    assert cards["dream:exact_copy"]["days"] == (34 if mature_window else 21)
    assert cards["dream:exact_copy"]["sessions"] == (420 if mature_window else 220)


@pytest.mark.parametrize("phase", ["recall", "learn_add"])
@pytest.mark.parametrize(
    "case, incomplete",
    [
        ("complete", False),
        ("dropped", True),
        ("split_modes", True),
        ("capped", True),
        ("other_store_capped", False),
        ("before_window_capped", False),
        ("old_drop", False),
    ],
)
def test_a_kind_waits_when_outcome_receipts_are_incomplete(
    home, capsys, phase, case, incomplete
) -> None:
    first = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)
    units = [f"lesson.retire{i}" for i in range(300)]
    controls = [f"lesson.keep{i}" for i in range(300)]
    meta = {
        f"memory_dream:counts:{(first + timedelta(days=i)).date().isoformat()}": {
            "runs": 1,
            "rows": 600,
        }
        for i in range(14)
    }
    meta["memory_dream:proposals"] = [_proposal("retire_unused", units, units)]
    _store(meta, units + controls)
    lines = [
        {"ts": first.isoformat(), "phase": "session_start", "session_key": f"s{i}"}
        for i in range(200)
    ]
    lines.append(_recall("10:00:00", "lesson.unrelated"))
    outcome = {
        # This local date is the next day; stage-log counters use the UTC day.
        "ts": "2026-11-02T00:00:00+14:00",
        "phase": phase,
        "memory_store": "default",
        phase: {"mode": "trace", "ids": ["lesson.unrelated"]},
    }
    if "capped" in case:
        outcome[phase]["ids"] = [f"lesson.unrelated{i}" for i in range(20)]
    if case == "other_store_capped":
        outcome["memory_store"] = "member-x"
    if case == "before_window_capped":
        outcome["ts"] = f"{DAY}T08:59:59Z"
    lines.append(outcome)
    _receipts(home, lines)
    recorded = 2 if phase == "recall" else 1
    counts = {DAY: {phase: {"trace": {"lines": recorded + (case == "dropped")}}}}
    if case == "split_modes":
        counts[DAY][phase]["other"] = {"lines": 1}
    if case == "old_drop":
        counts["2026-10-31"] = {phase: {"trace": {"lines": 99}}}
    (home / "usage" / "injections" / "stage-log.json").write_text(
        json.dumps({"counts": counts, "stages": _TRACED}), encoding="utf-8"
    )
    card = _cards(_report(capsys))["dream:retire_unused"]
    assert card["days"] == 14 and card["sessions"] == 200
    assert card["miss"] == {"items": 300, "missed": 0, "rate": 0.0}
    assert card["control"] == {"items": 300, "missed": 0, "rate": 0.0}
    assert card["verdict"] == (msr.VERDICT_WAIT if incomplete else msr.VERDICT_PASS)
    assert card["verdict_reason"] == ("outcome receipts incomplete" if incomplete else "")
    assert card["outcomes_incomplete"] is incomplete


def test_a_run_that_held_every_row_still_shows_its_holds(home, capsys) -> None:
    _store({f"memory_dream:counts:{DAY}": {"runs": 1, "held_no_coverage": 4}}, KEPT)
    _receipts(home, [])
    text = _report(capsys, json=False)
    assert "held dream:retire_unused: no_coverage=4" in text


def _card(miss_items: int, ctrl_items: int, missed: int = 0) -> dict:
    return {
        "mode": "propose",
        "stage": "dream:x",
        "label_only": False,
        "days": 20,
        "sessions": 300,
        "miss": {"items": miss_items, "missed": missed},
        "control": {"items": ctrl_items, "missed": 0},
    }


def test_a_kind_passes_only_with_enough_items_each_side() -> None:
    bar = msr.DREAM_ITEMS_BAR
    assert bar == 300
    assert msr._dream_verdict(_card(bar, bar), 1) == (msr.VERDICT_PASS, "")
    assert msr._dream_verdict(_card(bar - 1, 900), 1) == (
        msr.VERDICT_WAIT,
        f"items {bar - 1}/900, need {bar} each side",
    )
    assert msr._dream_verdict(_card(900, 21), 1)[0] == msr.VERDICT_WAIT
    # A miss over the bar fails at any size.
    assert msr._dream_verdict(_card(28, 900, missed=1), 1)[0] == msr.VERDICT_FAIL
    incomplete = {**_card(28, 900, missed=1), "outcomes_incomplete": True}
    assert msr._dream_verdict(incomplete, 1)[0] == msr.VERDICT_FAIL


def test_label_list_shows_the_merged_sentence(home, capsys) -> None:
    _seed(home)
    text = _label(capsys, list=True, kind="uncertain_merge")
    assert "[uncertain_merge]" in text
    assert f"    merged: {SECRET}" in text


def test_labels_give_precision_per_kind_in_the_label_report_and_the_shadow_report(
    home, capsys
) -> None:
    _seed(home)
    listed = json.loads(_label(capsys, list=True, json=True))
    assert {row["kind"] for row in listed} == {
        "retire_unused",
        "near_duplicate",
        "uncertain_merge",
        "topic_cluster",
    }
    ids = {row["kind"]: row["id"] for row in listed}
    assert listed[0]["rows"]
    _label(
        capsys,
        mark=[
            [ids["retire_unused"], "agree"],
            [ids["near_duplicate"], "disagree"],
            [ids["topic_cluster"], "agree"],
        ],
    )
    report = _label(capsys, report=True)
    assert "retire_unused: agree=1 disagree=0 precision=100%" in report
    assert "near_duplicate: agree=0 disagree=1 precision=0%" in report
    cards = _cards(_report(capsys))
    assert cards["dream:topic_cluster"]["labels"] == {"agree": 1, "disagree": 0, "precision": 1.0}
    text = _report(capsys, json=False)
    assert "labels dream:near_duplicate: agree=0 disagree=1 precision=0%" in text
    # A labelled proposal is not drawn again.
    again = json.loads(_label(capsys, list=True, json=True))
    assert {row["kind"] for row in again} == {"uncertain_merge"}
    path = ev.labels_path(home / "usage", "default")
    if os.name == "posix":
        # Windows reports no POSIX mode bits for an owner-only file.
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert "rule lesson" not in path.read_text(encoding="utf-8")


def test_write_labels_serializes_overlapping_writers(tmp_path, monkeypatch) -> None:
    from kiro_crew import platform_lock_compat as locks

    path = ev.labels_path(tmp_path / "usage", "default")
    first = _proposal("retire_unused", ["lesson.first"], ["lesson.first"])
    second = _proposal("retire_unused", ["lesson.second"], ["lesson.second"])
    first_read = threading.Event()
    contender = threading.Event()
    release = threading.Event()
    read_labels = ev.read_labels
    read_for_update = ev._read_labels_for_update
    file_lock = locks.file_lock

    def paused_read(path):
        labels = read_for_update(path)
        if not first_read.is_set():
            first_read.set()
            assert release.wait(30), "first writer was not released"
        else:
            # Without exclusion, both writers read the same old labels.
            contender.set()
        return labels

    @contextmanager
    def observed_lock(fd):
        try:
            with file_lock(fd, wait=False):
                yield
                return
        except BlockingIOError:
            contender.set()
        with file_lock(fd, timeout=FALLBACK_TIMEOUT_SECS):
            yield

    monkeypatch.setattr(ev, "_read_labels_for_update", paused_read)
    monkeypatch.setattr(locks, "file_lock", observed_lock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(ev.write_labels, path, [(first, "agree")])
        try:
            assert first_read.wait(30), "first writer did not read"
            two = pool.submit(ev.write_labels, path, [(second, "disagree")])
            assert contender.wait(30), "second writer did not contend"
        finally:
            release.set()
        assert one.result(timeout=30) == two.result(timeout=30) == 1
    assert {pid: label["label"] for pid, label in read_labels(path).items()} == {
        ev.proposal_id(first): "agree",
        ev.proposal_id(second): "disagree",
    }
    if os.name == "posix":
        assert path.with_name(path.name + ".lock").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("helper", ["open_lock_file", "file_lock"])
@pytest.mark.parametrize("existing", [False, True])
def test_write_labels_lock_failure_writes_nothing(tmp_path, monkeypatch, helper, existing) -> None:
    from kiro_crew import platform_lock_compat as locks

    path = ev.labels_path(tmp_path / "usage", "default")
    proposal = _proposal("retire_unused", ["lesson.first"], ["lesson.first"])
    if existing:
        ev.write_labels(path, [(proposal, "agree")])
    before = path.read_bytes() if existing else None

    def refuse(*args, **kwargs):
        raise OSError("label lock unavailable")

    monkeypatch.setattr(locks, helper, refuse)
    with pytest.raises(OSError, match="label lock unavailable"):
        ev.write_labels(path, [(proposal, "disagree")])
    assert (path.read_bytes() if path.exists() else None) == before


def _forty_labels(path: Path) -> None:
    for n in range(40):
        ev.write_labels(
            path, [(_proposal("retire_unused", [f"lesson.{n}"], [f"lesson.{n}"]), "agree")]
        )


@pytest.mark.parametrize(
    "damage",
    [
        lambda text: text.replace("]}", ",]}"),
        lambda text: text[: len(text) // 2],
        lambda text: "[]",
        lambda text: '{"labels": {}}',
        lambda text: text.replace('"labels"', '"lables"'),
    ],
    ids=["stray-comma", "cut-short", "root-not-object", "labels-not-list", "labels-key-missing"],
)
def test_write_labels_refuses_a_label_file_that_does_not_parse(tmp_path, damage) -> None:
    path = ev.labels_path(tmp_path / "usage", "default")
    _forty_labels(path)
    path.write_text(damage(path.read_text(encoding="utf-8")), encoding="utf-8")
    before = path.read_bytes()
    new = _proposal("retire_unused", ["lesson.new"], ["lesson.new"])
    with pytest.raises(ValueError, match=re.escape(str(path))):
        ev.write_labels(path, [(new, "disagree")])
    assert path.read_bytes() == before


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs POSIX modes as a non-root user"
)
def test_write_labels_refuses_a_label_file_it_cannot_read(tmp_path) -> None:
    path = ev.labels_path(tmp_path / "usage", "default")
    _forty_labels(path)
    before = path.read_bytes()
    path.chmod(0)
    try:
        with pytest.raises(PermissionError):
            ev.write_labels(path, [(_proposal("retire_unused", ["x"], ["x"]), "disagree")])
    finally:
        path.chmod(0o600)
    assert path.read_bytes() == before


def test_write_labels_keeps_rows_this_build_does_not_understand(tmp_path) -> None:
    path = ev.labels_path(tmp_path / "usage", "default")
    future = {"id": "abc123abc123", "kind": "merge_rows", "label": "unsure", "at": "2026-01-01"}
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"labels": [future]}), encoding="utf-8")
    new = _proposal("retire_unused", ["lesson.new"], ["lesson.new"])
    assert ev.write_labels(path, [(new, "agree")]) == 1
    rows = json.loads(path.read_text(encoding="utf-8"))["labels"]
    assert future in rows
    assert [r["id"] for r in rows if r["label"] == "agree"] == [ev.proposal_id(new)]


def test_write_labels_keeps_a_row_whose_id_is_not_a_string(tmp_path) -> None:
    path = ev.labels_path(tmp_path / "usage", "default")
    odd = {"id": ["not", "a", "string"], "kind": "retire_unused", "label": "agree", "at": "1"}
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"labels": [odd]}), encoding="utf-8")
    new = _proposal("retire_unused", ["lesson.new"], ["lesson.new"])
    assert ev.write_labels(path, [(new, "agree")]) == 1
    assert odd in json.loads(path.read_text(encoding="utf-8"))["labels"]


def test_one_proposal_marked_twice_in_one_write_keeps_one_row(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ev, "LABELS_CAP", 3)
    path = ev.labels_path(tmp_path / "usage", "default")
    old = [_proposal("retire_unused", [f"lesson.{n}"], [f"lesson.{n}"]) for n in range(3)]
    for n, proposal in enumerate(old):
        ev.write_labels(
            path, [(proposal, "agree")], now=datetime(2026, 1, 1 + n, tzinfo=timezone.utc)
        )
    ev.write_labels(path, [(old[2], "agree"), (old[2], "disagree")])
    rows = json.loads(path.read_text(encoding="utf-8"))["labels"]
    assert sorted((r["id"], r["label"]) for r in rows) == sorted(
        [
            (ev.proposal_id(old[0]), "agree"),
            (ev.proposal_id(old[1]), "agree"),
            (ev.proposal_id(old[2]), "disagree"),
        ]
    )


def test_write_labels_over_a_missing_file_stores_only_the_new_verdicts(tmp_path) -> None:
    path = ev.labels_path(tmp_path / "usage", "default")
    new = _proposal("retire_unused", ["lesson.new"], ["lesson.new"])
    assert ev.write_labels(path, [(new, "disagree")]) == 1
    rows = json.loads(path.read_text(encoding="utf-8"))["labels"]
    assert [(r["id"], r["label"]) for r in rows] == [(ev.proposal_id(new), "disagree")]


def test_a_mark_over_a_damaged_label_file_exits_one_and_keeps_it(home, capsys) -> None:
    _seed(home)
    listed = json.loads(_label(capsys, list=True, json=True))
    path = ev.labels_path(home / "usage", "default")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"labels": [,]}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _label(capsys, mark=[[listed[0]["id"], "agree"]])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Stored" not in captured.out
    assert str(path) in captured.err
    assert path.read_text(encoding="utf-8") == '{"labels": [,]}'


@pytest.mark.parametrize("helper", ["open_lock_file", "file_lock"])
@pytest.mark.parametrize("interactive", [False, True])
def test_label_lock_failure_exits_one(home, capsys, monkeypatch, helper, interactive) -> None:
    from kiro_crew import platform_lock_compat as locks

    _seed(home)
    listed = json.loads(_label(capsys, list=True, json=True))

    def refuse(*args, **kwargs):
        raise OSError("label lock unavailable")

    monkeypatch.setattr(locks, helper, refuse)
    monkeypatch.setattr(cm.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "a")
    with pytest.raises(SystemExit) as exc:
        _label(capsys, mark=None if interactive else [[listed[0]["id"], "agree"]])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == "Error: label lock unavailable\n"
    assert "Stored" not in captured.out
    assert not ev.labels_path(home / "usage", "default").exists()


def test_a_bad_mark_writes_nothing(home, capsys) -> None:
    _seed(home)
    with pytest.raises(SystemExit):
        _label(capsys, mark=[["nope", "agree"]])
    listed = json.loads(_label(capsys, list=True, json=True))
    with pytest.raises(SystemExit):
        _label(capsys, mark=[[listed[0]["id"], "maybe"]])
    assert not ev.labels_path(home / "usage", "default").exists()


@pytest.mark.parametrize("change", [{"text": "new recommendation"}, {"changes": ["lesson.a"]}])
def test_proposal_id_tracks_the_recommendation_but_not_the_run(change) -> None:
    proposal = _proposal(
        "uncertain_merge", ["lesson.a", "lesson.b"], ["lesson.b", "lesson.a"], text=SECRET
    )
    identity = ev.proposal_id(proposal)
    assert ev.proposal_id({**proposal, **change}) != identity
    assert (
        ev.proposal_id(
            {
                **proposal,
                "run": "another-run",
                "seen": "2026-11-02T10:00:00+00:00",
                "keys": list(reversed(proposal["keys"])),
                "changes": list(reversed(proposal["changes"])),
            }
        )
        == identity
    )
    labels = {identity: {"kind": proposal["kind"], "label": "agree"}}
    changed = {**proposal, **change}
    assert ev.draw([proposal, changed], labels) == [changed]


def test_the_draw_is_stable_and_capped_per_kind() -> None:
    proposals = [{"kind": "a", "keys": [f"k{i}"]} for i in range(30)] + [
        {"kind": "b", "keys": ["x"]}
    ]
    first = ev.draw(proposals, {}, per_kind=5, seed=3)
    assert first == ev.draw(proposals, {}, per_kind=5, seed=3)
    assert [p["kind"] for p in first] == ["a"] * 5 + ["b"]
    assert ev.draw(proposals, {}, per_kind=5, kind="b") == [{"kind": "b", "keys": ["x"]}]
    assert ev.proposal_id({"kind": "a", "keys": ["y", "x"]}) == ev.proposal_id(
        {"kind": "a", "keys": ["x", "y"], "run": "other"}
    )
