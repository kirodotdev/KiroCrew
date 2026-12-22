from pathlib import Path

from kiro_crew.apps.builtins.auto_improvement.spine.contracts import (
    Candidate,
    GateResult,
    Measurement,
    Proposal,
)
from kiro_crew.apps.builtins.auto_improvement.spine.keeper import Keeper


def _survivor(cand_id: str, delta: float):
    proposal = Proposal(
        cand_id=cand_id,
        candidate=Candidate(kind="perf", target=f"{cand_id}::t"),
        worktree=Path("/tmp/fake"),
        branch=cand_id,
        description="d",
        diff="--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n",
    )
    meas = Measurement(
        ok=True, primary_delta=delta, noise_band=1.0, rh_capability_ok=True, rh_functional_ok=True
    )
    return proposal, GateResult(passed=True, commit_sha="abc"), meas


def test_maximize_picks_the_largest_improvement():
    verdict, _ = Keeper().decide(
        survivors=[_survivor("small", 3.0), _survivor("big", 9.0)], direction="maximize"
    )
    assert verdict.keep
    assert verdict.winner is not None
    assert verdict.winner.cand_id == "big"


def test_minimize_still_picks_the_most_negative():
    verdict, _ = Keeper().decide(survivors=[_survivor("small", -3.0), _survivor("big", -9.0)])
    assert verdict.keep
    assert verdict.winner is not None
    assert verdict.winner.cand_id == "big"
