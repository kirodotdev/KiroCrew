"""What Kiro's engine says while it waits to send a limited request again.

A request that Kiro limits does not fail its prompt at once. The engine waits and sends
it again, a few times, and the prompt fails only when those tries run out. Once a wait
passes 2 s the engine says so in a ``_kiro/system/notify`` notification, whose params
are ``{"level", "message"}`` (engine 0.66.179)::

    You're sending requests faster than your rate limit allows. Retrying in 8 seconds.
    <model> is experiencing high load.
    Your organization's gateway is limiting requests. Retrying in 8 seconds.

:func:`read_wait_notice` reads those three into a :class:`WaitNotice`. The frame has no
kind field and the method also carries notices that are not waits (an MCP server that
did not connect, a model change), so the sentence decides, and any other notice stays
unread as before. A sentence a later engine words differently is unread too: the chat
then shows no row, and nothing else depends on it.

The frame names no session. An engine process that serves several sessions sends one
frame and the runtime hands it to each of them, so nothing says which one waits. That is
why a row made from it states a fact about the account, the model or the gateway, never
about the chat that shows it. It is counted once, where the reader loop first sees it
(:func:`count_wait`), and it never feeds the request limit gate: the engine is already
holding that request back, and a wait of a few seconds is no reason to hold every other
prompt for the gate's 30.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from kiro_crew.acp.request_limit_gate import count_limited
from kiro_crew.acp.types import EVENT_HARNESS_NOTICE, AcpEvent, JsonRpcMessage
from kiro_crew.metrics.events import (
    KIRO_LIMIT_CAUSE_GATEWAY,
    KIRO_LIMIT_CAUSE_MODEL_LOAD,
    KIRO_LIMIT_CAUSE_USER_LIMIT,
    KIRO_LIMIT_OUTCOME_RETRYING,
)

#: The engine's notification for a line of text it wants a person to see.
METHOD_KAS_SYSTEM_NOTIFY = "_kiro/system/notify"

#: :attr:`WaitNotice.kind`.
NOTICE_KIND_ENGINE_WAIT = "engine_wait"

#: The longest message read. The engine's own sentences are under 200 characters.
_MESSAGE_MAX_CHARS = 512

#: Both of the engine's per-user sentences: requests, and credits.
_RE_USER_LIMIT = re.compile(
    r"faster than your rate limit allows\. Retrying in (?P<count>\d{1,4}) (?P<unit>second|minute)s?\."
)
_RE_MODEL_LOAD = re.compile(r"^(?P<model>.{1,120}?) is experiencing high load\b")
_RE_GATEWAY = re.compile(r"^Your organization.s gateway is limiting requests\b")

#: What the engine calls a model it has no name for.
_UNNAMED_MODEL = "The selected model"


@dataclass(frozen=True)
class WaitNotice:
    """The engine waits before it sends a limited request again.

    *cause* is a ``KIRO_LIMIT_CAUSE_*``. *seconds* is the wait it announced, set for the
    per-user limit only. *model* is the model's name as the engine words it, set for a
    busy model only and empty when the engine named none.
    """

    cause: str
    seconds: int = 0
    model: str = ""
    kind: str = NOTICE_KIND_ENGINE_WAIT


def read_wait_notice(msg: JsonRpcMessage) -> WaitNotice | None:
    """The wait *msg* announces, or None when it is any other frame."""
    if msg.id is not None or msg.method != METHOD_KAS_SYSTEM_NOTIFY:
        return None
    message = msg.params.get("message") if isinstance(msg.params, dict) else None
    if not isinstance(message, str) or len(message) > _MESSAGE_MAX_CHARS:
        return None
    limit = _RE_USER_LIMIT.search(message)
    if limit is not None:
        seconds = int(limit["count"]) * (60 if limit["unit"] == "minute" else 1)
        return WaitNotice(KIRO_LIMIT_CAUSE_USER_LIMIT, seconds=seconds)
    busy = _RE_MODEL_LOAD.search(message)
    if busy is not None:
        model = "" if busy["model"] == _UNNAMED_MODEL else busy["model"]
        return WaitNotice(KIRO_LIMIT_CAUSE_MODEL_LOAD, model=model)
    if _RE_GATEWAY.search(message):
        return WaitNotice(KIRO_LIMIT_CAUSE_GATEWAY)
    return None


def count_wait(msg: JsonRpcMessage) -> None:
    """Count the wait *msg* announces, if it announces one.

    For the runtime's reader loop, which sees each frame once however many sessions
    it hands it to.
    """
    notice = read_wait_notice(msg)
    if notice is not None:
        count_limited(notice.cause, KIRO_LIMIT_OUTCOME_RETRYING)


def wait_event(msg: JsonRpcMessage) -> AcpEvent | None:
    """The ``EVENT_HARNESS_NOTICE`` a turn yields for *msg*, or None when it is no wait.

    ``runtime_global`` even on an engine that serves one session: a request Kiro refused
    is no answer to the prompt, so no consumer may count it as the session's own event
    (a sub-agent whose prompt got none is sent again under its own budget).
    """
    notice = read_wait_notice(msg)
    if notice is None:
        return None
    return AcpEvent(kind=EVENT_HARNESS_NOTICE, harness_notice=notice, runtime_global=True)
