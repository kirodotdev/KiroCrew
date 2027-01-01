"""The desktop agent's duplex voice session, and the provider the owner picks for it.

* ``GET /api/computer-use/desktop-agent/voice?provider=<name>``: the WebSocket of one voice
  session (:mod:`kiro_crew.dashboard.duplex_voice`) over the provider the conversation
  opened with, or, with ``&converse=1``, of one conversation in which its model talks by itself
  and hands work to Kiro Crew's agents (:mod:`kiro_crew.dashboard.live_voice`). Only where the
  owner chose that too. Origin check, the desktop agent's own gate, then Computer Use, the preview
  and voice input on and that provider still the owner's choice, else an ``error`` frame.
  ``&consent=`` is the ``State``'s ``voice_consent`` as the page had it at the press: with
  another number by now, as after another AWS account was confirmed, nothing starts. The
  ``State`` has one, and the page sends one, only while core's own provider is the choice.
* ``GET`` and ``PUT .../voice-provider``: the providers this edition registers, the owner's
  choice, and a picked one this edition lacks. The PUT is the only writer that picks one
  (:mod:`kiro_crew.computer_use.desktop_agent.voice_choice`), and ends the open sessions of any other.
  ``"converse": true`` in it lets the picked provider's model talk by itself, and ``"acts": true``
  beside that use the owner's apps and web pages.

A session also ends when Computer Use, the preview or voice input goes off.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from dataclasses import dataclass
from typing import Any, Callable

from aiohttp import WSCloseCode, web

from kiro_crew import aws_consent, speech_providers
from kiro_crew.computer_use.desktop_agent import voice_choice
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.duplex_voice import (
    CALL_SECS,
    CODE_FAILED,
    CODE_OFF,
    CODE_REVOKED,
    run_session,
    tell_end,
)
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as panel
from kiro_crew.dashboard.handlers._shared import (
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.handlers.computer_use_desktop_agent import (
    ERR_OFF,
    MAX_BODY_BYTES,
    OP_VOICE,
    OP_VOICE_PROVIDER,
    OP_VOICE_PROVIDER_READ,
    DesktopAgent,
    _audit,
    _error,
    _gate,
    _preview_admits,
)
from kiro_crew.dashboard.origin import check_origin, mark_audit_claimed
from kiro_crew.dashboard.ws_heartbeat import LagTolerantWebSocketResponse
from kiro_crew.platform.context import redact_via_context
from kiro_crew.provider_checks import bounded, one_line

logger = logging.getLogger(__name__)

ERR_BUSY_VOICE = "duplex_busy"
ERR_UNREAD = "duplex_choice_unread"
#: A conversation and the session that reads for it, and the same once more: a page that is
#: loaded again opens its own before the last ones are let go.
MAX_SESSIONS = 4
MAX_FRAME_BYTES = 128 * 1024
CHECK_SECS = 1.5
#: How long one check of the grants may take. Only a disk that hangs takes this long.
ANSWER_SECS = 5.0

#: The open sessions' end signals, each with the name of its provider.
_open: "dict[asyncio.Future[str], str]" = {}
#: The ones of them in which the model talks by itself. One at a time: the newest takes over.
#: Each with what resolves once it has let go of the memory.
_conversing: "dict[asyncio.Future[str], asyncio.Future[None]]" = {}


@dataclass
class _Kept:
    """The memory of the owner's conversation (``live_voice.Memory``), for one provider alone."""

    provider: str
    memory: Any
    #: The AWS confirmation it was said under, for core's own provider.
    grant: Any
    #: Lets it go a while after its last socket, or with a grant that goes meanwhile.
    watch: "asyncio.Task[None] | None" = None
    #: Only the tasks of the conversation that just ends, for the next one.
    for_next: bool = False
    #: The voice worked in the apps in it, so what was said can hold words of the screen.
    acts: bool = False

    def tasks_alone(self) -> "_Kept":
        """The same for a next one that is to know no word of what was said."""
        from kiro_crew.dashboard import live_voice

        tasks = live_voice.Memory(book=self.memory.book, news=dict(self.memory.news))
        return _Kept(self.provider, tasks, self.grant, for_next=True)


#: What the owner's conversation knows, while a socket of it is open and for a while after.
_memories: "weakref.WeakKeyDictionary[DesktopAgent, _Kept]" = weakref.WeakKeyDictionary()
#: How long after its last socket a conversation can be gone on with, as after a page reload.
KEEP_SECS = 600.0
KEEP_CHECK_SECS = 5.0
#: How long a new socket waits for the one it takes the conversation over from.
TAKE_OVER_SECS = 8.0


async def api_desktop_agent_voice(request: web.Request) -> web.StreamResponse:
    """GET .../voice: one duplex voice session over a WebSocket."""
    if not check_origin(request, require=True):
        _audit(request, OP_VOICE, "denied", "origin refused")
        mark_audit_claimed(request)
        raise web.HTTPForbidden(text="WebSocket origin not allowed")
    agent, refused = await _gate(request, OP_VOICE)
    if refused is not None or agent is None:
        return refused if refused is not None else _error("not_found", 404)
    if len(_open) >= MAX_SESSIONS:
        return _error(ERR_BUSY_VOICE, 503)
    ended: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    name = _open[ended] = request.query.get("provider", "")
    converse = request.query.get("converse") == "1"
    now = str(agent.voice_consent)
    if request.query.get("consent", now) != now:  # asked for before another account was confirmed
        _end(ended, CODE_REVOKED)
    try:
        # Read after the session can be ended, so a change made meanwhile ends it.
        admitted: list[Any] = []
        code = await _grant(agent, name, admitted, converse=converse)
        ws = LagTolerantWebSocketResponse(heartbeat=30, max_msg_size=MAX_FRAME_BYTES)
        await ws.prepare(request)
        if ended.done() and code != CODE_OFF:  # withdrawn while the page was being answered
            code = ended.result()
        if code:
            # Said in a frame: a page reads no status off a refused handshake.
            _audit(request, OP_VOICE, "denied", code)
            await tell_end(ws, code)
            await _hang_up(request, ws)
            return ws
        provider, stt = admitted
        _audit(request, OP_VOICE, "started")
        outcome, closing = "error", WSCloseCode.OK
        watch: "asyncio.Future[None] | None" = None
        try:
            if converse:
                with _signs_in_once(name):
                    outcome = await _converse(request, ws, agent, name, provider, ended)
                return ws
            session = provider.open_session(stt)
            watch = asyncio.ensure_future(_end_with_grants(agent, name, ended, session))
            outcome = await run_session(
                ws,
                session,
                ends_utterances=provider.ends_utterances is True,
                silence_ms=stt.silence_ms,
                ended=ended,
            )
        except asyncio.CancelledError:  # the gateway stops: last words may be missing
            closing = WSCloseCode.GOING_AWAY
            raise
        except Exception as exc:  # the edition's own code, before the session has begun
            logger.warning("no duplex voice session (%s)", type(exc).__name__)
            await tell_end(ws, CODE_FAILED)
        finally:
            if watch is not None:
                watch.cancel()
            # Before the close, which can wait seconds for a page that has gone.
            _audit(request, OP_VOICE, outcome)
            await _hang_up(request, ws, closing)
        return ws
    finally:
        del _open[ended]


def _signs_in_once(name: str) -> "contextlib.AbstractContextManager[None]":
    """Around one conversation, also while it waits for the one it takes over from."""
    if name != speech_providers.DUPLEX_BUILTIN:
        return contextlib.nullcontext()
    from kiro_crew.duplex_nova import signs_in_once

    return signs_in_once()


async def _converse(
    request: web.Request,
    ws: web.WebSocketResponse,
    agent: DesktopAgent,
    name: str,
    provider: Any,
    ended: "asyncio.Future[str]",
) -> str:
    """One conversation with the picked *provider*'s model, and how it ended."""
    from kiro_crew.dashboard import live_voice

    before = list(_conversing.values())
    for other in _conversing:
        _end(other, live_voice.CODE_MOVED)
    over = _conversing[ended] = asyncio.get_running_loop().create_future()
    try:
        if before:  # its last words go into the memory first
            await asyncio.wait(before, timeout=TAKE_OVER_SECS)
        grant = await _voice_consent() if name == speech_providers.DUPLEX_BUILTIN else None
        if ended.done():  # withdrawn in the wait: no provider hears of anything
            await tell_end(ws, ended.result())
            return "revoked"
        return await _talk(request, ws, agent, name, provider, ended, grant)
    finally:  # also when the wait was cut short: the next one waits for this
        del _conversing[ended]
        over.set_result(None)
        if (kept := _memories.get(agent)) is not None:
            if ended.done() and ended.result() != live_voice.CODE_MOVED and not kept.for_next:
                _forget(agent, kept)  # a grant went, however it went
            elif not _conversing:
                if kept.watch is not None:  # of the socket before, when this one never began
                    kept.watch.cancel()
                kept.watch = asyncio.ensure_future(_keep(agent, name, kept))


async def _talk(
    request: web.Request,
    ws: web.WebSocketResponse,
    agent: DesktopAgent,
    name: str,
    provider: Any,
    ended: "asyncio.Future[str]",
    grant: Any,
) -> str:
    """The conversation itself, once this socket is the only one."""
    from kiro_crew.dashboard import live_voice, live_voice_tasks

    # A yes to talking alone, also one from before there was this one, is no yes to acting.
    acts = (await asyncio.to_thread(voice_choice.read)).acts
    kept = _memories.get(agent)
    if kept is not None and kept.watch is not None:
        kept.watch.cancel()
    # Another service, or another AWS account, gets nothing of it.
    if kept is None or (kept.provider, kept.grant) != (name, grant):
        kept = _memories[agent] = _Kept(name, live_voice.Memory(), grant)
    elif kept.acts and not acts:  # taken back through another gateway on the same data
        kept = _memories[agent] = kept.tasks_alone()
    memory, kept.for_next, kept.acts = kept.memory, False, acts

    def open_conversation(setup: Any) -> Any:
        session = provider.open_conversation(setup)
        if name == speech_providers.DUPLEX_BUILTIN:
            session.only_under(grant)
        return session

    async def admitted() -> bool:
        if ended.done() or not _signed_in(request):
            return False
        denied = await require_owner_for_dashboard_caller(request, OP_VOICE)
        granted = denied is None and not await _grant(
            agent, name, [], conversation, converse=True, acts=acts
        )
        return granted and not ended.done() and _signed_in(request)  # either can end in the waits

    desk = live_voice_tasks.Desk(
        agent,
        request,
        memory.book,
        admitted,
        may_act=admitted if acts else None,
        changes=memory.changes,
    )
    conversation = live_voice.Conversation(
        memory, open_conversation, float(provider.conversation_secs), desk
    )
    watch = asyncio.ensure_future(
        _end_with_grants(
            agent,
            name,
            ended,
            conversation,
            converse=True,
            acts=acts,
            signed_in=lambda: _signed_in(request),
        )
    )
    try:
        return await live_voice.run_conversation(ws, conversation, ended=ended)
    finally:
        watch.cancel()


def _signed_in(request: web.Request) -> bool:
    """Whether the dashboard session that opened the socket would be let in now, as the event
    streams of ``crew_api_event_sse`` ask. Token auth published it; where it published none, the
    way the request came in stands by itself."""
    from kiro_crew.dashboard.token_auth_tokens import validate_token

    token = str(request.get("auth_token") or "")
    return not token or validate_token(token, use_session_exp=True)[0]


async def _keep(agent: DesktopAgent, name: str, kept: _Kept) -> None:
    """With no socket open, let *kept* go after :data:`KEEP_SECS`, or with a grant that goes."""
    until = asyncio.get_running_loop().time() + KEEP_SECS
    while asyncio.get_running_loop().time() < until:
        await asyncio.sleep(min(KEEP_CHECK_SECS, KEEP_SECS))
        if await _grant(agent, name, [], converse=True):
            break
        if kept.acts and await _grant(agent, name, [], converse=True, acts=True):
            return _end_conversations(keeps_tasks=True)  # and given again later it stays so
        if name == speech_providers.DUPLEX_BUILTIN and await _voice_consent() != kept.grant:
            break
    _forget(agent, kept)


async def _voice_consent() -> Any:
    """The AWS confirmation that stands for core's own provider."""
    return await asyncio.to_thread(aws_consent.read_grant, aws_consent.SERVICE_BEDROCK_VOICE)


def _forget(agent: DesktopAgent, kept: _Kept) -> None:
    """Let *kept* go, unless another conversation took its place."""
    if _memories.get(agent) is kept:
        del _memories[agent]
        agent.voice_forgotten += 1  # the panel shows what was said, also with no socket open
        agent.in_background(agent.push())
    # The wait holds it too.
    if kept.watch is not None and kept.watch is not asyncio.current_task():
        kept.watch.cancel()


async def _hang_up(
    request: web.Request, ws: web.WebSocketResponse, code: int = WSCloseCode.OK
) -> None:
    """Close *ws*, or drop its connection when the page takes too long: the slot waits for it."""
    try:
        await bounded(lambda: ws.close(code=code), CALL_SECS)
    except Exception as exc:
        logger.debug("duplex voice socket dropped (%s)", type(exc).__name__)
        if request.transport is not None:
            request.transport.abort()


def _withdrawn(
    agent: DesktopAgent,
    name: str,
    admitted: "list[Any]",
    session: Any = None,
    converse: bool = False,
    acts: "bool | None" = None,
) -> str:
    """BLOCKING. The code a session over the provider called *name* ends with now, or ``""``.
    Read from the files as they are, not from a snapshot that follows them. Without Computer
    Use (a policy included), the preview or voice input nothing may listen.
    *admitted* gets the provider and the ``stt`` config, so nothing is read again after it.
    An open *session* of core's own provider runs in the account the owner had confirmed, and
    only while that very confirmation stands; its start asks for one itself. With *converse*
    the owner must have chosen that beside the provider. *acts*: what a conversation began with, and
    the owner's choice still has to be: what one read of the screen goes on to no session after."""
    facts, cfg = agent.read_facts(), KiroCrewConfig.load()
    if not (facts.computer_use_on and panel.preview_on(cfg) and panel.voice_input(cfg)):
        return CODE_OFF
    provider = speech_providers.duplex_provider(name)
    choice = voice_choice.read()
    if provider is None or choice.name != name:
        return CODE_REVOKED
    if converse and not (choice.converse and speech_providers.converses(provider)):
        return CODE_REVOKED
    if acts is not None and choice.acts is not acts:
        return CODE_REVOKED
    if name == speech_providers.DUPLEX_BUILTIN and session is not None:
        if not session.still_confirmed():
            return CODE_REVOKED
    admitted[:] = provider, cfg.stt
    return ""


async def _grant(
    agent: DesktopAgent,
    name: str,
    admitted: "list[Any]",
    session: Any = None,
    *,
    converse: bool = False,
    acts: "bool | None" = None,
) -> str:
    """:func:`_withdrawn`, off the loop. A check that raises or does not answer is a no."""
    try:
        return await bounded(
            lambda: asyncio.to_thread(_withdrawn, agent, name, admitted, session, converse, acts),
            ANSWER_SECS,
        )
    except Exception as exc:
        logger.warning("a microphone check failed (%s); the session ends", type(exc).__name__)
        return CODE_OFF


async def _end_with_grants(
    agent: DesktopAgent,
    name: str,
    ended: "asyncio.Future[str]",
    session: Any,
    *,
    converse: bool = False,
    acts: "bool | None" = None,
    signed_in: "Callable[[], bool]" = lambda: True,
) -> None:
    """End the session once :func:`_withdrawn` has a code, or this watch itself ends."""
    code = CODE_OFF
    try:
        while signed_in():
            if reason := await _grant(agent, name, [], session, converse=converse, acts=acts):
                if acts is not None and not await _grant(agent, name, [], session, converse=True):
                    _end_conversations(keeps_tasks=True)  # another gateway wrote the choice
                code = reason
                break
            await asyncio.sleep(CHECK_SECS)
    finally:
        _end(ended, code)


def _end(ended: "asyncio.Future[str]", code: str) -> None:
    if not ended.done():
        ended.set_result(code)


def end_open_sessions(code: str, *, keep: str = "") -> None:
    """On the loop. The owner withdrew what an open voice session needs: end each now, but
    not one over the provider called *keep*, which the owner picked again."""
    for agent, kept in list(_memories.items()):
        if kept.provider != keep:
            _forget(agent, kept)
    for ended, name in _open.items():
        if not keep or name != keep:
            _end(ended, code)


def _end_conversations(*, keeps_tasks: bool) -> None:
    """On the loop. The owner's newest choice lets no model talk by itself, or is another one
    about its acting than the open one began with: then the next one knows no word of what was said
    and still has the tasks (*keeps_tasks*), so that "stop everything" stops them."""
    for agent, kept in list(_memories.items()):
        _forget(agent, kept)
        if keeps_tasks:
            left = _memories[agent] = kept.tasks_alone()
            left.watch = asyncio.ensure_future(_keep(agent, kept.provider, left))
    for ended in _conversing:
        _end(ended, CODE_REVOKED)


def end_nova_sessions(agent: "DesktopAgent | None") -> None:
    """On the loop. The AWS confirmation of core's own provider changed: what listens now does so
    in the account confirmed before. The owner did it, so the next conversation asks it again.
    A start that *agent*'s panel was asked for before it, and that still waits, starts nothing."""
    from kiro_crew.duplex_nova import drop_keys

    drop_keys()
    for owner, kept in list(_memories.items()):
        if kept.provider == speech_providers.DUPLEX_BUILTIN:
            _forget(owner, kept)
    if agent is not None:
        agent.voice_consent += 1
        agent.in_background(agent.push())
    for ended, name in _open.items():
        if name == speech_providers.DUPLEX_BUILTIN:
            _end(ended, CODE_REVOKED)


async def api_voice_provider_get(request: web.Request) -> web.Response:
    """GET .../voice-provider: the providers this edition registers, and the picked one."""
    agent, refused = await _gate(request, OP_VOICE_PROVIDER_READ)
    if refused is not None or agent is None:
        return refused if refused is not None else _error("not_found", 404)
    return await _standing(presses=agent.voice_presses)


async def api_voice_provider_put(request: web.Request) -> web.Response:
    """PUT .../voice-provider: pick a registered provider, or none."""
    agent, refused = await _gate(request, OP_VOICE_PROVIDER)
    if refused is not None or agent is None:
        return refused if refused is not None else _error("not_found", 404)
    body, err = await read_bounded_json(request, max_bytes=MAX_BODY_BYTES)
    if err is not None or body is None:
        return err if err is not None else _error("invalid_json", 400)
    name = body.get("provider")
    provider = speech_providers.duplex_provider(name) if isinstance(name, str) else None
    if not isinstance(name, str) or (name and provider is None):
        return _error("invalid_provider", 400)
    converse = body.get("converse", False)
    if not isinstance(converse, bool) or (converse and not speech_providers.converses(provider)):
        return _error("invalid_converse", 400)
    acts = body.get("acts", False)
    if not isinstance(acts, bool) or (acts and not converse):
        return _error("invalid_acts", 400)
    over = body.get("over")
    if over is not None and (isinstance(over, bool) or not isinstance(over, int)):
        return _error("invalid_over", 400)
    if name and over is not None and over != agent.voice_presses:
        # Pressed before one that came meanwhile: it is no press of now, so it overtakes none.
        _audit(request, OP_VOICE_PROVIDER, "denied", "a later press")
        return await _standing()
    agent.voice_presses = press = agent.voice_presses + 1
    label = ""
    if name and await _preview_admits():  # to turn one off waits for no provider
        (row,) = await _rows((provider,))  # the name the owner saw on the button
        label = one_line(row["label"], 80) or name
    async with agent.voice_commit:
        late = bool(name) and press != agent.voice_presses
        if not late:
            if name and not await _preview_admits():
                _audit(request, OP_VOICE_PROVIDER, "denied", "feature preview off")
                return _error(ERR_OFF, 409)
            try:
                acted: "bool | None" = (await asyncio.to_thread(voice_choice.read)).acts
            except OSError:
                acted = None
            try:
                # With no time limit: what is answered, ended and audited is what the write did.
                await asyncio.to_thread(
                    voice_choice.choose, name, label, converse=converse, acts=acts
                )
            except OSError:
                logger.warning("could not record the duplex voice provider", exc_info=True)
                # Nothing changed, so nothing ends.
                return _error("config_write_failed", 500)
            end_open_sessions(CODE_REVOKED, keep=name)
            # An open one keeps the tools it began with, and its memory can hold words of the
            # screen, also once it was closed.
            if not converse or acts is not acted:
                _end_conversations(keeps_tasks=converse)
    if late:  # answered outside: it asks each provider, and a Turn off may wait for the lock
        _audit(request, OP_VOICE_PROVIDER, "denied", "a later press")
        return await _standing()
    agent.schedule_push()
    _audit(request, OP_VOICE_PROVIDER, "ok")
    return web.json_response({"chosen": name, "presses": press})


async def _standing(**more: int) -> web.Response:
    """The recorded choice, with the providers it is one of, and *more*."""
    try:
        record = await asyncio.to_thread(voice_choice.read)
    except OSError as exc:
        logger.warning("could not read the duplex voice choice (%s)", type(exc).__name__)
        return _error(ERR_UNREAD, 503)
    return web.json_response({**await _choice(record), **more})


async def _rows(providers: "tuple[Any, ...]") -> "list[dict[str, Any]]":
    """The capability row of each of *providers*, as the setup card shows it."""
    stt = (await asyncio.to_thread(KiroCrewConfig.load)).stt if providers else None
    return await speech_providers.registered_entries(providers, lambda _provider: stt)


async def _choice(record: voice_choice.Choice) -> "dict[str, object]":
    """The picked provider, every registered one, and a picked one this edition lacks."""
    providers = speech_providers.duplex_providers()
    rows = await _rows(providers)
    for row, provider in zip(rows, providers):
        said = redact_via_context(str(getattr(provider, "description", "")))
        # Once more on one line: a phrase a pattern names may stand there only now.
        said = redact_via_context(" ".join(said.split()))
        row["learn_more_url"] = speech_providers.learn_more_url(provider)
        row["converses"] = speech_providers.converses(provider)
        row["description"] = one_line(said, speech_providers.MAX_DESCRIPTION_CHARS) or ""
    here = speech_providers.duplex_provider(record.name) is not None
    return {
        "chosen": record.name if here else "",
        "converse": here and record.converse,
        "acts": here and record.acts,
        "missing": "" if here else record.label or record.name,
        "providers": rows,
    }
