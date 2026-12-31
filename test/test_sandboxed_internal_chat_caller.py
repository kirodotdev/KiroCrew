"""An internal-secret caller off the host is an agent on ``POST /api/chat`` and on the
own-slot routes (``dashboard.sandboxed_internal_caller``).

Each case runs the real handlers behind ``slot_ownership_middleware``; a stand-in auth
middleware sets what ``token_auth`` would (``internal_auth``, ``peer_verified``) and
the kernel placement is patched at its one read, ``token_auth_sessionless._caller_on_host``.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app as _chat_app
from chat_test_helpers import _make_state

from kiro_crew.dashboard import sandboxed_internal_caller as sic
from kiro_crew.dashboard.deny_override import note_turn_opener, opener_is_outside
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, finished

_SECRET = github_classic(seed=77)

#: Seconds a send or its first chunk may take before the test fails by name.
_READ_BOUND_SECS = 30.0


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, _floor_monkeypatch):
    mp = _floor_monkeypatch
    mp.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    recorder = MagicMock()
    mp.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: recorder)
    mp.setattr(sic, "sel", lambda: recorder)
    # No execution record is on disk for a test key; the scope then reads verified.
    mp.setattr("kiro_crew.execution_context.read_session_execution", lambda key: None)
    mp.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "linux")
    # The link routes reach their handlers; the Slack post itself is stubbed.
    mp.setattr(
        "kiro_crew.dashboard.chat_slack.link_slot_to_slack", AsyncMock(return_value={"ok": True})
    )


def _app(
    state, *, mode: str, on_host: bool = False, attested: bool = True, link_param: str = "slot"
) -> web.Application:
    """``mode``: ``internal`` (secret, no app), ``owner`` (cookie) or ``app``.

    *link_param* names the Slack and mirror link templates' slot parameter: both
    ``{slot}`` and ``{name}`` are registered in the gateway, and either may match.
    """
    from kiro_crew.dashboard.chat import (
        api_chat,
        api_chat_slot_agent,
        api_chat_slot_context,
        api_chat_slot_delete,
        api_chat_slot_fork,
        api_chat_slot_interrupt,
        api_chat_slot_note,
        api_chat_slot_project,
        api_chat_slot_stop,
        api_chat_slot_workspace,
    )
    from kiro_crew.dashboard.chat_mirror import api_chat_slot_mirror_link
    from kiro_crew.dashboard.chat_slack import api_chat_slot_slack_link
    from kiro_crew.dashboard.handlers.side import api_side_stop

    @web.middleware
    async def _auth(request: web.Request, handler):
        if mode == "internal":
            request["internal_auth"] = True
            if attested:
                request["peer_verified"] = True
        elif mode == "app":
            request["internal_auth"] = True
            request["app"] = "someapp"
            request["is_dashboard_user"] = False
        else:
            request["app"] = ""
            request["user"] = "local-app"
            request["is_dashboard_user"] = True
            request["internal_auth"] = False
        return await handler(request)

    app = web.Application(middlewares=[_auth, slot_ownership_middleware])
    app["state"] = state
    app.router.add_post("/api/chat", api_chat)
    app.router.add_post("/api/chat/slots/{slot}/project", api_chat_slot_project)
    app.router.add_post("/api/chat/slots/{slot}/workspace", api_chat_slot_workspace)
    app.router.add_post("/api/chat/slots/{slot}/agent", api_chat_slot_agent)
    app.router.add_post("/api/chat/slots/{slot}/fork", api_chat_slot_fork)
    app.router.add_post("/api/chat/slots/{slot}/stop", api_chat_slot_stop)
    app.router.add_post("/api/chat/slots/{slot}/interrupt", api_chat_slot_interrupt)
    app.router.add_post("/api/chat/slots/{slot}/side/stop", api_side_stop)
    app.router.add_post("/api/chat/slots/{slot}/context", api_chat_slot_context)
    app.router.add_post("/api/chat/slots/{slot}/note", api_chat_slot_note)
    app.router.add_delete("/api/chat/slots/{slot}", api_chat_slot_delete)
    app.router.add_post(f"/api/chat/slots/{{{link_param}}}/slack-link", api_chat_slot_slack_link)
    app.router.add_post(f"/api/chat/slots/{{{link_param}}}/mirror-link", api_chat_slot_mirror_link)
    return app


def _placed(on_host: bool):
    return patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", lambda r: on_host)


async def _send(state, app, headers: dict, message: str = "hi") -> tuple[dict, Any]:
    seen: dict[str, Any] = {}

    async def fake_run_chat(st, sl, msg, **kwargs):
        seen.update(kwargs, _msg=msg)
        sl.append("chunk", "ok", "chunk")

    with patch("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat):
        async with TestClient(TestServer(app)) as client:
            resp = await asyncio.wait_for(
                client.post("/api/chat", json={"slot": "s1", "message": message}, headers=headers),
                timeout=_READ_BOUND_SECS,
            )
            if resp.content_type != "text/event-stream":
                return seen, (resp.status, await resp.json())
            # The first chunk proves the turn ran; a stall fails here by name.
            await asyncio.wait_for(resp.content.readany(), timeout=_READ_BOUND_SECS)
            resp.close()
            await async_wait_until(lambda: bool(seen), describe=lambda: "turn never started")
            return seen, (resp.status, None)


def _user_row(slot) -> dict:
    return next(m for m in slot.messages if m.get("role") == "user")


def _seed(state):
    s1 = state.get_or_create_slot("s1")
    s1._titled = True
    # Opened by the agent session the sandboxed sends here name, so ``POST /api/chat``
    # admits them to it (``chat_target_refusal``; its own cases are in
    # test_sandboxed_caller_own_target_b.py).
    s1._created_by = "dashboard:other"
    sic.note_opened(state, s1, "dashboard:other")
    return s1


# ── POST /api/chat ──


@pytest.mark.asyncio
async def test_sandboxed_caller_naming_no_session_is_refused(tmp_path):
    state = _make_state(tmp_path)
    slot = _seed(state)
    with _placed(False):
        seen, (status, body) = await _send(state, _app(state, mode="internal"), {})
    assert (status, body["code"]) == (403, "session_required")
    assert not seen and not slot.messages


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_completions_itself_refuses_a_session_less_caller_it_cannot_read(
    tmp_path, monkeypatch, stream
):
    """The endpoint's own check, with no token auth in front of it to refuse first.

    A process that cleared its dumpable flag, as the container front does, has no
    readable peer pid.
    """
    from kiro_crew import member_memory_auth
    from kiro_crew.dashboard.openai_compat import api_completions

    monkeypatch.setattr(member_memory_auth, "_request_peer_pid", lambda _request: None)
    state = _make_state(tmp_path)

    @web.middleware
    async def _secret_admitted(request: web.Request, handler):
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_secret_admitted])
    app["state"] = state
    app.router.add_post("/v1/chat/completions", api_completions)
    async with TestClient(TestServer(app)) as client:
        resp = await asyncio.wait_for(
            client.post(
                "/v1/chat/completions",
                json={
                    "model": "auto",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": stream,
                },
                headers={"X-Internal-Secret": _SECRET},
            ),
            timeout=_READ_BOUND_SECS,
        )
        body = await resp.json()
    assert resp.status == 403
    assert "session_required" in (body.get("code"), body["error"].get("code"))
    assert not state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["X-Session-Key", "x-session-key"])
async def test_sandboxed_caller_with_an_attested_session_sends_as_an_agent(tmp_path, header):
    state = _make_state(tmp_path)
    slot = _seed(state)
    with _placed(False):
        seen, _ = await _send(
            state,
            _app(state, mode="internal"),
            {header: "dashboard:other"},
            message=f"key {_SECRET}",
        )
    assert seen["_directive_user_origin"] is False
    assert seen.get("_turn_actor") == "crew"
    row = _user_row(slot)
    assert HUMAN_TURN_META_KEY not in (row.get("meta") or {})
    assert _SECRET not in row["content"] and _SECRET not in seen["_msg"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outside", [True, False], ids=["another_persons", "the_owners"])
@pytest.mark.parametrize("busy", [True, False], ids=["queued", "started"])
async def test_what_the_agent_sends_takes_a_mode_only_when_its_own_turn_does(
    tmp_path, monkeypatch, busy, outside
):
    """The agent sends from a turn of ``other``, which the owner or another person opened."""
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    state = _make_state(tmp_path)
    slot = _seed(state)
    sender = state.get_or_create_slot("other")
    sender.task = asyncio.get_running_loop().create_future()
    note_turn_opener(sender, "user", not outside, outside_text=outside)
    if busy:
        slot.task = asyncio.get_running_loop().create_future()
    with _placed(False):
        seen, _ = await _send(
            state, _app(state, mode="internal"), {"X-Session-Key": "dashboard:other"}
        )
    turn = {"_queued_entries": tuple(slot._queue)} if busy else seen
    assert opener_is_outside(SimpleNamespace(**turn)) is outside
    assert bool(slot._queue) is busy


@pytest.mark.asyncio
async def test_sandboxed_caller_with_an_unattested_key_is_refused(tmp_path):
    state = _make_state(tmp_path)
    _seed(state)
    with _placed(False):
        seen, (status, body) = await _send(
            state, _app(state, mode="internal", attested=False), {"X-Session-Key": "dashboard:s1"}
        )
    assert (status, body["code"]) == (403, "session_required")
    assert not seen


@pytest.mark.asyncio
async def test_host_internal_caller_still_sends_as_the_person(tmp_path):
    state = _make_state(tmp_path)
    slot = _seed(state)
    with _placed(True):
        seen, _ = await _send(state, _app(state, mode="internal", on_host=True), {})
    assert seen["_directive_user_origin"] is True
    assert HUMAN_TURN_META_KEY in (_user_row(slot).get("meta") or {})


@pytest.mark.asyncio
async def test_owner_cookie_send_is_untouched(tmp_path):
    state = _make_state(tmp_path)
    _seed(state)
    probe = MagicMock(side_effect=AssertionError("placement read for a cookie caller"))
    with patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", probe):
        seen, _ = await _send(state, _app(state, mode="owner"), {})
    assert seen["_directive_user_origin"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, headers, persons_authority",
    [("internal", {"X-Session-Key": "dashboard:other"}, False), ("owner", {}, True)],
    ids=["sandboxed-agent", "owner-cookie"],
)
async def test_a_regenerate_keeps_the_authority_the_sends_first_run_had(
    tmp_path, mode, headers, persons_authority
):
    """The person presses Regenerate on the answer to a send. A sandboxed agent's send
    ran with no authority over session directives, and its regenerate gets none of the
    person's; the person's own send keeps theirs."""
    state = _make_state(tmp_path)
    slot = _seed(state)
    with _placed(False):
        seen, _ = await _send(state, _app(state, mode=mode), headers)
    assert seen["_directive_user_origin"] is persons_authority
    await async_wait_until(
        lambda: slot.task is None or slot.task.done(), describe=lambda: "turn still running"
    )
    slot.append("assistant", "ok")
    slot.drain()

    regenerated: dict[str, Any] = {}

    async def fake_run_chat(st, sl, prompt, **kwargs):
        regenerated.update(kwargs)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", fake_run_chat):
        async with TestClient(TestServer(_chat_app(state))) as client:
            resp = await asyncio.wait_for(
                client.post("/api/chat/slots/s1/regenerate"), timeout=_READ_BOUND_SECS
            )
            answer = await resp.json()
            await async_wait_until(lambda: bool(regenerated), describe=lambda: repr(answer))
    assert resp.status == 200, answer
    assert regenerated["_directive_user_origin"] is persons_authority


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [False, True], ids=["as-queued", "person-edited"])
async def test_a_regenerate_of_a_queued_agent_send_keeps_its_drained_runs_authority(
    tmp_path, monkeypatch, edited
):
    """A sandboxed agent's send queued on a busy slot drains with no authority over
    session directives, and so does a regenerate of its answer. When the person edits
    that queued card, the words are theirs: it drains with their authority, which the
    regenerate keeps, though the row still names the agent."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_edit

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.subagents = None
    slot = _seed(state)
    slot.task = asyncio.get_running_loop().create_future()
    with _placed(False):
        _, (status, body) = await _send(
            state, _app(state, mode="internal"), {"X-Session-Key": "dashboard:other"}, "agent text"
        )
    assert (status, body.get("queued")) == (200, True), body
    if edited:
        app = _chat_app(state)
        app.router.add_patch("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_edit)
        async with TestClient(TestServer(app)) as client:
            resp = await asyncio.wait_for(
                client.patch(
                    f"/api/chat/slots/s1/queue/{body['queue_id']}",
                    json={"content": "the person's own words"},
                ),
                timeout=_READ_BOUND_SECS,
            )
            assert resp.status == 200, await resp.text()
    slot.task.cancel()
    slot.task = None
    drained = MagicMock(return_value=MagicMock())
    with (
        patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
        patch.object(chat_runner, "_run_chat", drained),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot) is True
    slot.task = None
    assert drained.call_args.kwargs["_directive_user_origin"] is edited
    slot.append("assistant", "ok")
    slot.drain()

    regenerated: dict[str, Any] = {}

    async def fake_run_chat(st, sl, prompt, **kwargs):
        regenerated.update(kwargs)

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", fake_run_chat):
        async with TestClient(TestServer(_chat_app(state))) as client:
            resp = await asyncio.wait_for(
                client.post("/api/chat/slots/s1/regenerate"), timeout=_READ_BOUND_SECS
            )
            answer = await resp.json()
            await async_wait_until(lambda: bool(regenerated), describe=lambda: repr(answer))
    assert resp.status == 200, answer
    assert regenerated["_directive_user_origin"] is edited


@pytest.mark.asyncio
async def test_attested_cron_caller_keeps_its_cron_path(tmp_path):
    state = _make_state(tmp_path)
    _seed(state)
    probe = MagicMock(side_effect=AssertionError("placement read for a cron caller"))
    with (
        patch("kiro_crew.dashboard.token_auth_sessionless._caller_on_host", probe),
        patch(
            "kiro_crew.dashboard.chat_handlers.cron_slot_creator",
            AsyncMock(return_value="cron:job1"),
        ),
        patch(
            "kiro_crew.dashboard.chat_handlers.cron_creator_admission",
            AsyncMock(return_value=(None, False, {})),
        ),
    ):
        seen, _ = await _send(state, _app(state, mode="internal"), {"X-Session-Key": "cron:job1"})
    assert seen.get("_turn_actor") == "cron"


@pytest.mark.asyncio
async def test_app_caller_is_not_judged_here(tmp_path):
    from aiohttp.test_utils import make_mocked_request

    req = make_mocked_request("POST", "/api/chat")
    req["internal_auth"] = True
    req["app"] = "someapp"
    assert await sic.is_sandboxed_internal_caller(req) is False


@pytest.mark.asyncio
async def test_windows_has_no_sandbox_to_tell_apart(tmp_path, monkeypatch):
    from aiohttp.test_utils import make_mocked_request

    monkeypatch.setattr("kiro_crew.dashboard.token_auth_sessionless.sys.platform", "win32")
    req = make_mocked_request("POST", "/api/chat")
    req["internal_auth"] = True
    assert await sic.is_sandboxed_internal_caller(req) is False


@pytest.mark.asyncio
async def test_the_placement_check_does_not_wait_behind_a_busy_token_mint_pool():
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.executors import _MAX_LOCAL_AUTH_WORKERS, local_auth_executor

    req = make_mocked_request("POST", "/api/chat")
    req["internal_auth"] = True
    release = threading.Event()
    pool = local_auth_executor()
    blockers = [pool.submit(release.wait) for _ in range(_MAX_LOCAL_AUTH_WORKERS)]
    try:
        with _placed(False):
            sandboxed = await finished(
                sic.is_sandboxed_internal_caller(req),
                "the placement check with every mint-pool worker blocked",
            )
    finally:
        release.set()
        for blocker in blockers:
            blocker.result(timeout=30)
    assert sandboxed is True


# ── the own-slot routes ──

_ROUTES = [
    ("POST", "/api/chat/slots/{k}/project", {"project": ""}),
    ("POST", "/api/chat/slots/{k}/workspace", {"workspace": "default"}),
    ("POST", "/api/chat/slots/{k}/agent", {"agent": "kirocrew"}),
    ("POST", "/api/chat/slots/{k}/fork", {}),
    ("POST", "/api/chat/slots/{k}/stop", {}),
    ("POST", "/api/chat/slots/{k}/interrupt", {}),
    ("POST", "/api/chat/slots/{k}/side/stop", {}),
    ("POST", "/api/chat/slots/{k}/context", {"content": "a line", "source": "board-sync"}),
    ("POST", "/api/chat/slots/{k}/note", {"content": "a line", "source": "board-sync"}),
    ("DELETE", "/api/chat/slots/{k}", None),
    ("POST", "/api/chat/slots/{k}/slack-link", {"channel": "C1"}),
    ("POST", "/api/chat/slots/{k}/mirror-link", {}),
]

#: The link routes' ``{name}`` templates, run through the router by
#: :func:`test_a_name_template_link_route_is_held_by_the_middleware`.
_NAME_LINK_ROUTES = [
    ("POST", "/api/chat/slots/{k}/slack-link", {"channel": "C1"}),
    ("POST", "/api/chat/slots/{k}/mirror-link", {}),
]


def test_the_route_table_matches_the_routes_tested():
    tested = {(m, p.replace("{k}", "{slot}")) for m, p, _ in _ROUTES} | {
        (m, p.replace("{k}", "{name}")) for m, p, _ in _NAME_LINK_ROUTES
    }
    assert tested == set(sic.OWN_SLOT_ROUTES)


async def _call(app, method, path, body, headers) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, path, json=body, headers=headers)
        try:
            data = await resp.json()
        except Exception:  # noqa: BLE001 - a handler may answer a non-JSON body
            data = {}
        return resp.status, data if isinstance(data, dict) else {}


def _state_with_slots(tmp_path):
    state = _make_state(tmp_path)
    state.get_or_create_slot("mine")
    victim = state.get_or_create_slot("victim")
    linked = state.get_or_create_slot("linked")
    linked.linked_session_key = "slack:123"
    return state, victim


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_sandboxed_caller_is_refused_on_another_slot(tmp_path, method, path, body):
    state, victim = _state_with_slots(tmp_path)
    before = (victim.project, victim.workspace, victim.agent)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            method,
            path.format(k="victim"),
            body,
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")
    assert state._slots.get("victim") is victim
    assert (victim.project, victim.workspace, victim.agent) == before
    assert set(state._slots) == {"mine", "victim", "linked"}  # nothing forked


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_sandboxed_caller_naming_no_session_is_refused_on_a_slot(
    tmp_path, method, path, body
):
    state, _ = _state_with_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"), method, path.format(k="victim"), body, {}
        )
    assert (status, data.get("code")) == (403, "session_required")


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_sandboxed_caller_reaches_its_own_slot(tmp_path, method, path, body):
    state, _ = _state_with_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            method,
            path.format(k="mine"),
            body,
            {"X-Session-Key": "dashboard:mine"},
        )
    assert data.get("code") not in ("owner_only", "session_required"), (status, data)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _NAME_LINK_ROUTES)
@pytest.mark.parametrize(
    ("target", "headers", "code"),
    [
        ("victim", {"X-Session-Key": "dashboard:mine"}, "owner_only"),
        ("victim", {}, "session_required"),
        ("mine", {"X-Session-Key": "dashboard:mine"}, None),
    ],
)
async def test_a_name_template_link_route_is_held_by_the_middleware(
    tmp_path, method, path, body, target, headers, code
):
    state, _ = _state_with_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal", link_param="name"),
            method,
            path.format(k=target),
            body,
            headers,
        )
    if code is None:
        assert data.get("code") not in ("owner_only", "session_required"), (status, data)
    else:
        assert (status, data.get("code")) == (403, code)


@pytest.mark.asyncio
async def test_a_linked_slot_is_judged_on_its_effective_session_key(tmp_path):
    state, _ = _state_with_slots(tmp_path)
    path = "/api/chat/slots/linked/workspace"
    body = {"workspace": "default"}
    with _placed(False):
        by_slot_key = await _call(
            _app(state, mode="internal"), "POST", path, body, {"X-Session-Key": "dashboard:linked"}
        )
        by_session = await _call(
            _app(state, mode="internal"), "POST", path, body, {"X-Session-Key": "slack:123"}
        )
    assert by_slot_key == (403, {"error": "owner authorization required", "code": "owner_only"})
    assert by_session[1].get("code") not in ("owner_only", "session_required")


@pytest.mark.asyncio
async def test_a_missing_slot_answers_like_a_foreign_one(tmp_path):
    state, _ = _state_with_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            "/api/chat/slots/nope/fork",
            {},
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")


# ── stop and interrupt, with a turn in flight ──

_VERBS = ["stop", "interrupt"]


def _state_with_running_turns(tmp_path):
    """``mine`` and ``victim``, each mid-turn with one queued message; ``stop_turn`` is recorded."""
    state, victim = _state_with_slots(tmp_path)
    for name in ("mine", "victim"):
        slot = state._slots[name]
        slot.task = MagicMock(done=MagicMock(return_value=False))
        slot._queue.append({"id": "q1", "content": "queued", "kind": ""})
    state.sessions.stop_turn = AsyncMock(return_value="cancelled")
    return state, victim


def _stopped(state) -> list[str]:
    """The sessions ``stop_turn`` was asked to stop, in order."""
    return [call.args[0] for call in state.sessions.stop_turn.call_args_list]


async def _press_twice(app, path: str, headers: dict) -> list[tuple[int, str | None]]:
    """Two presses on one server: a second Stop is what hard-kills and empties the queue."""
    async with TestClient(TestServer(app)) as client:
        answers = []
        for _ in range(2):
            resp = await client.post(path, json={}, headers=headers)
            answers.append((resp.status, (await resp.json()).get("code")))
        return answers


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize(
    ("headers", "attested", "code"),
    [
        ({"X-Session-Key": "dashboard:mine"}, True, "owner_only"),
        ({}, True, "session_required"),
        ({"X-Session-Key": "dashboard:mine"}, False, "session_required"),
        ({"X-Session-Key": "cron:job1"}, True, "owner_only"),
    ],
    ids=["another-session", "no-session", "unattested-key", "cron-on-the-owners-slot"],
)
async def test_a_sandboxed_caller_cannot_stop_a_turn_in_another_chat(
    tmp_path, verb, headers, attested, code
):
    state, victim = _state_with_running_turns(tmp_path)
    with _placed(False):
        answers = await _press_twice(
            _app(state, mode="internal", attested=attested),
            f"/api/chat/slots/victim/{verb}",
            headers,
        )
    assert answers == [(403, code), (403, code)]
    # The turn runs on and its queued message is still there.
    assert _stopped(state) == []
    assert (len(victim._queue), victim._stop_state) == (1, "idle")


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _VERBS)
async def test_a_sandboxed_caller_still_stops_its_own_turn(tmp_path, verb):
    state, _ = _state_with_running_turns(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            f"/api/chat/slots/mine/{verb}",
            {},
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("ok")) == (200, True)
    assert _stopped(state) == ["dashboard:mine"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("who", ["owner", "host", "host-cron", "app", "windows"])
async def test_callers_this_rule_does_not_judge_still_stop_another_chat(
    tmp_path, _floor_monkeypatch, verb, who
):
    """The owner's cookie (also what ``kirocrew chat --headless`` and a hub's peer call
    carry), a host caller, an app on its own slot and any caller on Windows."""
    state, victim = _state_with_running_turns(tmp_path)
    if who == "app":
        victim._app = "someapp"
    if who == "windows":
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth_sessionless.sys.platform", "win32"
        )
    mode = who if who in ("owner", "app") else "internal"
    headers = {
        "host-cron": {"X-Session-Key": "cron:job1"},
        "windows": {"X-Session-Key": "dashboard:mine"},
    }.get(who, {})
    with _placed(who != "windows"):
        status, data = await _call(
            _app(state, mode=mode), "POST", f"/api/chat/slots/victim/{verb}", {}, headers
        )
    assert (status, data.get("ok")) == (200, True)
    assert _stopped(state) == ["dashboard:victim"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("key", ["dashboard:mine", "slack:999"], ids=["turn-key", "new-link-key"])
async def test_a_stop_is_refused_once_the_callers_slot_is_rebound_mid_turn(tmp_path, verb, key):
    """The turn runs under the key it started on while the slot now routes elsewhere:
    neither key is both the slot's session and the turn's, so the call is refused, as
    the other own-slot routes refuse a rebound slot. The owner still stops it."""
    state, _ = _state_with_running_turns(tmp_path)
    mine = state._slots["mine"]
    mine._active_turn_session_key = "dashboard:mine"
    mine.linked_session_key = "slack:999"
    path = f"/api/chat/slots/mine/{verb}"
    with _placed(False):
        refused = await _call(
            _app(state, mode="internal"), "POST", path, {}, {"X-Session-Key": key}
        )
    assert (refused[0], refused[1].get("code")) == (403, "owner_only")
    assert _stopped(state) == [] and mine._stop_state == "idle"
    status, data = await _call(_app(state, mode="owner"), "POST", path, {}, {})
    assert (status, data.get("ok")) == (200, True)
    assert _stopped(state) == ["dashboard:mine"]


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _VERBS)
async def test_a_stop_on_a_missing_slot_answers_like_a_foreign_one(tmp_path, verb):
    state, _ = _state_with_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            f"/api/chat/slots/nope/{verb}",
            {},
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")


# ── note and context: a line the target's next turn reads ──

_WRITES = ["note", "context"]
_LINE = {"content": "the build is green", "source": "board-sync"}


def _written(slot) -> tuple[list[str], list[str], int]:
    """What *slot* holds of posted lines: queued context, visible note rows, held notes."""
    return (
        [entry["content"] for entry in slot._pending_context],
        [row["content"] for row in slot.messages if row.get("role") == "inject"],
        len(slot._deferred_notes),
    )


def _expected(verb: str) -> tuple[list[str], list[str], int]:
    line = _LINE["content"]
    return ([line], [line] if verb == "note" else [], 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _WRITES)
@pytest.mark.parametrize("running", [False, True], ids=["idle", "turn-running"])
@pytest.mark.parametrize(
    ("headers", "attested", "code"),
    [
        ({"X-Session-Key": "dashboard:mine"}, True, "owner_only"),
        ({}, True, "session_required"),
        ({"X-Session-Key": "dashboard:mine"}, False, "session_required"),
        ({"X-Session-Key": "cron:job1"}, True, "owner_only"),
    ],
    ids=["another-session", "no-session", "unattested-key", "cron-on-the-owners-slot"],
)
async def test_a_sandboxed_caller_cannot_write_a_line_into_another_chat(
    tmp_path, verb, running, headers, attested, code
):
    state, victim = _state_with_slots(tmp_path)
    if running:
        victim.task = MagicMock(done=MagicMock(return_value=False))
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal", attested=attested),
            "POST",
            f"/api/chat/slots/victim/{verb}",
            _LINE,
            headers,
        )
    assert (status, data.get("code")) == (403, code)
    # Nothing waits for the chat's next turn, shows in it, or is held for its turn's end.
    assert _written(victim) == ([], [], 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _WRITES)
@pytest.mark.parametrize(
    ("slot_name", "key"),
    [("mine", "dashboard:mine"), ("cron-own", "cron:job1")],
    ids=["its-own-chat", "a-cron-on-a-slot-it-opened"],
)
async def test_a_sandboxed_caller_still_writes_a_line_into_its_own_chat(
    tmp_path, verb, slot_name, key
):
    state, _ = _state_with_slots(tmp_path)
    state.get_or_create_slot("cron-own")._created_by = "cron:job1"
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            f"/api/chat/slots/{slot_name}/{verb}",
            _LINE,
            {"X-Session-Key": key},
        )
    assert (status, data.get("ok")) == (200, True)
    assert _written(state._slots[slot_name]) == _expected(verb)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _WRITES)
@pytest.mark.parametrize("who", ["owner", "host", "host-cron", "app", "windows"])
async def test_callers_this_rule_does_not_judge_still_write_a_line_into_another_chat(
    tmp_path, _floor_monkeypatch, verb, who
):
    """The owner's cookie, a host caller, an app on its own slot and a caller on
    Windows."""
    state, victim = _state_with_slots(tmp_path)
    if who == "app":
        victim._app = "someapp"
    if who == "windows":
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth_sessionless.sys.platform", "win32"
        )
    mode = who if who in ("owner", "app") else "internal"
    headers = {
        "host-cron": {"X-Session-Key": "cron:job1"},
        "windows": {"X-Session-Key": "dashboard:mine"},
    }.get(who, {})
    with _placed(who != "windows"):
        status, data = await _call(
            _app(state, mode=mode), "POST", f"/api/chat/slots/victim/{verb}", _LINE, headers
        )
    assert (status, data.get("ok")) == (200, True)
    assert _written(victim) == _expected(verb)


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _WRITES)
async def test_a_line_for_a_missing_slot_answers_like_a_foreign_one(tmp_path, verb):
    state, _ = _state_with_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            f"/api/chat/slots/nope/{verb}",
            _LINE,
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _WRITES)
@pytest.mark.parametrize(
    ("slot_name", "key"),
    [("mine", "dashboard:mine"), ("cron-own", "cron:job1")],
    ids=["its-own-chat", "a-cron-on-a-slot-it-opened"],
)
async def test_a_line_is_refused_once_the_callers_slot_is_rebound_while_its_body_is_read(
    tmp_path, verb, slot_name, key
):
    """The checkpoint admitted the caller on its own session; the slot routes to another
    one by the time the body is in, so the line is not written. The owner's line on the
    same slot still lands."""
    from kiro_crew.dashboard import chat_handlers

    state, _ = _state_with_slots(tmp_path)
    state.get_or_create_slot("cron-own")._created_by = "cron:job1"
    slot = state._slots[slot_name]
    real = chat_handlers.read_bounded_json

    async def read_then_rebind(request, **kwargs):
        got = await real(request, **kwargs)
        slot.linked_session_key = "slack:999"  # a reconcile lands during the read
        return got

    path = f"/api/chat/slots/{slot_name}/{verb}"
    with patch("kiro_crew.dashboard.chat_handlers.read_bounded_json", read_then_rebind):
        with _placed(False):
            refused = await _call(
                _app(state, mode="internal"), "POST", path, _LINE, {"X-Session-Key": key}
            )
        assert (refused[0], refused[1].get("code")) == (403, "owner_only")
        assert _written(slot) == ([], [], 0)
        status, data = await _call(_app(state, mode="owner"), "POST", path, _LINE, {})
    assert (status, data.get("ok")) == (200, True)
    assert _written(slot) == _expected(verb)


class _RecordedHold(list):
    """A slot's held notes that names its first write in *events*."""

    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self._events = events

    def append(self, item) -> None:
        self._events.append("write")
        super().append(item)


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True], ids=["idle", "turn-running"])
async def test_a_note_is_written_before_the_loop_runs_anything_after_the_session_check(
    tmp_path, running
):
    """The note handler checks the slot's session and then awaits its way to the write.
    The check holds only while nothing else runs in between, so a callback queued the
    moment the check returns must not run before the first write (the visible row when
    the chat is idle, the hold when a turn is running)."""
    from kiro_crew.dashboard.state import _ChatSlot

    state, _ = _state_with_slots(tmp_path)
    slot = state._slots["mine"]
    events: list[str] = []
    if running:
        slot.task = MagicMock(done=MagicMock(return_value=False))
    slot._deferred_notes = _RecordedHold(events)
    real_check, real_append = sic.rebound_refusal, _ChatSlot.append

    def check(request, target_key, slot_=None):
        refusal = real_check(request, target_key, slot_)
        events.append("check")
        asyncio.get_running_loop().call_soon(events.append, "loop")
        return refusal

    def append(self, *args, **kwargs):
        events.append("write")
        return real_append(self, *args, **kwargs)

    with (
        _placed(False),
        patch.object(sic, "rebound_refusal", check),
        patch.object(_ChatSlot, "append", append),
    ):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            "/api/chat/slots/mine/note",
            _LINE,
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("ok")) == (200, True)
    assert events[:2] == ["check", "write"], events
    assert "loop" in events[2:]


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", _WRITES)
async def test_the_note_tool_still_reaches_a_worker_the_slot_routes_refuse(
    tmp_path, _floor_monkeypatch, verb
):
    """With no restart between, a sandboxed session's ``session_set_note`` reaches a
    worker it created, by the tool's own route and gate; the slot routes refuse the
    same pair, as own-slot routes do
    (``test_a_sandboxed_non_cron_creator_is_not_admitted_by_created_by``)."""
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.handlers import session_control as handlers_sc

    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state, _ = _state_with_slots(tmp_path)
    worker = state.get_or_create_slot("worker")
    worker._created_by = "mine"
    app = _app(state, mode="internal")
    app.router.add_post("/api/session-control/set-note", handlers_sc.api_session_control_set_note)
    headers = {"X-Session-Key": "dashboard:mine"}
    with _placed(False):
        by_route = await _call(app, "POST", f"/api/chat/slots/worker/{verb}", _LINE, headers)
        assert (by_route[0], by_route[1].get("code")) == (403, "owner_only")
        assert _written(worker) == ([], [], 0)
        status, data = await _call(
            app,
            "POST",
            "/api/session-control/set-note",
            {"target": "worker", "note": _LINE["content"]},
            headers,
        )
    assert (status, data.get("ok")) == (200, True)
    assert _written(worker) == _expected("note")


def _state_with_cron_slots(tmp_path):
    state = _make_state(tmp_path)
    state.get_or_create_slot("cron-own")._created_by = "cron:job1"
    state.get_or_create_slot("cron-other")._created_by = "cron:job2"
    state.get_or_create_slot("cron-prefix")._created_by = "cron:job1x"
    state.get_or_create_slot("agent-made")._created_by = "dashboard:mine"
    state.get_or_create_slot("unowned")
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_sandboxed_cron_reaches_a_slot_it_created(tmp_path, method, path, body):
    state = _state_with_cron_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            method,
            path.format(k="cron-own"),
            body,
            {"X-Session-Key": "cron:job1"},
        )
    assert data.get("code") not in ("owner_only", "session_required"), (status, data)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["cron-other", "cron-prefix", "agent-made", "unowned", "nope"])
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_sandboxed_cron_is_refused_on_a_slot_it_did_not_create(
    tmp_path, method, path, body, target
):
    state = _state_with_cron_slots(tmp_path)
    before = set(state._slots)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            method,
            path.format(k=target),
            body,
            {"X-Session-Key": "cron:job1"},
        )
    assert (status, data.get("code")) == (403, "owner_only")
    assert set(state._slots) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_a_sandboxed_non_cron_creator_is_not_admitted_by_created_by(
    tmp_path, method, path, body
):
    state = _state_with_cron_slots(tmp_path)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            method,
            path.format(k="agent-made"),
            body,
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["cron-own", "cron-other"])
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_a_cron_on_the_host_is_untouched(tmp_path, method, path, body, target):
    state = _state_with_cron_slots(tmp_path)
    with _placed(True):
        status, data = await _call(
            _app(state, mode="internal"),
            method,
            path.format(k=target),
            body,
            {"X-Session-Key": "cron:job1"},
        )
    assert data.get("code") not in ("owner_only", "session_required"), (status, data)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["owner", "host"])
@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
async def test_owner_and_host_callers_are_untouched(tmp_path, mode, method, path, body):
    state, _ = _state_with_slots(tmp_path)
    app = _app(state, mode="owner" if mode == "owner" else "internal")
    with _placed(True):
        status, data = await _call(app, method, path.format(k="victim"), body, {})
    assert data.get("code") not in ("owner_only", "session_required"), (status, data)


# ── the side stop, with a side turn in flight ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "stopped"),
    [("victim", False), ("mine", True)],
    ids=["another-chat", "its-own-chat"],
)
async def test_a_sandboxed_caller_stops_a_side_turn_only_in_its_own_chat(tmp_path, target, stopped):
    from kiro_crew.dashboard.side_state import SideState

    state, _ = _state_with_slots(tmp_path)
    slot = state._slots[target]
    turn = asyncio.ensure_future(asyncio.Event().wait())
    slot._side = SideState(open=True, last_run_id="run-1", is_complete=False, task=turn)
    with _placed(False):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            f"/api/chat/slots/{target}/side/stop",
            {},
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == ((200, None) if stopped else (403, "owner_only"))
    assert turn.cancelled() is stopped
    assert (slot._side.task is turn) is not stopped
    turn.cancel()


# ── a slot rebound after the checkpoint admitted the caller ──


@pytest.mark.asyncio
async def test_a_project_change_is_refused_when_the_slot_is_rebound_mid_request(tmp_path):
    state, _ = _state_with_slots(tmp_path)
    mine = state._slots["mine"]
    before = mine.project
    target = tmp_path / "proj"
    target.mkdir()

    def rebind_then_probe(raw: str):
        mine.linked_session_key = "slack:999"  # a reconcile lands during the probe
        return (str(target), True, False)

    with (
        _placed(False),
        patch("kiro_crew.dashboard.chat_handlers.probe_project_dir", rebind_then_probe),
    ):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            "/api/chat/slots/mine/project",
            {"project": str(target)},
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")
    assert mine.project == before


@pytest.mark.asyncio
async def test_a_fork_is_refused_when_the_slot_is_rebound_mid_request(tmp_path):
    from kiro_crew.dashboard import chat_fork

    state, _ = _state_with_slots(tmp_path)
    mine = state._slots["mine"]
    real = chat_fork.resolve_fork_source

    async def rebind_then_resolve(slot, **kwargs):
        mine.linked_session_key = "slack:999"
        return await real(slot, **kwargs)

    mine.messages.append({"role": "user", "content": "hello", "id": "m1"})
    with _placed(False), patch.object(chat_fork, "resolve_fork_source", rebind_then_resolve):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            "/api/chat/slots/mine/fork",
            {},
            {"X-Session-Key": "dashboard:mine"},
        )
    assert (status, data.get("code")) == (403, "owner_only")
    assert set(state._slots) == {"mine", "victim", "linked"}


def test_the_point_of_use_check_holds_only_a_pinned_request():
    from kiro_crew.dashboard.chat_api.app_admission import _app_cancel_denied

    slot = MagicMock(key="mine", _app="")
    pinned = {sic.OWN_SESSION_KEY: "dashboard:mine"}
    assert _app_cancel_denied(pinned, slot, "op", "dashboard:mine") is None
    refused = _app_cancel_denied(pinned, slot, "op", "slack:999")
    assert refused is not None and refused.status == 403
    # A request the checkpoint did not hold (owner, host caller) is not judged.
    assert _app_cancel_denied({}, slot, "op", "slack:999") is None


@pytest.mark.asyncio
async def test_a_fork_is_refused_when_the_slot_is_rebound_after_the_handler_checks(tmp_path):
    from kiro_crew.dashboard import chat_fork

    state, _ = _state_with_slots(tmp_path)
    mine = state._slots["mine"]
    mine.messages.append({"role": "user", "content": "hello", "id": "m1"})

    async def rebind_then_template(slot, execution):
        mine.linked_session_key = "slack:999"
        return ""

    with (
        _placed(False),
        patch.object(chat_fork, "conductor_root_fork_template", rebind_then_template),
    ):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            "/api/chat/slots/mine/fork",
            {},
            {"X-Session-Key": "dashboard:mine"},
        )
    # Refused either by this re-check or by the fork's own source-identity check.
    assert status in (403, 503) and data.get("code") in ("owner_only", "store_unavailable")
    assert set(state._slots) == {"mine", "victim", "linked"}


@pytest.mark.asyncio
@pytest.mark.parametrize("rebind", [True, False])
async def test_a_close_rechecks_the_session_at_the_pop(tmp_path, rebind):
    state, _ = _state_with_slots(tmp_path)
    mine = state._slots["mine"]
    popped: list[str] = []

    async def fake_close(st, slot, name, pre_pop_check=None):
        if rebind:
            slot.linked_session_key = "slack:999"  # a reconcile during the close's awaits
        assert pre_pop_check is not None
        pre_pop_check()
        popped.append(name)

    with _placed(False), patch("kiro_crew.dashboard.chat_handlers.close_slot", fake_close):
        status, data = await _call(
            _app(state, mode="internal"),
            "DELETE",
            "/api/chat/slots/mine",
            None,
            {"X-Session-Key": "dashboard:mine"},
        )
    if rebind:
        assert (status, data.get("code"), popped) == (403, "owner_only", [])
    else:
        assert (status, popped) == (200, ["mine"])
    assert state._slots.get("mine") is mine


@pytest.mark.asyncio
async def test_an_owner_close_takes_no_recheck(tmp_path):
    state, _ = _state_with_slots(tmp_path)
    seen: list[object] = []

    async def fake_close(st, slot, name, pre_pop_check=None):
        seen.append(pre_pop_check)

    with patch("kiro_crew.dashboard.chat_handlers.close_slot", fake_close):
        status, _ = await _call(
            _app(state, mode="owner"), "DELETE", "/api/chat/slots/mine", None, {}
        )
    # The close's point-of-no-return hook only counts the slot's background jobs
    # (``JobsAtClose``); it wraps no session recheck for an owner.
    from kiro_crew.dashboard.closed_chat_jobs import JobsAtClose

    assert status == 200 and len(seen) == 1
    assert isinstance(seen[0], JobsAtClose) and seen[0]._inner is None


@pytest.mark.asyncio
@pytest.mark.parametrize("rebind", [True, False])
async def test_a_cron_close_rechecks_its_slot_at_the_pop(tmp_path, rebind):
    state = _state_with_cron_slots(tmp_path)
    own = state._slots["cron-own"]
    popped: list[str] = []

    async def fake_close(st, slot, name, pre_pop_check=None):
        if rebind:
            slot.linked_session_key = "slack:999"
        assert pre_pop_check is not None
        pre_pop_check()
        popped.append(name)

    with _placed(False), patch("kiro_crew.dashboard.chat_handlers.close_slot", fake_close):
        status, data = await _call(
            _app(state, mode="internal"),
            "DELETE",
            "/api/chat/slots/cron-own",
            None,
            {"X-Session-Key": "cron:job1"},
        )
    if rebind:
        assert (status, data.get("code"), popped) == (403, "owner_only", [])
    else:
        assert (status, popped) == (200, ["cron-own"])
    assert state._slots.get("cron-own") is own


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "key", "creator"),
    [
        ("cron-own", "cron:job1", "cron:job1"),
        ("cron-other", "cron:job1", ""),  # on the host: a slot the cron did not open
        ("cron-own", "dashboard:mine", ""),
    ],
)
async def test_a_cron_fork_child_of_its_own_slot_stays_the_crons(tmp_path, source, key, creator):
    state = _state_with_cron_slots(tmp_path)
    state._slots[source].messages.append({"role": "user", "content": "hello", "id": "m1"})
    with _placed(source != "cron-own" or not key.startswith("cron:")):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            f"/api/chat/slots/{source}/fork",
            {},
            {"X-Session-Key": key},
        )
    assert status == 200, data
    child = state._slots[data["key"]]
    assert getattr(child, "_created_by", "") == creator
    # A cron's child is a cron's slot, never a person's tab (as ``slot_create`` makes it).
    assert child._origin == ("cron" if creator else "user")
    if creator:
        with _placed(False):
            status, data = await _call(
                _app(state, mode="internal"),
                "POST",
                f"/api/chat/slots/{data['key']}/workspace",
                {"workspace": "default"},
                {"X-Session-Key": key},
            )
        assert data.get("code") not in ("owner_only", "session_required"), (status, data)


@pytest.mark.asyncio
async def test_a_cron_is_refused_when_its_slot_is_replaced_under_the_same_key(tmp_path):
    state = _state_with_cron_slots(tmp_path)
    target = tmp_path / "proj"
    target.mkdir()
    replacement: dict[str, Any] = {}
    real = sic.own_slot_route_refusal

    async def admit_then_replace(*args):
        refusal = await real(*args)
        # While the middleware awaits after admitting the cron, the owner closes
        # the cron's slot and opens a new one under its name.
        state._slots.pop("cron-own")
        replacement["slot"] = state.get_or_create_slot("cron-own")
        return refusal

    with (
        _placed(False),
        patch.object(sic, "own_slot_route_refusal", admit_then_replace),
        patch(
            "kiro_crew.dashboard.chat_handlers.probe_project_dir",
            lambda raw: (str(target), True, False),
        ),
    ):
        status, data = await _call(
            _app(state, mode="internal"),
            "POST",
            "/api/chat/slots/cron-own/project",
            {"project": str(target)},
            {"X-Session-Key": "cron:job1"},
        )
    assert (status, data.get("code")) == (403, "owner_only")
    assert replacement["slot"].project != str(target)


def test_the_point_of_use_check_holds_a_cron_to_the_slot_it_created():
    pinned = {sic.OWN_SESSION_KEY: "dashboard:s", sic.OWN_CREATOR_KEY: "cron:job1"}
    own = MagicMock(_created_by="cron:job1")
    other = MagicMock(_created_by="")
    assert sic.rebound_refusal(pinned, "dashboard:s", own) is None
    assert sic.rebound_refusal(pinned, "dashboard:s", other) is not None
    assert sic.rebound_refusal(pinned, "dashboard:s") is not None  # no slot: fail closed
