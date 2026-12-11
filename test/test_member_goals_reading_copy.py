"""A key-result reading copies no whole goal record.

The one caller of ``record_key_result``, the ``key_result_progress`` route, answers with
the key result alone, so a deep copy of the whole record (every reading of every key
result) on each reading, or a second one when the write prunes readings to the size cap,
would be work nobody reads.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from member_goals_helpers import ORDINARY

from kiro_crew import member_goals

SLUG = "scout"


def _full_record() -> list[str]:
    member_goals.set_goal(SLUG, ORDINARY, "Keep main green", by="user")
    member_goals.set_key_results(
        SLUG, ORDINARY, [{"text": f"Merged PRs, lane {i}", "target": "40"} for i in range(5)]
    )

    def fill(rec: dict[str, Any]) -> None:
        for kr in rec["key_results"]:
            kr["readings"] = [
                {"value": f"{n} merged (main {n}, apps 3), 12 in review", "at": 1.79e9 + n}
                for n in range(member_goals.MAX_READINGS)
            ]

    member_goals._mutate(SLUG, ORDINARY, fill)
    return [kr["id"] for kr in member_goals.read_goals(SLUG, ORDINARY)["key_results"]]


@pytest.mark.parametrize("readings", [1, 10])
def test_a_reading_copies_no_whole_record(monkeypatch, readings: int) -> None:
    # One clock for the planted readings and the pruning, so the record stays at its cap.
    monkeypatch.setattr(member_goals, "_now", lambda: 1.79e9 + member_goals.MAX_READINGS)
    ids = _full_record()
    kept = sum(len(kr["readings"]) for kr in member_goals.read_goals(SLUG, ORDINARY)["key_results"])
    real = copy.deepcopy
    whole: list[int] = []

    def counted(value: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(value, dict) and "key_results" in value:
            whole.append(sum(len(kr.get("readings") or []) for kr in value["key_results"]))
        return real(value, *args, **kwargs)

    monkeypatch.setattr(copy, "deepcopy", counted)
    for n in range(readings):
        result = member_goals.record_key_result(SLUG, ORDINARY, ids[n % len(ids)], f"{n} merged")
        assert result["item"]["current"] == f"{n} merged"
    stored = member_goals.read_goals(SLUG, ORDINARY)["key_results"]
    assert stored[(readings - 1) % len(ids)]["current"] == f"{readings - 1} merged"
    assert whole == [], (
        f"{readings} key-result reading(s) deep-copied the whole goal record {len(whole)} "
        f"times ({sum(whole)} readings copied; the record holds {kept}), for a 'record' "
        "the key_result_progress route never reads"
    )
