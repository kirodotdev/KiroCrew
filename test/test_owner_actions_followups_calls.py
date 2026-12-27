"""Owner actions: what core does with an app's own route and its answers (#58639 follow-ups)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from kiro_crew.apps import owner_action_calls
from kiro_crew.apps.route_registry import ROUTE_FAILED
from kiro_crew.owner_actions import requests as flow
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "fleet-app"
PERFORM = {"owner_action": {"phase": "perform"}}
CHECK = {"owner_action": {"phase": "check"}}


class _Registry:
    def __init__(self, handler: Any) -> None:
        self.handler = handler

    async def call_owner_action(self, app: str, path: str, request: Any) -> Any:
        return await self.handler()


def _call(handler: Any, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return asyncio.run(owner_action_calls._in_gateway(_Registry(handler), APP, "/act", payload))


def test_a_redirect_after_perform_is_an_end_nobody_knows() -> None:
    async def handler() -> Any:
        raise web.HTTPSeeOther("/done")

    status, body = _call(handler, PERFORM)
    assert (status, body["code"]) == (504, flow.OUTCOME_UNKNOWN)


@pytest.mark.parametrize("wrap", [bytes, bytearray, memoryview])
def test_an_in_gateway_answer_keeps_its_body_whatever_holds_the_bytes(wrap) -> None:
    async def handler() -> Any:
        return web.Response(body=wrap(b'{"facts": {"files": "a"}}'), status=200)

    assert _call(handler, CHECK) == (200, {"facts": {"files": "a"}})


@pytest.mark.parametrize("payload,code", [(PERFORM, flow.OUTCOME_UNKNOWN), (CHECK, ROUTE_FAILED)])
def test_a_cancel_the_app_let_out_does_not_cancel_the_caller(payload, code) -> None:
    async def handler() -> Any:
        own = asyncio.get_running_loop().create_future()
        own.cancel()
        return await own

    assert _call(handler, payload)[1]["code"] == code


def test_cancelling_the_caller_still_cancels_the_app_call() -> None:
    async def scenario() -> bool:
        parked, stopped = asyncio.Event(), asyncio.Event()

        async def handler() -> Any:
            parked.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        task = asyncio.ensure_future(
            owner_action_calls._in_gateway(_Registry(handler), APP, "/act", PERFORM)
        )
        await asyncio.wait_for(parked.wait(), FALLBACK_TIMEOUT_SECS)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(stopped.wait(), FALLBACK_TIMEOUT_SECS)
        return True

    assert asyncio.run(scenario())


@pytest.mark.parametrize("status", [200, 409])
def test_an_answer_that_broke_off_after_its_status_keeps_it(monkeypatch, status) -> None:
    import aiohttp

    from kiro_crew.apps import routes as routes_proxy

    class _Broken:
        async def read(self, n: int = -1) -> bytes:
            raise aiohttp.ClientPayloadError("broke off")

    class _Resp:
        content = _Broken()

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    class _Session:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        def post(self, *a: Any, **k: Any) -> Any:
            return _Resp()

    _Resp.status = status
    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(routes_proxy, "_resolve_app_backend_url", lambda app: "http://127.0.0.1:9")
    monkeypatch.setattr(routes_proxy, "_get_app_secret", lambda app: "s" * 32)
    assert asyncio.run(owner_action_calls._to_backend(APP, "/act", PERFORM)) == (status, {})


def test_an_apps_own_route_failed_code_is_its_answer() -> None:
    async def handler() -> Any:
        return web.json_response({"code": ROUTE_FAILED, "error": "ours"}, status=409)

    status, body = _call(handler, PERFORM)
    assert (status, body) == (409, {"code": ROUTE_FAILED, "error": "ours"})


def test_facts_dense_with_wide_characters_are_refused_as_facts_not_as_the_card() -> None:
    from kiro_crew.change_card_owner_action import _MAX_PART_BYTES, _small

    value = {"names": "\U0001f600" * (_MAX_PART_BYTES // 8)}
    assert len(json.dumps(value, ensure_ascii=False)) < _MAX_PART_BYTES < len(json.dumps(value))
    with pytest.raises(Exception, match="too large"):
        _small(value, "facts")


def test_a_yes_after_the_declaration_changed_never_runs_the_new_route(monkeypatch) -> None:
    from dataclasses import replace

    from kiro_crew.apps.owner_actions_manifest import AppKind
    from kiro_crew.owner_actions import app_kinds
    from kiro_crew.owner_actions.model import Actor

    calls: list[Any] = []

    async def call(app: str, route: str, payload: dict) -> tuple[int, dict]:
        calls.append(route)
        return 200, {"ok": True}

    monkeypatch.setattr(owner_action_calls, "call", call)
    monkeypatch.setattr(app_kinds, "_audit", lambda *a: None)
    decl = AppKind("files.discard", "discard", "files", "high", "/discard", (), ())
    req = SimpleNamespace(app=APP, args={}, facts=app_kinds.facts_of(decl, {"facts": {}}), id="r1")
    actor = Actor(via="card", caller="owner", host_owner=True, app=APP, tool="t", session="s")
    changed = replace(decl, route="/discard-everything")
    status, body = asyncio.run(app_kinds._run(changed)(None, req, actor))
    assert (status, body["code"], calls) == (409, flow.FACTS_CHANGED, [])
    assert asyncio.run(app_kinds._run(decl)(None, req, actor))[0] == 200 and calls == ["/discard"]


def test_an_apps_own_argument_named_for_app_is_not_a_cross_app_target(monkeypatch) -> None:
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset({"files.discard"}))
    assert asyncio.run(flow._may_ask(APP, "files.discard", {"for_app": "another-app"}))
    # A core kind still reads it as another app's host.
    monkeypatch.setattr(
        "kiro_crew.apps.core_route_grants.app_holds_exact_entry", lambda app, entry: False
    )
    assert not asyncio.run(flow._may_ask(APP, "gateway.restart", {"for_app": "another-app"}))


def test_a_character_that_does_not_print_is_shown_as_its_escape() -> None:
    from kiro_crew.owner_actions.request_kinds import whole

    assert whole("a\u200bb.txt") == "a\\u200bb.txt"
    assert whole("plain name") == "plain name"
