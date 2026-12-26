"""An app tool's owner action request: the envelope, the relay, the route and the flow.

What is pinned: ``ctx.owner_actions.ask`` builds the envelope and refuses a secret-named
argument; ``kirocrew-core`` replaces an envelope in a tool's answer with core's outcome,
posting the strictly verified key and a wait under the tool's own timeout; the route is
internal-secret only and takes the app from the tool's declaration; the flow refuses an
undeclared kind, another app's or a teammate's chat and an unattested session, answers
``owner_absent`` with the grant a parent chat could ask for, runs a no-question read on
the app's own host at once, and with a carrier asks, then answers ``done``, ``declined``,
``owner_no_answer`` or ``asked`` with the request id; a sign-in code answer carries the URL
and the code and never a token.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps.owner_actions_sdk import AppOwnerActionsSDK, envelope
from kiro_crew.dashboard.handlers import owner_actions as route
from kiro_crew.mcp_tools import app_tools_owner_actions as relay_mod
from kiro_crew.owner_actions import callers, executor, request_kinds
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import VIA_CARD, VIA_TOOL
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS

APP = "fleet-app"
TOOL = "fleet_attach"
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")
#: The owner's tool approval timeout the route tests read.
APPROVAL_SECS = 600.0


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ── the envelope ──


def test_ask_builds_the_envelope_a_tool_returns() -> None:
    sdk = AppOwnerActionsSDK(APP)
    assert sdk.ask("host.attach", {"destination": "b@box"}) == {
        "owner_action": {"kind": "host.attach", "args": {"destination": "b@box"}, "wait": True}
    }
    assert sdk.ask("host.check", {"job_id": "abc123"}, wait=False)["owner_action"]["wait"] is False


@pytest.mark.parametrize(
    "args",
    [{"key": "x"}, {"nested": {"api_key": "x"}}, {"items": [{"Token": "x"}]}, {"password": 1}],
)
def test_an_argument_named_like_a_secret_is_refused(args) -> None:
    with pytest.raises(ValueError, match="secret"):
        envelope("pod_sign_in.set_mode", args)


@pytest.mark.parametrize("kind", ["", "attach", "Host.Attach", "host..x", "a." + "b" * 70])
def test_a_kind_that_is_not_an_owner_action_id_is_refused(kind) -> None:
    with pytest.raises(ValueError):
        envelope(kind, {})


def test_an_oversized_envelope_is_refused() -> None:
    with pytest.raises(ValueError, match="bytes"):
        envelope("host.attach", {"destination": "x" * 5000})


# ── the kirocrew-core relay ──


def _tool(timeout: float = 120, result: str = "json") -> Any:
    return SimpleNamespace(decl=SimpleNamespace(timeout_seconds=timeout, result=result))


def test_the_relay_replaces_an_envelope_with_cores_outcome(monkeypatch) -> None:
    posts: list[tuple[str, dict, float, str]] = []

    def post(path: str, body: dict, *, timeout: float, session_key: str) -> dict:
        posts.append((path, body, timeout, session_key))
        return {"state": "done", "kind": "host.attach", "request_id": "r1"}

    monkeypatch.setattr(relay_mod.mcp_core, "_post", post)
    monkeypatch.setattr(
        relay_mod.mcp_core, "require_strict_session_key", lambda refusal: ("dashboard:s1", "")
    )
    import time

    resp = {"note": "kept", **envelope("host.attach", {"destination": "b@box"})}
    out = relay_mod.relay(TOOL, _tool(120), resp, time.monotonic())
    assert out == {
        "note": "kept",
        "owner_action": {"state": "done", "kind": "host.attach", "request_id": "r1"},
    }
    ((path, body, timeout, key),) = posts
    assert path == relay_mod.REQUEST_PATH and key == "dashboard:s1"
    assert body["tool"] == TOOL and body["request"]["kind"] == "host.attach"
    assert 100 < body["wait_secs"] <= 120 - relay_mod.WAIT_MARGIN_SECS
    assert timeout > body["wait_secs"]


def test_the_relay_sends_no_key_when_none_is_verified(monkeypatch) -> None:
    keys: list[str] = []
    monkeypatch.setattr(
        relay_mod.mcp_core,
        "_post",
        lambda path, body, **kw: keys.append(kw["session_key"]) or {"state": "owner_absent"},
    )
    monkeypatch.setattr(
        relay_mod.mcp_core, "require_strict_session_key", lambda refusal: ("", "not verified")
    )
    relay_mod.relay(TOOL, _tool(), envelope("host.attach", {}), 0.0)
    assert keys == [""]


def test_the_relay_leaves_an_answer_without_an_envelope_alone(monkeypatch) -> None:
    monkeypatch.setattr(relay_mod.mcp_core, "_post", lambda *a, **k: pytest.fail("posted"))
    for resp in ({"text": "ok"}, {"owner_action": {"state": "done", "kind": "x.y"}}, "plain"):
        assert relay_mod.relay(TOOL, _tool(), resp, 0.0) == resp


def test_a_text_tool_reads_the_outcome_as_its_first_line(monkeypatch) -> None:
    monkeypatch.setattr(
        relay_mod.mcp_core, "_post", lambda *a, **k: {"state": "asked", "request_id": "r9"}
    )
    monkeypatch.setattr(relay_mod.mcp_core, "require_strict_session_key", lambda r: ("k", ""))
    out = relay_mod.relay(
        TOOL, _tool(result="text"), {"text": "Asking.", **envelope("host.attach", {})}, 0.0
    )
    line, text = out["text"].split("\n")
    assert text == "Asking." and json.loads(line.split(": ", 1)[1])["request_id"] == "r9"


def test_a_failed_post_reads_as_a_refusal(monkeypatch) -> None:
    monkeypatch.setattr(relay_mod.mcp_core, "_post", lambda *a, **k: {"error": "down"})
    monkeypatch.setattr(relay_mod.mcp_core, "require_strict_session_key", lambda r: ("k", ""))
    out = relay_mod.relay(TOOL, _tool(), envelope("host.attach", {}), 0.0)
    assert out["owner_action"]["state"] == "refused" and out["owner_action"]["error"] == "down"


# ── the route ──


async def _post_route(monkeypatch, body: Any, *, internal: bool = True) -> tuple[int, dict]:
    seen: dict[str, Any] = {}

    async def handle(state: Any, **kw: Any) -> dict:
        seen.update(kw)
        return {"state": "done", "kind": kw["kind"]}

    async def chat(_request: Any) -> callers.AskingChat:
        return OWNER

    monkeypatch.setattr(flow, "handle", handle)
    # The route registers core's deciders and carriers; keep them out of later tests.
    monkeypatch.setattr(flow, "DECIDERS", [])
    monkeypatch.setattr(flow, "CARRIERS", [])
    monkeypatch.setattr(callers, "asking_chat", chat)
    monkeypatch.setattr(
        route, "_tool_app", lambda name: (APP, True) if name == TOOL else ("", False)
    )
    monkeypatch.setattr(route, "approval_wait_limit", lambda: APPROVAL_SECS)

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = internal
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = SimpleNamespace()
    app.router.add_post(route.REQUEST_PATH, route.api_owner_action_request)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(route.REQUEST_PATH, json=body)
        answer = await resp.json()
    return resp.status, {**answer, "_seen": seen}


@pytest.mark.asyncio
async def test_the_route_takes_the_app_from_the_tool_never_the_body(monkeypatch) -> None:
    body = {
        "tool": TOOL,
        "request": {"kind": "host.attach", "args": {}},
        "wait_secs": 900,
        "app": "x",
    }
    status, answer = await _post_route(monkeypatch, body)
    assert status == 200 and answer["_seen"]["app"] == APP and answer["_seen"]["tool"] == TOOL
    assert answer["_seen"]["wait_secs"] == APPROVAL_SECS and answer["_seen"]["chat"] == OWNER


@pytest.mark.asyncio
async def test_the_route_needs_the_internal_secret_and_a_known_tool(monkeypatch) -> None:
    body = {"tool": TOOL, "request": {"kind": "host.attach"}, "wait_secs": 10}
    status, answer = await _post_route(monkeypatch, body, internal=False)
    assert status == 403 and answer["code"] == "loopback_only" and answer["_seen"] == {}
    status, answer = await _post_route(monkeypatch, {**body, "tool": "nope"})
    assert status == 404 and answer["code"] == "unknown_tool"
    status, answer = await _post_route(monkeypatch, {"tool": TOOL})
    assert status == 400 and answer["code"] == "invalid_json"


@pytest.mark.asyncio
async def test_a_request_that_says_not_to_wait_waits_nothing(monkeypatch) -> None:
    body = {"tool": TOOL, "request": {"kind": "host.attach", "wait": False}, "wait_secs": 90}
    _status, answer = await _post_route(monkeypatch, body)
    assert answer["_seen"]["wait_secs"] == 0


# ── the flow ──


@pytest.fixture()
def declared(monkeypatch) -> set[str]:
    kinds = {"host.attach", "host.check", "host.detach", "host.sign_in_code"}
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset(kinds))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [])
    monkeypatch.setattr(flow, "DECIDERS", [])
    return kinds


async def _facts(state: Any, args: dict, app: str) -> dict:
    return {"destination": args["destination"], "user": "builder", "host_key_checked": True}


def _handle(kind: str, args: dict, chat: callers.AskingChat, wait: float = 5.0) -> dict:
    state = SimpleNamespace()
    return _run(
        flow.handle(state, app=APP, tool=TOOL, kind=kind, args=args, chat=chat, wait_secs=wait)
    )


@pytest.fixture()
def attach_facts(monkeypatch) -> None:
    from kiro_crew.owner_actions import request_kinds

    spec = request_kinds.REQUEST_KINDS["host.attach"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": _facts}),
    )


def test_an_unknown_or_undeclared_kind_is_refused(declared) -> None:
    assert _handle("host.nothing", {}, OWNER)["code"] == flow.UNKNOWN_KIND
    declared.discard("host.attach")
    out = _handle("host.attach", {"destination": "b@box"}, OWNER)
    assert out["state"] == flow.REFUSED and out["code"] == flow.KIND_NOT_DECLARED


@pytest.mark.parametrize(
    "kind,code",
    [
        (callers.NOT_OWNER, flow.NOT_OWNER_CHAT),
        (callers.UNATTRIBUTABLE, flow.CALLER_UNATTRIBUTABLE),
    ],
)
def test_a_chat_that_is_not_the_owners_is_refused(declared, kind, code) -> None:
    out = _handle("host.attach", {"destination": "b@box"}, callers.AskingChat(kind, "k"))
    assert out == {**out, "state": flow.REFUSED, "code": code}


def test_a_bad_argument_is_refused_before_anyone_is_asked(declared, attach_facts) -> None:
    out = _handle("host.attach", {"destination": "b@box", "app": "other"}, OWNER)
    assert out["code"] == "invalid_argument"


def test_with_no_owner_present_the_answer_names_the_grant_to_ask_for(
    declared, attach_facts
) -> None:
    out = _handle("host.attach", {"destination": "b@box"}, callers.AskingChat(callers.ABSENT))
    assert out["state"] == flow.OWNER_ABSENT
    assert "allow Fleet to host.attach machines matching b@box" in out["message"]


def test_a_chat_no_carrier_can_reach_is_told_so(declared, attach_facts) -> None:
    out = _handle("host.attach", {"destination": "b@box"}, OWNER)
    assert out["state"] == flow.REFUSED and out["code"] == flow.NO_APPROVAL_SURFACE


def _jobs(monkeypatch, *jobs: Any) -> None:
    async def launch_jobs(state: Any) -> list:
        return list(jobs)

    monkeypatch.setattr("kiro_crew.owner_actions.kinds_hosts.launch_jobs", launch_jobs)


def _job(app: str = APP, **over: Any) -> Any:
    fields = dict(
        id="abc123def456",
        launched_by=app,
        removed_at=0,
        provider_id="ssh_attach",
        profile="b@box",
        label="box",
        app_pods=[],
    )
    fields.update(over)
    return SimpleNamespace(**fields)


def test_a_check_of_the_apps_own_host_runs_at_once(declared, monkeypatch) -> None:
    calls: list[tuple[str, dict, Any]] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        calls.append((kind, args, actor))
        return 200, {"ok": True, "preflight": {"ok": True}}

    monkeypatch.setattr(executor, "perform", perform)
    _jobs(monkeypatch, _job())
    out = _handle("host.check", {"job_id": "abc123def456"}, callers.AskingChat(callers.ABSENT))
    assert out["state"] == flow.DONE and out["via"] == VIA_TOOL
    ((kind, args, actor),) = calls
    assert kind == "host.check" and args == {"job_id": "abc123def456", "app": APP}
    assert actor.app == APP and actor.tool == TOOL


def test_a_check_of_another_apps_host_is_refused(declared, monkeypatch) -> None:
    monkeypatch.setattr(executor, "perform", lambda *a: pytest.fail("performed"))
    _jobs(monkeypatch, _job(app="other-app"))
    out = _handle("host.check", {"job_id": "abc123def456"}, OWNER)
    assert out["state"] == flow.REFUSED and out["code"] == "not_this_app"


def test_a_sign_in_code_answer_carries_no_token(declared, monkeypatch) -> None:
    planted = "tok_" + "z" * 40

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        return 200, {
            "signin": {
                "url": "https://device.example/x",
                "code": "ABCD-EFGH",
                "shown_at": 1.0,
                "access_token": planted,
                "ports": [1],
            },
            "job": {"token": planted},
        }

    monkeypatch.setattr(executor, "perform", perform)
    _jobs(monkeypatch, _job(provider_id="aws_ec2"))
    out = _handle("host.sign_in_code", {"job_id": "abc123def456"}, OWNER)
    assert out["result"] == {
        "signin": {"url": "https://device.example/x", "code": "ABCD-EFGH", "shown_at": 1.0}
    }
    assert planted not in json.dumps(out)


class _FakeCarrier:
    name = "fake"

    def __init__(self, answer: Optional[str] = None, ends: Optional[dict] = None) -> None:
        self.answer, self.ends, self.asked = answer, ends, []

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.OWNER_CHAT

    async def ask(self, state: Any, req: flow.OwnerRequest) -> bool:
        self.asked.append(req)
        req.card_id = "card-1"
        if self.answer == "yes":
            asyncio.get_running_loop().call_later(
                0.05, lambda: asyncio.ensure_future(self._yes(state, req))
            )
        return True

    async def _yes(self, state: Any, req: flow.OwnerRequest) -> None:
        flow.settle(state, req.id, await flow.run_now(state, req, VIA_CARD))

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: flow.OwnerRequest) -> Optional[dict]:
        return self.ends


def test_a_yes_in_the_chat_performs_and_answers_done(declared, attach_facts, monkeypatch) -> None:
    calls: list[Any] = []

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        calls.append((kind, args, actor))
        return 201, {"ok": True, "job_id": "j1"}

    monkeypatch.setattr(executor, "perform", perform)
    carrier = _FakeCarrier("yes")
    monkeypatch.setattr(flow, "CARRIERS", [carrier])
    out = _handle("host.attach", {"destination": "b@box"}, OWNER)
    assert out["state"] == flow.DONE and out["via"] == VIA_CARD and out["result"]["job_id"] == "j1"
    (req,) = carrier.asked
    assert req.line.startswith("Fleet asks to attach b@box (ssh user builder")
    assert "A pod there runs as builder and can read and change that user's files." in req.line
    ((kind, args, actor),) = calls
    assert args["acknowledged"] is True and args["app"] == APP and actor.via == VIA_CARD


def test_a_no_answers_declined(declared, attach_facts, monkeypatch) -> None:
    ended = flow.outcome(flow.DECLINED, "host.attach", "r1")
    monkeypatch.setattr(flow, "CARRIERS", [_FakeCarrier(ends=ended)])
    out = _handle("host.attach", {"destination": "b@box"}, OWNER)
    assert out["state"] == flow.DECLINED


def test_no_answer_in_time_names_the_request_and_keeps_it(
    declared, attach_facts, monkeypatch
) -> None:
    monkeypatch.setattr(flow, "CARRIERS", [_FakeCarrier()])
    state = SimpleNamespace()
    out = _run(
        flow.handle(
            state,
            app=APP,
            tool=TOOL,
            kind="host.attach",
            args={"destination": "b@box"},
            chat=OWNER,
            wait_secs=DEFAULT_INTERVAL_SECS,
        )
    )
    assert out["state"] == flow.OWNER_NO_ANSWER and out["card_id"] == "card-1"
    assert flow.find(state, out["request_id"]).kind == "host.attach"


def test_a_request_that_does_not_wait_answers_asked(declared, attach_facts, monkeypatch) -> None:
    monkeypatch.setattr(flow, "CARRIERS", [_FakeCarrier()])
    out = _handle("host.attach", {"destination": "b@box"}, OWNER, wait=0)
    assert out["state"] == flow.ASKED and len(out["request_id"]) == 12


# ── the asking chat ──


def _slot(**attrs: Any) -> Any:
    base = dict(
        _app="",
        turn_running=True,
        linked_session_key="",
        _turn_user_sent=True,
        _turn_owner_sent=True,
    )
    base.update(attrs)
    return SimpleNamespace(**base)


@pytest.mark.parametrize(
    "key,slot,kind",
    [
        ("subagent:x", None, callers.ABSENT),
        ("telegram:dm:1", None, callers.CHANNEL),
        ("dashboard:s1", None, callers.ABSENT),
        ("dashboard:s1", _slot(_app="fleet-app"), callers.NOT_OWNER),
        ("dashboard:s1", _slot(), callers.OWNER_CHAT),
        ("dashboard:s1", _slot(_turn_owner_sent=False), callers.NOT_OWNER),
        ("dashboard:s1", _slot(_turn_owner_sent=False, _turn_user_sent=False), callers.ABSENT),
        ("dashboard:s1", _slot(turn_running=False), callers.ABSENT),
    ],
)
def test_the_asking_chat_is_classified(monkeypatch, key, slot, kind) -> None:
    import kiro_crew.dashboard.session_control as session_control

    monkeypatch.setattr(session_control, "caller_slot_key", lambda state, sk: "s1")
    state = SimpleNamespace(get_slot=lambda k: slot)
    assert callers._classify_slot(state, key).kind == kind


# ── host.sign_in_code with renew ──


def _signin_world(monkeypatch, *, restart_status: int = 202) -> SimpleNamespace:
    """A launched host whose sign-in the page's restart starts again, with a planted token."""
    from aiohttp import web

    from kiro_crew.cloud import launch_job as lj
    from kiro_crew.cloud.launch_job_model import SigninPrompt
    from kiro_crew.dashboard import handlers_cloud as hc
    from kiro_crew.owner_actions import kinds_hosts

    planted = "tok_" + "q" * 40
    job = _job(provider_id="aws_ec2")
    job.status = lj.DONE
    job.signin = SigninPrompt(url="https://device.example/old", code="OLD1-OLD1", shown_at=1.0)
    world = SimpleNamespace(job=job, restarts=[], planted=planted)

    async def restart(state: Any, job_id: str, *, request: Any = None) -> web.Response:
        world.restarts.append((job_id, request))
        if restart_status != 202:
            return web.json_response(
                {
                    "error": "already signed in",
                    "code": "signin_already_complete",
                    "job": {"token": planted},
                },
                status=restart_status,
            )
        job.status = lj.AWAITING_SIGNIN
        job.signin = SigninPrompt(url="https://device.example/new", code="NEW2-NEW2", shown_at=2.0)
        job.signin.access_token = planted  # a field a prompt never carries, planted anyway
        return web.json_response({"token": planted}, status=202)

    async def astore(state: Any) -> Any:
        return SimpleNamespace(get=lambda _id: job if _id == job.id else None)

    monkeypatch.setattr(hc, "restart_signin", restart)
    monkeypatch.setattr(hc, "_astore", astore)
    monkeypatch.setattr(kinds_hosts, "_launch_error", lambda *a, **k: None)
    _jobs(monkeypatch, job)
    return world


def test_renew_starts_the_sign_in_again_and_answers_the_new_code(declared, monkeypatch) -> None:
    world = _signin_world(monkeypatch)
    out = _handle("host.sign_in_code", {"job_id": world.job.id, "renew": True}, OWNER)
    assert out["state"] == flow.DONE and out["via"] == VIA_TOOL
    assert out["result"] == {
        "signin": {"url": "https://device.example/new", "code": "NEW2-NEW2", "shown_at": 2.0},
        "renewed": True,
    }
    assert world.restarts == [(world.job.id, None)]
    assert world.planted not in json.dumps(out)


def test_renew_answers_the_restarts_refusal_without_its_job(declared, monkeypatch) -> None:
    world = _signin_world(monkeypatch, restart_status=409)
    out = _handle("host.sign_in_code", {"job_id": world.job.id, "renew": True}, OWNER)
    assert out["state"] == flow.REFUSED and out["code"] == "signin_already_complete"
    assert world.planted not in json.dumps(out)


def test_renew_of_another_apps_host_is_refused(declared, monkeypatch) -> None:
    from kiro_crew.dashboard import handlers_cloud as hc

    monkeypatch.setattr(hc, "restart_signin", lambda *a, **k: pytest.fail("restarted"))
    _jobs(monkeypatch, _job(app="other-app", provider_id="aws_ec2"))
    out = _handle("host.sign_in_code", {"job_id": "abc123def456", "renew": True}, OWNER)
    assert out["state"] == flow.REFUSED and out["code"] == "not_this_app"


def test_renew_must_be_a_boolean(declared) -> None:
    out = _handle("host.sign_in_code", {"job_id": "abc123def456", "renew": "yes"}, OWNER)
    assert out["state"] == flow.REFUSED and out["code"] == "invalid_argument"


@pytest.mark.parametrize("kind", sorted(request_kinds.REQUEST_KINDS))
def test_an_argument_a_core_kind_does_not_take_is_invalid_argument(kind) -> None:
    """Every core kind refuses an argument it does not take with ``invalid_argument``."""
    with pytest.raises(request_kinds.BadRequest) as caught:
        request_kinds.REQUEST_KINDS[kind].clean({"not_an_argument": 1})
    assert caught.value.code == request_kinds.INVALID_ARGUMENT
    assert "not_an_argument" in caught.value.error


def _held(rid: str, *, answered: bool = False, waited: bool = False) -> flow.OwnerRequest:
    req = flow.OwnerRequest(
        id=rid,
        kind="host.attach",
        app="a",
        tool="t",
        args={},
        facts={},
        line="",
        session_key="dashboard:s1",
        slot_key="s1",
    )
    if answered:
        req.answer = flow.outcome(flow.DONE, req.kind, rid)
    if waited:
        req.waiter = asyncio.get_running_loop().create_future()
    return req


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "want"),
    [
        (flow.DONE, "granted"),
        (flow.DECLINED, "denied"),
        (flow.REFUSED, "denied"),
        (flow.APPROVED, "granted"),
        (flow.ASKED, "no_decision"),
        (flow.OWNER_NO_ANSWER, "no_decision"),
        (flow.OWNER_ABSENT, "no_decision"),
        # Approved, then its answer was lost: it may have run, so never undecided.
    ],
)
async def test_the_request_row_records_what_the_owner_decided(monkeypatch, state, want) -> None:
    rows: list[str] = []
    monkeypatch.setattr(route, "_audit", lambda outcome, *a, **k: rows.append(outcome))
    monkeypatch.setattr(route, "_tool_app", lambda name: ("fleet-app", True))
    monkeypatch.setattr(route, "approval_wait_limit", lambda: 60.0)

    async def asking(_request: Any) -> callers.AskingChat:
        return callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")

    async def handle(*a: Any, **k: Any) -> dict:
        return flow.outcome(state, "host.attach", "r1")

    monkeypatch.setattr(callers, "asking_chat", asking)
    monkeypatch.setattr(flow, "handle", handle)

    @web.middleware
    async def internal(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    app["state"] = SimpleNamespace(get_slot=lambda key: None)
    app.router.add_post(route.REQUEST_PATH, route.api_owner_action_request)
    body = {"tool": "fleet_attach", "request": {"kind": "host.attach", "args": {}}, "wait_secs": 0}
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(route.REQUEST_PATH, json=body)).status == 200
    assert rows == [want]


@pytest.mark.asyncio
async def test_the_route_reads_omitted_args_as_none(monkeypatch) -> None:
    body = {"tool": TOOL, "request": {"kind": "gateway.restart"}, "wait_secs": 10}
    status, answer = await _post_route(monkeypatch, body)
    assert status == 200 and answer["_seen"]["args"] == {}
