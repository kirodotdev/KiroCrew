"""``deliverables`` from the ``work_report`` MCP tool, through ``/api/work-ledger/report``,
to the store.

The store half is ``test_work_ledger_deliverable_wake.py``. This one pins the hops in
front of it: the tool's payload allowlist forwards ``deliverables`` and drops a key it
does not own, and the route redacts a signed URL's signature before the store keeps
the row.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import mcp_core, mcp_work
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.validation import WORK_REPORT_SCHEMA, validate_tool_args

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"
SIGNATURE = "8f3a1b2c4d5e6f708192a3b4c5d6e7f8091a2b3c4d5e6f708192a3b4c5d6e7f8"
SIGNED = (
    "https://b.s3.amazonaws.com/v.mp4"
    f"?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature={SIGNATURE}"
)


class _Slot:
    def __init__(self, created_by: str) -> None:
        self._created_by = created_by
        self.workspace = "default"
        self.running = False


@pytest.fixture(autouse=True)
def _open_routes(tmp_path, _floor_monkeypatch):
    mp = _floor_monkeypatch
    mp.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    routes._BOARD_LOCKS._locks.clear()

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    mp.setattr(routes, "_recognize_session", _recognized)
    mp.setattr(routes, "_is_restricted_session", lambda *a: False)
    mp.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    mp.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    mp.setattr(routes.crew_log_emit, "enabled", lambda: True)
    mp.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    yield
    routes._BOARD_LOCKS._locks.clear()


def _req(path: str, body: Any, sk: str, slots: dict[str, _Slot]) -> web.Request:
    app = web.Application()
    state = MagicMock()
    state.get_slot = MagicMock(side_effect=lambda key: slots.get(key))
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


def test_a_tool_report_carries_its_deliverables_to_the_store_redacted(monkeypatch):
    slots: dict[str, _Slot] = {}

    async def _call(handler, path: str, sk: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = await handler(_req(path, body, sk, slots))
        out = json.loads(resp.text)
        assert resp.status == 200, out
        return out

    async def _bind() -> str:
        rec = routes.api_work_ledger_record
        path = "/api/work-ledger/record"
        await _call(rec, path, CONDUCTOR, {"action": "goal", "goal": "shots", "round": 1})
        created = await _call(
            rec,
            path,
            CONDUCTOR,
            {"action": "create", "title": "shots", "acceptance": {"kind": "human_approval"}},
        )
        item_id = str(created["item"]["item_id"])
        slots[WORKER] = _Slot(created_by=CONDUCTOR)
        bind = {"action": "bind", "item_id": item_id, "worker_session_key": WORKER}
        await _call(rec, path, CONDUCTOR, bind)
        return item_id

    item_id = asyncio.run(_bind())

    # The tool's hop: what it puts on the wire.
    sent: dict[str, Any] = {}

    def _fake_post(path: str, body: dict | None = None, **k: Any) -> dict:
        sent.update(path=path, body=dict(body or {}))
        return {"ok": True, "status": "progress", "item_id": item_id}

    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: WORKER)
    monkeypatch.setattr(mcp_work, "_post", _fake_post)
    args = validate_tool_args(
        {"status": "progress", "summary": "shots ready", "deliverables": ["/tmp/a.png", SIGNED]},
        WORK_REPORT_SCHEMA,
    )
    mcp_work._call_tool_inner("work_report", {**args, "item_id": "it_deadbeef"})
    assert sent["path"] == "/api/work-ledger/report"
    assert sent["body"]["deliverables"] == ["/tmp/a.png", SIGNED]
    assert "item_id" not in sent["body"], "the allowlist drops a key the tool does not own"

    # The route's hop: the same body, to the store.
    asyncio.run(_call(routes.api_work_report, sent["path"], WORKER, sent["body"]))
    refs = [row["ref"] for row in wl.read_work_item(CONDUCTOR, item_id).deliverables]
    assert refs[1] == "/tmp/a.png"
    assert SIGNATURE not in refs[0]
    assert refs[0].startswith("https://b.s3.amazonaws.com/v.mp4?X-Amz-Algorithm=")
    assert "X-Amz-Signature=[REDACTED" in refs[0]
