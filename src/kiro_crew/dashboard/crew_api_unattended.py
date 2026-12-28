"""Unattended turns of an installed App's grant: the ``turns.unattended`` entitlement.

The Crew API RFC, "Installed Apps", 10.3 item 2: a turn of a grant of kind ``installed``
that holds ``turns.unattended`` runs a tool call on that grant's list without asking;
every other call waits for the owner as before. It is the one exception to "every tool
call waits for the owner's answer" (``crew_api_app_turn``), and it holds for that kind
of grant alone.

* **The list.** ``permissions.crewApi`` entries ``turns.unattended:<tool>``
  (``crew_api_grant.unattended_entries``), which the trust prompt shows and an install
  approves; one an update adds waits for the owner. The list is the owner's approval
  read again on every call (``crew_api_grant.settled_scopes``), so a tool the owner
  took back, or an approval that cannot be read now, runs nothing unasked.
* **Exact.** A call is on the list when the identity the host read from the frame
  (``agent_turn_limits.call_names``) is one listed tool: a built-in under Crew's name
  or one ``@server/tool``. No prefix, pattern or whole server matches, and a call with
  no host-read identity, or a sub-agent's call whose arguments did not reach the
  host, is not on it. Listing ``use_subagent`` lets the turn start a helper agent;
  each call that helper makes is a request of its own and runs unasked only when
  that tool is on the list too.
* **Read on every call.** The grant must be ``installed``, active, not run out, its
  App on and the same install (``local_authorization._app_off``, which also reads the
  ``installed_app_crew_api`` feature preview), and hold the entitlement. All of it is
  read again after the audit row is written, and once more under the transport's write
  lock (``withdraw_if``) from memory alone: a pause or revoke written to the grant record
  (``LocalAuthorization.stopped_in_memory``), a write of the App's record
  (``crew_api_grant.record_writes``, counted when a writer takes the App's record lock
  and again after its write, and ``record_writer_active`` while a writer holds it), the
  preview, the approval-mode policy and the operator's loaded ``hooks.confirm_tools``
  list. A stop the gateway's own process writes before the answer is sent stops this
  call. One written after it, or by another process (the CLI's own path when no gateway
  answers it), stops the next call, which reads the files again. So does a confirm
  pattern saved in a config file that does not parse: the config watcher keeps the list
  it had, and only the file shows the new one.
* **Never above the ceiling.** The approval-mode policy must permit auto-approval
  (``yolo_policy_permits``, the read App Kit's unattended grants take). The hook gate,
  ``POLICY ∩ PROFILE`` with it, has already judged the call and its PreToolUse hooks
  have passed: a deny still denies. A call only a person may approve (a held Bot
  limit, an organisation's ``ask`` rule, a cloud command that cannot be undone, an
  operator confirm pattern) still asks.
* **Audited first.** One critical SEL row names the App, the grant and the tool and
  says the call ran unattended, before the approval is sent. A row that cannot be
  written leaves the call to the owner's approval card.

An App never answers an approval: an off-list call reaches the owner's card, which no
app credential reaches.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from typing import Any, Final

from kiro_crew.permission_floor import ApprovalWithdrawn

logger = logging.getLogger(__name__)

#: ``metadata.reason`` of the audit row of a call this approved.
REASON: Final = "turns_unattended"


def listed_call(grant_id: str, event: Any, *, own_bots: bool = False) -> tuple[str, str] | None:
    """``(app, tool)`` when grant *grant_id* may run *event*'s call unasked, else None.

    *own_bots* asks for a turn the App runs on its own Bot, which the owner approves
    apart from the App's own chats (``crew_api_grant.OWN_BOTS_ENTRY_PREFIX``).

    Blocking: reads the grant record and the App's approval. Fails closed."""
    from kiro_crew.apps.agent_turn_limits import call_names
    from kiro_crew.apps.crew_api_grant import (
        UNATTENDED_ENTITLEMENT,
        own_bot_tools,
        settled_scopes,
        unattended_tools,
    )
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.crew_api_unattended_harness import harness_builtin_name

    names = call_names(event)
    # An engine that stamps no ``tool_name`` on its own tool names it only by its own
    # id; only a built-in no MCP server served is read that way.
    harness = harness_builtin_name(event)
    if names is None and not harness:
        return None
    try:
        store = la.gateway_local_authorization()
        with la._LOCK:
            grant = store._load()["grants"].get(grant_id)
        if (
            not la._works_now(grant, store._clock())
            or grant.get("kind") != la.KIND_INSTALLED
            or grant.get("status") != la.ACTIVE
            or UNATTENDED_ENTITLEMENT not in la._entitlements(grant.get("entitlements"))
            or la._app_off(grant)
        ):
            return None
        app = str(grant.get("app", ""))
        approved = settled_scopes(app)
        if approved is None:
            return None
        tools = own_bot_tools(approved) if own_bots else unattended_tools(approved)
    except Exception as exc:  # noqa: BLE001 - an unreadable grant runs nothing unasked
        logger.warning(
            "could not read an installed grant's unattended list (%s)", type(exc).__name__
        )
        return None
    server, aliases = names if names is not None else ("", ())
    if server:
        # One MCP tool, named whole: never the ``@server`` form, and never a server
        # whose own name holds the ``/`` that ends it.
        tool_name = str(getattr(event, "tool_name", "") or "")
        candidates: tuple[str, ...] = () if "/" in server else (f"@{server}/{tool_name}",)
    else:
        candidates = tuple(name for name in aliases if not name.startswith("@"))
        if harness:
            candidates += (harness,)
    tool = next((name for name in candidates if name in tools), "")
    return (app, tool) if app and tool else None


def _preview_on() -> bool:
    """Whether the ``installed_app_crew_api`` feature preview is on, from the live config."""
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME

    return edition_locks.preview_on(PREVIEW_NAME)


async def _write_row(write: Callable[[], None]) -> None:
    """Run *write*, one audit row, off the loop and to its end whatever cancels the caller.

    The cancel still reaches the caller. An executor future under a shield, not a task:
    a stopping gateway cancels every task, and a cancelled ``to_thread`` drops a write
    that still waits for a thread."""
    run = contextvars.copy_context().run
    await asyncio.shield(asyncio.get_running_loop().run_in_executor(None, run, write))


async def _withdrawn(
    row: Mapping[str, Any], meta: Mapping[str, Any], approval: Future[bool] | None = None
) -> None:
    """The audit row of an approval taken back after its first row: left to the owner.

    *approval*, when that first row may still be on its way, says whether it was written:
    this row then follows it, and is left out when there is none to follow. The wait ends:
    the first write entered the same pool earlier, so it already has its thread."""
    from kiro_crew.sel import sel

    def write() -> None:
        if approval is not None and not approval.result():
            return
        try:
            sel().log_tool_invocation(
                **row, outcome="auto_approve_declined", metadata={**meta, "withdrawn": True}
            )
        except Exception:  # noqa: BLE001 - the call still goes to the owner's card
            logger.warning("an unattended approval withdrawn for an installed App was not recorded")

    await _write_row(write)


def _holds_unattended(grant_id: str) -> bool:
    """Whether grant *grant_id*'s record holds ``turns.unattended``. Blocking.

    A record that cannot be read answers True: the gate then refuses what it cannot
    judge, and this module approves nothing for that grant anyway."""
    from kiro_crew.apps.crew_api_grant import UNATTENDED_ENTITLEMENT
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard import local_authorization_damaged as damaged

    try:
        store = la.gateway_local_authorization()
        with la._LOCK:
            state = store._load()
        if grant_id in damaged.set_apart_in(state, "grants"):
            return True
        grant = state["grants"].get(grant_id) or {}
        return UNATTENDED_ENTITLEMENT in la._entitlements(grant.get("entitlements"))
    except Exception:  # noqa: BLE001 - refuse what cannot be judged
        return True


async def gate_fails_closed(turn: Any) -> bool:
    """Whether a governance check the hook gate cannot evaluate refuses *turn*'s call.

    A monitor wake's turn, as before, and with the ``installed_app_crew_api`` preview
    on, a turn of a grant that holds ``turns.unattended``: its listed call would
    otherwise be approved here with the organisation's policy never read. Every other
    app-grant turn keeps the owner's card for such a call, as before. The answer is
    kept on the turn, and :func:`approve_listed_call` approves only a call the gate
    judged this way.
    """
    closed = bool(getattr(turn, "_directive_self_wake", False))
    if not closed:
        # A ``json_schema`` turn approves its own result call with nobody asked
        # (``crew_api_structured_output.approve_result_call``), so its gate must not
        # pass a check it could not run.
        from kiro_crew.dashboard.crew_api_structured_output import turn_of

        closed = turn_of(turn.slot) is not None
    if not closed:
        from kiro_crew.dashboard.crew_api_app_turn import grant_of

        grant_id = grant_of(turn.slot)
        closed = (
            bool(grant_id)
            and _preview_on()
            and await asyncio.to_thread(_holds_unattended, grant_id)
        )
    turn._gate_failed_closed = closed
    return closed


def _policy_permits() -> bool:
    """Whether the approval-mode policy lets a call be approved with nobody asked."""
    from kiro_crew.safety_override import yolo_policy_permits

    try:
        return yolo_policy_permits()
    except Exception:  # noqa: BLE001 - a policy that cannot be read permits nothing
        return False


#: What :func:`approve_listed_call` answers when it sent the approval.
APPROVED: Final = "approved"
#: ... when the transport refused the approval it sent (audited here).
REFUSED: Final = "refused"


async def approve_unattended_call(
    turn: Any, event: Any, person_needed: bool, waivers: Mapping[str, Any]
) -> str:
    """The decider's one rung for calls no owner is asked about, answered as
    :func:`approve_listed_call` answers: first a ``json_schema`` turn's own result call
    (``crew_api_structured_output.approve_result_call``), then a listed call."""
    from kiro_crew.dashboard.crew_api_structured_output import approve_result_call

    return await approve_result_call(
        turn, event, person_needed, waivers
    ) or await approve_listed_call(turn, event, person_needed, waivers)


async def _operator_confirms(state: Any, event: Any) -> bool:
    """Whether an operator ``hooks.confirm_tools`` pattern names *event*'s call, by its own
    names or by the built-in its engine-own id stands for."""
    # Deferred: the decider imports this module. The runner is the one import path of
    # the decider's own functions.
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.crew_api_unattended_harness import operator_confirms_declared

    # Off the loop: after a degraded config load it reads the config files on every call.
    return await asyncio.to_thread(
        chat_runner._operator_confirms_call, state, event
    ) or operator_confirms_declared(state, event)


async def audited_listed_call(
    grant_id: str, event: Any, state: Any, row: Mapping[str, Any], *, own_bots: bool = False
) -> tuple[str, int, dict[str, Any], dict[str, Any]] | None:
    """The checks and audit every unattended approval of grant *grant_id* runs first.

    ``(app, writes, row, meta)`` once *event*'s call may run unasked and its critical
    audit row is written, where *writes* is the App's record write count to hold the
    approval to (:func:`still_approvable`); ``None`` leaves the call to the owner. A
    sub-agent call whose arguments did not reach the host, one an operator
    ``hooks.confirm_tools`` pattern names (read from *state*'s hook config), and one only
    a person may approve are left to the owner; then the call must be on the grant's
    list under a policy that permits auto-approval. *row* is the audit row's own fields
    (session, agent, source); the tool is filled in here. Everything is read again after
    the row, and a change withdraws it with a second row. *own_bots* is
    :func:`listed_call`'s. Shared by a Crew API turn of
    the grant (:func:`approve_listed_call`) and an App's own Bot turn
    (``apps.app_member_unattended``).
    """
    if getattr(event, "child_low_fidelity", False) is not False:
        return None
    if await _operator_confirms(state, event):
        return None
    from kiro_crew import person_ask

    # A call only a person may approve asks whatever the owner's own YOLO says: the
    # decider reads soft-confirm only outside YOLO, and YOLO never reaches an App's turn.
    if await person_ask.needs_person(event, soft_confirm=True):
        return None
    found = await asyncio.to_thread(listed_call, grant_id, event, own_bots=own_bots)
    if found is None or not _policy_permits():
        return None
    app, tool = found
    from kiro_crew.sel import sel

    full = {
        **row,
        "tool_name": tool,
        "tool_kind": str(getattr(event, "tool_kind", "") or ""),
        "request_id": str(getattr(event, "request_id", "") or ""),
    }
    meta = {"reason": REASON, "unattended": True, "app": app, "grant": grant_id}
    # The engine's own id beside the declared name it matched, so the owner reads which
    # call ran (``antigravity#edit_file`` under ``fs_write``).
    engine_id = getattr(event, "harness_tool_id", "")
    if isinstance(engine_id, str) and engine_id:
        meta["engine_tool"] = engine_id
    recorded: Future[bool] = Future()

    def record() -> None:
        try:
            sel().log_tool_invocation(**full, outcome="auto_approved", metadata=meta, critical=True)
        except BaseException:
            recorded.set_result(False)
            raise
        recorded.set_result(True)

    try:
        # Audit-or-ask: nobody sees this approval, so its record comes first. A
        # critical row is written and flushed now, so it is written off the loop.
        await _write_row(record)
    except Exception:  # noqa: BLE001 - an unrecorded approval is left to the owner
        logger.warning("an unattended approval for an installed App could not be recorded")
        return None
    except BaseException:
        # A cancel (the turn's deadline, a stop) ends this await, not the write: the row
        # must not stand alone once it is written.
        await _withdrawn(full, meta, recorded)
        raise
    # From the first audit row on, an error or a cancel must not leave that row standing
    # alone as the record of an approval.
    try:
        # The audit was a thread hop: a pause, the App turned off, a tool taken back, a
        # confirm pattern or a policy change may have landed during it. Read everything again.
        from kiro_crew.apps.crew_api_grant import record_writer_active, record_writes

        # The grant last: a stop another process writes is seen here or not at all.
        confirmed = await _operator_confirms(state, event)
        writes = record_writes(app)
        again = await asyncio.to_thread(listed_call, grant_id, event, own_bots=own_bots)
        stands = (
            again == found and not confirmed and _policy_permits() and not record_writer_active(app)
        )
    except BaseException:
        await _withdrawn(full, meta)
        raise
    if not stands:
        # Outside the ``try``: a cancel during this row must not write it a second time.
        await _withdrawn(full, meta)
        return None
    return app, writes, full, meta


def still_approvable(
    store: Any, grant_id: str, app: str, writes: int, state: Any, event: Any
) -> bool:
    """Whether an approval :func:`audited_listed_call` cleared still stands. Memory only.

    Read by the transport under its write lock: a pause or a revoke this process wrote
    to the grant record, a write of the App's record (turned off, a tool taken back), the
    preview, the approval-mode policy and an operator confirm pattern that names *event*'s
    call in *state*'s hook config. What cannot be read does not stand."""
    from kiro_crew.apps.crew_api_grant import record_writer_active, record_writes
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.crew_api_unattended_harness import operator_confirms_declared

    try:
        return (
            _policy_permits()
            and _preview_on()
            and not store.stopped_in_memory(grant_id)
            and not record_writer_active(app)
            and record_writes(app) == writes
            and not chat_runner._operator_confirms_in_memory(state, event)
            and not operator_confirms_declared(state, event)
        )
    except Exception:  # noqa: BLE001 - the owner is asked instead
        return False


async def withdrawn(row: Mapping[str, Any], meta: Mapping[str, Any]) -> None:
    """Record that an approval :func:`audited_listed_call` cleared was taken back."""
    await _withdrawn(row, meta)


async def approve_listed_call(
    turn: Any, event: Any, person_needed: bool, waivers: Mapping[str, Any]
) -> str:
    """Approve *event* when its turn is an installed grant's and the call is on its list.

    :data:`APPROVED` or :data:`REFUSED` when this answered the request; ``""`` leaves it
    to the rungs after it and the owner's card. *person_needed* is the decider's own
    reading that only a person may approve it, and *waivers* the deny waivers every
    approval of the request carries (``_deny_waiver_kwargs``).
    """
    from kiro_crew.dashboard.crew_api_app_turn import grant_of

    slot = turn.slot
    grant_id = grant_of(slot)
    if not grant_id or person_needed:
        return ""
    # A gate that judged this call with the owner's card behind it may have let a
    # governance check it could not run pass (``gate_fails_closed``).
    if getattr(turn, "_gate_failed_closed", False) is not True:
        return ""
    # The last check runs under the transport's write lock; a transport that cannot
    # withdraw an approval there leaves the call to the owner.
    if "withdraw_if" not in inspect.signature(turn.client.approve_tool).parameters:
        return ""
    cleared = await audited_listed_call(
        grant_id,
        event,
        turn.state,
        {"session_key": turn.session_key, "agent": slot.agent or "kirocrew", "source": "crew_api"},
    )
    if cleared is None:
        return ""
    app, writes, row, meta = cleared
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.sel import sel

    # Until the transport has answered, an error or a cancel (the turn's deadline, a
    # stop) must not leave the audit row standing alone.
    answered = False
    try:
        client = turn.client
        store = await asyncio.to_thread(la.gateway_local_authorization)

        def withdrawn_now() -> bool:
            return not still_approvable(store, grant_id, app, writes, turn.state, event)

        try:
            sent = await client.approve_tool(event.request_id, withdraw_if=withdrawn_now, **waivers)
        except ApprovalWithdrawn:
            answered = True
            await _withdrawn(row, meta)
            return ""
        answered = True
    except BaseException:
        if not answered:
            await _withdrawn(row, meta)
        raise
    if sent is False:
        from kiro_crew import agent_sdk

        outcome, extra = agent_sdk.batch_guard_refusal_outcome(
            agent_sdk.take_batch_guard_refusal(client, event.request_id)
        )
        await _write_row(
            lambda: sel().log_tool_invocation(
                **row, outcome=outcome, metadata={**meta, **(extra or {})}
            )
        )
        return REFUSED
    from kiro_crew.dashboard.chat_utils import _broadcast_auto_tool

    title = _broadcast_auto_tool(turn.state, slot, event)
    turn.state.broadcast_ws(
        "activity_event",
        {"slot": slot.key, "kind": "permission", "text": f"Ran unattended for {app}: {title}"},
    )
    return APPROVED


__all__ = [
    "APPROVED",
    "audited_listed_call",
    "still_approvable",
    "withdrawn",
    "REASON",
    "REFUSED",
    "approve_listed_call",
    "gate_fails_closed",
    "listed_call",
]
