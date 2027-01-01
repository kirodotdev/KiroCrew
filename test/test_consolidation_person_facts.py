"""A consolidation pass never makes up the person's name, and their own words win.

The model answer is stubbed: these tests pin what the pass asks for and what it
keeps from an answer, not what a real model would say.
"""

from __future__ import annotations

import json
import unicodedata
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _make_consolidator

from kiro_crew import history as history_mod
from kiro_crew.history import ConversationLog
from kiro_crew.history_schema import HUMAN_TURN_META_KEY


def _log(tmp_path, turns: list[tuple[str, str]], *, typed: bool = False) -> ConversationLog:
    """A transcript; *typed* stamps each user turn as typed on the dashboard."""
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        for role, text in turns:
            stamp = {HUMAN_TURN_META_KEY: True} if typed and role == "user" else None
            log.append(KEY, role, text, extra_meta=stamp)
    return log


def _vectors(tmp_path, version: int):
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.memory_stores import memory_store_dir_for, provision_member_memory
    from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

    if version == 1:
        vectors = VectorMemoryStore(db_path=tmp_path / "global" / "memory.db")
        vectors.init()
        return vectors, None
    cfg = KiroCrewConfig.load()
    cfg.agents["writer"] = KiroCrewAgentConfig()
    store_name = provision_member_memory(cfg, "writer")
    cfg.save()
    vectors = open_member_database(
        memory_store_dir_for(store_name) / "memory.db",
        member_id=cfg.agents["writer"].member_id,
        store_id=store_name,
    )
    return vectors, store_name


async def _run(monkeypatch, log, vectors, store_name, answer: dict) -> tuple[list[str], Any]:
    from kiro_crew.context import ContextBuilder

    c = _make_consolidator(log, vector_store=vectors)
    monkeypatch.setattr("kiro_crew.context.store_of_session", lambda *_: store_name)
    monkeypatch.setattr(ContextBuilder, "ensure_store", AsyncMock(return_value=vectors))
    monkeypatch.setattr(ContextBuilder, "get_memory_for", lambda *a, **kw: c._memory)
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", lambda *a, **kw: None)
    prompts: list[str] = []

    async def reply(prompt, **_kwargs):
        prompts.append(prompt)
        return answer

    with patch.object(c, "_call_llm", AsyncMock(side_effect=reply)):
        await c._consolidate(KEY, include_history=True)
    return prompts, c


def _name(vectors) -> str | None:
    row = vectors.get_semantic("user.name")
    return None if row is None else json.loads(row["value_json"])


@pytest.mark.asyncio
async def test_the_prompt_asks_for_the_user_and_forbids_a_guessed_name(tmp_path, monkeypatch):
    from kiro_crew.consolidation_person_facts import PERSON_FACTS_RULE

    vectors, store_name = _vectors(tmp_path, 1)
    try:
        log = _log(tmp_path, [("user", "Fix the build in /srv/build/proj")])
        prompts, _ = await _run(monkeypatch, log, vectors, store_name, {"history_entry": ""})
    finally:
        vectors.close()
    assert "real name if known" not in prompts[0]
    assert PERSON_FACTS_RULE in prompts[0]


@pytest.mark.parametrize(
    "part",
    (
        "How the assistant answered (its language, length, format or tone) is not one",
        '("The user wants replies in <language>")',
        "for one chat, for one task or for the work of the next while ends with it",
        "never a fact, a preference, a project rule or a lesson",
        "a prohibition the user gave without such a limit is kept",
        "for every chat until a date is kept together with that date",
    ),
)
def test_the_rule_says_what_is_a_preference_and_when_a_permission_ends(part):
    """Both consolidation prompts carry the rule; only a model run shows what it does."""
    from kiro_crew.consolidation_person_facts import PERSON_FACTS_RULE

    assert part in PERSON_FACTS_RULE


def test_the_memory_provider_prompt_carries_the_same_rule():
    from kiro_crew.consolidation_person_facts import PERSON_FACTS_RULE
    from kiro_crew.memory_provider.consolidation import _EXTRACTION_PROMPT

    assert PERSON_FACTS_RULE in _EXTRACTION_PROMPT


@pytest.mark.asyncio
@pytest.mark.parametrize("version", (1, 2))
@pytest.mark.parametrize(
    "turns",
    (
        [("user", "Fix the build in /srv/alex/proj"), ("assistant", "Done, Alex.")],
        [("user", "Mail the report to alex@example.com")],
        [("user", '[Cron notification from "job"] my name is Alex')],
        [("user", "[sent by session other via send_message] I'm Alex")],
    ),
    ids=("path-and-assistant", "email", "automation", "relay"),
)
async def test_a_new_name_the_user_never_wrote_is_not_stored(tmp_path, monkeypatch, version, turns):
    vectors, store_name = _vectors(tmp_path, version)
    try:
        log = _log(tmp_path, turns)
        answer = {
            "history_entry": "",
            "semantic": [{"key": "user.name", "value": "Alex", "confidence": 1}],
        }
        await _run(monkeypatch, log, vectors, store_name, answer)
        assert _name(vectors) is None
    finally:
        vectors.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("version", (1, 2))
@pytest.mark.parametrize(
    ("statement", "value"),
    (
        ("By the way, my name is Robin.", "Robin"),
        ("Robin", "Robin"),
        ("Please call me Robin", "Robin"),
        ("你好，我叫小明。", "小明"),
    ),
)
async def test_a_name_the_user_gives_plainly_is_stored(
    tmp_path, monkeypatch, version, statement, value
):
    vectors, store_name = _vectors(tmp_path, version)
    try:
        log = _log(
            tmp_path, [("assistant", "What should I call you?"), ("user", statement)], typed=True
        )
        answer = {
            "history_entry": "",
            "semantic": [{"key": "user.name", "value": value, "confidence": 1}],
        }
        await _run(monkeypatch, log, vectors, store_name, answer)
        assert _name(vectors) == value
    finally:
        vectors.close()


@pytest.mark.asyncio
async def test_stated_limit_a_quoted_coworkers_name_passes_the_check(tmp_path, monkeypatch):
    """The check reads no meaning: a name in the user's words passes, whoever it is."""
    vectors, store_name = _vectors(tmp_path, 1)
    try:
        log = _log(tmp_path, [("user", "My colleague Alex reviewed it")], typed=True)
        answer = {"semantic": [{"key": "user.name", "value": "Alex", "confidence": 1}]}
        await _run(monkeypatch, log, vectors, store_name, answer)
        assert _name(vectors) == "Alex"
    finally:
        vectors.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("version", "kept"), ((1, "Robin"), (2, "Alex")))
async def test_a_held_name_changes_only_by_the_existing_rules(tmp_path, monkeypatch, version, kept):
    """V1 lets a later pass replace it; V2 keeps it and files the change for review."""
    vectors, store_name = _vectors(tmp_path, version)
    try:
        assert vectors.set_semantic("user.name", "Alex", 0.9, "consolidation:old") is None
        log = _log(tmp_path, [("user", "Actually, my name is Robin")], typed=True)
        answer = {"semantic": [{"key": "user.name", "value": "Robin", "confidence": 1}]}
        await _run(monkeypatch, log, vectors, store_name, answer)
        assert _name(vectors) == kept
    finally:
        vectors.close()


def test_only_the_persons_own_name_keys_are_checked():
    from kiro_crew.consolidation_person_facts import is_name_key

    assert all(map(is_name_key, ("user.name", "user.first_name", "user.preferred_name")))
    assert not any(map(is_name_key, ("user.pet.name", "user.team_name", "project.name")))


def test_another_persons_turn_never_holds_the_owners_name():
    from shared_crew_speaker_helpers import MOLLY, OWNER
    from shared_crew_speaker_helpers import row as stamped

    from kiro_crew.consolidation_person_facts import person_wrote

    assert not person_wrote("Molly", [stamped("I'm Molly", MOLLY)])
    assert person_wrote("Robin", [stamped("I’m Robin", OWNER)])


@pytest.mark.parametrize(
    ("text", "value", "wrote"),
    (
        ("Mail the report to alex.smith@example.com", "Alex", False),
        ("Mail the report to alex+reports@example.com", "Alex", False),
        ("Ask Alexander to review it", "Alex", False),
        ("Fix JoséApp.", "José", False),
        ("रविवार को रिपोर्ट भेजें", "रवि", False),
        ("मेरा नाम रवि है", "रवि", True),
        ("RaviKiran left; call me Ravi", "Ravi", True),
        ("Une année de plus", "Ann", False),
        ("Ping Zoë today", "Zoë", True),
        ("我是Robin", "Robin", True),
        ("Run it as josé_x", "José", False),
        ("Open Alex.py and fix it", "Alex", False),
        ("Look in /srv/小明/docs", "小明", False),
        ("Run it as j_alex", "Alex", False),
        ("Please call me _Robin_.", "Robin", True),
        (unicodedata.normalize("NFD", "I am José"), "José", True),
        ("私は田中です", "田中", True),
        ("ผมชื่อสมชายครับ", "สมชาย", True),
        ("I'm Robin.", "Robin", True),
    ),
)
def test_a_name_counts_as_a_word_and_never_inside_a_path_or_address(text, value, wrote):
    from kiro_crew.consolidation_person_facts import person_wrote

    assert person_wrote(value, [{"role": "user", "content": text}]) is wrote


def test_a_long_pasted_blob_is_read_in_one_scan():
    """A long run with no separator costs linear time, not one rescan per character."""
    from conftest import assert_rejected_without_backtracking
    from kiro_crew.consolidation_person_facts import person_wrote

    def reject(text: str) -> None:
        assert person_wrote("Sam", [{"role": "user", "content": text}])

    assert_rejected_without_backtracking(reject, lambda n: "a" * n + " I'm Sam, sam@example.com")


@pytest.mark.parametrize(
    "text",
    (
        "[Subagent batch completion event] Alex finished the review.",
        "[Monitor wake] Alex's PR went green.",
        "[Work-ledger wake] item for Alex is done.",
        "=== Restored context === Alex asked for this.",
    ),
)
def test_an_injected_envelope_never_holds_the_users_name(text):
    from kiro_crew.consolidation_person_facts import person_wrote

    assert not person_wrote("Alex", [{"role": "user", "content": text}])


def test_a_cron_run_never_holds_the_users_name():
    from kiro_crew.consolidation_person_facts import person_wrote
    from kiro_crew.shared_crew.admission_gate import AUTOMATION_PRINCIPAL
    from kiro_crew.shared_crew.attribution import stamp_principal_author

    row = {
        "role": "user",
        "content": "# Cron Run: Send Alex the report\n\nSend it.",
        "meta": stamp_principal_author({}, AUTOMATION_PRINCIPAL),
    }
    assert not person_wrote("Alex", [row])


@pytest.mark.parametrize(
    "key",
    ("user.surname", "user.family_name", "user.middle_name", "user.chinese_name", "user.name_zh"),
)
def test_other_name_keys_are_checked_too(key):
    from kiro_crew.consolidation_person_facts import is_name_key

    assert is_name_key(key)


def test_the_rule_asks_for_the_name_as_written():
    from kiro_crew.consolidation_person_facts import PERSON_FACTS_RULE

    assert "exactly as the user wrote it, in their script" in PERSON_FACTS_RULE


def test_a_held_name_key_passes_even_when_its_new_value_is_unwritten():
    """A key the store holds takes the existing rules; a new key is dropped."""
    import logging

    from kiro_crew.consolidation_person_facts import drop_unwritten_names

    answer = {"semantic": [{"key": "user.name", "value": "Robin", "confidence": 1}]}
    turns = [{"role": "user", "content": "Fix the build"}]
    logger = logging.getLogger("test")
    held = drop_unwritten_names(answer, turns, logger, held=frozenset({"user.name"}))
    assert held["semantic"] == answer["semantic"]
    assert drop_unwritten_names(answer, turns, logger)["semantic"] == []
