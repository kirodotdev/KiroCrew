"""``/api/runner-host/*``: what a runner's session host asks of a chat's own gateway.

``POST /api/runner-host/adopt`` hands this gateway a conversation.

Only a runner chat's own gateway is ever asked (``connected_servers.lease_gateway``),
by the session host that runs the chat's harness in the same lease. The answer is
the chat this gateway keeps for the conversation and the signed identity its tool
servers prove to it, so the tools the host gives the harness act as that chat.

Internal only: the caller presents this gateway's own secret. Asked again for the
same conversation it answers the same chat, with the title, approval mode, YOLO and
sign-in it names now. Once the harness has opened the conversation the host names it,
and the chat's crew log is opened under that id: the board and every other record its
tools write go there, with no turn of this gateway's own.

``GET /api/runner-host/activity`` answers whether this gateway has work going, so
the server does not take the runner back while a session or a check-in loop started
here is still at it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import kept_yolo
from kiro_crew.agent_sdk.joined_session_rules import follow_rules
from kiro_crew.connected_servers import hosted_sessions
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.dashboard.handlers._shared import read_bounded_json, string_field_error

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

SLOT_PREFIX = hosted_sessions.SLOT_PREFIX
MODES = ("normal", "trust_reads", "trust")
#: The source of a YOLO the chat brought. Never kept over a restart of this gateway
#: (``kept_yolo``): the host hands the chat over again with what is left of it.
YOLO_SOURCE = kept_yolo.RUNNER_SOURCE
_AUDIT_CALLER = "runner-host"
#: Seconds two readings of one deadline may differ by.
_YOLO_SLACK = 5
#: Under the host's own wait for this answer (``session_crew.WAKE_SECONDS``).
_WAKE_SECONDS = 50.0
#: Session key -> the token its tool servers were given; one per conversation, so a
#: harness restarted with the servers it had still proves the same chat.
_TOKENS: dict[str, str] = {}
#: The environment the host gave last: the sign-in and secrets of the chat's person.
_GIVEN: dict[str, str] = {}


def _bad(message: str) -> web.Response:
    return web.json_response({"error": message, "code": "invalid_request"}, status=400)


async def api_runner_host_adopt(request: web.Request) -> web.Response:
    if not request.get("internal_auth"):
        return web.json_response({"error": "internal only", "code": "internal_only"}, status=403)
    body, refused = await read_bounded_json(request)
    if refused is not None:
        return refused
    assert body is not None
    for name in ("session", "connect", "key", "title", "agent", "workdir", "mode", "conversation"):
        error = string_field_error(name, body.get(name) or "")
        if error is not None:
            return error
    wire, connect, key = body.get("session"), body.get("connect"), body.get("key")
    if not wire or not connect or not key:
        return _bad("session, connect and key are needed")
    env = body.get("env") or {}
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        return _bad("env is an object of text values")
    rules = body.get(contract.CREW_RULES)
    if rules is not None and not _reads_as_rules(rules):
        return _bad("rules name an agent and list the agents")
    mode = body.get("mode") or "normal"
    if mode not in MODES:
        return _bad("mode is normal, trust_reads or trust")
    yolo = body.get(contract.CREW_YOLO) or 0
    if not isinstance(yolo, int) or isinstance(yolo, bool) or yolo < contract.YOLO_NO_END:
        return _bad("yolo is the seconds it has left, or -1 for no end")
    state: DashboardState = request.app["state"]
    await _take_env(state, env)
    slot = await _slot_for(state, str(wire), body)
    from kiro_crew.dashboard.chat_utils import effective_session_key

    session_key = effective_session_key(slot)
    conversation = str(body.get("conversation") or "")
    before = hosted_sessions.hosted_session(session_key)
    if conversation and (before is None or before.conversation != conversation):
        # One this gateway is told of as it first hears of the chat was open before it
        # started, so its log may hold what an earlier gateway left unfinished.
        await _open_log(state, slot, session_key, conversation, resumed=before is None)
    hosted_sessions.remember(
        hosted_sessions.HostedSession(
            session_key,
            str(wire),
            str(connect),
            str(key),
            conversation,
            rules,
            body.get(contract.FIELD_COPIES) is True,
        )
    )
    if before is not None and before.rules != rules:
        follow_rules(state.sessions.get_provider(session_key))
    await _set_mode(state, slot, mode)
    await _set_yolo(state, slot, yolo)
    token = await _identity(session_key)
    if body.get("wake") is True:
        await _wake(state, slot)
    return web.json_response({"slot": slot.key, "session_key": session_key, "token": token})


def _reads_as_rules(rules: Any) -> bool:
    return (
        isinstance(rules, dict)
        and isinstance(rules.get("agent"), str)
        and isinstance(rules.get("agents"), list)
        and all(isinstance(entry, dict) for entry in rules["agents"])
    )


async def api_runner_host_activity(request: web.Request) -> web.Response:
    if not request.get("internal_auth"):
        return web.json_response({"error": "internal only", "code": "internal_only"}, status=403)
    return web.json_response({"busy": _busy(request.app["state"])})


async def _take_env(state: DashboardState, env: dict[str, str]) -> None:
    """Run the sessions started here on the sign-in and secrets the chat runs on now.

    A name the host stopped giving is taken back. A session already running on an
    older value starts its harness again, with its conversation: at once, or when
    its turn ends.
    """
    if env == _GIVEN:
        return
    first = not _GIVEN
    for name in _GIVEN.keys() - env.keys():
        os.environ.pop(name, None)
    _GIVEN.clear()
    _GIVEN.update(env)
    os.environ.update(env)
    if first:
        return
    hosted = hosted_sessions.HOSTED
    await state.sessions.refresh_defaults()
    await state.sessions.reset_after_turns(
        [key for key in state.sessions.session_keys() if key not in hosted]
    )


def _busy(state: DashboardState) -> bool:
    """A turn, a background task, a queued message or an armed loop."""
    from kiro_crew.autonudge import get_instance
    from kiro_crew.dashboard.handlers.updates_apply import _busy_census

    if _busy_census(state) is not None:
        return True
    loops = get_instance()
    return loops is not None and any(loop.active for loop in loops.list_all())


async def _slot_for(state: DashboardState, wire: str, body: dict[str, Any]) -> Any:
    """The chat this gateway keeps for the conversation ``wire``, made on the first ask."""
    from kiro_crew.dashboard.chat_title import apply_manual_title

    slot_key = SLOT_PREFIX + wire[-16:]
    slot = state.get_slot(slot_key)
    title = str(body.get("title") or "").strip()[:200]
    if slot is None:
        agent = await _agent_for(str(body.get("agent") or ""))
        workdir = str(body.get("workdir") or "")
        with state.suspend_slots_push():
            slot = state.get_or_create_slot(slot_key, agent=agent)
            slot.agent_kind = "template"
            if workdir and os.path.isdir(workdir):
                slot.project = workdir
    if title and slot.title != title:
        await apply_manual_title(
            state, slot, title, route="POST /api/runner-host/adopt", caller=_AUDIT_CALLER
        )
    return slot


async def _open_log(
    state: DashboardState, slot: Any, session_key: str, conversation: str, *, resumed: bool
) -> None:
    """Open the chat's crew log, as a turn does for a chat whose agent runs here."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.crew_log.session_tree_projection import root_depth
    from kiro_crew.dashboard.chat_runner import (
        _crew_log_class,
        _crew_log_workspace,
        _slot_predecessor_store,
    )

    if not crew_log_emit.enabled():
        return
    previous = await _slot_predecessor_store(state.sessions, slot, session_key)
    slot.latch_crew_log_previous(
        previous.sid, undecided=previous.undecided, from_mapping=previous.from_mapping
    )
    memory, app, channel = _crew_log_class(state, slot)
    edge = slot.take_crew_log_previous(now_writing=conversation)
    crew_log_emit.on_session_opened(
        conversation,
        agent=slot.agent or "",
        slot=slot.key,
        cwd=slot.project or "",
        resumed=resumed,
        depth=root_depth(),
        memory=memory,
        app=app,
        channel=channel,
        workspace=_crew_log_workspace(slot),
        previous_sid=edge.sid,
        previous_undecided=edge.undecided,
        session_key=session_key,
    )


async def _agent_for(asked: str) -> str:
    """The template the chat runs, when this gateway has it, else its default one."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_handlers import (
        _default_template_stamp,
        _resolved_birth_bindings,
    )

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    if asked:
        bindings = await _resolved_birth_bindings(
            cfg, asked, project_dir=None, agent_kind="template"
        )
        if bindings.requested_resolved:
            return asked
    return await asyncio.to_thread(_default_template_stamp, cfg)


async def _set_mode(state: DashboardState, slot: Any, mode: str) -> None:
    """Give ``slot`` the approval mode the person set on the chat, and the sessions it opens after it."""
    from kiro_crew.dashboard.approval_inheritance import held_posture
    from kiro_crew.dashboard.chat_handlers import apply_approval_mode

    if held_posture(slot) == mode:
        return
    answer = await apply_approval_mode(
        state,
        mode=mode,
        slot=slot,
        slot_key=slot.key,
        request_app="",
        cron_creator="",
        audit_caller=lambda _label: _AUDIT_CALLER,
        # The person's own pick, made on the chat this one stands for.
        owner_set=True,
    )
    if answer.status != 200:
        # A policy that forbids the mode wins here as it does on their computer.
        logger.info("chat %s keeps its approval mode: %s refused", slot.key, mode)


async def _set_yolo(state: DashboardState, slot: Any, seconds: int) -> None:
    """Give this gateway the YOLO that reaches the chat on the person's computer.

    It covers the whole lease, the sessions and sub-agents opened here included, and
    ends when the computer's does (*seconds*), with that computer off too. 0 takes
    back what the chat brought, and nothing the person turned on here themselves.
    """
    from kiro_crew.dashboard.chat_handlers import apply_approval_mode, finish_approval_change
    from kiro_crew.safety_override import safety_override

    grant = safety_override()
    if not seconds:
        if grant.held_from(YOLO_SOURCE):
            await asyncio.to_thread(grant.deactivate, YOLO_SOURCE)
            await finish_approval_change(state)
        return
    left = grant.remaining_secs() if grant.held_from(YOLO_SOURCE) else 0
    endless = contract.YOLO_NO_END
    if left == seconds or (endless not in (left, seconds) and abs(left - seconds) <= _YOLO_SLACK):
        return

    def arm() -> Any:
        if seconds == endless:
            return grant.activate_declared(YOLO_SOURCE)
        return grant.activate(YOLO_SOURCE, seconds)

    answer = await apply_approval_mode(
        state,
        mode="yolo",
        slot=None,
        slot_key=None,
        request_app="",
        cron_creator="",
        audit_caller=lambda _label: _AUDIT_CALLER,
        owner_set=True,
        arm_yolo=arm,
    )
    if answer.status != 200:
        logger.info("chat %s does not get its YOLO: refused", slot.key)


async def _identity(session_key: str) -> str:
    from kiro_crew.mcp_gateway.claim import mint_stub_session_token
    from kiro_crew.session_token_sig import publish_session_token

    token = _TOKENS.get(session_key)
    if token is None:
        token = _TOKENS[session_key] = mint_stub_session_token()
    await asyncio.to_thread(publish_session_token, token, session_key)
    return token


async def _wake(state: DashboardState, slot: Any) -> None:
    """Attach this gateway to the conversation now, to answer what the agent asks.

    The host asks for it when a permission ask has nobody else to go to: the ask
    then runs through the chat's own approval path here. It sends the ask once this
    returns, since a runtime still starting would turn it down.
    """
    from kiro_crew.config import live
    from kiro_crew.dashboard.chat_runner import _watch_agent_turns, schedule_eager_spawn
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.start_priority import StartPriority

    attached = asyncio.Event()

    def watch(_failure: Exception | None = None) -> None:
        attached.set()
        provider = state.sessions.get_provider(effective_session_key(slot))
        if provider is not None:
            _watch_agent_turns(state, slot, provider, live.snapshot())

    if state.sessions.get_provider(effective_session_key(slot)) is not None:
        watch()
        return
    schedule_eager_spawn(
        state, slot, start_priority=StartPriority.FOREGROUND, on_ended=watch, debounce=0.0
    )
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(attached.wait(), _WAKE_SECONDS)


__all__ = ["api_runner_host_activity", "api_runner_host_adopt"]
