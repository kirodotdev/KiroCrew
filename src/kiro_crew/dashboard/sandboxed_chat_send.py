"""The steps ``POST /api/chat`` takes for a sandboxed agent's send.

Each helper is one step of ``chat_api.chat_send._api_chat_send``, kept here so that
module stays under the file-line cap. The rules are ``sandboxed_internal_caller``'s:
a sandboxed agent sends to its own chats, or to a peer's as ``session_send`` does
(words only), and the chat it was judged on is judged again before each act.

The chat handlers' own names are read from the ``chat_handlers`` facade, the
namespace ``chat_send`` runs on, so a test patching one there reaches these too.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed

#: Request keys: the attested sender, and the ``(key, slot)`` :func:`admit` judged.
_SENDER = "sandboxed_chat_send.sender"
_ADMITTED = "sandboxed_chat_send.admitted"


async def sender(request: web.Request, state: Any, body: dict) -> tuple[str, bool, bool, bool, Any]:
    """``(cron_creator, agent_origin, person_send, outside, refusal)`` for a ``POST /api/chat``.

    A send is agent-origin when its body says so (``send_is_agent_origin``) or it
    comes from a sandboxed internal caller that is not a cron. The secret alone does
    not make a sandboxed process the person: its send must name an attested session,
    and what it sends is no more the owner's crew's than the turn it runs in.

    A PERSON typed the send when it is not an app token, nor a hub conductor's send
    marked agent-origin (the ``crew`` actor's turn), nor a script cron's
    ``send_to_session``, whose ``cron:`` key the transport attests. A person's send
    is noted (``note_person_send``) and warms the embedder, so the model loads before
    the build asks for a vector.
    """
    from kiro_crew.dashboard import chat_handlers as _ch
    from kiro_crew.dashboard.agent_origin import note_person_send, send_is_agent_origin

    agent_origin = send_is_agent_origin(body)
    cron_creator = await _ch.cron_slot_creator(request)
    outside = False
    if not cron_creator and await _sandboxed.is_sandboxed_internal_caller(request):
        if (refused := await _sandboxed.chat_send_refusal(request)) is not None:
            return cron_creator, agent_origin, False, False, refused
        from kiro_crew.dashboard import outside_text

        session = await _sandboxed.attested_session(request)
        request[_SENDER] = session
        agent_origin, outside = True, outside_text.sender_is_outside(state, session)
    person_send = not request.get("app", "") and not agent_origin and not cron_creator
    note_person_send(state, person_send, request)
    from kiro_crew.embeddings_shared import warm_embedder_for_person_soon as _warm  # no focus frame

    if person_send:
        _warm()
    return cron_creator, agent_origin, person_send, outside, None


def agent_text(message: str) -> str:
    """*message* redacted as the queue drain redacts a non-user entry.

    An agent-origin send is not the session's own human's words (``queue_drain``,
    ``deliver_as_typed``): the ``user`` row is served unredacted, and this text is
    that row and the turn's input, as queued.
    """
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    message, _ = redact_exfiltration_urls(message)
    message, _ = redact_credentials(message)
    return message


async def admit(request: web.Request, key: str) -> web.Response | None:
    """Judge the chat *key* names for the sender: the key the send lands in, the
    fold ``chat_names.usable`` made."""
    session = request.get(_SENDER, "")
    if not (session and key):
        return None
    if refused := await _sandboxed.chat_target_refusal(request, key, session):
        return refused
    request[_ADMITTED] = (key, request.get(_sandboxed.OBSERVED_KEY))
    return None


def changed_before_mint(request: web.Request, state: Any) -> web.Response | None:
    """Synchronously before the mint: a slot opened or replaced under the admitted key
    during the awaits since :func:`admit` is not the one judged."""
    if (admitted := request.get(_ADMITTED)) is None:
        return None
    key, slot = admitted
    return _sandboxed.chat_target_changed(request, state, key, request[_SENDER], slot)


def adopt(request: web.Request, state: Any, slot: Any) -> web.Response | None:
    """Stamp the chat this send just opened as the sender's, or refuse it.

    It is one the agent opened, so its next send reaches it; its session is pinned
    now, before any await, for the delivery rechecks.
    """
    if not (session := request.get(_SENDER, "")):
        return None
    from kiro_crew.dashboard import chat_handlers as _ch

    if bound := _sandboxed.minted_channel_refusal(request, slot, session):
        return bound
    slot._created_by = _sandboxed.creator_key(state, session)
    _sandboxed.note_opened(state, slot, session)
    request[_sandboxed.ADMITTED_KEY] = _ch.effective_session_key(slot)
    return None


async def peer_send(
    request: web.Request, slot: Any, body: dict, agent: str, message: str, user_meta: Any
) -> tuple[bool, web.Response | None, Any]:
    """``(peer, refusal, user_meta)`` for a send another session admitted as a peer.

    A peer send (``session_send``'s rule) carries words only: no settings, no
    harness command, no answer (answering a question is the chat's own person's or
    agent's to do), and no ``mid`` (the gateway mints the row id for a turn sent
    onto another's session). It also sends no steer and streams its own turn only.
    """
    if request.get(_sandboxed.PEER_SEND_KEY) is None:
        return False, None, user_meta
    from kiro_crew.dashboard import chat_handlers as _ch

    if _ch._send_binds_agent(agent, slot) or _ch._send_writes_persona(body):
        why = "a peer send may not change settings"
    elif await _ch._send_harness_command(message, request.app["state"], slot):
        why = "a peer send may not run a command"
    elif body.get("answers") is not None:
        why = "a peer send may not answer"
    else:
        if user_meta is not None and "mid" in user_meta:
            user_meta = {k: v for k, v in user_meta.items() if k != "mid"} or None
        return True, None, user_meta
    await _sandboxed.audit(request, request.get(_SENDER, ""), why)
    refused = web.json_response(
        {"error": "a peer send carries words only", "code": "peer_send_settings"}, status=403
    )
    return True, refused, user_meta


async def recheck(
    request: web.Request,
    slot: Any,
    cleanup: Callable[[Any], Awaitable[None]] | None = None,
    held: Any = None,
) -> web.Response | None:
    """The sender's chat judged again (``peer_send_recheck``); on a refusal,
    ``await cleanup(held)`` first. Never yields when the chat is unchanged."""
    state = request.app["state"]
    changed = _sandboxed.peer_send_recheck(request, state, slot, request.get(_SENDER, ""))
    if changed is not None and cleanup is not None:
        await cleanup(held)
    return changed
