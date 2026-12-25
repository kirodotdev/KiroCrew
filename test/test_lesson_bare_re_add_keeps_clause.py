"""A person's re-add with no NOT-clause leaves their own lesson that has one in place.

``write_lesson``'s keyword-overlap and containment rules cannot tell a restatement
from a correction, and replacing the stored row drops guidance the re-add never
mentioned. So a ``user_explicit`` write with no clause that shares half the keywords
of a ``user_explicit`` row with one, or contains that row's rule without adding a
significant word, is declined as ``deduped`` / ``stored_clause_kept``, and the
``learn add`` CLI and the ``learn_add`` tool say that lesson was kept.

A re-add with its own clause, a row of another source and a standing re-add over an
``on_topic`` row still retire the row (newest wins), as pinned below. A containing
rule that adds a word and a cosine match also keep newest-wins, and an ``on_topic``
re-add over a standing or unstated row is stored beside it (``tier_permissions``).
"""

from __future__ import annotations

import argparse
import json
from contextlib import closing
from unittest.mock import MagicMock, patch

import pytest
from lesson_write_outcome_helpers import _rule_of, _store

from kiro_crew.vector_memory import LessonWriteOutcome

CLAUSE = "committing straight to main"
RE_ADD = "always run the formatter before you commit"
REWORDED = "Always run the formatter before committing"


@pytest.mark.parametrize(
    "stored",
    [REWORDED, "Run the formatter before you commit"],
    ids=["keyword-overlap", "contained-without-a-new-word"],
)
def test_a_bare_re_add_is_declined_and_names_the_kept_lesson(tmp_path, stored):
    store = _store(tmp_path)
    try:
        store.write_lesson(stored, "tool", CLAUSE)
        result = store.write_lesson(RE_ADD, "tool")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "stored_clause_kept"
        assert result.winner == f"{stored} \u2014 NOT: {CLAUSE}"
        assert result.superseded == ()
        rows = store.get_lessons()
        assert [_rule_of(row) for row in rows] == [stored]
        assert json.loads(rows[0]["value_json"])["negative"] == CLAUSE
    finally:
        store.close()


@pytest.mark.parametrize(
    "stored_by, re_add",
    [
        ({}, {"negative": "pushing unformatted code"}),
        ({"source": "consolidation"}, {}),
        ({"applies": "on_topic"}, {}),
    ],
    ids=["re-add-carries-a-clause", "row-not-the-persons", "row-is-a-finding"],
)
def test_newest_still_wins_outside_that_case(tmp_path, stored_by, re_add):
    store = _store(tmp_path)
    try:
        store.write_lesson(REWORDED, "tool", CLAUSE, **stored_by)
        result = store.write_lesson(RE_ADD, "tool", **re_add)
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert result.superseded == (f"{REWORDED} \u2014 NOT: {CLAUSE}",)
        assert [_rule_of(row) for row in store.get_lessons()] == [RE_ADD]
    finally:
        store.close()


def test_learn_add_says_the_persons_lesson_was_kept(tmp_path, capsys):
    from kiro_crew import cli_commands
    from kiro_crew.cloud import aws

    store = _store(tmp_path)
    store.write_lesson(REWORDED, "tool", CLAUSE)
    jsonl = MagicMock()
    args = argparse.Namespace(learn_action="add", rule=RE_ADD, category="tool", negative=None)
    with (
        closing(store),
        patch.object(cli_commands, "VectorMemoryStore", return_value=store),
        patch.object(cli_commands, "LessonStore", return_value=jsonl),
        patch.object(cli_commands.KiroCrewConfig, "load", return_value=MagicMock()),
        # A person's own terminal: an agent-session caller is written as another source.
        patch.object(aws, "_in_agent_session", return_value=False),
    ):
        cli_commands._learn(args)
    jsonl.save_or_enrich.assert_not_called()
    out = capsys.readouterr().out
    assert out.splitlines()[0] == (
        "Not saved: a stored lesson with a NOT-clause overlaps this one and was kept "
        "(stored_clause_kept); `learn list` shows it"
    )
    # A re-add with a clause retires every lesson the keyword rule matches, a
    # delete-then-add can meet another overlapping lesson's decline, and the Memory
    # page's Edit of a string-backed lesson replaces its whole value: none is advised.
    for advice in (
        "own --negative",
        "its own negative",
        "delete",
        "learn remove",
        "Edit",
        "Forget",
        "Memory page",
    ):
        assert advice not in out
    assert "REMOVED" not in out


def test_the_learn_add_tool_names_the_lesson_kept():
    from kiro_crew.mcp_tools import learn

    winner = f"{REWORDED} \u2014 NOT: {CLAUSE}"
    reply = {
        "ok": False,
        "outcome": "deduped",
        "reason": "stored_clause_kept",
        "winner": winner,
        "winner_repo_scope": "",
    }
    with (
        patch.object(learn.mcp_core, "_post", return_value=reply),
        patch.object(learn.mcp_core, "_resolve_session_key", return_value="dashboard:ui"),
        patch.object(learn.mcp_core, "_vet_memory_writes_governance", return_value=None),
    ):
        text = learn.learn_add("learn_add", {"rule": RE_ADD, "category": "tool"})
    assert "NOT saved" in text
    assert f"The stored lesson that was kept: {winner}" in text
    assert (
        "A stored lesson with a NOT-clause overlaps it and was kept, NOT-clause "
        "included. Tell the user it was kept. Do not remove or replace it on their "
        "behalf." in text
    )
    assert "user's own" not in text
    for advice in (
        "own --negative",
        "its own negative",
        "delete",
        "learn_remove",
        "Edit",
        "Forget",
        "Memory page",
    ):
        assert advice not in text


def test_a_bare_rule_over_two_clause_lessons_keeps_both(tmp_path):
    # 3 of the bare rule's 6 keywords match each stored rule (the 50% keyword rule),
    # so a re-add with a clause would retire both and the decline names only one.
    stored = {
        "Format the Python source": "the vendored files",
        "Lint the TypeScript code": "the generated files",
    }
    store = _store(tmp_path)
    try:
        for rule, clause in stored.items():
            store.write_lesson(rule, "tool", clause)
        result = store.write_lesson("Format Python source and lint TypeScript code", "tool")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "stored_clause_kept"
        assert result.superseded == ()
        live = {
            _rule_of(row): json.loads(row["value_json"])["negative"] for row in store.get_lessons()
        }
        assert live == stored
    finally:
        store.close()
