"""``memory.lesson_topic_index``: an index of the rules the rule block left out.

Pinned: ``off`` and ``shadow`` render the same bytes, and only ``shadow`` records
the index ``enforce`` would add; ``enforce`` adds exactly that many characters
after the omission line and keeps the same rules; nothing is computed when no
rule was left out. Grouping uses stored vectors, else the stored category, drops
one-rule topics to the "more" line and stays under its cap. The receipt keeps only
ids, counts and hashed tags, and the shadow report scores a same-session recall
of an indexed rule as a miss.
"""

from __future__ import annotations

import json
import math
import struct
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew import injection_receipts as ir
from kiro_crew import memory_lesson_topic_index as ti
from kiro_crew.config.memory_sections import lesson_topic_index_mode_from
from kiro_crew.config.section_builders import _build_memory_config
from kiro_crew.recall_pool import lessons_args
from kiro_crew.vector_memory import VectorMemoryStore

_DIM = 4
STAGE = ir.LESSON_TOPIC_INDEX

GIT = [
    "Never force push a shared git branch",
    "Rebase the git branch on main before a push",
    "Check git status before a git push",
    "Sign every git commit before you push",
    "Keep each git push to one branch",
    "Fetch git main before you rebase a branch",
]
DEPLOY = [
    "Deploy the gateway only after the canary passes",
    "Roll back a gateway deploy when the canary fails",
    "Watch the canary alarms during a gateway deploy",
    "Write the gateway deploy plan before the canary",
]


def _vec(angle: float) -> bytes:
    return struct.pack(f"{_DIM}f", math.cos(angle), math.sin(angle), 0.0, 0.0)


@pytest.fixture
def store(tmp_path):
    opened = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=_DIM)
    opened.init()
    opened.reconcile_embedding_space("test-space")
    try:
        yield opened
    finally:
        opened.close()


def _put(store, rule: str, blob: bytes | None) -> str:
    store.write_lesson(rule, category="tool", source="consolidation", applies="always")
    row = next(r for r in store.get_lessons() if json.loads(r["value_json"])["rule"] == rule)
    with store._db_lock:
        store.db.execute(
            f"UPDATE {store._sem_rel} SET embedding = ? WHERE key = ?{store._sem_guard}",
            (blob, row["key"]),
        )
        store.db.commit()
    return row["key"]


def _fill(store) -> None:
    for i, rule in enumerate(GIT):
        _put(store, rule, _vec(0.01 * i))
    for i, rule in enumerate(DEPLOY):
        _put(store, rule, _vec(math.pi / 2 + 0.01 * i))


def _block(
    store, mode: str | None, *, budget: int = 400, hard_cap: int = 99_000
) -> tuple[str, dict]:
    kwargs = {} if mode is None else {"lesson_topic_index": mode}
    with ir.collect() as receipts:
        out = store.get_lessons_context(
            "",
            background=True,
            hard_cap=hard_cap,
            directive_budget=budget,
            experience_budget=500,
            **kwargs,
        )
    return out, receipts


class TestTheModes:
    def test_shadow_prompt_is_byte_identical_to_off_and_only_shadow_records(self, store):
        _fill(store)
        default, default_receipts = _block(store, None)
        off, off_receipts = _block(store, "off")
        shadow, shadow_receipts = _block(store, "shadow")
        assert "omitted" in off
        assert default == off == shadow
        assert STAGE not in default_receipts and STAGE not in off_receipts
        stage = shadow_receipts[STAGE]
        assert (stage["mode"], stage["policy"]) == ("shadow", ti.POLICY_VERSION)
        assert stage["would_add"] == [] and stage["would_drop"] == []
        assert stage["chars"] > 0 and stage["topics"]
        for topic in stage["topics"]:
            assert len(topic["members"]) == topic["count"] >= 2
            assert all(len(m) == ti.MEMBER_TAG_CHARS for m in topic["members"])
        # The lesson ids the block kept are the same under both modes.
        assert shadow_receipts[ir.LESSONS] == off_receipts[ir.LESSONS]

    def test_enforce_adds_the_recorded_chars_after_the_omission_line(self, store):
        _fill(store)
        off, off_receipts = _block(store, "off")
        _, shadow_receipts = _block(store, "shadow")
        enforce, enforce_receipts = _block(store, "enforce")
        assert len(enforce) - len(off) == shadow_receipts[STAGE]["chars"]
        assert STAGE not in enforce_receipts
        assert enforce_receipts[ir.LESSONS] == off_receipts[ir.LESSONS]
        head, index = enforce.split(ti.INDEX_HEADER)
        assert off.startswith(head.rstrip("\n"))
        assert "retained rules above" in head
        assert "git" in index and "canary" in index and "memory_recall" in ti.INDEX_HEADER

    def test_the_index_stays_inside_the_lessons_ceiling(self, store):
        _fill(store)
        off, _ = _block(store, "off")
        rules = off.split("[Learned experience")[0]
        # Room for the header and one topic line, not for both topics.
        cap = len(rules) + len(ti.INDEX_HEADER) + 90
        enforce, _ = _block(store, "enforce", hard_cap=cap)
        enforce_rules = enforce.split("[Learned experience")[0]
        assert len(enforce_rules) <= cap
        assert ti.INDEX_HEADER in enforce_rules
        # No room for even the header: the block is today's.
        tight, _ = _block(store, "enforce", hard_cap=len(rules) + 10)
        tight_off, _ = _block(store, "off", hard_cap=len(rules) + 10)
        assert tight == tight_off

    def test_nothing_is_computed_when_no_rule_is_left_out(self, store):
        _fill(store)
        off, _ = _block(store, "off", budget=20_000)
        enforce, receipts = _block(store, "enforce", budget=20_000)
        shadow, shadow_receipts = _block(store, "shadow", budget=20_000)
        assert off == enforce == shadow
        assert STAGE not in receipts and STAGE not in shadow_receipts

    @pytest.mark.parametrize("raw", [None, True, False, "on", "", 1])
    def test_an_unknown_stored_value_reads_as_off(self, raw):
        assert lesson_topic_index_mode_from(raw) == "off"
        assert _build_memory_config({"lesson_topic_index": raw}).lesson_topic_index == "off"

    def test_the_recall_child_gets_the_mode(self, store):
        args = lessons_args(store, "", 0, None, None, True, 0, 0, 0, lesson_topic_index="shadow")
        assert args["lesson_topic_index"] == "shadow"


def _row(key: str, blob: bytes | None, category: str = "tool") -> dict:
    return {"key": key, "value_json": json.dumps({"category": category}), "embedding": blob}


class TestGrouping:
    def test_vectors_then_category_and_singletons_go_to_more(self):
        rows = [
            (_row("lesson.g0", _vec(0.0)), GIT[0]),
            (_row("lesson.g1", _vec(0.05)), GIT[1]),
            (_row("lesson.d0", _vec(math.pi / 2)), DEPLOY[0]),
            (_row("lesson.d1", _vec(math.pi / 2 + 0.05)), DEPLOY[1]),
            (_row("lesson.g2", _vec(0.1)), GIT[2]),
            (_row("lesson.lone", _vec(math.pi)), "Water the office plants on friday"),
            (_row("lesson.n0", None, "preference"), "Reply in short plain sentences"),
            (_row("lesson.n1", None, "preference"), "Reply with one short table"),
        ]
        topics = ti.group(rows, rows, dim=_DIM)
        assert [t.keys for t in topics] == [
            ["lesson.g0", "lesson.g1", "lesson.g2"],
            ["lesson.d0", "lesson.d1"],
            ["lesson.n0", "lesson.n1"],
        ]
        assert "git" in topics[0].label and "reply" in topics[2].label
        assert len(topics[0].label) <= ti.LABEL_WORDS
        text, shown = ti.render(topics, len(rows))
        assert text.startswith(ti.INDEX_HEADER)
        assert text.endswith("- 1 more rules in smaller topics")
        assert shown == topics

    def test_the_index_never_passes_its_cap(self):
        topics = [
            ti.Topic(keys=[f"k{i}a", f"k{i}b"], label=("alpha", "beta", "gamma"))
            for i in range(500)
        ]
        text, shown = ti.render(topics, 1000)
        assert len(text) <= ti.INDEX_CHARS_CAP
        assert 0 < len(shown) < 500
        assert text.endswith(f"- {1000 - 2 * len(shown)} more rules in smaller topics")

    def test_no_topic_renders_nothing(self):
        assert ti.render([], 10) == ("", [])


class TestReceipt:
    def test_the_field_keeps_only_ids_counts_and_tags(self):
        with ir.collect() as sink:
            ir.record_stage(
                STAGE,
                mode="shadow",
                policy=1,
                chars=120,
                topics=[
                    {"id": "abc123", "count": 2, "members": ["abc123", "def456"], "label": "x"},
                    {"id": "", "count": 9, "members": ["zzz"]},
                ],
            )
        line = ir.build_line(
            sink,
            session_key="dashboard:s1",
            turn_index=1,
            user_msg_id="",
            model="m",
            agent="a",
            phase="session_start",
            store="",
        )
        assert line[STAGE]["topics"] == [
            {"id": "abc123", "count": 2, "members": ["abc123", "def456"]}
        ]
        assert line[STAGE]["chars"] == 120


def test_the_report_scores_a_same_session_recall_of_an_indexed_rule(
    tmp_path: Path, monkeypatch, capsys
):
    import argparse

    from kiro_crew import cli_commands_memory as cm

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps({"memory": {"lesson_topic_index": "shadow"}}), encoding="utf-8"
    )
    day = date(2026, 11, 2)
    at = datetime(day.year, day.month, day.day, 9, tzinfo=timezone.utc)
    later = datetime(day.year, day.month, day.day, 11, tzinfo=timezone.utc)
    # The trace version's first outcome line, the day before, opens the window.
    ir.write_line(
        ir.build_outcome_line(
            ir.RECALL, session_key="opener", store="", ids=["project.x"], now=at - timedelta(days=1)
        )
    )
    with ir.collect() as sink:
        ir.record(ir.LESSONS, [{"key": f"lesson.kept{i}"} for i in range(40)])
        ir.record_stage(
            STAGE,
            mode="shadow",
            policy=ti.POLICY_VERSION,
            chars=90,
            topics=ti.receipt_topics(
                [ti.Topic(keys=["lesson.need", "lesson.other"], label=("git",))]
            ),
        )
    ir.write_line(
        ir.build_line(
            sink,
            session_key="dashboard:s1",
            turn_index=1,
            user_msg_id="",
            model="m",
            agent="a",
            phase="session_start",
            store="",
            now=at,
        )
    )
    for session, key in (("dashboard:s1", "lesson.need"), ("dashboard:s2", "lesson.other")):
        ir.write_line(
            ir.build_outcome_line(ir.RECALL, session_key=session, store="", ids=[key], now=later)
        )
    ns = argparse.Namespace(
        mem_action="shadow", shadow_action="report", stage=None, since=None, store=None, json=True
    )
    cm._memory_cmd(ns)
    card = next(c for c in json.loads(capsys.readouterr().out)["stages"] if c["stage"] == STAGE)
    assert (card["mode"], card["days"], card["sessions"], card["base"], card["changed"]) == (
        "shadow",
        1,
        1,
        1,
        2,
    )
    # Only the same session's recall counts.
    assert (card["miss"]["items"], card["miss"]["missed"]) == (2, 1)
    assert card["would_index"] == {
        "starts": 1,
        "topics": 1,
        "rules": 2,
        "chars": 90,
        "recalled": 1,
        "retaught": 0,
    }
    assert card["verdict"] == "wait"
    ns.json, ns.stage = False, STAGE
    cm._memory_cmd(ns)
    assert "would index lesson_topic_index:" in capsys.readouterr().out
