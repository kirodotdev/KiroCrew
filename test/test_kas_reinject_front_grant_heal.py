"""With the Runtime Fabric on, the re-inject compare sees a lost grant and a served stub's argv.

Two gaps the grant-token normalization (``mcp_projection_fingerprint``) would leave:

* a resident session whose grant record the gateway dropped (a re-grant refused after
  a gatewayd restart) holds a token the front refuses; its next MCP write must reload
  it, as it did before the normalization (``http_session.grant_lost``);
* a stub the front serves is an ``http`` element on the wire, so its argv (approval
  mode, sandbox mode, target) is digested from the grant's own ``servers``.

gatewayd is in process: the gateway's grant and revoke frames go straight to
``http_front.apply_grant`` / ``apply_revoke``; whether the front admits a token is
``http_front._live_grant``, the check its HTTP handler runs. Every token is made up.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from test_kas_reinject_keeps_http_front_grant import _World

from kiro_crew.acp.types import METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD
from kiro_crew.mcp_gateway import http_front, http_session

#: The Runtime Fabric's own behaviour.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWNER = 9191
DAEMON = 77
LOAD = [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


def _stub(name: str, approval: str = "yolo", sandbox: str = "standard") -> dict[str, Any]:
    args = [
        "-m", http_session.STUB_MODULE,
        "--server", name, "--agent", "a", "--target-command", "/bin/true",
        "--work-dir", "/tmp", "--approval-mode", approval, "--sandbox-mode", sandbox,
    ]  # fmt: skip
    return {"name": name, "command": "/venv/bin/python", "args": args, "env": []}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    w = _World(monkeypatch)
    w.pooled = [_stub("docs"), _stub("web")]

    async def grant(socket_path: str, frame: dict[str, Any]) -> tuple:
        answer = http_front.apply_grant(frame, OWNER, OWNER)
        if answer.get("type") != "http-granted":
            return 0, 0, [], []
        return answer["port"], answer["daemon_pid"], answer["served"], answer["per_chat"]

    async def revoke(socket_path: str, stub: str) -> None:
        w.revoked.append(stub)
        http_front.apply_revoke({"stub_session_token": stub}, OWNER, OWNER)

    from kiro_crew.mcp_gateway import folder_scope

    monkeypatch.setattr(http_front, "_GRANTS", {})
    monkeypatch.setitem(http_front._STATE, "port", w.port)
    monkeypatch.setitem(http_front._STATE, "backend_up", lambda register: True)
    monkeypatch.setattr(http_front, "_daemon_pid", lambda: DAEMON)
    monkeypatch.setattr(http_front, "_open_ahead", lambda grant: None)
    monkeypatch.setattr(folder_scope, "record_session_folder", lambda *a, **k: None)
    monkeypatch.setattr(http_session, "_grant", grant)
    monkeypatch.setattr(http_session, "_revoke", revoke)
    monkeypatch.setattr(
        http_session,
        "build_claim_frame",
        lambda pid, key, channel, stub, work_dir="": {
            "caller": {"session_key": key},
            "pid": os.getpid(),
            "pid_start_id": None,
            "stub_session_token": stub,
        },
    )
    return w


def _session_token(world: _World) -> str:
    """The bearer the live session's front elements carry: what KAS presents."""
    for e in world.last_servers:
        if e.get("type") == "http":
            return str(e["headers"][0]["value"]).split(" ", 1)[1]
    return ""


def _front_admits(token: str) -> bool:
    return http_front._live_grant(http_front.token_digest(token)) is not None


@pytest.mark.asyncio
async def test_a_lost_grant_record_reloads_on_the_next_write(world) -> None:
    resident = await world.start()
    token = _session_token(world)
    assert _front_admits(token)
    # gatewayd restarted and refused the re-grant: it holds no grant, and the
    # gateway dropped its record (``regrant_after_restart``).
    http_front._GRANTS.clear()
    http_session._GRANTED.pop(resident, None)
    assert not _front_admits(token)

    await world.reinject()

    assert world.sent == LOAD
    assert _front_admits(_session_token(world))
    world.sent.clear()
    await world.reinject()
    assert world.sent == []


@pytest.mark.asyncio
async def test_a_grant_gatewayd_dropped_while_the_record_stays_is_kept_as_is(world) -> None:
    # Not healed here: the gateway's record says the grant is live, and only
    # gatewayd knows otherwise (an idle grant dropped from a full table).
    await world.start()
    token = _session_token(world)
    http_front._drop(http_front.token_digest(token))

    await world.reinject()

    assert world.sent == []
    assert not _front_admits(_session_token(world))


@pytest.mark.asyncio
async def test_an_unchanged_write_still_sends_nothing(world) -> None:
    resident = await world.start()

    await world.reinject()

    assert world.sent == []
    assert _front_admits(_session_token(world))
    assert list(http_session._GRANTED) == [resident]


def _approval(world: _World) -> None:
    world.pooled[0] = _stub("docs", approval="interactive")


def _sandbox(world: _World) -> None:
    world.pooled[0] = _stub("docs", sandbox="strict")


def _target(world: _World) -> None:
    args = world.pooled[0]["args"]
    args[args.index("/bin/true")] = "/bin/false"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_approval, _sandbox, _target])
async def test_a_served_stubs_argv_change_reloads(world, change) -> None:
    await world.start()
    change(world)

    await world.reinject()

    assert world.sent == LOAD
    # The session now runs under a grant built from the new argv.
    grant = http_front._GRANTS[http_front.token_digest(_session_token(world))]
    docs = grant.registers["docs"]
    assert (docs.get("approval_mode"), docs.get("sandbox_mode")) == {
        _approval: ("interactive", "standard"),
        _sandbox: ("yolo", "strict"),
        _target: ("yolo", "standard"),
    }[change]
    stub = world.provider._handle.stub_session_token
    assert ("/bin/false" in http_session.granted_frame(stub)["servers"]["docs"]) is (
        change is _target
    )
