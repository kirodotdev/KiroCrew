"""What a turn must know before its prompt leaves, read in one trip to a worker thread.

Runtime Fabric only. A turn's start asks many small questions whose answers are on disk:
which agent the chat runs, what its record says, who is signed in, which hooks run. Asked
one by one, each costs a hand-over to a worker thread, and on a busy gateway the loop waits
far longer to get an answer back than the read takes. :func:`prepare` asks them all in one
trip, after the message arrived and under the chat's dispatch lock, and keeps the answers
as one read-only :class:`TurnFacts`.

A step then asks its own question through :func:`ask`, in the place of ``asyncio.to_thread``.
A question with the same function and the same arguments, for a session still in the state
it was read in, takes the answer; every other one is read by its own trip. So a question
that changed between the two, or that :func:`prepare` could not read, is never guessed.

The answers are good until the turn waits for anything: another turn's end, its place in a
line, an engine that starts. Others run meanwhile. A person turns a folder's hooks off or
signs in with another account, and that counts for a turn that has not begun. In an open
chat a turn waits for nothing between its trip and its text. One that did wait for its
session reads what it still asks in one trip more (:func:`look_again`). Only what the turn
was admitted on outlasts a wait: the store its text is written from (:func:`as_admitted`).

A turn that has to write its chat's record makes the write and reads the rest after it, in
one trip too (:func:`record`).

Several of these questions need one and the same source: whether a folder's hooks may run,
and which hook files the person has. Within a trip the first of them reads it and the
others take that (:func:`once`), so the hooks a turn runs and what it says about them come
from one read. The next trip reads it anew.

One thing is kept from one message to the next: which of the files that name a session to
its tools a turn wrote, and for whom (:func:`identity_write`). The trip reads them the way
a tool does, and a turn whose session they name does not write them anew.

Each question is asked with the function object the step asks it with, from the namespace
the step reads it in (``dashboard.chat_runner`` for the chat turn's owners).

A step that reads no file and takes no lock needs no worker thread at all: it runs where it
is, through :func:`here`. A worker thread would hold the interpreter for just as long.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import functools
import json
import logging
import threading
import time
import types
from collections.abc import Callable, Coroutine, Generator, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any, NamedTuple, ParamSpec, TypeVar

from kiro_crew import chat_sandbox_floor, cpu_lane
from kiro_crew.agent_sdk.hook_file_conversion import unread_hook_file_matchers
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.executors_fabric import run_admitted_on
from kiro_crew.image_refs import _ANY_IMAGE_SUFFIX_RE
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")

#: The longest prompt that is looked through on the loop: half a millisecond of prose.
_MAX_SCANNED_CHARS = 100_000
#: A mapping is written anew once a day: one nothing refreshed for a week is taken for a
#: dead session's and removed (``session_pid_mappings._prune_stale_session_token_files``).
_REFRESH_SECS = 86_400.0
#: The mappings remembered, two for each open chat; the one used longest ago goes first.
_MAX_WRITTEN = 1_024
#: Where a person's trip waits and where a background turn's does: the line, by the name
#: ``executors._loop_admission`` keeps it under, and how many of it read at once. The others
#: hold no thread. Few background trips do, for they take the interpreter from everyone.
_PEOPLE = ("_kirocrew_turn_facts_admission", 12)
_BACKGROUND = ("_kirocrew_background_turn_facts_admission", 4)

_pool: ThreadPoolExecutor | None = None  # process-cache-ok: worker threads, no per-test data
_pool_lock = threading.Lock()


@dataclasses.dataclass(eq=False)
class _Written:
    """A mapping a turn wrote."""

    #: The number of the process, or the session's token: a secret, so it is not printed.
    key: int | str = dataclasses.field(repr=False)
    #: The sessions it has to name. Whether it does is read from it before it is relied on.
    names: frozenset[str]
    #: Whether the write ended. Until then an older one can still land in its place.
    done: bool = False


class _About(NamedTuple):
    """The chat and the session a trip's questions are about."""

    state: Any
    slot: Any
    session_key: str
    #: The live session, None before the chat's first.
    provider: Any
    #: What the chat is bound to (``turn_admission._chat_binding``), and the turn's config.
    binding: tuple[Any, ...]
    cfg: Any
    #: The mappings that named the session last, as :func:`_take` finds them.
    written: tuple[_Written, ...] = ()


class _Answer(NamedTuple):
    fn: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    value: Any
    #: What the read noted in ``unread_hook_file_matchers`` beside its value.
    unread: tuple[Any, ...] = ()


@dataclasses.dataclass(eq=False)
class TurnFacts:
    """The answers of one trip, for the turn whose task asked for them."""

    task: asyncio.Task[Any] | None
    about: _About
    answers: tuple[_Answer, ...]
    #: The chat's metadata line as it was read, None when it is not known.
    line: Mapping[str, Any] | None
    under: tuple[Any, ...]
    #: Whether the turn waited for nothing since.
    fresh: bool = True

    def grow_old(self) -> None:
        """The turn waits for something, and others run."""
        self.fresh = False

    def hold(self, *, however_old: bool = False) -> bool:
        """Whether the turn may still take an answer from here."""
        return (self.fresh or however_old) and self.under == _state_of(self.about)

    def answer(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> _Answer | None:
        """The answer to this very question, or None when it was not asked."""
        fn, args, kwargs = _plain(fn, args, kwargs)
        for held in self.answers:
            if _same(held.fn, fn) and held.args == args and held.kwargs == kwargs:
                return held
        return None


#: This turn's facts, in the context of the task that runs it.
_FACTS: contextvars.ContextVar[TurnFacts | None] = contextvars.ContextVar(
    "turn_facts", default=None
)
#: The answers a trip collects; set only in the context of the worker thread that reads.
_READING: contextvars.ContextVar[list[_Answer] | None] = contextvars.ContextVar(
    "turn_facts_reading", default=None
)
#: What the readers said that several of that trip's questions share (:func:`once`).
_SAID: contextvars.ContextVar[dict[tuple[Any, ...], _Answer | None] | None] = (
    contextvars.ContextVar("turn_facts_said", default=None)
)


def _own() -> TurnFacts | None:
    """The running task's facts: a task its turn started has none."""
    facts = _FACTS.get()
    return facts if facts is not None and facts.task is asyncio.current_task() else None


def _state_of(about: _About) -> tuple[Any, ...]:
    """What the answers depend on besides their arguments, and another task may change."""
    return (
        getattr(about.slot, "memory_mode", None),
        getattr(about.provider, "session_id", None),
        getattr(about.provider, "kas_auto_approved_capabilities", None),
        getattr(about.provider, "kas_registered_agents", None),
        chat_sandbox_floor.floor_for(about.session_key),
    )


def _plain(
    fn: Any, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> tuple[Any, tuple[Any, ...], dict[str, Any]]:
    """The function and the whole argument list behind ``functools.partial``."""
    while isinstance(fn, functools.partial):
        fn, args, kwargs = fn.func, (*fn.args, *args), {**fn.keywords, **kwargs}
    return fn, args, kwargs


def _same(held: Callable[..., Any], asked: Callable[..., Any]) -> bool:
    """Whether both are one function; for a closure, made over equal values."""
    if held == asked:
        return True
    if not (isinstance(held, types.FunctionType) and isinstance(asked, types.FunctionType)):
        return False
    if held.__code__ is not asked.__code__ or not held.__closure__ or not asked.__closure__:
        return False
    try:
        return all(
            a.cell_contents == b.cell_contents for a, b in zip(held.__closure__, asked.__closure__)
        )
    except ValueError:  # a variable that holds nothing yet
        return False


# ── the questions ──────────────────────────────────────────────────────────────


async def ask(fn: Callable[_P, _R], /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
    """``await asyncio.to_thread(fn, *args, **kwargs)``, or the answer the turn has already."""
    reading = _READING.get()
    if reading is not None:  # on the worker thread: :func:`_drive` runs the asking step there
        try:
            return _keep(reading, fn, *args, **kwargs)
        finally:
            await _Pause()
    facts = _own()
    held = facts.answer(fn, *args, **kwargs) if facts is not None and facts.hold() else None
    if held is None:
        return await asyncio.to_thread(fn, *args, **kwargs)
    return _said(held)


async def as_admitted(read: Callable[[str], _R], session_key: str) -> _R:
    """:func:`ask`, where what the turn was admitted on will do, however long it waited since.

    For the store the turn's text is written from, asked for once the text has its place in
    the line. The turn is that store's to its end: a switch of agents is refused while it
    runs, and a chat made more private since is in another state.
    """
    facts = _own()
    if facts is not None and facts.hold(however_old=True):
        held = facts.answer(read, session_key)
        if held is not None:
            return _said(held)
    return await asyncio.to_thread(read, session_key)


def _said(held: _Answer) -> Any:
    """The answer's value. What its read noted beside it is noted for this taker too."""
    noted = unread_hook_file_matchers.get()
    if noted is not None:
        noted.extend(held.unread)
    return held.value


def _keep(answers: list[_Answer], fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Ask here and keep the answer. One that raises is not kept: its step meets it itself."""
    fn, args, kwargs = _plain(fn, args, kwargs)
    unread: list[tuple[str, str, str]] = []
    token = unread_hook_file_matchers.set(unread)
    try:
        value = fn(*args, **kwargs)
    finally:
        unread_hook_file_matchers.reset(token)
    answers.append(_Answer(fn, args, kwargs, value, tuple(unread)))
    return value


def once(reader: Callable[..., Any], *args: Any) -> Any:
    """What *reader* says in this trip: its first question reads, the others take that.

    *reader* asks it at its top. None outside of a trip, and for the one call that reads,
    so *reader* goes on and reads: the next trip reads anew, and a read that raised is made
    again by the next question, which meets the error itself.
    """
    said = _SAID.get()
    if said is None:
        return None
    key = (reader, *args)
    if key not in said:
        said[key] = None
        kept: list[_Answer] = []
        _keep(kept, reader, *args)
        said[key] = kept[0]
    held = said[key]
    return None if held is None else _said(held)


def decided_once(decide: Callable[..., Any], folder: Any, seen: list[Any] | None) -> Any:
    """:func:`once` for ``project_hooks_consent._decide``: with the decision, *seen* gets the
    scan it was made on."""
    held = once(_with_its_scan, decide, folder)
    if held is None:
        return None
    if seen is not None:
        seen[:] = held[1]
    return held[0]


def _with_its_scan(decide: Callable[..., Any], folder: Any) -> tuple[Any, list[Any]]:
    scan: list[Any] = []
    return decide(folder, scan), scan


class _Pause:
    """Hands the worker thread back to :func:`_drive`; an event loop never awaits one."""

    def __await__(self) -> Generator[None, None, None]:
        yield


def _drive(step: Coroutine[Any, Any, Any], questions: int) -> Any:
    """Run *step* on this thread until it asked *questions* times or ended; what it returned.

    For a step that waits for nothing but :func:`ask`. It asks with its own arguments, so
    no copy of them is kept here.
    """
    try:
        for _ in range(questions):
            step.send(None)
    except StopIteration as ended:
        return ended.value
    finally:
        step.close()
    return None


@contextmanager
def _left_to_its_step() -> Iterator[None]:
    """A read that fails here is made again by its step, which has the words for it."""
    try:
        yield
    except Exception:  # noqa: BLE001 -- the step raises it where it is handled
        logger.debug("an early read of a turn failed; its step reads for itself", exc_info=True)


# ── steps that need no worker thread ───────────────────────────────────────────


async def here(fn: Callable[_P, _R], /, *args: _P.args, **kwargs: _P.kwargs) -> _R:
    """``await asyncio.to_thread(fn, ...)`` for a step that reads no file, taken on the loop."""
    return fn(*args, **kwargs)


def names_no_file(prompt: str) -> bool:
    """Whether ``acp.prompt_blocks.build_prompt_blocks`` has no file to read for *prompt*.

    It reads a picture, by a path with a raster suffix or by a wrapped destination, whose
    suffix may be percent-encoded, and a sheet in the folder of the stored uploads. For a
    prompt that holds none of these it builds what it builds for ``allow_image=False``.
    """
    return (
        len(prompt) <= _MAX_SCANNED_CHARS
        and "](<" not in prompt
        and "uploads" not in prompt
        and not _ANY_IMAGE_SUFFIX_RE.search(prompt)
    )


# ── the trip ───────────────────────────────────────────────────────────────────


async def prepare(state: Any, slot: Any, session_key: str, binding: tuple, cfg: Any) -> None:
    """Read what the turn of *binding* needs, in one trip, and keep it for this turn.

    *binding* is ``turn_admission._chat_binding``'s, captured under the dispatch lock.
    """
    from kiro_crew.agent_budget import AGENT_BUDGET

    _FACTS.set(None)
    # After a quiet minute the claim waits for a reading of the host: here, before the trip.
    await AGENT_BUDGET.fresh_reading()
    provider = state.sessions.get_provider(session_key)
    await _take(_About(state, slot, session_key, provider, binding, cfg), _read_turn)


async def look_again(provider: Any, agent_id: str) -> None:
    """Read what the turn still asks of *provider*'s session, when it waited for that one or
    got another than its facts are about.

    Nothing to do for a caller with no facts of its own: a sub-agent, a task step, a cron run.
    """
    facts = _own()
    if facts is None or (facts.about.provider is provider and facts.hold()):
        return
    await _take(facts.about._replace(provider=provider), _read_session, agent_id)


async def _take(about: _About, read: Callable[..., Any], *args: Any) -> None:
    """Hand *read* to one worker thread; what it kept is this turn's facts.

    A person's trip never stands behind a background turn's, and while a person's turn
    starts, no trip of a background turn does.
    """
    under = _state_of(about)
    about = about._replace(written=_written_for(about.session_key))
    answers: list[_Answer] = []
    if _pool is None:
        await asyncio.to_thread(_threads)  # starting a thread can take seconds on a busy host
    background = cpu_lane.PRIORITY.get() is StartPriority.BACKGROUND
    line = await run_admitted_on(
        _threads,
        *(_BACKGROUND if background else _PEOPLE),
        contextvars.copy_context(),
        functools.partial(_read, read, answers, about, *args),
    )
    facts = TurnFacts(asyncio.current_task(), about, tuple(answers), line, under)
    _FACTS.set(facts)
    # The loop runs this once the turn's task first waits, and before whatever wakes it.
    asyncio.get_running_loop().call_soon(facts.grow_old)


def _threads() -> ThreadPoolExecutor:
    """The trips' own threads, ``mc-turn-facts``, one for each place.

    A project's disk can hang, so a trip holds no thread of the loop's default pool, and on
    the discovery pool it would stand behind scans of whole catalogs, seconds each.
    """
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_PEOPLE[1] + _BACKGROUND[1], thread_name_prefix="mc-turn-facts"
                )
    return _pool


def _read(read: Callable[..., Any], answers: list[_Answer], about: _About, *args: Any) -> Any:
    """Run *read* as one look at the disk: a source its questions share is read once.

    The agents folder is walked once for all of them too, and anew only where the check of a
    session's sub-agents pins the files it is about to read. Blocking.
    """
    from kiro_crew.agent_discovery import agents_dir_revision_scope

    _READING.set(answers)
    _SAID.set({})
    with agents_dir_revision_scope():
        return read(answers, about, *args)


def _runner() -> Any:
    """``chat_runner``, in whose namespace the chat turn's owners read their names."""
    from kiro_crew.dashboard import chat_runner

    return chat_runner


def _read_turn(answers: list[_Answer], about: _About) -> Mapping[str, Any] | None:
    """Every question of a turn's start, in the order the steps ask them. Blocking."""
    from kiro_crew.agent_discovery import project_agent_names
    from kiro_crew.execution_context import read_live_session_execution

    runner = _runner()
    agent, project = about.binding[0], about.binding[1]
    _look_at_mappings(answers, about)
    if project:
        with _left_to_its_step():
            project_agent_names(project, operation="chat_turn", source="unknown")
    bindings: Any = None
    with _left_to_its_step():
        bindings = _keep(
            answers,
            functools.partial(runner.resolve_session_agent_bindings, agent_kind=about.binding[6]),
            runner.resolve_agent_bindings,
            about.cfg,
            about.session_key,
            agent or None,
            project or None,
        )
    if bindings is None:
        return None  # the step that meets the error ends the turn
    live = read_live_session_execution(about.session_key) is not None
    line = _read_record(answers, about, tighten=not live)
    if line is None or live or bindings.selection_kind == "member":
        # A chat with no record, one whose record is in memory alone, and a Bot's, whose turn
        # waits for its notices: the rest is read after the write (:func:`record`).
        return None
    _read_the_rest(answers, about, bindings)
    return line


def _write_and_read(
    answers: list[_Answer], about: _About, write: Callable[[], Any], bindings: Any
) -> None:
    """The turn's own write of the chat's record, and what the turn asks after it. Blocking.

    *bindings* is what the turn found the chat to run, None when its trip could not tell.
    """
    write()
    _look_at_mappings(answers, about)
    _read_record(answers, about, tighten=True)
    if bindings is not None:
        _read_the_rest(answers, about, bindings)


def _read_the_rest(answers: list[_Answer], about: _About, bindings: Any) -> None:
    """What a turn asks once its chat's record stands: the default model, who is signed in and
    the hooks of the open session. Blocking."""
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService, _read_identity_fingerprint

    runner = _runner()
    with _left_to_its_step():
        _drive(
            runner._chat_default_model(
                about.state,
                about.slot,
                about.session_key,
                kiro_agent=bindings.kiro_agent,
                crew_alias=bindings.resolved_alias,
                agent_model=runner.normalize_agent_model(bindings.model),
            ),
            1,
        )
    service = getattr(about.state, "kiro_prerequisite_service", None)
    if isinstance(service, KiroPrerequisiteService) and not getattr(service, "_assume_ready", True):
        with _left_to_its_step():
            # Only its question: what the service notes of the answer is the loop's to write.
            _drive(_read_identity_fingerprint(service, 0.0, fresh=True), 1)
    if about.provider is not None:
        _read_hooks(answers, about, bindings.kiro_agent or about.slot.agent or "")


def _read_session(answers: list[_Answer], about: _About, agent_id: str) -> None:
    """What a turn still asks once it has its session. Blocking."""
    _look_at_mappings(answers, about)
    _read_record(answers, about, tighten=False)
    _read_hooks(answers, about, agent_id)


def _look_at_mappings(answers: list[_Answer], about: _About) -> None:
    for written in about.written:
        with _left_to_its_step():
            _keep(answers, _stands, written)


def _read_record(
    answers: list[_Answer], about: _About, *, tighten: bool
) -> Mapping[str, Any] | None:
    """What the chat's record says, for the turn and for the claim of its session.

    The metadata line, or None when it cannot be read or carries no execution. Blocking.
    """
    from kiro_crew.execution_context import (
        METADATA_LINE_READABLE,
        _session_record_state,
        read_session_execution,
        read_session_execution_from,
    )

    key = about.session_key
    if key.startswith("subagent:"):
        return None  # the run's own state carries it, not a transcript's line
    with _left_to_its_step():
        _keep(answers, saved_floor, key)
    if tighten:
        # It may tighten a live carrier, which is for after the write of this turn's own
        # binding, and before the claim reads it. With none it publishes nothing.
        with _left_to_its_step():
            _keep(
                answers,
                _runner()._read_and_tighten_turn_execution,
                about.state.conversation_log,
                key,
                _runner().slot_history_key(about.slot),
            )
    execution = None
    with _left_to_its_step():
        line, readable = _session_record_state(key)
        if readable == METADATA_LINE_READABLE:
            execution = read_session_execution_from(key, line)
            answers.append(_Answer(read_session_execution, (key,), {}, execution))
    return None if execution is None else line


def saved_floor(session_key: str) -> str:
    """The sandbox floor the chat's record keeps (``chat_sandbox_floor``). Blocking."""
    with chat_sandbox_floor._WRITE_LOCK:
        return chat_sandbox_floor.read_floor(session_key)


def _read_hooks(answers: list[_Answer], about: _About, agent_id: str) -> None:
    """Which hooks the session runs, as the turn's steps ask it. Blocking."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.agent_sdk.capabilities import capabilities_of
    from kiro_crew.agent_sdk.spec_hooks import hook_projection_stale

    runner, provider = _runner(), about.provider
    with _left_to_its_step():
        if _drive(hook_projection_stale(provider, agent_id), 3):
            return  # the turn resets this session and claims another
        agent = runner.session_agent(provider, agent_id)
        if not capabilities_of(provider).crew_fires_spec_hooks or not agent:
            return
        on_kas = capabilities_of(provider).backend == ACP_BACKEND_KAS  # harness-ok: step's flags
        held = getattr(about.slot, "_active_turn_session_key", "")
        app = getattr(provider, "owning_app", None)
        checkout = runner.kas_hook_checkout(provider)
        fired = _keep(
            answers,
            runner.crew_fired_spec_hooks,
            agent,
            runner.spec_project_dir(provider),
            translates_tools_settings=on_kas,
            discards_mcp_oauth=on_kas and runner.discards_mcp_oauth(provider),
            withholds_oauth_secret=on_kas,
            sends_oauth_secret=on_kas and runner.sends_mcp_client_secret(provider),
            oauth_features=runner.oauth_version_features(provider) if on_kas else frozenset(),
            governance_session_key=runner.provider_session_key(provider),
            governance_app=app if isinstance(app, str) else None,
            names_per_tool_exclusions=runner.names_per_tool_exclusions_of(provider),
            kas_checkout=checkout,
            kas_folder=runner.kas_session_folder(provider),
            **({"session_key": held} if isinstance(held, str) and held else {}),
        )
        _keep(answers, runner.merge_user_hook_files, provider, fired[0], checkout)
        by_cron = runner.provider_session_key(provider).startswith(runner.CRON_SESSION_KEY_PREFIX)
        if on_kas and checkout and not by_cron:
            _keep(
                answers,
                runner.kas_project_hooks_state,
                agent,
                checkout,
                hook_files=capabilities_of(provider).crew_merges_user_hook_files,
            )


# ── the chat's record ──────────────────────────────────────────────────────────


async def record(write: Callable[..., Any], session_key: str, *args: Any, **kwargs: Any) -> None:
    """``await asyncio.to_thread(write, session_key, ...)``, or nothing when the record the
    turn read says already what *write* would put there.

    *write* is ``record_agent_selection`` or ``bind_session_execution``. Each makes the same
    comparison itself and then writes nothing; this one needs no second read for it. Where
    the write is made, the trip that makes it reads what the turn asks next.
    """
    facts = _own()
    if facts is None:
        await asyncio.to_thread(write, session_key, *args, **kwargs)
    elif not (facts.hold() and _says_it(facts, write, session_key, *args, **kwargs)):
        write = functools.partial(write, session_key, *args, **kwargs)
        resolver = _runner().resolve_session_agent_bindings
        bindings = next((held.value for held in facts.answers if held.fn is resolver), None)
        await _take(facts.about, _write_and_read, write, bindings)


def _says_it(
    facts: TurnFacts, write: Callable[..., Any], session_key: str, *args: Any, **kwargs: Any
) -> bool:
    from kiro_crew.execution_context import bind_session_execution, read_session_execution
    from kiro_crew.session_agent_selection import record_agent_selection

    held = facts.answer(read_session_execution, session_key)
    if held is None or held.value is None or facts.line is None:
        return False
    if write is record_agent_selection:
        return _selection_stands(held.value, *args, **kwargs)
    return write is bind_session_execution and _binding_stands(
        facts.line, held.value, *args, **kwargs
    )


def _selection_stands(current: Any, _agent: str, bindings: Any, *, memory_mode: str) -> bool:
    """Whether ``record_agent_selection`` finds *current* to be what it would publish."""
    from kiro_crew.execution_context import ExecutionContext
    from kiro_crew.session_agent_selection import _revision

    execution = getattr(bindings, "execution_context", None)
    return (
        isinstance(execution, ExecutionContext)
        and _revision(current) == (getattr(bindings, "selection_revision", "") or "")
        and current == execution.with_mode(memory_mode)
    )


def _binding_stands(
    line: Mapping[str, Any],
    current: Any,
    execution: Any,
    *,
    expected: Any,
    unless_bound: bool,
    replace_existing: bool,
) -> bool:
    """Whether ``bind_session_execution`` finds every field it would write in *line*."""
    from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, _carrier_still

    if current != expected or not (unless_bound and replace_existing):
        return False
    execution = execution.with_mode(current.memory_mode)
    if execution.memory_mode != "persistent" or not _carrier_still(line, current):
        return False
    fields = {
        EXECUTION_CONTEXT_KEY: execution.to_record(),
        "memory_mode": execution.memory_mode,
    }
    if execution.store.legacy_name or line.get("memory_store"):
        fields["memory_store"] = execution.store.legacy_name
    return all(
        name in line and json.dumps(line[name]) == json.dumps(value)
        for name, value in fields.items()
    )


# ── the files that name a session to its tools ─────────────────────────────────

#: The mapping a turn wrote last for a process and for a session token. Only the event loop
#: adds to it and takes from it; a worker thread fills in the record it was given.
_WRITTEN: dict[int | str, _Written] = {}


def _written_for(session_key: str) -> tuple[_Written, ...]:
    """The mappings that named the session last: one of a process, one of a token."""
    newest: dict[type, _Written] = {}
    for written in reversed(_WRITTEN.values()):
        if session_key in written.names:
            newest.setdefault(type(written.key), written)
    return tuple(newest.values())


def identity_write(
    key: int | str, names: Iterable[str], write: functools.partial[None]
) -> functools.partial[None] | None:
    """The write that makes the mapping of *key* name *names*, or None when it does already.

    It does when the trip of this turn found standing what a turn wrote last, and nothing
    was handed out for *key* since. What is handed out here is known to stand only once it
    ended and a later trip read from the files what was meant, so a write that failed, or
    that an older one overtook, is made again at the next turn.
    """
    last = _WRITTEN.pop(key, None)
    facts = _own()
    if facts is None:
        return write  # no trip of its own: a channel's turn, a cron run, a sub-agent
    now = frozenset(names)
    if last is not None and last.names == now and facts.hold():
        held = facts.answer(_stands, last)
        if held is not None and held.value:
            _WRITTEN[key] = last
            return None
    fresh = _WRITTEN[key] = _Written(key, now)
    while len(_WRITTEN) > _MAX_WRITTEN:
        del _WRITTEN[next(iter(_WRITTEN))]
    return functools.partial(_write_and_note, fresh, write)


def _write_and_note(written: _Written, write: functools.partial[None]) -> None:
    """Make the write, and note that it ended. Blocking."""
    write()
    written.done = True


def _stands(written: _Written) -> bool:
    """Whether a tool that asks now is told what the turn wrote, by a file from today.

    Read as a tool reads it: signed with the key of now, for the process that has the number
    now. Not judged by how the files look: whoever loads the key sets its mode again, which
    moves its change time and nothing else. Blocking.
    """
    from kiro_crew import session_pid_sig, session_token_sig
    from kiro_crew.config.paths import config_dir

    if not written.done:
        return False
    if isinstance(written.key, str):
        path = session_token_sig._sig_path(written.key, config_dir())
        names = {session_token_sig.verify_session_token(written.key)}
    else:
        path = session_pid_sig._txt_path(written.key, config_dir())
        mapping = session_pid_sig.verify_session_pid_mapping(written.key)
        names = set(mapping.tenants or (mapping.session_key,))  # of a list cut short, not all
    return names == written.names and abs(time.time() - path.stat().st_mtime) < _REFRESH_SECS
