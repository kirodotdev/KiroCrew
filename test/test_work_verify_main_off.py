"""Main's own tests for ``test_work_verify.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew import mcp_core, mcp_work, mcp_work_once
from kiro_crew.validation import ValidationError

_RESEND_FIELDS = (mcp_work_once.REQUEST_ID_FIELD, mcp_work_once.ATTEMPT_FIELD)

ITEM_A = "it_0000000a"
ITEM_B = "it_0000000b"
ITEM_C = "it_0000000c"


def _row(item_id: str, status: str | None = "done", **fields: Any) -> dict[str, Any]:
    row = {
        "item_id": item_id,
        "state": "open",
        "status": status,
        "acceptance": {"kind": "file", "path": f"/work/{item_id}.txt"},
        "worker_session_key": f"chat-{item_id}",
    }
    row.update(fields)
    return row


def _board(*rows: dict[str, Any], not_concrete: tuple[str, ...] = ()) -> dict[str, Any]:
    """A full ledger read: the rows, and the batch the read route composes from them
    (every open item whose bar is concrete, whatever its status)."""
    batch = [
        {"id": row["item_id"], "accept": row["acceptance"], "status": row["status"]}
        for row in rows
        if row["state"] == "open" and row["item_id"] not in not_concrete
    ]
    return {"conductor": {}, "items": list(rows), "accept_batch": {"items": batch}}


def _ids(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["id"] for entry in entries]


# ── which items the evaluator is handed ──────────────────────────────────────


# ── what rides back beside an answer ─────────────────────────────────────────


# ── accept_eval with no document ─────────────────────────────────────────────


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    """A caller whose ledger read answers a board of real ``file`` bars.

    Returns ``(board, reads)``: the board the read hands back (replace its contents to
    change the case) and every path read, with the key it was read as.
    """
    present = tmp_path / "present.txt"
    present.write_text("x", encoding="utf-8")
    board = _board(
        _row(ITEM_A, acceptance={"kind": "file", "path": str(present)}),
        _row(ITEM_B, "progress", acceptance={"kind": "file", "path": str(present)}),
        _row(ITEM_C, acceptance={"kind": "file", "path": str(tmp_path / "absent.txt")}),
    )
    reads: list[tuple[str, str]] = []

    def _get(path: str, *, session_key: str, **_kw: Any) -> dict[str, Any]:
        reads.append((path, session_key))
        return board

    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-conductor")
    monkeypatch.setattr(mcp_work, "_get", _get)
    return board, reads


def _call(name: str, args: dict[str, Any]) -> str:
    return mcp_work._call_tool_inner(name, mcp_work._validate_args(name, args))


def test_with_no_document_the_callers_done_items_are_evaluated(ledger):
    """One read of the caller's own ledger, as the caller, feeds the evaluator: the
    two ``done`` items get a verdict each and the one still in progress gets none,
    though its bar is already true."""
    _board_doc, reads = ledger
    out = json.loads(_call("accept_eval", {}))
    assert reads == [("/api/work-ledger", "chat-conductor")]
    assert [(r["id"], r["verdict"]) for r in out["results"]] == [(ITEM_A, "pass"), (ITEM_C, "fail")]
    assert "skipped" not in out, "nothing was left out that the caller is owed a reason for"


def test_a_worker_that_never_reports_leaves_nothing_to_evaluate(ledger):
    board, _reads = ledger
    board["items"] = [_row(ITEM_A, None)]
    board["accept_batch"] = {"items": [{"id": ITEM_A, "accept": {"kind": "file"}, "status": None}]}
    assert json.loads(_call("accept_eval", {})) == {"results": []}


class _SlowRoute:
    """A gateway socket that answers only a read whose timeout covers the route.

    Raises what a real read timeout raises (``TimeoutError("timed out")``), so the
    tool's text comes from the real ``_get`` / ``_send`` plumbing."""

    def __init__(self, route_seconds: float) -> None:
        self.route_seconds = route_seconds
        self.timeouts: list[float] = []

    def __call__(self, req: Any, timeout: float, *, unix_socket_path: str | None = None) -> Any:
        self.timeouts.append(float(timeout))
        if float(timeout) < self.route_seconds:
            raise TimeoutError("timed out")
        body = json.dumps({"conductor": {}, "items": []}).encode()

        class _Response:
            def __enter__(self) -> "_Response":
                return self

            def __exit__(self, *_exc: object) -> bool:
                return False

            def read(self) -> bytes:
                return body

        return _Response()


def test_accept_eval_still_takes_no_field_that_names_a_command():
    defs = {t["name"]: t for t in mcp_work._list_tools()}
    assert set(defs["accept_eval"]["inputSchema"]["properties"]) == {"items", "item_id"}
    assert "required" not in defs["accept_eval"]["inputSchema"]
    with pytest.raises(ValidationError):
        mcp_work._validate_args("accept_eval", {"item_id": "../../etc"})
    with pytest.raises(ValidationError):
        mcp_work._validate_args("accept_eval", {"argv": ["rm"]})


# ── a close that carries its verdict ─────────────────────────────────────────


@pytest.fixture
def writes(monkeypatch):
    """Every record write, as the route saw it; ``refuse`` maps an action to the
    refusal that write gets instead."""
    seen: list[tuple[str, dict[str, Any], str]] = []
    refuse: dict[str, dict[str, Any]] = {}

    def _post(path: str, payload: dict[str, Any], *, session_key: str, **_: Any) -> dict[str, Any]:
        refusal = refuse.get(payload["action"])
        if refusal is not None:
            return refusal
        # The per-write resend id is ``test_work_report_lost_reply``'s subject.
        payload = {k: v for k, v in payload.items() if k not in _RESEND_FIELDS}
        seen.append((path, dict(payload), session_key))
        state = payload.get("state", "open")
        return {"action": payload["action"], "item": {"item_id": ITEM_A, "state": state}}

    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-conductor")
    monkeypatch.setattr(mcp_work, "_post", _post)
    return seen, refuse


# ── the shapes a conductor writes a bar from ─────────────────────────────────
