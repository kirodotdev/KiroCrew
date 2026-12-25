"""With the runtime fabric on, ``accept_eval`` and the summary read are fitted to the
``read_budget`` the read names, as main fits every other ledger read.

Each of the fabric's two reads is fitted after its own answer is built, so a caller on
KAS (whose engine cuts a tool result near 30,000 characters) never gets a reply past
that budget. The
reference for ``accept_eval`` is main's own ``mcp_work._accept_eval`` given the same
board and budget: the fabric's reply must be that text, byte for byte. The summary read
is checked end to end, from the route's reply to the tool's text.
"""

from __future__ import annotations

import asyncio
import copy
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import mcp_core, mcp_work, work_board_summary
from kiro_crew import work_ledger as wl
from kiro_crew.acp.types import PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_KAS
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.mcp_shared_calls import DeferredTool, drive_deferred
from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY
from kiro_crew.validation import build_tool_response

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CONDUCTOR = "chat-1-conductor"


def _row(index: int, path: str, summary: str) -> dict[str, Any]:
    return {
        "item_id": f"it_{index:08x}",
        "state": "open",
        "status": "done",
        "acceptance": {"kind": "file", "path": path},
        "worker_session_key": f"chat-w{index}",
        "summary": summary,
        "pr": index,
    }


def _board(count: int, tmp_path: Any, summary: str = "s" * 400) -> dict[str, Any]:
    """A caller's ledger read: *count* done items, a third of them with a missing file."""
    present = tmp_path / "present.txt"
    present.write_text("x", encoding="utf-8")
    rows = [
        _row(i, str(present if i % 3 else tmp_path / "absent.txt"), summary) for i in range(count)
    ]
    batch = [{"id": r["item_id"], "accept": r["acceptance"], "status": "done"} for r in rows]
    return {"conductor": {}, "items": rows, "accept_batch": {"items": batch}}


def _tool(monkeypatch: pytest.MonkeyPatch, board: dict[str, Any], args: dict[str, Any]) -> str:
    """``accept_eval`` as the tool answers it, fed *board* by a stand-in for the route."""
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-conductor")
    monkeypatch.setattr(mcp_work, "_get", lambda path, **_kw: copy.deepcopy(board))
    out = mcp_work._call_tool_inner("accept_eval", mcp_work._validate_args("accept_eval", args))
    return drive_deferred(out) if isinstance(out, DeferredTool) else out


def _main(board: dict[str, Any], args: dict[str, Any], budget: int) -> dict[str, Any]:
    """What main's ``accept_eval`` answers for the same board, args and budget."""
    return json.loads(mcp_work._accept_eval(args, copy.deepcopy(board), budget))


def _same_as_main(text: str, board: dict[str, Any], args: dict[str, Any], budget: int) -> None:
    """*text* is main's reply for *budget*, plus the fabric's own ``left`` field.

    ``left`` rides in the document before it is fitted, so it counts toward the budget:
    when the budget is tight main keeps at most one more result than the fabric does.
    """
    out, want = json.loads(text), _main(board, args, budget)
    assert out.pop("left") == 0
    # Under a budget smaller than the reply's own hint, main's reply is over it too.
    if len(json.dumps(want, indent=2, ensure_ascii=False)) <= budget:
        assert len(text) <= budget
    for key in ("truncated", "truncation_hint", "elided_acceptance_for", "row_facts_omitted"):
        assert out.get(key) == want.get(key), key
    got = [r["id"] for r in out["results"]]
    kept = [r["id"] for r in want["results"]]
    assert got == kept[: len(got)] and len(got) >= len(kept) - 1
    if len(got) == len(kept):
        assert out == want


@pytest.mark.parametrize("count", [1, 3, 300])
@pytest.mark.parametrize("budget", [None, 29_000, 8_000, 300])
def test_a_ledger_fed_reply_is_main_s_reply_for_the_budget_the_read_names(
    monkeypatch, tmp_path, count, budget
):
    """No budget named, one that cuts, one smaller than a single answer, and one the
    reply stays under: the fabric answers exactly what main's fitting answers."""
    board = _board(count, tmp_path)
    named = {} if budget is None else {"read_budget": budget}
    text = _tool(monkeypatch, {**board, **named}, {})
    _same_as_main(text, board, {}, mcp_work._READ_BUDGET_CHARS if budget is None else budget)
    assert "read_budget" not in json.loads(text)


def test_a_call_that_names_no_budget_takes_main_s_default(monkeypatch, tmp_path):
    """``accept_eval_on`` and ``ledger_eval`` called without a budget fit to 90,000."""
    from kiro_crew import mcp_work_eval

    board = _board(300, tmp_path)
    monkeypatch.setattr(mcp_work, "_get", lambda *a, **k: {})
    for build in (
        lambda: mcp_work_eval.accept_eval_on({}, copy.deepcopy(board), True, "chat-c"),
        lambda: mcp_work_eval.ledger_eval({}, copy.deepcopy(board), "chat-c"),
    ):
        text = drive_deferred(build())
        _same_as_main(text, board, {}, mcp_work._READ_BUDGET_CHARS)
        assert 29_000 < len(text) <= mcp_work._READ_BUDGET_CHARS


def test_a_cut_reply_on_a_kas_budget_is_whole_json_that_names_what_it_left_out(
    monkeypatch, tmp_path
):
    board = _board(300, tmp_path)
    text = _tool(monkeypatch, {**board, "read_budget": KAS_SKILL_READ_CAPACITY}, {})
    out = json.loads(text)
    assert len(text) <= KAS_SKILL_READ_CAPACITY
    assert out["truncated"] is True and "truncation_hint" in out
    # Main's order: the stored bars, then the row facts, then the last results.
    assert out["row_facts_omitted"] is True
    kept = [r["id"] for r in out["results"]]
    assert kept + out["omitted"] == [r["item_id"] for r in board["items"]]


def test_one_item_by_id_is_fitted_the_same_way(monkeypatch, tmp_path):
    board = _board(40, tmp_path, summary="é" * 400)
    pick = {"item_id": board["items"][7]["item_id"]}
    for budget in (None, 600):
        named = {} if budget is None else {"read_budget": budget}
        text = _tool(monkeypatch, {**board, **named}, pick)
        _same_as_main(text, board, pick, mcp_work._READ_BUDGET_CHARS if budget is None else budget)


def test_non_ascii_text_and_a_very_long_summary_are_fitted_by_what_is_sent(monkeypatch, tmp_path):
    board = _board(30, tmp_path, summary="日本語の報告" * 400)
    board["items"][0]["summary"] = "長" * 60_000
    text = _tool(monkeypatch, {**board, "read_budget": 12_000}, {})
    _same_as_main(text, board, {}, 12_000)
    assert len(text) <= 12_000


def test_a_document_of_the_callers_own_items_is_not_fitted_to_the_ledger_read(
    monkeypatch, tmp_path
):
    """Items passed as a document read no ledger, so there is no budget to name: the
    answer is main's, which fits nothing."""
    present = tmp_path / "present.txt"
    present.write_text("x", encoding="utf-8")
    items = [{"id": f"d{i}", "accept": {"kind": "file", "path": str(present)}} for i in range(5)]
    board = _board(2, tmp_path)
    text = _tool(monkeypatch, {**board, "read_budget": 100}, {"items": items})
    assert text == mcp_work._accept_eval({"items": items}, None)
    assert [r["verdict"] for r in json.loads(text)["results"]] == ["pass"] * 5


def test_a_settle_reply_is_fitted_to_the_budget_the_read_names(monkeypatch, tmp_path):
    """A settle that fails many items lists them under ``not_settled``; that list is cut
    to the read's budget, not to the 90,000 default."""
    board = _board(120, tmp_path, summary="t" * 100)
    for row in board["items"]:
        row["acceptance"]["path"] = str(tmp_path / "absent.txt")
    for entry in board["accept_batch"]["items"]:
        entry["accept"]["path"] = str(tmp_path / "absent.txt")
    monkeypatch.setattr(mcp_work, "_post", lambda *a, **k: {"ok": True})
    whole = _tool(monkeypatch, board, {"settle": True})
    assert len(whole) > 6_000 and "truncated" not in json.loads(whole)
    text = _tool(monkeypatch, {**board, "read_budget": 6_000}, {"settle": True})
    out = json.loads(text)
    assert len(text) <= 6_000 and out["truncated"] is True
    assert len(out["not_settled"]) + len(out["omitted"]) == 120


# ---- the summary read -------------------------------------------------------------


def _summary_board(count: int) -> list[str]:
    """*count* open items nobody works on (each needs the conductor), long decisions."""
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    ids = []
    for index in range(count):
        item_id = wl.apply_conductor_action(
            CONDUCTOR,
            "create",
            title=f"item {index} " + "t" * 180,
            acceptance={"kind": "human_approval"},
        )["item"].item_id
        ids.append(item_id)
    return ids


def _summary_text(monkeypatch: pytest.MonkeyPatch, state: Any, label: str, limit: int) -> str:
    """The text a model on the engine *label* receives for a ``summary=true`` read."""

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: CONDUCTOR)
    monkeypatch.setattr("kiro_crew.agent_discovery.served_provider_label", lambda served: label)
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "GET",
        f"/api/work-ledger?summary=true&limit={limit}",
        app=app,
        headers={"X-Session-Key": CONDUCTOR},
    )
    request["internal_auth"] = True
    response = asyncio.run(routes.api_work_ledger_get(request))
    assert response.status == 200, response.text
    monkeypatch.setattr(mcp_work, "_get", lambda path, **_kw: json.loads(response.text))
    out = mcp_work._call_tool("work_ledger_read", {"summary": True, "limit": limit})
    return build_tool_response(out)["content"][0]["text"]


@pytest.mark.parametrize("count", [1, 300])
def test_a_summary_page_on_kas_is_fitted_to_its_cut_and_moves_its_cursor_back(
    tmp_path, monkeypatch, count
):
    ids = _summary_board(count)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)

    whole = _summary_text(monkeypatch, state, PROVIDER_LABEL_DEFAULT, 100)
    doc = json.loads(whole)
    assert "read_budget" not in doc and "page_cut" not in doc
    assert len(doc["needs_you"]) == min(count, 100)

    text = _summary_text(monkeypatch, state, PROVIDER_LABEL_KAS, 100)
    cut = json.loads(text)
    assert "read_budget" not in cut
    if len(whole) <= KAS_SKILL_READ_CAPACITY:
        assert text == whole
        return
    assert len(whole) > KAS_SKILL_READ_CAPACITY and len(text) <= KAS_SKILL_READ_CAPACITY
    kept = cut["needs_you"]
    assert kept == doc["needs_you"][: len(kept)] and cut["page_cut"] == len(doc["needs_you"]) - len(
        kept
    )
    assert cut["next_after"] == work_board_summary.cursor_of(kept[-1])
    assert cut["counts"] == doc["counts"] and cut["reconcile"] == doc["reconcile"]
    assert set(r["item_id"] for r in kept) <= set(ids)


def test_fit_summary_takes_the_budget_the_page_names_and_main_s_default_otherwise():
    rows = [
        {"item_id": f"it_{n:08x}", "state": "open", "title": "t" * 300, "decision": "d" * 300}
        for n in range(150)
    ]
    page = work_board_summary.build(rows, {}, limit=150)
    default = work_board_summary.fit_summary(copy.deepcopy(page))
    assert default == work_board_summary.fit_summary(
        copy.deepcopy(page), mcp_work._READ_BUDGET_CHARS
    )
    named = work_board_summary.fit_summary({**copy.deepcopy(page), "read_budget": 20_000})
    assert named == work_board_summary.fit_summary(copy.deepcopy(page), 20_000)
    assert len(named) <= 20_000 < len(default) and "read_budget" not in json.loads(named)
    # A budget smaller than one row keeps that one row, as a call with the argument does.
    tiny = json.loads(work_board_summary.fit_summary({**copy.deepcopy(page), "read_budget": 10}))
    assert len(tiny["needs_you"]) == 1
