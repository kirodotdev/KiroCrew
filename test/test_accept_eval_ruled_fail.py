"""``accept_eval`` with no document names a ``done`` the conductor ruled ``fail`` as handed back.

A ``fail`` verdict on an open item hands the work back to its worker as a retry
(``work_ledger_rules._worker_owns_next_move``). The ``done`` under that verdict is the
one the conductor already judged, and only the worker's NEXT ``done`` clears the
verdict (``work_vocab.verdict_after_report``). Until then the worker is still going,
so an answer about its bar is the early answer ``work_verify`` keeps from being read
as an acceptance: a ``pass`` would close the item under the worker mid-retry, and
another ``fail`` would be counted as a second failed attempt.

Driven end to end in a temporary home: the real work-ledger store, the real
``GET /api/work-ledger`` route and the real ``accept_eval`` tool handler. The count is
the items the evaluator was handed.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import work_ledger_helpers
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from work_ledger_helpers import CONDUCTOR

from kiro_crew import mcp_core, mcp_work
from kiro_crew import work_ledger as wl
from kiro_crew import work_verify
from kiro_crew.dashboard.handlers import work_ledger as routes

_isolated_home = work_ledger_helpers._isolated_home


@pytest.fixture
def conductor(tmp_path, monkeypatch):
    """A conductor whose ``accept_eval`` reads its board through the real read route.

    Returns ``(file_bar, handed)``: a builder for a bound item whose ``file`` bar is
    already true, and the id list of every document the evaluator was handed.
    """

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)

    def _get(path: str, *, session_key: str, **_kw: Any) -> dict[str, Any]:
        app = web.Application()
        app["state"] = state
        request = make_mocked_request("GET", path, app=app, headers={"X-Session-Key": session_key})
        request["internal_auth"] = True
        return json.loads(asyncio.run(routes.api_work_ledger_get(request)).text)

    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: CONDUCTOR)
    monkeypatch.setattr(mcp_work, "_get", _get)

    script = mcp_work._skill_script("accept_eval")
    real_evaluate = script.evaluate_document
    handed: list[list[str]] = []

    def _counted(document: dict[str, Any]) -> Any:
        handed.append([str(entry.get("id")) for entry in document.get("items") or []])
        return real_evaluate(document)

    monkeypatch.setattr(script, "evaluate_document", _counted)

    present = tmp_path / "present.txt"
    present.write_text("the worker's file", encoding="utf-8")
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")

    def file_bar(worker: str) -> str:
        item_id = wl.apply_conductor_action(
            CONDUCTOR, "create", title=worker, acceptance={"kind": "file", "path": str(present)}
        )["item"].item_id
        wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=worker)
        return item_id

    return file_bar, handed


def _accept_eval(args: dict[str, Any]) -> dict[str, Any]:
    out = mcp_work._call_tool_inner("accept_eval", mcp_work._validate_args("accept_eval", args))
    return json.loads(out)


def _ruled(file_bar, verdict: str) -> str:
    """An item whose worker said ``done`` once and whose conductor ruled *verdict*,
    a ``fail`` counted as the first failed attempt."""
    item_id = file_bar("chat-worker-a")
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="first try")
    counted = {"fails": 1} if verdict == "fail" else {}
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict=verdict, **counted)
    return item_id


def test_a_done_ruled_fail_and_handed_back_is_not_judged_again(conductor, monkeypatch):
    """Item A's ``done`` was ruled ``fail`` and handed back; item B's worker then says
    ``done``. The patrol's no-argument call judges B alone: A's worker has not said
    ``done`` since the ruling, so A's bar (already true here, as a first fix commit
    can make it) must not come back as a ``pass`` the conductor would close A on."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    file_bar, handed = conductor
    retry = _ruled(file_bar, "fail")
    fresh = file_bar("chat-worker-b")
    wl.apply_worker_report(CONDUCTOR, fresh, status="done", summary="finished")

    out = _accept_eval({})

    assert handed == [[fresh]], (
        f"the evaluator was handed {handed}: item {retry} was ruled fail and handed back "
        f"to its worker, which has not reported done since, yet it was judged again "
        f"and read {[(r['id'], r['verdict']) for r in out['results']]}"
    )
    assert [result["id"] for result in out["results"]] == [fresh]
    # Named, so the conductor reads why it has no verdict instead of asking for one.
    assert [(s["id"], s["why"], s.get("fails")) for s in out["skipped"]] == [
        (retry, work_verify.HANDED_BACK, 1)
    ]


def test_naming_the_ruled_item_still_judges_it(conductor, monkeypatch):
    """The conductor asked for this item by id, so it is judged as asked."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    file_bar, handed = conductor
    retry = _ruled(file_bar, "fail")

    out = _accept_eval({"item_id": retry})

    assert handed == [[retry]]
    assert [(r["id"], r["verdict"]) for r in out["results"]] == [(retry, "pass")]


def test_the_retrys_own_done_is_judged(conductor, monkeypatch):
    """The worker's next ``done`` clears the ``fail``, so the retry is judged again."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    file_bar, handed = conductor
    retry = _ruled(file_bar, "fail")
    wl.apply_worker_report(CONDUCTOR, retry, status="done", summary="retry finished")

    out = _accept_eval({})

    assert handed == [[retry]]
    assert [(r["id"], r["verdict"], r.get("fails")) for r in out["results"]] == [(retry, "pass", 1)]


@pytest.mark.parametrize("verdict", ["pending", "error", "refused"])
def test_only_a_fail_hands_the_done_back(conductor, verdict, monkeypatch):
    """``pending`` asks for a recheck of the same ``done``; ``error`` and ``refused``
    name a bar the conductor fixes. Each is judged again as before."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    file_bar, handed = conductor
    ruled = _ruled(file_bar, verdict)

    _accept_eval({})

    assert handed == [[ruled]]
