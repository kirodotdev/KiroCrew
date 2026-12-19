"""Main's own tests for ``test_session_control_crew.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

import kiro_crew
from kiro_crew import crew_mode, mcp_dashboard
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


#: A GitHub personal access token with a valid checksum, built at runtime so no
#: scanner reads this file as holding one.
PLANTED = github_classic(seed=51)

INSTANCE = "inst-lab"

#: The real owner check, kept before any test stubs it.
_REAL_OWNER_CHECK = crew.owner_unverifiable_reason


class _Content:
    def __init__(self, raw: bytes, fail: bool = False) -> None:
        self._raw = raw
        self._fail = fail

    async def iter_any(self):
        if self._fail:
            raise aiohttp.ClientPayloadError("cut")
        yield self._raw


class StubPeer:
    """The two carrier methods the hub calls, recording every call."""

    def __init__(self, version: str = kiro_crew.__version__) -> None:
        self.version = version
        self.calls: list[dict[str, Any]] = []
        self.replies: dict[tuple[str, str], tuple[int, Any]] = {}
        self.not_connected = False
        self.cut_body = False
        self.content_type = "application/json"

    def reply(self, method: str, path: str, status: int, body: Any) -> None:
        self.replies[(method, path)] = (status, body)

    async def peer_capability(self, instance_id: str, path: str):
        if self.not_connected:
            # The real carrier's spelling (``ssh_tunnel_manager_peer.peer_capability``).
            return False, {"error": "down", "code": "capability_peer_not_connected"}
        return True, {"version": self.version}

    @asynccontextmanager
    async def proxy_request(
        self, instance_id, method, path, *, params=None, data=None, content_type=""
    ):
        if self.not_connected:
            raise ProxyRequestError("proxy_peer_not_connected", "down", http_status=503)
        self.calls.append(
            {
                "instance": instance_id,
                "method": method,
                "path": path,
                "params": dict(params or {}),
                "body": json.loads(data) if data else None,
            }
        )
        status, body = self.replies.get((method, path), (200, {"ok": True}))
        yield SimpleNamespace(
            status=status,
            headers={"Content-Type": self.content_type},
            content=_Content(json.dumps(body).encode(), fail=self.cut_body),
        )


class _Registry:
    def __init__(self, rows) -> None:
        self._rows = rows

    def list(self):
        return list(self._rows)


def _conductor_mode(slot):
    """Make *slot* a conductor mode chat: a root on the configured conductor template."""
    slot.agent = crew_mode.crew_mode_agent()
    slot.agent_kind = "template"
    return slot


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A real state with one connected crew, the switch on, and the caller's tab."""
    state = _make_state(tmp_path)
    peer = StubPeer()
    state.instances_manager = peer
    state.instances_registry = _Registry(
        [SimpleNamespace(id=INSTANCE, name="lab"), SimpleNamespace(id="inst-b", name="other")]
    )
    caller = _busy(_slot(state, "chat-1"))
    _conductor_mode(caller)
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: True)
    # The verb tests stand in an admitting owner check so the rest of the path
    # can be driven; the real one is pinned by the ``*_owner_*`` tests below.
    monkeypatch.setattr(crew, "owner_unverifiable_reason", lambda state: "")
    return SimpleNamespace(state=state, peer=peer, caller=caller)


def _request(state, key: str, *, body: dict | None = None, query: dict | None = None, path=""):
    request = MagicMock()
    request.app = {"state": state}
    request.path = path
    request.method = "GET" if query is not None else "POST"
    request.headers = {"X-Session-Key": key}
    request.query = query or {}
    marks = {"internal_auth": True, "peer_verified": True, "app": ""}
    request.get = lambda k, default=None: marks.get(k, default)

    async def _json():
        return body or {}

    request.json = _json
    return request


_ROUTES = {
    "create": handlers_sc.api_session_control_create,
    "send": handlers_sc.api_session_control_send,
    "stop": handlers_sc.api_session_control_stop,
    "close": handlers_sc.api_session_control_close,
}


def _call(env, verb: str, key: str | None = None, **fields) -> tuple[int, dict]:
    key = key or _key(env.caller)
    if verb == "read":
        req = _request(env.state, key, query={k: str(v) for k, v in fields.items()})
        resp = asyncio.run(handlers_sc.api_session_control_read(req))
    else:
        req = _request(env.state, key, body=fields)
        resp = asyncio.run(_ROUTES[verb](req))
    return resp.status, json.loads(resp.body.decode())


def _create(env, **fields) -> str:
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77", "agent": "kirocrew-worker"})
    status, body = _call(env, "create", crew="lab", **fields)
    assert status == 200, body
    return body["target"]


# ── switch off: nothing changes ──────────────────────────────────────────────


def test_switch_off_advertises_exactly_todays_schemas(monkeypatch):
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: False)
    # The session_harness preview filters `backend`; held on so only `crew` varies here.
    monkeypatch.setattr("kiro_crew.session_harness_preview.session_harness_enabled", lambda: True)
    monkeypatch.setattr("kiro_crew.worker_guidance.enabled", lambda cfg=None: True)
    # `crew_list` is the one row the switch hides outright.
    base = [t for t in mcp_dashboard.TABLE.list() if t["name"] != "crew_list"]
    assert mcp_dashboard._list_tools() == base
    for tool in mcp_dashboard._list_tools():
        assert "crew" not in tool["inputSchema"].get("properties", {})


# ── switch on: each verb lands on its api/chat route ─────────────────────────


def _page(first: int, total: int, roles: list[str]) -> dict:
    """A peer slot-detail page: rows ``[first, first + len(roles))`` of *total*."""
    return {
        "title": "w",
        "next_before": first,
        "total": total,
        "messages": [{"role": r, "content": f"m{first + i}"} for i, r in enumerate(roles)],
    }


def _read_since(env, page: dict, **fields) -> tuple[int, dict]:
    target = _create(env)
    env.peer.calls.clear()
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, page)
    return _call(env, "read", crew="lab", target=target, **fields)


_REQUEST_ID = "0123456789abcdef0123456789abcdef"


# ── the path fence ───────────────────────────────────────────────────────────


# ── redaction ────────────────────────────────────────────────────────────────


# ── the caller rule ──────────────────────────────────────────────────────────


# ── the target fence ─────────────────────────────────────────────────────────


# ── nearby inputs ────────────────────────────────────────────────────────────


# ── wave 5: a work item with no crew ─────────────────────────────────────────
