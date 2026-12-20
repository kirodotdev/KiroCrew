"""A LoCoMo evidence entry that names several turns in one string keeps its gold.

LoCoMo's ``evidence`` is a list of ``dia_id`` strings, but a few entries join several
refs in one string, with ``;`` (``"D8:6; D9:17"``) or with spaces
(``"D9:1 D4:4 D4:6"``). Kept whole, such a string names no turn,
``BenchInstance.resolve_gold`` drops it as dangling, and a query whose only evidence
it is leaves the scored set as "no resolvable gold". The adapter splits each entry on
``;`` and whitespace and looks each part up as an opaque id.
"""

from __future__ import annotations

from kiro_crew.eval.bench.adapters.locomo import load_locomo
from kiro_crew.eval.bench.corpus import BenchInstance


def _turn(dia_id: str, text: str) -> dict:
    return {"dia_id": dia_id, "speaker": "Ana", "text": text}


def _instance(evidence: list[object]) -> BenchInstance:
    conversation = {
        "speaker_a": "Ana",
        "speaker_b": "Ben",
        "session_8": [_turn("D8:5", "good morning"), _turn("D8:6", "the choir meets in May")],
        "session_8_date_time": "1:56 pm on 8 May, 2023",
        "session_9": [_turn("D9:16", "hello again"), _turn("D9:17", "choir moved to Tuesdays")],
        "session_9_date_time": "2:00 pm on 1 June, 2023",
        "session_10": [_turn("D10:1", "a distractor turn")],
        "session_10_date_time": "3:00 pm on 2 June, 2023",
    }
    qa = [{"question": "When does the choir meet?", "category": 1, "evidence": evidence}]
    corpus = load_locomo([{"sample_id": "conv-30", "conversation": conversation, "qa": qa}])
    assert len(corpus.instances) == 1
    return corpus.instances[0]


def _flags(inst: BenchInstance) -> set[str]:
    return {t.turn_id for t in inst.iter_turns() if t.is_evidence}


def test_a_semicolon_joined_entry_resolves_to_both_turns_and_sessions() -> None:
    inst = _instance(["D8:6; D9:17"])
    query = inst.queries[0]
    assert query.gold_turn_ids == ("D8:6", "D9:17")
    assert query.gold_session_ids == ("conv-30#session_8", "conv-30#session_9")
    assert query.scorable_retrieval is True
    assert _flags(inst) == {"D8:6", "D9:17"}


def test_a_space_joined_entry_resolves_every_part() -> None:
    inst = _instance(["D9:17 D8:5  D10:1"])
    query = inst.queries[0]
    assert query.gold_turn_ids == ("D9:17", "D8:5", "D10:1")
    assert query.gold_session_ids == (
        "conv-30#session_9",
        "conv-30#session_8",
        "conv-30#session_10",
    )
    assert query.scorable_retrieval is True
    assert _flags(inst) == {"D9:17", "D8:5", "D10:1"}


def test_a_joined_entry_beside_a_plain_one_keeps_every_ref() -> None:
    query = _instance(["D8:5", "D8:6;D9:17"]).queries[0]
    assert query.gold_turn_ids == ("D8:5", "D8:6", "D9:17")
    assert query.gold_session_ids == ("conv-30#session_8", "conv-30#session_9")


def test_a_dangling_part_is_dropped_and_its_real_neighbour_kept() -> None:
    inst = _instance(["D99:1; D9:17"])
    assert inst.queries[0].gold_turn_ids == ("D9:17",)
    assert _flags(inst) == {"D9:17"}


# ── Kinds that stay as they were ─────────────────────────────────────────────


def test_a_plain_single_ref_is_unchanged() -> None:
    query = _instance(["D9:17"]).queries[0]
    assert query.gold_turn_ids == ("D9:17",)
    assert query.gold_session_ids == ("conv-30#session_9",)


def test_a_malformed_or_absent_id_still_dangles() -> None:
    for ref in ("D8:06", "D99:1"):
        inst = _instance([ref])
        assert inst.queries[0].gold_turn_ids == ()
        assert inst.queries[0].scorable_retrieval is False
        assert _flags(inst) == set()


def test_an_empty_evidence_list_is_still_unscorable() -> None:
    assert _instance([]).queries[0].scorable_retrieval is False


def test_empty_and_non_string_entries_are_still_skipped() -> None:
    query = _instance(["", None, 7, "D8:6"]).queries[0]
    assert query.gold_turn_ids == ("D8:6",)
