"""A chat's background-task routes (``dashboard/handlers/background_tasks.py``)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import source_corpus
from aiohttp.test_utils import make_mocked_request
from spawn_test_helpers import unblocked_signals

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard.handlers import background_tasks as routes
from kiro_crew.platform_compat_proctable import ProcStat
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import default_timeout, wait_until

_NO_STAT = ProcStat()
_ENDED = ProcStat(state="X")


@pytest.fixture
def _fresh_store():
    """The store this test starts with: the suite-wide reset gave every test a cold one."""
    return bt.STORE


class _State:
    def __init__(self, slot: Any) -> None:
        self._slots = {slot.key: slot}
        self.frames: list[tuple[str, dict]] = []
        self.sessions = SimpleNamespace(get_provider=lambda _key: self.provider)
        self.provider: Any = None
        self._background_tasks: set = set()

    def broadcast_ws(self, kind: str, payload: dict) -> None:
        self.frames.append((kind, payload))


def _slot(key: str = "chat-1") -> Any:
    return SimpleNamespace(key=key, agent="kirocrew", linked_session_key="")


def _request(state: Any, path: str, match: dict[str, str], query: str = "") -> Any:
    app: dict[str, Any] = {"state": state}
    req = make_mocked_request("GET", path + query, app=app, match_info=match)
    return req


def _json(resp: Any) -> dict:
    return json.loads(resp.body)


@pytest.fixture
def wired(monkeypatch):
    slot = _slot()
    state = _State(slot)

    async def allowed(_request: Any, _op: str) -> tuple[Any, Any]:
        return slot, None

    monkeypatch.setattr(routes, "_slot_or_denied", allowed)
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "chat_gets_jobs", lambda _k, _a: True)
    monkeypatch.setattr(bt, "provider_engine_has_jobs", lambda _p: True)
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    state.provider = object()
    return state, slot


def test_list_with_the_preview_on_shows_the_record_and_actions(wired, monkeypatch, _fresh_store):
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    body = _json(
        asyncio.run(routes.api_background_tasks(_request(state, "/x", {"slot": slot.key})))
    )
    assert body["enabled"] is True and body["backend"] == "kas"
    assert body["actions"] == {"cancel": True, "move": True, "output": True}
    assert [t["id"] for t in body["tasks"]] == ["j"] and body["wake_paused_until"] is None


@pytest.mark.parametrize("route", ["list", "cancel", "cancel_all"])
def test_a_slot_replaced_while_its_binding_is_read_answers_not_found(
    wired, monkeypatch, _fresh_store, route
):
    """The jobs check awaits a binding read: a chat reopened under the key meanwhile is
    another session, and nothing of it is read for the request admitted on the first."""
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)

    def _reopened_meanwhile(_key: str, _agent: str) -> bool:
        state._slots[slot.key] = _slot(slot.key)
        return True

    monkeypatch.setattr(bt, "chat_gets_jobs", _reopened_meanwhile)
    match = {"slot": slot.key, "task_id": "j"}
    handler = {
        "list": routes.api_background_tasks,
        "cancel": routes.api_background_task_cancel,
        "cancel_all": routes.api_background_task_cancel_all,
    }[route]
    resp = asyncio.run(handler(_request(state, "/x", match)))
    assert resp.status == 404


def test_list_says_why_a_chat_that_is_not_plain_gets_no_jobs(wired, monkeypatch):
    state, slot = wired
    monkeypatch.setattr(bt, "chat_gets_jobs", lambda _k, _a: False)
    body = _json(
        asyncio.run(routes.api_background_tasks(_request(state, "/x", {"slot": slot.key})))
    )
    assert body["enabled"] is False and body["unavailable_reason"]
    # Workers, conductors and a Bot's own thread get jobs, so the reason never says
    # they are left out.
    assert "workers" not in body["unavailable_reason"]


def test_the_reason_beside_a_restored_job_claims_nothing_about_the_list(
    wired, monkeypatch, _fresh_store
):
    """A chat that gets no jobs (a Bot thread after a restart) still lists the job a
    gateway stop interrupted, so its reason says why no new job starts, nothing else."""
    state, slot = wired
    monkeypatch.setattr(bt, "chat_gets_jobs", lambda _k, _a: False)
    state.provider = None
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("", ""))
    _fresh_store.restore_interrupted(
        {"dashboard:chat-1": [{"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}]}
    )
    body = _json(
        asyncio.run(routes.api_background_tasks(_request(state, "/x", {"slot": slot.key})))
    )
    assert [(t["id"], t["status"]) for t in body["tasks"]] == [("j", bt.STATUS_OUTCOME_UNKNOWN)]
    reason = body["unavailable_reason"].lower()
    assert reason and "list" not in reason and "shows" not in reason
    # Nor a promise of when jobs turn on: that depends on how the session starts.
    assert "next message" not in reason and "when" not in reason


def test_output_lines_are_redacted_and_the_poll_is_rate_capped(wired, monkeypatch, _fresh_store):
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    secret = github_classic()

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        assert method == bt.METHOD_JOB_OUTPUT and params == {
            "jobId": "j",
            "lines": 5 + routes._OUTPUT_CONTEXT_LINES,
        }
        return {"status": "running", "lines": [f"key={secret}", "ok"], "gap": {"at": 0}}

    monkeypatch.setattr(bt, "provider_job_call", call)
    req = lambda: _request(  # noqa: E731
        state, "/x", {"slot": slot.key, "task_id": "j"}, "?lines=5"
    )
    # The three reads fall in one second on routes' own clock, however slow the worker.
    monkeypatch.setattr(routes, "time", SimpleNamespace(monotonic=lambda: 100.0))
    first = asyncio.run(routes.api_background_task_output(req()))
    body = _json(first)
    assert secret not in json.dumps(body) and body["lines"][1] == "ok"
    assert body["gap"] == {"at": 0}
    asyncio.run(routes.api_background_task_output(req()))
    third = asyncio.run(routes.api_background_task_output(req()))
    assert third.status == 429


def test_output_fails_closed_when_redaction_fails(wired, monkeypatch, _fresh_store):
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)

    async def call(*_a: Any) -> dict:
        return {"status": "running", "lines": ["x"]}

    def broken(_lines: Any) -> list[str]:
        raise RuntimeError("redactor down")

    monkeypatch.setattr(bt, "provider_job_call", call)
    monkeypatch.setattr(routes, "redact_lines", broken)
    resp = asyncio.run(
        routes.api_background_task_output(_request(state, "/x", {"slot": slot.key, "task_id": "j"}))
    )
    assert resp.status == 502 and "x" not in _json(resp).get("lines", [])


def test_cancel_is_refused_for_a_backend_without_it(wired, monkeypatch, _fresh_store):
    state, slot = wired
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_CLAUDE))
    _fresh_store.upsert("sid-1", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_LAUNCHED)
    resp = asyncio.run(
        routes.api_background_task_cancel(_request(state, "/x", {"slot": slot.key, "task_id": "t"}))
    )
    assert resp.status == 409


def test_cancel_asks_the_engine_to_stop_the_job_and_reports_its_answer(
    wired, monkeypatch, _fresh_store
):
    """The route sends KAS's ``_kiro/job/cancel`` for the job: KAS stops the job's whole
    process group (asked, then forced), and the ``cancelled`` end arrives as a frame."""
    state, slot = wired
    _fresh_store.upsert(
        "sid-1",
        bt.BACKEND_KAS,
        "j",
        status=bt.STATUS_RUNNING,
        started_at="2026-01-01T00:00:00+00:00",
    )
    sent: list[tuple[str, dict]] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        sent.append((method, params))
        return {"jobs": [{"jobId": "j", "wasRunning": True, "confirmed": True}]}

    monkeypatch.setattr(bt, "provider_job_call", call)
    resp = asyncio.run(
        routes.api_background_task_cancel(_request(state, "/x", {"slot": slot.key, "task_id": "j"}))
    )
    assert resp.status == 202
    assert sent == [(bt.METHOD_JOB_CANCEL, {"jobId": "j"})]
    assert _json(resp)["results"] == [{"job_id": "j", "was_running": True, "confirmed": True}]


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc (Linux only)")
def test_a_stop_that_leaves_a_setsid_child_running_is_not_confirmed(
    wired, monkeypatch, _fresh_store
):
    """KAS stops a job's process group and answers ``confirmed: true``; a process the
    command detached with ``setsid`` outlives it, so the answer is not confirmed and
    names that process."""
    state, slot = wired
    sid = f"sid-{uuid.uuid4().hex}"
    monkeypatch.setattr(bt, "provider_session", lambda _p: (sid, bt.BACKEND_KAS))
    started = datetime.now(timezone.utc).isoformat()
    _fresh_store.upsert(sid, bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING, started_at=started)
    with unblocked_signals():
        command = subprocess.Popen(
            [
                "/bin/sh",
                "-c",
                "setsid sleep 300 </dev/null >/dev/null 2>&1 & echo $!; exec sleep 300",
            ],
            env={**os.environ, "KIRO_SESSION_ID": sid},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            start_new_session=True,
        )
    detached = 0
    try:
        assert command.stdout is not None
        detached = int(command.stdout.readline())
        # Stopped as KAS stops it: once the child left the group, signal the group.
        wait_until(
            lambda: (platform_compat.read_proc_stat(detached) or _NO_STAT).session == detached
        )
        os.killpg(command.pid, signal.SIGTERM)
        command.wait(timeout=default_timeout())

        async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
            return {"jobs": [{"jobId": "j", "wasRunning": True, "confirmed": True}]}

        monkeypatch.setattr(bt, "provider_job_call", call)
        resp = asyncio.run(
            routes.api_background_task_cancel(
                _request(state, "/x", {"slot": slot.key, "task_id": "j"})
            )
        )
        (row,) = _json(resp)["results"]
        assert row["confirmed"] is False
        assert detached in {p["pid"] for p in row["left_running"]}
    finally:
        if command.poll() is None:
            os.killpg(command.pid, signal.SIGKILL)
            command.wait(timeout=default_timeout())
        if command.stdout is not None:
            command.stdout.close()
        if detached:
            try:
                os.killpg(detached, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            wait_until(lambda: (platform_compat.read_proc_stat(detached) or _ENDED).state in "ZXx")


def test_cancel_all_sends_one_all_true_cancel_and_reports_each_job(
    wired, monkeypatch, _fresh_store
):
    """Stop all is one ``_kiro/job/cancel`` with ``all: true``: KAS stops every job
    running when it arrives, also one the dashboard has not listed yet."""
    state, slot = wired
    for job in ("j1", "j2"):
        _fresh_store.upsert(
            "sid-1",
            bt.BACKEND_KAS,
            job,
            status=bt.STATUS_RUNNING,
            started_at="2026-01-01T00:00:00+00:00",
        )
    sent: list[tuple[str, dict]] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        sent.append((method, params))
        return {
            "jobs": [
                {"jobId": "j1", "wasRunning": True, "confirmed": True},
                {"jobId": "j2", "wasRunning": True, "confirmed": False},
            ]
        }

    monkeypatch.setattr(bt, "provider_job_call", call)
    resp = asyncio.run(
        routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
    )
    assert resp.status == 202
    assert sent == [(bt.METHOD_JOB_CANCEL, {"all": True})]
    assert _json(resp)["results"] == [
        {"job_id": "j1", "was_running": True, "confirmed": True},
        {"job_id": "j2", "was_running": True, "confirmed": False},
    ]


def _stop_route(route: str) -> Any:
    one = route == "cancel"
    return routes.api_background_task_cancel if one else routes.api_background_task_cancel_all


@pytest.mark.parametrize("route", ["cancel", "cancel_all"])
@pytest.mark.parametrize(
    ("caller", "told"),
    [
        ({"is_dashboard_user": True}, True),
        # An agent's call carries the internal secret, an app's its token.
        ({"is_dashboard_user": True, "internal_auth": True}, False),
        ({"is_dashboard_user": True, "app": "mail"}, False),
        ({}, False),
    ],
    ids=["person", "agent", "app", "unknown"],
)
def test_the_model_hears_of_a_persons_stop_before_the_job_stops(
    wired, monkeypatch, _fresh_store, route, caller, told
):
    state, slot = wired
    _fresh_store.upsert(
        "sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING, description="dev server"
    )
    # Kiro Crew is stopping this one already: its note named Kiro Crew.
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "own", status=bt.STATUS_RUNNING)
    _fresh_store.get("sid-1", "own").stop_reason = bt.STOP_TIME_LIMIT
    sent: list[tuple[str, dict]] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        sent.append((method, params))
        return {"queued": True} if method == bt.METHOD_STEER else {"jobs": []}

    monkeypatch.setattr(bt, "provider_job_call", call)
    request = _request(state, "/x", {"slot": slot.key, "task_id": "j"})
    for key, value in caller.items():
        request[key] = value
    assert asyncio.run(_stop_route(route)(request)).status == 202

    assert [method for method, _ in sent] == [bt.METHOD_STEER] * told + [bt.METHOD_JOB_CANCEL]
    if told:
        note = sent[0][1]["message"]
        assert note.startswith("[notification/warning] A person stopped")
        assert '"dev server" (j)' in note and "(own)" not in note
        assert "Do not start it again" in note


@pytest.mark.parametrize("route", ["cancel", "cancel_all"])
def test_a_persons_stop_that_did_not_happen_is_taken_back(wired, monkeypatch, _fresh_store, route):
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    notes: list[str] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        if method == bt.METHOD_STEER:
            notes.append(params["message"])
            return {"queued": True}
        raise bt.JobCallError("no")

    monkeypatch.setattr(bt, "provider_job_call", call)
    request = _request(state, "/x", {"slot": slot.key, "task_id": "j"})
    request["is_dashboard_user"] = True
    assert asyncio.run(_stop_route(route)(request)).status == 502
    assert len(notes) == 2 and "it still runs" in notes[1]


@pytest.mark.parametrize("route", ["cancel", "cancel_all"])
@pytest.mark.parametrize(("confirmed", "ends"), [(False, False), (False, True), (True, False)])
def test_a_persons_stop_the_engine_did_not_confirm_is_said_so(
    wired, monkeypatch, _fresh_store, route, confirmed, ends
):
    """The engine took the stop, so the job is neither stopped nor left alone yet."""
    state, slot = wired
    for job in ("j", "done"):
        _fresh_store.upsert("sid-1", bt.BACKEND_KAS, job, status=bt.STATUS_RUNNING)
    notes: list[str] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        if method == bt.METHOD_STEER:
            notes.append(params["message"])
            return {"queued": True}
        if ends:
            _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_CANCELLED)
        jobs = [{"jobId": "j", "wasRunning": True, "confirmed": confirmed}]
        if route == "cancel_all":
            jobs.append({"jobId": "done", "wasRunning": True, "confirmed": True})
        return {"jobs": jobs}

    monkeypatch.setattr(bt, "provider_job_call", call)
    request = _request(state, "/x", {"slot": slot.key, "task_id": "j"})
    request["is_dashboard_user"] = True
    assert asyncio.run(_stop_route(route)(request)).status == 202
    if confirmed or ends:
        assert len(notes) == 1
    else:
        assert len(notes) == 2 and "(j)" in notes[1] and "(done)" not in notes[1]
        assert "accepted the stop" in notes[1] and "it may still run" in notes[1]
        assert "could not stop" not in notes[1]


def test_an_unconfirmed_stop_of_a_job_that_started_meanwhile_is_told(
    wired, monkeypatch, _fresh_store
):
    state, slot = wired
    notes: list[str] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        if method == bt.METHOD_STEER:
            notes.append(params["message"])
            return {"queued": True}
        _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "late", status=bt.STATUS_RUNNING)
        return {"jobs": [{"jobId": "late", "wasRunning": True, "confirmed": False}]}

    monkeypatch.setattr(bt, "provider_job_call", call)
    request = _request(state, "/x", {"slot": slot.key})
    request["is_dashboard_user"] = True
    asyncio.run(routes.api_background_task_cancel_all(request))
    assert len(notes) == 1 and "(late)" in notes[0] and "accepted the stop" in notes[0]


def test_a_failed_stop_all_sends_one_note_for_every_job_that_still_runs(
    wired, monkeypatch, _fresh_store
):
    """The person's reply waits for the note, and an engine that does not answer lets each
    note wait its whole limit: one a job would add up."""
    state, slot = wired
    for job in ("a", "b", "c"):
        _fresh_store.upsert("sid-1", bt.BACKEND_KAS, job, status=bt.STATUS_RUNNING)
    notes: list[str] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        if method == bt.METHOD_STEER:
            notes.append(params["message"])
            return {"queued": True}
        _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "c", status=bt.STATUS_COMPLETED)
        raise bt.JobCallError("no answer", timed_out=True)

    monkeypatch.setattr(bt, "provider_job_call", call)
    request = _request(state, "/x", {"slot": slot.key})
    request["is_dashboard_user"] = True
    asyncio.run(routes.api_background_task_cancel_all(request))

    assert len(notes) == 2
    assert "(a)" in notes[1] and "(b)" in notes[1] and "(c)" not in notes[1]
    assert "they still run" in notes[1]


@pytest.mark.parametrize("count", [1, 4, 40])
def test_a_note_about_many_jobs_names_every_one(count: int):
    """The descriptions share the note's length. A cut of the joined list lost the last jobs."""
    from kiro_crew.dashboard import background_stop_notices as notices

    jobs = [
        bt.BackgroundTask(id=f"job-{n}", backend="kas", description="d" * 200) for n in range(count)
    ]
    named = notices._named(jobs)

    assert all(f"({job.id})" in named for job in jobs)
    assert named.count("d" * 20) >= count and len(named) < 700 + 40 * count


def test_cancel_all_refuses_where_one_cancel_would(wired, monkeypatch, _fresh_store):
    """The preview off, a backend without cancel, no session and an engine error each
    answer as the one-task cancel does, and none of them reaches the engine."""
    state, slot = wired
    sent: list[Any] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> dict:
        sent.append(params)
        raise bt.JobCallError("no")

    monkeypatch.setattr(bt, "provider_job_call", call)

    def status() -> tuple[int, str]:
        resp = asyncio.run(
            routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
        )
        return resp.status, _json(resp).get("code", "")

    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_CLAUDE))
    assert status() == (409, "action_unsupported")
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("", bt.BACKEND_KAS))
    assert status() == (503, "no_session")
    assert sent == []
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    assert status() == (502, "engine_refused")


def test_a_stop_the_engine_never_answered_says_so(wired, monkeypatch, _fresh_store):
    """An engine that does not answer in time is not an empty result: both stop routes
    name it, so the dashboard can show that the stop was never confirmed."""
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)

    async def call(_p: Any, _m: str, _params: dict, _t: float) -> dict:
        raise bt.JobCallError("slow", timed_out=True)

    monkeypatch.setattr(bt, "provider_job_call", call)
    one = asyncio.run(
        routes.api_background_task_cancel(_request(state, "/x", {"slot": slot.key, "task_id": "j"}))
    )
    every = asyncio.run(
        routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
    )
    assert (one.status, _json(one)) == (202, {"task_id": "j", "results": [], "timed_out": True})
    assert (every.status, _json(every)) == (202, {"results": [], "timed_out": True})


def test_move_sends_the_tool_call_and_answers_each_outcome(wired, monkeypatch, _fresh_store):
    """``_kiro/job/moveToBackground`` with the call's id; KAS's outcome and, when it
    moved, the job's id come back. Every refusal names why."""
    from kiro_crew.dashboard import chat_handlers

    state, slot = wired
    bodies: list[Any] = []

    async def body(_request: Any, max_bytes: Any = None) -> tuple[Any, Any]:
        return bodies.pop(0), None

    monkeypatch.setattr(chat_handlers, "read_bounded_json", body)
    answers: list[Any] = []
    sent: list[tuple[str, dict]] = []

    async def call(_p: Any, method: str, params: dict, _t: float) -> Any:
        sent.append((method, params))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(bt, "provider_job_call", call)

    def move(payload: Any, answer: Any = None) -> tuple[int, dict]:
        bodies.append(payload)
        if answer is not None:
            answers.append(answer)
        resp = asyncio.run(
            routes.api_background_task_move(_request(state, "/x", {"slot": slot.key}))
        )
        return resp.status, _json(resp)

    assert move({"tool_call_id": "c1"}, {"outcome": "moved", "jobId": "j1"}) == (
        200,
        {"outcome": "moved", "task_id": "j1"},
    )
    assert sent == [(bt.METHOD_JOB_MOVE, {"toolCallId": "c1"})]
    assert move({"tool_call_id": "c1"}, {"outcome": "ended", "jobId": "j1"})[1]["task_id"] is None
    assert move({"tool_call_id": "c1"}, {"outcome": "exploded"})[1]["code"] == (
        "engine_answer_unknown"
    )
    assert move({"tool_call_id": "c1"}, bt.JobCallError("no"))[1]["code"] == "engine_refused"
    assert move({"tool_call_id": "c1"}, {})[1]["code"] == "engine_answer_unknown"
    assert move({"tool_call_id": "bad\nid"})[1]["code"] == "bad_tool_call_id"
    assert move(None)[1]["code"] == "bad_tool_call_id"
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("", bt.BACKEND_KAS))
    assert move({"tool_call_id": "c1"})[1]["code"] == "no_session"


def test_every_route_checks_the_owner_the_slot_and_the_app_first(monkeypatch):
    from aiohttp import web

    from kiro_crew.dashboard import chat_handlers

    slot = _slot()
    state = _State(slot)
    refused = web.json_response({"error": "no"}, status=403)
    owner: list[Any] = [refused]

    async def require_owner(_request: Any, _op: str) -> Any:
        return owner[0]

    monkeypatch.setattr(chat_handlers, "require_owner_for_dashboard_caller", require_owner)
    app: list[Any] = [None]
    monkeypatch.setattr(chat_handlers, "deny_app_slot_session_access", lambda *_a: app[0])

    def outcome(name: str) -> tuple[Any, Any]:
        return asyncio.run(routes._slot_or_denied(_request(state, "/x", {"slot": name}), "op"))

    assert outcome(slot.key) == (None, refused)
    owner[0] = None
    found, denied = outcome("no-such-chat")
    assert found is None and denied.status == 404
    app[0] = refused
    assert outcome(slot.key) == (None, refused)
    app[0] = None
    assert outcome(slot.key) == (slot, None)


def test_output_redaction_sees_a_key_that_spans_lines():
    from kiro_crew.testing.synthetic_credentials import synth

    body = synth(64, seed=5)
    lines = ["-----BEGIN " + "PRIVATE KEY-----", body, "-----END " + "PRIVATE KEY-----", "done"]
    shown = routes.redact_lines(lines)
    assert body not in " ".join(shown) and shown[-1] == "done"


def test_output_withholds_a_key_the_read_cut():
    from kiro_crew.testing.synthetic_credentials import synth

    body, more = synth(64, seed=5), synth(64, seed=6)
    key = [
        "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        body,
        more,
        "-----END " + "OPENSSH PRIVATE KEY-----",
    ]
    for cut in (key[1:] + ["done"], ["start"] + key[:3]):
        shown = " ".join(routes.redact_lines(cut))
        assert body not in shown and more not in shown


def test_output_withholds_a_read_that_starts_inside_a_key_and_sees_no_marker():
    """A long armoured export still streaming: the read holds only key-body lines,
    with neither marker, so the redactor has nothing to find. They are withheld."""
    from kiro_crew.testing.synthetic_credentials import synth

    inside = [synth(64, seed=n) for n in range(300)]
    assert routes.redact_lines(inside) == []
    # The read can start at an armour header or the blank separator, and a block's
    # last body line is short.
    for head in (["Comment: x", ""], [""], ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES,0A", ""]):
        assert routes.redact_lines(head + inside[:3] + ["QUJDRA=="]) == []
    assert routes.redact_lines(inside[:5] + ["=AbCd", "step 2 of 3"]) == ["step 2 of 3"]
    # Output that starts with ordinary text keeps every line.
    plain = ["Compiling 12 modules", "ok", "done"]
    assert routes.redact_lines(plain) == plain
    # The job's whole output from its first line: a leading id is not a cut key.
    ids = ["0123456789abcdef0123456789abcdef01234567", "done"]
    assert routes.redact_lines(ids, from_start=True) == ids


def test_only_an_answer_under_every_bound_is_a_whole_output():
    assert routes._is_whole_output(["a", "b"], 300) is True
    assert routes._is_whole_output(["a"] * 300, 300) is False  # as many as asked
    assert routes._is_whole_output(["a"] * 1000, 1200) is False  # KAS's line cap
    assert routes._is_whole_output(["x" * 70_000], 300) is False  # near the tail cap
    assert routes._is_whole_output("lines", 300) is False


def test_output_reads_lines_above_the_window_and_redacts_before_the_cut(
    wired, monkeypatch, _fresh_store
):
    from kiro_crew.testing.synthetic_credentials import synth

    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    body = synth(64, seed=7)
    output = [
        "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        body,
        "-----END " + "OPENSSH PRIVATE KEY-----",
    ]
    asked: list[dict] = []

    async def call(_provider, _method, params, _timeout):
        asked.append(params)
        return {"lines": output, "status": "running"}

    monkeypatch.setattr(bt, "provider_job_call", call)
    req = _request(state, "/x", {"slot": slot.key, "task_id": "j"}, "?lines=2")
    shown = _json(asyncio.run(routes.api_background_task_output(req)))["lines"]
    assert asked[0]["lines"] > 2
    assert len(shown) == 2 and body not in " ".join(shown)


def test_list_follows_the_sessions_own_start_not_the_preview_now(wired, monkeypatch):
    state, slot = wired
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: False)
    body = _json(
        asyncio.run(routes.api_background_tasks(_request(state, "/x", {"slot": slot.key})))
    )
    assert body["enabled"] is False and body["unavailable_reason"]
    assert body["actions"] == bt.NO_ACTIONS.to_wire()


@pytest.mark.parametrize("raw", ["%C2%B2", "1" * 4301, "0", "1001", "-1"])
def test_output_lines_must_be_a_small_ascii_number(wired, monkeypatch, _fresh_store, raw):
    state, slot = wired
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "j", status=bt.STATUS_RUNNING)
    req = _request(state, "/x", {"slot": slot.key, "task_id": "j"}, f"?lines={raw}")
    resp = asyncio.run(routes.api_background_task_output(req))
    assert resp.status == 400 and _json(resp)["code"] == "bad_lines"


def test_output_is_redacted_by_the_hosts_credential_policy(monkeypatch):
    from kiro_crew.platform import context

    seen: list[str] = []

    def policy(text: str) -> str:
        seen.append(text)
        return text.replace("company-cookie-1", "[REDACTED: cookie]")

    monkeypatch.setattr(context, "redact_via_context", policy)
    assert routes.redact_lines(["a company-cookie-1 b"]) == ["a [REDACTED: cookie] b"]
    assert seen == ["a company-cookie-1 b"]


def test_list_shows_jobs_a_gateway_stop_interrupted_even_before_a_session(
    wired, monkeypatch, _fresh_store
):
    state, slot = wired
    state.provider = None  # after a restart, before the chat's next turn
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("", ""))
    _fresh_store.restore_interrupted(
        {
            "dashboard:chat-1": [{"id": "j", "backend": bt.BACKEND_KAS, "kind": bt.KIND_SHELL}],
            bt.OMITTED_KEY: {"chats": {"dashboard:chat-1": 3}, "dropped_chats": 0},
        }
    )
    body = _json(
        asyncio.run(routes.api_background_tasks(_request(state, "/x", {"slot": slot.key})))
    )
    assert [(t["id"], t["status"]) for t in body["tasks"]] == [("j", bt.STATUS_OUTCOME_UNKNOWN)]
    assert body["interrupted_omitted"] == 3  # the ones the kept bound left out
    assert body["tasks"][0]["can_cancel"] is False
    assert body["tasks"][0]["can_read_output"] is False
    # The dashboard drops a list whose ``enabled`` is false, so the rows need it on;
    # with no session nothing can act on them.
    assert body["enabled"] is True
    assert body["actions"] == {"cancel": False, "move": False, "output": False}


def test_a_launched_claude_shell_is_listed_as_running(wired, monkeypatch, _fresh_store):
    """The dashboard knows a Claude ``running`` task as launched and drops an unknown
    status, so ``launched`` never reaches the wire; the record keeps it."""
    state, slot = wired
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_CLAUDE))
    _fresh_store.upsert("sid-1", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_LAUNCHED)
    body = _json(
        asyncio.run(routes.api_background_tasks(_request(state, "/x", {"slot": slot.key})))
    )
    assert [(t["id"], t["status"], t["backend"]) for t in body["tasks"]] == [
        ("t", bt.STATUS_RUNNING, bt.BACKEND_CLAUDE)
    ]
    assert _fresh_store.tasks("sid-1")[0].status == bt.STATUS_LAUNCHED


def _wake_wired(monkeypatch, state: Any, slot: Any, *, agent_started: bool) -> list[dict]:
    """*slot* runs a turn (the agent's own when *agent_started*); the stops it takes."""
    from kiro_crew.dashboard import chat_handlers, mate_thread_wakes, stop_report_hold

    slot.running = True
    slot._turn_agent_started = agent_started
    slot._turn_kas_wake_sid = "sid-1" if agent_started else ""
    slot._queue = [{"content": "queued prompt"}]
    slot._stop_generation, slot._stop_state = 0, "idle"

    async def body(_request: Any, max_bytes: Any = None, **_kw: Any) -> tuple[Any, Any]:
        return {"wake": True}, None

    monkeypatch.setattr(chat_handlers, "read_bounded_json", body)
    stops: list[dict] = []

    async def stop(_state: Any, _slot: Any, **kw: Any) -> dict:
        stops.append(kw)
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop)
    monkeypatch.setattr(chat_handlers, "_cancel_target", lambda _s: "sid-key")
    monkeypatch.setattr(stop_report_hold, "hold", lambda _st, _sl: None)
    monkeypatch.setattr(
        mate_thread_wakes, "hold_after_stop", lambda _st, _sl: stops.append({"held": True})
    )
    return stops


def test_stop_all_stops_the_agents_turn_once_and_never_as_a_hard_stop(
    wired, monkeypatch, _fresh_store
):
    """``wake: true`` stops the running turn the agent started, in the same request,
    with the escalation withheld: a Stop already pending does not become a hard kill
    that would discard the chat's queue."""
    state, slot = wired
    stops = _wake_wired(monkeypatch, state, slot, agent_started=True)
    seen_by_engine: list[int] = []

    async def call(_p: Any, _m: str, _params: dict, _t: float) -> dict:
        await asyncio.sleep(0)
        # The turn is stopped without waiting on the engine's (slow) job answer.
        seen_by_engine.append(len(stops))
        return {"jobs": []}

    monkeypatch.setattr(bt, "provider_job_call", call)
    resp = asyncio.run(
        routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
    )
    assert (resp.status, _json(resp)) == (202, {"results": [], "wake_stopped": True})
    assert stops == [
        {"held": True},
        {"cancel_key": "sid-key", "source": "dashboard:background_tasks", "escalate": False},
    ]
    assert seen_by_engine == [2]


def test_a_persons_stop_holds_live_in_one_helper_both_stops_call():
    """The chat's Stop and Stop all's wake stop run one hold sequence, so a change to
    how a person's Stop holds sub-agent reports or a Bot thread's next wake cannot
    land in one of them only."""
    import ast
    from pathlib import Path

    from kiro_crew.dashboard.chat_api import turn_stop

    src = source_corpus.src_root()
    holds: list[str] = []
    for path, _text, tree in source_corpus.parsed_candidates(
        require_any=("mate_thread_wakes", "stop_report_hold"), skip_syntax_errors=False
    ):
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            name = owner.id if isinstance(owner, ast.Name) else ""
            if (name, node.func.attr) in {
                ("mate_thread_wakes", "hold_after_stop"),
                ("stop_report_hold", "hold"),
            }:
                holds.append(f"{path.relative_to(src).as_posix()}:{node.func.attr}")
    assert holds == [
        "dashboard/chat_api/turn_stop.py:hold_after_stop",
        "dashboard/chat_api/turn_stop.py:hold",
    ]

    def callers(module: Any, func: str) -> set[str]:
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        fn = next(
            n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == func
        )
        return {
            n.func.id
            for n in ast.walk(fn)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        }

    assert "stop_slot_turn_for_person" in callers(turn_stop, "api_chat_slot_stop")
    assert "stop_slot_turn_for_person" in callers(routes, "_stop_wake")


def test_stop_all_leaves_a_persons_turn_alone_and_needs_no_job_cancel_for_the_wake(
    wired, monkeypatch, _fresh_store
):
    """A queued prompt that took over once the agent's turn ended is not stopped; and
    an engine that cannot cancel a job still stops the agent's turn, with no engine call."""
    state, slot = wired
    stops = _wake_wired(monkeypatch, state, slot, agent_started=False)
    sent: list[Any] = []

    async def call(_p: Any, _m: str, params: dict, _t: float) -> dict:
        sent.append(params)
        return {"jobs": []}

    monkeypatch.setattr(bt, "provider_job_call", call)
    resp = asyncio.run(
        routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
    )
    assert _json(resp) == {"results": [], "wake_stopped": False} and stops == []
    # On KAS another turn the agent started is not a job's wake either.
    slot._turn_agent_started = True
    resp = asyncio.run(
        routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
    )
    assert _json(resp) == {"results": [], "wake_stopped": False} and stops == []
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_CLAUDE))
    sent.clear()
    resp = asyncio.run(
        routes.api_background_task_cancel_all(_request(state, "/x", {"slot": slot.key}))
    )
    assert (resp.status, _json(resp)) == (202, {"results": [], "wake_stopped": True})
    assert sent == [] and len(stops) == 2
