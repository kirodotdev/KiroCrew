"""The desktop agent's duplex voice session, and the provider the owner picks for it.

* ``GET /api/computer-use/desktop-agent/voice?provider=<name>``: the WebSocket of one voice
  session (:mod:`kiro_crew.dashboard.duplex_voice`) over the provider the conversation
  opened with. Origin check, the desktop agent's own gate, then Computer Use, the preview
  and voice input on and that provider still the owner's choice, else an ``error`` frame.
* ``GET`` and ``PUT .../voice-provider``: the providers this edition registers, the owner's
  choice, and a picked one this edition lacks. The PUT is the only writer that picks one
  (:mod:`kiro_crew.computer_use.desktop_agent.voice_choice`), and ends the open sessions of any other.

A session also ends when Computer Use, the preview or voice input goes off.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import WSCloseCode, web

from kiro_crew import speech_providers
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
from kiro_crew.dashboard.handlers._shared import read_bounded_json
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
#: Two: the panel opens the next session before it lets the last one go.
MAX_SESSIONS = 2
MAX_FRAME_BYTES = 128 * 1024
CHECK_SECS = 1.5
#: How long one check of the grants may take. Only a disk that hangs takes this long.
ANSWER_SECS = 5.0

#: The open sessions' end signals, each with the name of its provider.
_open: "dict[asyncio.Future[str], str]" = {}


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
    try:
        # Read after the session can be ended, so a change made meanwhile ends it.
        admitted: list[Any] = []
        code = await _grant(agent, name, admitted)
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


def _withdrawn(agent: DesktopAgent, name: str, admitted: "list[Any]", session: Any = None) -> str:
    """BLOCKING. The code a session over the provider called *name* ends with now, or ``""``.
    Read from the files as they are, not from a snapshot that follows them. Without Computer
    Use (a policy included), the preview or voice input nothing may listen.
    *admitted* gets the provider and the ``stt`` config, so nothing is read again after it.
    An open *session* of core's own provider runs in the account the owner had confirmed, and
    only while that very confirmation stands; its start asks for one itself."""
    facts, cfg = agent.read_facts(), KiroCrewConfig.load()
    if not (facts.computer_use_on and panel.preview_on(cfg) and panel.voice_input(cfg)):
        return CODE_OFF
    provider = speech_providers.duplex_provider(name)
    if provider is None or voice_choice.read().name != name:
        return CODE_REVOKED
    if name == speech_providers.DUPLEX_BUILTIN and session is not None:
        if not session.still_confirmed():
            return CODE_REVOKED
    admitted[:] = provider, cfg.stt
    return ""


async def _grant(agent: DesktopAgent, name: str, admitted: "list[Any]", session: Any = None) -> str:
    """:func:`_withdrawn`, off the loop. A check that raises or does not answer is a no."""
    try:
        return await bounded(
            lambda: asyncio.to_thread(_withdrawn, agent, name, admitted, session), ANSWER_SECS
        )
    except Exception as exc:
        logger.warning("a microphone check failed (%s); the session ends", type(exc).__name__)
        return CODE_OFF


async def _end_with_grants(
    agent: DesktopAgent, name: str, ended: "asyncio.Future[str]", session: Any
) -> None:
    """End the session once :func:`_withdrawn` has a code, or this watch itself ends."""
    code = CODE_OFF
    try:
        while not (reason := await _grant(agent, name, [], session)):
            await asyncio.sleep(CHECK_SECS)
        code = reason
    finally:
        _end(ended, code)


def _end(ended: "asyncio.Future[str]", code: str) -> None:
    if not ended.done():
        ended.set_result(code)


def end_open_sessions(code: str, *, keep: str = "") -> None:
    """On the loop. The owner withdrew what an open voice session needs: end each now, but
    not one over the provider called *keep*, which the owner picked again."""
    for ended, name in _open.items():
        if not keep or name != keep:
            _end(ended, code)


def end_nova_sessions() -> None:
    """On the loop. The AWS confirmation of core's own provider changed: what listens now does so
    in the account confirmed before. The owner did it, so the next conversation asks it again."""
    for ended, name in _open.items():
        if name == speech_providers.DUPLEX_BUILTIN:
            _end(ended, CODE_REVOKED)


async def api_voice_provider_get(request: web.Request) -> web.Response:
    """GET .../voice-provider: the providers this edition registers, and the picked one."""
    agent, refused = await _gate(request, OP_VOICE_PROVIDER_READ)
    if refused is not None or agent is None:
        return refused if refused is not None else _error("not_found", 404)
    return await _standing()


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
                # With no time limit: what is answered, ended and audited is what the write did.
                await asyncio.to_thread(voice_choice.choose, name, label)
            except OSError:
                logger.warning("could not record the duplex voice provider", exc_info=True)
                # Nothing changed, so nothing ends.
                return _error("config_write_failed", 500)
            end_open_sessions(CODE_REVOKED, keep=name)
    if late:  # answered outside: it asks each provider, and a Turn off may wait for the lock
        _audit(request, OP_VOICE_PROVIDER, "denied", "a later press")
        return await _standing()
    agent.schedule_push()
    _audit(request, OP_VOICE_PROVIDER, "ok")
    return web.json_response({"chosen": name})


async def _standing() -> web.Response:
    """The recorded choice, with the providers it is one of."""
    try:
        record = await asyncio.to_thread(voice_choice.read)
    except OSError as exc:
        logger.warning("could not read the duplex voice choice (%s)", type(exc).__name__)
        return _error(ERR_UNREAD, 503)
    return web.json_response(await _choice(record))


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
        row["description"] = one_line(said, speech_providers.MAX_DESCRIPTION_CHARS) or ""
    here = speech_providers.duplex_provider(record.name) is not None
    return {
        "chosen": record.name if here else "",
        "missing": "" if here else record.label or record.name,
        "providers": rows,
    }
