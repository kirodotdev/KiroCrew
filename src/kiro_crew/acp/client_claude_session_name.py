"""The name a claude session carries: Crew's own, which costs no model request.

Claude Code lists a session by its title and addresses it by the same one
(``claude --resume``, ``ListAgents``, ``SendMessage``). An unnamed session is titled from its
first prompt by a model request that carries the whole prompt. So Crew names each session
it creates: the ``session/new`` envelope carries the name as the Agent SDK's
``options.title``, which also stops that request, so the start sends no request of its own
and waits for none. ``session/set_title`` renames the running session when Crew stores
another title for its chat (:mod:`kiro_crew.session_names`): each rename reads the stored
title itself, one at a time, so the last one sent is the title on disk whatever order the
titles were announced in. A session that was restored or
forked is sent no name at its start, because it keeps the title it has. The steps that wrap
a shared seam (``session/new``, ``rekey``, the frame reader) are in
:mod:`kiro_crew.acp.client_claude_mode_seams`.

Each function here whose first parameter is ``self`` is a ``ClaudeAcpClient`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_claude_name_loop``, ``_claude_name_tasks``,
``_claude_named_as``, ``_claude_title_requests``.

Instance fields read: ``_claude_name_lock``, ``_session_id``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

from kiro_crew import session_names
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.types import METHOD_SESSION_SET_TITLE, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CREW_NAMES_SESSION
from kiro_crew.platform.context import redact_log_via_context

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient

logger = logging.getLogger("kiro_crew.acp.client")

#: The most renames whose answer a client still looks for, the newest ones: a process that
#: takes renames and answers none must not make it keep every title.
_OPEN_RENAMES_MAX = 8


def takes_crew_name(client: ClaudeAcpClient) -> bool:
    """Whether this session's harness takes its name from Crew: a member of
    ``ACP_BACKENDS_CREW_NAMES_SESSION`` whose handshake advertised ``session/set_title``."""
    return (
        client.backend in ACP_BACKENDS_CREW_NAMES_SESSION
        and client._claude_session_title_advertised()
    )


def _claude_session_title_advertised(self: ClaudeAcpClient) -> bool:
    """Whether this process's handshake advertised ``session/set_title``."""
    return claude_mod.advertises_session_title(self.initialize_result.get("agentCapabilities"))


async def _prepare_claude_session_name(self: ClaudeAcpClient) -> None:
    """Follow the chat's titles, and read the session's name off the loop, before its
    envelope."""
    self._claude_name_loop = asyncio.get_running_loop()
    self._claude_title_requests.clear()  # the session they renamed is gone
    session_names.follow_titles(self)
    async with self._claude_name_lock:
        self._claude_named_as = await _stored_name(self) or claude_mod.session_title("")


async def _stored_name(client: ClaudeAcpClient) -> str:
    """The name of this session as Crew's files have it now, ``""`` when they could not be
    read."""
    label = await asyncio.to_thread(session_names.session_label, client._session_key or "")
    return "" if label is None else claude_mod.session_title(label)


def crew_title_stored(self: ClaudeAcpClient) -> None:
    """Rename the session for its chat's stored title (``session_names.NamedSession``)."""
    loop = self._claude_name_loop
    if loop is not None:
        with contextlib.suppress(RuntimeError):  # the loop has closed, and the session with it
            loop.call_soon_threadsafe(self._follow_claude_name)


def _follow_claude_name(self: ClaudeAcpClient) -> None:
    """Give the running session the name Crew has stored for it, when it carries another.

    With no session open yet there is nothing to rename: the start calls this as its last
    step. The rename runs in the background and nothing waits for it, because the session
    runs on without it.
    """
    if not self._session_id or not takes_crew_name(self):
        return
    task = asyncio.ensure_future(_rename_to_stored(self))
    self._claude_name_tasks.add(task)
    task.add_done_callback(self._claude_name_tasks.discard)


async def _rename_to_stored(client: ClaudeAcpClient) -> None:
    """Send one rename, if the stored name is another, and note a failure instead of
    raising it.

    A name that failed is forgotten (:func:`_not_renamed`), so the next save of the title
    sends it again.
    """
    name = ""
    session_id: str | None = None
    try:
        # One read at a time, and none that began before the title was stored.
        async with client._claude_name_lock:
            name = await _stored_name(client)
            session_id = client._session_id
            if not name or not session_id or name == client._claude_named_as:
                return
            client._claude_named_as = name
        await client._claude_send_session_title(session_id, name)
    except Exception as exc:  # noqa: BLE001 - no caller waits; the next reader reports a death
        _not_renamed(client, session_id, name, exc)


def _not_renamed(
    client: ClaudeAcpClient, session_id: str | None, name: str, reason: object
) -> None:
    """The session did not take *name*: log it, and clear it, so a later save sends it again.

    A newer name sent meanwhile is another rename's, and stays.
    """
    if client._claude_named_as == name:
        client._claude_named_as = ""
    logger.debug(
        "claude session %s was not renamed: %s", session_id, redact_log_via_context(str(reason))
    )


async def _claude_send_session_title(self: ClaudeAcpClient, session_id: str, title: str) -> None:
    """``session/set_title`` on this client's own process, answered to
    :meth:`_take_claude_title_answer`."""
    waiting = self._claude_title_requests
    sent: list[int] = []

    def _register(request_id: int) -> None:
        sent.append(request_id)
        waiting[request_id] = title
        if len(waiting) > _OPEN_RENAMES_MAX:
            del waiting[next(iter(waiting))]

    try:
        await self._send_request(
            METHOD_SESSION_SET_TITLE,
            {"sessionId": session_id, "title": title},
            on_id=_register,
        )
    except Exception:
        for request_id in sent:  # not written, so nothing answers it
            waiting.pop(request_id, None)
        raise


def _take_claude_title_answer(self: ClaudeAcpClient, msg: JsonRpcMessage) -> bool:
    """Whether *msg* answers a rename. Nothing waits for that answer, so whichever reader
    met it reads on without it."""
    if msg.method is not None or not isinstance(msg.id, int):
        return False
    name = self._claude_title_requests.pop(msg.id, None)
    if name is None:
        return False
    if msg.error:
        _not_renamed(self, self._session_id, name, msg.error)
    return True
