"""Unattended tools on ``ctx.members.run``: the App's own ``turns.unattended`` list.

An installed App whose grant holds ``turns.unattended`` has a list of tools the owner
approved at install (``permissions.crewApi`` entries ``turns.unattended:<tool>``). A
Crew API turn of that grant runs a call on the list without asking
(``dashboard.crew_api_unattended``). A turn the same App runs on one of its own Bots
(``ctx.members.run``) reads the same list, with the same checks, once the owner approved
the tool for that work too:

* **Its own approval.** The owner approves each tool for the App's own chats and for the
  work it gives its Bots apart (``crew_api_grant.OWN_BOTS_ENTRY_PREFIX``). An approval
  stored before that second entry existed covers the chats alone. Until the owner
  approves it on the App's page, a Bot's turn has no rung and asks as before.

* **The same steps, from one owner.** ``crew_api_unattended.audited_listed_call`` and
  ``still_approvable``, which a Crew API turn of the grant runs too. ``listed_call`` of
  the App's live
  installed grant (``crew_api_grant.installed_grant_id``): the grant must be installed,
  active, not run out, hold the entitlement, its App on and the same install, the
  ``installed_app_crew_api`` preview on, and the call one listed tool, by the identity
  the host read from the frame. A revoke, a pause, the App turned off or a tool taken
  back runs nothing more unasked.
* **A remote credential stopped.** Once the owner pauses or revokes any ``owner_remote``
  credential, a turn asked for before that runs nothing more unasked
  (``remote_credential_stops``).
* **Never above the ceiling.** The hook gate has judged the call first, under the App,
  the Bot's name and the agent the session runs, and fails closed on a governance check
  it cannot run (the turn is streamed ``unattended``). Only a call the gate left to the
  owner reaches this. A call a held Bot limit holds, one only a person may approve, one
  an operator ``hooks.confirm_tools`` pattern names, a sub-agent's call whose arguments
  did not reach the host, and every call while the approval-mode policy forbids
  auto-approval still go to the owner's card.
* **The owner's own hooks still block.** A Hooks-page ``PreToolUse`` hook that blocks a
  listed call leaves it to the owner's card. A turn's stream runs those hooks for
  information only, so they are asked here, for a listed call alone.
* **Audited first.** One critical SEL row names the App, the grant, the Bot's turn and
  the tool before the approval is sent; a row that cannot be written leaves the call
  to the owner.
* **Withdrawn under the transport's lock.** Everything above is read again after the
  audit row. The approval is then sent with the turn's withdrawal check, which the
  transport reads once more under its write lock from memory alone: a pause or revoke
  this process wrote to the grant record, a write of the App's record, the preview, the
  approval-mode policy and the operator's loaded ``hooks.confirm_tools`` list.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, Final

#: What the transport is told when an approval this sent is withdrawn.
_WITHDRAWN: Final = (
    "the App's unattended approval ended before the call was approved",
    "turn_withdrawn",
)


def _grant_holding_entitlement(app: str) -> str | None:
    """The id of *app*'s live installed grant when it may hold ``turns.unattended`` and
    the owner approved a tool for the App's own Bots.

    Blocking. Each call is read again (``listed_call``), which fails closed. An approval
    that cannot be read now gives no rung, so the turn asks the owner."""
    from kiro_crew.apps.crew_api_grant import installed_grant_id, own_bot_tools, settled_scopes
    from kiro_crew.dashboard.crew_api_unattended import _holds_unattended

    grant_id = installed_grant_id(app)
    if not grant_id or not _holds_unattended(grant_id):
        return None
    return grant_id if own_bot_tools(settled_scopes(app) or ()) else None


class MemberUnattended:
    """One member turn's unattended rung, for the App's grant *grant_id*. *remote_mark*
    is :func:`remote_credential_stops.count` as the turn was asked for."""

    def __init__(
        self,
        app: str,
        grant_id: str,
        *,
        session_key: str,
        agent: str,
        hooks: Any,
        remote_mark: int,
    ):
        self._app = app
        self._remote_mark = remote_mark
        self._grant_id = grant_id
        self._row = {"session_key": session_key, "agent": agent, "source": "app_member"}
        # The operator confirm check reads the hook manager from a state's context builder.
        self._state = SimpleNamespace(context_builder=SimpleNamespace(hooks=hooks))
        #: The App's record write count when this rung approved the request being sent,
        #: or ``None`` when the request being sent is not one this rung approved. A turn
        #: resolves its permission requests one at a time and :meth:`floor` clears the
        #: slot as each one starts, so one slot is enough.
        self._approving: int | None = None
        #: That request, which :meth:`withdrawal` matches with the confirm patterns.
        self._event: Any = None
        #: The grant store :meth:`withdrawal` reads, built off the loop with the approval.
        self._store: Any = None
        #: The audit row and metadata of that approval while its request is in flight.
        self._pending: tuple[dict[str, Any], dict[str, Any]] | None = None
        #: The withdrawal check refused that approval, so the transport never sent it.
        self._refused = False

    async def floor(self, _event: Any) -> None:
        """The turn's floor, asked first for every request: it settles the request this
        rung approved last and forgets it, so :meth:`withdrawal` judges only the request
        it approved."""
        await self.settle()

    async def settle(self, *, ended_early: bool = False) -> None:
        """Settle the approval this rung cleared last. It is recorded withdrawn, as a
        Crew API turn of the grant records it, when the withdrawal check refused it or
        when *ended_early* (the turn was cancelled or failed while it was in flight).
        Called as each request starts and when the turn ends. Never raises."""
        pending, self._pending = self._pending, None
        refused, self._refused = self._refused, False
        self._approving = self._event = None
        if pending is None or not (refused or ended_early):
            return
        from kiro_crew.dashboard.crew_api_unattended import withdrawn

        try:
            await withdrawn(*pending)
        except Exception:  # noqa: BLE001 - the audit is best effort once the call is over
            pass

    def withdrawal(self) -> tuple[str, str] | None:
        """The turn's withdrawal check: reads memory only, never raises."""
        writes = self._approving
        if writes is None:
            return None
        from kiro_crew.dashboard.crew_api_unattended import still_approvable

        try:
            still = not self._credential_stopped() and still_approvable(
                self._store, self._grant_id, self._app, writes, self._state, self._event
            )
        except Exception:  # noqa: BLE001 - what cannot be read withdraws
            still = False
        if still:
            return None
        self._refused = True
        return _WITHDRAWN

    def _credential_stopped(self) -> bool:
        """Whether a remote credential was paused or revoked since the turn was asked for, or
        the owner's revoke of a grant is still on its way, which may be one's."""
        from kiro_crew.dashboard import local_authorization_revoke_asked, remote_credential_stops

        return (
            local_authorization_revoke_asked.unsettled()
            or remote_credential_stops.count() != self._remote_mark
        )

    def answered(self, sent: bool) -> bool:
        """The transport answered the approval. One it *sent* is over: a turn that ends
        early from here on leaves no withdrawn row. One it refused is recorded withdrawn.
        A passing :meth:`withdrawal` is not that point, since the turn can still be
        cancelled before the transport writes. True when the approval sent is one this rung
        cleared, whose audit row ``audited_listed_call`` wrote before the approval."""
        if not sent:
            self._refused = True
            return False
        audited, self._pending = self._pending is not None, None
        return audited

    def approver(self, owner: Callable[[Any], Awaitable[bool]]) -> Callable[[Any], Awaitable[bool]]:
        """*owner*'s approval prompt with this rung in front of it."""

        async def _approve(event: Any) -> bool:
            await self.settle()
            cleared = await self._cleared(event)
            if cleared is None:
                return await owner(event)
            self._approving, self._pending = cleared
            self._event = event
            return True

        return _approve

    async def _cleared(
        self, event: Any
    ) -> tuple[int, tuple[dict[str, Any], dict[str, Any]]] | None:
        """``(writes, (row, meta))`` once *event* may run unasked, audited; else None."""
        from kiro_crew import mate_held_rules
        from kiro_crew.dashboard import crew_api_unattended as cu
        from kiro_crew.dashboard import local_authorization as la

        # A held Bot limit needs a person (the chat decider reads it as person_needed).
        if mate_held_rules.call_is_held():
            return None
        if self._credential_stopped():
            return None
        # The owner's hooks run only for a call that would otherwise run unasked.
        if await asyncio.to_thread(cu.listed_call, self._grant_id, event, own_bots=True) is None:
            return None
        if await self._owner_hook_blocks(event):
            return None
        self._store = await asyncio.to_thread(la.gateway_local_authorization)
        cleared = await cu.audited_listed_call(
            self._grant_id, event, self._state, self._row, own_bots=True
        )
        if cleared is None:
            return None
        app, writes, row, meta = cleared
        # Judged again: a credential can stop while the audit row is written.
        if app != self._app or self._credential_stopped():
            try:
                await cu.withdrawn(row, meta)
            except Exception:  # noqa: BLE001 - the owner is still asked
                pass
            return None
        return writes, (row, meta)

    async def _owner_hook_blocks(self, event: Any) -> bool:
        """Whether a Hooks-page ``PreToolUse`` hook blocks *event*'s call now. The hooks
        always run here: what one said at the call's tool-call frame can be about another
        name or input, or about files that have changed since.

        The agent spec's own hooks were asked before this (``SessionSpecGate``)."""
        from kiro_crew import hooks as hooks_mod

        reason = await hooks_mod.permission_pre_tool_block(
            hooks_mod.get_global_hook_store(),
            [],
            None,
            str(getattr(event, "title", "") or ""),
            getattr(event, "tool_input", None),
            tool_identity=str(getattr(event, "tool_name", "") or ""),
            mcp_server=str(getattr(event, "mcp_server_name", "") or ""),
            harness_tool_id=str(getattr(event, "harness_tool_id", "") or ""),
            session_key=self._row["session_key"],
            raw_tool_params=getattr(event, "raw_tool_params", None),
        )
        return reason is not None


async def for_turn(
    app: str, *, session_key: str, agent: str, hooks: Any, remote_mark: int | None = None
) -> MemberUnattended | None:
    """The unattended rung of *app*'s member turn, or ``None`` when its grant has none.

    Read once when the turn starts; every call is read again. With no hook manager no
    call is judged, so none runs unasked. *remote_mark* is the count of stopped remote
    credentials when the turn was asked for; ``None`` takes it now."""
    from kiro_crew.dashboard import remote_credential_stops
    from kiro_crew.dashboard.crew_api_unattended import _preview_on

    if remote_mark is None:
        remote_mark = remote_credential_stops.count()
    if hooks is None or not await asyncio.to_thread(_preview_on):
        return None
    grant_id = await asyncio.to_thread(_grant_holding_entitlement, app)
    if grant_id is None:
        return None
    return MemberUnattended(
        app,
        grant_id,
        session_key=session_key,
        agent=agent,
        hooks=hooks,
        remote_mark=remote_mark,
    )


__all__ = ["MemberUnattended", "for_turn"]
