"""The one-time migration of a chat's text pins to pins of memory records.

Pinned: an exact match pins the existing record; a near match does too and says so;
two equal candidates are left for review; no match saves a fact under a key derived
from the text; only included entries are acted on; a second run does nothing; no
existing memory changes; the newest old state row wins; a rotated archive is read
when the live transcript holds none; empty entries and non-persistent chats skip.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from kiro_crew import pinned_memory as pm
from kiro_crew import pinned_memory_migration as mig
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import transcript_stem
from kiro_crew.memory_provider.resolver import BUILTIN_ROUTE
from kiro_crew.vector_memory import VectorMemoryStore

_KEY = "dashboard:tab-1"


def _state_row(entries: list[tuple[str, str]]) -> dict:
    return {
        "kind": mig.OLD_KIND,
        "state": {
            "entries": [{"id": i, "text": t, "added_at": 0.0} for i, t in entries],
            "next_id": len(entries) + 1,
        },
    }


@pytest.fixture
def chat(tmp_path, monkeypatch):
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.append(_KEY, "user", "hi")
    store = VectorMemoryStore(db_path=tmp_path / "memory.db")
    store.init()
    # An ordinary Global chat: no execution record, Crew's own memory.
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    monkeypatch.setattr(
        "kiro_crew.memory_provider.chokepoints.session_route",
        lambda store, key: BUILTIN_ROUTE,
    )
    # The store the chat's binding names: Global, served by this test's store.
    stores = {"": store}
    monkeypatch.setattr(pm, "_vectors_for", stores.get)

    def _pins(*entries: tuple[str, str]) -> None:
        log.append(
            _KEY, "notice", "Pinned memory added", cls="msg", extra_meta=_state_row(list(entries))
        )

    try:
        yield SimpleNamespace(log=log, store=store, pins=_pins, root=tmp_path / "sessions")
    finally:
        store.close()


def _lesson(store, rule: str) -> str:
    return store.write_lesson(rule, "knowledge", None, "user_explicit").key


def _plan(chat):
    return {row.id: row for row in mig.plan(_KEY, log=chat.log)}


def _apply(chat, rows, include):
    return {o.id: o for o in mig.apply(_KEY, list(rows.values()), include=include, log=chat.log)}


def _snapshot(store) -> dict:
    semantic = {
        r[0]: tuple(r[1:])
        for r in store.db.execute(
            "SELECT key, value_json, is_deleted, updated_at FROM semantic_memory"
        )
    }
    episodes = {
        r[0]: tuple(r[1:])
        for r in store.db.execute("SELECT id, text, is_deleted FROM episodic_memories")
    }
    meta = {
        r[0]: r[1]
        for r in store.db.execute("SELECT record_id, content_hash FROM memory_record_meta")
    }
    return {"semantic": semantic, "episodes": episodes, "meta": meta}


def test_an_exact_match_pins_the_existing_record(chat):
    key = _lesson(chat.store, "Always run the tests before you push.")
    chat.pins(("m1", '- "always run the tests  before you push"'))
    rows = _plan(chat)
    assert (rows["m1"].action, rows["m1"].match, rows["m1"].record_id) == (
        mig.PIN_EXISTING,
        mig.EXACT,
        key,
    )
    assert _apply(chat, rows, {"m1"})["m1"].outcome == "pinned"
    assert [p.ref for p in pm.load(_KEY, chat.log).pins] == [("directive", key)]


def test_a_near_match_pins_the_existing_record_and_says_near(chat):
    rule = "Never push to the main branch without a review from one of the maintainers"
    key = _lesson(chat.store, rule)
    chat.pins(("m1", rule.replace("one of the", "one of our")))
    row = _plan(chat)["m1"]
    assert (row.action, row.match, row.record_id) == (mig.PIN_EXISTING, mig.NEAR, key)
    assert mig.NEAR_RATIO <= row.ratio < 1.0
    assert "near" in mig.format_plan([row])


def test_two_equal_candidates_are_left_for_review(chat):
    text = "Reply in Chinese for the rest of this chat, always"
    assert chat.store.set_semantic("user.lang", text, 1.0, "user_explicit") is None
    assert chat.store.write_episodic(text, source="user_explicit")
    chat.pins(("m1", text))
    rows = _plan(chat)
    assert rows["m1"].action == mig.REVIEW
    assert {c.kind for c in rows["m1"].candidates} == {"fact", "episode"}
    before = _snapshot(chat.store)
    assert _apply(chat, rows, {"m1"})["m1"].outcome == "not_applied"
    assert _snapshot(chat.store) == before and pm.load(_KEY, chat.log).pins == ()


def test_no_match_saves_a_fact_under_a_key_from_the_text(chat):
    text = "The staging cluster for this project is staging-2"
    chat.pins(("m1", text))
    row = _plan(chat)["m1"]
    expected = "user.pinned_" + hashlib.sha256(mig.normalize(text).encode()).hexdigest()[:12]
    assert (row.action, row.record_id) == (mig.SAVE_NEW, expected)
    assert mig.new_key(f"  {text}. ") == expected
    assert _apply(chat, {"m1": row}, {"m1"})["m1"].outcome == "pinned"
    assert json.loads(chat.store.get_semantic(expected)["value_json"]) == text
    assert pm.read_record(chat.store, "fact", expected).live


def test_only_included_entries_are_acted_on(chat):
    chat.pins(("m1", "The staging cluster is staging-2"), ("m2", "The prod cluster is prod-7"))
    rows = _plan(chat)
    out = _apply(chat, rows, {"m1"})
    assert set(out) == {"m1"}
    metadata = chat.log.get_metadata(_KEY)
    assert set(mig.receipts_of(metadata)) == {"m1"}
    assert chat.store.get_semantic(rows["m2"].record_id) is None


def test_an_entry_past_the_header_limit_saves_and_pins_nothing(chat, monkeypatch):
    chat.pins(("m1", "The staging cluster is staging-2"), ("m2", "The prod cluster is prod-7"))
    rows = _plan(chat)
    metadata = chat.log.get_metadata(_KEY)
    # Room for one pin and its receipt, not two.
    one = pm.Pins("", (pm.Pin("fact", "x" * 256, "x" * 64, 1.0),))
    room = pm._line_bytes(
        metadata, {pm.FIELD: one.to_json(), mig.RECEIPTS_FIELD: {"m1": "x" * 300}}
    )
    monkeypatch.setattr(pm, "HEADER_MAX_BYTES", room + 40)
    before = _snapshot(chat.store)
    out = _apply(chat, rows, {"m1", "m2"})
    assert out["m1"].outcome == "pinned" and out["m2"].outcome == "refused"
    assert [p.id for p in pm.load(_KEY, chat.log).pins] == [rows["m1"].record_id]
    assert set(mig.receipts_of(chat.log.get_metadata(_KEY))) == {"m1"}
    # No fact was written for the entry that could not be pinned.
    assert chat.store.get_semantic(rows["m2"].record_id) is None
    assert set(_snapshot(chat.store)["semantic"]) - set(before["semantic"]) == {
        rows["m1"].record_id
    }


def test_a_second_run_does_nothing(chat):
    chat.pins(("m1", "The staging cluster is staging-2"))
    rows = _plan(chat)
    _apply(chat, rows, {"m1"})
    pins, before = pm.load(_KEY, chat.log), _snapshot(chat.store)
    again = _apply(chat, _plan(chat), {"m1"})
    assert again["m1"].outcome == "done_before"
    assert pm.load(_KEY, chat.log) == pins and _snapshot(chat.store) == before


def test_nothing_existing_is_changed(chat):
    _lesson(chat.store, "Always run the tests before you push.")
    _lesson(chat.store, "Use tabs, never spaces, in the Makefile")
    chat.store.set_semantic("user.name", "Ray", 1.0, "user_explicit")
    chat.store.write_episodic("We shipped the pinned memory preview off by default.", source="x")
    chat.pins(
        ("m1", "always run the tests before you push"),
        ("m2", "The staging cluster is staging-2"),
        ("m3", "Ray"),
    )
    before = _snapshot(chat.store)
    rows = _plan(chat)
    _apply(chat, rows, {"m1", "m2", "m3"})
    after = _snapshot(chat.store)
    new = {rows["m2"].record_id, "key:" + rows["m2"].record_id}
    assert {k: v for k, v in after["semantic"].items() if k not in new} == before["semantic"]
    assert after["episodes"] == before["episodes"]
    assert {k: v for k, v in after["meta"].items() if k not in new} == before["meta"]


def test_the_newest_state_row_wins(chat):
    chat.pins(("m1", "old text"))
    chat.pins(("m1", "new text"), ("m2", "second"))
    assert [(r.id, r.text) for r in mig.plan(_KEY, log=chat.log)] == [
        ("m1", "new text"),
        ("m2", "second"),
    ]


def test_a_rotated_archive_is_read_when_the_live_transcript_has_none(chat):
    header = {"_type": "archive", "reason": "rotate", "archived_at": "2026-01-01", "count": 1}
    row = {"role": "notice", "content": "x", "meta": _state_row([("m1", "archived text")])}
    path = chat.root / "archive" / f"{transcript_stem(_KEY)}__20260101-000000.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in (header, row)), encoding="utf-8")
    assert [(r.id, r.text) for r in mig.plan(_KEY, log=chat.log)] == [("m1", "archived text")]


def test_empty_entries_and_private_chats_skip(chat, monkeypatch):
    chat.pins(("m1", '  "" '), ("m2", "The staging cluster is staging-2"))
    rows = _plan(chat)
    assert rows["m1"].action == mig.SKIP and rows["m2"].action == mig.SAVE_NEW
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key: SimpleNamespace(store=SimpleNamespace(legacy_name=""), memory_mode="incognito"),
    )
    assert {r.action for r in _plan(chat).values()} == {mig.SKIP}
    assert _apply(chat, rows, {"m2"})["m2"].outcome == "refused"
    assert chat.store.get_semantic(rows["m2"].record_id) is None


def test_the_store_is_the_one_the_chat_binding_names(chat, monkeypatch):
    """A bot's chat matches and saves in the bot's store, never in Global."""
    bot = VectorMemoryStore(db_path=chat.root.parent / "bot.db")
    bot.init()
    try:
        _lesson(chat.store, "Run the tests before you push")
        monkeypatch.setattr(
            "kiro_crew.execution_context.read_session_execution",
            lambda key: SimpleNamespace(
                store=SimpleNamespace(legacy_name="member-alice"), memory_mode="persistent"
            ),
        )
        monkeypatch.setattr(pm, "_vectors_for", {"": chat.store, "member-alice": bot}.get)
        chat.pins(("m1", "Run the tests before you push"))
        rows = _plan(chat)
        assert rows["m1"].action == mig.SAVE_NEW
        assert _apply(chat, rows, {"m1"})["m1"].outcome == "pinned"
        assert bot.get_semantic(rows["m1"].record_id) is not None
        assert chat.store.get_semantic(rows["m1"].record_id) is None
        assert pm.load(_KEY, chat.log).store == "member-alice"
    finally:
        bot.close()


def test_writes_turned_off_save_nothing(chat, monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.memory.writes_enabled = False
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    chat.pins(("m1", "The staging cluster is staging-2"))
    rows = _plan(chat)
    assert rows["m1"].action == mig.SAVE_NEW
    outcome = _apply(chat, rows, {"m1"})["m1"]
    assert outcome.outcome == "refused" and "memory.writes_enabled" in outcome.detail
    assert chat.store.get_semantic(rows["m1"].record_id) is None
    assert pm.load(_KEY, chat.log).pins == ()
