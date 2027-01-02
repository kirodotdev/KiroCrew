"""Every point that clips the new message hands the gate the text before the clip.

A point sends the start and the end of a message over ``MAX_MESSAGE_CHARS``
(``points.clip_message``), and the gate refuses a request by scanning what it is
handed. A credential straddling a cut is left out of what is sent, so only the
text before the clip says it was there. Each test below drives one point with such
a message, captures what it handed ``decide``, and asserts the gate's own scrub
refuses it.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from credential_cut_cases import cut_places, led, part_sent

from kiro_crew import autonudge_judge as judge_mod
from kiro_crew.autonudge_service import store_loader
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions.points import compaction_keep as keep_mod
from kiro_crew.decisions.points import memory_recall as recall_mod
from kiro_crew.decisions.points import message_steer as steer_mod
from kiro_crew.decisions.points import model_route as route_mod
from kiro_crew.decisions.points import nudge_wake as wake_mod
from kiro_crew.decisions.points import skills_select as skills_mod
from kiro_crew.decisions.points import work_size as size_mod
from kiro_crew.probes import gh_pr
from kiro_crew.security.redaction import _credential_redaction_plan

#: A vendor key the gate's table carries, placed so the cut that keeps the message's
#: start lands ten characters into it, and far enough from the end that the kept end
#: holds none of it.
_MESSAGE = "w " * 745 + "sk-" + "a" * 32 + " w" * 400


@pytest.fixture
def captured(monkeypatch):
    """Replace the gate with a spy that records each call and answers nothing."""
    calls: list[tuple] = []

    async def _decide(point, state, questions, **kwargs):
        calls.append((state, questions, kwargs))
        return None

    monkeypatch.setattr("kiro_crew.decisions.decide", _decide)
    return calls


def _refused(calls) -> bool:
    assert len(calls) == 1, "the point never reached the gate"
    state, questions, kwargs = calls[0]
    assert gate_mod.scrub_reason(state, questions) is None, "the clip sent part of the key"
    assert kwargs.get("unclipped") == _MESSAGE, "the gate was handed only the clipped text"
    reason = gate_mod.scrub_reason(state, questions, unclipped=kwargs["unclipped"])
    return reason == gate_mod.ERROR_SCRUBBED_CREDENTIAL


def test_skills_select_hands_the_gate_the_unclipped_message(captured):
    asyncio.run(
        skills_mod._ask_one(
            _MESSAGE,
            [{"key": "k", "description": "d"}],
            [],
            session_key=None,
            extra={},
            deadline=None,
        )
    )
    assert _refused(captured)


def test_memory_recall_hands_the_gate_the_unclipped_message(captured):
    rows = [{"key": "m1", "snippet": "remembered"}]
    asyncio.run(recall_mod.keep_decision(_MESSAGE, rows))
    assert _refused(captured)


def test_model_route_hands_the_gate_the_unclipped_message(captured):
    asyncio.run(route_mod.routed_model(_MESSAGE, track=False))
    assert _refused(captured)


def test_message_steer_hands_the_gate_the_unclipped_message(captured):
    asyncio.run(steer_mod.steer_or_queue(_MESSAGE))
    assert _refused(captured)


def test_work_size_hands_the_gate_the_unclipped_message(captured):
    asyncio.run(size_mod.ask(_MESSAGE))
    assert _refused(captured)


#: A key the history budget below cuts ten characters into, as a prior turn.
_TURN = "w " * 20 + "sk-" + "a" * 32
_BUDGET = 50


def _scan(calls) -> tuple[str | None, str | None]:
    """The gate's scrub of the one request: its state alone, then with ``unclipped``."""
    assert len(calls) == 1, "the point never reached the gate"
    state, questions, kwargs = calls[0]
    whole = kwargs.get("unclipped", "")
    return gate_mod.scrub_reason(state, questions), gate_mod.scrub_reason(
        state, questions, unclipped=whole
    )


def _sent_turn(calls) -> str:
    """The one prior turn the one request carried."""
    assert len(calls) == 1, "the point never reached the gate"
    (row,) = calls[0][0]["history"]
    return row["text"]


def test_skills_select_sends_the_prior_turn_its_budget_cuts_without_the_key(captured):
    asyncio.run(
        skills_mod.select_skills(
            "now",
            [{"key": "k", "description": "d"}],
            history=[{"role": "user", "content": _TURN}],
            history_budget_chars=_BUDGET,
        )
    )
    assert _sent_turn(captured) == "w " * 20 + "\u2026"


def test_model_route_sends_the_prior_turn_its_budget_cuts_without_the_key(captured, monkeypatch):
    monkeypatch.setattr(route_mod, "history_budget", lambda: _BUDGET)
    asyncio.run(
        route_mod.routed_model(
            "now", history_source=lambda: [{"role": "user", "content": _TURN}], track=False
        )
    )
    assert _sent_turn(captured) == "w " * 20 + "\u2026"


def test_work_size_sends_the_prior_turn_its_budget_cuts_without_the_key(captured):
    asyncio.run(
        size_mod.ask(
            "now", history=[{"role": "user", "content": _TURN}], history_budget_chars=_BUDGET
        )
    )
    assert _sent_turn(captured) == "w " * 20 + "\u2026"


def test_a_long_prior_turn_with_no_key_is_not_refused(captured):
    turn = "word " * 4000
    assert len(turn) > gate_mod.MAX_UNCLIPPED_SCAN_CHARS
    asyncio.run(
        skills_mod.select_skills(
            "now",
            [{"key": "k", "description": "d"}],
            history=[{"role": "user", "content": turn}],
            history_budget_chars=_BUDGET,
        )
    )
    assert _scan(captured) == (None, None)


def test_a_key_the_description_cut_would_halve_is_cut_off_whole(captured):
    description = "w " * 95 + "sk-" + "a" * 32
    assert len(description) > skills_mod.MAX_DESCRIPTION_CHARS
    candidates = [{"key": "k", "description": description}, {"key": "other", "description": "d"}]
    cut = {"key": "k", "description": "w " * 95 + "\u2026"}
    assert skills_mod.screen_candidates(candidates) == [cut, candidates[1]]
    asyncio.run(skills_mod.select_skills("now", candidates))
    ((state, (question,), _kwargs),) = captured
    assert state["candidates"] == [{"key": "k"}, {"key": "other"}]
    assert question.criteria == {
        "k": cut["description"],
        "other": "d",
        skills_mod.NONE_OPTION: skills_mod.NONE_CRITERION,
    }, "the menu went out with the key's first part"


def test_a_long_description_with_no_key_is_cut_at_the_cap():
    description = "word " * 2000
    assert len(description) > gate_mod.MAX_UNCLIPPED_SCAN_CHARS
    rows = skills_mod.screen_candidates([{"key": "k", "description": description}])
    cap = skills_mod.MAX_DESCRIPTION_CHARS
    assert rows == [{"key": "k", "description": description[: cap - 1] + "\u2026"}]


#: A plain vendor key: the prefix and one run. The rule table reads it, so the redactors
#: mask it before any cut is reached, and the gate refuses the request either way.
_SHORT_KEY = "sk-" + "a1B2c3D4e5" * 3

#: Keys the redactors leave, and longer than a window of 91 characters. Their run stops at
#: a separator well inside them, so no row's body reaches its floor: the gate's own
#: spellings are still the only thing that names these, which is what they are here for.
_LONG_KEYS = [
    "sk-ant-oat01-" + ("a1B2c3D4e5" * 10)[:95],
    "sk-ant-sid02-" + ("a1B2c3D4e5" * 12)[:118],
]


def test_the_plain_key_is_masked_and_the_gate_reads_the_keys_left_to_it():
    assert _SHORT_KEY not in recall_mod.scrubbed(_SHORT_KEY, 100)
    assert _SHORT_KEY not in keep_mod.redacted(_SHORT_KEY, None)
    assert gate_mod.scrub_reason("", [], unclipped=_SHORT_KEY) == gate_mod.ERROR_SCRUBBED_CREDENTIAL
    for key in _LONG_KEYS:
        assert key in recall_mod.scrubbed(key, 200), "the redactors leave this key"
        assert key in keep_mod.redacted(key, None), "the redactors leave this key"
        assert gate_mod.scrub_reason("", [], unclipped=key) == gate_mod.ERROR_SCRUBBED_CREDENTIAL


def test_a_key_the_memory_clip_after_redaction_would_halve_keeps_no_part_of_it():
    scrubbed = recall_mod.scrubbed("w " * 25 + _SHORT_KEY + " tail", 60)
    assert _no_part_of(_SHORT_KEY, scrubbed), scrubbed
    assert recall_mod.scrubbed("w " * 100, 60) == "w " * 29 + "w\u2026", "a long text is clipped"


def _no_part_of(key: str, text: str) -> bool:
    """Whether *text* holds no readable stretch of *key*'s body.

    The cut keeps no part of a key the redactors leave; a key they mask is replaced, and
    the tag may sit where the cut would have been. Either way nothing of the body reads.
    """
    body = key[3:]
    return all(body[i : i + 8] not in text for i in range(max(1, len(body) - 7)))


@pytest.mark.parametrize("key", [_SHORT_KEY, *_LONG_KEYS])
def test_no_compaction_cut_keeps_part_of_a_key(key):
    assert _no_part_of(key, keep_mod.redacted("w " * 25 + key + " tail", 60))
    assert keep_mod.redacted("w " * 100, 60) == "w " * 29 + "w\u2026", "a long text is clipped"
    for text in ("w " * 15 + key + " y" * 100, "w " * 100 + key + " y" * 15):
        for share in (0.2, 0.3, 0.5, 0.7):
            sent = keep_mod.head_tail(text, share)
            assert sent.count(" \u2026 ") == 1 and len(sent) <= len(text) * share + 3
            assert key in sent or not set(sent) - set("w y\u2026"), sent


@pytest.mark.parametrize("key", [_SHORT_KEY, *_LONG_KEYS])
def test_a_stored_criterion_cut_inside_a_key_keeps_no_part_of_it(key):
    cap = wake_mod.MAX_CRITERION_CHARS
    text = ("w " * cap)[: cap - 20] + key + " end"
    wake_when, quiet_when = judge_mod.criteria_of({"wake_when": text, "quiet_when": text})
    assert _no_part_of(key, wake_when) and _no_part_of(key, quiet_when)
    spec = store_loader.scrubbed_judge_spec({"wake_when": text})
    assert _no_part_of(key, spec["wake_when"])


# A few places inside every key of the corpus, at each point that cuts text the gate is
# not handed whole: the request is refused, or it holds no part of the key.
# ``test_credential_cut.py`` walks every place.


def test_a_prior_turn_cut_inside_any_key_sends_no_part_of_it(captured):
    sent = []
    for case, text, start, place in cut_places(count=4):
        captured.clear()
        asyncio.run(
            skills_mod.select_skills(
                "now",
                [{"key": "k", "description": "d"}],
                history=[{"role": "user", "content": text}],
                history_budget_chars=place + 1,
            )
        )
        if part_sent(_sent_turn(captured), text, start) and _scan(captured)[1] is None:
            sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_description_cut_inside_any_key_sends_no_part_of_it(captured):
    cap = skills_mod.MAX_DESCRIPTION_CHARS
    sent = []
    for case, text, start, place in cut_places(cap, 4):
        whole = led(text, place, cap)
        captured.clear()
        asyncio.run(skills_mod.select_skills("now", [{"key": "k", "description": whole}]))
        if not captured or not captured[0][0]["candidates"]:
            continue  # the skill is left out: nothing of it is sent
        (row,) = captured[0][0]["candidates"]
        assert row == {"key": "k"}, "a description went out in the state"
        (question,) = captured[0][1]
        if part_sent(question.criteria["k"], whole, len(whole) - len(text) + start):
            if _scan(captured)[1] is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_memory_snippet_cut_inside_any_key_sends_no_part_of_it():
    """Redacted first, so the snippet is not a head of the text: what it must not hold
    is any six characters of the key the rest of the text does not also hold."""
    cap = recall_mod.MAX_SNIPPET_CHARS
    sent = []
    for case, text, start, place in cut_places(cap, 4):
        whole = led(text, place, cap)
        end = next(e for s, e, _t in _credential_redaction_plan(text)[0] if s == start)
        key, outside = text[start:end], whole[: len(whole) - len(text) + start] + text[end:]
        parts = {key[i : i + 6] for i in range(max(1, len(key) - 5))}
        parts = {p for p in parts if p not in outside and p not in "[REDACTED: credential]"}
        rows = recall_mod.screen_candidates([{"id": "m", "text": whole}])
        if not rows:
            continue  # the memory is left out: nothing of it is sent
        snippet = rows[0]["snippet"]
        if any(p in snippet for p in parts):
            if gate_mod.scrub_reason("", [], unclipped=snippet) is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_memory_the_clip_leaves_nothing_of_is_not_asked_about_and_is_kept():
    rows = [{"id": "a", "text": "x" * 900}, {"id": "b", "text": "a memory of words"}]
    screened = recall_mod.screen_candidates(rows)
    assert screened == [{"key": "b", "snippet": "a memory of words"}]
    assert recall_mod.surviving_rows(rows, screened, []) == [rows[0]]


# Vendor keys the redactors leave whole and only the gate's scan reads. The plain form of
# the first prefix is not among them: the rule table reads that one, and
# ``test_the_plain_key_is_masked_and_the_gate_reads_the_keys_left_to_it`` holds it.
_LEFT_KEYS = [
    prefix + ("a1B2c3D4e5" * 12)[:120] for prefix in ("sk-ant-", "github_pat_", "glpat-", "npm_")
]


@pytest.mark.parametrize("key", _LEFT_KEYS, ids=["sk-ant", "github_pat", "glpat", "npm"])
def test_a_memory_snippet_cut_inside_a_key_the_redactors_leave_sends_no_part_of_it(key):
    cap = recall_mod.MAX_SNIPPET_CHARS
    assert recall_mod.scrubbed(key, len(key)) == key, "the redactors read this key"
    sent = []
    for place in range(1, min(len(key), cap)):
        whole = led(key, place, cap) + " tail"
        rows = recall_mod.screen_candidates([{"id": "m", "text": whole}])
        if rows and part_sent(rows[0]["snippet"], whole, len(whole) - len(key) - len(" tail")):
            if gate_mod.scrub_reason("", [], unclipped=rows[0]["snippet"]) is None:
                sent.append(place)
    assert sent == [], f"{len(sent)} cuts send part of the key the gate lets through: {sent[:5]}"


def test_an_evidence_item_cut_inside_any_key_sends_no_part_of_it():
    cap = wake_mod.MAX_ITEM_CHARS
    sent = []
    for case, text, start, place in cut_places(cap, 4):
        whole = led(text, place, cap)
        item = wake_mod.evidence_item("pr:o/r#1", wake_mod.KIND_PR_COMMENT, 1.0, whole)
        if item is not None and part_sent(item["text"], whole, len(whole) - len(text) + start):
            if gate_mod.scrub_reason({"since_last_tick": [item]}, []) is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_loop_instruction_cut_inside_any_key_sends_no_part_of_it():
    cap = wake_mod.MAX_INSTRUCTION_CHARS
    sent = []
    for case, text, start, place in cut_places(cap, 4):
        whole = led(text, place, cap)
        state = wake_mod.build_state(whole)
        if part_sent(state["loop"]["instruction"], whole, len(whole) - len(text) + start):
            if gate_mod.scrub_reason(state, []) is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_remark_cut_inside_any_key_sends_no_part_of_it():
    cap = gh_pr._MAX_BODY_CHARS
    sent = []
    for case, text, start, place in cut_places(cap, 4):
        whole = led(text, place, cap)
        body, clipped, _digest, _cut = gh_pr._clipped_body(whole)
        if not clipped:
            continue  # its trailing line break stripped, the body fits: no cut
        if part_sent(body, whole, len(whole) - len(text) + start):
            if gate_mod.scrub_reason({"text": body}, []) is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"


def test_a_remark_with_a_closing_quote_after_a_colon_keeps_its_length():
    """A quote that closes a pair ("Email:") does not move the cut back to it."""
    remark = 'Please add the "Email:" field to the signup form. ' + "It is needed. " * 76
    assert len(remark) > gh_pr._MAX_BODY_CHARS
    body, clipped, _digest, _cut = gh_pr._clipped_body(remark)
    assert clipped and body.endswith("\u2026")
    assert len(body) > gh_pr._MAX_BODY_CHARS - 20, f"the remark kept {len(body)} characters"


def _comment(number: int, body: str) -> dict:
    """A comment *number* minutes old, newest first by number."""
    return {
        "id": f"c{number}",
        "createdAt": f"2026-01-01T00:{number:02d}:00Z",
        "author": {"login": "a-reviewer"},
        "body": body,
    }


def test_a_remark_the_total_budget_cuts_inside_any_key_sends_no_part_of_it():
    room = 400
    clock = datetime(2026, 1, 1, 1, tzinfo=timezone.utc).timestamp()
    full = gh_pr._MAX_BODY_CHARS
    # Three whole bodies and a short one leave *room* characters for the fifth.
    filler = [("w " * full)[: size - 1] + "w" for size in (full, full, full, full - room)]
    sent = []
    for case, text, start, place in cut_places(room, 4):
        whole = led(text, place, room)
        comments = [_comment(50 - i, body) for i, body in enumerate(filler)]
        remarks, _total = gh_pr._remarks({"comments": comments + [_comment(40, whole)]}, clock)
        body = remarks[4].body
        assert len(body) <= room
        if not remarks[4].clipped:
            continue  # its trailing line break stripped, the body fits: no cut
        if part_sent(body, whole, len(whole) - len(text) + start):
            if gate_mod.scrub_reason({"text": body}, []) is None:
                sent.append((case, place))
    assert sent == [], f"{len(sent)} cuts send part of a key the gate lets through: {sent[:5]}"
