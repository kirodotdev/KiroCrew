"""The KAS workflow router's requests and reads: rows, recipes, run lists, step transcripts.

Each function here whose first parameter is ``self`` is a
:class:`~kiro_crew.kas_workflows.router.KasWorkflowRouter` method: the class binds it
by name (``run = _r_reads.run``), so it reads and writes the router's own state, and a
patch of the method on the class or on an instance reaches every caller. Nothing here
redacts: text a person sees is redacted in ``router.py``, the module the security
posture registry names as its sink.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router_base import (
    MAX_CHAT_SESSIONS_LISTED,
    MAX_INSPECTED_RUNS,
    KasWorkflowError,
    StepNotStarted,
    _alive,
    _gate_node_actions,
    _project,
    _strip_node_actions,
)

if TYPE_CHECKING:
    from kiro_crew.kas_workflows.router import KasWorkflowRouter

#: The router's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.kas_workflows.router")


async def _call(
    self: KasWorkflowRouter, runtime: Any, method: str, params: dict[str, Any]
) -> dict[str, Any]:
    try:
        return await runtime.extension_request(method, params, timeout=self._timeout)
    except Exception as exc:
        short = method.rsplit("/", 1)[-1]
        raise KasWorkflowError(f"Kiro Agent refused {short}: {exc}") from exc


async def _reader(self: KasWorkflowRouter) -> Any:
    """A live KAS process for parentless reads, spawning one if none is up."""
    for runtime in list(self._runtimes):
        if runtime.is_alive():
            return runtime
    async with self._query_lock:
        runtime = self._query_runtime
        if runtime is not None and runtime.is_alive():
            return runtime
        try:
            runtime = await self._query_factory()
        except Exception as exc:
            raise KasWorkflowError(f"Kiro Agent could not start: {exc}") from exc
        self._query_runtime = runtime
        return runtime


@dataclass(frozen=True)
class _HeldAsks:
    """The asks the router holds for a person, by run id, read once per list of rows."""

    #: The attention kind of each run's held asks (:func:`_held_asks`).
    kinds: dict[str, str]
    #: The runs with a plan handoff held for a person.
    plans: frozenset[str]


def _held_asks(router: KasWorkflowRouter) -> _HeldAsks:
    """Each run's attention kind for the asks the router holds, and the runs with a held plan.

    Kiro Agent's row does not list every one of them: not a running run's plan
    handoff, and not a step's permission request that follows the person's
    reply to that step. So a row's controls take the router's word: ``input``
    for a held question, else ``approval`` for a held plan or step approval.
    """
    kinds = {a.workflow_id: wire.ATTENTION_KIND_APPROVAL for a in router._pending.values()}
    kinds.update((q.workflow_id, wire.ATTENTION_KIND_INPUT) for q in router._questions.values())
    plans = frozenset(a.workflow_id for a in router._pending.values() if a.is_plan)
    return _HeldAsks(kinds, plans)


def _row(
    self: KasWorkflowRouter, workflow_id: str, held_asks: _HeldAsks | None = None
) -> dict[str, Any] | None:
    """One run's row; *held_asks* is :func:`_held_asks`, read once by a caller of many rows."""
    held = _held_asks(self) if held_asks is None else held_asks
    row = self.mirror.row(
        workflow_id,
        plan_waiting=workflow_id in held.plans,
        held_ask=held.kinds.get(workflow_id),
    )
    if row is None:
        return None
    live = _alive(self._run_runtime.get(workflow_id))
    driven = live is not None
    if driven:
        server = live
    elif row.get("status") in wire.TERMINAL_RUN_STATUSES:
        server = self._finished_runtime(workflow_id)
    else:
        server = None
    reachable = server is not None
    if not reachable:
        # KAS would accept these, but only on the process that holds the
        # run: until the run's chat reconnects nothing here can send them.
        # A finished run may still be deleted from any process.
        row["actions"] = [a for a in row.get("actions", []) if a == wire.RUN_ACTION_DELETE]
        _strip_node_actions(row.get("nodes") or [])
    else:
        # Only what the serving Kiro Agent advertised (gap 20).
        methods = wire.extension_methods(getattr(server, "_agent_capabilities", None))
        if methods is not None:
            row["actions"] = wire.gate_actions(list(row.get("actions", [])), methods)
            _gate_node_actions(row.get("nodes") or [], methods)
    return {**row, "slotKey": self.slot_of(workflow_id), "driven": driven}


def run_row(self: KasWorkflowRouter, workflow_id: str) -> dict[str, Any] | None:
    """One run's row as every surface reads it (actions gated on its driver)."""
    return self._row(workflow_id)


def holds_run(self: KasWorkflowRouter, workflow_id: str) -> bool:
    """Whether this router knows run *workflow_id* at all: a row, a live driver (also one
    whose row the mirror refused), or a parent session. One it does not know it refuses."""
    return (
        self._row(workflow_id) is not None
        or self._run_runtime.get(workflow_id) is not None
        or self.mirror.parent_of(workflow_id) is not None
    )


def rows(self: KasWorkflowRouter) -> list[dict[str, Any]]:
    out = []
    held = _held_asks(self)
    for row in self.mirror.rows(held_asks=held.kinds):
        wid = row.get("workflowId")
        if isinstance(wid, str):
            out.append(self._row(wid, held) or row)
    return out


async def recipes(self: KasWorkflowRouter, cwd: str) -> list[dict[str, Any]]:
    runtime = await self._reader()
    project = await asyncio.to_thread(_project, cwd)
    response = await self._call(runtime, wire.METHOD_LIST_RECIPES, {"workspacePaths": [project]})
    return [r.to_payload(project) for r in wire.parse_recipes(response)]


async def runs(self: KasWorkflowRouter, cwd: str) -> list[dict[str, Any]]:
    """Every run in *cwd*'s bucket, from disk. Nothing is loaded or resumed.

    The answer is the project's whole run list, so a run an earlier list of
    this project returned and this one omits was deleted elsewhere (the IDE,
    another process) and is dropped here too (gap 19), unless a process of
    this gateway still drives it.
    """
    runtime = await self._reader()
    project = await asyncio.to_thread(_project, cwd)
    response = await self._call(runtime, wire.METHOD_LIST, {"workspacePaths": [project]})
    summaries = wire.parse_run_list(response)
    changed, forgotten = self.mirror.apply_scoped_list(
        project,
        summaries,
        keep=lambda wid: _alive(self._run_runtime.get(wid)) is not None,
    )
    if changed or forgotten:
        self.revision += 1
    await self._ensure_chat_sessions()
    for wid in forgotten:
        self._forget_deleted(wid)
    ids = {s.workflow_id for s in summaries}
    return [row for row in self.rows() if row.get("workflowId") in ids]


def _forget_deleted(self: KasWorkflowRouter, workflow_id: str) -> None:
    """A run deleted outside this gateway: drop what is held for it here."""
    self._run_runtime.pop(workflow_id, None)
    self._inspected.discard(workflow_id)
    self._step_transcripts.forget_run(workflow_id)
    for key in [k for k, a in self._pending.items() if a.workflow_id == workflow_id]:
        approval = self._pending.pop(key)
        self._drop_claim(approval.claim)
        self._decided_under.pop(key, None)
        self._retire(key)
    for key in [k for k, q in self._questions.items() if q.workflow_id == workflow_id]:
        question = self._questions.pop(key)
        self._drop_claim(question.claim)
        self._retire(key)


async def _run_project(self: KasWorkflowRouter, workflow_id: str, runtime: Any) -> str:
    """The directory a step session of *workflow_id* is loaded in on *runtime*.

    The run's own project as *runtime*'s ``inspect`` reports it
    (``state.workspacePath``), else the process's directory; ``""`` when neither
    is known.
    """
    cwd = str(getattr(runtime, "_work_dir", "") or "")
    try:
        answer = await self._call(runtime, wire.METHOD_INSPECT, {"workflowId": workflow_id})
    except KasWorkflowError:
        return cwd
    state = wire.as_mapping(answer.get("state")) or {}
    return wire.as_str(state.get("workspacePath")) or cwd


async def _reads_unfamiliar_share(
    self: KasWorkflowRouter, command: str, workflow_id: str, claim: Any
) -> bool:
    """Whether *command* reads a Windows share the tool gate asks for.

    ``hooks.reads_unfamiliar_share``, with the run's own project (:func:`_run_project`)
    among the places it does not ask for; the project is read only for a command that
    names a share at all. A claim whose runtime is gone, or a project that cannot be
    read, leaves the read to a person.
    """
    from kiro_crew.hooks import reads_unfamiliar_share

    if not await asyncio.to_thread(reads_unfamiliar_share, command):
        return False
    live = claim.runtime() if claim is not None and claim.runtime is not None else None
    if live is None:
        return True
    try:
        project = await self._run_project(workflow_id, live)
    except Exception:  # noqa: BLE001 -- an unreadable project asks
        logger.debug("run project unreadable for %s", workflow_id, exc_info=True)
        return True
    return await asyncio.to_thread(reads_unfamiliar_share, command, project_dir=project)


async def step_transcript(
    self: KasWorkflowRouter, workflow_id: str, node_id: str, path: str | None = None
) -> dict[str, Any]:
    """One step's own conversation (the IDE's step chat), from the frames its process sent.

    *path* (root-relative runtime path, e.g. ``loop/iter-1/code``) picks one
    instance of a node a loop runs more than once; without it the latest
    instance of *node_id* is read.

    Only a step of a run the mirror holds, or of one whose parent session is, or
    was, one of this gateway's chats (asked of KAS with ``inspect``), is served,
    and its session id comes from KAS's own run state, never from the caller. A
    run whose step sessions are not mirrored yet (after a gateway restart) is
    read once with ``inspect`` first. The conversation is the
    router's own copy of the step's ``session/update`` frames
    (:mod:`kiro_crew.kas_workflows.step_transcripts`); a step whose start this
    gateway did not see is replayed once first (:func:`_replay_step`). Raises
    :class:`KasWorkflowError` when the step has not started.
    """
    from kiro_crew.kas_workflows.step_transcripts import render

    inspected = self.mirror.status(workflow_id) is None
    if inspected:
        await _fold_own_run(self, workflow_id)

    def lookup() -> str | None:
        # A path names one instance (a loop body's iteration); a bare id
        # names the latest instance, which is all a path-less caller means.
        if path:
            return self.mirror.step_session_at(workflow_id, path)
        return self.mirror.step_session(workflow_id, node_id)

    session_id = lookup()
    reader = await self._reader() if session_id is None and not inspected else None
    if session_id is None and not inspected and self._serves(reader, wire.METHOD_INSPECT):
        try:
            response = await self._call(reader, wire.METHOD_INSPECT, {"workflowId": workflow_id})
        except KasWorkflowError:
            response = None
        if response is not None and self.mirror.apply_load(response) is not None:
            self.revision += 1
        session_id = lookup()
    if session_id is None:
        raise StepNotStarted("This step has not started.")
    if not self._step_transcripts.complete(session_id):
        await _replay_step(self, workflow_id, node_id, session_id)
    snapshot = self._step_transcripts.snapshot(session_id)
    return await asyncio.to_thread(render, snapshot, workflow_id, node_id, session_id)


async def _fold_own_run(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Fold in a run the mirror does not hold, when one of this gateway's chats parents it.

    KAS's ``inspect`` reads a run from any project and names its parent. Raises
    :class:`KasWorkflowError` for a run KAS cannot read and for one whose parent
    no chat of this gateway ever held, which is then not folded in.
    """
    await self._ensure_chat_sessions()
    unknown = KasWorkflowError("That workflow run is not known here.")
    reader = await self._reader()
    if not self._serves(reader, wire.METHOD_INSPECT):
        raise unknown
    try:
        response = await self._call(reader, wire.METHOD_INSPECT, {"workflowId": workflow_id})
    except KasWorkflowError:
        raise unknown from None
    state = wire.as_mapping(response.get("state")) or {}
    if self._chat_of_session(wire.as_str(state.get("parentSessionId")) or "") is None:
        raise unknown
    if self.mirror.apply_load(response) is not None:
        self.revision += 1


async def _replay_runtime(self: KasWorkflowRouter, workflow_id: str) -> Any:
    """The process a step of *workflow_id* is replayed on, or None.

    The process that drives the run. A finished run has none after a gateway
    restart or once its chat's process is gone; nothing drives it to race and
    none of its steps' requests is open, so any process may replay it, as any
    process may delete it. An unfinished run is never loaded elsewhere: the
    load could ask its steps' open requests on a process that does not drive
    the run, and an answer there would move the run on that process.
    """
    runtime = _alive(self._run_runtime.get(workflow_id))
    if runtime is not None or self.mirror.status(workflow_id) not in wire.TERMINAL_RUN_STATUSES:
        return runtime
    try:
        return await self._reader()
    except KasWorkflowError:
        return None


async def _replay_step(
    self: KasWorkflowRouter, workflow_id: str, node_id: str, session_id: str
) -> None:
    """Have a Kiro Agent process replay one step's history, once.

    ``session/load`` on the process :func:`_replay_runtime` names makes Kiro
    Agent send the step's history as ``session/update`` frames, which the step's
    transcript takes as they arrive (``router_gate._observe_step_update``); the
    step is routed to that process first so they reach it. A load already in
    flight for the step is awaited, not repeated. The load is strict
    (``requireExisting``), so it never creates a session, and runs in the run's
    own project as KAS's ``inspect`` reports it (``state.workspacePath``), else
    the process's directory. With no process to load on, with
    ``agent.kas_workflows`` off, or when the load is refused, the transcript
    keeps what it holds and reads as truncated; the next request tries again.
    """
    from kiro_crew.kas_workflows import chat as kas_chat

    async def _go() -> None:
        # A load replays the step's open permission requests, which the router
        # then decides under the chat's mode; with the switch off the route reads.
        if not await asyncio.to_thread(kas_chat.chat_workflows_enabled):
            return
        runtime = await _replay_runtime(self, workflow_id)
        if runtime is None:
            return
        cwd = await self._run_project(workflow_id, runtime)
        if not cwd:
            return
        self._route_step(session_id, weakref.ref(runtime))
        self._step_transcripts.open(session_id, (workflow_id, node_id), complete=False)
        try:
            answer = await self._call(
                runtime,
                wire.METHOD_SESSION_LOAD,
                {
                    "sessionId": session_id,
                    "cwd": cwd,
                    "mcpServers": [],
                    "_meta": {"kiro": {"requireExisting": True}},
                },
            )
        except KasWorkflowError:
            logger.info("workflow step session did not load for %s", workflow_id)
            return
        self._step_transcripts.note_models(session_id, answer.get("configOptions"))
        self._step_transcripts.finish_replay(session_id, replayed=True)

    try:
        await _load_once(self, workflow_id, session_id, _go)
    except KasWorkflowError:
        return  # a reply's load that was refused: the transcript reads as truncated


async def _load_once(
    self: KasWorkflowRouter,
    workflow_id: str,
    session_id: str,
    load: Callable[[], Awaitable[None]],
) -> None:
    """Run *load*, which loads step session *session_id*, unless a load of it is in flight.

    Each load replays the step's whole history into its transcript, so a second
    one at the same time would add every frame again: a load in flight, a
    step chat's replay or a reply's, is awaited instead, and its error raised.
    Shielded: a caller that goes away leaves the load to finish for the next one.
    """
    loads = self._step_transcripts.loads
    running = loads.get(session_id)
    if running is None:
        running = asyncio.ensure_future(load())
        loads[session_id] = running

        def _settled(done: asyncio.Future[None]) -> None:
            if loads.get(session_id) is done:
                loads.pop(session_id, None)
            if not done.cancelled() and done.exception() is not None:
                logger.info("workflow step session load failed for %s", workflow_id)

        running.add_done_callback(_settled)
    await asyncio.shield(running)


async def chat_runs(
    self: KasWorkflowRouter, slot_key: str, *, limit: int = 20
) -> list[dict[str, Any]]:
    """The newest *limit* runs *slot_key*'s chat parents, as KAS lists them.

    The mirror is memory: after a gateway restart it holds only runs that
    have spoken since. So KAS is asked, with ``_kiro/workflow/list`` scoped by
    session: once for the chat's current session and once for each earlier one
    (at most :data:`MAX_CHAT_SESSIONS_LISTED` in all), since a run keeps the
    session it started under as its parent. Each answer names every run of that
    session's projects; only those whose parent is one of the chat's sessions
    are kept. A run whose step tree is not mirrored is then read once with
    ``inspect``. Never ``load``: that takes a run over.
    """
    await self._ensure_chat_sessions()
    sessions = self._chat_session_ids(slot_key)[:MAX_CHAT_SESSIONS_LISTED]
    if not sessions:
        return []
    reader = await self._reader()
    answers = await asyncio.gather(
        *(self._call(reader, wire.METHOD_LIST, {"sessionId": sid}) for sid in sessions),
        return_exceptions=True,
    )
    listed: dict[str, wire.RunSummary] = {}
    for answer in answers:
        if isinstance(answer, BaseException):
            if not isinstance(answer, Exception):
                raise answer
            # A session KAS cannot find lists nothing; the others still do.
            logger.debug("a chat session's runs could not be listed", exc_info=answer)
            continue
        for summary in wire.parse_run_list(answer):
            if summary.parent_session_id in sessions:
                listed.setdefault(summary.workflow_id, summary)
    if self.mirror.apply_summaries(listed.values()):
        self.revision += 1
    # The chat's runs the mirror already holds count too, so a list that failed
    # loses none of what this gateway has seen.
    created = {
        wid: str((self.mirror.row(wid) or {}).get("createdAt") or "")
        for wid in self.mirror
        if wid in listed or self.slot_of(wid) == slot_key
    }
    mine = sorted(created, key=lambda w: created[w], reverse=True)[:limit]
    missing = [w for w in mine if w not in self._inspected and not self.mirror.has_plan(w)]
    if missing and self._serves(reader, wire.METHOD_INSPECT):
        for workflow_id in missing:
            self._inspected.add(workflow_id)
            while len(self._inspected) > MAX_INSPECTED_RUNS:
                self._inspected.pop()
            try:
                response = await self._call(
                    reader, wire.METHOD_INSPECT, {"workflowId": workflow_id}
                )
            except KasWorkflowError:
                logger.debug("chat run %s could not be inspected", workflow_id)
                continue
            if self.mirror.apply_load(response) is not None:
                self.revision += 1
    held = _held_asks(self)
    return [row for row in (self._row(w, held) for w in mine) if row is not None]


def run(self: KasWorkflowRouter, workflow_id: str) -> dict[str, Any]:
    row = self._row(workflow_id)
    if row is None:
        raise KasWorkflowError("No run with that id is known; list its project first.")
    return {
        **row,
        "approvals": self.approvals(workflow_id),
        "questions": self.questions(workflow_id),
    }
