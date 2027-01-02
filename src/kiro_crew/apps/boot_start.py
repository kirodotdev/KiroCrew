"""When each enabled app starts after a gateway start, and how a caller waits for it.

Before the whole application answers, the gateway settles what each enabled app may do and writes
that down (``backend_runtime.startup.vet_enabled_apps``). What is left of an app's start
is slow and decides nothing for anyone else: spawning its backend and watching it survive
its bind, then registering its crons and loading its ``backend.hooks``. An app gets that
when somebody needs it, and otherwise in the background.

**One state per app** (:class:`_State`): owed, starting, over. A start runs under the app's
lifecycle lock, which every enable, disable, update, uninstall and trust change takes too,
so no app starts twice. An enable that loads the app, and a teardown, end what this start
owes it (:func:`note_handled`). A person who turns an app off while it starts is not made
to wait for it to come up first (:func:`given_up`).

**Who starts it.** :func:`bring_up` is what a caller that needs an app awaits: a request
to its routes, its backend, its frames or its tools, a call with its token, an event for
it. The app starts at once, whatever waits in the background, and the caller waits for it
alone, for :data:`START_WAIT_SECS`; a request then gets a 503 with ``Retry-After``
(:func:`start_or_refuse`). A caller that may be refused is refused first: a request that
gets a 403 starts nothing. A cron job of an app puts it at the head of the background
line and waits as long as it takes (:func:`bring_up_for_job`). The apps a session needs
for its tools start beside those somebody asked for (:func:`start_serving`). The apps
nobody asked for start :data:`AT_ONCE` at a time (:func:`start_the_rest`), and each of
those starts first gives way to a person's turn or request.

A start ends with the spawn settled, and a backend may need longer than that to answer, so
what waits for the app says which of the two it needs (``backend=``):

- its hooks (``backend=False``: a hook route, an event) waits for the start;
- its backend (``backend=True``: the proxy, a web origin, a memory provider call, a run of
  its cron job) waits for the backend's first health verdict too, for
  :data:`_VERDICT_WAIT_SECS` from the end of the start at most. Until the start is over the
  app's port may still belong to someone else, so no signed request leaves for it. A
  backend on a fixed port is reached there whatever its health path answers, so for one
  any answer will do.

A session start waits for the apps' own HTTP MCP servers, all of them together
(``apps.starting_servers``): :data:`START_WAIT_SECS` at most until the apps may start, and
the same once more from then on.

**The app's own code under its start.** ``on_startup`` runs while the start holds the app's
lifecycle lock, and may ask for something the gateway decides under that lock
(``ctx.lifecycle.admit``). So the start lends it a lock of its own (:func:`own_lock`), and
ends only once nothing of the app's code holds that one.

A failure here is logged and costs the app it concerns. A stop comes in two steps.
:func:`request_stop`, the moment shutdown begins, lets nothing more start, answers
everyone who waits here and ends the starts in progress; :func:`stop` waits for them to be
over, before the backend sweep reads which backends there are to stop. An in-place restart
replaces the process without a shutdown and makes both in :func:`stop_before_exec`. From
either on, :func:`stopping` is what every other path that starts an app's code or backend
asks.

A process that starts no apps (the CLI, ``--slack-only``) never arms it, and every
function here then answers at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Mapping
from contextvars import ContextVar
from enum import Enum
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import shutdown_event
from kiro_crew.apps import starting_servers
from kiro_crew.apps.manager import app_lifecycle_lock

if TYPE_CHECKING:
    from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

#: How long a request or an event waits for the app it asked for. A backend that is up
#: takes a second or two; one that installs its dependencies first can take minutes, and
#: its callers are told to come back instead of holding a browser connection.
START_WAIT_SECS = 15.0
#: The ``Retry-After`` of the 503 a request gets once that wait is over.
RETRY_AFTER_SECS = 5
#: How many of the apps nobody asked for start at a time.
AT_ONCE = 2
#: How many apps start at a time because somebody waits for them.
ASKED_AT_ONCE = 8
#: How many of the apps with an MCP server a session start waits for start at a time. Beside
#: the ones above: with many such apps, the one a person opens would wait behind them all.
SERVING_AT_ONCE = 8
#: A start that takes longer stops holding up the next one in the background, as long as
#: fewer than :data:`_MAX_SLOW` of those still run: an app may install its dependencies first.
SLOW_START_SECS = 10.0
_MAX_SLOW = 6
#: How many apps start at a time at most.
MOST_AT_ONCE = ASKED_AT_ONCE + SERVING_AT_ONCE + AT_ONCE + _MAX_SLOW
#: How long one background start gives way at most, so a turn that runs for hours leaves
#: no app unstarted, and how often it looks again.
GIVE_WAY_SECS = 10.0
_GIVE_WAY_POLL_SECS = 0.25
#: How often a wait for a backend's first health verdict looks again. It is polled: the
#: verdict is reached on the backend's own supervisor thread.
_POLL_SECS = 0.05
#: How long after its app's start a backend with no health verdict still counts as
#: starting: as long as the startup poll takes (``backend_runtime.supervision``). A later
#: request then reads it as any other backend that does not answer.
_VERDICT_WAIT_SECS = 30.0
#: How long a stop leaves the app hook in progress to finish before it cancels it. It is
#: taken from the gateway's 10 s graceful shutdown, and only by a stop that lands while
#: an app's hooks are being loaded.
_STOP_WAIT_SECS = 3.0
#: How long a stop waits for a spawn that has a child no record names yet. Such a spawn
#: sees the stop signal within one survival poll (0.2 s) and gives its child 2 s to end.
LAUNCH_SETTLE_SECS = 4.0

#: One of the two halves of an app's start: its backend, or its crons and hooks.
Step = Callable[[str], Awaitable[None]]

#: The app whose start runs the code that reads this, or once ran the code that spawned it.
_started_by: ContextVar[str] = ContextVar("kirocrew_app_start", default="")


class _State(Enum):
    """How far an app's start has come. Only ever forward, but for a start that was given up
    before the app's hooks were loaded: that app is owed one again."""

    #: Enabled, and nothing of it has run in this process.
    OWED = 1
    #: Its start runs, under its lifecycle lock.
    STARTING = 2
    #: Its start is over, however it ended, or an enable or a teardown took its place.
    OVER = 3


class AppStart:
    """One gateway start's enabled apps, and how far each has come.

    *names* is the order the apps nobody asks for start in, *serving* the ones with an
    HTTP MCP server on their own backend, *light* the ones that start no process and
    no hook, whose start gives way to nobody, and *fixed* the ones whose backend has a port
    of its own.
    """

    def __init__(
        self,
        names: Iterable[str],
        serving: Iterable[str] = (),
        light: Iterable[str] = (),
        fixed: Iterable[str] = (),
    ) -> None:
        self.names = tuple(dict.fromkeys(names))
        self.serving = tuple(sorted(set(serving).intersection(self.names)))
        self._light = frozenset(light)
        self._fixed = frozenset(fixed)
        self._state = dict.fromkeys(self.names, _State.OWED)
        #: Set when an app's start is over, and for every app once a stop is asked for: it
        #: wakes who waits, and the state says which of the two it was.
        self._over = {name: asyncio.Event() for name in self.names}
        #: The apps whose spawn is settled.
        self._spawned: set[str] = set()
        #: Apps whose hooks were given their start, or loaded by an enable since. An app
        #: outside it ran no code here.
        self._begun: set[str] = set()
        self._loading: set[str] = set()
        #: How many changes under way turn each app off (:meth:`give_up`).
        self._given_up: Counter[str] = Counter()
        #: The apps whose spawn under way was told to end.
        self._cut: set[str] = set()
        #: What an app's own code locks while its start holds the lifecycle lock.
        self._lent: dict[str, asyncio.Lock] = {}
        #: When an app whose start is over stops counting as starting for want of a health
        #: verdict, dropped once the verdict was seen.
        self._verdict_due: dict[str, float] = {}
        #: When session starts stop waiting for the servers. :meth:`begin` sets it anew: until
        #: then no app starts, and what is before it can take long on a slow disk.
        self._servers_deadline = time.monotonic() + START_WAIT_SECS
        self._spawn: Step | None = None
        self._load: Step | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: dict[str, asyncio.Task[None]] = {}
        #: The apps that start because somebody waits for them, each with when it was asked
        #: for. In that order: before :meth:`begin` they only wait here.
        self._asked: dict[str, float] = {}
        #: The apps a cron job waits for: next in the background.
        self._next: dict[str, None] = {}
        self._slots = asyncio.Semaphore(ASKED_AT_ONCE)
        #: What works off the apps nobody waits at a page for.
        self._lines: set[asyncio.Task[Any]] = set()
        self._stopped = threading.Event()

    def stopping(self, name: str = "") -> bool:
        """Whether nothing more of any app, or of the app *name*, may start. Answered from
        memory, on any thread.

        The process-wide signal counts too: shutdown gives it first, and the web server
        asks this start to stop some seconds later.
        """
        if self._stopped.is_set() or shutdown_event.is_set():
            return True
        return self._given_up[name] > 0 or name in self._cut

    # ── what a waiter asks, answered from memory, from any thread ──

    def is_starting(self, name: str, *, backend: bool) -> bool:
        state = self._state.get(name)
        if state is None:
            return False
        return state is not _State.OVER or (backend and self._awaits_verdict(name))

    def _awaits_verdict(self, name: str) -> bool:
        due = self._verdict_due.get(name)
        if due is None:
            return False
        if time.monotonic() < due and not _has_verdict(name, answers=name in self._fixed):
            return True
        self._verdict_due.pop(name, None)
        return False

    def note_began(self, name: str) -> None:
        self._begun.add(name)

    def never_began(self, name: str) -> bool:
        return name in self._state and name not in self._begun

    def servers_pending(self) -> bool:
        """Whether an app's MCP server is still to be written or given up on.

        False once the bound has passed, however far the apps have come.
        """
        if self._stopped.is_set() or time.monotonic() >= self._servers_deadline:
            return False
        return any(
            not (name in self._spawned and _has_verdict(name, registered=True))
            for name in self.serving
        )

    async def wait(self, name: str, timeout: float, *, backend: bool) -> bool:
        over = self._over.get(name)
        if over is None:
            return True
        deadline = time.monotonic() + timeout
        if not over.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(over.wait(), None if timeout == math.inf else timeout)
        while self.is_starting(name, backend=backend):
            if self._stopped.is_set() or time.monotonic() >= deadline:
                return False
            await asyncio.sleep(_POLL_SECS)
        return True

    def block(self, name: str, timeout: float) -> bool:
        if self._loop is not None:
            with contextlib.suppress(RuntimeError):  # the loop is closed
                self._loop.call_soon_threadsafe(self.ask, name)
        deadline = time.monotonic() + timeout
        while self.is_starting(name, backend=True):
            if self._stopped.is_set() or time.monotonic() >= deadline:
                return False
            time.sleep(_POLL_SECS)
        return True

    # ── starting ──

    def begin(self, spawn: Step, load: Step) -> None:
        self._spawn, self._load = spawn, load
        self._loop = asyncio.get_running_loop()
        self._servers_deadline = time.monotonic() + START_WAIT_SECS
        for name in list(self._asked):
            self._start_asked(name)

    def ask(self, name: str) -> None:
        """Start *name* now. Nothing for an app that is starting, over or not owed one."""
        if self._state.get(name) is not _State.OWED or self.stopping(name):
            return
        if name not in self._asked and name not in self._tasks:
            self._asked[name] = time.monotonic()
            if self._spawn is not None:
                self._start_asked(name)

    def ask_next(self, name: str) -> None:
        """Start *name* next in the background."""
        if self._state.get(name) is _State.OWED:
            self._next[name] = None

    def _start_asked(self, name: str) -> None:
        async def _in_a_slot() -> None:
            async with self._slots:
                await self._start(name)

        self._track(name, _in_a_slot())

    def _track(self, name: str, start: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = self._tasks[name] = asyncio.create_task(start, name=f"app-start {name}")

        def _ended(_task: asyncio.Task[None]) -> None:
            self._tasks.pop(name, None)
            self._asked.pop(name, None)
            self._cut.discard(name)
            # Its spawn was told to end for a change that was then refused.
            self.ask(name)

        task.add_done_callback(_ended)
        return task

    async def _start(self, name: str) -> None:
        async with app_lifecycle_lock(name):
            if self.stopping(name) or self._state[name] is not _State.OWED:
                return
            self._state[name] = _State.STARTING
            self._lent[name] = asyncio.Lock()
            _started_by.set(name)
            try:
                await self._bring_up(name)
            finally:
                # Whoever of the app's code comes later takes the lifecycle lock itself.
                await self._lent.pop(name).acquire()
                if not self.stopping(name):
                    self.end(name)
                else:
                    # Cut off, by a stop or by a change that may still leave it on. It goes
                    # on counting as *starting*, so nothing still in flight is sent to a
                    # port its backend never took.
                    self._state[name] = _State.OWED

    async def _bring_up(self, name: str) -> None:
        assert self._spawn is not None and self._load is not None
        try:
            await self._spawn(name)
        except Exception:  # noqa: BLE001 - its hooks still get their start
            logger.exception("App start: the backend of %s was not started", name)
        self._spawned.add(name)
        if self.stopping(name):
            return
        self._begun.add(name)
        self._loading.add(name)
        try:
            await self._load(name)
        except Exception:  # noqa: BLE001 - an app's start costs that app alone
            logger.exception("App start: loading %s failed", name)
        finally:
            self._loading.discard(name)

    def end(self, name: str) -> None:
        """This start owes *name* nothing any more, and who waits for its hooks goes on."""
        if self._state.get(name, _State.OVER) is _State.OVER:
            return
        self._state[name] = _State.OVER
        self._spawned.add(name)
        self._verdict_due[name] = time.monotonic() + _VERDICT_WAIT_SECS
        self._over[name].set()

    def give_up(self, name: str) -> bool:
        """Start nothing more of *name* until :meth:`take_back`; False when it is too late to."""
        if self._state.get(name, _State.OVER) is _State.OVER or name in self._begun:
            return False
        self._given_up[name] += 1
        if self._state[name] is _State.STARTING:
            self._cut.add(name)
        return True

    def take_back(self, name: str) -> None:
        """The change :meth:`give_up` was for is over. An app it left on gets its start."""
        self._given_up[name] -= 1
        self.ask(name)

    def spawning(self, name: str) -> bool:
        """Whether *name*'s spawn is under way, so its lifecycle lock is held until it ends."""
        return self._state.get(name) is _State.STARTING and name not in self._begun

    def start_serving(self) -> None:
        """Start the apps with an MCP server, :data:`SERVING_AT_ONCE` at a time."""
        line = iter(self.serving)

        async def _work_off() -> None:
            for name in line:
                if self._is_next(name):
                    self._asked[name] = time.monotonic()
                    await asyncio.wait({self._track(name, self._start(name))})

        for _ in range(min(SERVING_AT_ONCE, len(self.serving))):
            self._add_line(asyncio.create_task(_work_off(), name="app-start serving"))

    def _add_line(self, line: asyncio.Task[Any]) -> None:
        self._lines.add(line)
        line.add_done_callback(self._lines.discard)

    def _is_next(self, name: str) -> bool:
        """Whether *name* may start now and nothing has begun to start it."""
        return (
            self._state[name] is _State.OWED
            and name not in self._tasks
            and name not in self._asked
            and not self.stopping(name)
        )

    async def start_the_rest(self, busy: Callable[[], bool]) -> None:
        began, line = time.monotonic(), asyncio.current_task()
        if line is not None:
            self._add_line(line)
        owed = [name for name in self.names if self._state[name] is _State.OWED]
        slow: set[asyncio.Task[None]] = set()
        await asyncio.gather(*(self._work_off(busy, slow) for _ in range(AT_ONCE)))
        if owed and not self.stopping():
            logger.info(
                "Started the %d app(s) nobody had asked for in %.1f s",
                len(owed),
                time.monotonic() - began,
            )

    def _next_owed(self) -> str | None:
        return next((name for name in (*self._next, *self.names) if self._is_next(name)), None)

    async def _work_off(self, busy: Callable[[], bool], slow: set[asyncio.Task[None]]) -> None:
        """Start the owed apps, one after the other, until none is left."""
        while (name := self._next_owed()) is not None:
            if name not in self._light:
                await self._give_way(busy)
                # Somebody may have asked for it meanwhile, or a job for another one.
                if (name := self._next_owed()) is None:
                    return
            if len(slow) >= _MAX_SLOW:
                await asyncio.wait(slow, return_when=asyncio.FIRST_COMPLETED)
                continue
            start = self._track(name, self._start(name))
            await asyncio.wait({start}, timeout=SLOW_START_SECS)
            if not start.done():
                logger.info("App %s is slow to start; the next one starts beside it", name)
                slow.add(start)
                start.add_done_callback(slow.discard)

    async def _give_way(self, busy: Callable[[], bool]) -> None:
        """Wait while a person is being served, at most :data:`GIVE_WAY_SECS`."""
        deadline = time.monotonic() + GIVE_WAY_SECS
        while (self._somebody_waits() or busy()) and time.monotonic() < deadline:
            await asyncio.sleep(_GIVE_WAY_POLL_SECS)

    def _somebody_waits(self) -> bool:
        """Whether an app starts that somebody asked for. One that hangs counts for as long
        as a background start does, so it holds up the others once and not each of them."""
        since = time.monotonic() - SLOW_START_SECS
        return any(asked > since for asked in self._asked.values())

    # ── stopping ──

    def request_stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        starting_servers.release()
        for over in self._over.values():
            over.set()
        for line in self._lines:
            line.cancel()
        # A spawn in flight cannot be interrupted, only told (``stopping``): it ends its own
        # child. Nothing here waits for it; the backend sweep does.
        for name, start in self._tasks.items():
            if name in self._loading:
                asyncio.get_running_loop().call_later(_STOP_WAIT_SECS, start.cancel)
            else:
                start.cancel()

    async def stop(self) -> None:
        self.request_stop()
        if self._tasks:
            await asyncio.wait(set(self._tasks.values()), timeout=_STOP_WAIT_SECS + 1.0)


def _has_verdict(name: str, *, registered: bool = False, answers: bool = False) -> bool:
    """Whether *name*'s backend has had its first health verdict. True with no backend.

    None is tracked when its spawn failed or was refused. *registered* asks for the
    verdict that has reached the MCP config too, whichever way it went, and *answers* is
    content with a backend that has answered its health path at all.
    """
    # Deferred: a process that starts no apps never loads the backend runtime.
    from kiro_crew.apps.backend_runtime.tracking import _lock, _processes

    with _lock:
        record = _processes.get(name)
        if record is None or record.mcp_healthy is not None:
            return True
        return (record.healthy and not registered) or (answers and record.answered)


#: The start this process runs, kept after it ended so :func:`never_began` still answers.
_current: AppStart | None = None


def serving_mcp(apps: Iterable[Mapping[str, Any]]) -> list[str]:
    """The names of *apps* (``list_apps`` rows) with an HTTP MCP server on their backend.

    These are the entries ``bridges._register_mcp_servers`` leaves out until the backend
    has a live port.
    """
    # circular import: bridges imports the backend, which this module's callers start.
    from kiro_crew.apps.bridges import is_app_backend_mcp_url

    found = []
    for row in apps:
        manifest = row.get("manifest") or {}
        servers = manifest.get("mcpServers") or {}
        if (manifest.get("backend") or {}).get("entryPoint") and any(
            isinstance(server, dict) and is_app_backend_mcp_url(server.get("url"))
            for server in servers.values()
        ):
            found.append(row.get("name", ""))
    return found


def _runs_code(row: Mapping[str, Any]) -> bool:
    """Whether starting *row*'s app starts a process or a hook."""
    backend = (row.get("manifest") or {}).get("backend") or {}
    return bool(backend.get("entryPoint") or backend.get("hooks"))


def _place_in_line(row: Mapping[str, Any]) -> int:
    """How soon *row*'s app starts when nobody asks for it, soonest first.

    0: a fixed port, so something outside the gateway may dial it with no request here.
    1: hooks or crons, so it may work with nobody at the page. 2: another backend.
    3: the rest.
    """
    manifest = row.get("manifest") or {}
    backend = manifest.get("backend") or {}
    if backend.get("entryPoint") and str(backend.get("port") or "auto") != "auto":
        return 0
    if backend.get("hooks") or manifest.get("crons"):
        return 1
    return 2 if backend.get("entryPoint") else 3


def arm(apps: Iterable[Mapping[str, Any]]) -> None:
    """Owe each of *apps*, the enabled apps' ``list_apps`` rows, its start.

    Called before the whole application answers, so no request can take an app for one that has
    started, or start a session without its tools. Whoever arms owes :func:`begin` or
    :func:`stop`.
    """
    global _current
    rows = [row for row in apps if row.get("name")]
    rows.sort(key=lambda row: (_place_in_line(row), row["name"]))
    light = [row["name"] for row in rows if not _runs_code(row)]
    fixed = [row["name"] for row in rows if _place_in_line(row) == 0]
    _current = AppStart((row["name"] for row in rows), serving_mcp(rows), light, fixed)
    if _current.serving:
        starting_servers.hold_while(_current.servers_pending)


def begin(spawn: Step, load: Step) -> None:
    """From now on an app that is asked for starts.

    ``spawn(name)`` settles its backend and ``load(name)`` its crons and hooks, both run
    under its lifecycle lock.
    """
    if _current is None:
        raise RuntimeError("no app start is armed")
    _current.begin(spawn, load)


def start_serving() -> None:
    """Start the apps whose MCP server a session start waits for (:func:`serving_mcp`)."""
    if _current is not None:
        _current.start_serving()


async def start_the_rest(busy: Callable[[], bool]) -> None:
    """Start every app nobody asks for, and return once each has started.

    :data:`AT_ONCE` at a time, each after giving way while *busy* answers True or an app
    somebody waits for starts, :data:`GIVE_WAY_SECS` at most.
    """
    if _current is not None:
        await _current.start_the_rest(busy)


def is_starting(name: str, *, backend: bool) -> bool:
    """Whether *name*, with its backend or without, is still to come up."""
    return _current is not None and _current.is_starting(name, backend=backend)


def note_began(name: str) -> None:
    """*name*'s hooks are about to run outside its start, so it has something to shut down."""
    if _current is not None:
        _current.note_began(name)


def never_began(name: str) -> bool:
    """Whether this process was to start *name* and has run none of its hooks."""
    return _current is not None and _current.never_began(name)


def note_handled(name: str) -> None:
    """An enable loads *name*, or a teardown takes it down: its start is not owed any more.

    The caller holds *name*'s lifecycle lock.
    """
    if _current is not None:
        _current.end(name)


@contextlib.asynccontextmanager
async def given_up(*names: str) -> AsyncIterator[None]:
    """Somebody turns *names* off, or takes their trust away, in the body: this start starts
    nothing more of them meanwhile. Entered before the change waits for a lifecycle lock.

    No hook of such an app is loaded and no backend of it launched, and its lock is free at
    once, or when a spawn that has begun has ended: only the install of the app's own
    dependencies makes that long. Nothing happens for an app whose hooks are loaded or
    loading, or that this process is not starting.

    Who waits for such an app goes on waiting: the teardown answers them
    (:func:`note_handled`). An app the body left on, because the change was refused, gets its
    start again.
    """
    start = _current
    if start is None:
        yield
        return
    mine = [name for name in names if start.give_up(name)]
    try:
        yield
    finally:
        for name in mine:
            start.take_back(name)


def spawning(name: str) -> bool:
    """Whether *name*'s start holds its lifecycle lock for a backend that is not up yet."""
    return _current is not None and _current.spawning(name)


def own_lock(name: str) -> LoopBoundLock | asyncio.Lock:
    """What *name*'s own code locks to decide something under the app's lifecycle lock.

    That lock itself, but inside the app's own start, which holds it: the calls an
    ``on_startup`` makes would wait there for the start that waits for them. The start does
    not let go of the lifecycle lock before nothing holds this one any more.
    """
    if _current is not None and _started_by.get() == name:
        lent = _current._lent.get(name)
        if lent is not None:
            return lent
    return app_lifecycle_lock(name)


def stopping(name: str = "") -> bool:
    """Whether the gateway is ending, by a shutdown or an in-place restart, or was made to
    give the start of *name* up (:func:`given_up`).

    No path may start an app's code or backend once the gateway is ending, an app that never
    came up included.
    """
    return shutdown_event.is_set() if _current is None else _current.stopping(name)


def ask(name: str) -> None:
    """Somebody uses *name*: start it now if it is still owed its start. Never waits."""
    if _current is not None:
        _current.ask(name)


async def bring_up(name: str, timeout: float | None = None, *, backend: bool) -> bool:
    """Start *name* if it has not, and wait up to *timeout* (:data:`START_WAIT_SECS`) for it.

    ``math.inf`` waits as long as its start takes. True at once for an app that has started.
    False when the wait ran out or the gateway is stopping: the app must not be reached then.
    Read what can refuse the caller before this, so that a refusal starts nothing, and what
    the wait can change once more after.
    """
    if _current is None:
        return True
    _current.ask(name)
    bound = START_WAIT_SECS if timeout is None else timeout
    return await _current.wait(name, bound, backend=backend)


def bring_up_for_job(name: str) -> Awaitable[bool] | None:
    """:func:`bring_up` with its backend for a run of a cron job *name* owns; None when there
    is nothing to wait for.

    Nobody waits at a page for a job, so its app starts next in the background, and the
    wait has no bound. It answers False once the gateway is stopping, and otherwise that the
    run may be judged again: the app's start matches its stored jobs to its current
    manifest, and who turned the app off meanwhile has removed them by then.
    """
    start = _current
    if start is None or not start.is_starting(name, backend=True):
        return None
    start.ask_next(name)
    return _until_settled_for_job(start, name)


async def _until_settled_for_job(start: AppStart, name: str) -> bool:
    if not await start.wait(name, math.inf, backend=True):
        return False
    # A teardown answers who waits as it begins, and holds this lock until the app's jobs
    # are gone and it is off on disk.
    async with app_lifecycle_lock(name):
        return not start.stopping()


def block_until_started(name: str, timeout: float) -> bool:
    """:func:`bring_up` with its backend, for a worker thread only."""
    return _current is None or _current.block(name, timeout)


async def wait_until_all_started() -> bool:
    """Wait for every app and its backend, however long the slowest app takes.

    It asks for none of them. False when the gateway is stopping before they are all up.
    """
    if _current is None:
        return True
    for name in _current.names:
        if not await _current.wait(name, math.inf, backend=True):
            return False
    return True


async def start_or_refuse(name: str, *, backend: bool) -> web.Response | None:
    """:func:`bring_up` for a request: None once *name* is up, else a retryable 503."""
    if await bring_up(name, backend=backend):
        return None
    return web.json_response(
        {
            "error": f"app {name!r} is still starting; retry shortly",
            "code": "app_starting",
            "retryable": True,
            "app": name,
        },
        status=503,
        headers={"Retry-After": str(RETRY_AFTER_SECS)},
    )


def request_stop() -> None:
    """Shutdown begins: start nothing more, and hold nobody for an app any longer."""
    if _current is not None:
        _current.request_stop()


async def stop() -> None:
    """Return once every start in progress is over and its lock is free."""
    if _current is not None:
        await _current.stop()


async def stop_before_exec() -> None:
    """Stop the start for an exec or a hard exit, which run no cleanup hook.

    Returns once no spawn has a child without a pidfile row: the next image finds an
    earlier backend by its row alone. A session start or an MCP probe that waits in
    ``starting_servers`` stays held instead of going on: the process it would launch now
    has nobody left to stop it.
    """
    if _current is None:
        return
    # Deferred: a process that starts no apps never loads the backend runtime.
    from kiro_crew.apps.backend_runtime.tracking import wait_for_launches

    _current.request_stop()
    starting_servers.hold_while(lambda: True)
    await _current.stop()
    launching = await asyncio.to_thread(wait_for_launches, LAUNCH_SETTLE_SECS)
    if launching:
        logger.warning("app backends still being launched: %s", ", ".join(launching))
