"""Which sessions a caller's process chain hosts: the same answer with Runtime Fabric on.

``token_auth_callers._live_session_keys_on_chain`` decides whether a caller on the
dashboard's Unix socket is verified, asked for a token or passed as unknown. So each case
here puts one table of sessions to it twice, with the switch off and on, and compares the
answers. What the switch changes is the work: on, the OS is asked only about a process whose
number is on the caller's chain, and once however many sessions that process hosts.

``messaging.identity._sessions_on_pid`` asks the same about one process, at every turn's start,
and its answer is a list in the session table's order.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard.token_auth_callers import _live_session_keys_on_chain
from kiro_crew.messaging.identity import _sessions_on_pid
from kiro_crew.session import SessionManager, _Session
from kiro_crew.testing.ids import unallocatable_pids

PIDS = unallocatable_pids(25)
#: ``UNREADABLE`` is the number whose start token the OS does not give.
PEER, A, B, UNREADABLE = PIDS[:4]

#: What a process handle says: the shape has none, its teardown dropped it, it runs, it exited.
HANDLES: dict[str, dict[str, Any]] = {
    "no-handle": {},
    "dropped": {"_process": None},
    "running": {"_process": SimpleNamespace(returncode=None)},
    "exited": {"_process": SimpleNamespace(returncode=0)},
}
#: The start token recorded at spawn: none, the one the OS gives for the number, or another
#: one, which is a number the OS has since given to another process.
TOKENS = ("no-token", "same", "recycled")


@pytest.fixture
def os_asked(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Every number the OS is asked about, in order."""
    asked: list[int] = []

    def start_id(pid: int) -> str | None:
        asked.append(pid)
        return None if pid == UNREADABLE else f"started-{pid}"

    monkeypatch.setattr(platform_compat, "get_process_start_id", start_id)
    return asked


@pytest.fixture
def manager() -> SessionManager:
    cfg = MagicMock()
    cfg.session.pool_size = 0
    cfg.session.pool_agent = ""
    cfg.session.pool_ttl_secs = 0
    return SessionManager(cfg=cfg, provider_factory=None)


def _runtime(pid: object, token: str = "same", handle: str = "running") -> SimpleNamespace:
    """A shared engine's process."""
    return SimpleNamespace(pid=pid, **_process_fields(pid, token, handle))


def _own_process(pid: object, token: str = "same", handle: str = "running") -> SimpleNamespace:
    """A client that started a process of its own (``_pid``) and has no shared runtime."""
    return SimpleNamespace(_pid=pid, **_process_fields(pid, token, handle))


def _process_fields(pid: object, token: str, handle: str) -> dict[str, Any]:
    recorded = {"no-token": None, "same": f"started-{pid}", "recycled": "started-before"}[token]
    return {"_spawn_start_token": recorded, **HANDLES[handle]}


def _tenant(runtime: object) -> _Session:
    # The client's own ``_pid`` names another number: the runtime's is the session's.
    client = SimpleNamespace(_runtime=runtime, _pid=PEER, _owns_runtime=False)
    return _Session(provider=SimpleNamespace(_client=client, session_id="sid"))


def _session(shape: tuple[str, object, str, str]) -> _Session:
    kind, pid, token, handle = shape
    if kind == "tenant":
        return _tenant(_runtime(pid, token, handle))
    return _Session(provider=SimpleNamespace(_client=_own_process(pid, token, handle)))


Case = tuple[dict[Any, _Session], Sequence[int]]


def _answers(
    monkeypatch: pytest.MonkeyPatch, manager: Any, cases: Iterable[Case]
) -> list[frozenset[str]]:
    """The answer to each case, after checking that off and on give the same one."""
    request: Any = SimpleNamespace(app={"state": SimpleNamespace(sessions=manager)})
    cases = list(cases)

    def ask(switch: str) -> list[frozenset[str]]:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
        answers = []
        for manager._sessions, chain in cases:
            answers.append(_live_session_keys_on_chain(request, chain))
        return answers

    off, on = ask("0"), ask("1")
    wrong = [(chain, a, b) for (_, chain), a, b in zip(cases, off, on) if a != b]
    assert wrong == [], f"{len(wrong)} of {len(cases)} tables answer differently on"
    return off


# ── the same answer ──


def test_every_pair_of_sessions_gives_the_same_answer(monkeypatch, manager, os_asked) -> None:
    """Every state of a process beside every state of another one: a number the OS gave to
    another process, an ending session, a session's own process, a dead one, one that has
    not started, and two sessions that hold one number."""
    shapes = list(
        itertools.product(("tenant", "own"), (A, B, UNREADABLE, None), TOKENS, tuple(HANDLES))
    )
    chains = ((PEER, A, B, UNREADABLE), (UNREADABLE, B, A), (PEER, B))
    tables = [
        {"dashboard:chat-1": _session(one), "subagent:chat-1-child": _session(two)}
        for one, two in itertools.product(shapes, repeat=2)
    ]

    answers = _answers(monkeypatch, manager, itertools.product(tables, chains))

    # Nobody, one session and two were all seen, so an empty answer everywhere is no pass.
    assert {len(answer) for answer in answers} == {0, 1, 2}


@pytest.mark.parametrize("handle", HANDLES)
@pytest.mark.parametrize("token", TOKENS)
@pytest.mark.parametrize("pid", [A, UNREADABLE])
def test_the_tenants_of_one_engine_give_the_same_answer(
    monkeypatch, manager, os_asked, pid, token, handle
) -> None:
    """Beside a session that holds the engine's number with a process of its own."""
    engine = _runtime(pid, token, handle)
    table = {"dashboard:chat-1": _tenant(engine), "dashboard:chat-2": _tenant(engine)}
    beside = {**table, "dashboard:chat-3": _session(("own", pid, "same", "running"))}

    alone, both = _answers(monkeypatch, manager, [(table, [PEER, pid]), (beside, [PEER, pid])])

    assert alone in (frozenset(), frozenset(table))
    assert both == alone | {"dashboard:chat-3"}


def test_the_nearest_process_that_hosts_a_session_decides(monkeypatch, manager, os_asked) -> None:
    table = {
        "dashboard:near": _session(("tenant", A, "same", "running")),
        "dashboard:far": _session(("own", B, "same", "running")),
        "dashboard:gone": _session(("tenant", PEER, "recycled", "running")),
    }

    near, far, past_a_gone_one = _answers(
        monkeypatch, manager, [(table, [A, B]), (table, [B, A]), (table, [PEER, B, A])]
    )

    assert (near, far) == (frozenset({"dashboard:near"}), frozenset({"dashboard:far"}))
    assert past_a_gone_one == frozenset({"dashboard:far"})


@pytest.mark.parametrize("pid", [0, -1, True, "1", 1.0, None])
@pytest.mark.parametrize("kind", ["tenant", "own"])
def test_a_field_that_holds_no_process_number_gives_the_same_answer(
    monkeypatch, manager, os_asked, kind, pid
) -> None:
    _answers(monkeypatch, manager, [({"k": _session((kind, pid, "no-token", "running"))}, [1, 0])])


def test_a_row_without_a_session_key_gives_the_same_answer(monkeypatch, manager, os_asked) -> None:
    hosted = _session(("tenant", A, "same", "running"))
    table: dict[Any, _Session] = {"": hosted, None: hosted, "dashboard:chat-1": hosted}

    (answer,) = _answers(monkeypatch, manager, [(table, [A])])

    assert answer == frozenset({"dashboard:chat-1"})


def test_a_provider_that_is_its_own_client_gives_the_same_answer(
    monkeypatch, manager, os_asked
) -> None:
    """A provider with no ``_client``, or an empty one, is asked itself."""
    own = _own_process(A)
    table = {
        "dashboard:bare": _Session(provider=own),
        "dashboard:empty": _Session(provider=SimpleNamespace(**vars(own), _client=None)),
        "dashboard:none": _Session(provider=None),  # type: ignore[arg-type]
    }

    (answer,) = _answers(monkeypatch, manager, [(table, [PEER, A])])

    assert answer == frozenset({"dashboard:bare", "dashboard:empty"})


class _Broken:
    @property
    def _runtime(self) -> object:
        raise RuntimeError("torn down")


def test_a_session_that_cannot_be_read_leaves_no_evidence(monkeypatch, manager, os_asked) -> None:
    """One session's failure is a probe that could not ask, whoever else is on the chain."""
    table = {
        "dashboard:chat-1": _session(("tenant", A, "same", "running")),
        "dashboard:chat-2": _Session(provider=SimpleNamespace(_client=_Broken())),
    }

    assert _answers(monkeypatch, manager, [(table, [A])]) == [frozenset()]


@pytest.mark.parametrize("app", [{}, {"state": SimpleNamespace(sessions=None)}])
@pytest.mark.parametrize("switch", ["0", "1"])
def test_no_manager_is_no_evidence(monkeypatch, switch, app) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
    request: Any = SimpleNamespace(app=app)

    assert _live_session_keys_on_chain(request, [A]) == frozenset()


# ── a thousand sessions ──

#: A process that runs, one that exited, one whose number the OS gave away before the exit
#: was seen, and one whose teardown dropped it.
STATES = (
    ("same", "running"),
    ("no-token", "exited"),
    ("recycled", "running"),
    ("recycled", "dropped"),
)


def _thousand() -> dict[str, _Session]:
    """1,000 sessions: 15 engines of 64 chats, and 40 with a process of their own. The last
    engine has the number of the second one, which exited; the 40 share seven numbers."""
    pids = PIDS[4:]
    engines = [_runtime(pid, *STATES[i % 4]) for i, pid in enumerate(pids[:14])]
    engines.append(_runtime(pids[1]))
    table = {f"dashboard:chat-{i}": _tenant(engines[i % 15]) for i in range(960)}
    for i in range(40):
        table[f"dashboard:own-{i}"] = _session(("own", pids[14 + i % 7], *STATES[i % 4]))
    return table


def test_a_thousand_sessions_give_the_same_answer(monkeypatch, manager, os_asked) -> None:
    table = _thousand()
    assert len(table) == 1000

    answers = _answers(monkeypatch, manager, [(table, [PEER, pid]) for pid in PIDS[1:]])

    assert {len(answer) for answer in answers} == {0, 1, 2, 64}


def test_only_a_process_on_the_chain_is_asked_about(runtime_fabric_on, manager, os_asked) -> None:
    """A shared MCP server's caller is on no session's chain: nothing is asked. An engine of
    64 chats is asked about once."""
    manager._sessions = _thousand()
    request: Any = SimpleNamespace(app={"state": SimpleNamespace(sessions=manager)})

    assert _live_session_keys_on_chain(request, [PEER, A, B]) == frozenset()
    assert os_asked == []

    engine = PIDS[4]
    assert len(_live_session_keys_on_chain(request, [PEER, engine])) == 64
    assert os_asked == [engine]


# ── the sessions written for one process ──


def _written(monkeypatch: pytest.MonkeyPatch, manager: Any, pid: int) -> list[str]:
    """The sessions ``session_pid_<pid>.txt`` names, after checking off against on."""
    keys = []
    for switch in ("0", "1"):
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
        keys.append(_sessions_on_pid(manager, pid))
    assert keys[0] == keys[1]
    return keys[0]


def test_a_process_file_names_the_same_sessions_in_the_same_order(
    monkeypatch, manager, os_asked
) -> None:
    table = _thousand()
    manager._sessions = dict(sorted(table.items(), key=lambda row: row[0][::-1]))

    found = [_written(monkeypatch, manager, pid) for pid in PIDS[1:]]

    assert {len(keys) for keys in found} == {0, 1, 2, 64}
    assert all(keys == [key for key in manager._sessions if key in keys] for keys in found)


def test_a_process_file_names_nobody_when_a_session_cannot_be_read(
    monkeypatch, manager, os_asked
) -> None:
    manager._sessions = {
        "dashboard:chat-1": _session(("tenant", A, "same", "running")),
        "dashboard:chat-2": _Session(provider=SimpleNamespace(_client=_Broken())),
    }

    assert _written(monkeypatch, manager, A) == []


def test_only_the_process_of_the_turn_is_asked_about(runtime_fabric_on, manager, os_asked) -> None:
    manager._sessions = _thousand()

    assert len(_sessions_on_pid(manager, PIDS[4])) == 64
    assert os_asked == [PIDS[4]]
