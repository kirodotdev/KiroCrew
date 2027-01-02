"""A broadcast row keeps a target's unconfirmed fence lift, so the caller does not resend.

``send_to_target`` flags a creator send whose hand-over fence lift did not reach disk
(``fence_lift_unconfirmed``). The broadcast builds each target's row from that reply,
and the tool reads the row to tell the caller the message was delivered.
"""

from __future__ import annotations

import pytest
from test_session_broadcast_budget import _route

from kiro_crew.dashboard import session_control as sc


@pytest.fixture(autouse=True)
def _enabled(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


def test_a_broadcast_row_keeps_an_unconfirmed_fence_lift(tmp_path):
    async def _send(_state, **kwargs):
        target = kwargs["target"]
        reply = {"ok": True, "target": target, "started": True, "steered": False}
        if target == "chat-2":
            reply["fence_lift_unconfirmed"] = True
        return reply

    status, reply = _route(
        tmp_path, {"message": "m", "mode": "queue", "targets": ["chat-2", "chat-3"]}, _send
    )

    assert status == 200
    rows = {row["target"]: row for row in reply["results"]}
    assert rows["chat-2"]["fence_lift_unconfirmed"] is True
    assert "fence_lift_unconfirmed" not in rows["chat-3"]
