"""An edited remark the judge already saw counts as fresh evidence.

Keyed on the remark id alone, a reviewer editing a judged comment produces a body
the scrub can refuse without that refusal counting as fresh, and a quiet verdict on
the rest of the pull request holds the wake until the quiet-streak floor. The judged
baseline keeps one body digest per remark beside the ids, and a changed digest reads
as new.
"""

from __future__ import annotations

import asyncio
from typing import Any

from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service.model import MonitorState
from kiro_crew.decisions.points import nudge_wake
from kiro_crew.testing import synthetic_credentials


def _loop() -> NudgeLoop:
    loop = NudgeLoop(
        id="judged-pr",
        slot_key="chat-1-123",
        message="Watch https://github.com/acme/widgets/pull/42 until green",
        idle_secs=30,
        monitor=MonitorState(
            kind="gh-pr", target="acme/widgets#42", objective="review_ready", created_ts=1_000.0
        ),
        gate=True,
    )
    loop.judge = {"wake_when": "a review asks for a change"}
    return loop


def _observation(body: str) -> Any:
    from kiro_crew.probes import gh_pr

    remark = gh_pr.Remark(
        kind="comment",
        ident="comment:C1",
        author="a-reviewer",
        at="2026-09-25T06:00:00Z",
        age_s=120.0,
        body=body,
        whole_body_digest=gh_pr._body_digest(body),
    )
    return gh_pr.PrObservation(
        repo="acme/widgets",
        pr=42,
        host="github.com",
        status=gh_pr.STATUS_OK,
        observed_at=1_000.0,
        state="OPEN",
        head="a" * 40,
        remarks=(remark,),
        remarks_total=1,
    )


def _publish(tmp_path: Any, judged: dict, body: str) -> tuple[dict, dict]:
    """One reading against *judged*; the stamped remark row and the staged baseline."""

    async def on_fire(loop: NudgeLoop) -> bool:
        return True

    service = AutoNudgeService(base_dir=tmp_path, on_fire=on_fire)
    loop = _loop()
    loop.judge_pr_seen = judged
    service._loops[loop.id] = loop
    state = loop.monitor
    assert state is not None
    try:
        published = asyncio.run(service._publish_pr_observation(loop, state, _observation(body)))
    finally:
        service.stop()
    assert published is not None
    return state.last_observation["remarks"][0], published[1]


def test_an_edited_judged_remark_is_fresh_and_an_unedited_one_is_not(tmp_path) -> None:
    _row, baseline = _publish(tmp_path, {}, "looks good")
    assert baseline["remarks"] == ["comment:C1"]

    unedited, _ = _publish(tmp_path, baseline, "looks good")
    assert unedited["first_seen_this_tick"] is False, "the same body is not new"

    edited, after = _publish(tmp_path, baseline, "looks good, but please rename the flag")
    assert edited["first_seen_this_tick"] is True, "a changed body is evidence the judge never saw"
    assert after["bodies"]["comment:C1"] != baseline["bodies"]["comment:C1"]


def test_a_refused_edit_of_a_judged_remark_counts_as_a_fresh_refusal(tmp_path) -> None:
    """The defect end to end: the scrub refuses the edited body, and that loss fires."""
    _row, baseline = _publish(tmp_path, {}, "looks good")
    refused_body = f"looks good, token {synthetic_credentials.github_classic()}"
    row, _ = _publish(tmp_path, baseline, refused_body)
    refusals: dict[str, int] = {}
    item = nudge_wake.evidence_item(
        "acme/widgets#42",
        nudge_wake.KIND_PR_COMMENT,
        row["age_s"],
        refused_body,
        refusals,
        row["first_seen_this_tick"],
    )
    assert item is None, "the scrub refuses the edited body"
    assert refusals.get("scrubbed_fresh") == 1, "so the tick must not read as calm"


def test_text_added_to_a_blank_judged_remark_is_fresh(tmp_path) -> None:
    """A blank review has an empty digest, and that empty digest is still a baseline."""
    _row, baseline = _publish(tmp_path, {}, "")
    assert baseline["bodies"] == {"comment:C1": ""}
    edited, _ = _publish(tmp_path, baseline, "please rename the flag")
    assert edited["first_seen_this_tick"] is True


def test_a_baseline_from_before_body_digests_keeps_id_only_freshness(tmp_path) -> None:
    """A stored baseline with no ``bodies`` cannot tell an edit, so it wakes no extra turn."""
    row, after = _publish(tmp_path, {"digest": "x" * 16, "remarks": ["comment:C1"]}, "anything")
    assert row["first_seen_this_tick"] is False
    assert "comment:C1" in after["bodies"], "the next baseline starts recording digests"


def test_the_loader_bounds_stored_body_digests_to_retained_ids() -> None:
    from kiro_crew import autonudge as _an

    loaded = _an._bounded_judge_pr_seen(
        {
            "digest": "a" * 16,
            "remarks": ["c1", "c2", "c3"],
            "bodies": {"c1": "d" * 9_000, "c2": 7, "c3": "", "gone": "abc", 5: "abc"},
        }
    )
    assert loaded["bodies"] == {"c1": "d" * _an._JUDGE_PR_SEEN_DIGEST_CHARS, "c3": ""}
    for raw in ("abc", ["c1"], None):
        assert "bodies" not in _an._bounded_judge_pr_seen({"remarks": ["c1"], "bodies": raw})
