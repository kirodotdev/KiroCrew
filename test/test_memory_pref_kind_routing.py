"""Work status is kept out of ``pref.*`` / ``user.*`` facts by the kind-routing label.

``kiro_crew.memory_pref_kind_routing`` hands consolidation's ``pref.*`` and
``user.*`` items to kind routing's own label call and ``memory.pref_kind_routing``
decides what that changes: nothing under ``off``, a bounded log after the writes
under ``shadow``, and under ``enforce`` one extra prompt line and no ``state`` item
written. A fact saved by the owner and the preferences file are never touched.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import memory_kind_routing as mkr
from kiro_crew import memory_pref_kind_routing as mpk
from kiro_crew.config.section_builders import _build_memory_config
from kiro_crew.history import HistoryConsolidator
from kiro_crew.vector_memory import VectorMemoryStore

_T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
_DAY = "2026-10-01"

STATUS = {"key": "pref.pod_pr_43525_ci_status", "value": "CI round 4 running", "confidence": 0.9}
USER_STATUS = {"key": "user.pr_48051_review_done", "value": "review posted", "confidence": 0.9}
PREF = {"key": "pref.reply_length", "value": "short", "confidence": 0.9}
USER = {"key": "user.role", "value": "maintainer", "confidence": 0.9}
PROJECT = {"key": "project.ci.root_cause", "value": "clock skew", "confidence": 0.9}
PREF_DELETE = {"key": "pref.old_style", "delete": True}
PREFS_FILE = "# User Preferences\n\n- Keeps replies short\n"
CHAT = {"role": "user", "content": "I prefer short replies", "meta": {"human": True}}


def _answer() -> dict:
    return {
        "history_entry": "x",
        "semantic": [dict(STATUS), dict(PREF), dict(PROJECT), dict(USER_STATUS), dict(USER)],
        "episodic": [],
        "preferences_update": PREFS_FILE,
    }


async def _pref_labels(prompt: str) -> dict:
    """A label call that says ``state`` for every key naming a PR, by index."""
    items = json.loads(prompt.split("\nItems: ", 1)[1].split("\n", 1)[0])
    return {"kinds": {str(i["id"]): "state" if "pr_" in i["key"] else "fact" for i in items}}


# the setting


@pytest.mark.parametrize(
    "raw, mode",
    [
        (None, "off"),
        ("off", "off"),
        ("shadow", "shadow"),
        ("enforce", "enforce"),
        ("ENFORCE", "off"),
        ("on", "off"),
        (True, "off"),
        (1, "off"),
    ],
)
def test_the_setting_defaults_to_off_and_unknown_values_read_as_off(raw, mode) -> None:
    section = {} if raw is None else {"pref_kind_routing": raw}
    assert _build_memory_config(section).pref_kind_routing == mode


@pytest.mark.parametrize("mode", ["off", "shadow", "bogus"])
def test_only_enforce_adds_the_prompt_rule(mode) -> None:
    assert mpk.prompt_rule_for(mode) == ""
    assert mpk.prompt_rule_for("enforce") == mpk.PROMPT_RULE


# routing


def test_only_pref_and_user_creates_and_updates_are_routed() -> None:
    answer = _answer()
    answer["semantic"] += [
        dict(PREF_DELETE),
        {"key": "lesson.x", "value": "y"},
        {"key": "pref.Bad Key", "value": "v"},
    ]
    keys = [i["key"] for i in mpk.routed_items(answer)]
    assert keys == [STATUS["key"], PREF["key"], USER_STATUS["key"], USER["key"]]


def test_the_label_call_asks_kind_routings_state_rules_without_its_pref_exemption() -> None:
    prompt = mpk.label_prompt([mkr.KindDecision("pref.x", "fact", "v")])
    assert mkr.WIDER_STATE_RULES in prompt and mkr.MIXED_ITEM_RULE in prompt
    assert mkr._KIND_RULES_TAIL not in prompt
    assert mpk.PREF_TAIL in prompt
    # Kind routing's own call is unchanged.
    assert mkr.label_prompt([]) == mkr.label_prompt([], mkr.ENFORCE_KIND_RULES)
    assert mkr._KIND_RULES_TAIL in mkr.label_prompt([])


@pytest.mark.asyncio
async def test_shadow_hands_back_the_answer_and_enforce_drops_only_state_items() -> None:
    answer = _answer()
    shadow = await mpk.label_pref_kinds(answer, answer, _pref_labels, "shadow")
    assert shadow.result is answer
    assert shadow.state_keys == (STATUS["key"], USER_STATUS["key"])
    assert shadow.kept_keys == (PREF["key"], USER["key"])

    enforce = await mpk.label_pref_kinds(answer, answer, _pref_labels, "enforce")
    assert [i["key"] for i in enforce.result["semantic"]] == [
        PREF["key"],
        PROJECT["key"],
        USER["key"],
    ]
    assert enforce.result["preferences_update"] == PREFS_FILE
    assert answer == _answer(), "the model's answer itself is not changed"


@pytest.mark.asyncio
async def test_a_dropped_item_never_moves_an_unlabelled_one_into_the_write_window() -> None:
    from kiro_crew.vector_memory_constants import _MAX_SEMANTIC_PER_CONSOLIDATION as cap

    semantic = [{"key": f"pref.pr_{n}_status", "value": "CI running"} for n in range(cap + 1)]
    answer = {"semantic": semantic}
    out = await mpk.label_pref_kinds(answer, answer, _pref_labels, "enforce")
    assert len(out.labelled) == cap, "only the writers' window is labelled"
    assert out.result["semantic"] == [], "the item past the window is not promoted into it"


@pytest.mark.asyncio
async def test_without_routed_never_promotes_an_item_past_the_fenced_window() -> None:
    from kiro_crew.vector_memory_constants import _MAX_SEMANTIC_PER_CONSOLIDATION as cap

    kept = dict(PROJECT)
    overflow = dict(kept)
    answer = {
        "semantic": [dict(PREF) for _ in range(cap - 1)] + [kept, overflow],
        "history_entry": "x",
    }
    # Project labelling copies only the routed items inside the original window,
    # and leaves out the one past it, which it never labelled.
    labelled = await mkr.label_enforce_kinds(answer, answer, _pref_labels)
    assert labelled["semantic"][-1] is not kept
    assert all(item is not overflow for item in labelled["semantic"])
    out = mpk.without_routed(labelled, answer)
    assert all(item is not overflow for item in out["semantic"])
    assert out == {"semantic": [{**kept, "kind": "fact"}], "history_entry": "x"}
    assert len(answer["semantic"]) == cap + 1, "the original answer is not mutated"


@pytest.mark.asyncio
async def test_off_asks_nothing() -> None:
    ask = MagicMock()
    answer = _answer()
    out = await mpk.label_pref_kinds(answer, answer, ask, "off")
    assert out.result is answer and not out.loggable
    ask.assert_not_called()


@pytest.mark.asyncio
async def test_an_unusable_label_answer_raises() -> None:
    async def sorry(prompt: str) -> object:
        return "sorry"

    answer = _answer()
    with pytest.raises(mkr.KindLabelUnavailable):
        await mpk.label_pref_kinds(answer, answer, sorry, "enforce")


# the log


def _v1(tmp_path, name: str) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / f"{name}.db", embedding_dim=4)
    store.init()
    return store


def _log(store: VectorMemoryStore) -> dict[str, Any]:
    with store._db_lock:
        rows = store.db.execute(
            "SELECT key, value FROM memory_meta WHERE key GLOB 'memory_pref_kind_log:*'"
        ).fetchall()
    return {str(k): json.loads(v) if str(v)[:1] in "[{" else v for k, v in rows}


def _events(store: VectorMemoryStore) -> list[str]:
    with store._db_lock:
        rows = store.db.execute(
            "SELECT memory_key FROM memory_events WHERE event_type = 'work_state'"
        ).fetchall()
    return [str(r[0]) for r in rows]


@pytest.mark.asyncio
async def test_the_log_counts_by_mode_and_kind_and_keeps_keys_only(tmp_path) -> None:
    for mode in ("shadow", "enforce"):
        store = _v1(tmp_path, mode)
        try:
            answer = _answer()
            routing = await mpk.label_pref_kinds(answer, answer, _pref_labels, mode)
            assert mpk.record_pref_kind_routing(store, routing, now=_T0, session_key="s1")
            log = _log(store)
            assert log[mpk.COUNTS_PREFIX + _DAY] == {
                mode: {"pref": {"facts": 2, "state": 1}, "user": {"facts": 2, "state": 1}}
            }
            text = json.dumps(log)
            for value in ("CI round 4", "review posted", "short", "maintainer"):
                assert value not in text, "keys and counts only, never a value"
            if mode == "shadow":
                ids = [e["key"] for e in log[mpk.IDS_PREFIX + _DAY]]
                assert ids == [STATUS["key"], USER_STATUS["key"]]
                assert _events(store) == []
            else:
                assert not any(k.startswith(mpk.IDS_PREFIX) for k in log)
                assert sorted(_events(store)) == sorted([STATUS["key"], USER_STATUS["key"]])
        finally:
            store.close()


# the pass


async def _run_pass(
    tmp_path, monkeypatch, mode: str, *, kind_routing: str = "off"
) -> dict[str, Any]:
    """One history pass on a real V1 store; returns the prompts and the facts written."""
    from consolidation_lease_helpers import lease_aware_log

    from kiro_crew import executors

    monkeypatch.setattr(mkr, "configured_kind_routing_mode", lambda: kind_routing)
    monkeypatch.setattr(mkr, "_utcnow", lambda: _T0)
    monkeypatch.setattr(mpk, "configured_mode", lambda: mode)
    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = ([CHAT], 1, 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    store = _v1(tmp_path, f"{mode}-{kind_routing}")
    # A fact the owner saved: no consolidation mode may change it.
    store.set_semantic(
        key=STATUS["key"], value="owner-saved", confidence=1.0, source="user_explicit"
    )
    c = HistoryConsolidator(
        log=log, memory=memory, sessions=None, vector_store=store, migrated=True
    )
    prompts: list[str] = []

    async def inline(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    async def fake_llm(prompt: str, **_: object) -> object:
        prompts.append(prompt)
        if len(prompts) == 1:
            return _answer()
        if mpk.PREF_TAIL in prompt:
            return await _pref_labels(prompt)
        return {"kinds": {}}

    monkeypatch.setattr(executors, "run_in_memory_background_pool", inline)
    with patch.object(c, "_call_llm", side_effect=fake_llm):
        await c._consolidate("s1", include_history=True)
    try:
        facts = {r["key"]: (r["value_json"], r["source"]) for r in store.get_all_semantic()}
        return {"prompts": prompts, "facts": facts, "log": _log(store), "events": _events(store)}
    finally:
        store.close()


@pytest.mark.asyncio
async def test_off_and_shadow_ask_and_write_the_same_and_enforce_drops_state(
    tmp_path, monkeypatch
) -> None:
    off = await _run_pass(tmp_path, monkeypatch, "off")
    shadow = await _run_pass(tmp_path, monkeypatch, "shadow")
    enforce = await _run_pass(tmp_path, monkeypatch, "enforce")

    (off_prompt,) = off["prompts"]
    assert mpk.PROMPT_RULE not in off_prompt
    assert mpk.PREF_TAIL not in off_prompt
    assert off["log"] == {}

    # Shadow: off's prompt and writes, one label call after them, keys logged.
    consolidation, label = shadow["prompts"]
    assert consolidation == off_prompt, "shadow sends off's consolidation prompt byte for byte"
    assert mpk.PREF_TAIL in label and "I prefer short replies" not in label
    assert shadow["facts"] == off["facts"], "shadow writes what off writes"
    shadow_ids = [e["key"] for e in shadow["log"][mpk.IDS_PREFIX + _DAY]]
    assert shadow_ids == [STATUS["key"], USER_STATUS["key"]]
    assert shadow["events"] == []

    # Enforce: the one extra prompt line, and the state items are not written.
    enforce_prompt, _label = enforce["prompts"]
    assert enforce_prompt.replace(mpk.PROMPT_RULE, "", 1) == off_prompt
    assert set(off["facts"]) - set(enforce["facts"]) == {USER_STATUS["key"]}
    assert {PREF["key"], USER["key"], PROJECT["key"]} <= set(enforce["facts"])
    assert sorted(enforce["events"]) == sorted([STATUS["key"], USER_STATUS["key"]])

    # The owner's own fact keeps its value and source under every mode.
    for run in (off, shadow, enforce):
        assert run["facts"][STATUS["key"]][1] == "user_explicit"
    assert enforce["facts"][STATUS["key"]] == ('"owner-saved"', "user_explicit")


@pytest.mark.asyncio
async def test_shadow_labels_only_what_the_writers_were_handed(tmp_path, monkeypatch) -> None:
    from kiro_crew import memory_fact_origin_gate as mfg

    # The fact origin gate holds back every person fact of this span.
    monkeypatch.setattr(mfg, "has_human_turn", lambda rows: False)
    monkeypatch.setattr(mfg, "configured_mode", lambda: "enforce")
    run = await _run_pass(tmp_path, monkeypatch, "shadow")
    assert len(run["prompts"]) == 1, "no label call for items no writer was handed"
    assert run["log"] == {}


@pytest.mark.asyncio
async def test_enforce_runs_beside_kind_routings_own_label_call(tmp_path, monkeypatch) -> None:
    run = await _run_pass(tmp_path, monkeypatch, "enforce", kind_routing="enforce")
    _consolidation, *labels = run["prompts"]
    assert len(labels) == 2
    assert sum(mpk.PREF_TAIL in p for p in labels) == 1
    assert sum(mkr._KIND_RULES_TAIL in p for p in labels) == 1
    assert USER_STATUS["key"] not in run["facts"]
    assert PROJECT["key"] in run["facts"]
