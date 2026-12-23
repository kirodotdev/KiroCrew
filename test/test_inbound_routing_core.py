"""The inbound sources on the event-routing core (``kiro_crew.event_handlers``).

Per source (the auto events shim, a channel server's shim, ``POST /api/hooks/agent``
and a registered hook's callback): the same answer in off, shadow and on; a shadow
whose router raises never reaches the source's own path; a refusal is the source's
own "not taken" (a shim holds, cursor kept, never ``DROPPED``; the webhook releases
its claim and its permit). Off calls exactly the functions the source called
before the core.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from webhooks_api_helpers import wired_fixture  # noqa: F401
from webhooks_api_helpers import _payload, _req

from kiro_crew import routing_core, webhooks
from kiro_crew.channel_host import auto_boot, deliver
from kiro_crew.channel_host import host as host_mod
from kiro_crew.channel_host import settings, shim
from kiro_crew.channel_host.host import ChannelHost
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.dashboard.handlers import hooks as H
from kiro_crew.event_core import NO_ROUTE, BindingRegistry, EventRouter
from kiro_crew.event_handlers import channel_host as channel_handlers
from kiro_crew.event_handlers import mcp_events as mcp_handlers
from kiro_crew.event_handlers import webhooks as webhook_handlers

MODES = ("off", "shadow", "on")


def _set_mode(monkeypatch: pytest.MonkeyPatch, core: str, fallback: tuple[str, ...] = ()) -> None:
    routing = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


class _Refuse:
    """The router finds no binding (``no_route``), its refusal before any handler."""

    def decide(self, binding: Any) -> Any:
        return None


class _Boom:
    """A router whose resolve raises (a broken shadow)."""


def _guard(monkeypatch: pytest.MonkeyPatch, guard: Any) -> None:
    """Every inbound router meets *guard* when it resolves; the sources' own paths never do.

    ``_Boom`` breaks only a router's own resolve; any other *guard* rules on each
    resolve the registry answers, through its ``decide(binding)``.
    """
    if isinstance(guard, _Boom):
        built = EventRouter.__init__

        class _Raising:
            def __init__(self, registry: Any) -> None:
                self._registry = registry
                self.source = registry.source

            def resolve(self, event: Any) -> Any:
                raise RuntimeError("the router broke")

            def __len__(self) -> int:
                return len(self._registry)

        def init(self: EventRouter, registry: Any, **kw: Any) -> None:
            built(self, registry, **kw)
            self.registry = _Raising(registry)  # type: ignore[assignment]

        monkeypatch.setattr(EventRouter, "__init__", init)
        return
    real = BindingRegistry.resolve

    def resolve(self: BindingRegistry, event: Any) -> Any:
        binding = real(self, event)
        return guard.decide(binding) if binding is not None else None

    monkeypatch.setattr(BindingRegistry, "resolve", resolve)


def _capture(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[EventRouter]:
    """Record each ``EventRouter`` *module* builds."""
    built: list[EventRouter] = []

    def make(*a: Any, **k: Any) -> EventRouter:
        router = EventRouter(*a, **k)
        built.append(router)
        return router

    monkeypatch.setattr(module, "EventRouter", make)
    return built


def _capture_auto(monkeypatch: pytest.MonkeyPatch) -> list[EventRouter]:
    """Record each ``EventRouter`` the auto events shim builds (imported in ``_shim``)."""
    import kiro_crew.event_core as core

    return _capture(monkeypatch, core)


# -- mcp_events ---------------------------------------------------------------


def _auto_take(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, woke: list[str], answer: bool):
    async def fake_deliver(_state: Any, key: str, text: str, **_k: Any) -> bool:
        woke.append(key)
        return answer

    monkeypatch.setattr(deliver, "deliver_to_session", fake_deliver)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=None), {}, [], tmp_path)
    monkeypatch.setattr(sup, "_bound_as", lambda *a: True)
    s = sup._shim(
        "dashboard:bot", "gh", {"command": "/usr/bin/srv"}, auto_boot.Subscription("e", {})
    )
    return s.deliver


_MCP_EVENT = {"name": "e", "eventId": "ev-1", "data": {}}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, False])
async def test_the_auto_shim_answers_the_same_in_every_mode(monkeypatch, tmp_path, answer) -> None:
    seen = {}
    for core in MODES:
        _set_mode(monkeypatch, core)
        woke: list[str] = []
        take = _auto_take(monkeypatch, tmp_path, woke, answer)
        seen[core] = (await take(dict(_MCP_EVENT)), woke)
    assert seen["off"] == seen["shadow"] == seen["on"] == (answer, ["dashboard:bot"])


@pytest.mark.asyncio
async def test_the_auto_shim_holds_an_event_the_router_refuses(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    _guard(monkeypatch, _Refuse())
    woke: list[str] = []
    take = _auto_take(monkeypatch, tmp_path, woke, True)
    assert await take(dict(_MCP_EVENT)) is False
    assert woke == []


@pytest.mark.asyncio
async def test_a_broken_shadow_never_reaches_the_auto_shim(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "shadow")
    _guard(monkeypatch, _Boom())
    built = _capture_auto(monkeypatch)
    woke: list[str] = []
    take = _auto_take(monkeypatch, tmp_path, woke, True)
    assert await take(dict(_MCP_EVENT)) is True
    assert woke == ["dashboard:bot"] and built[0].shadow_stats.errors == 1


@pytest.mark.asyncio
async def test_a_denied_server_holds_before_the_router_is_asked(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    built = _capture_auto(monkeypatch)
    woke: list[str] = []
    take = _auto_take(monkeypatch, tmp_path, woke, True)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: False)
    assert await take(dict(_MCP_EVENT)) is False
    assert woke == [] and built[0].attempts() == []


# -- channel_host -------------------------------------------------------------


def _event(cursor: int, kind: str = "") -> dict[str, Any]:
    data = {
        "channel_type": "chat",
        "conversation_id": "C1",
        "thread_id": "",
        "message_id": f"m{cursor}",
        "user_id": "U1",
        "text": f"hello {cursor}",
    }
    if kind:
        data["kind"] = kind
    return {
        "eventId": f"chat:bot-main:{cursor}",
        "name": "message.received",
        "cursor": str(cursor),
        "data": data,
    }


def _entry() -> dict[str, Any]:
    return {
        "command": [sys.executable, "-m", "kirocrew_channel_chat"],
        "env": {"CHAT_API_BASE": "http://127.0.0.1:9/api", "CHAT_BOT_TOKEN": "secret://chat-bot"},
        "account": "bot-main",
        "bots": {"momo": {"session": "dashboard:chat-1-a", "allow_senders": ["U1"]}},
    }


def _host(tmp_path: Any, answer: Any, log: list[str], stop: Any = None) -> ChannelHost:
    async def inner(server: str, bot: str, session_key: str, event: dict[str, Any]) -> Any:
        log.append(f"deliver {event['eventId']}")
        return answer

    spec = settings.parse_server("chat", _entry())
    assert spec is not None
    host = ChannelHost([spec], tmp_path, inner, lambda env: {}, stop=stop)
    host.servers[0].ready.set()
    return host


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, False, shim.DROPPED])
async def test_a_channel_shim_answers_the_same_in_every_mode(monkeypatch, tmp_path, answer) -> None:
    seen = {}
    for core in MODES:
        _set_mode(monkeypatch, core)
        log: list[str] = []
        host = _host(tmp_path / core, answer, log)
        taker = host._shim(host.servers[0], "momo", "dashboard:chat-1-a")
        seen[core] = (await taker.deliver(_event(1)), log)
    assert seen["off"] == seen["shadow"] == seen["on"]
    assert seen["on"][0] == answer


@pytest.mark.asyncio
async def test_a_refused_channel_event_is_held_with_its_cursor_kept(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    _guard(monkeypatch, _Refuse())
    log: list[str] = []
    host = _host(tmp_path, True, log)
    taker = host._shim(host.servers[0], "momo", "dashboard:chat-1-a")
    store = shim.CursorStore(tmp_path / "c.json")
    s = shim.EventsShim("chat", "momo", lambda: "http://127.0.0.1:1/mcp", "k", store, taker.deliver)
    assert await taker.deliver(_event(1)) is False  # never DROPPED: that would ack it
    assert await s._take({"events": [_event(1)], "cursor": "1"}) is False
    assert log == [] and s.cursor == "0" and store.load("momo") == "0"


@pytest.mark.asyncio
async def test_a_broken_shadow_never_reaches_the_channel_shim(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "shadow")
    _guard(monkeypatch, _Boom())
    built = _capture(monkeypatch, host_mod)
    log: list[str] = []
    host = _host(tmp_path, True, log)
    taker = host._shim(host.servers[0], "momo", "dashboard:chat-1-a")
    assert await taker.deliver(_event(1)) is True
    assert log == ["deliver chat:bot-main:1"] and built[0].shadow_stats.errors == 1


@pytest.mark.asyncio
async def test_a_channel_shim_shadow_agrees_with_each_branch(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "shadow")
    built = _capture(monkeypatch, host_mod)
    stops: list[str] = []

    async def stop(*args: Any) -> None:
        stops.append(args[2])

    host = _host(tmp_path, True, [], stop=stop)
    taker = host._shim(host.servers[0], "momo", "dashboard:chat-1-a")
    assert await taker.deliver(_event(1)) is True
    assert await taker.deliver(_event(2, kind="stop")) is True
    stats = built[0].shadow_stats
    assert (stats.resolved, stats.mismatches, stats.errors) == (2, 0, 0)
    assert stops == ["dashboard:chat-1-a"]


@pytest.mark.asyncio
async def test_a_stop_is_answered_while_a_message_is_held_under_on(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    stops: list[str] = []

    async def stop(*args: Any) -> None:
        stops.append(args[3])

    log: list[str] = []
    host = _host(tmp_path, False, log, stop=stop)  # the session holds every message
    taker = host._shim(host.servers[0], "momo", "dashboard:chat-1-a")
    store = shim.CursorStore(tmp_path / "c.json")
    s = shim.EventsShim("chat", "momo", lambda: "http://127.0.0.1:1/mcp", "k", store, taker.deliver)
    assert await s._take({"events": [_event(1)], "cursor": "1"}) is False

    class Client:
        async def call_tool(self, name: str, args: dict[str, Any], timeout: float) -> Any:
            assert args["name"] == shim.STOP_QUERY
            return {"events": [_event(2, kind="stop")], "cursor": "2", "hasMore": False}

    await s._answer_held_stops(Client())
    assert stops == ["C1"] and s.cursor == "0" and log == ["deliver chat:bot-main:1"]


# -- webhooks / register_hook -------------------------------------------------

KEY = "hook:ci:build-42"


def _hook_state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, registered: bool) -> Any:
    state = _make_state(tmp_path)
    state.sessions.record_failure = AsyncMock()
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.notify = MagicMock()
    state.slack_client = None
    state.memory_startup_task = None
    state._background_tasks = set()

    async def inner(*_a: Any, **_k: Any) -> str:
        return "Build 42 fixed."

    monkeypatch.setattr(H, "_run_hook_inner", inner)
    monkeypatch.setattr(H, "_load_hook_execution", lambda _key: None)
    monkeypatch.setattr(H, "_hook_registered", lambda _key: registered)
    monkeypatch.setattr(H, "_answer_return_enabled", lambda: True)
    return state


async def _call(
    state: Any, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, Any], Any]:
    raw, _secret, _entry = webhooks.token_store().create("CI", require_signature=False)
    body = {"message": "build 42 failed", "sessionKey": KEY, "wait": 30, "deliver": False}
    sent = {"Authorization": f"Bearer {raw}", **(headers or {})}
    req = _req("POST", "/api/hooks/agent", body=body, headers=sent)
    req.app["state"] = state
    resp = await H.api_hooks_agent(req)
    results = await asyncio.gather(*state._background_tasks)
    return resp.status, await _payload(resp), results


def _release(session_key: str) -> None:
    """What the real runner's ``finally`` gives back; a stand-in runner must too, or the
    next test finds the claim and permit still held."""
    H._hook_inflight_sessions.discard(session_key)
    H._hook_semaphore.release()


def _free() -> tuple[bool, int]:
    return KEY in H._hook_inflight_sessions, H._hook_semaphore._value


def _modes_for(part: str) -> list[tuple[str, tuple[str, ...]]]:
    """Each mode of *part* with the other webhook part kept off by fallback."""
    other = (
        webhook_handlers.PART_REGISTER_HOOK
        if part == webhook_handlers.SOURCE
        else webhook_handlers.SOURCE
    )
    return [("off", ()), ("shadow", (other,)), ("on", (other,)), ("on", ())]


def _webhook_routers(monkeypatch: pytest.MonkeyPatch) -> list[EventRouter]:
    built: list[EventRouter] = []
    real = H._webhook_router

    def make() -> tuple[BindingRegistry, EventRouter]:
        registry, router = real()
        built.append(router)
        return registry, router

    monkeypatch.setattr(H, "_webhook_router", make)
    return built


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [False, True])
async def test_a_webhook_answers_the_same_in_every_mode(
    wired, tmp_path, monkeypatch, registered
) -> None:
    part = webhook_handlers.part_of(registered)
    before = _free()
    seen = {}
    for core, fallback in _modes_for(part):
        _set_mode(monkeypatch, core, fallback)
        state = _hook_state(tmp_path, monkeypatch, registered)
        status, payload, results = await _call(state)
        seen[(core, fallback)] = (status, payload["outcome"], payload["answer"], results)
        assert _free() == before
    first = seen[("off", ())]
    assert all(v == first for v in seen.values())
    assert first[:3] == (200, "completed", "Build 42 fixed.")


@pytest.mark.asyncio
async def test_on_records_which_kind_of_callback_ran(wired, tmp_path, monkeypatch) -> None:
    _set_mode(monkeypatch, "on")
    built = _webhook_routers(monkeypatch)
    for registered in (True, False):
        await _call(_hook_state(tmp_path, monkeypatch, registered))
    ran = [(a.binding, a.outcome) for router in built for a in router.attempts()]
    assert ran == [
        (webhook_handlers.BINDING_REGISTER_HOOK, "completed"),
        (webhook_handlers.BINDING_HOOK_AGENT, "completed"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [False, True])
async def test_a_refused_webhook_releases_its_claim_and_permit(
    wired, tmp_path, monkeypatch, registered
) -> None:
    _set_mode(monkeypatch, "on")
    _guard(monkeypatch, _Refuse())
    before = _free()
    state = _hook_state(tmp_path, monkeypatch, registered)
    status, payload, results = await _call(state)
    assert (status, payload["code"], results) == (503, "route_refused", [])
    assert _free() == before == (False, before[1])


@pytest.mark.asyncio
async def test_a_refusal_inside_the_task_still_releases_claim_and_permit(
    wired, tmp_path, monkeypatch
) -> None:
    """A route that admits in the request task and refuses when the task runs."""
    _set_mode(monkeypatch, "on")
    asked: list[str] = []

    class Late:
        def decide(self, binding: Any) -> Any:
            asked.append(binding.name)
            return binding if len(asked) == 1 else None

    _guard(monkeypatch, Late())
    before = _free()
    status, payload, _ = await _call(_hook_state(tmp_path, monkeypatch, False))
    assert status == 200 and asked == ["hook_agent", "hook_agent"]
    assert payload["outcome"] == webhooks.OUTCOME_ERROR and "answer" not in payload
    assert _free() == before


@pytest.mark.asyncio
async def test_a_resolve_that_raises_inside_the_task_still_releases_claim_and_permit(
    wired, tmp_path, monkeypatch
) -> None:
    """The router's ERROR outcome before its handler ran never reached the runner's
    ``finally``, so the task releases the claim and permit and answers an error."""
    _set_mode(monkeypatch, "on")
    asked: list[str] = []

    class LateBoom:
        def decide(self, binding: Any) -> Any:
            asked.append(binding.name)
            if len(asked) > 1:
                raise RuntimeError("the resolve broke")
            return binding

    _guard(monkeypatch, LateBoom())
    before = _free()
    status, payload, _ = await _call(_hook_state(tmp_path, monkeypatch, False))
    assert status == 200 and asked == ["hook_agent", "hook_agent"]
    assert payload["outcome"] == webhooks.OUTCOME_ERROR and "answer" not in payload
    assert _free() == before


@pytest.mark.asyncio
async def test_a_runner_that_raises_is_released_once_by_its_own_finally(
    wired, tmp_path, monkeypatch
) -> None:
    """Once the handler started, only the runner releases: the task re-raises its error
    (so the receipt carries no outcome) and gives back no second permit."""
    _set_mode(monkeypatch, "on")
    state = _hook_state(tmp_path, monkeypatch, False)

    async def run(_state: Any, session_key: str, *a: Any, **k: Any) -> tuple[str, str]:
        _release(session_key)
        raise RuntimeError("the turn broke")

    monkeypatch.setattr(H, "_run_hook_agent", run)
    before = _free()
    status, payload, _ = await _call(state)
    assert (status, payload["status"], "outcome" in payload) == (200, "accepted", False)
    assert _free() == before


@pytest.mark.asyncio
async def test_a_broken_webhook_shadow_never_reaches_the_run(wired, tmp_path, monkeypatch) -> None:
    _set_mode(monkeypatch, "shadow")
    _guard(monkeypatch, _Boom())
    built = _webhook_routers(monkeypatch)
    status, payload, _ = await _call(_hook_state(tmp_path, monkeypatch, False))
    assert (status, payload["outcome"]) == (200, "completed")
    assert built[0].shadow_stats.errors == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("registered", [False, True])
async def test_off_calls_exactly_todays_functions(wired, tmp_path, monkeypatch, registered) -> None:
    """With both webhook parts off, a test that patches only ``_load_hook_execution``
    and ``_run_hook_agent`` is honoured: no registration read, no router."""
    _set_mode(monkeypatch, "off")
    state = _hook_state(tmp_path, monkeypatch, registered)

    def never(*_a: Any) -> Any:
        raise AssertionError("off calls today's functions only")

    monkeypatch.setattr(H, "_hook_registered", never)
    monkeypatch.setattr(H, "_webhook_router", never)
    ran: list[str] = []

    async def run(_state: Any, session_key: str, *a: Any, **k: Any) -> tuple[str, str]:
        ran.append(session_key)
        _release(session_key)
        return "completed", "patched"

    monkeypatch.setattr(H, "_run_hook_agent", run)
    before = _free()
    status, payload, _ = await _call(state)
    assert (status, payload["answer"], ran) == (200, "patched", [KEY])
    assert _free() == before


@pytest.mark.asyncio
async def test_on_runs_a_patched_runner_too(wired, tmp_path, monkeypatch) -> None:
    _set_mode(monkeypatch, "on")
    state = _hook_state(tmp_path, monkeypatch, False)

    async def run(_state: Any, session_key: str, *a: Any, **k: Any) -> tuple[str, str]:
        _release(session_key)
        return "completed", "patched"

    monkeypatch.setattr(H, "_run_hook_agent", run)
    _status, payload, _ = await _call(state)
    assert payload["answer"] == "patched"


def test_the_registration_read_says_whether_the_row_is_registered(monkeypatch, tmp_path) -> None:
    import json

    from kiro_crew.dashboard.handlers import hooks_webhook_intake as intake

    path = tmp_path / "hooks.json"
    # Through the facade: more than one owner binds the name.
    monkeypatch.setattr(H, "_hook_store_path", lambda: path)
    assert intake._hook_registered("hook:a") is False
    path.write_text(json.dumps({"a": {"context_summary": "s"}, "c": "x"}), encoding="utf-8")
    assert intake._hook_registered("hook:a") is True
    assert intake._hook_registered("hook:b") is False
    assert intake._hook_registered("hook:c") is False


def test_no_route_is_a_refusal_the_route_answers() -> None:
    evt = webhook_handlers.hook_event(KEY, False, ((), {}))
    assert webhook_handlers.refusal(BindingRegistry(webhook_handlers.SOURCE), evt) == NO_ROUTE
    registry, _router = H._webhook_router()
    assert webhook_handlers.refusal(registry, evt) == ""


@pytest.mark.asyncio
async def test_no_route_holds_a_shim_event(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    monkeypatch.setattr(
        channel_handlers, "channel_host_registry", lambda **_k: BindingRegistry("channel_host")
    )
    host = _host(tmp_path, True, [])
    taker = host._shim(host.servers[0], "momo", "dashboard:chat-1-a")
    assert await taker.deliver(_event(1)) is False
    monkeypatch.setattr(
        mcp_handlers, "mcp_events_registry", lambda **_k: BindingRegistry("mcp_events")
    )
    woke: list[str] = []
    take = _auto_take(monkeypatch, tmp_path, woke, True)
    assert await take(dict(_MCP_EVENT)) is False and woke == []


def test_each_webhook_delivery_has_its_own_id_and_names_its_session() -> None:
    first = webhook_handlers.hook_event(KEY, False, ((), {}))
    second = webhook_handlers.hook_event(KEY, False, ((), {}))
    assert first.resource_id == second.resource_id == KEY
    assert first.id != second.id
    assert first.id.startswith(f"{KEY}#") and second.id.startswith(f"{KEY}#")


@pytest.mark.parametrize(
    "headers,expected",
    [
        (
            {"X-GitHub-Delivery": "72d3162e-cc78-11e3-81ab-4c9367dc0958"},
            "72d3162e-cc78-11e3-81ab-4c9367dc0958",
        ),
        ({"Idempotency-Key": "run-42"}, "run-42"),
        ({"X-GitHub-Delivery": "bad id with spaces"}, ""),
        ({"X-Delivery-Id": "x" * 200}, ""),
        ({}, ""),
    ],
)
def test_a_webhook_names_its_delivery_by_the_senders_id_when_usable(headers, expected) -> None:
    assert webhook_handlers.delivery_id(headers) == expected
    evt = webhook_handlers.hook_event(KEY, False, ((), {}), webhook_handlers.delivery_id(headers))
    assert evt.resource_id == KEY
    if expected:
        assert evt.id == f"{KEY}#{expected}"
    else:
        assert evt.id.startswith(f"{KEY}#") and len(evt.id) > len(KEY) + 1


@pytest.mark.asyncio
async def test_the_route_records_the_senders_delivery_id(wired, tmp_path, monkeypatch) -> None:
    _set_mode(monkeypatch, "on")
    built = _webhook_routers(monkeypatch)
    status, _payload_, _ = await _call(
        _hook_state(tmp_path, monkeypatch, False), {"X-GitHub-Delivery": "delivery-7"}
    )
    assert status == 200
    (attempt,) = built[0].attempts()
    assert (attempt.event_id, attempt.resource_id) == (f"{KEY}#delivery-7", KEY)
