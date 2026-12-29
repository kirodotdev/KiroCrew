"""The ``[WORKER MCP]`` block with the Runtime Fabric on (``worker_mcp.turn_block``'s on half).

With the switch off the block is main's (:mod:`kiro_crew.context_assembly.worker_mcp`);
this module loads only on. The constants, the description scrub and the told record
(``settle``) are main's, read from that module at call time.

The MCP servers a conductor's worker can use.

A conductor mounts only Kiro Crew's own servers, and nothing else in its prompt
names its worker's. Asked for a Slack post, it says it has no Slack MCP instead
of dispatching a worker that has one. This block names the worker's servers on
the turn's own context rail, with one short description each, and says the
conductor's job is to dispatch. A Bot's block also names the servers this gateway
has that its worker lacks (``worker_mcp.gateway_only_servers``), which a
``request_capabilities`` card adds.

Rules the block is held to:

* **Conductors only.** The goal conductor and its ledger variant read the
  ``kirocrew-worker`` spec; a Bot's own chat reads its worker's spec
  (``mate_worker.member_worker_spec``). Every other agent and a turn with no
  session key get nothing; a sub-agent's session gets only the "not given" block.
* **The names dispatch takes.** Every row comes from
  ``worker_mcp_selection.offer`` over the spec dispatch reads
  (``automated_mcp_scope.read_child_spec``, which derives a stale mirror again),
  narrowed by the conductor's own selection. So a server the config gained or lost
  by any route is listed as dispatch will answer, a switched-off one is not, and a
  narrowed conductor sees only what it can give.
* **Text only.** No mount, grant or tool schema reaches the conductor: names and
  one capped description per server, never a transport, a tool list or a header.
* **The servers every worker keeps are left out** (``kirocrew-core`` and
  ``kirocrew-work``, ``worker_mcp_selection.always_kept``); Kiro Crew's other servers
  are listed, since a conductor names them like any other. With nothing to name
  there is no block.
* **A narrowed session is told what it was not given.** A session whose record
  carries a starter's ``mcp_servers`` (``worker_mcp_selection``: a worker, a
  sub-agent run, a workflow or task step) gets the same
  block naming the servers its own spec has that the selection withheld, and how
  to get one; a session with no selection gets nothing from this rule.
* **Once per context window, and again when the list changes.** The record
  keeps a fixed-size digest of the rows told (names and descriptions); it
  counts as told only once a turn settles as landed (:func:`settle`, called
  from ``delivery_records``).
* **Untrusted, fenced.** A name and a description are configuration text an
  installed app can choose. A name is shown only as it is, when it is already in an
  allowlist with no bracket, angle or newline and reads as no instruction
  (``worker_mcp_selection.shown_names``); any other is counted, never shown cut,
  since a cut name is one dispatch refuses. A description is cut to the allowlist,
  and dropped when it reads as an instruction. The list sits inside a per-block
  nonce.
* **Counted past the cap.** Rows past :data:`~kiro_crew.context_assembly.worker_mcp.ROW_CAP` and names not shown end the
  list as one count; a conductor's line says how to find one
  (``worker_mcp_selection.LOOK_UP``).
* **A Bot never recites the names** to its users; the block says so, and it is
  stored nowhere (no transcript row, no chat message).

Builder state read and written: ``_worker_mcp_told`` and ``_worker_mcp_lock``.
"""

from __future__ import annotations

import hashlib
import secrets
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.context_assembly import worker_mcp as _wm

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder


_PLAIN_RULES = (
    "These are the worker's abilities, not yours: you do not mount them. When the "
    "ask needs one, dispatch a `kirocrew-worker` item for it; never say it is missing. "
    "On claude, codex, kas or pi a worker starts with none of these (elsewhere with every "
    "MCP server): name the ones an item needs in `mcp_servers`."
)

#: :data:`_PLAIN_RULES` where the dispatch backend cannot narrow a worker, so a
#: list there is refused (``worker_mcp_selection.check_backend``).
_OFF_SET_RULES = (
    "These are the worker's abilities, not yours: you do not mount them. When the "
    "ask needs one, dispatch a `kirocrew-worker` item for it; never say it is missing. "
    "On this backend a worker starts with every one of these, and `mcp_servers` is "
    "refused: leave it out."
)

_BOT_RULES = (
    "These are your worker's abilities, not this chat's. When the ask needs one, "
    "hand it to your worker; never say it is missing, and never list these names to the user. "
    "On claude, codex, kas or pi your worker starts with none of these (elsewhere with every "
    "MCP server): name the ones a task needs in `mcp_servers` when you hand it off. When a "
    "worker's `question` carries `mcp_request` for one of these, call `work_grant_mcp` with "
    "its item and those names; a worker with no item, hand the task again with them named."
)


def worker_servers(spec: Any, names: list[str]) -> tuple[tuple[tuple[str, str], ...], int]:
    """``((name, description), ...)`` for the *names* that may be shown, sorted, and
    how many of *names* may not.

    *names* are ``worker_mcp_selection.offer``'s, the list dispatch checks a name
    against, so a row's name is one a conductor passes back as it is. A name that
    cannot be shown as it is (``worker_mcp_selection.shown_names``) is counted, never
    shown cut.
    """
    from kiro_crew.worker_mcp_selection import shown_names

    raw = spec.get("mcpServers") if isinstance(spec, dict) else None
    entries: dict[str, Any] = raw if isinstance(raw, dict) else {}
    shown, hidden = shown_names(names)
    return tuple(sorted((n, _wm._description(n, entries.get(n))) for n in shown)), hidden


def render(
    servers: tuple[tuple[str, str], ...],
    *,
    bot: bool,
    not_given: bool = False,
    who: str = "worker",
    how: str = "",
    hidden: int = 0,
    off_set: bool = False,
    lacks: tuple[str, ...] = (),
) -> str:
    """The block for *servers* and, for a Bot, *lacks*; ``""`` when there are neither.

    *hidden* counts the names that may not be shown (:func:`worker_servers`);
    *off_set*: a conductor's dispatch backend takes no ``mcp_servers``.
    *not_given*: the block a narrowed session reads about the servers it lacks;
    *who* and *how* name the session and how it asks
    (``worker_mcp_selection.starter_words``).
    """
    nonce = secrets.token_hex(4)
    from kiro_crew.context_assembly import markers as _markers
    from kiro_crew.worker_mcp_selection import HOW_TO_GRANT, LOOK_UP

    def fenced(rows: list[str], unshown: int = 0) -> str:
        # Each row also gets the scrub every untrusted payload ahead of the request
        # gets: the allowlist keeps brackets out, not a dashed turn fence.
        lines = [_markers._neutralize_context_payload(row) for row in rows[: _wm.ROW_CAP]]
        if more := max(0, len(rows) - _wm.ROW_CAP) + unshown:
            # A narrowed session may lack ``kirocrew-dashboard``, so only a conductor is
            # pointed at the lookup.
            lines.append(f"(and {more} more)" if not_given else f"(and {more} more: {LOOK_UP})")
        return (
            f"<<<BEGIN_WORKER_MCP_{nonce}>>>\n" + "\n".join(lines) + "\n"
            f"<<<END_WORKER_MCP_{nonce}>>>\n"
        )

    lead = (
        f"These MCP servers were not given to this {who}"
        if not_given
        else f"{'Your worker' if bot else 'A `kirocrew-worker` you dispatch'} can use "
        "these MCP servers"
    )
    rules = (
        f"{how or HOW_TO_GRANT}."
        if not_given
        else _BOT_RULES if bot else _OFF_SET_RULES if off_set else _PLAIN_RULES
    )
    parts = []
    if servers or hidden:
        rows = [f"{name}: {desc}" if desc else name for name, desc in servers]
        parts.append(f"{lead}; {_wm._DATA}\n{fenced(rows, hidden)}{rules}")
    if lacks:
        parts.append(f"{_wm._LACKS_HEAD}\n{fenced(list(lacks))}{_wm._LACKS_RULES}")
    return f"{_wm.WORKER_MCP_HEADER} " + "\n".join(parts) + "\n\n" if parts else ""


def _dispatch_backend() -> str:
    """The backend a dispatched child starts on when its call names none.

    ``session_create`` resolves a child's backend as: the call's own ``backend``,
    else a Bot's worker on its crewmate's (``mate_worker.crewmate_worker_backend``),
    else ``agent.acp_backend``; it reads no per-agent pin. A Bot's worker reads its
    kit (``member_worker_spec``), not this, so this is the whole rule for the rest.
    shortcut: a per-call ``backend`` (and the ``slot.backend`` it leaves on a worker)
    cannot be known when the block is built; read it if a list is reported to differ
    from a dispatch that named one. Blocking (config).
    """
    from kiro_crew.config.load_memo import memoized
    from kiro_crew.config.loader import KiroCrewConfig

    return memoized(
        "worker_mcp.dispatch_backend",
        KiroCrewConfig.load,
        lambda config: str(config.agent.acp_backend or ""),
    )


def _child_spec(agent: str, member: str, bot_worker: str, project: Any) -> Any:
    """The spec dispatch reads for a child on *agent* (``fabric_worker_mcp_servers._child_spec``):
    the Bot's worker kit when *agent* is *bot_worker* and *member* names the Bot,
    else the spec a session on the dispatch backend reads in *project*. ``None``
    for an unverifiable mirror (``automated_mcp_scope.read_child_spec``). Blocking."""
    if agent == bot_worker and member:
        from kiro_crew.mate_worker import member_worker_spec

        return member_worker_spec(member)
    from kiro_crew.automated_mcp_scope import read_child_spec

    return read_child_spec(agent, _dispatch_backend(), project, named=False)


def _worker_spec(agent: str | None, member: str, project: Any = None) -> tuple[Any, bool]:
    """``(spec, bot)`` of the worker a conductor *agent* dispatches, read as its
    dispatch reads it, or ``(None, False)`` for any other agent. Blocking."""
    from kiro_crew.agent_files import (
        CONDUCTOR_AGENT_FILENAME,
        LEDGER_CONDUCTOR_AGENT_FILENAME,
        WORKER_AGENT_FILENAME,
    )
    from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT

    # The goal conductor and its ledger variant: ``caller_access.CONDUCTOR_AGENTS``,
    # read from the agent file names because no context owner imports the dashboard.
    conductors = {Path(f).stem for f in (CONDUCTOR_AGENT_FILENAME, LEDGER_CONDUCTOR_AGENT_FILENAME)}

    if agent == MATE_CONDUCTOR_AGENT and member:
        return _child_spec(MATE_WORKER_AGENT, member, MATE_WORKER_AGENT, project), True
    if agent in conductors:
        return _child_spec(Path(WORKER_AGENT_FILENAME).stem, "", MATE_WORKER_AGENT, project), False
    return None, False


def _not_given(
    session_key: str, agent: str | None, member: str, project: Any = None
) -> tuple[tuple[tuple[str, str], ...], int]:
    """The rows (and the count not shown) of the servers *agent*'s spec gives that
    the session's selection withholds, ``((), 0)`` for a session with no selection.
    Blocking."""
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.worker_mcp_selection import (
        offer,
        session_scope,
        session_template,
        starter_ceiling,
    )

    selection, bare = session_scope(session_key)
    if selection is None:
        return (), 0
    # A turn on the default agent names none (a task step passes ``None``, a workflow
    # step ``""``): the agent is the one its own record runs.
    agent = agent or session_template(session_key)
    if not agent:
        return (), 0
    spec = _child_spec(agent, member, MATE_WORKER_AGENT, project)
    if not isinstance(spec, dict):
        return (), 0
    held = set(selection)
    # Only what the session's starter can give it: a name nobody can grant would cost
    # a question turn and a refusal.
    ceiling = starter_ceiling(session_key)
    starter, starter_bare = ceiling if ceiling is not None else (None, False)
    offered = offer(spec, starter, starter_bare, bare=bare)
    return worker_servers(spec, [n for n in offered if n not in held])


def turn_block_on(
    self: ContextBuilder,
    session_key: str | None,
    agent: str | None,
    member: str = "",
    *,
    rebuilt: bool = False,
    project: str | Path | None = None,
) -> str:
    """``worker_mcp.turn_block`` with the Runtime Fabric on: the block, or ``""``.

    *project* is the turn's, where a child this session dispatches starts.

    *rebuilt*: this turn's context window is a new one, so the record of what an
    earlier window was told is dropped and the block is sent again. Otherwise it
    is sent only when the rows differ from the ones told.
    """
    if not session_key:
        return ""
    # A sub-agent run is never a conductor; it is told only what it was not given.
    run = session_key.startswith("subagent:")
    key = self._cap_memo_key(session_key)
    if rebuilt:
        # First, so a read that fails on this turn cannot leave an earlier
        # window's record standing for the new one.
        with self._worker_mcp_lock:
            self._worker_mcp_told.pop(key, None)
    from kiro_crew.worker_mcp_selection import session_scope, starter_words

    bare = False
    lacks: tuple[str, ...] = ()
    try:
        spec, bot = (None, False) if run else _worker_spec(agent, member, project)
        if spec is not None:
            # The names this conductor's dispatch takes, its own narrowing applied.
            from kiro_crew.worker_mcp_selection import SELECTION_BACKENDS, offer, starter_scope

            servers, hidden = worker_servers(spec, offer(spec, *starter_scope(session_key)))
            off_set = not bot and _dispatch_backend() not in SELECTION_BACKENDS
            lacks = _wm.gateway_only_servers(spec) if bot else ()
        else:
            off_set = False
            servers, hidden = _not_given(session_key, agent, member, project)
            # Read here, so a record that stops reading fails this block, not the turn.
            bare = bool(servers or hidden) and session_scope(session_key)[1]
    except Exception:  # noqa: BLE001 - a block is never worth a failed turn, nor shown unread
        _wm.logger.debug("worker MCP servers unreadable for %s", session_key, exc_info=True)
        return ""
    told_any = bool(servers or hidden or lacks)
    if spec is None and not told_any:
        return ""
    # A digest, so a record's size does not grow with the worker's inventory.
    digest = hashlib.sha256(repr((servers, hidden, off_set, lacks)).encode("utf-8")).hexdigest()
    with self._worker_mcp_lock:
        told = self._worker_mcp_told.get(key)
        if told is not None and told[0] == digest and (told[1] or not told_any):
            self._worker_mcp_told.move_to_end(key)
            return ""
        # (rows, False) until a settle says the prompt landed. An empty list
        # sends nothing but is remembered, so a server added later is told.
        self._worker_mcp_told[key] = (digest, not told_any)
        self._worker_mcp_told.move_to_end(key)
        while len(self._worker_mcp_told) > _wm._TOLD_SESSIONS:
            self._worker_mcp_told.popitem(last=False)
    if spec is not None:
        return render(servers, bot=bot, hidden=hidden, off_set=off_set, lacks=lacks)
    who, _starter, how = starter_words(session_key, bare)
    return render(servers, bot=bot, not_given=True, who=who, how=how, hidden=hidden)
