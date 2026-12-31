"""A conductor is told to offer a worker grill in every build but LTS.

A conductor's dashboard turn carries the offer, the ``[GRILL:]`` line and the
pointer to the quick-chat protocol, whatever a stored ``worker_grill`` switch from
when it was a Feature Preview says; any other agent's turn carries nothing. What
happens after a pick (the start, the card key, one moderator, the brief, the
rerun) is in the reference the pointer names, not in the turn. In the LTS edition
a conductor's turn carries none of it, and the goal-conductor skill keeps its own
debate rule for that case.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from skill_script_helpers import skill_text

from kiro_crew import context as ctx
from kiro_crew import worker_grill as grill
from kiro_crew.context_assembly import turn

SKILL_DIR = Path(grill.__file__).resolve().parent / "builtin_skills" / "goal-conductor"


def _cfg(previews: object) -> SimpleNamespace:
    return SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews=previews, dynamic_dashboard_cards=False)
    )


def _guidance(monkeypatch, *, agent: str | None, previews: object) -> str:
    monkeypatch.setattr(ctx.live, "snapshot", lambda: _cfg(previews))
    return "".join(
        turn.interactive_guidance(
            interactive=True,
            session_key="dashboard:chat-1",
            agent=agent,
            minimal_context=False,
            producer_is_user_facing=True,
        )
    )


@pytest.mark.parametrize("agent", sorted(grill.GRILL_AGENTS))
@pytest.mark.parametrize("previews", [{}, {"worker_grill": False}, None, {"worker_grill": True}])
def test_a_conductor_turn_carries_the_offer_whatever_an_old_switch_says(
    monkeypatch, agent, previews
) -> None:
    text = _guidance(monkeypatch, agent=agent, previews=previews)
    assert text.count(grill.GUIDANCE) == 1


@pytest.mark.parametrize("agent", sorted(grill.GRILL_AGENTS))
def test_a_conductor_turn_carries_the_offer_and_the_card_line(monkeypatch, agent) -> None:
    text = _guidance(monkeypatch, agent=agent, previews={})
    assert grill.GUIDANCE in text
    assert "Let workers grill it first" in text
    assert "Size alone is not a reason." in text
    assert "[GRILL: {" in text
    # The card line comes with plain start/skip choices in the owner's language,
    # so the owner can answer on a surface that draws no discussion card.
    assert "[OPTIONS:] line of two choices in the owner's language" in text
    # Every step after a pick, the rerun included, sends the conductor to the reference.
    assert "references/worker-grill.md" in text
    assert "follow its conductor's part" in text
    assert "a grill start, skip or decline (any language" in text
    assert "a pick of the run-another-grill choice" in text
    assert "the moderator's done" in text
    # Not only after a pick: no formal debate unless the owner names one.
    assert "A formal debate runs only when the owner names one." in text


#: What the turn leaves to the reference, in the words the reference's conductor's part
#: states it: the start's shape, the card key, one moderator, the brief, the rerun.
_MOVED_TO_THE_REFERENCE = (
    "so they may be in any language",
    "three labelled lines: question, must and not discussing",
    "start with two spaces",
    "each picture's absolute path as written",
    "starts the grill with the card as you wrote it",
    "`key: <value>`",
    "never translated: only a whole line exactly `key: <value>` counts",
    "the value is opaque",
    "end the moderator item's title with `grill key:<value>`",
    "ends in exactly that `grill key:<value>`",
    "open or closed",
    "A start without a key line",
    "whatever language it is in, dispatch no second moderator",
    "The skip choice or the card's decline, in any language, drops the grill.",
    "Not satisfied, run another grill",
    "a new `[GRILL: {...}]` card whose `q` is that point",
)


@pytest.mark.parametrize("phrase", _MOVED_TO_THE_REFERENCE)
def test_every_rule_after_a_pick_is_in_the_reference(phrase) -> None:
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    part = ref.split("## The conductor's part", 1)[1].split("## The moderator's part", 1)[0]
    assert phrase in part


def test_the_guidance_stays_small() -> None:
    assert len(grill.GUIDANCE) <= 1460
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    assert "It ends in a brief, never in questions" in ref
    for moved in ("three labelled lines", "`key: <value>`", "second moderator", "two spaces"):
        assert moved not in grill.GUIDANCE, moved


def test_the_example_minutes_stay_15() -> None:
    # The conductor always fills `minutes` from the example, so the example is the
    # real default; the trial showed 10 minutes was too tight.
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    guidance = re.search(r"\[GRILL: (\{.*\})\]", grill.GUIDANCE).group(1)
    example = re.search(r"^\s*\[GRILL: (\{.*\})\]$", ref, re.MULTILINE).group(1)
    assert json.loads(guidance)["minutes"] == 15
    assert json.loads(example)["minutes"] == 15


def test_the_protocol_keys_dedupe_and_reports_before_round_one() -> None:
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    start = ref.split("3. **Start.**", 1)[1].split("4. **Steer.**", 1)[0]
    assert "`key: <value>`" in start and "never translated" in start
    assert "`grill key:<value>`" in start and "ends in exactly" in start
    assert "open or closed" in start
    assert "same question already has an open grill item" in start
    assert "last 32 closed items" in start and "two moderators" in start
    thread = ref.split("1. **Thread.**", 1)[1].split("2. **Rounds.**", 1)[0]
    assert "Before round 1" in thread and "`discussion`" in thread
    stop = ref.split("6. **Stop**", 1)[1].split("7. **Settle.**", 1)[0]
    assert "start no new round; finish the round in flight" in stop
    assert "6 rounds" in stop


@pytest.mark.parametrize("agent", [None, "kirocrew", "kirocrew-worker"])
def test_a_non_conductor_turn_carries_nothing(monkeypatch, agent) -> None:
    text = _guidance(monkeypatch, agent=agent, previews={})
    assert "[GRILL:" not in text


@pytest.mark.parametrize("agent", sorted(grill.GRILL_AGENTS))
def test_an_lts_conductor_turn_offers_no_discussion(monkeypatch, agent) -> None:
    from kiro_crew import edition

    monkeypatch.setattr(edition, "is_lts", lambda: True)
    text = _guidance(monkeypatch, agent=agent, previews={"worker_grill": True})
    assert "[OPTIONS:" in text
    assert "[GRILL:" not in text
    assert "grill" not in text.lower()
    assert "worker-grill.md" not in text


def test_the_example_card_line_is_valid_and_within_the_contract() -> None:
    # The guidance's own example must be a card the dashboard would draw.
    line = re.search(r"\[GRILL: (\{.*\})\]", grill.GUIDANCE).group(1)
    card = json.loads(line)
    assert set(card) == {"q", "must", "skip", "who", "minutes"}
    assert 2 <= len(card["who"]) <= 3
    assert isinstance(card["minutes"], int) and 1 <= card["minutes"] <= 60
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    example = json.loads(re.search(r"^\s*\[GRILL: (\{.*\})\]$", ref, re.M).group(1))
    assert all(len(example[k]) <= 200 for k in ("q", "must", "skip"))
    assert 2 <= len(example["who"]) <= 3
    assert all(len(w["name"]) <= 20 and len(w["stance"]) <= 80 for w in example["who"])


def test_the_skill_keeps_its_debate_offer_for_a_turn_without_the_grill() -> None:
    # An LTS conductor reads only the skill, so the skill keeps its rule for
    # offering a debate; the grill offer lives in the guidance, and the skill names
    # it only as what replaces that rule when the guidance is there.
    skill = skill_text((SKILL_DIR / "SKILL.md"))
    section = skill.split("### Worker debate", 1)[1].split("\n## ", 1)[0]
    assert "Offer a debate only for a costly, contested choice" in section
    assert '"When to offer a debate"' in section
    assert "references/worker-debate.md" in section
    debate = (SKILL_DIR / "references" / "worker-debate.md").read_text(encoding="utf-8")
    offer = debate.split("## When to offer a debate", 1)[1]
    assert "Offer one unasked only when the task is a complex analysis" in offer
    assert '"Worker grill" paragraph,\nit replaces the unasked offer' in section
    assert "[GRILL:" not in section
    assert (SKILL_DIR / "references" / "worker-debate.md").is_file()


def test_the_protocol_ends_in_a_brief_not_in_questions() -> None:
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    assert "artifacts.brief" in ref
    assert "moderator picked this for you" in ref
    assert "no `status=question`" in ref
    assert "`asking`" not in ref
    assert "work_ask_record" not in ref


def test_a_multi_line_start_and_its_pictures_reach_the_moderator() -> None:
    # The card writes a field's further lines starting with two spaces and puts its
    # pictures ahead of the opening line; the conductor must read both that way.
    ref = (SKILL_DIR / "references" / "worker-grill.md").read_text(encoding="utf-8")
    start = ref.split("3. **Start.**", 1)[1].split("**Card key.**", 1)[0]
    assert "start with two spaces" in start
    assert "each picture's absolute path as written" in start
