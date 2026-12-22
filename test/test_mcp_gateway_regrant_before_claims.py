"""After a gatewayd restart the HTTP front's re-grants do not wait for the claim replay.

A restarted daemon's front holds the requests of tokens it does not know for one
grant frame's timeout from listen, and only a re-grant it takes moves that end
(``http_front._extend_regrant_window``). The claim replay sends every live session's
claim one after another, so at many sessions it outlasts that window; a re-grant
sent after it lands when the window has closed, and a request held since listen is
answered ``401``. A grant names its own caller (``http_front.apply_grant``), so the
re-grant pass runs beside the claims, not behind them.

The front's clock is injected: each claim the daemon answers moves it 10 ms.
"""

from __future__ import annotations

import os
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import claim as claim_mod
from kiro_crew.mcp_gateway import http_front, http_session
from kiro_crew.mcp_gateway import manager as manager_mod

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
SESSIONS = 2000
CLAIM_ANSWER_SECS = 0.01
PERSON_TOKEN = "p" * 64


async def _daemon(reader: Any, writer: Any, identity: Any) -> None:
    await reader.readline()


@pytest.fixture
def clock(monkeypatch):
    fake = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(http_front, "time", SimpleNamespace(monotonic=lambda: fake.now))
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    yield fake
    release()
    http_front._GRANTS.clear()


def _person_regrant() -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": PERSON_TOKEN,
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": "stub-person",
        "caller": {"session_key": "dashboard:chat-person", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
        "regrant": True,
    }


@pytest.mark.asyncio
async def test_a_request_held_at_listen_gets_its_re_grant_behind_a_slow_claim_replay(
    monkeypatch, clock
):
    await start_front(_daemon, regrant_pending=True)
    # Each built claim carries its runtime's start token; replay drops one without it.
    claims = OrderedDict(
        (
            f"tok-{n}",
            {"type": "claim", "pid": ME, "pid_start_id": f"start-{n}", "session_key": f"s{n}"},
        )
        for n in range(SESSIONS)
    )
    monkeypatch.setattr(claim_mod, "_SENT_CLAIMS", claims)
    # Lean sessions, fully served on the front by Crew's control plane: their claims
    # may wait beside the re-grants (``http_session.claim_may_wait``).
    lean = {token: http_session._Granted("/sock", {}, 0, ME) for token in claims}
    for record in lean.values():
        record.claim_may_wait = True
    monkeypatch.setattr(http_session, "_GRANTED", lean)
    sent: list[str] = []

    async def _slow_claim(_socket_path: str, frame: dict) -> bool:
        clock.now += CLAIM_ANSWER_SECS
        sent.append(frame["session_key"])
        return True

    landed: list[tuple[int, bool, str]] = []

    async def _regrant(_socket_path: str, _daemon_pid: Any, **_kwargs: Any) -> int:
        # The daemon takes the person's re-grant here, as its control socket would.
        open_then = http_front._in_regrant_window()
        answer = http_front.apply_grant(_person_regrant(), ME, ME)["type"]
        landed.append((len(sent), open_then, answer))
        return 1

    async def _socket_is_up(_path: Path, _timeout: float) -> bool:
        return True

    monkeypatch.setattr(claim_mod, "_send_claim_frame", _slow_claim)
    monkeypatch.setattr(http_session, "regrant_after_restart", _regrant)
    mgr = manager_mod.GatewayManager.__new__(manager_mod.GatewayManager)
    mgr._spec = SimpleNamespace(socket_path=Path("/sock"))
    monkeypatch.setattr(mgr, "_wait_for_socket", _socket_is_up)
    try:
        await mgr._replay_bindings_when_ready()
        # The re-grant landed inside the window that held the person's request...
        assert landed == [(0, True, "http-granted")]
        # ...and every claim was still replayed for the stubs.
        assert len(sent) == SESSIONS
        headers = {
            "Host": f"127.0.0.1:{http_front.http_port()}",
            "Authorization": f"Bearer {PERSON_TOKEN}",
        }
        request = SimpleNamespace(headers=headers)
        assert http_front._authorized(request) is not None
    finally:
        await http_front.stop()
