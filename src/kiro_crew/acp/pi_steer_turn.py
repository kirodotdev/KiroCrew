"""pi's mid-turn steer on ``AcpClient``: the sealed-file channel to Crew's gate extension.

The channel itself, and the security boundary it keeps, is
:mod:`kiro_crew.acp.harness.pi_steer`. This module is the client's half: it opens the
channel for each prompt turn, writes a steer only while that turn is open, reads the
extension's consumed notification back out of the turn's stream, and removes every
steer file when the turn closes.

Every function here takes the client as its first argument and keeps its state in
the fields ``AcpClient.__init__`` creates: ``_pi_steer_turn`` (the open turn's request
id, or ``None``), ``_pi_steers_pending`` (sequence number -> the wrapped text the
caller's pending entry is matched by) and ``_pi_steer_lock`` (serializes a write
against the turn's close, so no file is written after its turn closed). The
channel, the gate nonce and the backend are read with a default, because every
client reaches these entry points. Only a pi launch mints the channel; a strands
launch sets the gate nonce too, which is why :func:`model_error` checks the backend.

It also reads the extension's report of a failed model call (:func:`model_error`),
which names the provider and model, and fails the turn with it: pi-acp 0.0.35 ends
that turn as an empty reply, and 0.0.36 with a JSON-RPC internal error carrying pi's
text alone (:func:`raise_prompt_error`).

Fields read: ``backend``, ``_pi_steer_channel``, ``_pi_gate_nonce``, ``_session_id``,
``_turn_done``, ``_cancelled``. Written: ``_last_steer_monotonic`` (:func:`steer`),
``_last_stop_reason`` (:func:`raise_model_error`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from typing import TYPE_CHECKING, Any, NoReturn

from kiro_crew.acp.harness.pi_steer import model_error_line, steer_echo_seq
from kiro_crew.acp.transport_errors import _raise_acp_error
from kiro_crew.acp.types import (
    EVENT_STEER_CONSUMED,
    MAX_STEERING_ANSWERS,
    MAX_STEERING_TEXT_CHARS,
    UPDATE_AGENT_MESSAGE_CHUNK,
    AcpEvent,
    JsonRpcMessage,
    wrap_user_message,
)
from kiro_crew.acp_backends import ACP_BACKEND_PI

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

logger = logging.getLogger("kiro_crew.acp.client")


def ready(client: AcpClient) -> bool:
    """Whether this session's pi launch minted a steer channel."""
    return getattr(client, "_pi_steer_channel", None) is not None


def open_turn(client: AcpClient, req_id: int) -> None:
    """Open the channel for prompt turn *req_id*: steers written from now aim at it."""
    if not ready(client):
        return
    client._pi_steer_turn = req_id
    client._pi_steers_pending.clear()


async def close_turn(client: AcpClient, req_id: int) -> None:
    """Close turn *req_id*: no steer is written for it after this, and none is left.

    Every steer file the channel wrote is removed, whether the extension read it or
    not: one it did not read by now is the caller's to queue, and must not be read
    into a later turn. Under the write lock, so a write in flight lands first and is
    removed with the rest.
    """
    channel = getattr(client, "_pi_steer_channel", None)
    if channel is None:
        return
    async with client._pi_steer_lock:
        if client._pi_steer_turn not in (req_id, None):
            # A later turn is open (this close is a late ``finally``): its files
            # are its own, and its terminal removes them.
            return
        client._pi_steer_turn = None
        client._pi_steers_pending.clear()
        try:
            await asyncio.to_thread(channel.discard)
        except OSError as exc:
            logger.warning("pi steer files not removed: %s", type(exc).__name__)


async def _undo_write(channel: Any, write: asyncio.Future[int], seq: int) -> None:
    """Wait out a write its caller stopped waiting for, then remove what it wrote.

    Every further cancel is absorbed until both are done, still under the write lock,
    so the file cannot land after the lock is released and outlive its turn.
    """
    while not write.done():
        with suppress(asyncio.CancelledError):
            await asyncio.shield(write)
    if not write.cancelled():
        write.exception()  # retrieved, so a failed write never logs as unhandled
    remove = asyncio.ensure_future(asyncio.to_thread(channel.remove, seq))
    while not remove.done():
        with suppress(asyncio.CancelledError):
            await asyncio.shield(remove)
    if not remove.cancelled() and remove.exception() is not None:
        logger.warning("pi steer file not removed: %s", type(remove.exception()).__name__)


async def steer(client: AcpClient, text: str) -> bool:
    """Write *text* as a steer for the open turn; True when it was written.

    True means the extension can read it before the turn's next model call, not that
    it has: the extension's consumed notification is what reports it
    (:func:`echo_event`), and a steer the turn ends without reading is left to the
    caller's pending entry, which queues it (``steer_needs_loss_recovery``). False --
    no open turn, a cancelled or ended one, text over the bound, too many steers
    already waiting, or a write that failed -- sends the caller down its queue path.
    """
    channel = getattr(client, "_pi_steer_channel", None)
    if channel is None:
        return False
    aimed_at = client._pi_steer_turn
    if aimed_at is None or not client._session_id:
        return False
    if len(text) > MAX_STEERING_TEXT_CHARS:
        return False
    wrapped = wrap_user_message(text)
    async with client._pi_steer_lock:
        pending = client._pi_steers_pending
        if (
            client._pi_steer_turn != aimed_at
            or client._turn_done.is_set()
            or client._cancelled
            or len(pending) >= MAX_STEERING_ANSWERS
        ):
            return False
        # Registered BEFORE the write: the read loop can see the extension's
        # notification before this coroutine resumes from the thread.
        expected = channel.seq + 1
        pending[expected] = wrapped
        write = asyncio.ensure_future(asyncio.to_thread(channel.publish, client._session_id, text))
        try:
            # Shielded: the thread runs on if this call is cancelled, so the write
            # is waited out here, still under the lock, and undone.
            await asyncio.shield(write)
        except asyncio.CancelledError:
            pending.pop(expected, None)
            await _undo_write(channel, write, expected)
            raise
        except Exception as exc:
            pending.pop(expected, None)
            logger.info("pi steer not written: %s", type(exc).__name__)
            return False
    client._last_steer_monotonic = time.monotonic()
    return True


def _notify_text(msg: JsonRpcMessage) -> str | None:
    """The text of a pi-acp NOTIFY chunk, else ``None``.

    An ``agent_message_chunk`` carrying ``_meta.piAcp.notify``, which only an extension
    dialog produces, never model text.
    """
    params: Any = msg.params if isinstance(msg.params, dict) else {}
    update = params.get("update")
    if not isinstance(update, dict) or update.get("sessionUpdate") != UPDATE_AGENT_MESSAGE_CHUNK:
        return None
    meta = update.get("_meta")
    pi_acp = meta.get("piAcp") if isinstance(meta, dict) else None
    if not isinstance(pi_acp, dict) or "notify" not in pi_acp:
        return None
    content = update.get("content")
    text = content.get("text") if isinstance(content, dict) else None
    return text if isinstance(text, str) else None


def model_error(client: AcpClient, msg: JsonRpcMessage) -> str | None:
    """The failure line of the extension's failed-model-call notification, else ``None``.

    Read only on a pi client with its launch's gate nonce, only off a NOTIFY chunk, and
    only under that nonce. The frame carries no text for the turn.
    """
    nonce: str = getattr(client, "_pi_gate_nonce", "") or ""
    is_pi = getattr(client, "backend", None) == ACP_BACKEND_PI
    text = _notify_text(msg) if is_pi and nonce else None
    return None if text is None else model_error_line(text, nonce)


def raise_model_error(client: AcpClient, line: str) -> NoReturn:
    """Fail the turn with *line*, the extension's report of its failed model call.

    Raised through the shared classifier, as a JSON-RPC provider error would be, so
    its wording and transient verdict are every other harness's.
    """
    client._last_stop_reason = ""
    error = {"code": -32603, "message": "Internal error", "data": line}
    _raise_acp_error(error, client._advertised_model_ids(), backend=client.backend)
    raise AssertionError("unreachable: _raise_acp_error always raises")


def raise_prompt_error(client: AcpClient, error: Any, line: str | None) -> NoReturn:
    """Fail the turn whose prompt answered the JSON-RPC *error*.

    *line* is the extension's report of the turn's failed model call, read on a pi
    client only (:func:`model_error`); without one, *error* goes to the shared
    classifier as on every backend. pi-acp 0.0.36 answers a failed model call with
    pi's error text alone, as an internal error (-32603), so the report, which also
    names the provider and model, is what that turn fails with, as when the prompt
    answers ``end_turn``. Any other answer, such as pi-acp's authentication-required
    one (-32000), still goes to the classifier, which reads it as a sign-in error.
    """
    if line is not None and isinstance(error, dict) and error.get("code") == -32603:
        raise_model_error(client, line)
    _raise_acp_error(error, client._advertised_model_ids(), backend=client.backend)
    raise AssertionError("unreachable: _raise_acp_error always raises")


def echo_event(client: AcpClient, msg: JsonRpcMessage) -> AcpEvent | None | bool:
    """Read the extension's consumed notification for a steer of this turn.

    ``False`` when *msg* is not one (the caller handles it as before). Otherwise the
    frame is the extension's own and carries no text for the turn: ``None`` when it
    names no steer still pending, or ``EVENT_STEER_CONSUMED`` with the pending
    entry's wrapped text. Only a pi-acp NOTIFY chunk counts -- an
    ``agent_message_chunk`` carrying ``_meta.piAcp.notify``, which only an extension
    dialog produces, never model text -- and only with this launch's nonce.
    """
    channel = getattr(client, "_pi_steer_channel", None)
    if channel is None:
        return False
    text = _notify_text(msg)
    if text is None:
        return False
    seq = steer_echo_seq(text, channel.nonce)
    if seq is None:
        return False
    wrapped = client._pi_steers_pending.pop(seq, None)
    if wrapped is None:
        return None
    return AcpEvent(kind=EVENT_STEER_CONSUMED, text=wrapped)
