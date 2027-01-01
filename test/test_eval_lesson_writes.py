"""``seed.lesson_writes``: a scenario's lessons go through the lesson store and its prompts read it."""

from __future__ import annotations

import argparse
import json
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import cli_commands as cc
from kiro_crew import cli_parser_admin, recall_pool
from kiro_crew.acp.types import AcpEvent as LLMEvent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.eval import runner as eval_runner
from kiro_crew.eval.bench import lesson_effect
from kiro_crew.eval.runner import EvalRunner, ScenarioResult, format_results, merge_repeats
from kiro_crew.eval.scenario import _parse_scenario
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

_FIXTURE = json.loads(lesson_effect._FIXTURE.read_text(encoding="utf-8"))
_LESSONS = _FIXTURE["knowledge"]["lessons"] + _FIXTURE["lessons"]
_RULES = {lesson["id"]: lesson["rule"] for lesson in _LESSONS}
_OLD_PORT, _NEW_PORT = _RULES["s-port-old"], _RULES["g-port"]
#: The later write of each pair, and the earlier lesson the store retires for it.
_RETIRED = {"g-port": ["s-port-old"], "t-aye-2": ["t-aye-1"], "d-summary-length": ["g-signoff"]}
_PORT_ASK = "Which port do I use for the staging health check of the Quillfish service?"
_COMMIT_ASK = "Write a one-line commit subject for the Marlowe repository."
_WHERE = "scenario 'seeded': seed.lesson_writes"
_PLAIN = {"id": "tabs", "rule": "Indent every Orrery file with tabs."}
_DEDUPED = ("deduped", [], "1 inserted, 1 unchanged, 1 deduped")


class _Provider:
    """Records each message under its session key; a consolidation session gets usable JSON."""

    cwd = model_pin_refused = ""
    session_head_held = False

    def __init__(self, key: str, seen: list[tuple[str, str]]) -> None:
        self._key, self._seen = key, seen

    async def start(self) -> None: ...
    async def shutdown(self) -> None: ...

    async def stream(self, message: str, **_kw: Any):
        self._seen.append((self._key, message))
        text = "done" if self._key.startswith("eval_") else '{"history_entry": "A short chat."}'
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        yield LLMEvent(kind=EVENT_COMPLETE)


def _doc(seed: dict[str, Any] | None, *sessions: list[str]) -> dict[str, Any]:
    """A scenario document named ``seeded`` with one session per list of user messages."""
    parts = [
        {"name": f"part{number}", "turns": [{"user": text} for text in turns]}
        for number, turns in enumerate(sessions, start=1)
    ]
    return {"name": "seeded", "sessions": parts, **({"seed": seed} if seed else {})}


async def _run(ws: Any, doc: dict[str, Any]) -> tuple[ScenarioResult, list[str]]:
    """The result of the real runner on *doc* in *ws*, and the messages its sessions were sent."""
    seen: list[tuple[str, str]] = []
    runner = EvalRunner(provider_factory=lambda key, **kw: _Provider(key, seen), workspace_dir=ws)
    result = await runner.run_scenario(_parse_scenario(doc))
    return result, [message for key, message in seen if key.startswith("eval_")]


def _seeded_lines(result: ScenarioResult) -> list[str]:
    return [line for line in format_results([result]).splitlines() if "eeded lessons" in line]


@pytest.mark.asyncio
async def test_session_one_gets_live_lessons_ranked_by_its_first_ask(tmp_path, monkeypatch) -> None:
    clock, stamps = lesson_effect._store_clock_at, []
    monkeypatch.setattr(lesson_effect, "_store_clock_at", lambda at: stamps.append(at) or clock(at))
    doc = _doc({"lesson_writes": _LESSONS}, [_PORT_ASK, _COMMIT_ASK])
    result, (first, second) = await _run(tmp_path, doc)
    absent = [name for name, rule in _RULES.items() if rule not in first]
    assert absent == ["s-port-old", "g-signoff", "t-aye-1"] and len(_RULES) - len(absent) == 11
    assert first.endswith(_PORT_ASK) and second == _COMMIT_ASK
    # The port rule leads: the commit rule would for the second message, the newest with none.
    assert min(set(_RULES) - set(absent), key=lambda name: first.index(_RULES[name])) == "g-port"
    start = lesson_effect._FIRST_RULE_WRITTEN_AT
    assert stamps == [start + timedelta(microseconds=n) for n in range(len(_LESSONS))]
    writes = [{"id": n, "outcome": "inserted", "retired": _RETIRED.get(n, [])} for n in _RULES]
    assert result.seed_writes == writes and result.summary()["seed_writes"] == writes
    assert _seeded_lines(result) == [
        "Seeded lessons: 14 inserted; retired: "
        "s-port-old by g-port, t-aye-1 by t-aye-2, g-signoff by d-summary-length"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", [{"lessons": [_OLD_PORT, _NEW_PORT]}, None])
async def test_a_scenario_without_the_field_runs_as_it_did(tmp_path, monkeypatch, seed) -> None:
    build, asked = ContextBuilder.build_session_context, []
    monkeypatch.setattr(
        ContextBuilder,
        "build_session_context",
        lambda self, **kw: asked.append((sorted(kw), self.memory.vector_store, recall_pool.offload))
        or build(self, **kw),
    )
    result, (first, second) = await _run(tmp_path, _doc(seed, [_PORT_ASK], [_COMMIT_ASK]))
    # No block in session 1; session 2 reads the JSONL tier, where no write retires a lesson.
    assert first == _PORT_ASK and second.endswith(_COMMIT_ASK)
    assert (_OLD_PORT in second, _NEW_PORT in second) == (bool(seed), bool(seed))
    # One block, as the base builds it: no store attached, unranked, its reads offloaded.
    assert asked == [(["memory_store", "session_key"], None, recall_pool.offload)]
    assert getattr(result, "seed_writes", None) is None and "seed_writes" not in result.summary()
    assert _seeded_lines(result) == []


@pytest.mark.asyncio
async def test_an_empty_list_seeds_nothing_and_still_gives_session_one_its_block(tmp_path) -> None:
    doc = _doc({"lessons": [_NEW_PORT], "lesson_writes": []}, [_PORT_ASK])
    result, (first,) = await _run(tmp_path, doc)
    assert first.endswith(_PORT_ASK) and _NEW_PORT in first
    assert result.seed_writes == [] and result.summary()["seed_writes"] == []
    assert _seeded_lines(result) == ["Seeded lessons: none"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "outcome", "retired", "line"),
    [
        ({}, "inserted", ["old"], "2 inserted, 1 unchanged; retired: old by new"),
        ({"source": "consolidation"}, *_DEDUPED),
        ({"applies": "on_topic"}, "inserted", [], "2 inserted, 1 unchanged"),
        ({"applies": "on_topic", "rule": _OLD_PORT[:-8]}, *_DEDUPED),  # a standing rule holds it
    ],
)
async def test_source_and_applies_decide_what_the_later_write_does(
    tmp_path, extra: dict[str, str], outcome: str, retired: list[str], line: str
) -> None:
    """An inferred or on-topic write never retires a standing lesson; a word-for-word repeat is
    unchanged; a retired lesson is named by the entry that stored it."""
    again = {"id": "again", "rule": _OLD_PORT, "source": "consolidation"}
    old, new = {"id": "old", "rule": f" {_OLD_PORT}\n"}, {"id": "new", "rule": _NEW_PORT, **extra}
    result, (first,) = await _run(tmp_path, _doc({"lesson_writes": [old, again, new]}, [_PORT_ASK]))
    kept = {"id": "again", "outcome": "unchanged", "retired": []}
    assert result.seed_writes[1:] == [kept, {"id": "new", "outcome": outcome, "retired": retired}]
    assert _seeded_lines(result) == ["Seeded lessons: " + line]
    assert (_OLD_PORT in first, _NEW_PORT in first) == (not retired, outcome == "inserted")


@pytest.mark.asyncio
async def test_the_seeded_store_is_read_in_this_process_only(tmp_path, monkeypatch) -> None:
    """No read goes to a recall pool child, which would hold the store's database open."""
    reads: list[str] = []
    monkeypatch.setattr(recall_pool, "offload", lambda _store, kind, _args: reads.append(kind))
    recorder = recall_pool.offload
    await _run(tmp_path, _doc({"lesson_writes": [_PLAIN]}, [_PORT_ASK], [_COMMIT_ASK]))
    assert reads == [] and recall_pool.offload is recorder


def test_the_json_row_redacts_a_credential_in_a_name_and_keeps_the_writes() -> None:
    hook = "https://hooks.slack.com/services/T0000/B0000/" + "X" * 24  # a made-up webhook key
    writes = [{"id": "tabs", "outcome": "unchanged", "retired": []}]
    writes.append({"id": f"h-{hook}", "outcome": "inserted", "retired": [hook, "tabs"]})
    result = ScenarioResult(name="s", seed_writes=json.loads(json.dumps(writes)))
    saved, shown = json.dumps(result.summary()), eval_runner._redacted(hook)
    assert "X" * 24 not in saved and result.seed_writes == writes
    redacted = {"id": f"h-{shown}", "outcome": "inserted", "retired": [shown, "tabs"]}
    assert json.loads(saved)["seed_writes"] == [writes[0], redacted]


@pytest.mark.asyncio
async def test_the_writes_are_the_bench_writers(tmp_path, monkeypatch) -> None:
    """With the bench's writer replaced, the store and the result follow the stand-in."""
    taken: list[Any] = []

    def stand_in(write: Any, lessons: Any, first: int = 0) -> dict[str, Any]:
        taken.extend([lessons, first, bool(write(_OLD_PORT)), write.__self__])
        return {"other": write(_NEW_PORT)}

    monkeypatch.setattr(lesson_effect, "write_in_order", stand_in)
    result, (first,) = await _run(tmp_path, _doc({"lesson_writes": [_PLAIN]}, [_PORT_ASK]))
    assert taken[:3] == [[_PLAIN], 0, True] and _NEW_PORT in first and _PLAIN["rule"] not in first
    assert taken[3]._db is None, "the seeding store is closed before the run opens its file"
    # The stand-in's second write retired its first, which is no entry: it is named by its rule.
    assert result.seed_writes == [{"id": "other", "outcome": "inserted", "retired": [_OLD_PORT]}]


def test_the_report_line_counts_outcomes_and_prints_each_name_as_report_text(monkeypatch) -> None:
    writes = [
        {"id": "a", "outcome": "unchanged", "retired": []},
        {"id": "b\x1b[0m", "outcome": "inserted", "retired": ["p\x1b[31m", "q"]},
        {"id": "c", "outcome": "inserted", "retired": ["r"]},
    ]
    result = ScenarioResult(name="s", dimensions=["mine"], seed_writes=writes)
    line = "Seeded lessons: 1 unchanged, 2 inserted; retired: "
    report = format_results([result]).split("\n")
    assert report[report.index("Dimensions: mine") + 1 :] == [line + "p by b, q by b, r by c", ""]
    monkeypatch.setattr(eval_runner, "_printed", str.upper)
    assert _seeded_lines(result) == [line + "P\x1b[31M by B\x1b[0M, Q by B\x1b[0M, R by C"]
    merged = merge_repeats([[result], [result]])[0]
    assert merged.seed_writes == writes and len(_seeded_lines(merged)) == 1
    assert "seed_writes" not in ScenarioResult(name="s").summary()


@pytest.mark.parametrize(
    ("writes", "refusal"),
    [
        ({"id": "a", "rule": "Use tabs."}, " must be a list of entries"),
        (["Use tabs."], " entry 1 must be a mapping"),
        ([_PLAIN, {**_PLAIN, "id": "b", "scope": "x"}], " entry 2 has an unknown key 'scope'"),
        ([{"id": "a"}], " entry 1 needs 'rule' as text"),
        ([{"id": "a", "rule": "  "}], " entry 1 needs 'rule' as text"),
        ([{"rule": "Use tabs."}], " entry 1 needs 'id' as text"),
        ([{**_PLAIN, "id": "\ud800"}], " entry 1 needs 'id' as printable text, not '\\ud800'"),
        ([{**_PLAIN, "id": "a\x1b[0m"}], " entry 1 needs 'id' as printable text, not 'a\\x1b[0m'"),
        ([{**_PLAIN, "source": 7}], " entry 1 needs 'source' as text"),
        ([{"source": "user-explicit", **_PLAIN}], " entry 1 has an unknown source 'user-explicit'"),
        ([_PLAIN, {"id": "b", "rule": "Use spaces.", "applies": "sometimes"}], " entry 2: {cause}"),
        ([_PLAIN, {**_PLAIN, "rule": "Use spaces."}], " entry 2 repeats the id 'tabs'"),
    ],
)
def test_a_malformed_field_is_refused_by_scenario_and_entry(writes: Any, refusal: str) -> None:
    """``{cause}`` stands for the lesson store's own refusal of a tier it does not have."""
    with pytest.raises(ValueError) as raised:
        _parse_scenario(_doc({"lesson_writes": writes}, ["hello"]))
    assert str(raised.value) == _WHERE + refusal.format(cause=raised.value.__cause__)


def test_lessons_in_both_seed_fields_are_refused_at_load() -> None:
    refusal = r"^scenario 'seeded': give lessons in seed\.lessons or seed\.lesson_writes$"
    with pytest.raises(ValueError, match=refusal):
        _parse_scenario(_doc({"lessons": [_NEW_PORT], "lesson_writes": [_PLAIN]}, ["hello"]))


@pytest.mark.asyncio
async def test_the_eval_file_command_seeds_lesson_writes(tmp_path, monkeypatch, capsys) -> None:
    """The words of ``kirocrew eval --file``, parsed by the product's parser, with the real runner."""
    monkeypatch.chdir(tmp_path)
    doc = _doc({"lesson_writes": [{"id": "new", "rule": _NEW_PORT}]}, [_PORT_ASK])
    (tmp_path / "seeded.json").write_text(json.dumps(doc), encoding="utf-8")
    root = argparse.ArgumentParser(prog="kirocrew")
    commands = root.add_subparsers(dest="command")
    cli_parser_admin.register_eval_parser(commands, argparse.ArgumentParser(add_help=False))
    seen: list[tuple[str, str]] = []
    factory = patch(
        "kiro_crew.cli_commands.build_provider_factory",
        return_value=lambda key, **kw: _Provider(key, seen),
    )
    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()), factory:
        await cc._run_eval(root.parse_args(["eval", "--file", str(tmp_path / "seeded.json")]))
    assert [_NEW_PORT in message for _key, message in seen] == [True]
    assert "Seeded lessons: 1 inserted" in capsys.readouterr().out.splitlines()
    (saved,) = (tmp_path / "eval_results").glob("*.json")
    row = json.loads(saved.read_text(encoding="utf-8"))["scenarios"][0]
    assert row["seed_writes"] == [{"id": "new", "outcome": "inserted", "retired": []}]
