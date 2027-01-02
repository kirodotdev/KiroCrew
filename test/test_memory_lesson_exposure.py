"""``kirocrew memory shown``: counts the stored lessons that recorded prompts carried.

A store is written through ``write_lesson``; receipt shards hold one JSON line per turn.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

from kiro_crew import cli_commands_memory as cm
from kiro_crew import injection_receipts as ir
from kiro_crew.cli_parser_agent import register_memory_parser
from kiro_crew.lesson_validation import LESSON_APPLIES_ON_TOPIC
from kiro_crew.memory_stores import owned_store_path
from kiro_crew.vector_memory import VectorMemoryStore, _lesson_key

DAY = "2026-11-01"
RULES = {
    "taught": ("keep the nightly export in plain csv", "answer the weekly digest on fridays"),
    "inferred": ("label every staging bucket with its owner", "prefer short branch names"),
    "finding": ("the parser test needs a wider bound", "the sandbox image lacks tzdata"),
}


def _module() -> ModuleType:
    assert importlib.util.find_spec("kiro_crew.memory_lesson_exposure") is not None
    return importlib.import_module("kiro_crew.memory_lesson_exposure")


def _write_store(path: Path) -> dict[str, list[str]]:
    """Two lessons per group in a real store; the keys of each group."""
    path.parent.mkdir(parents=True, exist_ok=True)
    store = VectorMemoryStore(db_path=path, embedding_dim=4)
    store.init()
    try:
        for group, rules in RULES.items():
            for rule in rules:
                source = "consolidation" if group == "inferred" else "user_explicit"
                applies = LESSON_APPLIES_ON_TOPIC if group == "finding" else None
                assert store.write_lesson(rule, "knowledge", source=source, applies=applies)
        assert store.write_lesson("retire the old pager rota", "knowledge")
        store.delete_semantic(_lesson_key("retire the old pager rota"), "user_explicit")
    finally:
        store.close()
    return {group: [_lesson_key(r) for r in rules] for group, rules in RULES.items()}


def _ts(hour: int, minute: int = 0) -> str:
    return f"{DAY}T{hour:02}:{minute:02}:00.000Z"


def _line(at: str, store: str | None = "default", **blocks: object) -> dict:
    return {"ts": at, "memory_store": store, **blocks}


def _shard(
    home: Path, lines: list[object], raw: tuple[str, ...] = (), sub: str = "receipts"
) -> None:
    folder = home / sub
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(line) + "\n" for line in lines) + "".join(r + "\n" for r in raw)
    (folder / f"{DAY}.jsonl").write_text(text, encoding="utf-8", newline="\n")


def _report(tmp_path: Path, since: datetime | None = None, store: str = "default") -> dict:
    return _module().build_report(
        store=store, receipt_dir=tmp_path / "receipts", db_path=tmp_path / "m.db", since=since
    )


def _rows(report: dict) -> dict[str, dict]:
    return {row["key"]: row for row in report["lessons"]}


NOTHING_NAMED = (
    "No prompt or re-teach receipt names a lesson that store default holds in this window. A "
    "prompt receipt that names no lesson is not counted, and neither is what it left out. Prompt "
    "receipts are written by dashboard turns only."
)


def test_totals_per_group_and_each_lessons_count(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    taught, inferred, finding = keys["taught"], keys["inferred"], keys["finding"]
    lines = [
        _line(_ts(10, 30), lessons=[taught[0]]),
        _line(_ts(8), lessons=[taught[0], inferred[0]], findings=[finding[0]]),
        _line(_ts(9), lessons=[taught[0]], turn_lessons=[finding[0]]),
    ]
    _shard(tmp_path, lines)

    report = _report(tmp_path)
    assert report["receipts"] == 3
    one_of_two = {"stored": 2, "shown": 1, "retaught": 0}
    assert report["totals"] == {"taught": one_of_two, "inferred": one_of_two, "finding": one_of_two}
    rows = _rows(report)
    assert (rows[taught[0]]["shown"], rows[taught[0]]["last_shown"]) == (3, f"{DAY}T10:30:00+00:00")
    assert rows[finding[0]]["shown"] == 2
    assert (rows[inferred[1]]["shown"], rows[inferred[1]]["last_shown"]) == (0, None)
    assert [rows[k]["group"] for k in (taught[1], inferred[1], finding[1])] == list(RULES)


def test_lines_that_do_not_count_are_skipped(tmp_path: Path) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    lines: list[object] = [
        _line(_ts(8), store="other", lessons=[key]),
        _line(_ts(8, 1), store="", lessons=[key]),
        _line(_ts(8, 2), lessons=[]),
        _line(_ts(8, 3), lessons=7, findings="lesson.abc"),
        _line(_ts(8, 4), phase="recall", recall={"ids": [key], "lessons": 1}),
        _line("not a time", lessons=[key]),
        ["a", "list"],
    ]
    _shard(tmp_path, lines, raw=("{not json", ""))

    report = _report(tmp_path)
    assert report["receipts"] == 1, "only the empty-store line counts, as the default store"
    assert _rows(report)[key]["shown"] == 1
    assert _report(tmp_path, store="other")["receipts"] == 1


def test_a_line_before_since_is_not_counted(tmp_path: Path) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    _shard(tmp_path, [_line(_ts(8), lessons=[key]), _line(_ts(18), lessons=[key])])

    report = _report(tmp_path, since=datetime(2026, 11, 1, 12, tzinfo=timezone.utc))
    assert (report["receipts"], _rows(report)[key]["shown"]) == (1, 1)
    assert report["first_receipt"] == f"{DAY}T18:00:00+00:00"


def test_no_receipts_folder_and_no_store_file(tmp_path: Path) -> None:
    report = _report(tmp_path)
    text = _module().render_text(report)
    assert (report["receipts"], report["lessons"]) == (0, [])
    assert not (tmp_path / "m.db").exists(), "a read never creates the store file"
    assert text == [NOTHING_NAMED]


def test_render_lists_taught_first_and_stops_at_limit(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    _shard(tmp_path, [_line(_ts(8), lessons=[keys["taught"][0]])])

    text = _module().render_text(_report(tmp_path), limit=3)
    listed = [line for line in text if line.startswith("  lesson.")]
    assert [line.split()[1] for line in listed] == ["taught", "inferred", "inferred"]
    assert keys["taught"][0] not in "\n".join(listed)
    assert "In no recorded prompt, 3 of 5:" in text
    assert text[-1].startswith("Prompt receipts cover dashboard turns only")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    register_memory_parser(parser.add_subparsers(dest="command"))
    return parser


def _parse(*argv: str) -> argparse.Namespace:
    try:
        return _parser().parse_args(["memory", "shown", *argv])
    except SystemExit:
        pytest.fail("the parser does not accept `memory shown`")


def test_cli_prints_the_report_for_the_default_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    args = _parse("--json", "--limit", "5")
    path = owned_store_path("default")
    assert path is not None
    keys = _write_store(path)
    line = _line(_ts(8), lessons=[keys["taught"][0], keys["inferred"][0]])
    _shard(tmp_path, [line], sub="usage/injections")

    cm._memory_cmd(args)
    data = json.loads(capsys.readouterr().out)
    assert (data["store"], data["receipts"]) == ("default", 1)
    assert data["totals"]["taught"] == {"stored": 2, "shown": 1, "retaught": 0}
    assert data["totals"]["inferred"] == {"stored": 2, "shown": 1, "retaught": 0}
    assert data["totals"]["finding"] == {"stored": 2, "shown": 0, "retaught": 0}

    cm._memory_cmd(_parse("--limit", "1"))
    assert "In no recorded prompt, 1 of 4:" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _parser().parse_args(["memory", "shown", "--limit", "0"])


def _at(hour: int) -> datetime:
    return datetime(2026, 11, 1, hour, tzinfo=timezone.utc)


def _recall(hour: int, ids: list[str], store: str = "default") -> dict:
    line = ir.build_outcome_line(
        ir.RECALL, session_key="s1", store=store, ids=ids, lessons=len(ids), now=_at(hour)
    )
    assert line is not None
    return line


def _list_line(text: list[str], key: str) -> str:
    return next(line for line in text if line.startswith(f"  {key}  "))


RECALL_FOOTER = (
    "'recalled Nx' marks a lesson no recorded prompt carried that N memory_recall receipts name. "
    "A receipt names lessons the recall ranked, not the ones its reply held, so it is not proof "
    "that the lesson reached the agent or was used. Those receipts are written only while a "
    "memory stage is on and never for an incognito chat. With no --since, every retained recall "
    "receipt is counted, also one older than the date in the first line."
)


def test_a_never_shown_lesson_a_recall_receipt_names_is_marked(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    heard, plain, seen = keys["taught"][1], keys["inferred"][0], keys["taught"][0]
    _shard(tmp_path, [_line(_ts(8), lessons=[seen]), _recall(6, [heard])])

    report = _report(tmp_path)
    rows = _rows(report)
    assert (rows[heard]["shown"], rows[heard]["retaught"], rows[heard]["last_shown"]) == (
        0,
        0,
        None,
    )
    assert (rows[heard]["recalled"], rows[plain]["recalled"]) == (1, 0)
    assert (report["receipts"], report["first_receipt"]) == (1, f"{DAY}T08:00:00+00:00")

    text = _module().render_text(report)
    never = text.index("In no recorded prompt, 5 of 5:")
    marked = _list_line(text, heard)
    created = rows[heard]["created_at"][:10]
    assert marked == f"  {heard}  taught    {created}  recalled 1x  {RULES['taught'][1]}"
    assert "recalled" not in _list_line(text, plain)
    assert [line for line in text[:never] if "recalled" in line] == []
    assert text[-1] == RECALL_FOOTER
    assert text[-2].startswith("Prompt receipts cover dashboard turns only")


def test_two_recall_lines_for_one_lesson_read_recalled_2x(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    heard, seen = keys["inferred"][1], keys["taught"][0]
    _shard(tmp_path, [_recall(11, [heard]), _line(_ts(8), lessons=[seen]), _recall(9, [heard])])

    row = _rows(_report(tmp_path))[heard]
    assert row["recalled"] == 2
    assert _list_line(_module().render_text(_report(tmp_path)), heard).count("recalled 2x") == 1


def test_a_shown_and_recalled_lesson_carries_its_count_in_json_only(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    both, seen = keys["taught"][0], keys["taught"][1]
    _shard(tmp_path, [_line(_ts(8), lessons=[both]), _recall(9, [both]), _recall(10, [both])])

    report = _report(tmp_path)
    row = _rows(report)[both]
    assert (row["shown"], row["recalled"]) == (1, 2)
    assert row["retaught"] == 0 and report["receipts"] == 1
    text = _module().render_text(report)
    assert not [line for line in text if "recalled" in line], "a shown lesson is not marked"
    assert text[-1].startswith("Prompt receipts cover dashboard turns only")
    assert seen in "\n".join(text)


def test_a_recall_line_adds_no_total_and_leaves_the_table_as_it_was(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    shard = [_line(_ts(8), lessons=[keys["taught"][0]]), _line(_ts(9), lessons=[keys["taught"][0]])]
    _shard(tmp_path, shard)
    before = _module().render_text(_report(tmp_path))
    _shard(tmp_path, shard + [_recall(7, [keys["taught"][1], keys["finding"][0]])])
    report = _report(tmp_path)
    after = _module().render_text(report)

    assert all(set(total) == {"stored", "shown", "retaught"} for total in report["totals"].values())
    assert after[:5] == before[:5], "the title and the table do not move"
    assert (report["receipts"], report["first_receipt"]) == (2, f"{DAY}T08:00:00+00:00")
    assert len(after) == len(before) + 1, "only the footer sentence is added"
    rows = _rows(report)
    assert [rows[k]["recalled"] for k in (keys["taught"][1], keys["finding"][0])] == [1, 1]


def test_control_without_a_recall_line_prints_no_marker_and_no_footer(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    _shard(tmp_path, [_line(_ts(8), lessons=[keys["taught"][0]])])

    report = _report(tmp_path)
    assert {r["recalled"] for r in report["lessons"]} == {0}
    text = _module().render_text(report)
    assert not [line for line in text if "recalled" in line]
    assert text[-1].startswith("Prompt receipts cover dashboard turns only")


def test_a_recall_line_outside_the_window_or_the_store_is_not_counted(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    early, inside, other = keys["taught"][0], keys["taught"][1], keys["inferred"][0]
    lines = [
        _line(_ts(13), lessons=[keys["finding"][0]]),
        _recall(8, [early, inside]),
        _recall(14, [inside]),
        _recall(15, [other], store="other"),
    ]
    _shard(tmp_path, lines)

    report = _report(tmp_path, since=_at(12))
    rows = _rows(report)
    assert [rows[k]["recalled"] for k in (early, inside, other)] == [0, 1, 0]
    text = _module().render_text(report)
    assert "recalled 1x" in _list_line(text, inside)
    assert "recalled" not in _list_line(text, early)
    assert _rows(_report(tmp_path, store="other"))[other]["recalled"] == 1


def test_a_recall_line_naming_a_lesson_the_store_lacks_adds_no_row(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    gone = _lesson_key("retire the old pager rota")
    seen = keys["taught"][0]
    _shard(tmp_path, [_line(_ts(8), lessons=[seen]), _recall(9, [gone, "lesson.unknown"])])

    report = _report(tmp_path)
    assert len(report["lessons"]) == 6 and gone not in _rows(report)
    assert "lesson.unknown" not in _rows(report)
    assert report["receipts"] == 1
    assert not [line for line in _module().render_text(report) if "recalled" in line]


def test_a_malformed_recall_field_names_nothing(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    one = keys["taught"][1]
    odd: list[object] = [
        _line(_ts(8), lessons=[keys["taught"][0]], recall="text"),
        _line(_ts(9), recall={"ids": one}),
        _line(_ts(10), recall={"mode": "trace"}),
        _line(_ts(11), recall={"ids": [7, None, ["x"], one]}),
        _line(_ts(12), recall={"ids": {keys["taught"][0]: 1}}),
    ]
    _shard(tmp_path, odd)

    rows = _rows(_report(tmp_path))
    assert rows[one]["recalled"] == 1
    assert sum(r["recalled"] for r in rows.values()) == 1


def test_the_recall_sentence_prints_only_beside_a_listed_marker(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    heard = keys["finding"][0]
    _shard(tmp_path, [_line(_ts(8), lessons=[keys["taught"][0]]), _recall(9, [heard])])

    report = _report(tmp_path)
    listed = _module().render_text(report)
    assert listed.count(RECALL_FOOTER) == 1 and listed[-1] == RECALL_FOOTER
    cut = _module().render_text(report, limit=2)
    assert "In no recorded prompt, 2 of 5:" in cut
    assert not [line for line in cut if "recalled" in line], "a marker past the limit is not listed"
    assert cut[-1].startswith("Prompt receipts cover dashboard turns only")


def test_a_recall_only_window_prints_the_one_line_and_counts_the_recall(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    _shard(tmp_path, [_recall(9, [keys["taught"][0]])])

    report = _report(tmp_path)
    text = _module().render_text(report)
    assert text == [NOTHING_NAMED]
    assert (report["receipts"], report["first_receipt"]) == (0, None)
    assert _rows(report)[keys["taught"][0]]["recalled"] == 1


def test_recalls_are_counted_by_the_same_counter_as_prompt_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = _write_store(tmp_path / "m.db")
    heard = keys["taught"][1]
    _shard(tmp_path, [_line(_ts(8), lessons=[keys["taught"][0]]), _recall(9, [heard])])
    module = _module()
    seen: list[set[str]] = []

    def stand_in(found: dict, names: set[str], at: datetime) -> None:
        seen.append(set(names))
        for name in names:
            found[name] = (41, at)

    monkeypatch.setattr(module, "_count", stand_in)
    rows = _rows(_report(tmp_path))
    assert rows[heard]["recalled"] == 41 and rows[heard]["shown"] == 0
    assert {heard} in seen


def test_cli_json_carries_the_recalled_key_on_every_lesson_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = owned_store_path("default")
    assert path is not None
    keys = _write_store(path)
    both, heard = keys["taught"][0], keys["inferred"][0]
    lines = [_line(_ts(8), lessons=[both]), _recall(9, [both, heard])]
    _shard(tmp_path, lines, sub="usage/injections")

    cm._memory_cmd(_parse("--json"))
    rows = {row["key"]: row for row in json.loads(capsys.readouterr().out)["lessons"]}
    assert len(rows) == 6 and all("recalled" in r for r in rows.values())
    assert (rows[both]["shown"], rows[both]["recalled"]) == (1, 1)
    assert (rows[heard]["shown"], rows[heard]["recalled"]) == (0, 1)
    assert rows[keys["finding"][0]]["recalled"] == 0

    cm._memory_cmd(_parse())
    out = capsys.readouterr().out.splitlines()
    assert "recalled 1x" in _list_line(out, heard) and "recalled" not in _list_line(
        out, keys["finding"][0]
    )


LEFT_OUT_FOOTER = (
    "'Left out' reads the count each of those receipt lines carries of the lessons its block did "
    "not hold: standing rules over the block's size budget, findings over theirs or all of them "
    "when the block withheld them as unrelated to the request. A line carries a count and no key, "
    "so a lesson listed here was not necessarily among them."
)
NONE_LEFT_OUT = {"rules": {"lines": 0, "most": 0}, "findings": {"lines": 0, "most": 0}}


def _prompt(hour: int, rules: list[str], rules_out: int = 0, findings_out: int = 0) -> dict:
    """A prompt line as the product builds it from a block's record of kept rows and a count."""
    receipts = {
        ir.LESSONS: {"ids": rules, "omitted": rules_out},
        ir.FINDINGS: {"ids": [], "omitted": findings_out},
    }
    line = ir.build_line(
        receipts,
        session_key="chat-1",
        turn_index=0,
        user_msg_id="m1",
        model="made-up",
        agent="made-up",
        phase="session_start",
        store="default",
        now=_at(hour),
    )
    assert line is not None
    return line


def test_prompt_lines_that_left_lessons_out_are_counted_with_the_largest_count(
    tmp_path: Path,
) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    lines = [
        _prompt(8, [key], rules_out=2, findings_out=5),
        _prompt(9, [key], rules_out=7),
        _prompt(10, [key], rules_out=1),
        _prompt(11, [key]),
    ]
    _shard(tmp_path, lines)

    report = _report(tmp_path)
    assert report["receipts"] == 4
    assert report["left_out"] == {
        "rules": {"lines": 3, "most": 7},
        "findings": {"lines": 1, "most": 5},
    }
    text = _module().render_text(report)
    assert text[5] == (
        "Left out of those prompts' lesson blocks: standing rules in 3 line(s), at most 7 in one; "
        "findings in 1 line(s), at most 5 in one."
    )
    assert text[6] == "In no recorded prompt, 5 of 5:"
    assert text[-1] == LEFT_OUT_FOOTER
    assert text[-2].startswith("Prompt receipts cover dashboard turns only")


@pytest.mark.parametrize(
    ("rules_out", "findings_out", "named", "counts"),
    [
        (2, 0, "standing rules in 1 line(s), at most 2 in one", ((1, 2), (0, 0))),
        (0, 4, "findings in 1 line(s), at most 4 in one", ((0, 0), (1, 4))),
    ],
)
def test_a_kind_no_line_left_out_is_not_named(
    tmp_path: Path, rules_out: int, findings_out: int, named: str, counts: tuple
) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    _shard(tmp_path, [_prompt(8, [key], rules_out=rules_out, findings_out=findings_out)])

    report = _report(tmp_path)
    (rule_lines, rule_most), (finding_lines, finding_most) = counts
    assert report["left_out"] == {
        "rules": {"lines": rule_lines, "most": rule_most},
        "findings": {"lines": finding_lines, "most": finding_most},
    }
    text = _module().render_text(report)
    assert text[5] == f"Left out of those prompts' lesson blocks: {named}."
    assert text.count(LEFT_OUT_FOOTER) == 1


def test_control_where_no_line_left_a_lesson_out_prints_neither_line_nor_sentence(
    tmp_path: Path,
) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    _shard(tmp_path, [_prompt(8, [key]), _line(_ts(9), lessons=[key])])

    report = _report(tmp_path)
    assert (report["receipts"], report["left_out"]) == (2, NONE_LEFT_OUT)
    text = _module().render_text(report)
    assert not [line for line in text if "eft out" in line]
    assert text[5] == "In no recorded prompt, 5 of 5:"
    assert text[-1].startswith("Prompt receipts cover dashboard turns only")


@pytest.mark.parametrize("count", ["3", -2, 0, 2.5, None, [4], {"n": 4}, True, False])
def test_a_count_that_is_not_a_positive_whole_number_is_not_counted(
    tmp_path: Path, count: object
) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    line = _line(_ts(8), lessons=[key], lessons_omitted=count, findings_omitted=count)
    _shard(tmp_path, [line])

    report = _report(tmp_path)
    assert (report["receipts"], report["left_out"]) == (1, NONE_LEFT_OUT)


@pytest.mark.parametrize(("rules_out", "findings_out"), [(3, 6), (0, 6), (3, 0)])
def test_a_line_that_names_no_lesson_is_skipped_with_its_left_out_counts(
    tmp_path: Path, rules_out: int, findings_out: int
) -> None:
    _write_store(tmp_path / "m.db")
    _shard(tmp_path, [_prompt(8, [], rules_out=rules_out, findings_out=findings_out)])

    report = _report(tmp_path)
    assert (report["receipts"], report["first_receipt"]) == (0, None)
    assert report["left_out"] == NONE_LEFT_OUT
    assert _module().render_text(report) == [NOTHING_NAMED]


def test_a_re_teach_line_is_not_read_for_left_out_counts(tmp_path: Path) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    again = ir.build_outcome_line(
        ir.LEARN_ADD, session_key="s1", store="default", ids=[key], now=_at(9)
    )
    assert again is not None
    again.update(lessons_omitted=4, findings_omitted=6)
    _shard(tmp_path, [again])

    report = _report(tmp_path)
    assert (report["receipts"], _rows(report)[key]["retaught"]) == (0, 1)
    assert report["left_out"] == NONE_LEFT_OUT
    assert not [line for line in _module().render_text(report) if "eft out" in line]


class _Unlistable:
    """A receipts folder whose listing fails."""

    def glob(self, pattern: str) -> list[Path]:
        raise OSError("cannot list")


def test_a_receipts_folder_that_cannot_be_listed_reports_no_left_out_count(tmp_path: Path) -> None:
    _write_store(tmp_path / "m.db")

    report = _module().build_report(
        store="default",
        receipt_dir=cast(Path, _Unlistable()),
        db_path=tmp_path / "m.db",
        since=None,
    )
    assert (report["receipts"], report["first_receipt"]) == (0, None)
    assert report["left_out"] == NONE_LEFT_OUT
    assert _module().render_text(report) == [NOTHING_NAMED]


def test_a_left_out_count_outside_the_window_or_the_store_is_not_counted(tmp_path: Path) -> None:
    key = _write_store(tmp_path / "m.db")["taught"][0]
    other = _prompt(13, [key], rules_out=8)
    other["memory_store"] = "other"
    _shard(tmp_path, [_prompt(8, [key], rules_out=9), other, _prompt(14, [key], rules_out=2)])

    assert _report(tmp_path, since=_at(12))["left_out"]["rules"] == {"lines": 1, "most": 2}
    assert _report(tmp_path)["left_out"]["rules"] == {"lines": 2, "most": 9}
    assert _report(tmp_path, store="other")["left_out"]["rules"] == {"lines": 1, "most": 8}


def test_the_left_out_sentence_stands_before_the_recall_sentence(tmp_path: Path) -> None:
    keys = _write_store(tmp_path / "m.db")
    seen, heard = keys["taught"][0], keys["taught"][1]
    _shard(tmp_path, [_prompt(8, [seen], findings_out=2), _recall(9, [heard])])

    text = _module().render_text(_report(tmp_path))
    assert text[-2:] == [LEFT_OUT_FOOTER, RECALL_FOOTER]
    assert text[-3].startswith("Prompt receipts cover dashboard turns only")
    assert text.count(LEFT_OUT_FOOTER) == 1


def test_cli_json_and_text_carry_the_left_out_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = owned_store_path("default")
    assert path is not None
    key = _write_store(path)["taught"][0]
    _shard(tmp_path, [_prompt(8, [key], rules_out=2)], sub="usage/injections")

    cm._memory_cmd(_parse("--json"))
    data = json.loads(capsys.readouterr().out)
    assert data["left_out"] == {
        "rules": {"lines": 1, "most": 2},
        "findings": {"lines": 0, "most": 0},
    }

    cm._memory_cmd(_parse())
    out = capsys.readouterr().out.splitlines()
    assert out[5] == (
        "Left out of those prompts' lesson blocks: standing rules in 1 line(s), at most 2 in one."
    )


def test_cli_text_and_json_count_nothing_for_prompts_that_name_no_lesson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    path = owned_store_path("default")
    assert path is not None
    _write_store(path)
    lines = [_prompt(8, [], findings_out=6), _prompt(9, [], findings_out=6)]
    _shard(tmp_path, lines, sub="usage/injections")

    cm._memory_cmd(_parse("--json"))
    data = json.loads(capsys.readouterr().out)
    assert (data["receipts"], data["first_receipt"], data["left_out"]) == (0, None, NONE_LEFT_OUT)

    cm._memory_cmd(_parse())
    assert capsys.readouterr().out.splitlines() == [NOTHING_NAMED]


def test_a_re_teach_of_a_lesson_the_store_lacks_prints_the_one_line(tmp_path: Path) -> None:
    _write_store(tmp_path / "m.db")
    gone = ir.build_outcome_line(
        ir.LEARN_ADD, session_key="s1", store="default", ids=["lesson.gone"], now=_at(9)
    )
    assert gone is not None
    _shard(tmp_path, [gone])

    report = _report(tmp_path)
    assert (report["receipts"], report["first_receipt"]) == (0, _at(9).isoformat())
    assert _module().render_text(report) == [NOTHING_NAMED]
