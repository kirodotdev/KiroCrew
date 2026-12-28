"""Which malformed disposition markers block PR Readiness, and which are notices.

A comment that starts with the disposition prefix but carries a marker that
does not parse still reaches the adjudication ledger. It blocks only while it
names the current head and no later well-formed record from the same writer
replaces it; otherwise the gate reports it as a notice.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest
from skill_script_helpers import load_skill_script

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "pr_findings.py"
)
_HEAD = "f" * 40
_OLD = "a" * 40


def _load_script() -> ModuleType:
    return load_skill_script("prepare_pr_findings", SCRIPT)


class TestMalformedMarkers:
    def _bindings(self, module: ModuleType) -> dict:
        return dict(module.DEFAULT_MARKER_BINDINGS)

    def _record(self, target: str, spans: list[str], head: str = _HEAD, **overrides) -> dict:
        record = {
            "author": "alice",
            "comment_id": 1,
            "target": target,
            "head": head,
            "spans": spans,
            "malformed": False,
        }
        record.update(overrides)
        return record

    def test_malformed_marker_keeps_the_target_and_head_it_names(self) -> None:
        """span= written inside the marker breaks the strict parse, but the lane
        and head it judged still read, so the gate can tell whether it is stale
        and still run the claim checks over it."""
        module = _load_script()
        span = module.span_hash("a.py", "gpt/BLOCKING")
        body = (
            f"<!-- ai-review-disposition target=gpt head={_OLD} span={span} -->\n"
            "- **fixed**\n> reason"
        )

        record = module.parse_disposition_record(
            {"id": 1, "user": {"login": "alice", "type": "User"}, "body": body}
        )

        assert record is not None
        assert record["malformed"] is True
        assert (record["target"], record["head"]) == ("gpt", _OLD)
        assert record["spans"] == [span]
        assert record["bullets"] == 1

    def test_documented_example_parses_as_well_formed(self) -> None:
        """The example in references/dispositions.md is what writers copy, so it
        must parse strictly and claim exactly the one span it names."""
        module = _load_script()
        doc = (SCRIPT.parents[1] / "references" / "dispositions.md").read_text(encoding="utf-8")
        blocks = [b for b in doc.split("```text\n")[1:] if "ai-review-disposition" in b]
        assert len(blocks) == 1
        span = module.span_hash("a.py", "gpt/BLOCKING")
        body = (
            "\n".join(line.strip() for line in blocks[0].split("```")[0].splitlines())
            .replace("<prior-reviewed-sha>", _OLD)
            .replace("<id>", span)
        )

        record = module.parse_disposition_record(
            {"id": 1, "user": {"login": "alice", "type": "User"}, "body": body}
        )

        assert record is not None
        assert record["malformed"] is False
        assert (record["target"], record["head"]) == ("gpt", _OLD)
        assert record["spans"] == [span]
        assert record["bullets"] == 1

    def _malformed(self, head: str, spans: list[str], **overrides) -> dict:
        return self._record("gpt", spans, head=head, malformed=True, bullets=1, **overrides)

    def test_malformed_marker_for_an_older_head_is_a_notice_not_a_block(self) -> None:
        """A malformed marker that judged an older head asks nothing of this
        one, so it must not leave deleting the comment as the only way out."""
        module = _load_script()
        notices: list = []

        violations = module.disposition_violations(
            [self._malformed(_OLD, ["0c70fb80f49f"], comment_id=9)],
            [],
            _HEAD,
            self._bindings(module),
            notices,
        )

        assert violations == []
        assert len(notices) == 1
        assert "comment 9 by alice" in notices[0]
        assert "older head" in notices[0]

    def test_malformed_marker_for_the_current_head_blocks_and_names_both_ways_out(self) -> None:
        module = _load_script()
        notices: list = []

        violations = module.disposition_violations(
            [self._malformed(_HEAD[:12], ["0c70fb80f49f"])],
            [],
            _HEAD,
            self._bindings(module),
            notices,
        )

        assert len(violations) == 1
        assert "malformed disposition marker" in violations[0]
        assert "post a corrected disposition" in violations[0]
        assert "delete that comment" in violations[0]
        assert notices == []

    def test_malformed_marker_replaced_by_a_later_record_does_not_block(self) -> None:
        """The same writer's later well-formed record for the same lane and span
        supersedes it, even on the current head."""
        module = _load_script()
        span = "0c70fb80f49f"
        notices: list = []

        violations = module.disposition_violations(
            [
                self._malformed(_HEAD, [span], comment_id=5),
                self._record("gpt", [span], comment_id=6),
            ],
            [],
            _HEAD,
            self._bindings(module),
            notices,
        )

        assert violations == []
        assert len(notices) == 1
        assert "superseded by comment 6" in notices[0]

    @pytest.mark.parametrize(
        "target, later_target, supersedes",
        [
            ("fable", "opus", True),
            ("opus", "gpt", False),
            ("first-principles", "first-principles", True),
        ],
        ids=["alias-same-lane", "different-lanes", "unbound-same-target"],
    )
    def test_superseding_resolves_lane_aliases(
        self, target: str, later_target: str, supersedes: bool
    ) -> None:
        module = _load_script()
        span = "0c70fb80f49f"
        notices: list = []

        violations = module.disposition_violations(
            [
                self._record(target, [span], malformed=True, comment_id=5),
                self._record(later_target, [span], comment_id=6),
            ],
            [],
            _HEAD,
            self._bindings(module),
            notices,
        )

        if supersedes:
            assert violations == []
            assert len(notices) == 1
            assert "superseded by comment 6" in notices[0]
        else:
            assert len(violations) == 1
            assert "malformed disposition marker" in violations[0]
            assert notices == []

    @pytest.mark.parametrize(
        "later",
        [
            {"comment_id": 4},
            {"comment_id": 6, "author": "bob"},
            {"comment_id": 6, "target": "opus"},
            {"comment_id": 6, "spans": ["111111111111"]},
        ],
        ids=["earlier", "other-author", "other-lane", "other-span"],
    )
    def test_only_a_later_record_for_the_same_finding_supersedes(self, later: dict) -> None:
        module = _load_script()
        replacement = {**self._record("gpt", ["0c70fb80f49f"]), **later}

        violations = module.disposition_violations(
            [self._malformed(_HEAD, ["0c70fb80f49f"], comment_id=5), replacement],
            [],
            _HEAD,
            self._bindings(module),
        )

        assert any("malformed disposition marker" in v for v in violations)

    def test_an_older_malformed_marker_still_gets_the_claim_checks(self) -> None:
        """It keeps ledger power, so skipping its shape must not skip the
        one-finding rule its target= and span= still answer to."""
        module = _load_script()

        violations = module.disposition_violations(
            [self._malformed(_OLD, ["0c70fb80f49f", "111111111111"])],
            [],
            _HEAD,
            self._bindings(module),
        )

        assert len(violations) == 1
        assert "claims 2 findings" in violations[0]


class TestMultiFindingRecordsAnsweredAgain:
    """A record that claims several findings keeps blocking until the same writer
    has answered each of them again, one finding per comment, for the same lane.
    It then reaches only ``notices``, whichever head it names."""

    _A, _B, _C = "3e8835359b04", "75ad70ae5caa", "7704b9861b7c"

    def _record(self, spans: list[str], comment_id: int, **overrides) -> dict:
        record = {
            "author": "alice",
            "comment_id": comment_id,
            "target": "gpt",
            "head": _OLD,
            "spans": spans,
            "bullets": max(len(spans), 1),
            "malformed": False,
        }
        record.update(overrides)
        return record

    def _violations(self, records: list[dict], notices: list | None = None) -> list:
        module = _load_script()
        return module.disposition_violations(
            records, [], _HEAD, dict(module.DEFAULT_MARKER_BINDINGS), notices
        )

    def test_an_old_combined_record_answered_span_by_span_is_a_notice(self) -> None:
        notices: list = []

        violations = self._violations(
            [
                self._record([self._A, self._B, self._C], 10, bullets=4),
                self._record([self._A], 11),
                self._record([self._B], 12),
                self._record([self._C], 13),
                self._record([self._C], 14),
            ],
            notices,
        )

        assert violations == []
        assert len(notices) == 1
        assert "comment 10 by alice" in notices[0]
        assert "for 4 findings" in notices[0]
        assert "comments 11, 12, 13, 14" in notices[0]

    def test_a_combined_record_with_more_bullets_than_answers_still_blocks(self) -> None:
        """Two of its findings share a span, so one answer for that span leaves
        the other covered only by the blanket rationale."""
        violations = self._violations(
            [
                self._record([self._A, self._B, self._C], 10, bullets=4),
                self._record([self._A], 11),
                self._record([self._B], 12),
                self._record([self._C], 13),
            ]
        )

        assert any("4 finding-title bullets" in v for v in violations)
        assert any("claims 3 findings" in v for v in violations)

    def test_a_current_head_combined_record_answered_span_by_span_is_a_notice(self) -> None:
        violations = self._violations(
            [
                self._record([self._A, self._B], 10, head=_HEAD),
                self._record([self._A], 11, head=_HEAD),
                self._record([self._B], 12, head=_HEAD),
            ]
        )

        assert violations == []

    @pytest.mark.parametrize(
        "head", [_OLD, _HEAD, _HEAD[:12]], ids=["older-head", "current-head", "short-current"]
    )
    def test_a_combined_record_with_no_later_answers_blocks_on_any_head(self, head: str) -> None:
        """A writer stamps the prior head before pushing, so the head it names
        is no reason to let a blanket ruling through."""
        violations = self._violations([self._record([self._A, self._B], 10, head=head)])

        assert any("claims 2 findings" in v for v in violations)
        assert any("2 finding-title bullets" in v for v in violations)

    @pytest.mark.parametrize(
        "later",
        [
            {"comment_id": 9},
            {"author": "bob"},
            {"target": "opus"},
            {"malformed": True},
            {"spans": ["111111111111"]},
            {"spans": ["75ad70ae5caa", "111111111111"], "bullets": 2},
            {"bullets": 2},
        ],
        ids=[
            "earlier",
            "other-author",
            "other-lane",
            "malformed",
            "other-span",
            "itself-combined",
            "two-bullets",
        ],
    )
    def test_only_a_later_one_finding_record_answers_a_span(self, later: dict) -> None:
        replacement = {**self._record([self._B], 12), **later}

        violations = self._violations(
            [self._record([self._A, self._B], 10), self._record([self._A], 11), replacement]
        )

        assert any("claims 2 findings" in v for v in violations)

    def test_a_one_span_record_with_several_bullets_needs_one_answer_per_bullet(self) -> None:
        combined = self._record([self._A], 10, bullets=3)
        answers = [self._record([self._A], 11 + i) for i in range(3)]

        assert any(
            "3 finding-title bullets" in v for v in self._violations([combined, *answers[:2]])
        )
        assert self._violations([combined, *answers]) == []

    def test_a_spanless_record_with_several_bullets_still_blocks(self) -> None:
        """It names no finding, so no later record can be said to answer it."""
        violations = self._violations(
            [self._record([], 10, bullets=3), self._record([self._A], 11)]
        )

        assert len(violations) == 1
        assert "3 finding-title bullets" in violations[0]

    def test_an_answered_record_still_gets_the_cross_lane_check(self) -> None:
        """Answering each span again clears only the one-finding rule. Its
        target= and span= still reach the ledger, so a span from another lane
        still blocks."""
        module = _load_script()
        gpt = {
            "node_id": "IC_fixture",
            "user": {"type": "Bot", "login": "github-actions[bot]"},
            "body": (
                "<!-- codex-ai-review -->\n"
                "BLOCKING -- src/x.py:10 -- tighten -> Fix: x\n"
                "[GPT-REVIEWED] " + _OLD
            ),
        }
        gpt_span = module.span_hash("src/x.py", "gpt/BLOCKING")

        violations = module.disposition_violations(
            [
                self._record([self._A, gpt_span], 10, target="opus"),
                self._record([self._A], 11, target="opus"),
                self._record([gpt_span], 12, target="opus"),
            ],
            [gpt],
            _HEAD,
            dict(module.DEFAULT_MARKER_BINDINGS),
        )

        assert violations
        assert all("cross-lane" in v for v in violations)
        assert any("comment 10 by alice" in v for v in violations)
