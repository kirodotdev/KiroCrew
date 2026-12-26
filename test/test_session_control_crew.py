"""``crew=`` on the five session tools (rfc-conductor-remote-dispatch.md, wave 1).

Drives the real ``/api/session-control/*`` handlers with a stubbed request, a real
dashboard state and a stub peer that records every call the hub makes over the
tunnel carrier. Pinned here:

* switch off (the default): the advertised schemas are unchanged, and a call
  carrying ``crew`` is refused ``remote_dispatch_disabled`` with no peer call;
* switch on: each verb lands on the ``api/chat`` route RFC §1 names, with
  ``agent``/``model`` passed through, ``memory_mode`` always on the create, and no
  ``agent`` sent when none was given;
* a path outside the proxy allowlist is refused server-side, and a hostile peer
  slot key never becomes a path;
* a credential planted in a peer reply reaches the caller redacted;
* a non-owner caller and a peer slot this caller did not dispatch are refused;
* nearby inputs: unknown, ambiguous and disconnected crews; a version-skewed crew
  still dispatches, and a call it does not know names both versions.
"""

from __future__ import annotations

import asyncio
import json
import logging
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
from kiro_crew.config.section_builders import _build_work_ledger_config
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import remote_dispatch_routes as crew
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.peer_redaction import redact_peer_text
from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError
from kiro_crew.mcp_session_crew import CREW_TOOLS, with_crew_schema
from kiro_crew.remote_dispatch import REMOTE_DISPATCH_DISABLED
from kiro_crew.testing.synthetic_credentials import github_classic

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


def test_the_switch_defaults_off_and_reads_only_a_real_bool():
    assert _build_work_ledger_config({}).remote_dispatch is False
    assert _build_work_ledger_config({"remote_dispatch": True}).remote_dispatch is True
    assert _build_work_ledger_config({"remote_dispatch": "true"}).remote_dispatch is False
    assert _build_work_ledger_config({"remote_dispatch": True, "max_depth": 3}).max_depth == 3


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


def test_switch_on_adds_crew_to_the_five_tools_only(monkeypatch):
    monkeypatch.setattr("kiro_crew.remote_dispatch.remote_dispatch_enabled", lambda: True)
    monkeypatch.setattr("kiro_crew.session_harness_preview.session_harness_enabled", lambda: True)
    monkeypatch.setattr("kiro_crew.worker_guidance.enabled", lambda cfg=None: True)
    listed = {t["name"]: t for t in mcp_dashboard._list_tools()}
    base = {t["name"]: t for t in mcp_dashboard.TABLE.list()}
    for name, tool in listed.items():
        has = "crew" in tool["inputSchema"].get("properties", {})
        assert has is (name in CREW_TOOLS), name
        if name not in CREW_TOOLS:
            assert tool == base[name]
    # The table's own descriptors are not mutated by the overlay.
    assert all(
        "crew" not in t["inputSchema"].get("properties", {}) for t in mcp_dashboard.TABLE.list()
    )
    assert with_crew_schema([{"name": "x"}], False) == [{"name": "x"}]


@pytest.mark.parametrize(
    "verb, fields",
    [
        ("create", {"crew": "lab"}),
        ("create", {"crew": "lab", "agent": "kirocrew-worker", "agent_kind": "template"}),
        ("send", {"crew": "lab", "target": "chat-77", "message": "hi"}),
        ("read", {"crew": "lab", "target": "chat-77"}),
        ("stop", {"crew": "lab", "target": "chat-77"}),
        ("close", {"crew": "lab", "target": "chat-77"}),
        ("send", {"crew": None, "target": "chat-77", "message": "hi"}),
    ],
)
def test_switch_off_refuses_any_crew_call_typed_with_no_peer_call(env, monkeypatch, verb, fields):
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
    status, body = _call(env, verb, **fields)
    assert (status, body["code"]) == (403, REMOTE_DISPATCH_DISABLED)
    assert env.peer.calls == []


def test_a_call_without_crew_never_enters_the_crew_path(env, monkeypatch):
    async def _boom(*a, **k):
        raise AssertionError("local call routed to the crew handler")

    monkeypatch.setattr(crew, "handle_crew_call", _boom)
    target = _slot(env.state, "chat-2")
    status, body = _call(env, "stop", target=target.key)
    # The local verb answered (an idle target has nothing to stop).
    assert status == 200 and "crew" not in body, body
    assert env.peer.calls == []


def test_the_schema_accepts_crew_so_the_gateway_can_answer_it():
    cleaned = mcp_dashboard.TABLE.validate(
        "session_send", {"target": "t", "message": "m", "crew": "lab"}
    )
    assert cleaned["crew"] == "lab"
    assert "crew" not in mcp_dashboard.TABLE.validate(
        "session_send", {"target": "t", "message": "m"}
    )


# ── switch on: each verb lands on its api/chat route ─────────────────────────


def test_create_posts_slots_with_memory_mode_then_renames(env):
    target = _create(env, title="worker A", agent="kirocrew-worker", model="sonnet")
    assert target == "chat-77"
    first, second = env.peer.calls
    assert (first["instance"], first["method"], first["path"]) == (
        INSTANCE,
        "POST",
        "api/chat/slots",
    )
    assert first["body"]["agent"] == "kirocrew-worker" and first["body"]["model"] == "sonnet"
    assert "memory_mode" in first["body"]
    assert (second["method"], second["path"], second["body"]) == (
        "PATCH",
        "api/chat/slots/chat-77/title",
        {"title": "worker A"},
    )


def test_a_bound_create_cuts_a_title_past_the_crews_body_cap_and_sends_no_rename(env, monkeypatch):
    """The crew reads a create body capped at 64 KiB; a bound create carries the title cut."""
    from kiro_crew.dashboard.handlers import remote_ingest

    seen: dict = {}

    async def _bound(state, mgr, board, instance_id, item_id, create):
        seen.update(create)
        return "chat-77", {"key": "chat-77"}, SimpleNamespace(item_id=item_id, title="t")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    long_title = "t" * (64 * 1024 + 1)
    status, body = _call(env, "create", crew="lab", work_item="it_0000abcd", title=long_title)
    assert status == 200, body
    assert seen["title"] == "t" * 200
    assert not [c for c in env.peer.calls if c["path"].endswith("/title")]
    assert not [c for c in env.peer.calls if c["method"] == "PATCH"]


def test_the_crew_judges_a_named_model_and_the_reply_names_its_pin(env):
    """The crew judges the model on its own harness: its refusal is the hub's refusal."""
    reason = "'nope' is not a model the Kiro harness serves; model not changed."
    env.peer.reply("POST", "api/chat/slots", 400, {"error": reason, "code": "model_rejected"})
    status, body = _call(env, "create", crew="lab", model="nope", title="worker")
    assert (status, body["code"]) == (400, "model_rejected") and reason in body["error"]
    (sent,) = env.peer.calls
    assert sent["body"]["refuse_unserved_model"] is True
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77", "model": "claude-sonnet-4.6"})
    status, body = _call(env, "create", crew="lab", model="sonnet")
    assert (status, body["model"]) == (200, "claude-sonnet-4.6")


def test_create_without_agent_sends_no_agent(env):
    _create(env)
    (only,) = env.peer.calls
    assert set(only["body"]) == {"memory_mode"}


def test_send_read_stop_close_each_land_on_their_route(env):
    target = _create(env)
    env.peer.calls.clear()
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, {"title": "w", "messages": []})
    assert _call(env, "send", crew="lab", target=target, message="go")[0] == 200
    assert _call(env, "read", crew="lab", target=target, limit=5)[0] == 200
    assert _call(env, "stop", crew="lab", target=target)[0] == 200
    assert _call(env, "close", crew="lab", target=target)[0] == 200
    seen = [(c["method"], c["path"], c["params"]) for c in env.peer.calls]
    assert seen == [
        ("POST", "api/chat", {"ws": "1"}),
        ("GET", f"api/chat/slots/{target}", {"limit": "5"}),
        ("POST", f"api/chat/slots/{target}/stop", {}),
        ("DELETE", f"api/chat/slots/{target}", {}),
    ]
    assert env.peer.calls[0]["body"] == {"message": "go", "slot": target, "turn_origin": "agent"}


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


def test_read_since_returns_only_later_rows_and_a_cursor(env):
    page = _page(2, 7, ["user", "assistant", "user", "assistant", "user"])
    status, body = _read_since(env, page, limit=5, since=4)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [4, 5, 6]
    assert [m["content"] for m in body["messages"]] == ["m4", "m5", "m6"]
    assert (body["next_since"], body["total"]) == (7, 7)
    # since=N is the peer's older-page read for [N, N+limit), one GET.
    (only,) = env.peer.calls
    assert only["params"] == {"limit": "5", "before": "9"}


def test_read_since_stops_before_an_in_flight_row(env):
    page = _page(3, 6, ["user", "assistant", "streaming"])
    status, body = _read_since(env, page, limit=5, since=4)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [4]
    assert body["next_since"] == 5 and body["streaming"] is True


def test_read_since_at_the_end_is_empty_with_the_same_cursor(env):
    status, body = _read_since(env, _page(3, 6, ["user", "assistant", "user"]), since=6)
    assert status == 200, body
    assert body["messages"] == [] and body["next_since"] == 6


def test_read_since_past_the_end_is_refused(env):
    status, body = _read_since(env, _page(3, 6, ["user", "assistant", "user"]), since=9)
    assert (status, body["code"]) == (409, "cursor_unavailable")


def test_read_since_a_page_cut_short_by_bytes_is_refused(env):
    # The crew dropped [4, 6) from its page for size: serving 6.. would skip them.
    status, body = _read_since(env, _page(6, 9, ["user", "assistant", "user"]), since=4)
    assert (status, body["code"]) == (409, "crew_page_cut")


def test_read_since_needs_positions_in_the_crew_reply(env):
    status, body = _read_since(env, {"title": "w", "messages": []}, since=1)
    assert (status, body["code"]) == (502, "crew_reply_malformed")


@pytest.mark.parametrize("since, code", [("-1", "invalid_since"), ("x", "invalid_pagination")])
def test_a_bad_since_is_refused_before_any_peer_call(env, since, code):
    target = _create(env)
    env.peer.calls.clear()
    status, body = _call(env, "read", crew="lab", target=target, since=since)
    assert (status, body["code"]) == (400, code)
    assert env.peer.calls == []


def test_a_tail_read_carries_indexes_and_a_cursor(env):
    status, body = _read_since(env, _page(4, 6, ["user", "assistant"]), limit=2)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [4, 5]
    assert body["next_since"] == 6
    assert env.peer.calls[0]["params"] == {"limit": "2"}


@pytest.mark.parametrize("named", [{"read_budget": 29_000}, {}], ids=["on-kas", "another-engine"])
def test_a_crew_read_carries_the_reply_budget_named_for_its_caller(env, monkeypatch, named):
    """A crew read's answer is built here, so it carries what a local read's does: the
    budget the shared helper names for the calling session's engine. No other verb does."""
    asked: list[tuple[object, str]] = []

    def _budget(sessions, session_key):
        asked.append((sessions, session_key))
        return dict(named)

    monkeypatch.setattr("kiro_crew.skills_body_reads.kas_read_budget", _budget)
    target = _create(env)
    env.peer.reply("GET", f"api/chat/slots/{target}", 200, _page(4, 6, ["user", "assistant"]))

    status, body = _call(env, "read", crew="lab", target=target, limit=2)
    sent_status, sent = _call(env, "send", crew="lab", target=target, message="go")

    assert (status, sent_status) == (200, 200), (body, sent)
    assert asked == [(env.state.sessions, _key(env.caller))], "asked once, of the caller's session"
    assert body.pop("read_budget", None) == named.get("read_budget")
    assert [m["index"] for m in body["messages"]] == [4, 5]
    assert "read_budget" not in sent, "only a read is fitted"


def test_a_tail_read_of_a_running_session_issues_no_cursor(env):
    # [user, streaming, tool]: limit=1 sees only the tool. The later segment cut
    # deletes the chunk run and appends the reply at 2, so a cursor of 3 would
    # skip it for good.
    page = {**_page(2, 3, ["tool"]), "running": True}
    status, body = _read_since(env, page, limit=1)
    assert status == 200, body
    assert [m["index"] for m in body["messages"]] == [2]
    assert "next_since" not in body and body["total"] == 3


def test_a_since_read_of_a_running_session_still_resumes(env):
    page = {**_page(4, 6, ["user", "assistant"]), "running": True}
    status, body = _read_since(env, page, limit=5, since=4)
    assert status == 200, body
    assert body["next_since"] == 6


def test_close_forgets_the_slot(env):
    target = _create(env)
    assert _call(env, "close", crew="lab", target=target)[0] == 200
    status, body = _call(env, "send", crew="lab", target=target, message="again")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")


def test_a_create_with_work_item_is_born_bound_on_the_callers_ledger(env, monkeypatch):
    """Wave 4: ``work_item`` routes the create through the bound path, on the ledger
    the caller's own key names, and the reply says which item it bound."""
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers import remote_ingest

    seen: dict = {}

    async def _bound(state, mgr, board, instance_id, item_id, create):
        from kiro_crew.dashboard.handlers import remote_placement

        # The explicit create is counted in flight while it runs (wave 5).
        assert remote_placement._INFLIGHT[state] == {instance_id: 1}
        seen.update(board=board, instance=instance_id, item=item_id, create=create)
        return "chat-77", {"key": "chat-77"}, SimpleNamespace(item_id=item_id, title="item one")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    status, body = _call(env, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    assert body["work_item_id"] == "it_0000abcd" and body["title"] == "item one"
    assert seen["board"] == session_ledger.ledger_key(_key(env.caller))
    assert seen["instance"] == INSTANCE and "memory_mode" in seen["create"]


def test_a_bound_create_reply_carries_the_binds_patrol_outcome(env, monkeypatch):
    """M4: the patrol fields the hub bind answered reach the create reply."""
    from kiro_crew.dashboard.handlers import remote_ingest

    async def _bound(state, mgr, board, instance_id, item_id, create):
        payload = {
            "key": "chat-77",
            "patrol": "refused",
            "patrol_reason": "user-stopped",
            "patrol_note": "arm one",
        }
        return "chat-77", payload, SimpleNamespace(item_id=item_id, title="item one")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    status, body = _call(env, "create", crew="lab", work_item="it_0000abcd")
    assert status == 200, body
    assert (body["patrol"], body["patrol_reason"], body["patrol_note"]) == (
        "refused",
        "user-stopped",
        "arm one",
    )


def test_after_a_restart_the_item_pair_still_fences_the_slot(env, monkeypatch):
    """The in-memory record is gone after a hub restart; an open item bound to the
    slot on that crew still admits the verbs, and nothing else does."""
    from kiro_crew.dashboard.handlers import remote_ingest

    target = _create(env)
    crew._DISPATCHED.clear()

    async def never(board, inst, slot):
        return False

    monkeypatch.setattr(remote_ingest, "holds_peer_slot", never)
    status, body = _call(env, "send", crew="lab", target=target, message="again")
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    # The refusal names the restart and the path that survives one.
    assert "restarts" in body["error"] and "work_item=" in body["error"]

    async def only_target(board, inst, slot):
        return (inst, slot) == (INSTANCE, target)

    monkeypatch.setattr(remote_ingest, "holds_peer_slot", only_target)
    assert _call(env, "send", crew="lab", target=target, message="again")[0] == 200


def test_a_crew_create_refuses_local_only_fields(env):
    status, body = _call(env, "create", crew="lab", folder_id="f1")
    assert (status, body["code"]) == (400, "crew_field_unsupported")
    assert env.peer.calls == []


_REQUEST_ID = "0123456789abcdef0123456789abcdef"


def test_a_crew_create_resent_after_its_reply_was_lost_opens_one_crew_session(env):
    """The tool resends a create whose reply was lost under the same id; the hub
    answers the resend from the first reply and keeps the id to itself."""
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    keyed = {"crew": "lab", "request_id": _REQUEST_ID, "request_attempt": 0}
    first = _call(env, "create", **keyed)
    resent = _call(env, "create", **{**keyed, "request_attempt": 1})
    assert first[0] == 200, first
    assert (first[1]["replay"], resent[1]["replay"]) == ("first", "replayed")
    (opened,) = [c for c in env.peer.calls if c["path"] == "api/chat/slots"]
    assert "request_id" not in opened["body"] and "request_attempt" not in opened["body"]


def test_a_crew_send_resent_after_its_reply_was_lost_delivers_once(env):
    target = _create(env)
    env.peer.calls.clear()
    keyed = {"crew": "lab", "target": target, "message": "go", "request_id": _REQUEST_ID}
    first = _call(env, "send", **keyed)
    resent = _call(env, "send", **keyed)
    assert first[0] == 200, first
    assert resent[1]["replay"] == "replayed"
    assert [c["path"] for c in env.peer.calls if c["method"] == "POST"] == ["api/chat"]


def test_a_crew_replay_passes_the_crew_callers_gate_again(env):
    """A caller the crew= gate now refuses gets no kept reply, and nothing reruns."""
    target = _create(env)
    env.peer.calls.clear()
    keyed = {"crew": "lab", "target": target, "message": "go", "request_id": _REQUEST_ID}
    assert _call(env, "send", **keyed)[0] == 200
    env.caller.agent = "some-other-agent"
    status, body = _call(env, "send", **keyed)
    assert (status, body["code"]) == (403, "conductor_mode_only")
    assert "replay" not in body
    assert [c["path"] for c in env.peer.calls if c["method"] == "POST"] == ["api/chat"]


@pytest.mark.parametrize(
    ("switch", "code"),
    [
        ((crew, "remote_dispatch_enabled"), REMOTE_DISPATCH_DISABLED),
        ((sc, "session_control_enabled"), "session_control_disabled"),
    ],
    ids=["remote_dispatch", "session_control"],
)
def test_a_crew_resend_after_a_switch_is_turned_off_is_refused(env, monkeypatch, switch, code):
    """The resend is refused as a new request would be, not answered from the kept reply."""
    target = _create(env)
    env.peer.calls.clear()
    keyed = {"crew": "lab", "target": target, "message": "go", "request_id": _REQUEST_ID}
    assert _call(env, "send", **keyed)[0] == 200
    monkeypatch.setattr(*switch, lambda: False)
    status, body = _call(env, "send", **keyed)
    assert (status, body["code"]) == (403, code)
    assert "replay" not in body
    assert [c["path"] for c in env.peer.calls if c["method"] == "POST"] == ["api/chat"]


def test_a_placed_create_resent_after_its_reply_was_lost_places_once(env, monkeypatch):
    """A create the hub places (``work_item``, no ``crew``) is answered from its first reply."""
    from kiro_crew.dashboard.handlers import remote_placement

    placed: list[dict[str, Any]] = []

    async def _place(state, mgr, caller, body, *, board):
        placed.append(body)
        return {"target": "chat-77", "crew": INSTANCE}, "lab"

    monkeypatch.setattr(remote_placement, "place", _place)
    keyed = {"work_item": "it_0000abcd", "request_id": _REQUEST_ID, "request_attempt": 0}
    first = _call(env, "create", **keyed)
    resent = _call(env, "create", **{**keyed, "request_attempt": 1})
    assert first[0] == 200 and first[1]["placed"] is True, first
    assert (first[1]["replay"], resent[1]["replay"]) == ("first", "replayed")
    assert len(placed) == 1


def test_a_placed_create_resent_after_remote_dispatch_is_turned_off_is_refused(env, monkeypatch):
    """The resend passes the crew path's gate the first request took, whatever the
    switch now says, so it gets the switch's refusal and not the kept placement."""
    from kiro_crew.dashboard.handlers import remote_placement

    async def _place(state, mgr, caller, body, *, board):
        return {"target": "chat-77", "crew": INSTANCE}, "lab"

    monkeypatch.setattr(remote_placement, "place", _place)
    keyed = {"work_item": "it_0000abcd", "request_id": _REQUEST_ID}
    assert _call(env, "create", **keyed)[1]["placed"] is True
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
    status, body = _call(env, "create", **keyed)
    assert (status, body["code"]) == (403, REMOTE_DISPATCH_DISABLED)
    assert "replay" not in body


def test_a_keyed_create_reads_the_dispatch_switch_once(env, monkeypatch):
    """A switch flipped mid-request cannot place a create recorded as local."""
    from kiro_crew.dashboard.handlers import remote_placement

    async def _boom(*a, **k):
        raise AssertionError("a create recorded as local reached placement")

    reads: list[bool] = []

    def _switch_flips_on_after_the_first_read() -> bool:
        reads.append(True)
        return len(reads) > 1

    monkeypatch.setattr(crew, "remote_dispatch_enabled", _switch_flips_on_after_the_first_read)
    monkeypatch.setattr(remote_placement, "place", _boom)
    plain = _busy(_slot(env.state, "chat-p"))
    keyed = {"work_item": "it_0000abcd", "dry_run": True, "request_id": _REQUEST_ID}
    status, body = _call(env, "create", key=_key(plain), **keyed)
    assert (status, body.get("dry_run"), body.get("replay")) == (200, True, "first"), body


def test_a_local_work_item_create_resent_after_remote_dispatch_is_turned_on_stays_local(
    env, monkeypatch
):
    """A create that ran on this hub is replayed under the local gate, never placed."""
    from kiro_crew.dashboard.handlers import remote_placement

    async def _boom(*a, **k):
        raise AssertionError("a resend of a local create reached placement")

    monkeypatch.setattr(remote_placement, "place", _boom)
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
    plain = _busy(_slot(env.state, "chat-p"))
    keyed = {"work_item": "it_0000abcd", "dry_run": True, "request_id": _REQUEST_ID}
    first = _call(env, "create", key=_key(plain), **keyed)
    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: True)
    resent = _call(env, "create", key=_key(plain), **keyed)
    assert first[0] == 200 and first[1]["dry_run"] is True, first
    assert (resent[0], resent[1]["replay"]) == (200, "replayed"), resent
    assert env.peer.calls == []


def test_a_template_kind_reaches_the_peer_create(env):
    """D6: the peer resolves a same-named crew member first unless the create says
    ``template``, so the kind rides the create; without it nothing changes."""
    _create(env, agent="kirocrew-worker", agent_kind="template")
    first = env.peer.calls[0]
    assert first["body"]["agent"] == "kirocrew-worker"
    assert first["body"]["agent_kind"] == "template"
    env.peer.calls.clear()
    _create(env, agent="kirocrew-worker")
    assert "agent_kind" not in env.peer.calls[0]["body"]
    env.peer.calls.clear()
    _create(env, agent="kirocrew-worker", agent_kind="")
    assert "agent_kind" not in env.peer.calls[0]["body"]


def test_a_bound_create_carries_the_template_kind(env, monkeypatch):
    from kiro_crew.dashboard.handlers import remote_ingest

    seen: dict = {}

    async def _bound(state, mgr, board, instance_id, item_id, create):
        seen.update(create)
        return "chat-77", {"key": "chat-77"}, SimpleNamespace(item_id=item_id, title="t")

    monkeypatch.setattr(remote_ingest, "create_bound", _bound)
    status, body = _call(
        env,
        "create",
        crew="lab",
        work_item="it_0000abcd",
        agent="kirocrew-worker",
        agent_kind="template",
    )
    assert status == 200, body
    assert seen["agent_kind"] == "template" and seen["agent"] == "kirocrew-worker"


@pytest.mark.parametrize(
    "fields, code",
    [
        ({"agent": "kirocrew-worker", "agent_kind": "member"}, "invalid_agent_kind"),
        ({"agent": "kirocrew-worker", "agent_kind": "Template"}, "invalid_agent_kind"),
        ({"agent": "kirocrew-worker", "agent_kind": True}, "invalid_agent_kind"),
        ({"agent": "kirocrew-worker", "agent_kind": ["template"]}, "invalid_agent_kind"),
        ({"agent_kind": "template"}, "agent_kind_requires_agent"),
        ({"agent": "  ", "agent_kind": "template"}, "agent_kind_requires_agent"),
    ],
)
def test_a_bad_agent_kind_is_refused_before_any_peer_call(env, fields, code):
    status, body = _call(env, "create", crew="lab", **fields)
    assert (status, body["code"]) == (400, code)
    assert env.peer.calls == []


# ── the path fence ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "path",
    [
        "api/instances/x/proxy/api/chat",
        "api/chat/../instances",
        "api/%252e%252e/api/instances",
        "api/agents",
    ],
)
def test_a_path_outside_the_allowlist_is_refused_server_side(path):
    peer = StubPeer()
    with pytest.raises(crew.CrewCallError) as err:
        asyncio.run(crew.peer_call(peer, INSTANCE, "GET", path))
    assert err.value.code == "proxy_path_denied"
    assert peer.calls == []


@pytest.mark.parametrize("key", ["../../api/instances", "a/b", "..", "", 7])
def test_a_hostile_create_key_never_becomes_a_path(env, key):
    env.peer.reply("POST", "api/chat/slots", 200, {"key": key})
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (502, "crew_reply_malformed")
    assert len(env.peer.calls) == 1
    assert crew._record(env.state) == {}


def test_a_non_json_peer_reply_is_refused(env):
    env.peer.content_type = "text/html"
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (502, "proxy_content_type_refused")


def test_a_plain_404_from_a_route_the_crew_does_not_serve_is_still_a_404():
    """A crew with the preview off answers its work-item route as aiohttp's plain
    404; the hub sees the status, so its 404 branches run."""
    peer = StubPeer()
    peer.content_type = "text/plain"
    path = "api/chat/slots/chat-1/work-item"
    peer.reply("GET", path, 404, "404: Not Found")
    assert asyncio.run(crew.peer_call(peer, INSTANCE, "GET", path)) == (404, None)
    peer.reply("GET", path, 200, "ok")
    with pytest.raises(crew.CrewCallError) as err:
        asyncio.run(crew.peer_call(peer, INSTANCE, "GET", path))
    assert err.value.code == "proxy_content_type_refused"


# ── redaction ────────────────────────────────────────────────────────────────


def test_the_planted_credential_is_one_the_peer_chain_masks():
    assert PLANTED not in redact_peer_text(f"see {PLANTED}")


def test_a_credential_in_a_peer_reply_reads_redacted(env):
    target = _create(env, title="w")
    env.peer.reply(
        "GET",
        f"api/chat/slots/{target}",
        200,
        {"title": f"t {PLANTED}", "messages": [{"role": "assistant", "content": f"key {PLANTED}"}]},
    )
    status, body = _call(env, "read", crew="lab", target=target)
    assert status == 200
    assert PLANTED not in json.dumps(body)
    assert body["messages"][0]["role"] == "assistant"


def test_a_credential_in_a_peer_refusal_reads_redacted(env):
    env.peer.reply("POST", "api/chat/slots", 400, {"error": f"bad {PLANTED}"})
    status, body = _call(env, "create", crew="lab")
    assert status == 502
    assert PLANTED not in json.dumps(body)


# ── the caller rule ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "key", ["slack:C1:1700000000.000100", "cron:job-1", "subagent:abc", "side:chat-1", "workflow:w"]
)
def test_a_non_dashboard_caller_is_refused(env, key):
    status, body = _call(env, "create", key=key, crew="lab")
    assert (status, body["code"]) == (403, "owner_only")
    assert env.peer.calls == []


def test_a_worker_opened_for_another_session_is_refused(env):
    worker = _busy(_slot(env.state, "chat-w"))
    worker._created_by = _key(env.caller)
    status, body = _call(env, "create", key=_key(worker), crew="lab")
    assert (status, body["code"]) == (403, "owner_only")
    assert env.peer.calls == []


def test_a_released_conductor_is_a_root_and_is_still_refused(env, monkeypatch):
    """A conductor chat its creator released is a conductor mode root, but it was
    opened for another session, so the ``owner_only`` arm still refuses it first."""
    released = _conductor_mode(_busy(_slot(env.state, "chat-b")))
    released._created_by = _key(env.caller)
    monkeypatch.setattr(crew_mode, "lineage_is_settled", lambda: True)
    monkeypatch.setattr(crew_mode, "persisted_tree_slots", lambda: frozenset({released.key}))
    monkeypatch.setattr(crew_mode, "persisted_parents", lambda: {})
    from kiro_crew.crew_log import session_tree_projection
    from kiro_crew.crew_log.session_tree import TreeNode

    tree = SimpleNamespace(
        nodes=lambda: {released.key: TreeNode(slot=released.key, parent_slot=None, cycle=False)},
        created=lambda: {released.key: (released._created_by, 0)},
    )
    monkeypatch.setattr(session_tree_projection, "projection", lambda: tree)
    assert crew_mode.slot_is_crew_mode_root(released)
    status, body = _call(env, "create", key=_key(released), crew="lab")
    assert (status, body["code"]) == (403, "owner_only")
    assert env.peer.calls == []


def test_a_channel_turn_is_refused(env):
    env.caller._turn_channel_origin = True
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "channel_caller")


def test_a_tab_with_no_running_turn_is_refused(env):
    env.caller.task = None
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "no_dashboard_turn")


# ── the target fence ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("verb", ["send", "read", "stop", "close"])
def test_a_peer_slot_this_caller_did_not_dispatch_is_refused(env, verb):
    fields = {"crew": "lab", "target": "chat-person"}
    if verb == "send":
        fields["message"] = "hi"
    status, body = _call(env, verb, **fields)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert env.peer.calls == []


def test_another_callers_dispatch_is_refused(env):
    target = _create(env)
    other = _conductor_mode(_busy(_slot(env.state, "chat-9")))
    env.peer.calls.clear()
    status, body = _call(env, "stop", key=_key(other), crew="lab", target=target)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")
    assert env.peer.calls == []


def test_the_same_slot_on_another_crew_is_refused(env):
    target = _create(env)
    env.peer.calls.clear()
    status, body = _call(env, "stop", crew="other", target=target)
    assert (status, body["code"]) == (403, "crew_target_not_dispatched")


# ── nearby inputs ────────────────────────────────────────────────────────────


def test_an_unknown_crew_is_refused(env):
    status, body = _call(env, "create", crew="nope")
    assert (status, body["code"]) == (404, "crew_unknown")


def test_an_ambiguous_name_is_refused(env):
    env.state.instances_registry = _Registry(
        [SimpleNamespace(id="a", name="lab"), SimpleNamespace(id="b", name="lab")]
    )
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_ambiguous")


def test_an_id_resolves_and_wins_over_a_name(env):
    env.state.instances_registry = _Registry(
        [SimpleNamespace(id="x", name=INSTANCE), SimpleNamespace(id=INSTANCE, name="lab")]
    )
    _call(env, "create", crew=INSTANCE)
    assert env.peer.calls[0]["instance"] == INSTANCE


@pytest.mark.parametrize("value", ["", "   ", 5, None])
def test_an_empty_or_non_string_crew_is_refused(env, value):
    status, body = _call(env, "create", crew=value)
    assert (status, body["code"]) == (400, "crew_invalid")


def test_a_disconnected_crew_is_refused_typed(env):
    env.peer.not_connected = True
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (503, "proxy_peer_not_connected")


@pytest.mark.parametrize("version", ["99.0.0", "0"])
def test_a_version_skewed_crew_still_dispatches(env, version):
    env.peer.version = version
    target = _create(env)
    assert env.peer.calls[0]["path"] == "api/chat/slots"
    assert _call(env, "send", crew="lab", target=target, message="go")[0] == 200


@pytest.mark.parametrize(
    "version, refused", [("0.11.9", True), ("0.12.0", False), ("0", False), ("build-x", False)]
)
def test_a_send_to_a_crew_known_to_drop_turn_origin_is_refused(env, version, refused):
    target = _create(env)
    env.peer.version = version
    env.peer.calls.clear()
    status, body = _call(env, "send", crew="lab", target=target, message="go")
    if refused:
        assert (status, body["code"]) == (502, "crew_peer_incompatible")
        assert "runs 0.11.9" in body["error"]
        assert env.peer.calls == []  # nothing reached the crew
    else:
        assert status == 200, body
        assert env.peer.calls[0]["body"]["turn_origin"] == "agent"


def test_a_version_skew_warns_once_per_crew_and_version(env, caplog):
    env.peer.version = "0.0.1"
    with caplog.at_level(logging.WARNING, logger=crew.logger.name):
        target = _create(env)
        _call(env, "send", crew="lab", target=target, message="go")
        _call(env, "stop", crew="lab", target=target)
    warned = [r for r in caplog.records if "crew_peer_incompatible" in r.getMessage()]
    assert len(warned) == 1
    assert "0.0.1" in warned[0].getMessage()


def _count_version_reads(env, monkeypatch) -> list[str]:
    reads: list[str] = []
    real = env.peer.peer_capability

    async def counted(instance_id, path):
        reads.append(path)
        return await real(instance_id, path)

    monkeypatch.setattr(env.peer, "peer_capability", counted)
    return reads


def test_a_create_reuses_the_version_the_last_minute_read(env, monkeypatch):
    reads = _count_version_reads(env, monkeypatch)
    _create(env)
    _create(env)
    assert reads == ["/api/version"]
    crew._PEER_VERSION_READ_AT[INSTANCE] -= crew.VERSION_REUSE_SECS
    _create(env)
    assert reads == ["/api/version", "/api/version"]


@pytest.mark.parametrize(
    "verb, fields, reads",
    [
        ("read", {}, 1),
        ("stop", {}, 1),
        ("close", {}, 1),
        ("create", {}, 1),
        ("send", {"message": "go"}, 2),
        ("create", {"requires": {"tags": ["gpu"]}}, 2),
        ("create", {"work_item": "it_0000abcd"}, 2),
    ],
)
def test_a_reused_version_still_refuses_a_disconnected_crew(env, monkeypatch, verb, fields, reads):
    """Read, stop, close and a plain create reuse a fresh version; the rest read it first."""
    count = _count_version_reads(env, monkeypatch)
    target = _create(env)
    env.peer.not_connected = True
    if verb != "create":
        fields = {"target": target, **fields}
    status, body = _call(env, verb, crew="lab", **fields)
    assert (status, body["code"]) == (503, "proxy_peer_not_connected")
    assert len(count) == reads


def test_a_route_the_crew_lacks_names_both_versions(env):
    env.peer.version = "0.0.1"
    target = _create(env)
    env.peer.content_type = "text/plain"  # aiohttp's own 404: no such route
    env.peer.reply("POST", f"api/chat/slots/{target}/stop", 404, None)
    status, body = _call(env, "stop", crew="lab", target=target)
    assert (status, body["code"]) == (502, "crew_peer_incompatible")
    assert "runs 0.0.1" in body["error"] and kiro_crew.__version__ in body["error"]


@pytest.mark.parametrize(
    "status, payload, code",
    [
        (404, {"error": "gone", "code": "slot_not_found"}, "crew_slot_not_found"),
        (500, {"error": "boom"}, "crew_peer_refused"),
        (400, {"error": "bad", "code": "invalid_steer"}, "crew_peer_refused"),
    ],
)
def test_other_peer_failures_keep_their_codes(env, status, payload, code):
    target = _create(env)
    env.peer.reply("POST", f"api/chat/slots/{target}/stop", status, payload)
    _, body = _call(env, "stop", crew="lab", target=target)
    assert body["code"] == code


def test_the_dispatch_cap_refuses_one_more(env, monkeypatch):
    monkeypatch.setattr(crew, "MAX_CREW_SLOTS_PER_CALLER", 1)
    _create(env)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (409, "crew_dispatch_limit")


def test_the_session_control_switch_withdraws_crew_calls_too(env, monkeypatch):
    monkeypatch.setattr(sc, "session_control_enabled", lambda: False)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "session_control_disabled")
    assert env.peer.calls == []


def test_a_reply_cut_off_mid_body_is_a_typed_refusal(env):
    env.peer.cut_body = True
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (502, "crew_peer_interrupted")
    assert crew._record(env.state) == {}


@pytest.mark.parametrize(
    "status, code", [(500, "crew_peer_server_fault"), (403, "proxy_content_type_refused")]
)
def test_a_non_json_close_reply_is_a_server_fault_only_on_a_5xx(env, status, code):
    """A crew close route that closed and then raised answers aiohttp's plain 500: the
    close may have landed, so the hub names that apart and keeps its record."""
    target = _create(env)
    env.peer.content_type = "text/plain"
    env.peer.reply("DELETE", f"api/chat/slots/{target}", status, "Internal Server Error")
    answer, body = _call(env, "close", crew="lab", target=target)
    assert (answer, body["code"]) == (502, code)
    assert crew.dispatched_by(env.state, env.caller.key, INSTANCE, target)


def test_a_headroom_read_that_raised_refuses_the_create_before_it_is_sent(env):
    """A crew whose headroom route raised is refused before any create is sent: nothing
    opened, so the tool must not say one may have."""
    env.peer.content_type = "text/plain"
    env.peer.reply("GET", "api/chat/headroom", 500, "Internal Server Error")
    status, body = _call(env, "create", crew="lab", requires={"tags": ["gpu"]})
    assert (status, body["code"]) == (503, "crew_requirements_unmet")
    assert [c["path"] for c in env.peer.calls] == ["api/chat/headroom"]


def test_a_failed_rename_keeps_the_created_key(env):
    env.peer.reply("POST", "api/chat/slots", 200, {"key": "chat-77"})
    env.peer.reply("PATCH", "api/chat/slots/chat-77/title", 500, {"error": "no"})
    status, body = _call(env, "create", crew="lab", title="w")
    assert status == 200 and body["target"] == "chat-77" and body["title_error"]
    assert crew.dispatched_by(env.state, env.caller.key, INSTANCE, "chat-77")


@pytest.mark.parametrize(
    "reply, steered", [({"ok": True, "steered": True}, True), ({"ok": True, "queued": True}, False)]
)
def test_the_steer_receipt_reports_what_the_crew_did(env, reply, steered):
    target = _create(env)
    env.peer.reply("POST", "api/chat", 200, reply)
    status, body = _call(env, "send", crew="lab", target=target, message="now", steer=True)
    assert status == 200 and body["steered"] is steered
    assert env.peer.calls[-1]["body"]["steer"] is True


def test_a_bound_worker_cannot_dispatch_to_a_crew(env, monkeypatch):
    from kiro_crew import session_ledger, work_ledger

    worker_key = session_ledger.ledger_key(_key(env.caller))
    real = work_ledger.read_binding
    monkeypatch.setattr(
        work_ledger,
        "read_binding",
        lambda key, **kw: (
            ("chat-conductor", "it_00000001") if key == worker_key else real(key, **kw)
        ),
    )
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.CALLER_IS_WORKER)
    assert env.peer.calls == []


def test_an_unreadable_binding_fails_closed(env, monkeypatch):
    from kiro_crew import work_ledger

    def _boom(key, **kw):
        raise OSError("busy")

    monkeypatch.setattr(work_ledger, "read_binding", _boom)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.CALLER_IS_WORKER)
    assert env.peer.calls == []


def test_an_unbound_owner_tab_is_admitted(env):
    assert crew.caller_is_bound_worker(_key(env.caller)) is False
    assert _create(env) == "chat-77"


def test_a_conductor_mode_chat_is_admitted(env):
    assert crew_mode.slot_is_crew_mode_root(env.caller)
    assert _create(env) == "chat-77"


@pytest.mark.parametrize(
    "verb, fields",
    [
        ("create", {"crew": "lab"}),
        ("create", {"work_item": {"title": "t"}}),
        ("send", {"crew": "lab", "target": "chat-77", "message": "hi"}),
        ("read", {"crew": "lab", "target": "chat-77"}),
        ("stop", {"crew": "lab", "target": "chat-77"}),
        ("close", {"crew": "lab", "target": "chat-77"}),
    ],
)
def test_a_plain_owner_chat_is_refused_conductor_mode_only(env, verb, fields):
    env.caller.agent, env.caller.agent_kind = "kirocrew", "template"
    assert not crew_mode.slot_is_crew_mode_root(env.caller)
    status, body = _call(env, verb, **fields)
    assert (status, body["code"]) == (403, crew.CONDUCTOR_MODE_ONLY)
    assert "conductor mode" in body["error"]
    assert env.peer.calls == []


def test_an_incognito_tab_cannot_use_crew(env):
    env.caller.memory_mode = "incognito"
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "ephemeral_caller")
    assert env.peer.calls == []


def test_a_bot_dm_chat_is_refused_owner_only(env):
    from kiro_crew import members as members_mod

    env.caller.mode = members_mod.DM_SLOT_MODE
    assert not crew_mode.slot_is_crew_mode_root(env.caller)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "owner_only")
    assert body["error"] == (
        "crew= is open only to the owner's own tab, not a session opened for someone else"
    )
    assert env.peer.calls == []
    assert crew._record(env.state) == {}


def test_a_private_memory_conductor_chat_is_refused(env, monkeypatch):
    from kiro_crew import member_memory_auth

    monkeypatch.setattr(
        member_memory_auth,
        "private_memory_store_for_session",
        lambda key: "member-bot-1" if key == _key(env.caller) else None,
    )
    assert env.caller.memory_mode == "persistent"
    assert crew_mode.slot_is_crew_mode_root(env.caller)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "private_memory")
    assert body["error"] == "a private-memory session cannot drive another crew"
    assert env.peer.calls == []
    assert crew._record(env.state) == {}


@pytest.mark.parametrize("exc", [OSError("busy"), ValueError("bad record")])
def test_an_unreadable_memory_store_lookup_is_refused_private_memory(env, monkeypatch, exc):
    from kiro_crew import member_memory_auth

    def _boom(key):
        raise exc

    monkeypatch.setattr(member_memory_auth, "private_memory_store_for_session", _boom)
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, "private_memory")
    assert body["error"] == "a private-memory session cannot drive another crew"
    assert env.peer.calls == []
    assert crew._record(env.state) == {}


def test_outbound_text_is_scrubbed_before_it_leaves(env):
    target = _create(env, title=f"t {PLANTED}")
    assert PLANTED not in json.dumps(env.peer.calls)
    assert _call(env, "send", crew="lab", target=target, message=f"use {PLANTED}")[0] == 200
    assert PLANTED not in json.dumps(env.peer.calls[-1]["body"])


@pytest.mark.parametrize("field", ["agent", "model"])
def test_a_selection_carrying_a_credential_is_refused_unsent(env, field):
    status, body = _call(env, "create", crew="lab", **{field: PLANTED})
    assert (status, body["code"]) == (400, "crew_field_invalid")
    assert env.peer.calls == []


def test_a_declined_stop_is_reported_as_declined(env):
    target = _create(env)
    env.peer.reply("POST", f"api/chat/slots/{target}/stop", 200, {"ok": True, "compacting": True})
    status, body = _call(env, "stop", crew="lab", target=target)
    assert status == 200 and body["stopped"] is False and body["compacting"] is True


def test_a_turn_the_owner_did_not_send_is_refused(env, monkeypatch):
    """The real owner check: a turn not sent by the owner (a wake, a session_send)."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    env.caller._turn_owner_sent = False
    status, body = _call(env, "create", crew="lab")
    assert (status, body["code"]) == (403, crew.OWNER_UNVERIFIABLE)
    assert env.peer.calls == []


def test_a_turn_the_owner_sent_is_admitted(env, monkeypatch):
    """The real owner check admits the owner's own turn in their own tab."""
    monkeypatch.setattr(crew, "owner_unverifiable_reason", _REAL_OWNER_CHECK)
    env.caller._turn_owner_sent = True
    assert _REAL_OWNER_CHECK(env.caller) == ""
    assert _create(env) == "chat-77"


def test_the_owner_check_is_the_crew_read_gate_check():
    from kiro_crew.dashboard.handlers_instances_crew_reads import _slot_refusal
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-x")
    assert _slot_refusal(slot) is not None and _REAL_OWNER_CHECK(slot)
    slot._turn_owner_sent = True
    assert _slot_refusal(slot) is None and _REAL_OWNER_CHECK(slot) == ""
    slot._created_by = "dashboard:chat-1"
    assert _REAL_OWNER_CHECK(slot)


@pytest.mark.parametrize("steer", [False, True])
def test_every_crew_send_is_marked_agent_origin(env, steer):
    """A conductor's message must reach the crew as an agent's, never a person's turn."""
    from kiro_crew.dashboard.agent_origin import send_is_agent_origin

    target = _create(env)
    fields = {"crew": "lab", "target": target, "message": "go"}
    if steer:
        fields["steer"] = True
    assert _call(env, "send", **fields)[0] == 200
    assert send_is_agent_origin(env.peer.calls[-1]["body"])


# ── wave 5: a work item with no crew ─────────────────────────────────────────


def test_switch_off_a_work_item_create_without_crew_stays_local(env, monkeypatch):
    """Off, the create route never enters the crew path for ``work_item`` alone."""
    from kiro_crew.dashboard.handlers import remote_placement

    async def _boom(*a, **k):
        raise AssertionError("placement reached with the switch off")

    monkeypatch.setattr(crew, "remote_dispatch_enabled", lambda: False)
    monkeypatch.setattr(crew, "handle_crew_call", _boom)
    monkeypatch.setattr(remote_placement, "place", _boom)
    # A plain tab: the local create inherits the caller's agent.
    plain = _busy(_slot(env.state, "chat-p"))
    off = _call(env, "create", key=_key(plain), work_item="it_0000abcd", dry_run=True)
    # The local verb's own dry-run answer, as on main for the same body.
    assert off == (200, {"dry_run": True}), off
    assert env.peer.calls == []


def test_switch_on_a_work_item_create_without_crew_is_placed(env, monkeypatch):
    from kiro_crew.dashboard.handlers import remote_placement

    seen: dict = {}

    async def _place(state, mgr, caller, body, *, board):
        seen.update(caller=caller, body=body, board=board)
        return {
            "target": "chat-9",
            "crew": INSTANCE,
            "work_item_id": body["work_item"],
        }, "lab"

    monkeypatch.setattr(remote_placement, "place", _place)
    status, body = _call(env, "create", work_item="it_0000abcd")
    assert status == 200, body
    assert (body["crew"], body["crew_name"], body["placed"]) == (INSTANCE, "lab", True)
    assert seen["body"] == {"work_item": "it_0000abcd"}
