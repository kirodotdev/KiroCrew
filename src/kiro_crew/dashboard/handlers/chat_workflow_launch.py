"""``POST /api/chat/slots/{slot}/workflow-launch``: the person's "Use workflows" pick for one chat.

Body ``{"value": <a value id the chat offers>}``. What a chat offers is the
``workflow_launch`` field of ``GET /api/chat/slots/{slot}/selection-capabilities``
(:func:`kiro_crew.kas_workflows.launch_setting.capability`).

A pick is kept as a setting of its chat (``_ChatSlot.workflow_launch``) and remembered as
the value new chats start on (:func:`launch_setting.remember_pick`).

- A chat whose live Kiro Agent session offers the option is written at once with
  ``session/set_config_option``, and the answer is the option as the agent's reply
  reads back. The pick is kept and remembered only when the read-back is the picked
  value; when it could not be remembered, the answer says so with ``"not_saved": true``.
- A chat with no session running keeps the pick for its next session, which takes it
  before its first prompt (:func:`launch_setting.apply_pick`). A session a background
  start is bringing up meanwhile read the older pick, so that start removes it when it
  ends, as for a model picked then (``eager_spawn._slot_binding``).

The dashboard owner's alone, so an agent's own pick is never remembered: an app
token gets 403 ``dashboard_user_required`` (written to the audit log as denied) and
any other caller the owner gate's 403.
Refusals, none of which changes or remembers anything: 404 for an unknown chat, 400
``invalid_value`` for a value the chat does not offer, 409
``workflow_launch_not_offered`` when the chat offers no such option, 409
``turn_in_flight`` while a turn runs on the chat's session or another holder has its
turn lease (the write's reply wait would read the agent's output beside the turn),
502 ``workflow_launch_refused`` when Kiro Agent refuses the write, and 500
``workflow_launch_not_saved`` when a chat with no session running could not save the pick.
502 ``workflow_launch_unconfirmed`` answers a write that got no reply: Kiro Agent may have
taken it, and nothing is kept or remembered.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

from aiohttp import web

logger = logging.getLogger(__name__)

_OPERATION = "chat.slot_workflow_launch"


def _refused(error: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _keep_pick(state: Any, session_key: str, value: str) -> None:
    """Keep *value* as the own pick of the chat on *session_key*, in each of its slots."""
    from kiro_crew.dashboard.slot_approval_seed import _slots_on

    for slot in _slots_on(state, session_key):
        slot.workflow_launch = value
        slot._dirty = True


def own_pick_reader(state: Any) -> Callable[[str], str]:
    """How a session start reads its chat's own pick (``launch_setting.install_own_picks``)."""
    from kiro_crew.dashboard.slot_approval_seed import _slots_on

    def read(session_key: str) -> str:
        picks = (slot.workflow_launch for slot in _slots_on(state, session_key))
        return next((pick for pick in picks if pick), "")

    return read


async def api_chat_slot_workflow_launch(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/workflow-launch — set one chat's "Use workflows" value.

    Answers ``{"ok": true, "workflow_launch": {...}}`` with the chat's option as it now
    reads (no ``workflow_launch`` key when the agent's reply dropped the option), and
    ``"not_saved": true`` beside it when the live session took the value but the pick
    could not be remembered: this chat keeps it, and new chats start as if it had not
    been picked.
    """
    from kiro_crew.acp.client import AcpProcessDied, AcpTimeoutError
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers._shared import (
        read_bounded_json,
        require_owner_dashboard_request,
    )
    from kiro_crew.dashboard.slot_ownership import slot_not_found
    from kiro_crew.kas_workflows import launch_setting

    if request.get("app"):
        from kiro_crew.dashboard.handlers.workflows import _audit_authorization
        from kiro_crew.sel import sel_is_warm

        error = "app tokens cannot set a chat's Use workflows value"
        # A cold log retries its set-up on the calling thread, so its row goes off the loop.
        if sel_is_warm():
            _audit_authorization(request, _OPERATION, "denied", error=error)
        else:
            await asyncio.to_thread(
                _audit_authorization, request, _OPERATION, "denied", error=error
            )
        return _refused("dashboard user required", "dashboard_user_required", 403)
    denied = await require_owner_dashboard_request(request, _OPERATION)
    if denied is not None:
        return denied
    state = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if slot is None:
        return slot_not_found()
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    value = body.get("value")
    if not launch_setting.valid_value(value):
        return _refused("value must be a workflow use value id", "invalid_value", 400)
    order = launch_setting.accept_pick()
    # The lock order and re-checks of the session switches (slot_effort): a model
    # switch on the same session must not run its own config write beside this one.
    async with contextlib.AsyncExitStack() as stack:
        await stack.enter_async_context(slot._lock)
        if ch._slot_replaced_while_queued(state, slot, name, request, _OPERATION):
            return slot_not_found()
        session_key = effective_session_key(slot)
        await stack.enter_async_context(ch._slot_switch_session_lock(session_key))
        if ch._slot_replaced_while_queued(state, slot, name, request, _OPERATION):
            return slot_not_found()
        provider = state.sessions.get_provider(session_key)
        if isinstance(provider, ch.AcpProvider):
            backend = provider.capabilities.backend
        else:
            from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

            try:
                backend = await ch._configured_backend_for_slot(slot)
            except CrewmateHarnessUnavailable as exc:
                return _refused(str(exc), exc.code, 409)
        earlier = slot.workflow_launch
        offer = await launch_setting.capability(provider, session_key, backend, own_pick=earlier)
        if offer is None:
            return _refused(
                "this chat offers no Use workflows choice", "workflow_launch_not_offered", 409
            )
        if value not in [entry["value"] for entry in offer["options"]]:
            return _refused("this chat does not offer that value", "invalid_value", 400)
        if ch._switch_target_busy(state, slot, session_key, provider):
            return _refused("a turn is in flight", "turn_in_flight", 409)
        session = launch_setting.live_session(provider)
        if session is None:
            # Kept before the save's await, so a background start that begins or ends
            # meanwhile takes this pick or is removed for the older one.
            _keep_pick(state, session_key, value)
            try:
                await launch_setting.remember_pick(value, order)
            except OSError as exc:
                _keep_pick(state, session_key, earlier)
                logger.warning("Workflow use pick for slot %s not saved: %s", name, exc)
                return _refused(
                    "Kiro Crew could not save this choice. Try again in a moment.",
                    "workflow_launch_not_saved",
                    500,
                )
            logger.info("Slot %s will start with workflow use %s", name, value)
            return web.json_response(
                {
                    "ok": True,
                    "workflow_launch": await launch_setting.capability(
                        provider, session_key, backend, own_pick=value
                    ),
                }
            )
        # The write holds the session's turn lease, taken without waiting: a channel
        # turn holds it before its prompt is in flight, which the busy probe cannot see.
        lease_key = state.sessions._fold_key(session_key)
        if not await state.sessions.try_acquire(lease_key):
            return _refused("a turn is in flight", "turn_in_flight", 409)
        try:
            option = await launch_setting.write_live(session, value)
        except (AcpTimeoutError, AcpProcessDied) as exc:
            logger.warning(
                "Workflow use write (%s) unanswered for slot %s: %s",
                value,
                name,
                type(exc).__name__,
            )
            return _refused(
                "Kiro Agent did not answer the change to Use workflows, so this chat's "
                "current setting could not be confirmed. Choose it again in a moment.",
                "workflow_launch_unconfirmed",
                502,
            )
        except Exception as exc:
            logger.warning(
                "Workflow use write (%s) failed for slot %s: %s", value, name, type(exc).__name__
            )
            # A fixed sentence: the exception text can carry agent-authored words.
            return _refused(
                "Kiro Agent did not accept the change to Use workflows. "
                "This chat keeps its earlier setting.",
                "workflow_launch_refused",
                502,
            )
        finally:
            state.sessions.release(lease_key, wake_queue=True)
        if option is not None and option.value == value:
            _keep_pick(state, session_key, value)
    not_saved = False
    if option is not None and option.value == value:
        try:
            await launch_setting.remember_pick(value, order)
        except OSError as exc:
            # The chat runs and keeps its pick; only the value new chats start on stays.
            logger.warning("Workflow use pick for new chats not saved: %s", exc)
            not_saved = True
    logger.info(
        "Slot %s workflow use set to %s", name, option.value if option is not None else "(none)"
    )
    answer: dict[str, Any] = {"ok": True}
    if option is not None:
        answer["workflow_launch"] = option.answer()
    if not_saved:
        answer["not_saved"] = True
    return web.json_response(answer)
