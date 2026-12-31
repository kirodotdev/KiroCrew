"""A ``session_send`` whose arguments the tool's schema cleans still gets its card.

The tool server validates the call (``validate_field`` runs ``sanitize_string``:
edge whitespace trimmed, NFC, hidden characters dropped) and POSTs the CLEANED
``target`` and ``message`` with ``receipt: true``; the gateway parks the receipt
under the digest of what it was posted. The caller's turn claims it under the
digest of the call's RAW ``rawInput``. A message the model ended with a newline
(or a target typed with a leading space) digests differently on the two sides,
so the receipt is never claimed and the sender's row draws the plain tool line
instead of the outgoing session-message card.

Drives the real pieces end to end: the dashboard server's schema
(``mcp_dashboard.TABLE.validate``, exactly what ``ToolTable.call`` hands the
body), the real ``_run_session_send`` body, the real
``POST /api/session-control/send`` handler, and the turn-side
``session_send_receipts.call_selector`` + ``claim``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.dashboard import session_send_receipts


@pytest.fixture(autouse=True)
def _clean_receipts():
    session_send_receipts.reset()
    yield
    session_send_receipts.reset()


CASES = [
    # A multi-line instruction the model closed with a newline.
    ({"target": "Planner", "message": "Rebase onto main and rerun the tests.\n"}),
    # A target typed with a leading space.
    ({"target": " Planner", "message": "go"}),
    # A decomposed accent (e + U+0301), which NFC composes.
    ({"target": "Planner", "message": "Ship the cafe\u0301 page"}),
    # A zero-width space, which the sanitizer drops.
    ({"target": "Planner", "message": "go\u200b"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", CASES)
async def test_a_send_the_schema_cleaned_is_still_claimed_by_its_call(raw, monkeypatch):
    from kiro_crew import mcp_dashboard
    from kiro_crew import mcp_dashboard_session_runs as runs
    from kiro_crew.dashboard.handlers import session_control as handler

    # 1. The tool server: validate exactly as ``ToolTable.call`` does, run the body.
    posted: dict = {}

    def _post(path, body, **_kw):
        assert path == "/api/session-control/send"
        posted.update(body)
        return {"ok": True, "target": "chat-9", "started": True}

    ctx = MagicMock()
    ctx.client.post.side_effect = _post
    reply = runs._run_session_send(mcp_dashboard.TABLE.validate("session_send", dict(raw)), ctx)
    assert reply.startswith("\U0001f4e8 Delivered")
    assert posted["receipt"] is True

    # 2. The gateway route handles that very body and parks the receipt.
    request = MagicMock()
    request.headers = {"X-Session-Key": "dashboard:chat-1"}
    request.app = {"state": MagicMock()}
    request.json = AsyncMock(side_effect=lambda: dict(posted))
    monkeypatch.setattr(handler, "_require_internal", AsyncMock(return_value=None))
    monkeypatch.setattr(handler, "_body", AsyncMock(side_effect=lambda _r: dict(posted)))
    monkeypatch.setattr(
        handler.work_ledger_routes, "read_send_handback", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        handler.sc,
        "revive_own_archived_worker",
        AsyncMock(side_effect=lambda s, k, t, **_: (t, False)),
    )
    monkeypatch.setattr(
        handler.sc,
        "send_to_target",
        AsyncMock(return_value={"ok": True, "target": "chat-9", "started": True}),
    )
    monkeypatch.setattr(handler, "_add_worker_capabilities", AsyncMock(return_value=None))
    resp = await handler.api_session_control_send(request)
    assert resp.status == 200

    # 3. The caller's turn digests the call's RAW input (the ACP rawInput) and claims.
    key = session_send_receipts.call_selector(dict(raw))
    assert key
    assert session_send_receipts.claim("dashboard:chat-1", key) == {
        "outcome": "delivered",
        "target": "chat-9",
    }
