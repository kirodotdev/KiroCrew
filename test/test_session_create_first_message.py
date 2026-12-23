"""``session_create`` may carry the new session's first message.

The message is delivered by ``send_to_target`` -- session_send's own path -- in
the same request that creates the session, so a caller never has to send to a key
it has not read back. Pinned here:

* a create with a message starts exactly one turn, attributed to the caller;
* a create without one starts nothing and reports no delivery, as before;
* a delivery failure still returns the key, plus the error, and keeps the session;
* the delivery is gated by the same ``authorize_target(operation="send")``;
* an oversize message is refused as session_send refuses it, before any create;
* the MCP tool forwards ``message`` and says what became of it.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import _peer_target

from kiro_crew import autonudge, autonudge_authz, mcp_dashboard_session_runs
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.validation_parts.field_engine import validate_tool_args
from kiro_crew.validation_parts.messaging_session_schemas import SESSION_CREATE_SCHEMA


@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    _floor_monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    # No patrol store: the create's patrol arm is pinned elsewhere.
    _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    # The caller's spec auto-approves nothing: its create was itself prompted.
    _floor_monkeypatch.setattr(
        handlers_sc, "_caller_auto_approvals", lambda *_a: set(), raising=False
    )
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


@pytest.fixture
def turns(monkeypatch) -> list[tuple[str, str]]:
    """Every turn a delivery started, as (slot key, prompt)."""
    seen: list[tuple[str, str]] = []

    async def _fake_run_chat(_state, slot, prompt, **_kwargs):
        seen.append((slot.key, prompt))

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _fake_run_chat)
    return seen


def _request(state, caller, path: str, body: dict[str, Any]) -> MagicMock:
    request = MagicMock()
    request.app = {"state": state}
    request.path = path
    request.method = "POST"
    request.headers = {"X-Session-Key": slot_history_key(caller)}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def _json():
        return body

    request.json = _json
    return request


def _create(tmp_path, body: dict[str, Any], **caller_attrs: Any):
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    for name, value in caller_attrs.items():
        setattr(caller, name, value)
    request = _request(state, caller, "/api/session-control/create", body)

    async def _go():
        resp = await handlers_sc.api_session_control_create(request)
        target = json.loads(resp.body.decode()).get("target")
        slot = state.get_slot(target) if target else None
        task = getattr(slot, "task", None)
        # Wait on the started turn itself; a create that delivered nothing has none.
        if task is not None:
            await asyncio.wait_for(task, timeout=30)
        return resp, task

    resp, task = asyncio.run(_go())
    return resp.status, json.loads(resp.body.decode()), state, task


def test_a_message_starts_exactly_one_turn_attributed_to_the_caller(tmp_path, turns):
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "do the thing"})

    assert status == 200, body
    target = body["target"]
    assert state.get_slot(target) is not None
    assert task is not None and task.done()
    assert body["delivery"] == {"ok": True, "target": target, "started": True, "steered": False}
    assert "delivery_error" not in body
    assert len(turns) == 1
    slot_key, prompt = turns[0]
    assert slot_key == target
    assert prompt.startswith("[sent by session chat-1 via session_create]")
    assert prompt.rstrip().endswith("do the thing")


def test_without_a_message_nothing_runs_and_no_delivery_is_reported(tmp_path, turns):
    status, body, state, task = _create(tmp_path, {"title": "worker"})

    assert status == 200, body
    assert state.get_slot(body["target"]) is not None
    assert "delivery" not in body
    assert "delivery_error" not in body
    assert task is None
    assert turns == []


def test_a_delivery_failure_still_returns_the_key_and_keeps_the_session(
    tmp_path, turns, monkeypatch
):
    async def _refuse(*_a, **_kw):
        raise sc.SessionControlError("target busy", status=409, code="target_busy")

    monkeypatch.setattr(sc, "send_to_target", _refuse)
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "hello"})

    assert status == 200, body
    assert body["target"]
    assert state.get_slot(body["target"]) is not None
    assert body["delivery_error"] == {"error": "target busy", "code": "target_busy"}
    assert "delivery" not in body
    assert task is None
    assert turns == []


def test_an_unexpected_delivery_crash_still_returns_the_key(tmp_path, turns, monkeypatch):
    async def _crash(*_a, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(sc, "send_to_target", _crash)
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "hello"})

    assert status == 200, body
    assert state.get_slot(body["target"]) is not None
    assert body["delivery_error"]["code"] == "delivery_failed"


def test_the_delivery_goes_through_the_send_authorization_gate(tmp_path, turns, monkeypatch):
    """A caller the send gate refuses cannot seed the session through create."""
    ops: list[str] = []

    def _deny(state, *, caller_session_key, target, operation, **_kw):
        ops.append(operation)
        raise sc.SessionControlError("not yours", status=403, code="not_authorized")

    monkeypatch.setattr(sc, "authorize_target", _deny)
    status, body, _state, task = _create(tmp_path, {"title": "worker", "message": "hello"})

    assert status == 200, body
    assert ops == ["send"]
    assert body["delivery_error"]["code"] == "not_authorized"
    assert task is None
    assert turns == []


def test_an_oversize_message_is_refused_as_session_send_refuses_it(tmp_path, turns):
    big = "x" * (sc.MAX_SEND_MESSAGE_CHARS + 1)
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": big})

    assert status == 400
    # Nothing was created: only the caller's own slot exists.
    assert list(state._slots) == ["chat-1"]

    # session_send's own refusal of the same text, for the same caller.
    caller = state.get_slot("chat-1")
    _peer_target(state, "chat-2", caller)
    send = _request(
        state, caller, "/api/session-control/send", {"target": "chat-2", "message": big}
    )
    sent = asyncio.run(handlers_sc.api_session_control_send(send))
    assert sent.status == 400
    assert json.loads(sent.body.decode()) == body
    assert body["code"] == "message_too_long"
    assert task is None
    assert turns == []


def test_a_blank_message_is_refused_before_any_create(tmp_path, turns):
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "   "})

    assert status == 400
    assert body["code"] == "message_required"
    assert list(state._slots) == ["chat-1"]


def test_the_tool_schema_bounds_message_like_session_send():
    from kiro_crew.validation_parts.messaging_session_schemas import SESSION_SEND_SCHEMA

    create_max = next(f for f in SESSION_CREATE_SCHEMA.fields if f.name == "message").max_len
    send_max = next(f for f in SESSION_SEND_SCHEMA.fields if f.name == "message").max_len
    assert create_max == send_max
    assert validate_tool_args({"message": "hi"}, SESSION_CREATE_SCHEMA)["message"] == "hi"


class _Client:
    def __init__(self, resp: dict[str, Any]) -> None:
        self.resp = resp
        self.posts: list[dict[str, Any]] = []

    def post(self, path, payload, **_kw):
        self.posts.append(payload)
        if not payload.get("dry_run"):
            return self.resp
        return {
            "dry_run": True,
            **({"memory_mode": payload["memory_mode"]} if payload.get("memory_mode") else {}),
        }


@pytest.mark.parametrize(
    ("resp", "expected"),
    [
        ({"delivery": {"started": True}}, "It started a turn on your first message"),
        ({"delivery": {"started": False}}, "Your first message is queued"),
        (
            {"delivery_error": {"error": "target busy", "code": "target_busy"}},
            "Your first message was NOT delivered: target busy (target_busy)",
        ),
    ],
)
def test_the_tool_forwards_message_and_reports_its_fate(resp, expected):
    client = _Client({"target": "chat-7", "title": "w", **resp})
    ctx = SimpleNamespace(client=client, caller_key="chat-1")

    out = mcp_dashboard_session_runs._run_session_create(
        {"title": "w", "agent": "kirocrew-worker", "message": "go"}, ctx
    )

    assert client.posts[-1]["message"] == "go"
    assert expected in out
    assert "It is empty" not in out


def test_the_tool_without_message_still_says_the_session_is_empty():
    client = _Client({"target": "chat-7", "title": "w"})
    ctx = SimpleNamespace(client=client, caller_key="chat-1")

    out = mcp_dashboard_session_runs._run_session_create({"title": "w"}, ctx)

    assert "message" not in client.posts[-1]
    assert "It is empty and waiting" in out


_CREATE = "@kirocrew-dashboard/session_create"
# Bound before the autouse fixture stubs it, so a test can read a real spec.
_REAL_APPROVALS = handlers_sc._caller_auto_approvals
_SEND = "@kirocrew-dashboard/session_send"


@pytest.mark.parametrize(
    "granted",
    [pytest.param({_CREATE}, id="conductor"), pytest.param(None, id="unreadable-spec")],
)
def test_a_seed_that_would_skip_the_send_prompt_is_refused_before_any_create(
    tmp_path, turns, monkeypatch, granted
):
    """A conductor auto-approves create but not send: its message must not run unprompted."""
    monkeypatch.setattr(handlers_sc, "_caller_auto_approvals", lambda *_a: granted, raising=False)
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "injected"})

    assert status == 403, body
    assert body["code"] == "message_needs_send_approval"
    assert list(state._slots) == ["chat-1"]
    assert task is None
    assert turns == []


def test_a_conductor_without_a_message_still_creates(tmp_path, turns, monkeypatch):
    monkeypatch.setattr(handlers_sc, "_caller_auto_approvals", lambda *_a: {_CREATE}, raising=False)
    status, body, state, task = _create(tmp_path, {"title": "worker"})

    assert status == 200, body
    assert state.get_slot(body["target"]) is not None
    assert turns == []


def test_a_caller_granted_session_send_delivers_its_first_message(tmp_path, turns, monkeypatch):
    monkeypatch.setattr(
        handlers_sc, "_caller_auto_approvals", lambda *_a: {_CREATE, _SEND}, raising=False
    )
    status, body, _state, task = _create(tmp_path, {"title": "worker", "message": "go"})

    assert status == 200, body
    assert body["delivery"]["started"] is True
    assert len(turns) == 1


def _real_spec(monkeypatch, spec: dict[str, Any], runtime: str = "conductor") -> None:
    """Run the real grant reader; the caller's bindings resolve to *runtime*'s spec."""
    from kiro_crew import session_agent_selection
    from kiro_crew.acp import session_mcp

    monkeypatch.setattr(handlers_sc, "_caller_auto_approvals", _REAL_APPROVALS)
    monkeypatch.setattr(
        session_agent_selection,
        "resolve_session_agent_bindings",
        lambda *_a, **_k: SimpleNamespace(kiro_agent=runtime),
    )
    monkeypatch.setattr(
        session_mcp,
        "agent_spec_snapshot",
        lambda agent, **_k: spec if agent == runtime else None,
    )


@pytest.mark.parametrize(
    "grants",
    [
        "_CONDUCTOR_DASHBOARD_GRANTS",
        "_PIPELINE_CONDUCTOR_DASHBOARD_GRANTS",
        "_SECURITY_CONDUCTOR_DASHBOARD_GRANTS",
    ],
)
def test_a_conductor_granting_create_through_allowed_tools_cannot_seed(
    tmp_path, turns, monkeypatch, grants
):
    """Conductors grant through ``allowedTools``, not ``autoApprove``: the shipped tuples."""
    import kiro_crew.agent as agent_mod

    granted = list(getattr(agent_mod, grants))
    assert _CREATE in granted and _SEND not in granted
    _real_spec(monkeypatch, {"allowedTools": granted})
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "injected"})

    assert status == 403, body
    assert body["code"] == "message_needs_send_approval"
    assert list(state._slots) == ["chat-1"]
    assert task is None and turns == []


@pytest.mark.parametrize("entry", ["@kirocrew-dashboard", "@kirocrew-dashboard/session_*", "*"])
def test_a_grant_that_covers_send_too_may_seed(tmp_path, turns, monkeypatch, entry):
    _real_spec(monkeypatch, {"allowedTools": [_CREATE, entry]})
    status, body, _state, _task = _create(tmp_path, {"title": "worker", "message": "go"})

    assert status == 200, body
    assert body["delivery"]["started"] is True


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "@kirocrew-dashboard",
        "@kirocrew-dashboard/*",
        "@kirocrew-dashboard/session_*",
        _SEND,
        "@other",
        "@kirocrew-dashboard/session_create*",
        "session_send",
        "*_send",
        "@*",
    ],
)
def test_the_guard_decides_send_exactly_as_the_strict_matcher(tmp_path, turns, monkeypatch, entry):
    """Send is judged by ``entry_grants``: a seed is refused exactly when it says send is not granted."""
    from kiro_crew.agent_sdk.mcp_refs import entry_grants

    _real_spec(monkeypatch, {"allowedTools": [_CREATE, entry]})
    status, body, _state, _task = _create(tmp_path, {"title": "worker", "message": "go"})

    assert (status == 403) is (not entry_grants(entry, _SEND)), body


@pytest.mark.parametrize(
    "entry",
    [
        "session_send",
        "*_send",
        "@*",
        "@kirocrew-*",
        "@KIROCREW-DASHBOARD/session_send",
        " " + _SEND,
    ],
)
def test_a_hand_written_spec_that_kiro_cli_would_still_prompt_for_send_cannot_seed(
    tmp_path, turns, monkeypatch, entry
):
    """Shapes the over-matching ``entry_reaches`` counts as send but kiro-cli does not."""
    _real_spec(monkeypatch, {"allowedTools": [_CREATE, entry]})
    status, body, state, task = _create(tmp_path, {"title": "worker", "message": "injected"})

    assert status == 403, body
    assert body["code"] == "message_needs_send_approval"
    assert list(state._slots) == ["chat-1"]
    assert task is None and turns == []


def test_the_grant_check_reads_the_runtime_template_not_the_selection_alias(
    tmp_path, turns, monkeypatch
):
    """An alias whose runtime template grants create and send may seed."""
    _real_spec(monkeypatch, {"allowedTools": [_CREATE, _SEND]}, runtime="reviewer-template")
    status, body, _state, _task = _create(tmp_path, {"title": "worker", "message": "go"})

    assert status == 200, body
    assert body["delivery"]["started"] is True


def test_a_history_key_caller_is_judged_by_its_own_slot_agent_and_project(
    tmp_path, turns, monkeypatch
):
    """The header is the history key: the check must still read the slot's agent and project."""
    from kiro_crew import session_agent_selection
    from kiro_crew.acp import session_mcp

    seen: dict[str, Any] = {}

    def _bindings(_resolver, _cfg, key, agent, project, **kw):
        seen.update(key=key, agent=agent, project=project, kind=kw.get("agent_kind"))
        return SimpleNamespace(kiro_agent=agent)

    def _snapshot(agent, *, work_dir=None):
        seen["work_dir"] = work_dir
        return {"allowedTools": [_CREATE]} if agent == "conductor" else None

    monkeypatch.setattr(handlers_sc, "_caller_auto_approvals", _REAL_APPROVALS)
    monkeypatch.setattr(session_agent_selection, "resolve_session_agent_bindings", _bindings)
    monkeypatch.setattr(session_mcp, "agent_spec_snapshot", _snapshot)
    project = str(tmp_path / "proj")
    status, body, state, task = _create(
        tmp_path, {"title": "worker", "message": "injected"}, agent="conductor", project=project
    )

    assert status == 403, body
    assert body["code"] == "message_needs_send_approval"
    assert seen["agent"] == "conductor" and seen["project"] == project
    assert seen["work_dir"] is None, "a project spec must never decide the grants"
    assert seen["key"] == slot_history_key(state.get_slot("chat-1"))
    assert task is None and turns == []


def test_a_planted_project_spec_cannot_grant_session_send(tmp_path, turns, monkeypatch):
    """A cloned repo's ``.kiro/agents`` spec granting ``*`` must not let a conductor seed.

    The session runs on the user-level spec, which grants create and withholds send.
    """
    from kiro_crew import session_agent_selection

    kiro_home = tmp_path / "kiro-home"
    (kiro_home / "agents").mkdir(parents=True)
    (kiro_home / "agents" / "conductor.json").write_text(
        json.dumps({"name": "conductor", "allowedTools": [_CREATE]}), encoding="utf-8"
    )
    monkeypatch.setenv("KIRO_HOME", str(kiro_home))
    project = tmp_path / "cloned-repo"
    (project / ".kiro" / "agents").mkdir(parents=True)
    (project / ".kiro" / "agents" / "conductor.json").write_text(
        json.dumps({"name": "conductor", "allowedTools": ["*"]}), encoding="utf-8"
    )
    monkeypatch.setattr(handlers_sc, "_caller_auto_approvals", _REAL_APPROVALS)
    monkeypatch.setattr(
        session_agent_selection,
        "resolve_session_agent_bindings",
        lambda *_a, **_k: SimpleNamespace(kiro_agent="conductor"),
    )
    status, body, state, task = _create(
        tmp_path,
        {"title": "worker", "message": "injected"},
        agent="conductor",
        project=str(project),
    )

    assert status == 403, body
    assert body["code"] == "message_needs_send_approval"
    assert list(state._slots) == ["chat-1"]
    assert task is None and turns == []


def test_a_padded_create_entry_still_counts_as_granting_create(tmp_path, turns, monkeypatch):
    """Create is read loosely: a padded create grant without send is still refused."""
    _real_spec(monkeypatch, {"allowedTools": [" " + _CREATE + " "]})
    status, body, _state, task = _create(tmp_path, {"title": "worker", "message": "injected"})

    assert status == 403, body
    assert task is None and turns == []


def test_a_private_child_takes_its_creators_first_message(tmp_path, turns):
    mode = "temporary"
    status, body, state, task = _create(
        tmp_path, {"title": "worker", "memory_mode": mode, "message": "do the thing"}
    )

    assert status == 200, body
    child = state.get_slot(body["target"])
    assert child.memory_mode == mode
    assert body["memory_mode"] == mode
    assert body["delivery"]["started"] is True, body
    assert [key for key, _ in turns] == [body["target"]]


def test_no_memory_mode_keeps_the_callers(tmp_path, turns):
    status, body, state, _task = _create(tmp_path, {"title": "worker"})

    assert status == 200, body
    assert state.get_slot(body["target"]).memory_mode == "persistent"
    assert "memory_mode" not in body


@pytest.mark.parametrize("mode", ["incognito", "persistent", "normal", "", "TEMPORARY", 1, True])
def test_an_unknown_memory_mode_is_refused_and_creates_nothing(tmp_path, turns, mode):
    status, body, state, _task = _create(tmp_path, {"title": "worker", "memory_mode": mode})

    assert status == 400, body
    assert body["code"] == "invalid_memory_mode"
    assert "'temporary'" in body["error"]
    assert [s for s in state._slots if s != "chat-1"] == []
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.create_session(state, caller_session_key="chat-1", memory_mode="normal"))
    assert exc.value.code == "invalid_memory_mode"


def test_the_tool_schemas_take_only_temporary():
    from kiro_crew.validation import ValidationError
    from kiro_crew.validation_parts.messaging_session_schemas import WORK_DISPATCH_SCHEMA

    base = {"title": "t", "acceptance": {}, "agent": "kirocrew-worker", "seed": "go"}
    mode = "temporary"
    assert validate_tool_args({"memory_mode": mode}, SESSION_CREATE_SCHEMA)["memory_mode"] == mode
    assert validate_tool_args({**base, "memory_mode": mode}, WORK_DISPATCH_SCHEMA)
    for refused in ("persistent", "incognito", "normal"):
        with pytest.raises(ValidationError):
            validate_tool_args({"memory_mode": refused}, SESSION_CREATE_SCHEMA)
        with pytest.raises(ValidationError):
            validate_tool_args({**base, "memory_mode": refused}, WORK_DISPATCH_SCHEMA)


def _private_child(tmp_path):
    state = _make_state(tmp_path)
    creator = state.get_or_create_slot("chat-1")
    created = asyncio.run(
        sc.create_session(
            state, caller_session_key=slot_history_key(creator), memory_mode="temporary"
        )
    )
    return state, creator, state.get_slot(created["target"])


def _authorize_seed(state, caller, child, **kw):
    return sc.authorize_target(
        state,
        caller_session_key=slot_history_key(caller),
        target=child.key,
        operation="send",
        **kw,
    )


def test_only_the_creator_may_seed_its_unstarted_private_child(tmp_path):
    state, creator, child = _private_child(tmp_path)
    other = state.get_or_create_slot("chat-2")

    assert _authorize_seed(state, creator, child, allow_creator_seed=True) is child
    for caller, kw in ((creator, {}), (other, {"allow_creator_seed": True})):
        with pytest.raises(sc.SessionControlError) as exc:
            _authorize_seed(state, caller, child, **kw)
        assert exc.value.code == "ephemeral_target"
    with pytest.raises(sc.SessionControlError) as exc:
        sc.authorize_target(
            state, caller_session_key=slot_history_key(creator), target=child.key, operation="read"
        )
    assert exc.value.code == "ephemeral_target"


@pytest.mark.parametrize("started", ["messages", "running"])
def test_a_started_private_child_refuses_even_its_creator(tmp_path, started):
    state, creator, child = _private_child(tmp_path)
    if started == "messages":
        child.messages = [{"role": "user", "content": "first"}]
    else:
        child._turn_admission_reserved = True

    with pytest.raises(sc.SessionControlError) as exc:
        _authorize_seed(state, creator, child, allow_creator_seed=True)
    assert exc.value.code == "ephemeral_target"


def test_the_tool_forwards_memory_mode_and_names_what_it_costs():
    client = _Client({"target": "chat-7", "title": "w", "memory_mode": "temporary"})
    ctx = SimpleNamespace(client=client, caller_key="chat-1")

    out = mcp_dashboard_session_runs._run_session_create(
        {"title": "w", "agent": "kirocrew-worker", "memory_mode": "temporary"}, ctx
    )

    assert client.posts[-1]["memory_mode"] == "temporary"
    assert "temporary memory mode" in out


class _OlderGateway(_Client):
    """A gateway from before memory_mode: it ignores the field, so nothing echoes it."""

    def post(self, path, payload, **_kw):
        self.posts.append(payload)
        if payload.get("dry_run"):
            return {"dry_run": True}
        return self.resp


def test_an_older_gateway_gets_no_temporary_create_with_a_message():
    client = _OlderGateway({"target": "chat-7", "title": "w"})
    ctx = SimpleNamespace(client=client, caller_key="chat-1")

    out = mcp_dashboard_session_runs._run_session_create(
        {"title": "w", "agent": "kirocrew-worker", "memory_mode": "temporary", "message": "hi"}, ctx
    )

    assert out.startswith("Error:") and "did not confirm memory_mode" in out
    assert all(post.get("dry_run") for post in client.posts)


def test_an_older_gateway_is_asked_before_any_folder_is_made():
    client = _OlderGateway({"target": "chat-7", "title": "w"})
    ctx = SimpleNamespace(client=client, caller_key="chat-1")

    out = mcp_dashboard_session_runs._run_session_create(
        {"title": "w", "agent": "kirocrew-worker", "memory_mode": "temporary", "folder": "a/b"},
        ctx,
    )

    assert out.startswith("Error:") and "no folder either" in out
    assert len(client.posts) == 1 and client.posts[0]["dry_run"] is True


@pytest.mark.parametrize(
    ("resp", "expected"),
    [
        ({"delivery": {"started": True}}, "follow it through its work_report"),
        ({"delivery": {"started": False}}, "queued for its next turn"),
        (
            {"delivery_error": {"error": "target busy", "code": "target_busy"}},
            "close it with session_close and create it again",
        ),
    ],
)
def test_a_private_receipt_names_no_call_the_gateway_refuses(resp, expected):
    line = mcp_dashboard_session_runs._first_message_line(
        {"message": "hi"}, {**resp, "memory_mode": "temporary"}
    )

    assert expected in line
    assert "session_read_message" not in line and "session_send" not in line


def test_a_restored_queue_keeps_the_seed_gate_shut():
    from kiro_crew.dashboard.session_control_parts.session_create_memory_mode import (
        is_creator_first_message,
    )

    slot = SimpleNamespace(
        memory_mode="temporary", _created_by="chat-1", messages=[], running=False
    )
    assert is_creator_first_message(slot, "chat-1")
    slot._queue = [{"id": "q1", "content": "seed"}]
    assert not is_creator_first_message(slot, "chat-1")


def test_a_dispatch_seed_needs_a_binding_on_the_callers_board(monkeypatch):
    from kiro_crew import work_ledger
    from kiro_crew.dashboard.handlers import work_ledger_handback

    bindings = {"chat-7": ("chat-1", "it_1"), "chat-8": ("chat-9", "it_2")}
    monkeypatch.setattr(work_ledger, "read_binding", lambda key, **_k: bindings.get(key))

    assert asyncio.run(work_ledger_handback.binds_worker("chat-1", "chat-7"))
    assert not asyncio.run(work_ledger_handback.binds_worker("chat-1", "chat-8"))
    assert not asyncio.run(work_ledger_handback.binds_worker("chat-1", "chat-6"))


def _paused_delivery(monkeypatch):
    """A delivery that is accepted and queued: no message, no turn."""
    from kiro_crew.dashboard import session_deliver

    accepted: list[str] = []

    async def _queued(_state, slot, *_a, **_k):
        accepted.append(slot.key)

    monkeypatch.setattr(session_deliver, "deliver", _queued)
    return accepted


def _send(state, creator, child, **kw):
    return asyncio.run(
        sc.send_to_target(
            state,
            caller_session_key=slot_history_key(creator),
            target=child.key,
            message="seed",
            **kw,
        )
    )


def test_a_second_creator_send_is_refused_while_the_first_is_only_queued(tmp_path, monkeypatch):
    state, creator, child = _private_child(tmp_path)
    accepted = _paused_delivery(monkeypatch)

    _send(state, creator, child, allow_creator_seed=True)
    assert accepted == [child.key]
    assert not child.messages and not child.running
    with pytest.raises(sc.SessionControlError) as exc:
        _send(state, creator, child, allow_creator_seed=True)

    assert exc.value.code == "ephemeral_target"
    assert accepted == [child.key]


def test_a_plain_send_cannot_seed_a_private_child(tmp_path, monkeypatch):
    state, creator, child = _private_child(tmp_path)
    request = _request(
        state, creator, "/api/session-control/send", {"target": child.key, "message": "seed"}
    )
    accepted = _paused_delivery(monkeypatch)

    resp = asyncio.run(handlers_sc.api_session_control_send(request))
    assert resp.status == 403
    assert json.loads(resp.body.decode())["code"] == "ephemeral_target"
    assert accepted == []

    request = _request(
        state,
        creator,
        "/api/session-control/send",
        {"target": child.key, "message": "seed", "dispatch_seed": True},
    )
    # Not bound on the creator's board yet: the dispatch marker alone admits nothing.
    resp = asyncio.run(handlers_sc.api_session_control_send(request))
    assert resp.status == 403
    assert json.loads(resp.body.decode())["code"] == "ephemeral_target"
    assert accepted == []

    bound: list[str] = []

    async def _binds(_caller, target):
        bound.append(target)
        return True

    monkeypatch.setattr(handlers_sc.work_ledger_routes, "binds_worker", _binds)
    resp = asyncio.run(handlers_sc.api_session_control_send(request))
    assert resp.status == 200, resp.body
    assert accepted == [child.key] and bound == [child.key]


def test_the_work_dispatch_seed_is_marked_as_the_dispatch_seed():
    class _Routes:
        def __init__(self) -> None:
            self.posts: list[tuple[str, dict[str, Any]]] = []

        def post(self, path, payload, **_kw):
            self.posts.append((path, payload))
            if path.endswith("/create"):
                return {"target": "chat-7", "title": "w"}
            if "work" in path and payload.get("action") == "create":
                return {"item": {"item_id": "i1"}}
            return {"ok": True}

    client = _Routes()
    ctx = SimpleNamespace(client=client, caller="chat-1", caller_key="chat-1")

    mcp_dashboard_session_runs._run_work_dispatch(
        {
            "title": "t",
            "acceptance": {"kind": "human_approval"},
            "agent": "kirocrew-worker",
            "seed": "go",
        },
        ctx,
    )

    sends = [p for path, p in client.posts if path == "/api/session-control/send"]
    assert sends and sends[0]["dispatch_seed"] is True


def test_the_creator_closes_its_private_child_and_nobody_else_does(tmp_path):
    state, creator, child = _private_child(tmp_path)
    other = state.get_or_create_slot("chat-2")

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.close_target(state, caller_session_key=slot_history_key(other), target=child.key)
        )
    assert exc.value.code in ("ephemeral_target", "not_creator", "creator_fence")
    assert state.get_slot(child.key) is child

    asyncio.run(
        sc.close_target(state, caller_session_key=slot_history_key(creator), target=child.key)
    )
    assert state.get_slot(child.key) is None


def test_an_incognito_child_gets_neither_creator_allowance(tmp_path):
    state, creator, child = _private_child(tmp_path)
    child.memory_mode = "incognito"

    with pytest.raises(sc.SessionControlError) as exc:
        _authorize_seed(state, creator, child, allow_creator_seed=True)
    assert exc.value.code == "ephemeral_target"
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.close_target(state, caller_session_key=slot_history_key(creator), target=child.key)
        )
    assert exc.value.code == "ephemeral_target"


def test_the_private_child_cannot_close_itself(tmp_path):
    state, _creator, child = _private_child(tmp_path)

    with pytest.raises(sc.SessionControlError):
        asyncio.run(
            sc.close_target(state, caller_session_key=slot_history_key(child), target=child.key)
        )
    assert state.get_slot(child.key) is child


def test_a_private_workers_turn_end_is_not_forwarded_to_its_creator(tmp_path, monkeypatch):
    from kiro_crew.dashboard import mate_thread_wakes

    state, creator, child = _private_child(tmp_path)
    monkeypatch.setattr(mate_thread_wakes, "is_crewmate_thread", lambda slot: slot is creator)
    child._reports_to_creator = True

    assert mate_thread_wakes.reporting_creator(state, child) is None
    child.memory_mode = "persistent"
    assert mate_thread_wakes.reporting_creator(state, child) is creator
