"""``POST /v1/crew/chats/{chat_id}/continue``: continue one dashboard chat.

The harness of ``test_crew_api_chat_send``: a real dashboard state, chat list, Continue and
turn runner; the engine is a double. The same chat is put in the same state twice, and the
dashboard's Continue on one is compared with this route on the other.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest
import pytest_asyncio
import yaml
from aiohttp.test_utils import TestClient, TestServer
from crew_pause_store import isolate_pause_store
from jsonschema import Draft202012Validator
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)
from test_crew_api_chat_send import _SPEC, _app, _Crew

from kiro_crew import crew_pause
from kiro_crew.dashboard import chat_handlers, crew_api_auth
from kiro_crew.dashboard import crew_api_chat_continue as cont
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard.chat_utils import SESSION_START_FAILED_KIND
from kiro_crew.dashboard.crew_api_chat_names import CONTINUE_PATH
from kiro_crew.dashboard.crew_api_responses import _GRANT_ROW_MARKS
from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import async_wait_until

KEY = {"Idempotency-Key": "one-continue"}
DASHBOARD = "/api/chat/slots/{slot}/continue"


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    isolate_pause_store(monkeypatch, tmp_path / "pause.json")
    crew = _Crew(tmp_path)
    crew.state.subagents = None
    #: What each Continue put in a queue, by chat.
    crew.queued = {}
    insert = _ChatSlot.queue_insert

    def _insert(slot: Any, index: int, text: str, **kwargs: Any) -> Any:
        crew.queued.setdefault(slot.key, []).append((index, text, kwargs))
        return insert(slot, index, text, **kwargs)

    monkeypatch.setattr(_ChatSlot, "queue_insert", _insert)
    async with TestClient(TestServer(_routes(crew))) as client:
        crew.http = client
        try:
            yield crew
        finally:
            crew.engine.go.set()
            for slot in crew.state._slots.values():
                if slot.task is not None:
                    await asyncio.wait({slot.task}, timeout=30)


def _routes(crew: Any) -> Any:
    app = _app(crew)
    app.router.add_post(CONTINUE_PATH, cont.api_chat_continue)
    app.router.add_post(DASHBOARD, chat_handlers.api_chat_slot_continue)
    return app


async def _post(
    crew: Any,
    chat: str,
    status: int,
    body: str | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    given = {**({"Content-Type": "application/json"} if body else {}), **(headers or {})}
    resp = await asyncio.wait_for(
        crew.http.post(CONTINUE_PATH.replace("{chat_id}", chat), data=body, headers=given),
        timeout=30,
    )
    answer = await resp.json()
    assert resp.status == status, answer
    if status == 409 and answer["error"]["code"] == "chat_busy":
        assert int(resp.headers["Retry-After"]) == answer["error"]["retry_after"] > 0
    else:
        assert "Retry-After" not in resp.headers
    return answer


# ── the chat's states, each made on a slot ───────────────────────────────────


def _ended(_crew: Any, slot: Any) -> None:
    slot.append("user", "do the thing", "msg msg-u")
    slot.append("assistant", "done", "msg msg-a")


def _cut(_crew: Any, slot: Any) -> None:
    slot.append("user", "do the thing", "msg msg-u")


def _cut_by_a_limit(_crew: Any, slot: Any) -> None:
    _cut(_crew, slot)
    slot.append("error", "Rate limited.", "msg msg-err", meta={"kind": "rate_limit"})


def _empty(_crew: Any, _slot: Any) -> None:
    pass


def _waiting(crew: Any, slot: Any) -> None:
    _ended(crew, slot)
    slot.queue_append("next, please")


def _waited_through_a_restart(crew: Any, slot: Any) -> None:
    _cut(crew, slot)
    slot.queue_append("next, please")
    slot._queue[-1][RESTORED_QUEUE_KEY] = True


def _running(crew: Any, slot: Any) -> None:
    _cut(crew, slot)
    slot.task = asyncio.ensure_future(crew.engine.go.wait())
    crew.engine.go.clear()


def _stopping(crew: Any, slot: Any) -> None:
    _ended(crew, slot)
    slot._stop_state = "soft"


def _approval(crew: Any, slot: Any) -> None:
    _ended(crew, slot)
    slot._approval_futures["r1"] = asyncio.get_running_loop().create_future()


def _failed_starts(crew: Any, slot: Any) -> None:
    _cut(crew, slot)
    for _ in range(2):
        slot.append("error", "no start", "msg msg-err", meta={"kind": SESSION_START_FAILED_KIND})


def _an_apps(_crew: Any, slot: Any) -> None:
    slot.append("user", "app text", "msg msg-u", meta=dict.fromkeys(_GRANT_ROW_MARKS, True))
    slot.append("assistant", "done", "msg msg-a")


def _cron_record(crew: Any, slot: Any) -> None:
    _ended(crew, slot)
    slot.cron_run_read_only = True


def _peer_record(crew: Any, slot: Any) -> None:
    _ended(crew, slot)
    slot.executor = "remote"


def _paused_worker(crew: Any, slot: Any) -> None:
    _ended(crew, slot)
    crew_pause.pause("root", [slot.key], [])


#: State -> the dashboard's refusal (``""`` when it continues), this route's own.
STATES: dict[str, tuple[Callable[[Any, Any], None], str, str]] = {
    "ended": (_ended, "", ""),
    "cut": (_cut, "", ""),
    "cut by a limit": (_cut_by_a_limit, "", ""),
    "waited through a restart": (_waited_through_a_restart, "", ""),
    "empty": (_empty, "slot_empty", "slot_empty"),
    "a message waits": (_waiting, "slot_queue_pending", "slot_queue_pending"),
    "an approval is open": (_approval, "slot_approval_pending", "slot_approval_pending"),
    "its session failed twice": (_failed_starts, "session_start_repeat", "session_start_repeat"),
    "an app's message": (_an_apps, "app_message_replay_refused", "app_message_replay_refused"),
    # The contract's own codes.
    "running": (_running, "slot_running", "chat_busy"),
    "stopping": (_stopping, "slot_stopping", "chat_busy"),
    "a cron run's record": (_cron_record, "cron_run_read_only", "chat_read_only"),
    "a peer's record": (_peer_record, "relay_archive_read_only", "chat_read_only"),
    # The one state the two differ in: here the owner hands the worker back themselves.
    "paused": (_paused_worker, "", "crew_paused"),
}


def _plain(queued: list[Any]) -> list[Any]:
    """What a Continue queued, as plain values."""
    return json.loads(json.dumps(queued, default=str, sort_keys=True))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", STATES)
async def test_it_does_what_the_dashboards_continue_does(crew, name) -> None:
    make, theirs, ours = STATES[name]
    (one, _), (two, chat) = crew.chat("c1"), crew.chat("c2")
    for slot in (one, two):
        make(crew, slot)
    crew.queued.clear()

    resp = await crew.http.post(DASHBOARD.replace("{slot}", "c1"), json={})
    answer = await resp.json()
    assert (resp.status, answer.get("code", "")) == (409 if theirs else 200, theirs), answer
    got = await _post(crew, chat, 409 if ours else 202)
    if ours:
        assert got["error"]["code"] == ours and "c2" not in crew.queued
        if ours == "session_start_repeat":
            assert got["error"]["message"] == cont._START_REPEAT
    else:
        assert got == {"object": "chat.continue", "chat": chat, "status": "accepted"}
        # The same words, and the same rights to run them.
        assert _plain(crew.queued["c2"]) == _plain(crew.queued["c1"])
        await async_wait_until(lambda: len(crew.engine.prompts) == 2)
    if name == "waited through a restart":
        assert [e["content"] for e in two._queue] == ["next, please"]


@pytest.mark.asyncio
async def test_a_sub_agent_at_work_refuses_both(crew, monkeypatch) -> None:
    from kiro_crew.dashboard.chat_api import slot_guards

    async def _attached(*_args: Any) -> bool:
        return True

    for module in (slot_guards, chat_handlers):
        monkeypatch.setattr(module, "subagents_attached_async", _attached, raising=False)
    slot, chat = crew.chat()
    _ended(crew, slot)
    resp = await crew.http.post(DASHBOARD.replace("{slot}", "c1"), json={})
    assert (resp.status, (await resp.json())["code"]) == (409, "slot_subagents_running")
    refused = await _post(crew, chat, 409)
    assert refused["error"]["code"] == "slot_subagents_running"
    assert not crew.queued


# ── a pause or a close that lands while it waits for the chat's lock ─────────


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["dashboard", "crew api"])
async def test_a_pause_that_lands_in_the_wait_holds_the_chat_here_only(crew, route) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    await slot._lock.acquire()
    try:
        path = DASHBOARD.replace("{slot}", "c1")
        if route == "crew api":
            path = CONTINUE_PATH.replace("{chat_id}", chat)
        post = asyncio.ensure_future(crew.http.post(path))
        await async_wait_until(lambda: bool(slot._lock._waiters))
        crew_pause.pause("root", [slot.key], [])
    finally:
        slot._lock.release()
    resp = await asyncio.wait_for(post, timeout=30)
    if route == "dashboard":
        assert resp.status == 200 and crew.queued
        return
    assert (resp.status, (await resp.json())["error"]["code"]) == (409, "crew_paused")
    assert not crew.queued and not crew.engine.prompts
    assert crew_pause.holds_turn(slot.key)


@pytest.mark.asyncio
async def test_a_chat_that_closes_in_the_wait_is_not_found(crew) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    await slot._lock.acquire()
    try:
        post = asyncio.ensure_future(_post(crew, chat, 404))
        await async_wait_until(lambda: bool(slot._lock._waiters))
        slot._closing += 1
    finally:
        slot._lock.release()
    assert (await post)["error"]["code"] == "not_found"
    assert not crew.queued
    slot._closing -= 1


@pytest.mark.asyncio
async def test_a_pause_left_by_a_chat_that_is_no_root_does_not_hold_it(crew) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    crew_pause.pause(slot.key, [], [])
    await _post(crew, chat, 202)
    await async_wait_until(lambda: len(crew.engine.prompts) == 1)


@pytest.mark.asyncio
async def test_a_pause_left_by_a_chat_that_is_no_root_does_not_send_what_waits(crew) -> None:
    slot, chat = crew.chat()
    _waiting(crew, slot)
    crew_pause.pause(slot.key, [], [])
    refused = await _post(crew, chat, 409)
    assert refused["error"]["code"] == "slot_queue_pending"
    assert [e["content"] for e in slot._queue] == ["next, please"]
    assert not crew.engine.prompts


@pytest.mark.asyncio
async def test_a_pause_right_after_the_first_look_is_not_undone(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    looks: list[bool] = []
    paused = cont._paused

    def _look(asked: Any) -> bool:
        looks.append(paused(asked))
        if len(looks) == 1:
            crew_pause.pause("root", [slot.key], [])
        return looks[-1]

    monkeypatch.setattr(cont, "_paused", _look)
    refused = await _post(crew, chat, 409)
    assert refused["error"]["code"] == "crew_paused" and looks == [False, True]
    assert crew_pause.holds_turn(slot.key) and not crew.queued


# ── the request ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_body_is_empty_or_an_empty_object(crew) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    for body in ('{"approval_mode": "yolo"}', '{"text": "go"}', "[]", "nope", "null"):
        refused = await _post(crew, chat, 400, body)
        assert refused["error"]["code"] == "invalid_request"
    refused = await _post(crew, chat, 415, "{}", {"Content-Type": "text/plain"})
    assert refused["error"]["code"] == "unsupported_media_type"
    assert not crew.queued
    await _post(crew, chat, 202, "{}")


@pytest.mark.asyncio
async def test_no_one_else_reaches_it(crew) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    refused = await _post(crew, chat, 403, headers={"X-Test-Grant": "1"})
    assert refused["error"]["code"] == "owner_only"
    await _post(crew, chat, 403, headers={"X-Test-App": "some-app"})
    missing = await _post(crew, "chat_" + "0" * 32, 404)
    assert missing["error"]["code"] == "not_found"
    slot.memory_mode = "incognito"
    hidden = await _post(crew, chat, 404)
    assert hidden["error"] | {"request_id": ""} == missing["error"] | {"request_id": ""}
    assert not crew.queued


# ── one key, one continue ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_one_key_continues_the_chat_once(crew) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    first = await _post(crew, chat, 202, headers=KEY)
    await async_wait_until(lambda: not slot.running)
    assert await _post(crew, chat, 202, headers=KEY) == first
    assert len(crew.queued["c1"]) == 1


@pytest.mark.asyncio
async def test_a_refusal_leaves_the_key_free(crew) -> None:
    slot, chat = crew.chat()
    refused = await _post(crew, chat, 409, headers=KEY)
    assert refused["error"]["code"] == "slot_empty"
    _ended(crew, slot)
    await _post(crew, chat, 202, headers=KEY)


@pytest.mark.asyncio
async def test_a_gateway_that_stops_in_the_call_never_continues_twice(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)
    started = chat_handlers._start_next_queued_turn

    async def _dies(*args: Any) -> bool:
        await started(*args)
        raise RuntimeError("the gateway stops here")

    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", _dies)
    resp = await crew.http.post(CONTINUE_PATH.replace("{chat_id}", chat), headers=KEY)
    assert resp.status == 500
    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", started)
    # A new store reads the key from disk, as the next start does.
    await async_wait_until(lambda: not slot.running)
    async with TestClient(TestServer(_routes(crew))) as again:
        crew.http = again
        gone = await _post(crew, chat, 404, headers=KEY)
    assert gone["error"]["code"] == "idempotency_result_gone"
    assert len(crew.queued["c1"]) == 1


@pytest.mark.asyncio
async def test_a_key_that_cannot_be_kept_continues_nothing(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    _ended(crew, slot)

    def _full(*_args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(idem.IdempotencyStore, "save", _full)
    refused = await _post(crew, chat, 503, headers=KEY)
    assert refused["error"]["code"] == "instance_unavailable"
    assert not crew.queued


# ── the contract ─────────────────────────────────────────────────────────────


def test_the_contract_names_what_the_route_answers() -> None:
    public = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
    schemas = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))["components"][
        "schemas"
    ]
    operation = public["paths"][CONTINUE_PATH]["post"]
    assert operation["security"] == [{"firstPartySession": []}]
    assert "requestBody" not in operation
    said = " ".join(operation["responses"]["409"]["description"].split())
    for _make, _theirs, ours in STATES.values():
        assert not ours or ours in said
    assert "slot_subagents_running" in said
    Draft202012Validator(schemas["ChatContinue"]).validate(
        {"object": "chat.continue", "chat": "chat_" + "0" * 32, "status": "accepted"}
    )


def test_it_is_the_owners_alone() -> None:
    route = ("POST", CONTINUE_PATH)
    assert route_access.ROUTES[route].action == cont.OPERATION
    assert route not in crew_api_auth.APP_SERVED_ROUTES
