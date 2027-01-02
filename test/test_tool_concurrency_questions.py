"""What the tool concurrency bench asks and counts besides time
(test/perf/tool_concurrency/bench.py and bench_agent.py)."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sqlite3
import sys
from types import ModuleType, SimpleNamespace

import pytest
from source_corpus import repo_root

from kiro_crew.memory_schema import CREW_SCHEMA_SQL, KIND_DIRECTIVE
from kiro_crew.testing.ids import UNALLOCATABLE_PID

HERE = repo_root() / "test" / "perf" / "tool_concurrency"


def _load(name: str) -> ModuleType:
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    spec = importlib.util.spec_from_file_location(f"tool_concurrency_{name}", HERE / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bench() -> ModuleType:
    return _load("bench")


@pytest.fixture(scope="module")
def agent() -> ModuleType:
    return _load("bench_agent")


def test_every_call_of_a_run_asks_a_question_no_earlier_call_asked(
    bench, agent, tmp_path, monkeypatch
):
    """Over a whole run of one tool, warm-up included: the real ``_measure`` picks each
    round's first question, and the agent reads each call's question from the spec
    fields ``_round`` writes for it."""
    asked: list[str] = []

    def spy(client, slots, tool, shape, level, work, tag, first=0):
        callers, calls = (level, 1) if shape == "per-session" else (1, level)
        for caller in range(callers):
            spec = {"vary_key": "query", "queries": bench.QUESTIONS, "first": first}
            asked.extend(agent.questions({**spec, "caller": caller, "calls": calls}))
        return [{"ms": 1.0, "ok": True, "reason": ""}]

    monkeypatch.setattr(bench, "_round", spy)
    monkeypatch.setattr(bench, "_recall_children", lambda _pid: (0, 0.0))
    # Windows has no load average.
    monkeypatch.setattr(bench.os, "getloadavg", lambda: (0.0, 0.0, 0.0), raising=False)
    monkeypatch.setattr(bench, "_gateway_answered", lambda _log: 0)
    # No gateway here, so no chat history index to wait for.
    monkeypatch.setattr(bench, "await_history_indexed", lambda _sessions: 0.0)
    args = SimpleNamespace(index_mode="off", shapes="per-session,one-server", rounds=5)
    gateway = SimpleNamespace(proc=SimpleNamespace(pid=UNALLOCATABLE_PID), home=tmp_path)
    report: dict = {"rows": []}
    bench._measure(None, [], "local_knowledge_search", args, [1, 5, 20], tmp_path, report, gateway)
    assert len(set(bench.QUESTIONS)) == len(bench.QUESTIONS) == 400
    assert len(asked) == 20 + 20 + 25 + 100 + 25 + 100
    assert len(set(asked)) == len(asked)
    assert all(row["keyword_only"] == 0 for row in report["rows"])

    # Only the knowledge search says when it answered from keywords alone.
    report = {"rows": []}
    bench._measure(None, [], "search_chat_history", args, [1], tmp_path, report, gateway)
    assert report["rows"] and all("keyword_only" not in row for row in report["rows"])


def _answer(text: str) -> dict:
    return {"result": {"content": [{"type": "text", "text": text}]}}


def test_a_search_is_keyword_only_only_when_the_tool_says_so(agent):
    note = " (vector path unavailable; keyword results only)"
    assert agent.keyword_only(_answer("Knowledge Library (reference):" + note + "\n1. hit"))
    assert agent.keyword_only(_answer("No relevant knowledge found." + note))
    assert not agent.keyword_only(_answer("Knowledge Library (reference):\n1. says" + note))
    assert not agent.keyword_only(_answer("hit one"))
    assert not agent.keyword_only({"error": {"message": "keyword results only"}})
    assert not agent.keyword_only(None)


def test_a_recall_is_words_only_when_its_notice_says_so(agent):
    def recall(*cosines, notice=None) -> dict:
        rows = [{"retrieval": {"cosine": value}} for value in cosines]
        payload: dict = {"retrieval": {"facts": rows[:1], "episodes": rows[1:]}}
        if notice is not None:
            payload["recall_notice"] = notice
        return _answer(json.dumps(payload))

    def flags(words_only, estimate, empty) -> dict:
        return {"words_only": words_only, "words_only_est": estimate, "recall_empty": empty}

    notice = agent.WORDS_ONLY_NOTICE
    # The notice counts with or without rows, and beside another notice.
    assert agent.recall_words_only(recall(notice=notice)) == flags(True, False, True)
    assert agent.recall_words_only(recall(None, notice="Provider. " + notice)) == flags(
        True, True, False
    )
    # No notice: rows without a cosine are only the estimate for an older target.
    assert agent.recall_words_only(recall(None, None)) == flags(False, True, False)
    assert agent.recall_words_only(recall(None, 0.61)) == flags(False, False, False)
    assert agent.recall_words_only(recall()) == flags(False, False, True)
    assert agent.recall_words_only(_answer("Knowledge Library (reference):")) == {}
    assert agent.recall_words_only(None) == {}


def test_a_recall_counts_a_first_try_timeout_however_it_ended(agent):
    answered = {"retrieval": {"facts": [], "episodes": []}}
    # Answered on the second ask, timed out on both, a mode's text reply, an old tool.
    assert agent.recall_first_try_timeout(_answer(json.dumps({**answered, "asked_twice": True})))
    assert agent.recall_first_try_timeout(_answer(json.dumps({"error": "timed out twice: busy"})))
    assert agent.recall_first_try_timeout(_answer("Error: Memory recall timed out twice.\nTook"))
    twice = agent.ASKED_TWICE
    assert agent.recall_first_try_timeout(_answer(f"No stored memory.\nTook 9.4 s.\n{twice}"))
    # The second ask ended in another error: the first still timed out.
    assert agent.recall_first_try_timeout(
        _answer(f"Error: store unavailable\nTook 9.6 s.\n{twice}")
    )
    assert agent.recall_first_try_timeout(
        _answer(json.dumps({"error": "store unavailable", "asked_twice": True}))
    )
    assert not agent.recall_first_try_timeout(_answer("No stored memory.\nTook 0.4 s."))
    assert agent.recall_first_try_timeout(
        _answer(json.dumps({"error": "Memory recall timed out."}))
    )
    assert not agent.recall_first_try_timeout(_answer(json.dumps(answered)))
    assert not agent.recall_first_try_timeout(_answer(json.dumps({"error": "reads are off"})))
    assert not agent.recall_first_try_timeout(None)


def test_the_bench_reads_the_line_the_tool_writes(agent):
    from kiro_crew.mcp_tools import learn

    assert agent.ASKED_TWICE == getattr(learn, "ASKED_TWICE", None)


def test_a_write_names_its_round_and_a_search_keeps_its_question(bench):
    assert bench._tagged(bench.TOOLS["learn_add"], "learn_add-per-session-20-3")["rule"] == (
        "bench rule [learn_add-per-session-20-3]"
    )
    assert bench._tagged(bench.TOOLS["memory_recall"], "memory_recall-per-session-20-3") == (
        bench.TOOLS["memory_recall"]["arguments"]
    )


def _store(path, rows) -> None:
    """A member store with the real schema; *rows* go in as directives."""
    path.parent.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.executescript(CREW_SCHEMA_SQL)
        conn.executemany(
            "INSERT INTO memory_items (id, kind, key, text, value_json, embedding, is_deleted,"
            " source, created_at, updated_at) VALUES (?, ?, ?, '', ?, ?, ?, 'bench', '', '')",
            [(key, KIND_DIRECTIVE, key, value, vector, gone) for key, value, vector, gone in rows],
        )
        conn.commit()


def test_saves_without_a_vector_are_counted_per_level_across_stores(bench, tmp_path):
    level = "[learn_add-per-session-20-"
    stores = tmp_path / "run#1 %20"  # URI characters in the path still name the file
    _store(
        stores / "member-a" / "memory.db",
        [
            ("lesson.1", '{"rule": "bench rule [learn_add-per-session-20-0]"}', None, 0),
            ("lesson.2", '{"rule": "bench rule [learn_add-per-session-20-1]"}', b"v", 0),
            ("lesson.3", '{"rule": "bench rule [learn_add-per-session-20-2]"}', None, 1),
            ("lesson.4", '{"rule": "bench rule [learn_add-per-session-5-0]"}', None, 0),
            ("fact.5", '{"rule": "bench rule [learn_add-per-session-20-0]"}', None, 0),
        ],
    )
    _store(
        stores / "default" / "memory.db",
        [("lesson.6", '{"rule": "bench rule [learn_add-per-session-20-4]"}', None, 0)],
    )
    # lesson.3 was retired by a later round and still counts.
    assert bench.saved_without_vector(stores, level) == 3
    assert sorted(p.name for p in tmp_path.iterdir()) == [stores.name]
