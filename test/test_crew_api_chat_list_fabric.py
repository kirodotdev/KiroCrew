"""With the Runtime Fabric on, the Crew API's chat list asks for the usable agents' ids once,
and a burst of turns over many chats loses no event.

``ids_alone`` answers with the ids of ``crew_api_models.usable_models``. Each test that
compares the two makes main's answer anew and asks for the kept one, over a real
``config.json`` and a real agents folder. The bursts run over a writer that is held, so
every line waits, and are read back from a real instance log.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_chat_list_edits_fabric import kit  # noqa: F401 -- a fixture
from test_crew_api_chat_list_events import (  # noqa: F401 -- log is a fixture
    _chat,
    _settle,
    _started,
    _State,
    log,
)
from test_crew_api_chats import _row

from kiro_crew import agent_discovery, fabric_slots_push, redaction_seams
from kiro_crew.agent_spec_format import APP_AGENT_LAUNCH_PREFIX, NATIVE_SKILL_ALIAS_PREFIX
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_list_fabric as fabric
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard import crew_api_models as models
from kiro_crew.dashboard.crew_api_chats import _Context
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import current_context, set_context
from kiro_crew.platform.defaults import DefaultAgentCatalogProvider, DefaultCredentialPolicy
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWNER = "U_OWNER"
SECRET = github_classic(seed=21)
FILE_SECRET = github_classic(seed=22)


class _Home:
    """The config file and the agents folder the two answers are made from."""

    def __init__(self) -> None:
        self.config = paths.config_dir() / "config.json"
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.agents = agent_discovery._kiro_agents_dir()
        self.agents.mkdir(parents=True, exist_ok=True)
        self._times = 1_800_000_000

    def _touch(self, path: Path) -> None:
        # A time of its own for each write: two in one tick look the same to a stat.
        self._times += 1
        os.utime(path, (self._times, self._times))

    def bots(self, *names: str, where: str = "config.json") -> None:
        path = self.config.with_name(where)
        path.write_text(json.dumps({"agents": {name: {} for name in names}}), encoding="utf-8")
        self._touch(path)

    def text(self, path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        self._touch(path)

    def move(self, file: str, to: str) -> None:
        replace_with_retry(self.agents / file, self.agents / to)

    def agent(self, file: str, **spec: Any) -> Path:
        path = self.agents / file
        self.text(path, json.dumps(spec))
        return path


@pytest.fixture
def home() -> _Home:
    made = _Home()
    made.bots("scout")
    KiroCrewConfig.load()  # a first load's own write-back is done
    return made


@pytest.fixture
def judged(monkeypatch) -> list[str]:
    """Each name that was searched for a secret, by main's list or by the kept ids."""
    seen: list[str] = []
    a_bot, an_agent = models.members_mod.is_dispatchable_member_name, models._masked_row

    def is_dispatchable_member_name(name: str) -> bool:
        seen.append(name)
        return a_bot(name)

    def _masked_row(info: Any, mask: Any) -> Any:
        seen.append(info.name)
        return an_agent(info, mask)

    monkeypatch.setattr(
        models.members_mod, "is_dispatchable_member_name", is_dispatchable_member_name
    )
    monkeypatch.setattr(models, "_masked_row", _masked_row)
    return seen


def _ids(listed: Callable[[], list[dict[str, Any]]] | None = None) -> frozenset[str]:
    return frozenset(row["id"] for row in fabric.ids_alone(listed or models.usable_models)())


def _main() -> frozenset[str]:
    return frozenset(row["id"] for row in models.usable_models())


def _credentials_that_hide(word: str) -> DefaultCredentialPolicy:
    class Hides(DefaultCredentialPolicy):
        def redact(self, text: str) -> str:
            return super().redact(text).replace(word, "[REDACTED]")

    return Hides()


def _install(**parts: Any) -> None:
    """Install the public edition with *parts* of another one in their places."""
    set_context(dataclasses.replace(build_default_context(KiroCrewConfig()), **parts))


#: Each change of the files, in this order, over one home. The last value is an id the two
#: answers hold after it, or one (after ``-``) they do not; None says only that they are equal.
_CHANGES: list[tuple[str, Callable[[_Home], Any], str | None]] = [
    ("nothing there", lambda h: h.bots(), "-scout"),
    ("a bot", lambda h: h.bots("scout"), "scout"),
    (
        "bots with odd names",
        lambda h: h.bots(
            "scout",
            "Dr. Eggbot",
            "\u540d\u5b57",
            "Cafe\u0301",
            " padded ",
            "two\nlines",
            "",
            "x" * 400,
            SECRET,
            f"see {SECRET}",
            "https://example.com/?data=" + "QUJD" * 20,
        ),
        "-" + SECRET,
    ),
    ("an agent", lambda h: h.agent("writer.json", name="writer", description="writes"), "writer"),
    ("an agent named as a bot", lambda h: h.agent("scout.json", name="scout"), "scout"),
    ("another name than its file", lambda h: h.agent("file.json", name="Said Name"), "Said Name"),
    ("no name", lambda h: h.agent("nameless.json", description="d"), "nameless"),
    ("a name that is no text", lambda h: h.agent("number.json", name=7), "number"),
    ("an empty name", lambda h: h.agent("empty.json", name=""), ""),
    ("a name with a secret", lambda h: h.agent("safe.json", name=SECRET), "-" + SECRET),
    (
        "a file name with a secret",
        lambda h: h.agent(f"{SECRET}.json", name="behind a secret"),
        "-behind a secret",
    ),
    (
        "a description with a secret",
        lambda h: h.agent("told.json", name="told", description=f"uses {SECRET}"),
        "told",
    ),
    (
        "an app's launch copy",
        lambda h: h.agent(f"{APP_AGENT_LAUNCH_PREFIX}writer.json", name="launched"),
        "-launched",
    ),
    (
        "a skill's view",
        lambda h: h.agent(f"{NATIVE_SKILL_ALIAS_PREFIX}writer.json", name="viewed"),
        "-viewed",
    ),
    ("a copier's sidecar", lambda h: h.agent("._writer.json", name="sidecar"), "-sidecar"),
    ("a twin of a name", lambda h: h.agent("a-writer.json", name="writer"), "writer"),
    ("a broken file", lambda h: h.text(h.agents / "broken.json", "{not json"), "-broken"),
    ("a list", lambda h: h.text(h.agents / "list.json", "[1]"), "-list"),
    ("a folder", lambda h: (h.agents / "folder.json").mkdir(), "-folder"),
    ("bytes", lambda h: (h.agents / "bytes.json").write_bytes(b"\xff\xfe\x00{"), "-bytes"),
    # Windows and a root user can read it all the same.
    ("no right to read", lambda h: os.chmod(h.agent("shut.json", name="shut"), 0), None),
    ("the right is back", lambda h: os.chmod(h.agents / "shut.json", 0o644), None),
    (
        "a markdown agent",
        lambda h: h.text(h.agents / "notes.md", "---\nname: notes\ndescription: d\n---\nHi.\n"),
        "notes",
    ),
    ("its JSON twin", lambda h: h.agent("notes.json", name="notes in JSON"), "notes in JSON"),
    (
        "a new name in a file",
        lambda h: h.agent("writer.json", name="author", description="writes"),
        "author",
    ),
    (
        "a file renamed",
        lambda h: h.move("nameless.json", "renamed.json"),
        "renamed",
    ),
    ("a name of its own", lambda h: h.agent("plain.json", name="own name"), "own name"),
    # The name stays and so does its place among the others: only the file's name says it.
    (
        "its file renamed to a secret",
        lambda h: h.move("plain.json", f"plain-{FILE_SECRET}.json"),
        "-own name",
    ),
    (
        "its file renamed back",
        lambda h: h.move(f"plain-{FILE_SECRET}.json", "plain.json"),
        "own name",
    ),
    ("a file removed", lambda h: os.unlink(h.agents / "told.json"), "-told"),
    ("a description edited", lambda h: h.agent("file.json", name="Said Name", x="y"), "Said Name"),
    ("one bot less", lambda h: h.bots("planner"), "-Dr. Eggbot"),
    ("a bot in the local file", lambda h: h.bots("local", where="config.local.json"), "local"),
    ("a broken config", lambda h: h.text(h.config, '{"agents": {"half": '), "-half"),
    ("a config that is a list", lambda h: h.text(h.config, "[]"), "-planner"),
    ("a whole config again", lambda h: h.bots("planner", "scout"), "planner"),
    ("no config", lambda h: os.unlink(h.config), "-planner"),
    ("the config is back", lambda h: h.bots("planner"), "planner"),
    ("redaction turned off", lambda h: redaction_seams.publish(True), "-" + SECRET),
    ("redaction turned on", lambda h: redaction_seams.publish(False), "-" + SECRET),
    (
        "an edition that hides more",
        lambda h: _install(credentials=_credentials_that_hide("author")),
        "-author",
    ),
    ("the public edition again", lambda h: _install(), "author"),
]


def test_the_kept_ids_are_mains_after_every_change(home) -> None:
    kept: list[tuple[str, frozenset[str]]] = []
    for what, change, names in _CHANGES:
        change(home)
        answer = _ids()  # before main's read, which could have freshened what this one reads
        now = _main()
        assert answer == now, what
        assert _ids() == now, f"{what}, asked again"
        if names is not None:
            assert (names.removeprefix("-") in now) is not names.startswith("-"), what
        kept.append((what, now))
    # The changes are seen: a set kept for good would have been wrong after most of them.
    moved = [what for (_was, before), (what, now) in zip(kept, kept[1:]) if before != now]
    assert len(moved) >= 20, moved


def test_a_name_is_judged_once_until_a_name_changes(home, judged) -> None:
    helpers = [f"helper-{n}" for n in range(20)]
    for name in helpers:
        home.agent(f"{name}.json", name=name, description=f"is {name}")
    first = _ids()
    assert first == {"scout", *helpers} and sorted(judged) == sorted(first)
    for _ in range(50):
        assert _ids() == first
    # A description is not a name: no id moves with it, and nothing is judged.
    home.agent("helper-3.json", name="helper-3", description="helps otherwise")
    assert _ids() == first and len(judged) == len(first)
    home.agent("helper-3.json", name="helper-three", description="helps otherwise")
    assert _ids() == first - {"helper-3"} | {"helper-three"} and len(judged) == 2 * len(first)


def test_names_that_cannot_be_read_raise_and_are_asked_for_again(home, monkeypatch) -> None:
    home.agent("writer.json", name="writer")
    real = models.list_agents
    with monkeypatch.context() as patch:
        patch.setattr(models, "list_agents", lambda: (_ for _ in ()).throw(OSError("disk")))
        for _ in range(2):
            with pytest.raises(OSError, match="disk"):
                _ids()
    assert models.list_agents is real
    assert _ids() == {"scout", "writer"}


@contextlib.contextmanager
def _half_written(home: _Home, path: Path) -> Iterator[None]:
    """*path* as a reader finds it between the two halves of a write in place."""
    whole = path.read_text(encoding="utf-8")
    home.text(path, whole[: len(whole) // 2])
    yield
    home.text(path, whole)


@contextlib.contextmanager
def _there_for_a_moment(home: _Home) -> Iterator[None]:
    home.agent("guest.json", name="guest")
    yield
    os.unlink(home.agents / "guest.json")


class _Catalog(DefaultAgentCatalogProvider):
    """An edition with an agent of its own, whose list fails when told to."""

    broken = False

    def builtin_agents(self) -> list[dict[str, Any]]:
        if self.broken:
            raise RuntimeError("not now")
        return [{"name": "edition-agent", "filename": "", "description": ""}]


@contextlib.contextmanager
def _no_catalog(_home: _Home) -> Iterator[None]:
    catalog = current_context().agent_catalog
    catalog.broken = True
    yield
    catalog.broken = False


@pytest.mark.parametrize("bad", range(4))
@pytest.mark.parametrize(
    ("reads", "moment"),
    [
        ("list_agents", lambda h: _half_written(h, h.agents / "writer.json")),
        ("list_agents", _there_for_a_moment),
        ("list_agents", _no_catalog),
        ("KiroCrewConfig", lambda h: _half_written(h, h.config)),
    ],
    ids=["an agent's file", "a guest", "the edition's agents", "the config"],
)
def test_names_read_at_a_bad_moment_are_not_kept(
    home, monkeypatch, reads: str, moment: Any, bad: int
) -> None:
    """Whichever read meets the moment. The next one is right again, as main's is."""
    home.agent("writer.json", name="writer")
    _install(agent_catalog=_Catalog())
    whole = {"scout", "writer", "edition-agent"}
    assert _main() == whole
    asked = itertools.count()
    real = models.list_agents if reads == "list_agents" else KiroCrewConfig.load

    def read() -> Any:
        with moment(home) if next(asked) == bad else contextlib.nullcontext():
            return real()

    with monkeypatch.context() as patch:
        if reads == "list_agents":
            patch.setattr(models, reads, read)
        else:
            patch.setattr(models, reads, SimpleNamespace(load=read))
        for _ in range(4):
            _ids()
        assert next(asked) > bad, "no read met the moment"
        assert _ids() == whole
    assert _ids() == _main() == whole


def test_an_agent_installed_while_the_names_are_judged_is_in_the_next_answer(
    home, monkeypatch
) -> None:
    home.agent("writer.json", name="writer")
    real = models._masked_row

    def slow(info: Any, mask: Any) -> Any:
        if not (home.agents / "late.json").exists():
            home.agent("late.json", name="late")
        return real(info, mask)

    monkeypatch.setattr(models, "_masked_row", slow)
    assert _ids() == {"scout", "writer"}  # as main answers a read begun before the install
    assert _ids() == {"scout", "writer", "late"}


def test_the_ids_of_another_list_are_not_the_kept_ones(home) -> None:
    assert _ids() == {"scout"}
    assert _ids(lambda: [{"id": "other"}]) == {"other"}
    assert _ids() == {"scout"}


def test_an_answer_the_baseline_gave_in_the_editions_place_is_not_kept(home) -> None:
    class Fails(DefaultCredentialPolicy):
        broken = True

        def redact(self, text: str) -> str:
            if self.broken:
                raise RuntimeError("not now")
            return super().redact(text).replace("writer", "[REDACTED]")

    home.agent("writer.json", name="writer")
    policy = Fails()
    _install(credentials=policy)
    assert _ids() == _main() == {"scout", "writer"}
    policy.broken = False
    assert _ids() == _main() == {"scout"}


# -- the callers -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "ask",
    [
        lambda: list_events._context(OWNER)[1],
        lambda: _Context(None, OWNER).models,
        lambda: _Context("grt_1", OWNER).models,
    ],
    ids=["an event", "the owner's list", "an app's list"],
)
def test_each_reader_of_the_chat_list_uses_the_kept_ids(home, judged, monkeypatch, ask) -> None:
    from kiro_crew.dashboard import local_authorization

    monkeypatch.setattr(
        local_authorization,
        "gateway_local_authorization",
        lambda: SimpleNamespace(chat_list_access=lambda _grant: (True, True)),
    )
    home.agent("writer.json", name="writer")
    for _ in range(5):
        assert ask() == {"scout", "writer"}
    assert judged == ["scout", "writer"]
    home.agent("new.json", name="new")
    assert ask() == {"scout", "writer", "new"}
    assert judged[2:] == ["scout", "new", "writer"]


@pytest.mark.parametrize(
    "ask",
    [lambda: list_events._context(OWNER)[1], lambda: _Context(None, OWNER).models],
    ids=["an event", "the list"],
)
def test_off_each_read_makes_mains_list(home, judged, monkeypatch, ask) -> None:
    # Off by name, so the switch-on lane's plugin does not turn this pin on.
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    home.agent("writer.json", name="writer")
    for _ in range(3):
        assert ask() == {"scout", "writer"}
    assert judged == [
        "scout",
        "writer",
    ]  # main keeps its answer while nothing it was made from changes


# -- a burst over many chats -------------------------------------------------------------


def _fleet(count: int) -> tuple[_State, list[str]]:
    """A state with *count* open chats every reader has been told."""
    keys = [f"chat-{n}" for n in range(count)]
    world, book = _started(*(_row(key, 1) for key in keys))
    state = _State(world)
    list_events._BOOKS[state] = book
    list_events.serve(state)
    return state, keys


def _stall(state: Any) -> asyncio.Event:
    """Hold *state*'s writer as a disk that does not answer does, until the event is set."""
    back = asyncio.Event()
    list_events._chain(state, back.wait, on_loop=True)
    return back


def _start(state: Any, key: str, turn: int = 1) -> None:
    list_events.publish_turn_started(state, state._slots[key], turn)


def _end(state: Any, key: str, turn: int = 1) -> bool:
    """End the turn; whether its line has a place."""
    slot = state._slots[key]
    return turn_events.publish_chat_turn_end(state, slot, turn, "completed") is not None


def _told(log: Any) -> dict[str, list[str]]:  # noqa: F811 -- the fixture's value
    """What the owner's reader is told of each chat, in order. Raises ``Resync`` when a
    line was lost."""
    told: dict[str, list[str]] = {}
    seq = 0
    while lines := log.events_after(OWNER_STREAM, seq, 1000)["events"]:
        for line in lines:
            told.setdefault(line["data"]["chat"], []).append(line["type"])
        seq = lines[-1]["seq"]
    return told


STARTED, ENDED = "chat.turn.started", "chat.turn.completed"


@pytest.fixture
def four_places(monkeypatch) -> None:
    """Four places for each open chat, so a few lines fill them."""
    monkeypatch.setattr(list_events, "QUEUE_MAX", 4)
    monkeypatch.setattr(fabric, "SHARED_BY", 1)


@pytest.mark.asyncio
async def test_a_burst_over_many_chats_loses_no_start_and_no_end(log) -> None:  # noqa: F811
    """Every chat has the places of two turns, as ``SHARED_BY`` says."""
    state, keys = _fleet(100)
    back = _stall(state)
    for turn in (1, 2):
        for key in keys:
            _start(state, key, turn)
        assert all([_end(state, key, turn) for key in keys])
    back.set()
    await _settle(state)
    assert _told(log) == {_chat(key): [STARTED, ENDED] * 2 for key in keys}


@pytest.mark.asyncio
async def test_a_few_chats_have_mains_places_all_the_same(log) -> None:  # noqa: F811
    state, (key, _other) = _fleet(2)
    back = _stall(state)
    turns = range(1, list_events.QUEUE_MAX // 3 + 1)  # three lines a turn
    assert all([_start(state, key, turn) or _end(state, key, turn) for turn in turns])
    back.set()
    await _settle(state)
    assert _told(log) == {_chat(key): [STARTED, ENDED] * len(turns)}


@pytest.mark.asyncio
async def test_a_chat_that_closes_leaves_its_place_to_the_lines_that_wait(
    log, four_places  # noqa: F811
) -> None:
    state, keys = _fleet(6)
    back = _stall(state)
    for key in keys:
        _start(state, key)
        assert _end(state, key), f"{key}'s end has no place"
        state.world.drop(key)
    back.set()
    await _settle(state)
    assert _told(log) == {_chat(key): [STARTED, ENDED] for key in keys}


@pytest.mark.asyncio
async def test_the_lines_that_wait_are_bounded_by_the_chats_that_were_open(
    log, four_places, caplog  # noqa: F811
) -> None:
    state, keys = _fleet(3)
    back = _stall(state)
    taken = [_start(state, keys[0], turn) or _end(state, keys[0], turn) for turn in range(1, 9)]
    # Three lines a turn, four places a chat: one chat may use the places of the others.
    assert taken == [True] * 4 + [False] * 4
    assert list_events.turn_lines(state).queued == 12
    back.set()
    await _settle(state)
    assert caplog.text.count("Crew API chat turn event queue overflow") == 1
    with pytest.raises(Resync):
        _told(log)

    # With the writer back the places are those of the chats open now.
    for key in keys[1:]:
        state.world.drop(key)
    cursor = log.events_after(OWNER_STREAM, None, 0)["latest_seq"]
    back = _stall(state)
    taken = [_start(state, keys[0], turn) or _end(state, keys[0], turn) for turn in range(9, 12)]
    assert taken == [True, False, False]
    back.set()
    await _settle(state)
    with pytest.raises(Resync):
        log.events_after(OWNER_STREAM, cursor, 100)


@pytest.mark.asyncio
async def test_after_a_drop_no_line_is_taken_until_none_waits(
    log, four_places  # noqa: F811
) -> None:
    """One mark is behind the lines that waited at the first drop. A line taken after it, and
    a second drop, would be a loss no reader is told of."""
    state, keys = _fleet(2)
    first = _stall(state)
    _start(state, keys[0])
    assert _end(state, keys[0])
    second = _stall(state)
    taken = [_start(state, keys[1], turn) or _end(state, keys[1], turn) for turn in range(1, 4)]
    assert taken == [True, False, False]
    first.set()
    lines = list_events.turn_lines(state)
    await async_wait_until(lambda: lines.queued < 8, describe=lambda: lines.queued)
    assert lines.queued and not _end(state, keys[0], 2)
    second.set()
    await _settle(state)
    with pytest.raises(Resync):
        _told(log)
    assert _end(state, keys[0], 3)
    await _settle(state)


@pytest.mark.asyncio
async def test_a_burst_of_workers_that_are_named_end_and_close_tells_everything(
    kit, four_places, monkeypatch  # noqa: F811
) -> None:
    """The list grows past the length its edits are told by row from, and gets short again,
    while the writer stands still."""
    monkeypatch.setattr(fabric_slots_push, "_SLICED_PASS_MIN_ROWS", 10)
    workers = [f"worker-{n}" for n in range(20)]
    back = _stall(kit.state)
    for key in workers:
        kit.open(key)
        kit.rename(key, f"The task of {key}")
        await asyncio.sleep(0)  # flake-ok: one edit a loop step; what it queues waits
        _start(kit.state, key)
    for key in workers:
        assert _end(kit.state, key)
        kit.close(key)
        await asyncio.sleep(0)  # flake-ok: one edit a loop step; what it queues waits
    back.set()
    told: dict[str, list[str]] = {}
    for kind, data in await kit.told():
        told.setdefault(data["chat"], []).append(kind)
    assert told == {_chat(key): ["chat.created", STARTED, ENDED, "chat.closed"] for key in workers}


@pytest.mark.asyncio
async def test_off_the_lines_of_all_chats_share_one_bound(
    log, four_places, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    state, keys = _fleet(3)
    back = _stall(state)
    for key in keys:
        _start(state, key)
    assert [_end(state, key) for key in keys] == [False, False, False]
    assert list_events.turn_lines(state).queued == 4
    back.set()
    await _settle(state)
