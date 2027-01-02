"""``kirocrew memory shadow report``: reads every shadow source, writes nothing.

Fixtures stand in for what the stages already record: receipt shards under
``usage/injections``, and ``memory_meta`` counter rows in the default store's file. The command is run through ``_memory_cmd`` so config
loading and store admission are covered too.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from kiro_crew import cli_commands_memory as cm
from kiro_crew import memory_shadow_report as msr
from kiro_crew.memory_stores import owned_store_path

SECRET = "the person's private rule text"
DAY = "2026-11-01"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


def _config(home: Path, **flags: str) -> None:
    (home / "config.json").write_text(json.dumps({"memory": flags}), encoding="utf-8")


def _receipt(day: str, session: str, *, phase: str = "session_start", **stages) -> dict:
    return {
        "ts": f"{day}T10:00:00.000Z",
        "session_key": session,
        "turn_index": 1,
        "phase": phase,
        "memory_store": "default",
        "lessons": ["lesson.aaa"],
        **stages,
    }


def _write_receipts(home: Path, lines: list[dict], stage_log: dict | None = None) -> Path:
    folder = home / "usage" / "injections"
    folder.mkdir(parents=True, exist_ok=True)
    by_day: dict[str, list[str]] = {}
    for line in lines:
        by_day.setdefault(line["ts"][:10], []).append(json.dumps(line))
    for day, rows in by_day.items():
        (folder / f"{day}.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
    if stage_log is not None:
        (folder / "stage-log.json").write_text(json.dumps(stage_log), encoding="utf-8")
    return folder


def _write_meta(rows: dict[str, object]) -> Path:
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
    return path


def _run(capsys, **kw) -> str:
    ns = argparse.Namespace(
        mem_action="shadow", shadow_action="report", stage=None, since=None, store=None, json=False
    )
    for k, v in kw.items():
        setattr(ns, k, v)
    cm._memory_cmd(ns)
    return capsys.readouterr().out


def _card(out: str, stage: str) -> dict:
    return next(c for c in json.loads(out)["stages"] if c["stage"] == stage)


def pref_counts(facts: int, state: int) -> dict:
    """One day of ``memory.pref_kind_routing`` shadow counters."""
    return {"shadow": {"pref": {"facts": facts, "state": state}}}


@pytest.mark.parametrize(
    "stage, counts, base, changed",
    [
        ("lesson_tier_policy", {"shadow": {"consolidation": {"lessons": 10, "demoted": 7}}}, 10, 7),
        (
            "pref_kind_routing",
            {"shadow": {"pref": {"facts": 5, "state": 3}, "user": {"facts": 2, "state": 1}}},
            7,
            4,
        ),
        (
            "dream",
            {
                "runs": 1,
                "rows": 200,
                "proposed_exact_copy": 3,
                "proposed_numbered_family": 2,
                "refused_not_live": 1,
            },
            200,
            3,
        ),
    ],
)
def test_each_meta_family_is_parsed(home, capsys, stage, counts, base, changed) -> None:
    mode = "propose" if stage == "dream" else "shadow"
    if stage != "dream":
        counts = {**counts, "enforce": counts["shadow"], "propose": counts["shadow"]}
    _config(home, **{stage: mode})
    prefix = next(s.source for s in msr.STAGES if s.name == stage)
    rows: dict[str, object] = {prefix + "counts:" + DAY: counts}
    if stage != "dream":
        rows[prefix + "rules_version"] = "2"
    _write_meta(rows)
    _write_receipts(home, [_receipt(DAY, f"dashboard:{i}") for i in range(3)])
    data = _run(capsys, json=True)
    card = _card(data, "dream:exact_copy" if stage == "dream" else stage)
    assert (card["base"], card["changed"], card["days"], card["sessions"]) == (base, changed, 1, 3)
    assert card["policy"] == (None if stage == "dream" else 2)
    if stage != "lesson_tier_policy":
        assert card["quotes"] is None
    assert card["status"] == msr.STATUS_WAITING
    assert card["rate"] == round(changed / base, 4)
    if stage == "dream":
        # One card per kind, each with only its own counters.
        assert card["detail"] == {"proposed_exact_copy": 3}
        family = _card(data, "dream:numbered_family")
        assert (family["changed"], family["verdict_reason"]) == (2, "changes no row: labels only")
        out = _run(capsys, stage=stage)
        row = next(line for line in out.splitlines() if line.startswith("dream:exact_copy "))
        assert row.split()[6:12] == ["200", "3", "2%", "-", "-", "wait"]
        assert "lesson_origin_gate" not in out


@pytest.mark.parametrize("other_mode", ["enforce", "propose", "off"])
def test_only_shadow_counters_count(home: Path, capsys, other_mode) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta(
        {
            "memory_pref_kind_log:counts:" + DAY: {other_mode: {"pref": {"facts": 9}}},
            "memory_pref_kind_log:counts:2026-11-02": {
                "shadow": {"pref": {"facts": 3, "state": 1}},
                other_mode: {"pref": {"facts": 9, "state": 9}},
            },
        }
    )
    gate = _card(_run(capsys, json=True), "pref_kind_routing")
    assert (gate["days"], gate["base"], gate["changed"]) == (1, 3, 1)


@pytest.mark.parametrize(
    "started, first_day",
    [
        ("2026-11-01T09:00:00+00:00", "2026-11-02"),
        ("2026-11-01T00:00:00+00:00", DAY),
        ("2026-11-01T00:00:00.000001+00:00", "2026-11-02"),
        ("2026-11-01T19:00:00-05:00", "2026-11-02"),
    ],
)
def test_window_uses_full_utc_days(home: Path, capsys, started, first_day) -> None:
    _config(home, pref_kind_routing="shadow")
    days = [DAY, "2026-11-02"]
    _write_meta(
        {
            "memory_pref_kind_log:rules_changed_at": started,
            **{f"memory_pref_kind_log:counts:{day}": pref_counts(2, 2) for day in days},
        }
    )
    _write_receipts(home, [_receipt(day, f"dashboard:{day}") for day in days])
    card = _card(_run(capsys, json=True), "pref_kind_routing")
    included = [day for day in days if day >= first_day]
    assert card["window_start"] == first_day + "T00:00:00+00:00"
    assert list(card["by_day"]) == included
    assert card["days"] == card["sessions"] == len(included)
    base = len(included) * 2
    assert (card["base"], card["changed"], card["rate"]) == (base, base, 1.0)


@pytest.mark.parametrize("policy", [2, 3])
def test_a_lesson_stage_reports_its_quotes_from_the_new_rules_only(
    home: Path, capsys, policy
) -> None:
    stage = "lesson_tier_policy"
    _config(home, **{stage: "shadow"})
    prefix = next(s.source for s in msr.STAGES if s.name == stage)
    new = {
        "lessons": 6,
        "always": 4,
        "quote_present": 3,
        "quote_pass": 2,
        "quote_fail": 1,
        "backed": 1,
        "unmeasured": 0,
        "demoted": 4,
        "support_0.8": 1,
        "support_<0.4": 1,
        "quote_calls": 2,
        "quote_call_failed": 0,
        "quote_cut": 1,
    }
    _write_meta(
        {
            prefix + "rules_version": str(policy),
            prefix + "rules_changed_at": "2026-11-01T09:00:00+00:00",
            # The day the rules changed mixes both rule sets: left out.
            prefix + f"counts:{DAY}": {"shadow": {"consolidation": {"lessons": 9, "demoted": 9}}},
            prefix + "counts:2026-11-02": {"shadow": {"consolidation": new}},
        }
    )
    card = _card(_run(capsys, json=True), stage)
    assert (card["policy"], card["base"], card["changed"]) == (policy, 6, 4)
    assert card["bias"] == ""
    assert card["quotes"] == {
        "absent": 1,
        "fail": 1,
        "pass": 2,
        "backed": 1,
        "unmeasured": 0,
        "support": {"0.8": 1, "<0.4": 1},
        "calls": 2,
        "call_failed": 0,
        "cut": 1,
    }
    text = _run(capsys)
    assert "upper bound" not in text
    assert (
        f"quotes {stage}: absent=1 fail=1 pass=2 (backed=1) unmeasured=0  "
        "support 0.8=1 <0.4=1  quote calls=2 failed=0 cut=1"
    ) in text


@pytest.mark.parametrize("policy", [None, "1"])
def test_legacy_tier_counters_keep_the_upper_bound_note(home: Path, capsys, policy) -> None:
    _config(home, lesson_tier_policy="shadow")
    rows: dict[str, object] = {
        "memory_tier_log:counts:"
        + DAY: {"shadow": {"consolidation": {"lessons": 2, "always": 2, "demoted": 2}}},
    }
    if policy is not None:
        rows["memory_tier_log:rules_version"] = policy
    _write_meta(rows)
    card = _card(_run(capsys, json=True), "lesson_tier_policy")
    assert card["policy"] == (None if policy is None else 1)
    assert (card["base"], card["changed"], card["rate"]) == (2, 2, 1.0)
    assert card["quotes"] is None
    assert "upper bound" in card["bias"]
    text = _run(capsys)
    assert "note lesson_tier_policy: upper bound" in text
    assert "quotes lesson_tier_policy" not in text


def test_only_the_tier_policy_reports_quotes_even_under_version_two(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta(
        {
            "memory_pref_kind_log:rules_version": "2",
            "memory_pref_kind_log:counts:" + DAY: pref_counts(2, 2),
        }
    )
    card = _card(_run(capsys, json=True), "pref_kind_routing")
    assert card["policy"] == 2
    assert card["quotes"] is None
    assert "quotes pref_kind_routing" not in _run(capsys)


_DAYS = (DAY, "2026-11-02", "2026-11-03")


@pytest.mark.parametrize(
    "stage, counts",
    [
        ("lesson_tier_policy", {"shadow": {"consolidation": {"lessons": 2, "demoted": 1}}}),
        ("pref_kind_routing", {"shadow": {"pref": {"facts": 2, "state": 1}}}),
    ],
)
def test_write_window_starts_at_the_first_counter_day(home: Path, capsys, stage, counts) -> None:
    _config(home, **{stage: "shadow"})
    prefix = next(s.source for s in msr.STAGES if s.name == stage)
    _write_meta(
        {
            prefix + "shadow_started_at": "2026-11-03T10:00:00+00:00",
            **{prefix + "counts:" + day: counts for day in _DAYS},
        }
    )
    card = _card(_run(capsys, json=True), stage)
    assert card["window_start"] == DAY + "T00:00:00+00:00"
    assert list(card["by_day"]) == list(_DAYS)
    assert (card["days"], card["base"], card["changed"]) == (3, 6, 3)


def test_a_write_window_starts_after_its_rules_change(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta(
        {
            "memory_pref_kind_log:rules_changed_at": "2026-11-02T09:00:00+00:00",
            **{f"memory_pref_kind_log:counts:{day}": pref_counts(2, 2) for day in _DAYS},
        }
    )
    card = _card(_run(capsys, json=True), "pref_kind_routing")
    assert card["window_start"] == "2026-11-03T00:00:00+00:00"
    assert list(card["by_day"]) == ["2026-11-03"]
    assert (card["days"], card["base"], card["changed"]) == (1, 2, 2)


def test_off_mode_counts_are_not_shadow_data(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta({"memory_pref_kind_log:counts:" + DAY: {"off": {"pref": {"facts": 5}}}})
    card = _card(_run(capsys, json=True), "pref_kind_routing")
    assert card["data"] is False


@pytest.mark.parametrize(
    "stage, mode, counts",
    [
        ("lesson_tier_policy", "shadow", {"shadow": {"c": {"lessons": 1}}}),
        ("dream", "propose", {"runs": 1, "rows": 1}),
    ],
)
def test_enough_data_needs_both_bars(home: Path, capsys, stage, mode, counts) -> None:
    _config(home, **{stage: mode})
    days = [date(2026, 10, d).isoformat() for d in range(1, 15)]
    prefix = next(s.source for s in msr.STAGES if s.name == stage)
    _write_meta({f"{prefix}counts:{d}": counts for d in days})
    _write_receipts(home, [_receipt(days[i % 14], f"dashboard:{i}") for i in range(200)])
    card = _card(_run(capsys, json=True), "dream:exact_copy" if stage == "dream" else stage)
    assert card["status"] == msr.STATUS_ENOUGH
    if stage == "dream":
        assert card["changed"] == 0
        assert card["rate"] == 0.0
        assert card["detail"] == {}


def test_every_session_start_line_counts_even_for_one_session_key(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta({"memory_pref_kind_log:counts:" + DAY: pref_counts(1, 0)})
    restarted = _receipt(DAY, "dashboard:a")
    restarted["ts"] = f"{DAY}T12:00:00.000Z"
    _write_receipts(
        home,
        [_receipt(DAY, "dashboard:a"), restarted, _receipt(DAY, "dashboard:a", phase="per_turn")],
    )
    assert _card(_run(capsys, json=True), "pref_kind_routing")["sessions"] == 2


def test_meta_prefixes_match_the_owning_modules() -> None:
    owners = {
        "lesson_tier_policy": "memory_tier_policy",
        "pref_kind_routing": "memory_pref_kind_routing",
        "dream": "memory_dream",
        "lesson_triggers": "lesson_triggers_runtime",
    }
    sources = {s.name: s.source for s in msr.STAGES if s.name not in msr._RECEIPT_STAGES}
    assert set(sources) == set(owners)
    for stage, module in owners.items():
        owner = importlib.import_module(f"kiro_crew.{module}")
        assert sources[stage] == owner._META_PREFIX, stage


def test_missing_sources_print_no_data(home: Path, capsys) -> None:
    out = _run(capsys)
    for stage in msr.card_names():
        line = next(row for row in out.splitlines() if row.startswith(stage + " "))
        assert line.endswith("off (no data)")
    data = json.loads(_run(capsys, json=True))
    assert all(c["data"] is False for c in data["stages"])
    assert {c["stage"]: c["status"] for c in data["stages"]} == {
        stage: "off" for stage in msr.card_names()
    }


@pytest.mark.parametrize(
    "gone",
    [
        "kind_routing",
        "lesson_fold",
        "rule_authority_order",
        "relevance_rule",
        "lesson_origin_gate",
        "fact_origin_gate",
        "member_lesson_dedup",
    ],
)
def test_a_stage_without_a_shadow_mode_is_not_listed(home: Path, capsys, gone) -> None:
    _config(home, **{gone: "shadow"})
    assert gone not in msr.STAGE_NAMES
    # As a whole name: pref_kind_routing is listed and contains kind_routing.
    assert re.search(rf"(?<![a-z_]){gone}\b", _run(capsys)) is None


def test_unreadable_sources_are_no_data(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    folder = _write_receipts(home, [])
    (folder / f"{DAY}.jsonl").write_text("garbage\n[1]\n", encoding="utf-8")
    path = owned_store_path("default")
    assert path is not None
    path.write_text("not a database", encoding="utf-8")
    card = _card(_run(capsys, json=True), "pref_kind_routing")
    assert card["data"] is False and card["sessions"] == 0


def test_json_shape(home: Path, capsys) -> None:
    data = json.loads(_run(capsys, json=True))
    assert set(data) == {"store", "since", "trace_start", "bar", "outcomes", "stages"}
    assert data["bar"] == {"days": 14, "sessions": 200, "miss": 0.01, "used_rank": 2}
    assert data["outcomes"] == {"recall": 0, "learn_add": 0}
    assert [c["stage"] for c in data["stages"]] == msr.card_names()
    assert set(data["stages"][0]) == {
        "stage",
        "source",
        "mode",
        "policy",
        "window_start",
        "days",
        "sessions",
        "base",
        "changed",
        "rate",
        "detail",
        "by_day",
        "data",
        "bias",
        "quotes",
        "status",
        "miss",
        "control",
        "verdict",
        "verdict_reason",
    }


def test_stage_filter_prints_counts_by_day(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta({"memory_pref_kind_log:counts:" + DAY: pref_counts(1, 2)})
    out = _run(capsys, stage="pref_kind_routing")
    assert "lesson_tier_policy" not in out
    assert f"  {DAY}  facts=1, state=2" in out


@pytest.mark.parametrize("since", [None, DAY])
def test_the_dream_by_day_table_starts_at_the_first_dreaming_day(home: Path, capsys, since) -> None:
    # Every kind that changes rows is first listed on day 4, so each of their cards
    # starts there; the stage's table must still start on Dreaming's first day.
    from kiro_crew.memory_dream import KINDS

    _config(home, dream="propose")
    days = [f"2026-11-0{d}" for d in range(1, 6)]
    rows: dict[str, object] = {f"memory_dream:counts:{d}": {"runs": 1, "rows": 100} for d in days}
    rows[f"memory_dream:counts:{days[0]}"] = {"runs": 1, "rows": 100, "proposed_legacy_tier": 3}
    rows[f"memory_dream:ids:{days[3]}"] = [
        {"key": f"lesson.{kind}", "path": kind, "at": f"{days[3]}T03:00:00+00:00"}
        for kind in KINDS
        if kind not in msr._DREAM_LABEL_ONLY
    ]
    _write_meta(rows)
    out = _run(capsys, stage="dream", since=since).splitlines()
    table = out[out.index("dream by day:") + 1 :]
    assert [line.split()[0] for line in table] == days
    assert table[0] == f"  {days[0]}  proposed_legacy_tier=3, rows=100, runs=1"


def test_since_moves_the_window_start(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_meta(
        {
            "memory_pref_kind_log:counts:" + DAY: pref_counts(2, 2),
            "memory_pref_kind_log:counts:2026-11-05": pref_counts(1, 0),
        }
    )
    card = _card(_run(capsys, json=True, since="2026-11-03"), "pref_kind_routing")
    assert (card["days"], card["base"], card["changed"]) == (1, 1, 0)


def test_a_bad_since_is_one_line_and_exit_1(home: Path, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(capsys, since="last week")
    assert exc.value.code == 1
    assert "--since" in capsys.readouterr().err


def test_parse_since() -> None:
    today = date(2026, 11, 13)
    assert msr.parse_since("7d", today=today) == datetime(2026, 11, 6, tzinfo=timezone.utc)
    assert msr.parse_since("2026-11-01") == datetime(2026, 11, 1, tzinfo=timezone.utc)
    assert msr.parse_since(None) is None
    with pytest.raises(ValueError):
        msr.parse_since("d")


def test_no_memory_text_reaches_the_report(home: Path, capsys) -> None:
    """Id rows and the Dreaming list may hold text; the report never selects it."""
    _config(home, pref_kind_routing="shadow", dream="propose")
    _write_meta(
        {
            "memory_pref_kind_log:counts:" + DAY: pref_counts(1, 1),
            "memory_pref_kind_log:ids:" + DAY: [{"key": "pref.x", "value": SECRET}],
            "memory_dream:proposals": [{"keys": ["lesson.a"], "text": SECRET}],
            "memory_dream:counts:" + DAY: {"runs": 1, "rows": 2},
        }
    )
    assert SECRET not in _run(capsys) + _run(capsys, json=True)
    meta = msr.read_meta(owned_store_path("default"))
    assert all(":ids:" not in k and not k.endswith(":proposals") for k in meta)


def _snapshot(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(p.relative_to(root)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_the_report_changes_no_file_under_the_data_home(home: Path, capsys) -> None:
    _config(home, pref_kind_routing="shadow")
    _write_receipts(home, [_receipt(DAY, "dashboard:a")], {"counts": {}, "stages": {}})
    _write_meta({"memory_pref_kind_log:counts:" + DAY: pref_counts(1, 0)})
    # A first load may settle the config file; the report is measured after it.
    _run(capsys)
    before = _snapshot(home)
    _run(capsys)
    _run(capsys, json=True)
    _run(capsys, stage="pref_kind_routing", since="30d")
    assert _snapshot(home) == before


def test_parser_accepts_every_stage_and_no_other() -> None:
    from kiro_crew.cli_parser_agent import register_memory_parser

    parser = argparse.ArgumentParser()
    register_memory_parser(parser.add_subparsers(dest="command"))
    ns = parser.parse_args(["memory", "shadow", "report", "--stage", "pref_kind_routing", "--json"])
    assert (ns.mem_action, ns.shadow_action, ns.stage, ns.json) == (
        "shadow",
        "report",
        "pref_kind_routing",
        True,
    )
    for stage in msr.STAGE_NAMES:
        assert parser.parse_args(["memory", "shadow", "report", "--stage", stage]).stage == stage
    for other in (
        "lessons",
        "kind_routing",
        "lesson_fold",
        "rule_authority_order",
        "relevance_rule",
        "lesson_origin_gate",
        "fact_origin_gate",
        "member_lesson_dedup",
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(["memory", "shadow", "report", "--stage", other])


# The log families are written by their own stage modules and read back only by
# those modules and this report. A renderer that read them would let shadow data
# change what a prompt carries, and the shadow stages would stop being isolated.
_LOG_PREFIXES = (
    "memory_kind_log:",
    "memory_origin_log:",
    "memory_tier_log:",
    "memory_dedup_log:",
    "memory_dream:",
)
_LOG_OWNERS = {
    "memory_kind_routing.py",
    "memory_origin_gate.py",
    "memory_tier_policy.py",
    "memory_lesson_dedup.py",
    "memory_dream.py",
    "memory_shadow_report.py",
}
_LOG_MODULES = tuple(f"kiro_crew.{name[:-3]}" for name in sorted(_LOG_OWNERS))
_RENDERERS = (
    "vector_memory_runtime/lessons.py",
    "vector_memory_runtime/facts_block.py",
    "vector_memory_runtime/semantic.py",
    "memory.py",
    "context_assembly/store_admission.py",
    "context_blocks.py",
)
_SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"


def test_only_the_owning_modules_name_a_log_prefix() -> None:
    naming = {
        str(p.relative_to(_SRC))
        for p in _SRC.rglob("*.py")
        if any(
            prefix in p.read_text(encoding="utf-8", errors="replace") for prefix in _LOG_PREFIXES
        )
    }
    assert naming <= _LOG_OWNERS


@pytest.mark.parametrize("renderer", _RENDERERS)
def test_no_renderer_reads_memory_meta_or_a_log_module(renderer: str) -> None:
    text = (_SRC / renderer).read_text(encoding="utf-8")
    assert "memory_meta" not in text
    for module in _LOG_MODULES:
        short = module.rsplit(".", 1)[1]
        assert f"import {short}" not in text and f"{module} import" not in text, module


#: Eighteen UTC dates with two skipped: sixteen days of follow-up turns, two of
#: them after the stage's 14-day sample window has closed.
_PER_TURN_DAYS = [date(2026, 11, d) for d in range(1, 19) if d not in (5, 12)]


def _write(receipts: dict, *, session: str, phase: str, store: str, now: datetime) -> None:
    """One receipt line, built and written through the real path and its caps."""
    from kiro_crew import injection_receipts as ir

    line = ir.build_line(
        receipts,
        session_key=session,
        turn_index=1,
        user_msg_id="",
        model="m",
        agent="a",
        phase=phase,
        store=store,
        now=now,
    )
    ir.write_line(line)


def _write_per_turn(
    home: Path, *, recall_session: str, turn_store: str = "", policy: int | None = None
) -> None:
    """Receipt lines for the per-message-lesson stage, written through ``write_line``.

    The real caps apply. Sessions ``s0..s199`` start on the sixteen days; one
    follow-up turn a day runs in *turn_store* under *policy* (default: the current
    one), and the first day's would have been sent ``lesson.need``. One recall, in
    *recall_session*, names that lesson.
    """
    from kiro_crew import injection_receipts as ir

    ctrl = [f"lesson.ctrl{i:02d}" for i in range(40)]

    def at(day: date, hour: int) -> datetime:
        return datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)

    # The trace version's first outcome line opens the window the day before.
    ir.write_line(
        ir.build_outcome_line(
            ir.RECALL,
            session_key="opener",
            store="",
            ids=["project.unrelated"],
            now=at(date(2026, 10, 31), 8),
        )
    )
    for n in range(200):
        receipts = {ir.LESSONS: {"ids": ctrl, "omitted": 0}}
        day = _PER_TURN_DAYS[n % len(_PER_TURN_DAYS)]
        _write(receipts, session=f"s{n}", phase="session_start", store="", now=at(day, 9))
    for index, day in enumerate(_PER_TURN_DAYS):
        need = ["lesson.need"] if index == 0 else []
        with ir.collect() as sink:
            ir.record_stage(
                ir.INJECT_LESSONS_PER_TURN,
                mode="shadow",
                policy=ir.INJECT_LESSONS_PER_TURN_POLICY if policy is None else policy,
                would_add=need,
                chars=180 if need else 0,
                lessons=[
                    {"key": k, "tier": "legacy", "source": "user_explicit", "created_at": "x"}
                    for k in need
                ],
            )
        _write(sink, session=f"s{index}", phase="turn", store=turn_store, now=at(day, 10))
    outcome = ir.build_outcome_line(
        ir.RECALL,
        session_key=recall_session,
        store="",
        ids=["lesson.need"],
        now=at(_PER_TURN_DAYS[1], 11),
    )
    ir.write_line(outcome)


@pytest.mark.parametrize(
    ("recall_session", "missed", "verdict", "reason"),
    [("s0", 1, "pass", ""), ("s7", 0, "fail", "no would-add lesson was needed")],
)
def test_the_per_message_lessons_row_counts_days_past_the_sample_window(
    home: Path, capsys, recall_session: str, missed: int, verdict: str, reason: str
) -> None:
    from kiro_crew import injection_receipts as ir

    _config(home, inject_lessons_per_turn="shadow")
    _write_per_turn(home, recall_session=recall_session)

    card = _card(_run(capsys, json=True), "inject_lessons_per_turn")

    # Sixteen counted days although samples stopped after the 14-day window.
    assert (card["mode"], card["policy"], card["days"], card["sessions"]) == (
        "shadow",
        ir.INJECT_LESSONS_PER_TURN_POLICY,
        16,
        200,
    )
    assert (card["base"], card["changed"]) == (16, 1)
    sampled = card["would_inject"]
    assert (sampled["turns"], sampled["turns_with_block"], sampled["chars"]) == (12, 1, 180)
    assert sampled["legacy_user_explicit"] == 1
    assert (card["miss"]["items"], card["miss"]["missed"]) == (1, missed)
    assert card["control"]["items"] > 0 and card["control"]["missed"] == 0
    assert (card["verdict"], card["verdict_reason"]) == (verdict, reason)
    text = _run(capsys, stage="inject_lessons_per_turn")
    assert "would inject inject_lessons_per_turn:" in text
    assert "legacy user_explicit=1" in text


def test_a_new_per_message_policy_is_scored_only_from_its_own_days(home: Path, capsys) -> None:
    from kiro_crew import injection_receipts as ir

    _config(home, inject_lessons_per_turn="shadow")
    # Under policy 1 alone this passes: s0's would-add lesson was recalled in s0.
    _write_per_turn(home, recall_session="s0", policy=1)
    # The current policy starts at 10:00 on the 20th and would add no lesson.
    for day in (20, 21, 22):
        session = f"p{day}"
        receipts = {ir.LESSONS: {"ids": ["lesson.ctrl00"], "omitted": 0}}
        at = datetime(2026, 11, day, 9, tzinfo=timezone.utc)
        _write(receipts, session=session, phase="session_start", store="", now=at)
        with ir.collect() as sink:
            ir.record_stage(
                ir.INJECT_LESSONS_PER_TURN,
                mode="shadow",
                policy=ir.INJECT_LESSONS_PER_TURN_POLICY,
                chars=0,
                lessons=[],
            )
        at = datetime(2026, 11, day, 10, tzinfo=timezone.utc)
        _write(sink, session=session, phase="turn", store="", now=at)

    card = _card(_run(capsys, json=True), "inject_lessons_per_turn")

    # The change day can hold both policies' counts, so the window opens the next midnight.
    assert (card["policy"], card["window_start"], card["days"], card["sessions"]) == (
        ir.INJECT_LESSONS_PER_TURN_POLICY,
        "2026-11-21T00:00:00+00:00",
        2,
        2,
    )
    assert (card["base"], card["changed"], card["would_inject"]["turns"]) == (2, 0, 2)
    assert card["miss"]["items"] == 0
    assert (card["verdict"], card["verdict_reason"]) == (
        "wait",
        f"2/{msr.DAYS_BAR} days, 2/{msr.SESSIONS_BAR} sessions",
    )


def test_another_stores_shadow_days_do_not_count(home: Path, capsys) -> None:
    _config(home, inject_lessons_per_turn="shadow")
    _write_per_turn(home, recall_session="s0", turn_store="other")

    card = _card(_run(capsys, json=True), "inject_lessons_per_turn")

    assert (card["days"], card["base"], card["data"]) == (0, 0, False)
    assert card["verdict"] == "wait"


def _add_card(miss: tuple[int, int], ctrl: tuple[int, int]) -> dict:
    return {
        "mode": "shadow",
        "days": msr.DAYS_BAR,
        "sessions": msr.SESSIONS_BAR,
        "miss": {"missed": miss[0], "items": miss[1]},
        "control": {"missed": ctrl[0], "items": ctrl[1]},
    }


@pytest.mark.parametrize(
    ("miss", "ctrl", "verdict", "reason"),
    [
        ((1, 10), (3, 10), "fail", "needed 10.00% < control 30.00%"),
        ((0, 10), (0, 10), "fail", "no would-add lesson was needed"),
        ((0, 0), (1, 10), "wait", "no lesson would be added"),
        ((3, 10), (3, 10), "pass", ""),
    ],
)
def test_the_add_verdict_past_the_bar(miss, ctrl, verdict, reason) -> None:
    assert msr._add_verdict(_add_card(miss, ctrl), outcomes_in_window=1) == (verdict, reason)


def test_the_per_message_lessons_row_is_off_for_a_stored_false(home: Path, capsys) -> None:
    (home / "config.json").write_text(
        json.dumps({"memory": {"inject_lessons_per_turn": False}}), encoding="utf-8"
    )

    card = _card(_run(capsys, json=True), "inject_lessons_per_turn")

    assert (card["mode"], card["verdict"], card["data"]) == ("off", "off", False)
