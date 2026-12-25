"""``accept_eval`` over a board with a ``done`` ruled ``fail``, with the runtime fabric on.

``test_accept_eval_ruled_fail.py`` pins main's one-call answer with the fabric off. On,
a ledger-fed call is a :class:`~kiro_crew.mcp_work_eval.LedgerEval` the stdio loop
steps, so these drive it inline (``drive_deferred``). It selects through the same
``work_verify.select_done``, so the answers are main's: a retry is skipped until its
worker's next ``done``, unless it is named.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_accept_eval_ruled_fail as ruled_fail
from work_ledger_helpers import CONDUCTOR

from kiro_crew import mcp_work
from kiro_crew import work_ledger as wl
from kiro_crew import work_verify
from kiro_crew.mcp_shared_calls import DeferredTool, drive_deferred

# The off file's fixtures, bound here by name so pytest registers them for this module.
_isolated_home = ruled_fail._isolated_home
conductor = ruled_fail.conductor
_ruled = ruled_fail._ruled

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _accept_eval(args: dict[str, Any]) -> dict[str, Any]:
    call = mcp_work._call_tool_inner("accept_eval", mcp_work._validate_args("accept_eval", args))
    assert isinstance(call, DeferredTool), f"on, a ledger-fed accept_eval is stepped: {call!r}"
    return json.loads(drive_deferred(call))


def test_on_a_done_ruled_fail_and_handed_back_is_not_judged_again(conductor):
    file_bar, handed = conductor
    retry = _ruled(file_bar, "fail")
    fresh = file_bar("chat-worker-b")
    wl.apply_worker_report(CONDUCTOR, fresh, status="done", summary="finished")

    out = _accept_eval({})

    assert handed == [[fresh]]
    assert [(r["id"], r["verdict"]) for r in out["results"]] == [(fresh, "pass")]
    assert [(s["id"], s["why"], s.get("fails")) for s in out["skipped"]] == [
        (retry, work_verify.HANDED_BACK, 1)
    ]


def test_on_naming_the_ruled_item_still_judges_it(conductor):
    file_bar, handed = conductor
    retry = _ruled(file_bar, "fail")

    out = _accept_eval({"item_id": retry})

    assert handed == [[retry]]
    assert [(r["id"], r["verdict"]) for r in out["results"]] == [(retry, "pass")]


def test_on_the_retrys_own_done_is_judged(conductor):
    file_bar, handed = conductor
    retry = _ruled(file_bar, "fail")
    wl.apply_worker_report(CONDUCTOR, retry, status="done", summary="retry finished")

    out = _accept_eval({})

    assert handed == [[retry]]
    assert [(r["id"], r["verdict"], r.get("fails")) for r in out["results"]] == [(retry, "pass", 1)]


@pytest.mark.parametrize("verdict", ["pending", "error", "refused"])
def test_on_only_a_fail_hands_the_done_back(conductor, verdict):
    file_bar, handed = conductor
    ruled = _ruled(file_bar, verdict)

    out = _accept_eval({})

    assert handed == [[ruled]]
    assert [r["id"] for r in out["results"]] == [ruled]


def test_on_a_named_settle_keeps_the_fail_of_a_bar_its_screen_refuses(conductor, monkeypatch):
    from kiro_crew import mcp_work_eval

    file_bar, _handed = conductor
    retry = _ruled(file_bar, "fail")
    refusal = {"id": retry, "verdict": "refused", "evidence": "a relative path"}
    monkeypatch.setattr(mcp_work_eval, "refuse_relative_path", lambda *a: refusal)

    out = _accept_eval({"item_id": retry, "settle": True})

    assert [s["id"] for s in out["skipped"]] == [retry]
    item = wl.read_work_item(CONDUCTOR, retry)
    assert item is not None and (item.verdict, item.fails) == ("fail", 1)
