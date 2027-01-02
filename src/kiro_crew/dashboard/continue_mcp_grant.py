"""``spawn_continue(mcp_servers=...)``: add servers a sub-agent reported missing.

The fence and the record write are :mod:`kiro_crew.mcp_grant_record`'s, the ones
``work_grant_mcp`` uses, with the continuing parent as the granter: a run never gains
a server its parent lacks. Order: the conversation must be free and its record on
disk before anything is written; the route puts the record back when the dispatch
after the write fails. The names last for the conversation (``mcp_granted`` on its
record, until ``spawn_release`` or prune); a child the run opens takes its
``mcp_selection`` without them (``fabric_worker_mcp_servers.mcp_selection_for_child``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers import work_ledger as wlh
from kiro_crew.subagent_wait_reasons import stopped_before_start

#: The reply line for a run whose record has no selection.
NOT_APPLIED = "mcp_servers not applied: this run already has every MCP server of its agent"

#: The reply line for a kept session still loaded on a backend with no wire
#: re-injection: nothing reloads it, so this run continues without the new servers.
logger = logging.getLogger(__name__)

#: The audited operation of a continue's grant.
OPERATION = "spawn.continue.grant_mcp"
#: The code a continue answers when the run's record may be wider than asked.
OUTCOME_UNKNOWN = "outcome_unknown"
#: A continue naming servers from a session that is not the run's recorded parent.
NOT_PARENT_CODE = "not_the_runs_parent"

NEXT_LOAD = "They apply when this session next loads; this run continues without them"


def _grant(conv_key: str, conv_id: str, names: tuple[str, ...], parent: str) -> Any:
    """The record write for the run, on the backend it ran on. Blocking."""
    from kiro_crew import mcp_grant_record
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.automated_mcp_scope import read_child_spec
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crew_for_member_id
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.fabric_worker_mcp_servers import _child_spec
    from kiro_crew.mate_worker import is_own_worker_execution, subagent_start_backend
    from kiro_crew.subagent_persistence import read_state

    row = read_state(conv_id) or {}
    if not row:
        raise sel.SelectionRefused("the run's state is gone", "worker_record_unavailable")
    if not parent or row.get("parent_session") != parent:
        # Only the session that spawned the run may widen it; nothing is written.
        raise sel.SelectionRefused(
            "only the session that spawned this run may add MCP servers to it",
            NOT_PARENT_CODE,
        )
    recorded = row.get("backend")
    execution = read_session_execution(conv_key)
    backend, crew = "", None
    if execution is not None:
        cfg = KiroCrewConfig.load()
        try:
            backend = subagent_start_backend(
                cfg, execution, recorded if isinstance(recorded, str) else None
            )
        except CrewmateHarnessUnavailable as exc:
            raise sel.SelectionRefused(str(exc), exc.code) from exc
        if is_own_worker_execution(execution):
            crew = crew_for_member_id(cfg, str(execution.member_id or ""))
    cwd = str(row.get("cwd") or "") or None
    agent = str(row.get("agent") or "")
    return (
        mcp_grant_record.grant(
            conv_key,
            names,
            granter=parent,
            backend=backend,
            # A Bot's own worker runs the template plus that Bot's kit.
            spec_of=lambda record: (
                _child_spec(record, backend, cwd, crew)
                if crew
                else read_child_spec(agent or record.template_id, backend, cwd, named=True)
            ),
        ),
        backend,
    )


class ContinueGrant:
    """The servers one ``spawn_continue`` names, granted under its continuation's claim.

    The manager's claim on the conversation is the one owner: :meth:`around` runs the
    dispatch inside it, so the grant is written once nothing else holds the conversation
    (:meth:`_write`) and is taken back before the claim ends. No other continuation, with
    servers or without, starts on a record that may be put back.
    """

    def __init__(self, state: Any, raw: object, conv_id: str, parent: str) -> None:
        self._state, self._raw, self._conv_id, self._parent = state, raw, conv_id, parent
        self._key = f"subagent:{conv_id}"
        self.done: Any = None
        #: What the reply carries when the run started.
        self.keys: dict[str, Any] = {}
        #: Why nothing was granted, and then why the record could not be put back.
        self.refusal: web.Response | None = None

    async def _write(self) -> str:
        self.done, self.keys, self.refusal = await grant_for_continue(
            self._state, self._raw, self._conv_id, self._parent
        )
        if self.refusal is not None:
            code = json.loads(self.refusal.text or "{}").get("code", "")
            wlh._audit(self._parent, OPERATION, "denied", resources=self._key, error=code)
            return f"mcp_servers refused: {code}"
        if self.done is not None and self.done.added:
            names = ",".join(self.done.added)
            wlh._audit(self._parent, OPERATION, "ok", resources=f"{self._key} {names}")
        return ""

    async def _take_back(self) -> None:
        if self.done is not None:
            self.refusal = await undo(self._key, self.done)
        if self.done is not None and self.done.added:
            outcome = "ok" if self.refusal is None else "error"
            wlh._audit(self._parent, f"{OPERATION}.take_back", outcome, resources=self._key)

    def around(self, dispatch: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        """*dispatch* with the grant; a run that did not start leaves none behind."""

        async def run(*args: Any, **kw: Any) -> Any:
            try:
                info = await dispatch(*args, _before_accept=self._write, **kw)
            except BaseException:  # a gateway stop, or a raise: least scope, never wider
                await self._take_back()
                raise
            if not info or (info.done and info.error) or stopped_before_start(info):
                await self._take_back()
            return info

        return run


async def grant_for_continue(
    state: Any, raw: object, conv_id: str, parent: str
) -> tuple[Any, dict[str, Any], web.Response | None]:
    """``(grant, reply_keys, refusal)`` for a continue naming *raw* ``mcp_servers``.

    ``(None, {}, None)`` when *raw* is ``None``, or with the runtime fabric off, where
    main reads no ``mcp_servers`` on a continue: the continue is today's.
    """
    from kiro_crew import worker_mcp_selection as sel
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.edition_locks import runtime_fabric_on

    if raw is None or not runtime_fabric_on():
        return None, {}, None
    try:
        names = sel.parse(raw)
    except sel.SelectionRefused as exc:
        return None, {}, web.json_response({"error": str(exc), "code": exc.code}, status=400)
    conv_key = f"subagent:{conv_id}"
    landed: list[Any] = []

    def write() -> tuple[Any, str]:
        out: tuple[Any, str] = _grant(conv_key, conv_id, names or (), parent)
        landed.append(out[0])
        return out

    try:
        done, backend = await wlh._drain_before_cancelling(asyncio.to_thread(write))
    except asyncio.CancelledError:  # a gateway stop: the drained write is taken back
        await undo(conv_key, landed[0] if landed else None)
        raise
    except sel.SelectionRefused as exc:
        if exc.code == "worker_record_unavailable":
            return (
                None,
                {},
                web.json_response(
                    {
                        "error": "conversation_gone: the run's record is gone; nothing was written",
                        "code": "conversation_gone",
                    },
                    status=404,
                ),
            )
        status = 400
        if exc.code == NOT_PARENT_CODE:
            status = 403
        elif isinstance(exc, sel.SelectionUnreadable):  # a record that may read again
            status = 503
        return (
            None,
            {},
            web.json_response(
                {"error": f"{exc}; nothing was written", "code": exc.code}, status=status
            ),
        )
    except DerivedSpecStale:
        return (
            None,
            {},
            web.json_response(
                {"error": f"{sel.STALE_TEXT}; nothing was written", "code": sel.STALE_CODE},
                status=400,
            ),
        )
    except (OSError, ValueError):
        # A compare-and-set miss: another write landed on the run's record first.
        logger.warning("continue grant on %s raced another write", conv_key, exc_info=True)
        return None, {}, _outcome_unknown("the run's record changed while the servers were added")
    if not done.applies:
        return done, {"mcp_note": NOT_APPLIED}, None
    keys: dict[str, Any] = {"mcp_servers_added": list(done.added)}
    if done.added and not _mark_live(state, conv_key, backend):
        keys["mcp_note"] = NEXT_LOAD
    return done, keys, None


def _mark_live(state: Any, conv_key: str, backend: str) -> bool:
    """Whether the run's next turn reads the new set.

    A session that is not loaded reads the new record at its ``session/load``; a kept
    session still loaded re-projects at its next turn on a backend with wire
    re-injection (KAS), and is marked for it. One whose background command still runs
    is not re-projected under it, and does so at a later turn. One still loaded anywhere
    else keeps the servers it loaded with until it next loads: no reload is built for it.
    """
    from kiro_crew.agent_sdk import grant_reinject_fabric
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MCP_WIRE_REINJECT

    provider = state.sessions.get_provider(conv_key)
    if provider is None:
        return True
    if backend not in ACP_BACKENDS_MCP_WIRE_REINJECT:
        return False
    if grant_reinject_fabric.held(provider):
        grant_reinject_fabric.owe(provider)
        return False
    provider.mark_mcp_config_changed()
    return True


def _outcome_unknown(what: str) -> web.Response:
    return web.json_response(
        {
            "error": f"{what}; read the run before adding servers again",
            "code": OUTCOME_UNKNOWN,
        },
        status=503,
    )


async def undo(conv_key: str, done: Any) -> web.Response | None:
    """Put the record back after a continue that failed past the write.

    ``None`` when it was put back (or nothing was written); a 503 ``outcome_unknown``
    when it could not be, as ``work_grant_mcp`` answers: another write landed on the
    record in between, so it may still hold the servers this continue added.
    """
    if done is None:
        # Nothing was written: the off path, where nothing is granted, ends here.
        return None
    from kiro_crew import mcp_grant_record

    try:
        # A second cancel (gateway stop) waits for the put-back, as main's commits do.
        await wlh._drain_before_cancelling(
            asyncio.to_thread(mcp_grant_record.restore, conv_key, done)
        )
    except (OSError, ValueError):
        logger.warning("continue grant on %s could not be put back", conv_key, exc_info=True)
        return _outcome_unknown("the continue failed and the run's record could not be put back")
    return None


async def abandon(admission: Any, conv_id: str) -> None:
    """Abandon the admitted child of a continue that did not start; the route still
    answers its own refusal when that raises."""
    try:
        await admission.abandon()
    except Exception:  # noqa: BLE001 - see above
        logger.warning("abandon of the continue on %s raised", conv_id, exc_info=True)


def dispatch_raised(taken_back: bool) -> web.Response:
    """The answer to a continue whose dispatch raised: its run may have started.

    *taken_back*: the servers this call named were written and then put back. A run
    that did start keeps going without them (``undo``): its record holds the set it
    had before this call, so its next load and its "not given" block read the set without them.
    """
    what = "the continue raised in its dispatch and its run may have started"
    if taken_back:
        what += "; the servers this call named were taken back"
    return web.json_response(
        {
            "error": f"{what}; read the run before continuing or adding servers again",
            "code": OUTCOME_UNKNOWN,
        },
        status=503,
    )
