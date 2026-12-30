"""``/api/chat-schedules/slot/{slot_key}``: the nudge popover lists a chat's schedules and
runs, pauses, resumes and removes one.

The schedule store, the cron engine and the signatures are real (as in
``test_schedule_wakes.py``); the chat is a recorder (``inbox_worker._receive``).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from member_memory_helpers import make_request

from kiro_crew.channel_host import inbox_worker
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.handlers import autonudge as autonudge_handlers
from kiro_crew.dashboard.handlers import chat_schedules as handler
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation
from kiro_crew.testing.wait import async_wait_until

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
OTHER = Conversation("tab-2", "dashboard_tab-2", "2026-12-26T00:00:00")
ENTRY = {"path": "wakes.db", "account": "crew"}
BASE = "/api/chat-schedules/slot/tab-1"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    log = SimpleNamespace(
        log_tool_invocation=lambda **kw: seen.append(kw), log_api_access=lambda **kw: None
    )
    monkeypatch.setattr(handler, "sel", lambda: log)
    monkeypatch.setattr(autonudge_handlers, "sel", lambda: log)
    return seen


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    async def receive(*args: Any, **kwargs: Any) -> None:
        seen.append((args, kwargs))

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    return seen


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    gate = {"owner": True}
    monkeypatch.setattr(
        autonudge_handlers, "is_owner_dashboard_request", lambda _request: gate["owner"]
    )
    monkeypatch.setattr(autonudge_handlers, "stale_owner_session_response", lambda _r: None)
    return gate


async def _wakes(monkeypatch: pytest.MonkeyPatch) -> ChatWakes:
    bell = SimpleNamespace(push=lambda note: None)
    orch = SimpleNamespace(
        dashboard_state=SimpleNamespace(get_slot=lambda _key: None, notification_bus=bell)
    )
    wakes = build(orch, ENTRY)
    await wakes.start()
    by_slot = {"tab-1": CHAT, "tab-2": OTHER}
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: by_slot.get(slot.key))
    return wakes


def _state(wakes: ChatWakes | None) -> Any:
    slots = {key: SimpleNamespace(key=key) for key in ("tab-1", "tab-2")}
    return SimpleNamespace(_slots=slots, get_slot=slots.get, _wakes=wakes, owner_id="owner")


async def _call(
    state: Any, method: str, path: str, handler_fn: Any, *, job: str = "", body: Any = None
) -> tuple[int, Any]:
    match = {"slot_key": path.split("/")[4]}
    if job:
        match["job_id"] = job
    request = make_request(state, path, method=method, body=body, owner=True, match_info=match)
    answer = await handler_fn(request)
    return answer.status, json.loads(answer.body)


async def _list(state: Any) -> list[dict[str, Any]]:
    status, body = await _call(state, "GET", BASE, handler.api_chat_schedules_get)
    assert status == 200 and body["enabled"] is True
    return body["schedules"]


@pytest.mark.asyncio
async def test_the_chat_lists_only_its_own_schedules_with_their_kind(
    home: Path, audits: Any, owner: Any, taken: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes(monkeypatch)
    try:
        once = await wakes.schedule(CHAT, "check the deploy", {"at_ts": 4e9}, follows=True)
        daily = await wakes.schedule(
            CHAT, "summarize", {"cron_expr": "0 9 * * *", "timezone": "UTC"}, follows=True
        )
        await wakes.schedule(OTHER, "not this chat", {"at_ts": 4e9}, follows=True)
        rows = await _list(_state(wakes))
        assert {row["id"]: row["kind"] for row in rows} == {
            once["id"]: "once",
            daily["id"]: "repeat",
        }
        (row,) = [row for row in rows if row["id"] == once["id"]]
        assert row["text"] == "check the deploy" and row["at_ts"] == 4e9
        assert row["active"] is True and row["failed"] is False and row["running"] is False
        assert row["pending"] is False
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_no_inbox_reads_as_off_and_refuses_writes(
    home: Path, audits: Any, owner: Any
) -> None:
    state = _state(None)
    status, body = await _call(state, "GET", BASE, handler.api_chat_schedules_get)
    assert (status, body) == (200, {"enabled": False, "schedules": []})
    status, body = await _call(
        state, "DELETE", f"{BASE}/x", handler.api_chat_schedule_delete, job="x"
    )
    assert status == 503 and body["code"] == "chat_schedules_off"


@pytest.mark.asyncio
async def test_pause_resume_run_and_remove_act_on_the_chosen_schedule_only(
    home: Path, audits: Any, owner: Any, taken: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes(monkeypatch)
    state = _state(wakes)
    try:
        one = await wakes.schedule(CHAT, "first", {"at_ts": time.time() + 600}, follows=True)
        two = await wakes.schedule(CHAT, "second", {"at_ts": time.time() + 900}, follows=True)
        status, body = await _call(
            state,
            "PATCH",
            f"{BASE}/{one['id']}",
            handler.api_chat_schedule_update,
            job=one["id"],
            body={"active": False},
        )
        assert status == 200 and body["schedule"]["active"] is False
        assert body["schedule"]["paused_by_user"] is True
        by_id = {row["id"]: row for row in await _list(state)}
        assert by_id[two["id"]]["active"] is True

        status, body = await _call(
            state,
            "POST",
            f"{BASE}/{one['id']}/run",
            handler.api_chat_schedule_run,
            job=one["id"],
            body={},
        )
        assert status == 409 and body["code"] == "chat_schedule_paused"

        status, body = await _call(
            state,
            "PATCH",
            f"{BASE}/{one['id']}",
            handler.api_chat_schedule_update,
            job=one["id"],
            body={"active": True},
        )
        assert status == 200 and body["schedule"]["active"] is True

        status, body = await _call(
            state,
            "POST",
            f"{BASE}/{two['id']}/run",
            handler.api_chat_schedule_run,
            job=two["id"],
            body={},
        )
        assert (status, body) == (200, {"ok": True})
        await async_wait_until(lambda: len(taken) == 1)
        assert any(
            call.get("tool_name") == "chat_schedule_run"
            and call.get("outcome") == "invoked"
            and call.get("critical") is True
            for call in audits
        )

        status, body = await _call(
            state, "DELETE", f"{BASE}/{one['id']}", handler.api_chat_schedule_delete, job=one["id"]
        )
        assert (status, body) == (200, {"ok": True})
        assert one["id"] not in {row["id"] for row in await _list(state)}
        status, body = await _call(
            state, "DELETE", f"{BASE}/{one['id']}", handler.api_chat_schedule_delete, job=one["id"]
        )
        assert status == 404 and body["code"] == "chat_schedule_not_found"
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_another_chats_schedule_is_not_found_through_this_chat(
    home: Path, audits: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes(monkeypatch)
    state = _state(wakes)
    try:
        theirs = await wakes.schedule(OTHER, "theirs", {"at_ts": 4e9}, follows=True)
        job = theirs["id"]
        for method, path, fn, body in (
            ("PATCH", f"{BASE}/{job}", handler.api_chat_schedule_update, {"active": False}),
            ("POST", f"{BASE}/{job}/run", handler.api_chat_schedule_run, {}),
            ("DELETE", f"{BASE}/{job}", handler.api_chat_schedule_delete, None),
        ):
            status, answer = await _call(state, method, path, fn, job=job, body=body)
            assert status == 404 and answer["code"] == "chat_schedule_not_found"
        stored = wakes.cron.get_job(job) if wakes.cron is not None else None
        assert stored is not None and stored.enabled
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_bad_pause_body_changes_nothing(
    home: Path, audits: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes(monkeypatch)
    state = _state(wakes)
    try:
        made = await wakes.schedule(CHAT, "x", {"at_ts": 4e9}, follows=True)
        for body in ({"active": "no"}, {"active": False, "text": "y"}, ["active"]):
            status, _answer = await _call(
                state,
                "PATCH",
                f"{BASE}/{made['id']}",
                handler.api_chat_schedule_update,
                job=made["id"],
                body=body,
            )
            assert status == 400
        assert [row["active"] for row in await _list(state)] == [True]
    finally:
        await wakes.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "suffix", "fn", "body"),
    [
        ("GET", "", handler.api_chat_schedules_get, None),
        ("PATCH", "/j", handler.api_chat_schedule_update, {"active": False}),
        ("POST", "/j/run", handler.api_chat_schedule_run, {}),
        ("DELETE", "/j", handler.api_chat_schedule_delete, None),
    ],
)
async def test_every_route_needs_the_owner(
    home: Path, audits: Any, owner: Any, method: str, suffix: str, fn: Any, body: Any
) -> None:
    owner["owner"] = False
    state = _state(None)
    status, answer = await _call(
        state, method, BASE + suffix, fn, job="j" if suffix else "", body=body
    )
    assert status == 403 and answer["code"] == "dashboard_owner_required"


@pytest.mark.asyncio
async def test_a_busy_store_refuses_a_removal_and_says_so(
    home: Path, audits: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.cron_service.store import CronStoreBusy

    wakes = await _wakes(monkeypatch)
    state = _state(wakes)
    try:
        made = await wakes.schedule(CHAT, "x", {"at_ts": 4e9}, follows=True)
        assert wakes.cron is not None

        async def busy(*_args: Any, **_kw: Any) -> bool:
            raise CronStoreBusy("held")

        monkeypatch.setattr(wakes.cron, "remove_job_async", busy)
        status, body = await _call(
            state,
            "DELETE",
            f"{BASE}/{made['id']}",
            handler.api_chat_schedule_delete,
            job=made["id"],
        )
        assert status == 503 and body["code"] == "store_busy"
        assert any(
            call.get("tool_name") == "chat_schedule_delete"
            and call.get("outcome") == "denied"
            and call["metadata"]["error"] == "store_busy"
            for call in audits
        )
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_removal_names_the_person_in_the_job_store(
    home: Path, audits: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wakes = await _wakes(monkeypatch)
    state = _state(wakes)
    try:
        made = await wakes.schedule(CHAT, "x", {"at_ts": 4e9}, follows=True)
        assert wakes.cron is not None
        seen: list[tuple[str, str]] = []
        remove = wakes.cron.remove_job_async

        async def recorded(job_id: str, *, actor: str, source: str, **kw: Any) -> bool:
            seen.append((actor, source))
            return await remove(job_id, actor=actor, source=source, **kw)

        monkeypatch.setattr(wakes.cron, "remove_job_async", recorded)
        status, _body = await _call(
            state,
            "DELETE",
            f"{BASE}/{made['id']}",
            handler.api_chat_schedule_delete,
            job=made["id"],
        )
        assert status == 200 and seen == [("owner", "dashboard")]
    finally:
        await wakes.stop()
