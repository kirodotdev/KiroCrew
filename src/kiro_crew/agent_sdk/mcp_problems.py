"""The one line an operator reads when a session's MCP servers did not all start.

A headless turn (a webhook run, a task-runner step) runs in a session nobody is
watching, so a server that failed to start there is otherwise visible only as
missing tools. Each such surface names the unusable servers to its operator from
the session's own MCP report; this is the one reading they share.

It reaches the report through the provider contract
(``LLMProvider.mcp_session_report()`` -> ``SessionMcpReport.problem_summary``),
so it needs no ACP import.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

#: Servers whose state a session's MCP report keeps by name, and so how many a
#: reader of it names: four times the largest set measured (64 of the user's
#: servers beside Kiro Crew's own), so a real session is described whole. THE
#: bound for that population. The report's lists and the ``[MCP SERVERS]``
#: block's still-starting row both read this one name, so they cannot drift.
MCP_STATUS_CAP = 256

#: How long an unattended run (a webhook, cron job, heartbeat, task-runner step,
#: workflow step or sub-agent spawn) holds its first prompt for the agent spec's MCP servers to
#: report. The session's own init drain gives up a second after the first server
#: reports, which a slow ``node`` server misses; nobody can reconnect it by hand
#: in these runs, so they wait longer. Bounded, so a server that never answers
#: costs a run this much and no more.
UNATTENDED_MCP_WAIT_SECS = 30.0
#: The same hold for a run whose session opened on a SHARED process. One engine
#: starts every co-tenant's servers on one node thread, so a wave of runs on one
#: process takes longer to come up than one run on its own (a test host,
#: 32 sub-agents at once on one engine: 36 of 64 runs prompted past 30 s with
#: servers still starting, 8 of them without Kiro Crew's own). Still bounded: a
#: server that never comes up costs a run this long, not forever.
SHARED_RUNTIME_MCP_WAIT_SECS = 120.0


def unattended_mcp_wait(*, shared_runtime: bool) -> float:
    """The first-prompt hold for an unattended run, by where its session opened. With
    the runtime fabric off every run holds main's :data:`UNATTENDED_MCP_WAIT_SECS`."""
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    if runtime_fabric_on() and shared_runtime:
        return SHARED_RUNTIME_MCP_WAIT_SECS
    return UNATTENDED_MCP_WAIT_SECS


#: How long the turn that starts an app chat's session holds its first prompt for
#: the app agent's MCP servers. The eager spawn skips an app-bound slot, so the
#: process, its servers and the prompt all start in that turn, and an app's own
#: server can take three seconds to connect on a cold start. A person is waiting
#: for the answer, so the bound is shorter than an unattended run's.
APP_CHAT_MCP_WAIT_SECS = 10.0


def session_mcp_problems(provider: Any) -> str:
    """One line naming the MCP servers this session could not use, or ``""``.

    The line is for the operator (a run list, a delivered result, a dashboard
    notification), never for a prompt, so the sanitized failure reasons are kept.
    Silent for a clean report, for a provider that keeps none, and for a report
    that cannot be read: a notice is never worth failing a run over.
    """
    if provider is None:
        return ""
    try:
        report = provider.mcp_session_report()
        return report.problem_summary() if report is not None else ""
    except Exception:
        logger.debug("MCP session report unreadable", exc_info=True)
        return ""


def session_mcp_states(provider: Any) -> dict[str, tuple[str, ...]] | None:
    """The servers of *provider*'s session by state, for the turn and the wait tool.

    ``SessionMcpReport.not_ready`` (the servers the session cannot use right now),
    plus ``connected``: the names the report holds as connected. Names only,
    never a failure reason. ``connected`` is what lets a reader say a server has
    connected because the report says so, never because the server stopped being
    listed. ``None`` for no provider, a provider that keeps no report, and a
    report that cannot be read, so the caller says nothing.
    """
    if provider is None:
        return None
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    try:
        report = provider.mcp_session_report()
        if report is None:
            return None
        states = _split_secret_withheld(
            dict(report.not_ready()), getattr(report, "secret_withheld", ())
        )
        if runtime_fabric_on():
            # Set by ``acp.mcp_reattempt.reattempt_front_now`` once it asked for a connect.
            under_way = getattr(report, "reconnecting", None)
            states = _reconnecting_as_connecting(states, under_way)
        unusable = {name for names in states.values() for name in names}
        ready = (report.payload() or {}).get("ready") or ()
        connected = tuple(n for n in ready if isinstance(n, str) and n not in unusable)
        if connected:
            states["connected"] = connected
        return states
    except Exception:
        logger.debug("MCP session report unreadable", exc_info=True)
        return None


def _reconnecting_as_connecting(
    states: dict[str, tuple[str, ...]], reconnecting: Callable[[str], bool] | None
) -> dict[str, tuple[str, ...]]:
    """*states* with each ``failed`` server being connected again moved to ``connecting``.

    A gatewayd restart cut its connect and the session asked for another at once
    (``acp.mcp_reattempt.reattempt_front_now``). Until the engine acts on that it still
    lists the old failure, and a chat told of it would give up on a server that is coming.
    """
    if reconnecting is None:
        return states
    back = tuple(name for name in states.get("failed", ()) if reconnecting(name))
    if not back:
        return states
    moved = dict(states, connecting=(*states.get("connecting", ()), *back))
    moved["failed"] = tuple(name for name in states["failed"] if name not in back)
    return {state: names for state, names in moved.items() if names}


def session_mcp_report_blank(provider: Any) -> bool:
    """True when *provider*'s MCP report holds nothing: what a reset leaves.

    A reset replaces the report with a fresh one, so its payload is ``None`` (no
    session begun) or a payload whose every entry is empty. A report that holds
    any server in any state, a bucket or a payload key alike, is not blank. A
    provider that keeps no report, and a report that cannot be read, are blank:
    they hold nothing a caller could read instead of an earlier reading.
    """
    if provider is None:
        return True
    try:
        report = provider.mcp_session_report()
        payload = report.payload() if report is not None else None
    except Exception:
        logger.debug("MCP session report unreadable", exc_info=True)
        return True
    return not payload or not any(payload.values())


def _split_secret_withheld(
    states: dict[str, tuple[str, ...]], held: Any
) -> dict[str, tuple[str, ...]]:
    """*states* with the ``disabled`` servers of *held* moved to ``secret_withheld``.

    The spec rebuild mutes a server whose ``secret://`` env nothing would resolve
    the way an owner switches one off, but its switches still read on, so telling
    the user to switch it on fixes nothing. Only the chat's readers see this state;
    the report's own payload keeps ``disabled``.
    """
    held = {n for n in held if isinstance(n, str)} if isinstance(held, (tuple, list)) else set()
    off = states.get("disabled", ())
    if not held or not any(n in held for n in off):
        return states
    split: dict[str, tuple[str, ...]] = {}
    for state, names in states.items():
        if state != "disabled":
            split[state] = names
            continue
        if kept := tuple(n for n in names if n not in held):
            split["disabled"] = kept
        split["secret_withheld"] = tuple(n for n in names if n in held)
    return split


class TurnMcpStatesReader:
    """The reader a gateway installs on its context builder for the ``[MCP SERVERS]`` block.

    *sessions* answers ``get_provider(session_key)``. Calling the reader reads a
    session's states (:func:`session_mcp_states`). :meth:`told` is called by the
    block with the servers it spells out as still starting and a mark only that
    block carries. When they include every server the session's start skipped
    and still waits on, a prompt that carries the mark goes out without waiting
    for them (``session_handle_mcp.hold_untold_first_turn``). A read alone
    records nothing, and a block that was built and never sent exempts no other
    prompt. :meth:`block_built` is called with the block and the call that
    builds it again, so the session can send what is true when it writes the
    prompt (``acp.mcp_block_refresh``). :meth:`not_tracked` is how many servers
    the session's report does not track, which the block says once.
    """

    def __init__(self, sessions: Any) -> None:
        self._sessions = sessions

    def __call__(self, session_key: str) -> dict[str, tuple[str, ...]] | None:
        from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

        if runtime_fabric_on():
            from kiro_crew.acp.mcp_start_history_fabric import turn_states  # noqa: PLC0415

            return turn_states(self._sessions.get_provider(session_key))
        return session_mcp_states(self._sessions.get_provider(session_key))

    def not_tracked(self, session_key: str) -> int:
        """How many servers *session_key*'s report left out at its bound; 0 if it cannot be read."""
        return _reports_left_out(self._sessions.get_provider(session_key))

    def told(self, session_key: str, mark: str, named: tuple[str, ...]) -> None:
        """Hand *session_key*'s session what the block marked *mark* spells out. Never raises."""
        try:
            provider = self._sessions.get_provider(session_key)
            report = provider.mcp_session_report() if provider is not None else None
            if report is not None:
                report.note_turn_told(mark, named)
        except Exception:
            logger.debug("MCP session report unreadable", exc_info=True)

    def block_built(self, session_key: str, block: str, again: Callable[[], str]) -> None:
        """Hand *session_key*'s session the built *block* and the call that builds it again.

        *again* answers the block for the session's states as they are when it
        is called.
        The session calls it when it writes the prompt that carries *block*.
        Never raises: a provider whose report keeps no block sends it as built.
        """
        try:
            provider = self._sessions.get_provider(session_key)
            report = provider.mcp_session_report() if provider is not None else None
            if report is not None:
                report.note_turn_block(block, again)
        except Exception:
            logger.debug("MCP session report keeps no turn block", exc_info=True)


#: How long one ``mcp_server_wait`` call waits for a server that is still
#: connecting. Sized from measured starts: the largest healthy set measured (64
#: servers) was fully connected about 35 s after its session started, and the
#: engine itself gives one server 60 s by default once it holds a connect slot.
#: So this is that budget plus the longest queue seen; past it a server is hung
#: or queued behind hung ones, and the turn goes on without it.
MCP_SERVER_WAIT_SECS = 90.0

#: Names an ``unknown`` answer lists so a misspelt server name can be corrected.
_STATE_NAMES_LISTED = 32


def mcp_server_state(provider: Any, name: str) -> dict[str, Any]:
    """What is true of the server *name* in *provider*'s session, for ``mcp_server_wait``.

    ``{"mcp_server_state": <state>}`` with the session report's own word
    (``connected``, ``connecting``, ``failed``, ``needs_sign_in``, ``disabled``,
    ``registry_dropped``; :func:`session_mcp_states` adds ``secret_withheld``) or
    ``unknown``. A name that differs from one of the
    session's servers only by case is read as that server when it can mean only
    one. ``unknown`` also carries ``mcp_server_names``: the servers the name could
    mean, else the names this session cannot use yet, so it can be corrected
    (the first few, with ``mcp_server_names_more`` counting the rest). When the
    report's bound kept server reports out, ``unknown`` says so with their count
    (``mcp_reports_left_out``): the server asked about may be one of them, which
    is a different thing from a server nothing reported. A provider that keeps no
    report, or one that cannot be read, answers ``unknown``: the caller then says
    it could not tell.
    """
    states = session_mcp_states(provider)
    if states is None:
        return {"mcp_server_state": "unknown"}
    by_name = {known: state for state, names in states.items() for known in names}
    alike = [known for known in by_name if known.casefold() == name.casefold()]
    # Two servers may differ only by case, so the exact name is read first and a
    # different spelling is taken for a server only when it can mean one.
    if name in by_name:
        exact = name
    elif len(alike) == 1:
        exact = alike[0]
    else:
        exact = None
    if exact is not None:
        return {"mcp_server_state": by_name[exact]}
    listed = alike or [known for known, state in by_name.items() if state != "connected"]
    answer: dict[str, Any] = {
        "mcp_server_state": "unknown",
        "mcp_server_names": listed[:_STATE_NAMES_LISTED],
    }
    if len(listed) > _STATE_NAMES_LISTED:
        answer["mcp_server_names_more"] = len(listed) - _STATE_NAMES_LISTED
    left_out = _reports_left_out(provider)
    if left_out:
        answer["mcp_reports_left_out"] = left_out
    return answer


def _reports_left_out(provider: Any) -> int:
    """How many server reports *provider*'s session report left out at its bound; 0 if unreadable."""
    try:
        left_out = getattr(provider.mcp_session_report(), "left_out", 0)
    except Exception:
        logger.debug("MCP session report unreadable", exc_info=True)
        return 0
    return left_out if isinstance(left_out, int) and left_out > 0 else 0


def given_up_servers(provider: Any) -> tuple[str, ...]:
    """The servers *provider*'s session has given up on, or ``()``.

    ``SessionMcpReport.given_up``: failed, or still starting
    :data:`MCP_SERVER_WAIT_SECS` after the session began, the point past which
    a server is hung. Silent for no provider, one that keeps no report, and a
    report that cannot be read.
    """
    if provider is None:
        return ()
    try:
        report = provider.mcp_session_report()
        names = report.given_up(MCP_SERVER_WAIT_SECS) if report is not None else ()
    except Exception:
        logger.debug("MCP session report unreadable", exc_info=True)
        return ()
    if not isinstance(names, (tuple, list)):
        return ()
    return tuple(name for name in names if isinstance(name, str) and name)


async def wait_for_declared_mcp(
    provider: Any, timeout: float, *, seen_by: Any = None, run: str = "Unattended run"
) -> None:
    """Hold a run's first prompt until the spec's servers report.

    Best-effort and bounded by *timeout*: a provider without the capability, or
    one whose wait fails, lets the run go ahead, and :func:`declared_mcp_missing`
    then says what it lacks. *run* names the run in the warnings.

    *seen_by* is another live session on the same host that already started
    these servers (a sub-agent's parent). A server it has given up on
    (:func:`given_up_servers`) is not waited for: the wait could only run to its
    bound for it. Every other server is waited for as before, so one that comes
    up within the bound is still in the first turn.

    shortcut: matched by server name, not by config. A run whose spec gives a
    name the other session also uses a different command is not held for it;
    compare config digests if that is ever seen.
    """
    if provider is None or timeout <= 0:
        return
    skip = given_up_servers(seen_by)
    started = time.monotonic()
    try:
        if skip:
            missing = await provider.wait_for_declared_mcp(timeout, skip)
        else:
            missing = await provider.wait_for_declared_mcp(timeout)
    except Exception:
        logger.debug("declared MCP wait failed", exc_info=True)
        return
    if not missing:
        return
    unwaited = [str(name) for name in missing if name in skip]
    waited_for = [str(name) for name in missing if name not in skip]
    if unwaited:
        logger.warning(
            "%s not waiting for MCP server(s) a live session on this host gave up on: %s",
            run,
            ", ".join(unwaited),
        )
    if waited_for:
        # The run prompts anyway; this line is when and how long it waited. A
        # server that failed or was dropped ends the wait early, so it is measured.
        logger.warning(
            "%s prompting after a %.1fs wait (bound %gs) without declared MCP server(s): %s",
            run,
            time.monotonic() - started,
            timeout,
            ", ".join(waited_for),
        )


def _declared(provider: Any, reader: str) -> tuple[str, ...]:
    if provider is None:
        return ()
    try:
        report = provider.mcp_session_report()
        names = getattr(report, reader)() if report is not None else ()
        return tuple(name for name in names if isinstance(name, str) and name)
    except Exception:
        logger.debug("MCP session report unreadable", exc_info=True)
        return ()


def declared_mcp_missing(provider: Any) -> tuple[str, ...]:
    """The agent spec's servers this session cannot use, or ``()``.

    Read from the session's own report, so it covers a server that failed, one
    awaiting authorization and one that never reported: the run's outcome
    turns on it. Silent for a provider that keeps no report and for one that
    cannot be read.
    """
    return _declared(provider, "declared_not_ready")


def missing_mcp_notice(provider: Any) -> str:
    """The operator line naming declared servers that never reported, or ``""``.

    A failed or awaiting-authorization server is not repeated here:
    :func:`session_mcp_problems` already names it, with its reason. One the
    report holds as ``registry_dropped`` did report, as a server the host will
    not start, so it is named as dropped by the MCP registry, never as silent.
    """
    names = _declared(provider, "declared_never_reported")
    if not names:
        return ""
    dropped = set((session_mcp_states(provider) or {}).get("registry_dropped", ()))
    silent = [name for name in names if name not in dropped]
    gone = [name for name in names if name in dropped]
    parts = ["Declared MCP servers that never reported: " + ", ".join(silent)] if silent else []
    if gone:
        parts.append(
            "Declared MCP servers the organization's MCP registry dropped "
            "(they will not start): " + ", ".join(gone)
        )
    return "; ".join(parts)


def declared_mcp_not_ready_note(provider: Any) -> str:
    """One line naming every declared server the run went without, or ``""``.

    For a surface that prints no :func:`session_mcp_problems` line beside it (a
    cron or heartbeat result), so a failed declared server is named here too.
    """
    names = declared_mcp_missing(provider)
    if not names:
        return ""
    return "MCP servers declared by the agent spec were not ready in this run: " + ", ".join(names)


#: How many run keys (a cron job, a heartbeat task) keep the
#: last not-ready note they printed. Past it the oldest key is forgotten, which
#: costs that key one repeat of its note, never a missed new one.
_LAST_NOTE_CAP = 1024
_last_notes: OrderedDict[str, str] = OrderedDict()
_last_notes_lock = threading.Lock()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def declared_mcp_not_ready_change(provider: Any, run_key: str, *, record: bool = True) -> str:
    """:func:`declared_mcp_not_ready_note`, only when it differs from *run_key*'s last run.

    A scheduled run repeats on its own, so the same missing servers would
    otherwise lead every result it sends. The note is printed when the set of
    servers changes, including when it comes back after a clean run. Kept in
    this process only: a gateway restart prints it once more. With *record*
    false the run is not remembered: its result is not delivered, so the next
    delivered one must still carry the note.
    """
    return declared_mcp_note_change(run_key, declared_mcp_not_ready_note(provider), record=record)


def declared_mcp_note_change(run_key: str, note: str, *, record: bool = True) -> str:
    """*note* when it differs from the last one recorded for *run_key*, else ``""``.

    The store behind :func:`declared_mcp_not_ready_change`, for a caller that
    records the note only once its result is stored (a cron agent sequence).
    """
    key, value = _digest(run_key), _digest(note)
    with _last_notes_lock:
        last = _last_notes.get(key)
        if record:
            _last_notes.pop(key, None)
            _last_notes[key] = value
            while len(_last_notes) > _LAST_NOTE_CAP:
                _last_notes.popitem(last=False)
    return note if note and value != last else ""
