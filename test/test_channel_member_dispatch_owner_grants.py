"""Work a channel member's turn dispatches gets none of the owner's grants.

Telegram, Discord, Webex and Teams admit an allow-list wider than the owner, and
decide per turn whether the sender gets the owner's YOLO grant, the room's Trust and
``hooks.auto_approve_subagent_spawn`` (``test_nonowner_auto_approve_denied.py`` pins
that for the turn's own tool calls). Each case here drives the real dispatcher over a
scripted turn and, while that turn runs, posts the real ``/api/spawn`` (or continue,
steer, Task Runner start) route as the turn's own internal caller would, against a
real ``SubagentManager`` whose runs never start a process. What is observed is the
product's answer: whether admission started the child with no prompt (and through
which rung), the policy the child's tool calls inherit (``resolve_parent_policy``)
and the gateway approver's answer for a prompt the run raises.

The owner's turns, the ``channel:`` agent refusal, ``agent.approval_mode``'s global
fallback, ``hooks.auto_approve_subagent_tools``, Slack and Feishu are controls: they
behave the same before and after the change.
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401
from telegram_helpers import FakeProvider, _dispatcher
from test_chat_yolo import home  # noqa: F401 - the chat YOLO's isolated home

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.config import live
from kiro_crew.messaging.session_trust import add_trusted_session, clear_trusted_sessions
from kiro_crew.safety_override import safety_override
from kiro_crew.subagent_manager import turn_session
from kiro_crew.telegram.transport import TelegramInboundMessage
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

OWNER_ID = 1001
MEMBER_ID = 1002
FORUM_CHAT = -1001
TOPIC = "42"
EXPECTED_TOPIC_KEY = "telegram:kirocrew:forum:-1001:42"


@pytest.fixture(autouse=True)
def _no_grant_left_behind() -> Any:
    yield
    if safety_override().is_active():
        safety_override().deactivate("test")
    clear_trusted_sessions()
    live.reset_for_tests()


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


# ── the dashboard side: a real manager whose runs never start ──────────────


class _Req(dict):
    """The parts of an aiohttp request the spawn and task routes read."""

    def __init__(self, state: Any, body: Any, session_key: str, agent_id: str = "") -> None:
        super().__init__()
        self.app = {"state": state}
        self.match_info = {"agent_id": agent_id}
        self.query: dict[str, str] = {}
        self.headers = {"X-Session-Key": session_key}
        self.body_exists = True
        self.can_read_body = True
        self.content_length = len(json.dumps(body))
        self.content_type = "application/json"
        self.charset = None
        self._body = body
        # The gateway's own loopback caller, as ``mcp_tools.spawn`` posts: the internal
        # secret, and the agent socket's peer attestation of the session it names.
        self["internal_auth"] = True
        self["peer_verified"] = True

    async def json(self) -> Any:
        return self._body

    async def read(self) -> bytes:
        return json.dumps(self._body).encode()

    async def text(self) -> str:
        return json.dumps(self._body)


class _Room:
    """The policy store the channel's Trust button and the manager share.

    The gateway hands one ``SessionManager`` to both: the Trust button writes the
    session's approval policy through it (``add_trusted_session``) and the manager's
    ``parent_trusted`` rung and ``resolve_parent_policy`` read it back.
    """

    def __init__(self) -> None:
        self.policies: dict[str, str] = {}

    def set_approval_policy(self, key: str, policy: str) -> None:
        self.policies[key] = policy

    def get_approval_policy(self, key: str, **_kw: Any) -> str:
        return self.policies.get(key, "")


def _manager_sessions(sessions: Any, room: _Room, *, parent_alive: bool = True) -> Any:
    """*sessions* (the dashboard state's) answering the room's policy, as one store."""
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_approval_policy = MagicMock(side_effect=room.get_approval_policy)
    sessions.set_approval_policy = MagicMock(side_effect=room.set_approval_policy)
    sessions.approval_revocation = MagicMock(return_value=0)
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.has_session = MagicMock(return_value=parent_alive)
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions._sessions = {}
    return sessions


def _manager(
    state: Any,
    room: _Room,
    *,
    spawn_hook: bool = False,
    tools_hook: bool = False,
    approve_spawn: bool = True,
    global_mode: str = "interactive",
    parent_alive: bool = True,
    max_concurrent: int = 4,
    on_tool_approval: Any = None,
) -> Any:
    """A real ``SubagentManager`` over *room*, wired as the gateway wires it."""
    from kiro_crew.subagent import SubagentManager

    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = spawn_hook
    ctx.hooks.auto_approve_subagent_tools = tools_hook
    mgr = SubagentManager(
        sessions=_manager_sessions(state.sessions, room, parent_alive=parent_alive),
        ctx_builder=ctx,
        on_spawn_approval=AsyncMock(return_value=approve_spawn),
        is_yolo=lambda: safety_override().is_active(),
        max_concurrent=max_concurrent,
        on_tool_approval=on_tool_approval,
    )
    mgr._global_approval_mode = global_mode
    # Nothing starts a process: a started run is a recorded call.
    mgr._run = AsyncMock()  # type: ignore[method-assign]
    real_ask = mgr._spawn_with_approval
    mgr.test_asked = []  # type: ignore[attr-defined]

    async def _ask(info: Any, held: Any = ()) -> Any:
        mgr.test_asked.append(info.id)  # type: ignore[attr-defined]
        return await real_ask(info, held)

    mgr._spawn_with_approval = _ask  # type: ignore[method-assign]
    state.subagents = mgr
    return mgr


def _dashboard_state(tmp_path: Any) -> Any:
    """A real ``DashboardState`` (mocked services), as the spawn route tests build it."""
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path)
    state.task_runner = None
    return state


async def _post_spawn(state: Any, session_key: str, **body: Any) -> Any:
    """``POST /api/spawn`` as the turn's own ``spawn_run`` posts it."""
    from kiro_crew.dashboard.handlers.messaging import api_spawn

    payload = {"task": "look into it", "parent_session": session_key, **body}
    with patch("kiro_crew.subagent._validate_agent", lambda agent, cwd="": (agent, "", "")):
        resp = await api_spawn(_Req(state, payload, session_key))
    return resp


def _started_unasked(mgr: Any, run_id: str) -> bool:
    """Whether admission started *run_id* with nobody asked (a person approves the rest)."""
    started = any(call.args and call.args[0].id == run_id for call in mgr._run.call_args_list)
    return started and run_id not in mgr.test_asked


async def _settle(mgr: Any, run_id: str = "") -> None:
    """Let *run_id* register (the durable pump may start it a beat later) and every
    admission task the spawn scheduled finish (a prompt answers at once)."""
    if run_id:

        def _registered() -> bool:
            if mgr.get(run_id) is not None:
                return True
            mgr._drain_queue()
            return False

        await async_wait_until(_registered, describe=lambda: f"run {run_id} never registered")
    for task in list(mgr._tasks.values()):
        if not task.done():
            await finished(asyncio.shield(task), "the spawn's admission task")


def _outcomes(audit: Any) -> list[tuple[str, str]]:
    rows = []
    for call in audit.return_value.log_tool_invocation.call_args_list:
        meta = call.kwargs.get("metadata") or {}
        rows.append((call.kwargs.get("outcome", ""), meta.get("reason", "")))
    return rows


# ── the channel side: a real Telegram dispatcher over a scripted turn ──────


class _TurnProvider(FakeProvider):
    """A turn that runs *during* (the model's tool call reaching the gateway) once."""

    # What the Discord pipeline reads off a session's provider, as its own double has.
    cwd = os.getcwd()
    work_scratch_dir = None
    sandbox_mode = None

    def __init__(self, during: Any) -> None:
        super().__init__()
        self._during = during
        self.result: Any = None
        self.raised: BaseException | None = None

    async def stream(self, message: str, **_kw: Any) -> Any:
        try:
            self.result = await self._during()
        except Exception as exc:  # noqa: BLE001 -- re-raised by the test, not the engine
            self.raised = exc
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


class _Topic:
    """The Telegram forum Topic both people write in: one real dispatcher."""

    def __init__(self, room: _Room | None = None) -> None:
        d, _cli, sess = _dispatcher(
            {OWNER_ID, MEMBER_ID}, allow_forum=True, allowed_forum_chat_ids=[FORUM_CHAT]
        )
        d._live_cfg().telegram.owner_user_id = OWNER_ID
        d.approval_mode = "interactive"
        if room is not None:
            sess.set_approval_policy = room.set_approval_policy  # type: ignore[method-assign]
        self.d, self.sess = d, sess
        self._provider: _TurnProvider | None = None
        self.key = ""
        real_get = sess.get_or_create

        async def _get(key: str, **kw: Any) -> Any:
            _p, is_new, resumed = await real_get(key, **kw)
            self.key = key
            return self._provider, is_new, resumed

        sess.get_or_create = _get  # type: ignore[method-assign]

    async def message(self, sender: int, during: Any) -> tuple[str, Any]:
        """One Topic message from *sender*; *during(session_key)* runs inside its turn.

        Returns the session key the engine used and what *during* returned.
        """

        async def _run() -> Any:
            return await during(self.key)

        provider = self._provider = _TurnProvider(_run)
        msg = TelegramInboundMessage(
            channel_type="telegram",
            user_id=str(sender),
            conversation_id=str(FORUM_CHAT),
            text="please dig in",
            chat_type="supergroup",
            thread_id=TOPIC,
            message_id=1,
        )
        await self.d.handle_message(msg)
        if provider.raised is not None:
            raise provider.raised
        return self.key, provider.result


def _telegram_turn(sender: int, during: Any, *, room: _Room | None = None) -> tuple[str, Any]:
    """:meth:`_Topic.message` on a Topic of its own, on a loop of its own."""
    return asyncio.run(_Topic(room).message(sender, during))


def _arm(grant: str, room: _Room, key: str) -> None:
    """Arm the owner's *grant*: ``/yolo``, the room's Trust button, or the spawn hook."""
    if grant == "yolo":
        safety_override().activate("test")
    if grant == "trust":
        # The Trust button's own write, through the session manager the dispatcher holds.
        add_trusted_session(key, room)


async def _spawn_observed(state: Any, mgr: Any, key: str, **spawn_body: Any) -> dict[str, Any]:
    """Post ``spawn_run`` as *key*'s turn does; what admission and the policy did."""
    with patch("kiro_crew.subagent.sel") as audit:
        resp = await _post_spawn(state, key, **spawn_body)
        assert resp.status == 200, resp.text
        run_id = json.loads(resp.text)["id"]
        await _settle(mgr, run_id)
    info = mgr.get(run_id)
    policy, _ask_key = await turn_session.resolve_parent_policy(mgr._run_events, info)
    return {
        "key": key,
        "id": run_id,
        "asked": run_id in mgr.test_asked,
        "unasked": _started_unasked(mgr, run_id),
        "outcomes": _outcomes(audit),
        "policy": policy,
        "marked": getattr(info, "_owner_grants_withheld", None),
    }


def _spawn_from_telegram(
    tmp_path: Any, sender: int, grant: str, **spawn_body: Any
) -> dict[str, Any]:
    """A ``spawn_run`` from *sender*'s Topic turn under *grant*; what the product did."""
    room = _Room()
    _arm(grant, room, EXPECTED_TOPIC_KEY)

    async def _during(key: str) -> dict[str, Any]:
        state = _dashboard_state(tmp_path)
        mgr = _manager(state, room, spawn_hook=grant == "hook")
        return await _spawn_observed(state, mgr, key, **spawn_body)

    key, result = _telegram_turn(sender, _during, room=room)
    assert key == EXPECTED_TOPIC_KEY
    return result


def _verdict(out: dict[str, Any]) -> tuple[bool, bool, str]:
    """(started with nobody asked, asked a person, the child's inherited policy)."""
    return out["unasked"], out["asked"], out["policy"]


#: What a member's spawn gets with the change: a person is asked, no "auto" is inherited.
ASKED_NO_AUTO = (False, True, "")
#: What the owner's spawn gets under YOLO or Trust: started with no prompt, "auto".
UNASKED_AUTO = (True, False, "auto")


# ── P1: Telegram spawn_run ──────────────────────────────────────────────────


@pytest.mark.parametrize("grant", ["yolo", "trust", "hook"])
def test_a_members_spawn_asks_and_inherits_no_auto(tmp_path: Any, grant: str) -> None:
    """T1-T3: under YOLO, the room's Trust or the spawn hook, a member's child asks."""
    out = _spawn_from_telegram(tmp_path, MEMBER_ID, grant)
    assert _verdict(out) == ASKED_NO_AUTO, f"admission rows: {out['outcomes']}"


@pytest.mark.parametrize("grant", ["yolo", "trust"])
def test_the_owners_spawn_still_starts_unasked_with_auto(tmp_path: Any, grant: str) -> None:
    """T4: the owner's own turn keeps every grant."""
    out = _spawn_from_telegram(tmp_path, OWNER_ID, grant)
    assert _verdict(out) == UNASKED_AUTO, f"admission rows: {out['outcomes']}"


def test_the_owners_spawn_under_the_spawn_hook_still_starts_unasked(tmp_path: Any) -> None:
    """T4: the spawn hook starts the owner's child; it grants no tool policy by itself."""
    out = _spawn_from_telegram(tmp_path, OWNER_ID, "hook")
    assert _verdict(out) == (True, False, "")
    assert ("auto_approved_spawn", "tool_calls_gated") in out["outcomes"]


def test_a_channel_agent_is_still_refused_spawn_run() -> None:
    """T5: a ``channel:`` agent's dispatch verb is refused before anything is posted."""
    from kiro_crew import mcp_core

    posted: list[str] = []
    with (
        patch.object(
            mcp_core, "require_strict_session_key", lambda *a, **k: ("channel:C1:agent-1", "")
        ),
        patch.object(mcp_core, "_post", side_effect=lambda path, body: posted.append(path) or {}),
        patch.object(mcp_core, "sel", MagicMock()),
    ):
        text = mcp_core._call_tool("spawn_run", {"task": "look into it"})
    assert "spawn_run is not available to channel agents" in text
    assert posted == []


# ── P1: the shared pipeline (Discord, Webex, Teams) ─────────────────────────


def _discord_turn(sender_is_owner: bool, during: Any) -> tuple[str, Any]:
    from discord_helpers import _inbound
    from test_discord_owner_approvals import GUEST, OWNER, _owned_dispatcher

    d, _cli, sess = _owned_dispatcher()
    d.approval_mode = "interactive"
    return _shared_turn(
        d, sess, _inbound("please dig in", user_id=OWNER if sender_is_owner else GUEST), during
    )


def _teams_webex_turn(
    channel: str, sender_is_owner: bool, during: Any, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, Any]:
    from test_channel_session_trust_parity import _Renderer
    from test_nonowner_auto_approve_denied import OWNER, PEER, _build_shared_channel

    holder: dict[str, Any] = {}

    class _Late:
        """The provider the dispatcher is built with, answering through the real one."""

        def __getattr__(self, name: str) -> Any:
            return getattr(holder["p"], name)

    d, inbound, mod, renderer_attr = _build_shared_channel(
        channel, _Late(), OWNER if sender_is_owner else PEER
    )
    monkeypatch.setattr(mod, renderer_attr, lambda *a, **kw: _Renderer())
    return _shared_turn(d, d.sessions, inbound, during, holder=holder)


def _shared_turn(
    d: Any, sess: Any, inbound: Any, during: Any, *, holder: dict[str, Any] | None = None
) -> tuple[str, Any]:
    """Run *inbound* through dispatcher *d*; *during(session_key)* runs inside its turn."""
    seen: dict[str, str] = {}

    async def _run() -> Any:
        return await during(seen["key"])

    provider = _TurnProvider(_run)
    if holder is not None:
        holder["p"] = provider
    real_get = sess.get_or_create

    async def _get(key: str, **kw: Any) -> Any:
        _p, is_new, resumed = await real_get(key, **kw)
        seen["key"] = key
        return provider, is_new, resumed

    sess.get_or_create = _get
    asyncio.run(d.handle_message(inbound))
    if provider.raised is not None:
        raise provider.raised
    assert seen.get("key"), "the turn never reached the provider"
    return seen["key"], provider.result


@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
@pytest.mark.parametrize("channel", ["discord", "webex", "teams"])
def test_the_shared_pipeline_spawn_under_yolo_asks_only_for_a_member(
    tmp_path: Any, channel: str, owner: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T6: Discord, Webex and Teams decide per turn through ``honor_auto_approve``."""
    room = _Room()
    _arm("yolo", room, "")

    async def _during(key: str) -> dict[str, Any]:
        state = _dashboard_state(tmp_path)
        return await _spawn_observed(state, _manager(state, room), key)

    if channel == "discord":
        _key, out = _discord_turn(owner, _during)
    else:
        _key, out = _teams_webex_turn(channel, owner, _during, monkeypatch)
    expected = UNASKED_AUTO if owner else ASKED_NO_AUTO
    assert _verdict(out) == expected, f"{channel} admission rows: {out['outcomes']}"


@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_the_shared_pipeline_tells_its_driver_whose_turn_it_is(
    owner: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No mode confirms an AWS account and role on a member's turn: the driver reads it
    from ``owners_turn`` (``person_holds.left_to_person``)."""
    from kiro_crew.messaging import dispatch

    told: list[bool] = []

    class _Driver(dispatch.TurnDriver):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            told.append(self.owners_turn)

    async def _during(_key: str) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(dispatch, "TurnDriver", _Driver)
    _discord_turn(owner, _during)
    assert told == [owner]


# ── P1: task_run, and the gateway approver its steps ask ────────────────────


def _gateway_approver(source: str) -> tuple[Any, Any]:
    """The gateway's real ``_interactive_approval(source)`` and the dashboard it asks.

    The dashboard's prompt answers ``False``: an answer only a person's prompt gives.
    """
    from test_approval_threading import _make_gateway

    gateway = _make_gateway()
    gateway.slack = None
    gateway.dashboard_state.request_approval = AsyncMock(return_value=False)
    return gateway._interactive_approval(source), gateway.dashboard_state.request_approval


def _shell_event(request_id: str = "rq-step") -> Any:
    from kiro_crew.llm_helpers import LLMEvent

    return LLMEvent(kind="permission_request", request_id=request_id, title="shell: touch x")


def _task_runner(tmp_path: Any, state: Any) -> Any:
    """A real ``TaskRunner`` whose runs plan nothing, wired with the gateway's approver."""
    from kiro_crew.taskrunner import TaskRunner

    runner = TaskRunner(sessions=state.sessions, auto_test=False, work_dir=tmp_path / "work")
    runner.run = AsyncMock()  # type: ignore[method-assign]
    state.task_runner = runner
    return runner


async def _post_task_run(state: Any, session_key: str) -> Any:
    from kiro_crew.dashboard.handlers.taskrunner import api_taskrunner_start

    body = {"spec": "__inline__:# Fix it\n\n- touch x\n", "source": "mcp"}
    return await api_taskrunner_start(_Req(state, body, session_key))


async def _step_prompt(runner: Any, task_id: str) -> tuple[bool, int]:
    """One step of run *task_id* asks for a tool call: (the answer, prompts asked)."""
    from kiro_crew.task_models import Task

    approver, asked = _gateway_approver("taskrunner")
    runner._on_tool_approval = approver
    answers: list[bool] = []

    async def _step(**kw: Any) -> bool:
        answers.append(await kw["on_tool_approval"](_shell_event()))
        return True

    run = runner._runs[task_id]
    run.status = "running"
    task = Task(index=0, title="touch x", description="touch x")
    with patch("kiro_crew.taskrunner.execute_single_task", _step):
        await runner._execute_single_task(run, task, session_key=f"taskrunner:{task_id}:step-0")
    return answers[0], asked.await_count


@pytest.mark.usefixtures("task_runner_on")
@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_task_run_from_a_members_turn_keeps_yolo_off_its_steps(
    tmp_path: Any, owner: bool
) -> None:
    """T7: the run a member's ``task_run`` starts asks the owner at each step's tool call."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    runner = _task_runner(tmp_path, state)

    async def _during(key: str) -> str:
        resp = await _post_task_run(state, key)
        assert resp.status == 200, resp.text
        return json.loads(resp.text)["task_id"]

    _key, task_id = _telegram_turn(OWNER_ID if owner else MEMBER_ID, _during, room=room)
    marked = getattr(runner._runs[task_id], "owner_grants_withheld", None)
    answer, prompts = asyncio.run(_step_prompt(runner, task_id))
    if owner:
        assert (answer, prompts) == (True, 0), "the owner's run lost the YOLO answer"
    else:
        assert (answer, prompts, marked) == (False, 1, True), "YOLO answered a member's step"


# ── P2: what stays, and the paths a run reaches from a member's turn ────────


def test_the_global_approval_mode_still_gives_a_members_child_auto(tmp_path: Any) -> None:
    """T8: ``agent.approval_mode = "auto"`` with the parent session gone is not the
    owner's grant: a member's child under YOLO still runs auto."""
    room = _Room()
    _arm("yolo", room, "")

    async def _during(key: str) -> dict[str, Any]:
        state = _dashboard_state(tmp_path)
        mgr = _manager(state, room, global_mode="auto", parent_alive=False)
        return await _spawn_observed(state, mgr, key)

    _key, out = _telegram_turn(MEMBER_ID, _during, room=room)
    assert out["policy"] == "auto"


def test_auto_approve_subagent_tools_still_gives_a_members_child_auto(tmp_path: Any) -> None:
    """T9: once the owner approves a member's spawn, the operator's
    ``hooks.auto_approve_subagent_tools`` still runs its tools unasked."""
    room = _Room()
    _arm("yolo", room, "")

    async def _during(key: str) -> dict[str, Any]:
        state = _dashboard_state(tmp_path)
        mgr = _manager(state, room, tools_hook=True, approve_spawn=True)
        return await _spawn_observed(state, mgr, key)

    _key, out = _telegram_turn(MEMBER_ID, _during, room=room)
    assert out["policy"] == "auto"


async def _owner_child(state: Any, mgr: Any, key: str, **body: Any) -> str:
    """A child the owner's turn started on *key* (under the armed grant); its id."""
    out = await _spawn_observed(state, mgr, key, **body)
    assert _verdict(out)[0] is True, f"the owner's child was not started: {out['outcomes']}"
    return out["id"]


@pytest.mark.parametrize("grant", ["trust", "yolo"])
def test_a_member_continuing_the_owners_child_is_asked_and_gets_no_auto(
    tmp_path: Any, grant: str
) -> None:
    """T10: ``spawn_continue`` from a member's turn on a kept conversation the owner's
    turn started under Trust or YOLO: the continued run asks and inherits nothing."""
    from kiro_crew.dashboard.handlers.messaging import api_spawn_continue

    room = _Room()
    _arm(grant, room, EXPECTED_TOPIC_KEY)
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    state.sessions.resumable_sid = MagicMock(return_value="sid-1")
    state.sessions.conversation_provider = MagicMock(return_value="acp")
    first: dict[str, str] = {}

    async def _owner_turn(key: str) -> None:
        first["id"] = await _owner_child(state, mgr, key, keep=True)
        mgr.get(first["id"]).done = True

    async def _member_turn(key: str) -> dict[str, Any]:
        body = {"task": "and the rest", "parent_session": key}
        with patch("kiro_crew.subagent.sel") as audit:
            req = _Req(state, body, key, agent_id=first["id"])
            resp = await api_spawn_continue(req)
            assert resp.status == 200, resp.text
            run_id = json.loads(resp.text)["id"]
            await _settle(mgr, run_id)
        info = mgr.get(run_id)
        policy, _ask_key = await turn_session.resolve_parent_policy(mgr._run_events, info)
        return {
            "id": run_id,
            "asked": run_id in mgr.test_asked,
            "unasked": _started_unasked(mgr, run_id),
            "outcomes": _outcomes(audit),
            "policy": policy,
        }

    _telegram_turn(OWNER_ID, _owner_turn, room=room)
    _key, out = _telegram_turn(MEMBER_ID, _member_turn, room=room)
    assert _verdict(out) == ASKED_NO_AUTO, f"admission rows: {out['outcomes']}"


def test_a_marked_runs_own_spawn_marks_its_child(tmp_path: Any) -> None:
    """T11: a run a member's turn started posts its own ``spawn_run``
    (``subagent:<id>``): under YOLO its child asks too."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)

    async def _during(key: str) -> dict[str, Any]:
        return await _spawn_observed(state, mgr, key)

    _key, parent = _telegram_turn(MEMBER_ID, _during, room=room)
    child_key = f"subagent:{parent['id']}"
    out = asyncio.run(_spawn_observed(state, mgr, child_key))
    assert _verdict(out) == ASKED_NO_AUTO, f"admission rows: {out['outcomes']}"


def test_a_feishu_turn_still_passes_the_grants_on(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T13: Feishu admits no owner split, so its turn's spawn keeps YOLO."""
    import test_feishu_dispatch as feishu

    room = _Room()
    _arm("yolo", room, "")

    async def _during(key: str) -> dict[str, Any]:
        state = _dashboard_state(tmp_path)
        return await _spawn_observed(state, _manager(state, room), key)

    sessions = feishu.FakeSessions(None, has_session=True)
    d = feishu._dispatcher(sessions, feishu.FakeCtx(), feishu.FakeClient())
    key, out = _shared_turn(d, sessions, feishu._inbound("please dig in"), _during)
    assert key.startswith("feishu:")
    assert _verdict(out) == UNASKED_AUTO, f"admission rows: {out['outcomes']}"


def test_a_slack_session_still_passes_the_grants_on(tmp_path: Any) -> None:
    """T13: a ``spawn_run`` a Slack session posts keeps YOLO (Slack is unchanged)."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    out = asyncio.run(_spawn_observed(state, _manager(state, room), "slack:1700000000.000100"))
    assert _verdict(out) == UNASKED_AUTO, f"admission rows: {out['outcomes']}"


def test_a_queued_spawn_from_a_member_still_asks_when_it_drains(tmp_path: Any) -> None:
    """T14: a member's spawn that waits for capacity is asked when the queue drains."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room, max_concurrent=1)

    async def _owner_turn(key: str) -> str:
        return await _owner_child(state, mgr, key)

    async def _member_turn(key: str) -> str:
        from kiro_crew.dashboard.handlers.messaging import api_spawn

        body = {"task": "look into it", "parent_session": key}
        with patch("kiro_crew.subagent._validate_agent", lambda agent, cwd="": (agent, "", "")):
            resp = await api_spawn(_Req(state, body, key))
        assert resp.status == 200, resp.text
        return json.loads(resp.text)["id"]

    _telegram_turn(OWNER_ID, _owner_turn, room=room)
    _key, queued_id = _telegram_turn(MEMBER_ID, _member_turn, room=room)
    assert mgr.get(queued_id) is None or getattr(mgr.get(queued_id), "queued", False)

    async def _drain() -> None:
        # The owner's run ends: its slot is free for the queued spawn.
        mgr._running_count = 0

        def _admitted() -> bool:
            if queued_id in mgr.test_asked or _started(mgr, queued_id):
                return True
            mgr._drain_queue()
            return False

        await async_wait_until(_admitted, describe=lambda: f"asked: {mgr.test_asked}")
        await _settle(mgr)

    with patch("kiro_crew.subagent.sel") as audit:
        asyncio.run(_drain())
    unasked = _started_unasked(mgr, queued_id)
    assert (unasked, queued_id in mgr.test_asked) == (False, True), _outcomes(audit)


def _started(mgr: Any, run_id: str) -> bool:
    return any(call.args and call.args[0].id == run_id for call in mgr._run.call_args_list)


def test_a_members_steer_takes_the_owners_auto_from_the_steered_run(tmp_path: Any) -> None:
    """T10: a member's ``spawn_steer`` into a run the owner's turn started under YOLO:
    from its next tool call neither its inherited "auto" nor the approver's YOLO answers."""
    from kiro_crew.dashboard.handlers.messaging import api_spawn_steer
    from kiro_crew.hooks import ToolHookResult
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    approver, asked = _gateway_approver("subagent")
    mgr = _manager(state, room, on_tool_approval=approver)
    mgr._ctx_builder.hooks.on_tool_call = MagicMock(return_value=ToolHookResult.allow())
    topic = _Topic(room)
    child = MagicMock()
    child.steer = AsyncMock(return_value=True)
    child.approve_tool = AsyncMock()
    child.reject_tool = AsyncMock()
    child.context_usage_pct = lambda: 0.0
    child.context_window_tokens = lambda: 100000
    child.context_used_tokens = lambda: 0
    run: dict[str, Any] = {}

    async def _member_steers(key: str) -> int:
        body = {"message": "do it my way", "mode": "interrupt"}
        resp = await api_spawn_steer(_Req(state, body, key, agent_id=run["id"]))
        return resp.status

    async def _stream(*_a: Any, **_kw: Any) -> Any:
        yield LLMEvent(kind=EVENT_PERMISSION_REQUEST, request_id=1, title="shell: touch a")
        _key, run["steer"] = await topic.message(MEMBER_ID, _member_steers)
        yield LLMEvent(kind=EVENT_PERMISSION_REQUEST, request_id=2, title="shell: touch b")

    child.stream = MagicMock(side_effect=lambda *a, **kw: _stream())
    state.sessions.get_or_create = AsyncMock(return_value=(child, True, False))
    state.sessions.get_provider = MagicMock(return_value=child)

    async def _scenario() -> None:
        async def _owner_spawns(key: str) -> str:
            return await _owner_child(state, mgr, key)

        _key, run["id"] = await topic.message(OWNER_ID, _owner_spawns)
        info = mgr.get(run["id"])
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.update_state"),
        ):
            await finished(mgr._run_inner(info, f"subagent:{info.id}"), "the owner's child's run")

    asyncio.run(_scenario())
    approved = [c.args[0] for c in child.approve_tool.await_args_list]
    rejected = [c.args[0] for c in child.reject_tool.await_args_list]
    assert run["steer"] == 200
    assert (approved, rejected, asked.await_count) == ([1], [2], 1)


_BOT_CFG = {
    "default_agent": "kirocrew",
    "agents": {
        "kirocrew": {"kiro_agent": "kirocrew"},
        "coding": {"kiro_agent": "kirocrew", "triggers": "fix"},
    },
}


def test_a_members_spawn_onto_a_bot_asks_too(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T12: ``spawn_run`` with ``crew=<a Bot>`` from a member's turn under YOLO asks, and
    once the owner approves the run is that Bot's, in the Bot's own memory store."""
    from kiro_crew.config import loader as loader_mod
    from kiro_crew.memory_stores import provision_member_memory

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps(_BOT_CFG), encoding="utf-8")
    loader_mod._invalidate_config_cache()
    config = loader_mod.KiroCrewConfig.load()
    provision_member_memory(config, "coding")
    config.save()
    loader_mod._invalidate_config_cache()
    bot_store = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["agents"][
        "coding"
    ]["memory_store"]
    room = _Room()
    _arm("yolo", room, "")

    async def _during(key: str) -> dict[str, Any]:
        state = _dashboard_state(tmp_path)
        mgr = _manager(state, room)
        out = await _spawn_observed(state, mgr, key, crew="coding")
        info = mgr.get(out["id"])
        out["execution"] = getattr(info, "execution_context", None)
        out["memory_store"] = getattr(info, "memory_store", None)
        return out

    try:
        _key, out = _telegram_turn(MEMBER_ID, _during, room=room)
    finally:
        loader_mod._invalidate_config_cache()
    assert _verdict(out) == ASKED_NO_AUTO, f"admission rows: {out['outcomes']}"
    execution = out["execution"]
    assert execution is not None and execution.store.legacy_name == bot_store
    assert out["memory_store"] == bot_store


# ── the paths a member's command, a restart and a sweep reach ──────────────


async def _topic_command(topic: _Topic, sender: int, text: str) -> None:
    """*text* (a ``/spawn`` or ``/task`` command) sent by *sender* in *topic*'s Topic."""
    msg = TelegramInboundMessage(
        channel_type="telegram",
        user_id=str(sender),
        conversation_id=str(FORUM_CHAT),
        text=text,
        chat_type="supergroup",
        thread_id=TOPIC,
        message_id=2,
    )
    await topic.d.handle_message(msg)


async def _observed(mgr: Any, run_id: str, audit: Any) -> dict[str, Any]:
    """What admission did with *run_id* and the policy its tool calls inherit."""
    await _settle(mgr, run_id)
    info = mgr.get(run_id)
    policy, _ask_key = await turn_session.resolve_parent_policy(mgr._run_events, info)
    return {
        "id": run_id,
        "asked": run_id in mgr.test_asked,
        "unasked": _started_unasked(mgr, run_id),
        "outcomes": _outcomes(audit),
        "policy": policy,
        "marked": getattr(info, "_owner_grants_withheld", None),
        "parent": info.parent_session_key,
    }


@pytest.mark.parametrize("grant", ["yolo", "trust"])
@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_members_spawn_command_asks_and_inherits_no_auto(
    tmp_path: Any, grant: str, owner: bool
) -> None:
    """T15: ``/spawn <task>`` from a member's Topic message under YOLO or the room's
    Trust: the child asks and inherits nothing; the owner's starts unasked, "auto"."""
    room = _Room()
    _arm(grant, room, EXPECTED_TOPIC_KEY)
    state = _dashboard_state(tmp_path)

    async def _scenario() -> dict[str, Any]:
        topic = _Topic(room)
        mgr = _manager(state, room)
        topic.d.subagent_manager = mgr
        spawned: list[Any] = []
        real_spawn = mgr.spawn_async

        async def _spawn_async(*a: Any, **kw: Any) -> Any:
            info = await real_spawn(*a, **kw)
            spawned.append(info)
            return info

        mgr.spawn_async = _spawn_async
        with patch("kiro_crew.subagent.sel") as audit:
            await _topic_command(topic, OWNER_ID if owner else MEMBER_ID, "/spawn look into it")
            assert len(spawned) == 1 and spawned[0] is not None, "/spawn started nothing"
            return await _observed(mgr, spawned[0].id, audit)

    out = asyncio.run(_scenario())
    assert out["parent"] == EXPECTED_TOPIC_KEY
    expected = UNASKED_AUTO if owner else ASKED_NO_AUTO
    assert _verdict(out) == expected, f"admission rows: {out['outcomes']}"


def _spec_file(tmp_path: Any) -> Any:
    spec = tmp_path / "fix-it.md"
    spec.write_text("# Fix it\n\n- touch x\n", encoding="utf-8")
    return spec


@pytest.mark.usefixtures("task_runner_on")
@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_members_task_command_keeps_yolo_off_its_steps(tmp_path: Any, owner: bool) -> None:
    """T16: ``/task run <spec>`` from a member's Topic message under YOLO: the run is
    marked and its step's tool prompt asks the owner; the owner's run keeps YOLO."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    runner = _task_runner(tmp_path, state)
    spec = _spec_file(tmp_path)

    async def _send() -> None:
        topic = _Topic(room)
        topic.d.task_runner = runner
        await _topic_command(topic, OWNER_ID if owner else MEMBER_ID, f"/task run {spec}")

    asyncio.run(_send())
    (task_id,) = list(runner._runs)
    marked = getattr(runner._runs[task_id], "owner_grants_withheld", None) is True
    answer, prompts = asyncio.run(_step_prompt(runner, task_id))
    if owner:
        assert (answer, prompts, marked) == (True, 0, False), "the owner's run lost YOLO"
    else:
        assert (answer, prompts, marked) == (False, 1, True), "YOLO answered a member's step"


class _Rebuilt(Exception):
    """Stops ``TaskRunner.run`` once it has rebuilt the run's ``Project``."""


@pytest.mark.usefixtures("task_runner_on")
@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_task_runs_mark_survives_the_rebuild_and_a_reload(tmp_path: Any, owner: bool) -> None:
    """T17: the real ``run()`` rebuilds the run's ``Project`` from its placeholder and
    the registry saves and reloads it: a member's run keeps its mark through both."""
    from kiro_crew.taskrunner import TaskRunner

    room = _Room()
    state = _dashboard_state(tmp_path)
    runner = _task_runner(tmp_path, state)

    async def _during(key: str) -> str:
        resp = await _post_task_run(state, key)
        assert resp.status == 200, resp.text
        return json.loads(resp.text)["task_id"]

    _key, task_id = _telegram_turn(OWNER_ID if owner else MEMBER_ID, _during, room=room)
    placeholder = runner._runs[task_id]
    seen: dict[str, Any] = {}

    async def _begin(run: Any) -> None:
        seen["run"] = run
        raise _Rebuilt

    runner._workflow_begin = _begin  # type: ignore[method-assign]
    runner._notify = AsyncMock()  # type: ignore[method-assign]

    async def _rebuild() -> None:
        # ``run()`` ends the run on the stop (logged as a runner error) and returns.
        await TaskRunner.run(
            runner,
            placeholder.spec_path,
            task_id=task_id,
            source="mcp",
            input_content=placeholder.spec_content,
        )

    asyncio.run(_rebuild())
    rebuilt = seen["run"]
    assert rebuilt is not placeholder and runner._runs[task_id] is rebuilt
    assert (getattr(rebuilt, "owner_grants_withheld", None) is True) is (not owner)
    runner._persist_runs()
    reloaded = TaskRunner(sessions=state.sessions, auto_test=False, work_dir=tmp_path / "work")
    assert (getattr(reloaded._runs[task_id], "owner_grants_withheld", None) is True) is (not owner)


async def _folder_written(mgr: Any, run_id: str) -> None:
    """Let the run's folder write (a worker thread) land before its loop ends."""
    info = mgr.get(run_id)
    await async_wait_until(
        lambda: getattr(info, "_folder_seeded", False) is True or bool(info.error),
        describe=lambda: f"run {run_id}'s folder was never written",
    )
    assert not info.error, info.error


def _scripted_child(stream: Any) -> Any:
    """A sub-agent provider whose turn is *stream*; nothing starts a process."""
    child = MagicMock()
    child.steer = AsyncMock(return_value=True)
    child.approve_tool = AsyncMock()
    child.reject_tool = AsyncMock()
    child.context_usage_pct = lambda: 0.0
    child.context_window_tokens = lambda: 100000
    child.context_used_tokens = lambda: 0
    child.stream = MagicMock(side_effect=lambda *a, **kw: stream())
    return child


async def _until_pending(state: Any) -> str:
    """The id of the one approval card the real dashboard state holds waiting."""
    await async_wait_until(
        lambda: bool(state._approval_futures), describe=lambda: "no approval card was posted"
    )
    (approval_id,) = list(state._approval_futures)
    return approval_id


@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_marked_runs_tool_card_is_person_only_and_the_sweep_leaves_it(
    tmp_path: Any, owner: bool
) -> None:
    """T18: a member's run's tool prompt reaches the real ``_interactive_approval`` and
    is posted ``person_only``; switching YOLO on for every chat does not answer it.
    The owner's run's card is not person-only and the same sweep answers it."""
    from test_aws_vend_person_only import _switch_on

    from kiro_crew.hooks import ToolHookResult
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    room = _Room()
    state = _dashboard_state(tmp_path)
    approver, card = _gateway_approver("subagent")
    # The approver asks the real dashboard store, so the sweep below sees its card.
    card.side_effect = state.request_approval
    mgr = _manager(state, room, on_tool_approval=approver)
    mgr._ctx_builder.hooks.on_tool_call = MagicMock(return_value=ToolHookResult.allow())

    async def _stream() -> Any:
        yield LLMEvent(kind=EVENT_PERMISSION_REQUEST, request_id=1, title="shell: touch a")

    child = _scripted_child(_stream)
    state.sessions.get_or_create = AsyncMock(return_value=(child, True, False))
    state.sessions.get_provider = MagicMock(return_value=child)

    async def _during(key: str) -> dict[str, Any]:
        out = await _spawn_observed(state, mgr, key)
        await _folder_written(mgr, out["id"])
        return out

    _key, out = _telegram_turn(OWNER_ID if owner else MEMBER_ID, _during, room=room)
    info = mgr.get(out["id"])

    async def _scenario() -> tuple[Any, bool, bool]:
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.update_state"),
        ):
            turn = asyncio.ensure_future(mgr._run_inner(info, f"subagent:{info.id}"))
            try:
                approval_id = await _until_pending(state)
                waiting = state._approval_futures[approval_id]
                await _switch_on(state, "yolo")
                answered = waiting.done()
                if not answered:
                    state.resolve_approval(approval_id, False)
                await finished(turn, "the run's turn")
            finally:
                if not turn.done():
                    turn.cancel()
        return card.await_args.kwargs, answered, bool(child.approve_tool.await_count)

    kwargs, answered, approved = asyncio.run(_scenario())
    if owner:
        assert (kwargs.get("person_only") is True, answered, approved) == (False, True, True)
    else:
        assert (kwargs.get("person_only") is True, answered, approved) == (True, False, False)


def _resumable(state: Any) -> Any:
    """What ``resume_orphan`` needs of the dashboard to continue a recorded run."""
    state.sessions.resumable_sid = MagicMock(return_value="sid-1")
    state.sessions.conversation_provider = MagicMock(return_value="acp")
    return patch.multiple(
        "kiro_crew.subagent_restart_resume", _refusal=MagicMock(return_value="")
    ), patch("kiro_crew.session_map.session_files_resumable", MagicMock(return_value=True))


def _state_on_disk(run_id: str) -> dict[str, Any]:
    """The run's ``state.json`` as a restart's resume reads it back."""
    from kiro_crew.subagent_persistence import _agent_dir

    return json.loads((_agent_dir(run_id) / "state.json").read_text(encoding="utf-8"))


async def _resume_observed(state: Any, mgr: Any, run_id: str, disk: dict[str, Any]) -> Any:
    """``resume_orphan`` of *run_id* from *disk*; what admission and the policy did."""
    from kiro_crew.subagent_restart_resume import resume_orphan

    refusal, files = _resumable(state)
    with refusal, files, patch("kiro_crew.subagent.sel") as audit:
        new_id = await resume_orphan(mgr, run_id, {**disk, "session_id": "sid-1"})
        assert new_id, "the run was not resumed"
        return await _observed(mgr, new_id, audit)


@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_marked_run_records_its_mark_and_resumes_marked(tmp_path: Any, owner: bool) -> None:
    """T19: a run a member's turn started writes ``owner_grants_withheld`` into its
    provenance state, and a restart's ``resume_orphan`` continues it asked, with no
    "auto" under YOLO; the owner's run records no such key and resumes unasked."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)

    async def _during(key: str) -> dict[str, Any]:
        out = await _spawn_observed(state, mgr, key)
        await _folder_written(mgr, out["id"])
        info = mgr.get(out["id"])
        with patch("kiro_crew.subagent.sel"):
            await turn_session.persist_spawn_records(
                mgr._run_events, info, f"subagent:{info.id}", "", MagicMock()
            )
        return out

    _key, out = _telegram_turn(OWNER_ID if owner else MEMBER_ID, _during, room=room)
    disk = _state_on_disk(out["id"])
    mgr.get(out["id"]).done = True
    resumed = asyncio.run(_resume_observed(state, mgr, out["id"], disk))
    if owner:
        assert "owner_grants_withheld" not in disk
        assert _verdict(resumed) == UNASKED_AUTO, f"admission rows: {resumed['outcomes']}"
    else:
        assert disk.get("owner_grants_withheld") is True
        assert _verdict(resumed) == ASKED_NO_AUTO, f"admission rows: {resumed['outcomes']}"


@pytest.mark.usefixtures("task_runner_on")
def test_a_spawn_from_a_marked_task_runs_step_is_marked_but_not_from_its_chat_tab(
    tmp_path: Any,
) -> None:
    """T20: a spawn a marked task run's step session posts asks and inherits nothing
    under YOLO; one from the owner's chat tab on that run keeps the grants."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    runner = _task_runner(tmp_path, state)
    mgr = _manager(state, room)

    async def _during(key: str) -> str:
        resp = await _post_task_run(state, key)
        assert resp.status == 200, resp.text
        return json.loads(resp.text)["task_id"]

    from kiro_crew.task_models import Task

    _key, task_id = _telegram_turn(MEMBER_ID, _during, room=room)
    # The plan ``run()`` would decompose (stubbed here): one step, index 0.
    runner._runs[task_id].tasks = [Task(index=0, title="touch x", description="touch x")]
    step_key, tab_key = f"taskrunner:{task_id}:task0", f"taskrunner:{task_id}:chat:1"
    for key in (step_key, tab_key):
        # The record each session's own turn binds before it runs (as a step does).
        asyncio.run(runner._bind_run_execution(runner._runs[task_id], key))
    step = asyncio.run(_spawn_observed(state, mgr, step_key))
    tab = asyncio.run(_spawn_observed(state, mgr, tab_key))
    assert (_verdict(step), step["marked"]) == (ASKED_NO_AUTO, True), step["outcomes"]
    assert (_verdict(tab), tab["marked"] is True) == (UNASKED_AUTO, False), tab["outcomes"]


async def _steer_response(state: Any, key: str, run_id: str) -> Any:
    from kiro_crew.dashboard.handlers.messaging import api_spawn_steer

    body = {"message": "do it my way", "mode": "follow_up"}
    return await api_spawn_steer(_Req(state, body, key, agent_id=run_id))


async def _steer(state: Any, key: str, run_id: str) -> int:
    return (await _steer_response(state, key, run_id)).status


@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_run_a_member_steered_spawns_no_auto_child(tmp_path: Any, owner: bool) -> None:
    """T21: the owner's turn starts a run with ``approval_mode: "auto"`` under the room's
    Trust; a member steers it; that run's own ``spawn_run`` asking "auto" asks. After the
    owner's own steer the same spawn still starts unasked with "auto"."""
    room = _Room()
    _arm("trust", room, EXPECTED_TOPIC_KEY)
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    mgr.follow_up_run = AsyncMock(return_value=(True, ""))  # type: ignore[method-assign]
    run: dict[str, Any] = {}

    async def _owner_turn(key: str) -> str:
        run_id = await _owner_child(state, mgr, key, approval_mode="auto")
        await _folder_written(mgr, run_id)
        return run_id

    _key, run["id"] = _telegram_turn(OWNER_ID, _owner_turn, room=room)
    assert mgr.get(run["id"]).approval_mode == "auto"
    steerer = OWNER_ID if owner else MEMBER_ID
    _key, status = _telegram_turn(steerer, lambda key: _steer(state, key, run["id"]), room=room)
    assert status == 200
    out = asyncio.run(_spawn_observed(state, mgr, f"subagent:{run['id']}", approval_mode="auto"))
    expected = UNASKED_AUTO if owner else ASKED_NO_AUTO
    assert _verdict(out) == expected, f"admission rows: {out['outcomes']}"


@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_members_steer_is_written_into_the_runs_state_and_resumes_marked(
    tmp_path: Any, owner: bool
) -> None:
    """T23: a member's ``spawn_steer`` onto a run the owner's turn started writes
    ``owner_grants_withheld`` into its ``state.json``, so a restart resumes it marked;
    the owner's own steer writes no such key."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    mgr.follow_up_run = AsyncMock(return_value=(True, ""))  # type: ignore[method-assign]
    run: dict[str, Any] = {}

    async def _owner_turn(key: str) -> str:
        run_id = await _owner_child(state, mgr, key)
        await _folder_written(mgr, run_id)
        return run_id

    _key, run["id"] = _telegram_turn(OWNER_ID, _owner_turn, room=room)
    steerer = OWNER_ID if owner else MEMBER_ID
    _key, status = _telegram_turn(steerer, lambda key: _steer(state, key, run["id"]), room=room)
    assert status == 200
    disk = _state_on_disk(run["id"])
    mgr.get(run["id"]).done = True
    resumed = asyncio.run(_resume_observed(state, mgr, run["id"], disk))
    if owner:
        assert "owner_grants_withheld" not in disk
        assert _verdict(resumed) == UNASKED_AUTO, f"admission rows: {resumed['outcomes']}"
    else:
        assert disk.get("owner_grants_withheld") is True
        assert _verdict(resumed) == ASKED_NO_AUTO, f"admission rows: {resumed['outcomes']}"


@pytest.mark.parametrize("failure", ["skipped", "raised"])
def test_a_members_steer_whose_mark_is_not_saved_is_refused_and_retryable(
    tmp_path: Any, failure: str
) -> None:
    """T25: a member's ``spawn_steer`` onto the owner's running child, whose
    ``owner_grants_withheld`` write is skipped (an unreadable record) or raises, is
    answered 503 with ``Retry-After``: the message reaches neither the running turn nor
    the follow-up queue, and the run carries no mark, live or on disk."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    mgr.follow_up_run = AsyncMock(return_value=(True, ""))  # type: ignore[method-assign]
    mgr.steer_run = AsyncMock(return_value=(True, ""))  # type: ignore[method-assign]
    run: dict[str, Any] = {}

    async def _owner_turn(key: str) -> str:
        run_id = await _owner_child(state, mgr, key)
        await _folder_written(mgr, run_id)
        return run_id

    _key, run["id"] = _telegram_turn(OWNER_ID, _owner_turn, room=room)
    write = (
        AsyncMock(return_value=False)
        if failure == "skipped"
        else AsyncMock(side_effect=OSError("disk full"))
    )

    async def _member_steer(key: str) -> Any:
        with patch.object(mgr, "_write_state_off_loop", write):
            return await _steer_response(state, key, run["id"])

    _key, resp = _telegram_turn(MEMBER_ID, _member_steer, room=room)
    answer = (resp.status, "Retry-After" in resp.headers, json.loads(resp.text).get("code"))
    assert answer == (503, True, "owner_grants_unsaved"), resp.text
    assert write.await_args.args[1] == "owner grants"
    assert (mgr.follow_up_run.await_count, mgr.steer_run.await_count) == (0, 0)
    assert getattr(mgr.get(run["id"]), "_owner_grants_withheld", False) is False
    assert "owner_grants_withheld" not in _state_on_disk(run["id"])


def test_a_members_steer_onto_a_run_whose_folder_is_not_written_is_queued(
    tmp_path: Any,
) -> None:
    """T27: a member's ``spawn_steer`` follow-up onto the owner's live child that has
    no ``state.json`` yet (as a start waiting on the owner's approval has none) is
    answered 200 and queued with nothing saved, and the live run carries the mark."""
    from kiro_crew.subagent_persistence import _agent_dir

    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    mgr.follow_up_run = AsyncMock(return_value=(True, ""))  # type: ignore[method-assign]
    run: dict[str, Any] = {}

    async def _owner_turn(key: str) -> str:
        run_id = await _owner_child(state, mgr, key)
        await _folder_written(mgr, run_id)
        return run_id

    _key, run["id"] = _telegram_turn(OWNER_ID, _owner_turn, room=room)
    info = mgr.get(run["id"])
    # The state of a registered run whose folder write has not happened yet.
    info._folder_seeded = False
    (_agent_dir(run["id"]) / "state.json").unlink()
    write = AsyncMock(side_effect=mgr._write_state_off_loop)

    async def _member_steer(key: str) -> Any:
        with patch.object(mgr, "_write_state_off_loop", write):
            return await _steer_response(state, key, run["id"])

    _key, resp = _telegram_turn(MEMBER_ID, _member_steer, room=room)
    status = (resp.status, json.loads(resp.text).get("status"))
    assert status == (200, "follow_up_queued"), resp.text
    assert (mgr.follow_up_run.await_count, write.await_count) == (1, 0)
    assert getattr(mgr.get(run["id"]), "_owner_grants_withheld", False) is True


def test_a_marked_runs_session_record_carries_its_mark_when_provenance_is_not_saved(
    tmp_path: Any,
) -> None:
    """T26: a run a member's turn started, whose model provenance write is skipped on
    both tries, still records ``owner_grants_withheld`` next to its ``session_id``, and
    a restart's ``resume_orphan`` continues it asked, with no "auto" under YOLO."""
    room = _Room()
    _arm("yolo", room, "")
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    real_write = mgr._write_state_off_loop
    skipped: list[str] = []

    async def _provenance_skipped(info: Any, what: str, **fields: Any) -> bool:
        # What ``update_state`` reports for a merge it skipped (an unreadable record).
        if what == "model provenance":
            skipped.append(what)
            return False
        return await real_write(info, what, **fields)

    async def _during(key: str) -> dict[str, Any]:
        out = await _spawn_observed(state, mgr, key)
        await _folder_written(mgr, out["id"])
        info = mgr.get(out["id"])
        info._session_id = "sid-1"
        with (
            patch("kiro_crew.subagent.sel"),
            patch.object(mgr, "_write_state_off_loop", AsyncMock(side_effect=_provenance_skipped)),
        ):
            await turn_session.persist_spawn_records(
                mgr._run_events, info, f"subagent:{info.id}", "", MagicMock()
            )
        return out

    _key, out = _telegram_turn(MEMBER_ID, _during, room=room)
    assert skipped == ["model provenance", "model provenance"]
    disk = _state_on_disk(out["id"])
    assert (disk.get("session_id"), disk.get("owner_grants_withheld")) == ("sid-1", True)
    mgr.get(out["id"]).done = True
    resumed = asyncio.run(_resume_observed(state, mgr, out["id"], disk))
    assert _verdict(resumed) == ASKED_NO_AUTO, f"admission rows: {resumed['outcomes']}"


def _gateway_task_gate(state: Any) -> Any:
    """The gateway's real ``_task_approval``, asking the real dashboard store *state*."""
    from test_slack_gateway_approvals import (
        _make_orchestrator,
        _mock_context_builder,
        _mock_sessions,
    )

    orch = _make_orchestrator()
    orch.sessions = _mock_sessions()
    orch.ctx_builder = _mock_context_builder()
    orch.ctx_builder.hooks = MagicMock()
    orch.conv_log = MagicMock()
    orch.consolidator = MagicMock()
    orch.dashboard_state = state
    with patch("kiro_crew.slack.gateway.TaskRunner") as runner_cls:
        orch._init_task_runner()
    return runner_cls.return_value._on_approval


@pytest.mark.usefixtures("task_runner_on")
@pytest.mark.parametrize("owner", [False, True], ids=["member", "owner"])
def test_a_marked_task_runs_step_gate_is_person_only_and_the_sweep_leaves_it(
    tmp_path: Any, owner: bool
) -> None:
    """T24: a task run a member's turn started reaches a ``requires_approval`` step: the
    gateway's ``_task_approval`` posts its record ``person_only`` and YOLO for every
    chat does not answer it; the owner's run's gate is answered by the same sweep."""
    from test_aws_vend_person_only import _switch_on

    from kiro_crew.task_models import Task

    room = _Room()
    state = _dashboard_state(tmp_path)
    runner = _task_runner(tmp_path, state)

    async def _during(key: str) -> str:
        resp = await _post_task_run(state, key)
        assert resp.status == 200, resp.text
        return json.loads(resp.text)["task_id"]

    _key, task_id = _telegram_turn(OWNER_ID if owner else MEMBER_ID, _during, room=room)
    runner._on_approval = _gateway_task_gate(state)
    run = runner._runs[task_id]
    run.status = "running"
    task = Task(index=0, title="touch x", description="touch x", requires_approval=True)
    task.run_task_id = task_id

    async def _scenario() -> tuple[dict[str, Any], bool]:
        gate: dict[str, Any] = {}

        async def _step(**kw: Any) -> bool:
            gate["answer"] = await kw["on_approval"](kw.get("task", task))
            return True

        with (
            patch("kiro_crew.taskrunner.execute_single_task", _step),
            patch("kiro_crew.slack.gateway.sel"),
        ):
            step = asyncio.ensure_future(
                runner._execute_single_task(run, task, session_key=f"taskrunner:{task_id}:task0")
            )
            try:
                approval_id = await _until_pending(state)
                record = dict(state._pending_approvals[approval_id])
                waiting = state._approval_futures[approval_id]
                await _switch_on(state, "yolo")
                answered = waiting.done()
                if not answered:
                    state.resolve_approval(approval_id, False)
                await finished(step, "the step")
            finally:
                if not step.done():
                    step.cancel()
        return record, answered

    record, answered = asyncio.run(_scenario())
    if owner:
        assert (record.get("person_only") is True, answered) == (False, True)
    else:
        assert (record.get("person_only") is True, answered) == (True, False)


@pytest.mark.usefixtures("home")
def test_a_marked_run_gets_no_yolo_from_its_root_chat(tmp_path: Any) -> None:
    """T22: a run that follows its root chat's mode while that chat's own YOLO is on:
    ``spawned_child_chat_yolo`` reaches the owner's run and not a member's. A channel's
    turn starts no run that follows a chat's mode (``SPAWN_FOLLOWS_CHAT_MODE``), so the
    flag is set by hand and this pins the check's backup branch."""
    from test_chat_yolo import SESSION, _boot, _slot

    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.child_deny_override import spawned_child_chat_yolo

    room = _Room()
    state = _dashboard_state(tmp_path)
    mgr = _manager(state, room)
    runs: dict[int, Any] = {}
    for sender in (MEMBER_ID, OWNER_ID):

        async def _during(key: str) -> str:
            return (await _spawn_observed(state, mgr, key))["id"]

        _key, run_id = _telegram_turn(sender, _during, room=room)
        runs[sender] = mgr.get(run_id)
        runs[sender]._deny_follows_chat_mode = True
    _boot()
    chat_yolo.set_available(True)
    assert chat_yolo.arm(SESSION, "chat-1-a")
    slot = _slot(SESSION)
    root = SimpleNamespace(get_slot={slot.key: slot}.get)
    try:
        reached = {s: spawned_child_chat_yolo(SESSION, runs[s], state=root) for s in runs}
    finally:
        chat_yolo.end(SESSION)
    assert reached == {MEMBER_ID: False, OWNER_ID: True}
