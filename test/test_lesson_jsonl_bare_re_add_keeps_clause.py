"""Without vector memory, a preference re-add with no NOT-clause keeps a stored one's.

The JSONL lesson store replaces each stored preference that shares half the keywords
of a new one (newest wins). A re-add with no NOT-clause therefore dropped the clause
the stored lesson carried. These tests pin the vector store's ``stored_clause_kept``
rule in this store too: the write is declined and deletes nothing, ``POST
/api/lessons`` names the kept lesson, and the newest-wins cases outside the rule still
replace.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from body_stream_helpers import attach_body

from kiro_crew.history import ConversationLog
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.lesson_validation import LESSON_APPLIES_ALWAYS, LESSON_APPLIES_ON_TOPIC

STORED = "Reply to the user in British English"
CLAUSE = "American spellings such as color"
# 4 of its 5 keywords are STORED's 4, so the 50% keyword rule matches.
RE_ADD = "Always reply to the user in British English spelling"
# A stored preference with no clause that RE_ADD also matches.
PLAIN = "Reply to the user in plain British English"


def _lesson(rule: str, negative: str | None = None, applies: str | None = None) -> Lesson:
    return Lesson(
        ts="2026-01-01T00:00:00+00:00",
        rule=rule,
        category="preference",
        negative=negative,
        applies=applies,
    )


@pytest.mark.asyncio
async def test_the_route_keeps_the_clause_and_names_the_kept_lesson(tmp_path):
    from kiro_crew.dashboard.handlers import cron

    store = LessonStore(base_dir=tmp_path)
    assert store.save_or_enrich(_lesson(STORED, CLAUSE)) == "inserted"
    state = MagicMock()
    state.conversation_log = ConversationLog()
    state._background_tasks = set()
    state.lessons = store
    request = MagicMock()
    request.app = {"state": state}
    request.headers = {"X-Session-Key": "dashboard:ui"}
    attach_body(request, {"rule": RE_ADD, "category": "preference"})
    with (
        patch.object(cron, "_get_memory", return_value=MagicMock(vector_store=None)),
        patch.object(cron, "_is_restricted_session", return_value=False),
        patch.object(cron, "_sel"),
    ):
        body = json.loads((await cron.api_lessons_create(request)).text)
    assert body == {
        "ok": False,
        "outcome": "deduped",
        "reason": "stored_clause_kept",
        "superseded": [],
        "winner": f"{STORED} \u2014 NOT: {CLAUSE}",
        "winner_repo_scope": "",
    }
    assert [(le.rule, le.negative) for le in store.load_all()] == [(STORED, CLAUSE)]


def test_a_match_on_a_bare_and_a_clause_lesson_deletes_neither(tmp_path):
    store = LessonStore(base_dir=tmp_path)
    # ``save`` never replaces, so both overlapping rows are seeded as stored.
    store.save(_lesson(PLAIN))
    store.save(_lesson(STORED, CLAUSE))
    replaced: list[str] = []
    kept: list[Lesson] = []
    outcome = store.save_or_enrich(_lesson(RE_ADD), superseded_out=replaced, kept_out=kept)
    assert outcome == "deduped"
    assert replaced == []
    assert [le.rule for le in kept] == [STORED]
    assert [(le.rule, le.negative) for le in store.load_all()] == [
        (PLAIN, None),
        (STORED, CLAUSE),
    ]


@pytest.mark.parametrize(
    ("stored_applies", "negative", "applies"),
    [
        # A re-add that carries its own clause.
        (None, "spellings from any other locale", None),
        # A standing write over a finding.
        (LESSON_APPLIES_ON_TOPIC, None, LESSON_APPLIES_ALWAYS),
    ],
)
def test_newest_still_wins_outside_the_rule(tmp_path, stored_applies, negative, applies):
    store = LessonStore(base_dir=tmp_path)
    store.save(_lesson(STORED, CLAUSE, stored_applies))
    replaced: list[str] = []
    kept: list[Lesson] = []
    outcome = store.save_or_enrich(
        _lesson(RE_ADD, negative, applies), superseded_out=replaced, kept_out=kept
    )
    assert outcome == "inserted"
    assert replaced == [STORED]
    assert kept == []
    assert [le.rule for le in store.load_all()] == [RE_ADD]


@pytest.mark.parametrize(
    ("stored", "repo_scope", "re_add"),
    [
        # A model pin: volatile text never reaches a prompt.
        ("Always use gpt-5.6-sol for cron summaries", None, "Always write cron summaries"),
        # "/" is no admissible scope, yet canonicalises to the unscoped key.
        (STORED, "/", RE_ADD),
    ],
)
def test_a_clause_row_that_never_reaches_a_prompt_is_replaced(tmp_path, stored, repo_scope, re_add):
    store = LessonStore(base_dir=tmp_path)
    row = {
        "ts": "2026-01-01T00:00:00+00:00",
        "rule": stored,
        "category": "preference",
        "negative": CLAUSE,
        "repo_scope": repo_scope,
    }
    # ``save`` refuses volatile text and canonicalises the scope, so write the legacy row.
    store.path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    replaced: list[str] = []
    kept: list[Lesson] = []
    outcome = store.save_or_enrich(_lesson(re_add), superseded_out=replaced, kept_out=kept)
    assert outcome == "inserted"
    assert kept == []
    assert replaced == [stored]
    assert [le.rule for le in store.load_all()] == [re_add]
