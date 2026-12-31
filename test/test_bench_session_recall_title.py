"""The recall harness scores a session on its content, never on its gold label.

``_write_sessions`` gives every transcript an explicit title so that the listing does
not title it from its first message. Search matches a title like content, so the
title must hold nothing a query needle can match: no word of the session's id (the
label the queries name), no word of the harness's own, and no mark a query may
carry, such as the middle dot of a transliterated name.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.eval.bench.session_recall import (
    SessionGoldenSet,
    format_session_report,
    run_session_recall,
)


def _session(session_id: str, age_days: int, text: str) -> dict:
    return {
        "id": session_id,
        "age_days": age_days,
        "messages": [{"role": "user", "content": text}],
    }


def _query(query_id: str, query_class: str, query: str, gold: list[str]) -> dict:
    return {
        "id": query_id,
        "class": query_class,
        "query": query,
        "gold_session_ids": gold,
    }


def _golden(tmp_path: Path, raw: dict) -> SessionGoldenSet:
    path = tmp_path / "golden.json"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return SessionGoldenSet.from_json(path)


def _descriptive_ids(*queries: dict) -> dict:
    # Descriptive ids, as a hand-written set names its sessions; none of the words
    # of an id occurs in any session's text.
    return {
        "name": "descriptive-ids",
        "sessions": [
            _session(
                "redis-timeout",
                1,
                "the cache client gives up after two seconds under load",
            ),
            _session("flaky-ci", 2, "the integration suite fails on the build server only"),
            _session("lunch", 3, "where should we eat on friday"),
        ],
        "queries": list(queries),
    }


def _ranked(tmp_path: Path, raw: dict) -> dict[str, tuple[str, ...]]:
    report = run_session_recall(_golden(tmp_path, raw))
    return {r.query_id: r.ranked_session_ids for r in report.results}


def test_a_query_word_found_only_in_the_gold_id_is_a_miss(tmp_path: Path) -> None:
    raw = _descriptive_ids(
        _query("q-redis", "paraphrase", "redis timeout", ["redis-timeout"]),
        _query("q-ci", "paraphrase", "flaky ci", ["flaky-ci"]),
    )
    report = run_session_recall(_golden(tmp_path, raw))

    assert {r.query_id: r.ranked_session_ids for r in report.results} == {
        "q-redis": (),
        "q-ci": (),
    }
    assert report.by_class(1)["paraphrase"]["recall_any"] == 0.0


def test_a_no_answer_query_is_not_matched_by_the_harness_title(tmp_path: Path) -> None:
    raw = _descriptive_ids(
        _query("q-none", "no_answer", "session", []),
        # One content word, one id word and the harness's own word.
        _query("q-mixed", "no_answer", "friday lunch session", []),
        _query("q-friday", "short", "friday", ["lunch"]),
    )
    report = run_session_recall(_golden(tmp_path, raw))

    assert {r.query_id: r.ranked_session_ids for r in report.results} == {
        "q-none": (),
        "q-mixed": (),
        "q-friday": ("lunch",),
    }
    assert "queries with rows: 0" in format_session_report(report)


def test_a_query_carrying_a_middle_dot_matches_no_title(tmp_path: Path) -> None:
    # A transliterated name is written with a middle dot; the transcript has none.
    raw = {
        "name": "middle-dot",
        "sessions": [
            _session("books", 1, "列夫托尔斯泰 wrote long novels"),
            _session("lunch", 2, "where should we eat on friday"),
        ],
        "queries": [
            _query("q-name", "no_answer", "列夫·托尔斯泰", []),
            _query("q-dot", "no_answer", "\u00b7", []),
            _query("q-novels", "short", "novels", ["books"]),
        ],
    }

    assert _ranked(tmp_path, raw) == {"q-name": (), "q-dot": (), "q-novels": ("books",)}


def test_ids_sharing_a_word_rank_on_content_alone(tmp_path: Path) -> None:
    raw = {
        "name": "shared-words",
        "sessions": [
            _session("redis-timeout", 1, "the cache client gives up after two seconds"),
            _session("redis-cache", 2, "we moved the redis cluster to three shards"),
        ],
        "queries": [_query("q-redis", "short", "redis", ["redis-cache"])],
    }

    assert _ranked(tmp_path, raw) == {"q-redis": ("redis-cache",)}


def test_content_matches_are_still_found(tmp_path: Path) -> None:
    """The kind the fix leaves alone: a query whose words are in the transcript."""
    raw = _descriptive_ids(
        _query("q-cache", "literal", "cache client", ["redis-timeout"]),
        _query("q-friday", "short", "friday", ["lunch"]),
    )

    assert _ranked(tmp_path, raw) == {"q-cache": ("redis-timeout",), "q-friday": ("lunch",)}
