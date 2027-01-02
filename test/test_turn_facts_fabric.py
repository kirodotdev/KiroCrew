"""The facts of a turn: who may take an answer, until when, and for which question."""

from __future__ import annotations

import asyncio
import functools
import json
import threading
from types import SimpleNamespace

import pytest

from kiro_crew import chat_sandbox_floor, cpu_lane, executors, turn_facts_fabric
from kiro_crew.agent_sdk.hook_file_conversion import unread_hook_file_matchers
from kiro_crew.dashboard import chat_runner
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.execution_context import (
    EXECUTION_CONTEXT_KEY,
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    read_live_session_execution,
    read_session_execution,
    read_session_execution_off_loop,
)
from kiro_crew.history import ConversationLog
from kiro_crew.memory_stores import UnknownMemoryStore
from kiro_crew.session_agent_selection import _revision, record_agent_selection
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kiro_crew.turn_facts_fabric import (
    _About,
    _drive,
    _keep,
    _take,
    as_admitted,
    ask,
    look_again,
    prepare,
    record,
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

KEY = "dashboard:chat-1"


def _about(**changes) -> _About:
    provider = SimpleNamespace(
        session_id="s-1", kas_auto_approved_capabilities=["fs_read"], kas_registered_agents=[]
    )
    slot = SimpleNamespace(memory_mode="persistent", agent="", key="chat-1")
    return _About(None, slot, KEY, provider, ("",) * 7, None)._replace(**changes)


class _Source:
    """A file two people look at: each read is counted, and says on which thread it ran."""

    def __init__(self) -> None:
        self.says, self.reads = "one", 0
        self.threads: list[str] = []

    def read(self, *args, **kwargs):
        self.reads += 1
        self.threads.append(threading.current_thread().name)
        return self.says, args, kwargs


async def _taken(source: _Source, about: _About, *args, **kwargs) -> None:
    await _take(about, lambda answers, _about: _keep(answers, source.read, *args, **kwargs) and {})


# ── one question, one answer ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_question_asked_already_is_not_read_again():
    source = _Source()
    await _taken(source, _about(), "a", b=1)
    source.says = "two"
    assert await ask(source.read, "a", b=1) == ("one", ("a",), {"b": 1})
    # The same question, spelled as a partial.
    assert await ask(functools.partial(source.read, "a"), b=1) == ("one", ("a",), {"b": 1})
    assert source.reads == 1


@pytest.mark.parametrize("args,kwargs", [(("b",), {}), (("a",), {"b": 1}), ((), {})])
@pytest.mark.asyncio
async def test_another_question_is_read_by_its_own_trip(args, kwargs):
    source = _Source()
    await _taken(source, _about(), "a")
    source.says = "two"
    assert await ask(source.read, *args, **kwargs) == ("two", args, kwargs)
    assert threading.current_thread().name not in source.threads


@pytest.mark.asyncio
async def test_a_closure_is_one_question_while_it_holds_equal_values():
    reads: list[list[str]] = []

    def question(names: list[str]):
        def covered() -> int:
            reads.append(names)
            return len(names)

        return covered

    await _take(_about(), lambda answers, _about: _keep(answers, question(["a"])) and {})
    assert await ask(question(["a"])) == 1
    assert reads == [["a"]]
    assert await ask(question(["a", "b"])) == 2
    assert reads == [["a"], ["a", "b"]]


@pytest.mark.asyncio
async def test_a_read_that_failed_is_made_again_by_its_step():
    calls: list[str] = []

    def unreadable() -> None:
        calls.append("read")
        raise OSError("no such file")

    def early(answers, _about):
        with turn_facts_fabric._left_to_its_step():
            _keep(answers, unreadable)

    await _take(_about(), early)
    with pytest.raises(OSError, match="no such file"):
        await ask(unreadable)
    assert calls == ["read", "read"]


@pytest.mark.asyncio
async def test_what_a_read_noted_beside_its_answer_reaches_the_step_that_takes_it():
    def hooks() -> int:
        unread_hook_file_matchers.get().append(("notes.json", "notes", "("))
        return 1

    await _take(_about(), lambda answers, _about: _keep(answers, hooks) and {})
    noted: list = []
    previous = unread_hook_file_matchers.get()
    unread_hook_file_matchers.set(noted)
    try:
        assert await ask(hooks) == 1
    finally:
        unread_hook_file_matchers.set(previous)
    assert noted == [("notes.json", "notes", "(")]


# ── whose answers they are, and how long they stand ────────────────────────────


@pytest.mark.asyncio
async def test_only_the_task_of_the_turn_takes_its_answers():
    source = _Source()
    await _taken(source, _about(), KEY)
    source.says = "two"
    # It was started by the turn, so it carries the turn's context.
    assert (await asyncio.create_task(as_admitted(source.read, KEY)))[0] == "two"
    assert (await as_admitted(source.read, KEY))[0] == "one"


#: What else the answers depend on, and another task may change.
STATE = {
    "its mode": lambda about: setattr(about.slot, "memory_mode", "incognito"),
    "its session": lambda about: setattr(about.provider, "session_id", "s-2"),
    "its approvals": lambda about: setattr(about.provider, "kas_auto_approved_capabilities", []),
    "its agents": lambda about: setattr(about.provider, "kas_registered_agents", [{"id": "a"}]),
    "its floor": lambda about: chat_sandbox_floor.note_floor(KEY, "strict"),
}


@pytest.mark.parametrize("during_the_trip", [True, False])
@pytest.mark.parametrize("what", STATE)
@pytest.mark.asyncio
async def test_a_session_in_another_state_is_read_anew(what, during_the_trip):
    source, about = _Source(), _about()

    def read(answers, _about) -> None:
        _keep(answers, source.read, KEY)
        if during_the_trip:
            STATE[what](about)

    await _take(about, read)
    if not during_the_trip:
        STATE[what](about)
    source.says = "two"
    for take in (ask, as_admitted):
        assert (await take(source.read, KEY))[0] == "two"


async def _behind_another_holder() -> None:
    lock = asyncio.Lock()
    await lock.acquire()
    asyncio.get_running_loop().call_soon(lock.release)
    await lock.acquire()


#: Each lets others run, if only for one round of the loop.
WAITS = {
    "a round of the loop": lambda: asyncio.sleep(0),
    "a worker thread": lambda: asyncio.to_thread(int),
    "a task of its own": lambda: asyncio.create_task(asyncio.sleep(0)),
    "another holder": _behind_another_holder,
}


@pytest.mark.parametrize("wait", WAITS)
@pytest.mark.asyncio
async def test_a_turn_that_waited_reads_anew(wait):
    source = _Source()
    await _taken(source, _about())
    await WAITS[wait]()
    source.says = "two"
    assert (await ask(source.read))[0] == "two"


@pytest.mark.asyncio
async def test_what_is_free_to_take_is_no_wait():
    """A turn of an open chat passes each of these between its trip and its text."""
    source, lock, event = _Source(), asyncio.Lock(), asyncio.Event()
    ended = asyncio.get_running_loop().create_future()
    ended.set_result(None)
    event.set()
    await _taken(source, _about())
    source.says = "two"
    async with lock:
        await event.wait()
        await ended
    assert (await ask(source.read))[0] == "one"


@pytest.mark.asyncio
async def test_what_the_turn_was_admitted_on_outlasts_a_wait():
    source = _Source()
    await _taken(source, _about(), KEY)
    await asyncio.sleep(0)
    source.says = "two"
    assert (await as_admitted(source.read, KEY))[0] == "one"
    assert (await as_admitted(source.read, "dashboard:chat-2"))[0] == "two"  # it was not asked


@pytest.mark.asyncio
async def test_a_claim_after_a_wait_reads_the_record_and_the_text_keeps_its_store():
    await asyncio.to_thread(_recorded)
    await _facts_of_the_record()
    other = _execution(template_id="scribe", selection_name="scribe")
    await asyncio.to_thread(bind_session_execution, KEY, other, replace_existing=True)
    assert await read_session_execution_off_loop(KEY) == other
    assert (await read_session_execution_off_loop(KEY, admitted=True)).template_id == "kirocrew"


@pytest.mark.asyncio
async def test_a_turn_whose_trip_failed_has_no_answer_of_the_turn_before_it():
    """One task can run two turns, and a turn goes on without its trip."""

    def no_session(_key: str) -> None:
        raise RuntimeError("the table is gone")

    source = _Source()
    await _taken(source, _about(), KEY)
    source.says = "two"
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=no_session))
    with pytest.raises(RuntimeError, match="the table is gone"):
        await prepare(state, None, KEY, ("",) * 7, None)
    assert (await as_admitted(source.read, KEY))[0] == "two"


@pytest.mark.asyncio
async def test_a_floor_saved_after_the_turn_read_none_stays():
    """An app opens the chat with a sandbox floor while the turn's trip still reads."""

    def read(answers, _about) -> None:
        assert _keep(answers, turn_facts_fabric.saved_floor, KEY) == ""
        chat_sandbox_floor.save_floor(KEY, "strict")
        chat_sandbox_floor.note_floor(KEY, "strict")

    await _take(_about(), read)
    await chat_sandbox_floor.restore_saved_floor(KEY)
    assert chat_sandbox_floor.floor_for(KEY) == "strict"


def test_the_saved_floor_is_read_under_the_lock_of_its_writers(monkeypatch):
    class Lock:
        held = False

        def __enter__(self) -> None:
            self.held = True

        def __exit__(self, *_exc: object) -> None:
            self.held = False

    lock = Lock()
    monkeypatch.setattr(chat_sandbox_floor, "_WRITE_LOCK", lock)
    monkeypatch.setattr(chat_sandbox_floor, "read_floor", lambda _key: str(lock.held))
    assert turn_facts_fabric.saved_floor(KEY) == "True"


# ── whose trip goes first, and on which threads ────────────────────────────────


@pytest.mark.parametrize("priority", list(StartPriority))
@pytest.mark.asyncio
async def test_a_trip_has_a_thread_while_other_work_holds_the_shared_pools(priority):
    """A scan of a large catalog holds the discovery pool's threads for seconds to minutes."""
    ended, source = threading.Event(), _Source()
    pool = executors.discovery_executor()
    scans = [pool.submit(ended.wait, default_timeout()) for _ in range(pool._max_workers)]
    cpu_lane.set_priority(priority)
    try:
        await asyncio.wait_for(_taken(source, _about()), default_timeout() / 2)
    finally:
        ended.set()
        await asyncio.gather(*map(asyncio.wrap_future, scans))
    (thread,) = source.threads
    assert thread.startswith("mc-turn-facts")


@pytest.mark.asyncio
async def test_the_trips_threads_are_made_once_and_not_by_the_loop(monkeypatch):
    makers: list[int] = []

    class Pool(EnqueueOnlyThreadPoolExecutor):
        def __init__(self, *args, **kwargs) -> None:
            makers.append(threading.get_ident())
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(turn_facts_fabric, "EnqueueOnlyThreadPoolExecutor", Pool)
    monkeypatch.setattr(turn_facts_fabric, "_pool", None)
    for _ in range(2):
        await _taken(_Source(), _about())
    turn_facts_fabric._threads().shutdown()
    assert len(makers) == 1
    assert makers != [threading.get_ident()]


class _Trips:
    """Trips of several turns: each notes its start, then holds its thread until it may go."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self._go: dict[str, threading.Event] = {}
        self._tasks: list[asyncio.Task] = []

    def send(self, name: str, priority: StartPriority) -> None:
        go = self._go[name] = threading.Event()

        def read(_answers, _about) -> None:
            self.started.append(name)
            assert go.wait(default_timeout())

        async def turn() -> None:
            cpu_lane.set_priority(priority)
            await _take(_about(), read)

        self._tasks.append(asyncio.create_task(turn()))

    async def wait_for(self, *started: str) -> None:
        await async_wait_until(
            lambda: len(self.started) >= len(started), describe=lambda: self.started
        )
        assert self.started == list(started)

    async def in_line(self, places: tuple[str, int], count: int) -> None:
        line = getattr(asyncio.get_running_loop(), places[0])
        await async_wait_until(lambda: line.waiting == count, describe=lambda: line.waiting)

    def go(self, name: str) -> None:
        self._go[name].set()

    async def end(self) -> None:
        for go in self._go.values():
            go.set()
        await asyncio.gather(*self._tasks)


@pytest.mark.asyncio
async def test_background_trips_take_no_place_of_a_persons():
    trips, places = _Trips(), turn_facts_fabric._BACKGROUND
    workers = [f"worker-{n}" for n in range(places[1])]
    people = [f"person-{n}" for n in range(turn_facts_fabric._PEOPLE[1])]
    begun: list[str] = []
    try:
        for name in workers:
            trips.send(name, StartPriority.BACKGROUND)
            begun.append(name)
            await trips.wait_for(*begun)
        trips.send("one worker more", StartPriority.BACKGROUND)
        await trips.in_line(places, 1)
        for name in people:
            trips.send(name, StartPriority.FOREGROUND)
            begun.append(name)
            await trips.wait_for(*begun)
        trips.send("one person more", StartPriority.FOREGROUND)
        await trips.in_line(turn_facts_fabric._PEOPLE, 1)
        trips.go(people[0])
        await trips.wait_for(*begun, "one person more")
        trips.go(workers[0])
        await trips.wait_for(*begun, "one person more", "one worker more")
    finally:
        await trips.end()


@pytest.mark.asyncio
async def test_no_background_trip_starts_while_a_persons_turn_starts(monkeypatch):
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", default_timeout())
    trips, turn = _Trips(), cpu_lane._Turn()
    cpu_lane.person_turn_begin(turn)
    try:
        trips.send("a worker's", StartPriority.BACKGROUND)
        trips.send("a person's", StartPriority.FOREGROUND)
        await trips.wait_for("a person's")
        cpu_lane.person_turn_end(turn)
        await trips.wait_for("a person's", "a worker's")
    finally:
        cpu_lane.person_turn_end(turn)
        await trips.end()


@pytest.mark.asyncio
async def test_a_step_runs_on_the_trips_thread_up_to_its_question():
    source, after = _Source(), []

    async def step():
        answer = await ask(source.read, "a")
        after.append(answer)
        return (await ask(source.read, "b"))[1]

    def read(answers, _about):
        assert _drive(step(), 1) is None  # its question is asked; what follows is the loop's
        assert after == []
        assert _drive(step(), 3) == ("b",)  # every question, and what it returned
        assert len(after) == 1

    await _take(_about(), read)
    assert source.reads == 3
    assert (await ask(source.read, "b"))[1] == ("b",)
    assert source.reads == 3


# ── another session in the place of the one the facts are about ────────────────


@pytest.fixture
def hook_reads(monkeypatch) -> list[str]:
    reads: list[str] = []
    monkeypatch.setattr(
        turn_facts_fabric,
        "_read_hooks",
        lambda answers, about, agent: reads.append(f"{about.provider.session_id}/{agent}"),
    )
    return reads


@pytest.mark.parametrize("waited", [False, True])
@pytest.mark.asyncio
async def test_a_claimed_session_the_facts_are_about_is_read_again_after_a_wait_only(
    hook_reads, waited
):
    about = _about()
    await _taken(_Source(), about)
    if waited:
        await asyncio.sleep(0)
    await look_again(about.provider, "scribe")
    assert hook_reads == (["s-1/scribe"] if waited else [])


@pytest.mark.parametrize("same_object", [True, False])
@pytest.mark.asyncio
async def test_hooks_are_read_for_the_session_that_was_claimed(hook_reads, same_object):
    about = _about()
    await _taken(_Source(), about)
    claimed = about.provider if same_object else _about().provider
    claimed.session_id = "s-2"
    await look_again(claimed, "scribe")
    assert hook_reads == ["s-2/scribe"]
    assert turn_facts_fabric._FACTS.get().about.provider is claimed


@pytest.mark.asyncio
async def test_a_caller_without_facts_reads_as_it_always_did(hook_reads):
    await look_again(_about().provider, "scribe")  # a sub-agent, a task step, a cron run
    await _taken(_Source(), _about())
    await asyncio.create_task(look_again(_about().provider, "scribe"))  # not the turn's task
    assert hook_reads == []


# ── the chat's record ──────────────────────────────────────────────────────────


def _execution(**changes) -> ExecutionContext:
    values = {
        "member_id": None,
        "store": MemoryStoreRef("default"),
        "selection_kind": "template",
        "template_id": "kirocrew",
        "memory_mode": "persistent",
        "app": "",
        "selection_name": "kirocrew",
        **changes,
    }
    return ExecutionContext(**values)


def _recorded(**line) -> None:
    """The chat's record as its first turn left it, then *line* as another writer's."""
    bind_session_execution(KEY, _execution())
    log = ConversationLog()
    if line:
        drop = {name for name, value in line.items() if value is None}
        keep = {name: value for name, value in line.items() if value is not None}
        assert log.update_metadata_if(KEY, keep, lambda _meta: True)
        if drop:
            path = log._path(KEY)
            first, _, rest = path.read_text(encoding="utf-8").partition("\n")
            meta = {name: value for name, value in json.loads(first).items() if name not in drop}
            path.write_text(f"{json.dumps(meta)}\n{rest}", encoding="utf-8")


async def _facts_of_the_record() -> ExecutionContext | None:
    state = SimpleNamespace(conversation_log=ConversationLog())
    read = functools.partial(turn_facts_fabric._read_record, tighten=True)
    await _take(_about(state=state), read)
    return await ask(read_session_execution, KEY)


def _outcome(write, *args, **kwargs) -> tuple:
    """What *write* does to the record, with its error when it refuses."""
    log = ConversationLog()
    before = log.get_metadata_status(KEY), read_live_session_execution(KEY)
    try:
        write(KEY, *args, **kwargs)
        refused = None
    except Exception as exc:  # noqa: BLE001 -- the refusal is what the step meets
        refused = type(exc).__name__
    after = log.get_metadata_status(KEY), read_live_session_execution(KEY)
    return before != after, refused


#: Each is the chat's metadata line as another writer may have left it.
LINES = {
    "as its last turn left it": {},
    "with a title": {"title": "A plan", "project": "/work"},
    "that names no mode": {"memory_mode": None},
    "with the store of an old chat": {"memory_store": "notes"},
    "with an empty store": {"memory_store": ""},
    "with no execution": {EXECUTION_CONTEXT_KEY: None},
    "of a chat that became private": {"memory_mode": "incognito"},
}
#: Each is what a turn would bind.
BINDS = {
    "the same": {},
    "another agent": {"template_id": "scribe", "selection_name": "scribe"},
    "another store": {"store": MemoryStoreRef("notes")},
    "an app's": {"app": "notes"},
    "a private chat": {"memory_mode": "incognito"},
}


@pytest.mark.parametrize("line", LINES)
@pytest.mark.parametrize("bind", BINDS)
@pytest.mark.asyncio
async def test_a_bind_is_left_out_only_where_it_writes_nothing(line, bind, monkeypatch):
    await asyncio.to_thread(_recorded, **LINES[line])
    previous = await _facts_of_the_record()
    wrote: list[tuple] = []

    def write(key, *args, **kwargs):
        wrote.append(_outcome(bind_session_execution, *args, **kwargs))

    monkeypatch.setattr(
        "kiro_crew.execution_context.bind_session_execution", write
    )  # the name ``record`` compares with
    arguments = (_execution(**BINDS[bind]),)
    flags = {
        "expected": previous,
        "unless_bound": True,
        "replace_existing": previous is not None,
    }
    await record(write, KEY, *arguments, **flags)
    if not wrote:  # nothing was handed over: main's own write changes nothing either
        assert _outcome(bind_session_execution, *arguments, **flags) == (False, None)
    says_it = ("as its last turn left it", "with a title", "with an empty store")
    assert bool(wrote) is not (bind == "the same" and line in says_it)


@pytest.mark.parametrize("line", LINES)
@pytest.mark.parametrize("bind", BINDS)
@pytest.mark.parametrize("revision", ["the record's", "an older one"])
@pytest.mark.asyncio
async def test_a_selection_is_left_out_only_where_it_writes_nothing(
    line, bind, revision, monkeypatch
):
    await asyncio.to_thread(_recorded, **LINES[line])
    previous = await _facts_of_the_record()
    wrote: list[tuple] = []

    def write(key, *args, **kwargs):
        wrote.append(_outcome(record_agent_selection, *args, **kwargs))

    monkeypatch.setattr("kiro_crew.session_agent_selection.record_agent_selection", write)
    bindings = SimpleNamespace(
        selection_kind="template",
        resolved_alias="",
        requested_resolved=True,
        kiro_agent="kirocrew",
        memory_store_name="",
        selection_revision=_revision(previous) if revision == "the record's" else "older",
        execution_context=_execution(**BINDS[bind]),
    )
    await record(write, KEY, "kirocrew", bindings, memory_mode="persistent")
    if not wrote:
        outcome = _outcome(record_agent_selection, "kirocrew", bindings, memory_mode="persistent")
        assert outcome == (False, None)
    same = previous == bindings.execution_context and previous is not None
    assert bool(wrote) is not (same and revision == "the record's")


@pytest.mark.asyncio
async def test_a_private_chat_is_bound_at_every_turn(monkeypatch):
    """Its bind also withdraws what this process vouched for, which no line shows."""
    await asyncio.to_thread(_recorded)
    private = _execution(memory_mode="incognito")
    await asyncio.to_thread(bind_session_execution, KEY, private, replace_existing=True)
    previous = await _facts_of_the_record()
    assert previous == private
    wrote: list[tuple] = []

    def write(*args, **kwargs):
        wrote.append(args)

    monkeypatch.setattr("kiro_crew.execution_context.bind_session_execution", write)
    flags = {"expected": previous, "unless_bound": True, "replace_existing": True}
    await record(write, KEY, private, **flags)
    assert wrote == [(KEY, private)]


@pytest.mark.parametrize("waited", [False, True])
@pytest.mark.asyncio
async def test_a_bind_over_a_record_the_turn_did_not_see_is_refused_as_always(waited):
    """The turn saw none, or another writer changed it while the turn waited for its notices."""
    await asyncio.to_thread(_recorded)
    seen = await _facts_of_the_record()
    if waited:
        other = _execution(template_id="scribe", selection_name="scribe")
        await asyncio.to_thread(bind_session_execution, KEY, other, replace_existing=True)
    else:
        seen = None
    flags = {"expected": seen, "unless_bound": True, "replace_existing": True}
    with pytest.raises(UnknownMemoryStore, match="session changed during admission"):
        await record(bind_session_execution, KEY, _execution(), **flags)


@pytest.fixture
def bindings(monkeypatch) -> SimpleNamespace:
    """What a turn finds its chat to run: the packaged agent. Counts how often it is asked."""
    found = SimpleNamespace(
        kiro_agent="kirocrew", resolved_alias="", model="", selection_kind="template", asked=0
    )

    def resolve_session_agent_bindings(*_args, **_kwargs) -> SimpleNamespace:
        found.asked += 1
        return found

    monkeypatch.setattr(
        chat_runner, "resolve_session_agent_bindings", resolve_session_agent_bindings
    )
    return found


@pytest.mark.parametrize("whose", ["a new chat's", "a private chat's", "a Bot's"])
@pytest.mark.asyncio
async def test_a_turn_that_has_to_write_first_asks_the_rest_after_its_write_alone(
    bindings, hook_reads, whose
):
    """A new chat has no record, a private one's is in memory alone, and a Bot's turn waits
    for its notices before its write."""
    mine, previous = _execution(), None
    if whose != "a new chat's":
        await asyncio.to_thread(_recorded)
        previous = mine
    if whose == "a private chat's":
        mine = previous = _execution(memory_mode="incognito")
        await asyncio.to_thread(bind_session_execution, KEY, mine, replace_existing=True)
    elif whose == "a Bot's":
        bindings.selection_kind = "member"
    state = SimpleNamespace(conversation_log=ConversationLog())
    await _take(_about(state=state), turn_facts_fabric._read_turn)
    assert hook_reads == []
    flags = {"expected": previous, "unless_bound": True, "replace_existing": previous is not None}
    await record(bind_session_execution, KEY, mine, **flags)
    assert hook_reads == ["s-1/kirocrew"]
    assert bindings.asked == 1  # it goes on with the agent it found


@pytest.mark.asyncio
async def test_what_is_asked_of_the_record_after_the_turns_write_is_what_it_wrote(bindings):
    await asyncio.to_thread(_recorded)
    state = SimpleNamespace(conversation_log=ConversationLog())
    await _take(_about(state=state), turn_facts_fabric._read_turn)
    previous = await ask(read_session_execution, KEY)
    other = _execution(template_id="scribe", selection_name="scribe")
    flags = {"expected": previous, "unless_bound": True, "replace_existing": True}
    await record(bind_session_execution, KEY, other, **flags)
    tightened = (chat_runner._read_and_tighten_turn_execution, state.conversation_log, KEY, KEY)
    facts = turn_facts_fabric._FACTS.get()
    for question in ((read_session_execution, KEY), tightened):
        assert facts.hold() and facts.answer(*question) is not None  # by the trip of the write
        assert (await ask(*question)).template_id == "scribe"


@pytest.mark.asyncio
async def test_a_turn_that_writes_its_record_each_time_asks_the_rest_after_it(bindings):
    """A private chat's: its record is in memory alone, and a stricter line another writer left
    counts for the claim, once the turn bound its chat. So it is in the steps themselves."""
    await asyncio.to_thread(_recorded)
    private = _execution(memory_mode="incognito")
    await asyncio.to_thread(bind_session_execution, KEY, private, replace_existing=True)
    log = ConversationLog()
    stricter = {"memory_mode": "temporary"}
    assert await asyncio.to_thread(log.update_metadata_if, KEY, stricter, lambda _line: True)
    await _take(_about(state=SimpleNamespace(conversation_log=log)), turn_facts_fabric._read_turn)
    asked = [answer.fn.__name__ for answer in turn_facts_fabric._FACTS.get().answers]
    assert asked == ["resolve_session_agent_bindings", "saved_floor", "read_session_execution"]
    assert read_live_session_execution(KEY) == private
    flags = {"expected": private, "unless_bound": True, "replace_existing": True}
    await record(bind_session_execution, KEY, private, **flags)
    assert read_live_session_execution(KEY).memory_mode == "temporary"
    assert (await ask(read_session_execution, KEY)).memory_mode == "temporary"


@pytest.mark.asyncio
async def test_a_write_that_fails_ends_the_turn_with_its_error(bindings):
    def full(_key: str) -> None:
        raise OSError("no space left")

    await asyncio.to_thread(_recorded)
    await _facts_of_the_record()
    with pytest.raises(OSError, match="no space left"):
        await record(full, KEY)
