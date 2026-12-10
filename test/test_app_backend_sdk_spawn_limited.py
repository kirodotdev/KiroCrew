"""``spawn_limited`` and ``kill_and_reap(tree=True)`` (App Kit seam level 74).

What is pinned is the gate's F4 note and what an app cannot check for itself: the
names are published at level 74 with no keyword that adds reach; ``spawn_limited``
starts only the plan ``sandboxed_argv_async`` issued, once and unchanged, from the
chokepoint's own answer, under the ``tool`` or ``build`` profile, and every forgery of
that plan (a list, a tuple, another call path's answer, a hand-built plan, a copy, a
deep copy, a pickle, a subclass, a moved or forged token) is refused with nothing
started; ``kill_and_reap(tree=True)`` acts only on a ``Process`` ``spawn_limited``
returned, never a pid, reads the descendants before it signals anything, ends each of
them before the child, and goes through ``platform_compat`` alone on both platforms.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import os
import pickle
import sys
from typing import Any

import pytest
from spawn_test_helpers import await_gone, kill_leftovers

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import limited_spawn
from kiro_crew.testing.ids import UNALLOCATABLE_PID, unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PIPE = asyncio.subprocess.PIPE
_DEVNULL = asyncio.subprocess.DEVNULL
_STDOUT = asyncio.subprocess.STDOUT
_ARGV = ["tool", "-v"]
_WRAPPED = ("wrapped", "tool", "-v")
_ENV = {"PATH": "/usr/bin"}


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


@pytest.fixture
def chokepoint(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Both preparations answer a fresh ``(["wrapped", *argv], env, None)``."""
    prepared: list[tuple[Any, ...]] = []

    def prepare(argv: list[str], mode: str, **kwargs: Any) -> tuple[Any, ...]:
        prepared.append((list(argv), mode, kwargs))
        return ["wrapped", *argv], dict(_ENV), None

    async def prepare_async(argv: list[str], mode: str, **kwargs: Any) -> tuple[Any, ...]:
        return prepare(argv, mode, **kwargs)

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", prepare)
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", prepare_async)
    return prepared


class _Started:
    """What the recording start hands back: weakly referenceable, like a ``Process``."""


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[str, ...], dict[str, Any]]]:
    """Every start ``spawn_limited`` asks for; nothing is started."""
    calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    async def create(*argv: str, **kwargs: Any) -> _Started:
        calls.append((argv, kwargs))
        return _Started()

    monkeypatch.setattr(sandbox, "create_subprocess_limited", create)
    return calls


def _plan() -> limited_spawn.SandboxedPlan:
    return _run(sdk.sandboxed_argv_async(list(_ARGV)))


# ── the names and their level ───────────────────────────────────────────────


def test_the_names_are_published_at_level_seventy_four() -> None:
    assert sdk._LAZY_EXPORTS["spawn_limited"] == "limited_spawn"
    assert sdk._EXPORT_LEVELS["spawn_limited"] == 74
    assert "spawn_limited" in sdk.__all__ and "spawn_limited" in dir(sdk)
    assert sdk.spawn_limited is limited_spawn.spawn_limited
    assert sdk.SDK_LEVEL >= 74
    # The pin tool counts a whole word, and "tree" is in nearly every app tree.
    assert "tree" not in sdk._KEYWORD_LEVELS


def test_the_signatures_carry_no_knob_that_adds_reach() -> None:
    spawn = inspect.signature(sdk.spawn_limited).parameters
    assert list(spawn) == [
        "plan",
        "profile",
        "stdin",
        "stdout",
        "stderr",
        "cwd",
        "start_new_session",
    ]
    assert spawn["profile"].default == "tool"
    assert spawn["stdin"].default == _DEVNULL
    assert spawn["start_new_session"].default is True
    assert list(inspect.signature(sdk.kill_and_reap).parameters) == ["proc", "timeout", "tree"]
    assert inspect.signature(sdk.kill_and_reap).parameters["tree"].default is False


# ── what a plan starts ──────────────────────────────────────────────────────


@pytest.mark.parametrize("profile", [sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD])
def test_the_plan_starts_from_the_chokepoint_answer_under_the_profile(
    chokepoint, created, tmp_path, profile
) -> None:
    plan = _plan()
    argv, env, cleanup = plan
    assert plan == (list(_WRAPPED), _ENV, None)
    assert (argv, env, cleanup) == (list(_WRAPPED), _ENV, None)
    started = _run(
        sdk.spawn_limited(plan, profile=profile, stdout=_PIPE, stderr=_STDOUT, cwd=tmp_path)
    )
    ((spawned_argv, kwargs),) = created
    assert spawned_argv == _WRAPPED
    assert kwargs == {
        "profile": profile,
        "env": _ENV,
        "stdin": _DEVNULL,
        "stdout": _PIPE,
        "stderr": _STDOUT,
        "cwd": str(tmp_path),
        "start_new_session": platform_compat.IS_POSIX,
        "creationflags": platform_compat.CREATE_NEW_PROCESS_GROUP,
    }
    assert type(kwargs["profile"]) is str
    # The child's environment is the registry's copy, not the plan's own dict.
    assert kwargs["env"] is not env
    assert started in limited_spawn._SPAWNED


def test_a_child_asked_to_stay_in_this_group_gets_no_session_and_no_flag(
    chokepoint, created
) -> None:
    _run(sdk.spawn_limited(_plan(), start_new_session=False, stdin=None, stdout=_DEVNULL))
    ((_argv, kwargs),) = created
    assert kwargs["start_new_session"] is False
    assert kwargs["creationflags"] == 0
    assert (kwargs["stdin"], kwargs["stdout"], kwargs["stderr"], kwargs["cwd"]) == (
        None,
        _DEVNULL,
        None,
        None,
    )


class _Lying(str):
    """A ``str`` whose own ``==`` says yes to everything."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


def test_a_profile_is_read_by_str_eq_and_forwarded_as_the_literal(chokepoint, created) -> None:
    plan = _plan()
    with pytest.raises(ValueError):
        _run(sdk.spawn_limited(plan, profile=_Lying(sandbox.RLIMIT_PROFILE_NONE)))
    assert created == []
    _run(sdk.spawn_limited(plan, profile=_Lying(sandbox.RLIMIT_PROFILE_BUILD)))
    ((_argv, kwargs),) = created
    assert type(kwargs["profile"]) is str
    assert str.__eq__(kwargs["profile"], sandbox.RLIMIT_PROFILE_BUILD)


@pytest.mark.parametrize(
    "profile",
    [
        sandbox.RLIMIT_PROFILE_NONE,
        sandbox.RLIMIT_PROFILE_SESSION_HOST,
        sandbox.RLIMIT_PROFILE_UNBOUNDED_SESSION_HOST,
        sandbox.RLIMIT_PROFILE_UNWEIGHTED_SESSION_HOST,
        sandbox.RLIMIT_PROFILE_EXTRACTOR,
        "default",
        "Tool",
        "",
    ],
)
def test_every_other_profile_is_refused_and_leaves_the_plan_usable(
    chokepoint, created, profile
) -> None:
    plan = _plan()
    with pytest.raises(ValueError):
        _run(sdk.spawn_limited(plan, profile=profile))
    assert created == []
    _run(sdk.spawn_limited(plan))
    assert len(created) == 1


@pytest.mark.parametrize("profile", [None, 1, b"tool"])
def test_a_profile_that_is_not_a_str_is_refused(chokepoint, created, profile) -> None:
    with pytest.raises(TypeError):
        _run(sdk.spawn_limited(_plan(), profile=profile))
    assert created == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"stdin": _STDOUT},
        {"stdin": 0},
        {"stdout": _STDOUT},
        {"stdout": 1},
        {"stdout": True},
        {"stdout": "PIPE"},
        {"stderr": 2},
        {"cwd": b"/"},
        {"cwd": 3},
        {"start_new_session": 1},
        {"start_new_session": None},
    ],
    ids=lambda kwargs: "-".join(f"{key}={value!r}" for key, value in kwargs.items()),
)
def test_an_argument_outside_its_choices_is_refused_before_the_plan_is_used(
    chokepoint, created, kwargs
) -> None:
    plan = _plan()
    with pytest.raises(TypeError):
        _run(sdk.spawn_limited(plan, **kwargs))
    assert created == []
    _run(sdk.spawn_limited(plan))
    assert len(created) == 1


def test_a_descriptor_or_a_file_is_refused_as_stdio(chokepoint, created, tmp_path) -> None:
    plan = _plan()
    with open(tmp_path / "out.log", "wb") as handle:
        for name in ("stdin", "stdout", "stderr"):
            for value in (handle, handle.fileno()):
                with pytest.raises(TypeError):
                    _run(sdk.spawn_limited(plan, **{name: value}))
    assert created == []


# ── only the issued plan ────────────────────────────────────────────────────


class _SubPlan(limited_spawn.SandboxedPlan):
    pass


def _subclass(plan: limited_spawn.SandboxedPlan) -> object:
    forged = _SubPlan(tuple(plan))
    forged.__dict__.update(plan.__dict__)
    return forged


def _moved_token(plan: limited_spawn.SandboxedPlan) -> object:
    forged = limited_spawn.SandboxedPlan(tuple(plan))
    forged.__dict__["_token"] = plan.__dict__["_token"]
    return forged


def _unregistered_token(plan: limited_spawn.SandboxedPlan) -> object:
    forged = limited_spawn.SandboxedPlan(tuple(plan))
    forged.__dict__["_token"] = limited_spawn._Token(forged)
    return forged


class _TokenShaped:
    def __init__(self, plan: object) -> None:
        self.plan = plan


def _token_shaped(plan: limited_spawn.SandboxedPlan) -> object:
    forged = limited_spawn.SandboxedPlan(tuple(plan))
    forged.__dict__["_token"] = _TokenShaped(forged)
    return forged


_FORGERIES = {
    "list": lambda plan: list(plan),
    "tuple": lambda plan: tuple(plan),
    "hand-built": lambda plan: (list(_WRAPPED), dict(_ENV), None),
    "constructed": lambda plan: limited_spawn.SandboxedPlan(tuple(plan)),
    "copy": copy.copy,
    "deepcopy": copy.deepcopy,
    "pickle": lambda plan: pickle.loads(pickle.dumps(plan)),
    "subclass": _subclass,
    "moved-token": _moved_token,
    "unregistered-token": _unregistered_token,
    "token-shaped": _token_shaped,
}


@pytest.mark.parametrize("forge", list(_FORGERIES.values()), ids=list(_FORGERIES))
def test_a_value_that_is_not_the_issued_plan_starts_nothing(chokepoint, created, forge) -> None:
    plan = _plan()
    forged = forge(plan)
    with pytest.raises(TypeError):
        _run(sdk.spawn_limited(forged))
    assert created == []
    # The forgery took nothing from the plan it was made from.
    _run(sdk.spawn_limited(plan))
    assert len(created) == 1


def test_a_plan_from_another_call_path_starts_nothing(chokepoint, created) -> None:
    from_the_sync_name = sdk.sandboxed_argv(list(_ARGV))
    from_the_chokepoint = _run(sandbox.sandboxed_spawn_argv_async(list(_ARGV), "standard"))
    for value in (from_the_sync_name, from_the_chokepoint):
        assert value == (list(_WRAPPED), _ENV, None)
        with pytest.raises(TypeError):
            _run(sdk.spawn_limited(value))
    assert created == []


class _EqualStr(str):
    pass


_CHANGES = {
    "argv-appended": lambda plan: plan[0].append("--and-more"),
    "argv-replaced": lambda plan: plan[0].__setitem__(1, "other"),
    "argv-equal-subclass": lambda plan: plan[0].__setitem__(1, _EqualStr(plan[0][1])),
    "env-added": lambda plan: plan[1].__setitem__("EXTRA", "1"),
    "env-removed": lambda plan: plan[1].pop("PATH"),
    "env-changed": lambda plan: plan[1].__setitem__("PATH", "/elsewhere"),
    "env-equal-subclass": lambda plan: plan[1].__setitem__("PATH", _EqualStr(plan[1]["PATH"])),
}


@pytest.mark.parametrize("change", list(_CHANGES.values()), ids=list(_CHANGES))
def test_an_issued_plan_changed_since_starts_nothing(chokepoint, created, change) -> None:
    plan = _plan()
    change(plan)
    with pytest.raises(ValueError):
        _run(sdk.spawn_limited(plan))
    assert created == []


def test_a_plan_starts_one_child(chokepoint, created) -> None:
    plan = _plan()
    _run(sdk.spawn_limited(plan))
    with pytest.raises(ValueError):
        _run(sdk.spawn_limited(plan))
    assert len(created) == 1


# ── kill_and_reap(tree=True) ────────────────────────────────────────────────


class _Transport:
    """The two reads ``asyncio.subprocess.Process`` makes of its transport."""

    def __init__(self, returncode: int | None = None) -> None:
        self.returncode = returncode

    def get_pid(self) -> int:
        return UNALLOCATABLE_PID

    def get_returncode(self) -> int | None:
        return self.returncode


class _Protocol:
    stdin = stdout = stderr = None


def _process(transport: _Transport) -> asyncio.subprocess.Process:
    return asyncio.subprocess.Process(transport, _Protocol(), None)  # type: ignore[arg-type]


def _spawned(monkeypatch: pytest.MonkeyPatch, transport: _Transport) -> Any:
    """A ``Process`` ``spawn_limited`` returned, around a fake transport."""
    proc = _process(transport)

    async def create(*_argv: str, **_kwargs: Any) -> asyncio.subprocess.Process:
        return proc

    monkeypatch.setattr(sandbox, "create_subprocess_limited", create)
    assert _run(sdk.spawn_limited(_plan())) is proc
    return proc


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    """Every read and kill ``platform_compat`` would make, recorded; nothing is signalled."""
    seen: list[tuple[Any, ...]] = []
    tree: dict[str, Any] = {"descendants": [], "leaders": set()}

    def descendants(pid: int) -> list[int]:
        seen.append(("read", pid))
        return list(tree["descendants"])

    def attributed(pid: int, token: str) -> list[int]:
        seen.append(("read", pid, token))
        return list(tree["descendants"])

    def group_of(pid: int, *, reaped: bool) -> int | None:
        return pid if pid in tree["leaders"] and not reaped else None

    def kill_group(pgid: int, sig: int) -> bool:
        seen.append(("group", pgid, sig))
        return True

    async def kill_pid(pid: int, sig: int = platform_compat.SIGTERM) -> bool:
        seen.append(("pid", pid, sig))
        return True

    async def kill_tree(pid: int, sig: int = platform_compat.SIGTERM) -> bool:
        seen.append(("tree", pid, sig))
        return True

    async def kill_and_reap(proc: object, *, timeout: float | None = None) -> None:
        seen.append(("reap", proc, timeout))

    monkeypatch.setattr(platform_compat, "process_descendants", descendants)
    monkeypatch.setattr(platform_compat, "attributed_descendants", attributed)
    monkeypatch.setattr(platform_compat, "process_start_time", lambda pid: "root-start")
    monkeypatch.setattr(platform_compat, "_isolated_group_of_live_child", group_of)
    monkeypatch.setattr(platform_compat, "kill_process_group", kill_group)
    monkeypatch.setattr(platform_compat, "kill_pid_async", kill_pid)
    monkeypatch.setattr(platform_compat, "kill_process_tree_async", kill_tree)
    monkeypatch.setattr(platform_compat, "kill_and_reap", kill_and_reap)
    return seen, tree


@pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
def test_the_tree_is_read_first_then_each_descendant_then_the_child(
    chokepoint, signals, monkeypatch, windows
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport())
    _root, leader, member, nested = unallocatable_pids(4)
    tree["descendants"] = [leader, member, nested]
    # Windows has no process groups: every descendant there is ended by itself.
    tree["leaders"] = set() if windows else {leader}
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    _run(sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True))
    kill = platform_compat.SIGKILL
    assert seen == [
        ("read", proc.pid, "root-start") if windows else ("read", proc.pid),
        ("pid", leader, kill) if windows else ("group", leader, kill),
        ("pid", member, kill),
        ("pid", nested, kill),
        ("reap", proc, FALLBACK_TIMEOUT_SECS),
    ]


def test_a_windows_child_whose_start_cannot_be_read_has_no_tree_to_trust(
    chokepoint, signals, monkeypatch
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport())
    tree["descendants"] = list(unallocatable_pids(3)[1:])
    monkeypatch.setattr(platform_compat, "process_start_time", lambda pid: None)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen == [("reap", proc, None)]


def test_a_reaped_child_is_only_reaped_again(chokepoint, signals, monkeypatch) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport(returncode=0))
    tree["descendants"] = list(unallocatable_pids(3)[1:])
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen == [("reap", proc, None)]


def test_a_child_reaped_while_its_tree_is_read_keeps_no_list(
    chokepoint, signals, monkeypatch
) -> None:
    seen, _tree = signals
    transport = _Transport()
    proc = _spawned(monkeypatch, transport)

    def reaped_during_the_read(pid: int) -> list[int]:
        seen.append(("read", pid))
        transport.returncode = -9
        return list(unallocatable_pids(3)[1:])

    monkeypatch.setattr(platform_compat, "process_descendants", reaped_during_the_read)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen == [("read", proc.pid), ("reap", proc, None)]


class _SubProcess(asyncio.subprocess.Process):
    pass


def test_tree_refuses_any_handle_spawn_limited_did_not_return(
    chokepoint, signals, monkeypatch
) -> None:
    seen, _tree = signals
    registered = _spawned(monkeypatch, _Transport())

    class _Impostor(asyncio.subprocess.Process):
        """Equal to, and hashed as, the registered child: a set alone would take it."""

        def __eq__(self, other: object) -> bool:
            return True

        def __hash__(self) -> int:
            return hash(registered)

    impostor = _Impostor(_Transport(), _Protocol(), None)  # type: ignore[arg-type]
    assert impostor in limited_spawn._SPAWNED
    for value in (
        UNALLOCATABLE_PID,
        str(UNALLOCATABLE_PID),
        None,
        _process(_Transport()),
        _SubProcess(_Transport(), _Protocol(), None),  # type: ignore[arg-type]
        impostor,
        _Started(),
    ):
        with pytest.raises(TypeError):
            _run(sdk.kill_and_reap(value, tree=True))
    assert seen == []


@pytest.mark.parametrize("tree", ["yes", 1, None])
def test_a_tree_that_is_not_a_bool_is_refused(chokepoint, signals, monkeypatch, tree) -> None:
    seen, _tree = signals
    proc = _spawned(monkeypatch, _Transport())
    with pytest.raises(TypeError):
        _run(sdk.kill_and_reap(proc, tree=tree))
    assert seen == []


def test_without_tree_any_handle_goes_to_the_gateway_kill_as_before(signals) -> None:
    seen, _tree = signals
    _run(sdk.kill_and_reap("p", timeout=FALLBACK_TIMEOUT_SECS, tree=False))
    assert seen == [("reap", "p", FALLBACK_TIMEOUT_SECS)]


# ── real children ───────────────────────────────────────────────────────────


#: Starts a grandchild outside its own process group (a new session on POSIX, a new
#: process group on Windows) holding the inherited stdout, prints its pid and waits on
#: it. Only a kill that reaches past the child's group ends the grandchild.
_PARENT = (
    "import os, subprocess, sys\n"
    "own = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' "
    "else {'start_new_session': True}\n"
    "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'], "
    "stdin=subprocess.DEVNULL, **own)\n"
    "sys.stdout.write(f'{kid.pid}\\n')\n"
    "sys.stdout.flush()\n"
    "kid.wait()\n"
)


@pytest.fixture
def unsandboxed_plans(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chokepoint answers the argv as given, so a real child runs it."""

    async def prepare(argv: list[str], mode: str, **_kwargs: Any) -> tuple[Any, ...]:
        return list(argv), dict(os.environ), None

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", prepare)


def test_a_real_descendant_outside_the_child_group_is_ended(unsandboxed_plans) -> None:
    grandchildren: list[int] = []

    async def scenario() -> asyncio.subprocess.Process:
        plan = await sdk.sandboxed_argv_async([sys.executable, "-c", _PARENT])
        proc = await sdk.spawn_limited(plan, stdout=_PIPE)
        try:
            assert proc.stdout is not None
            line = await asyncio.wait_for(proc.stdout.readline(), FALLBACK_TIMEOUT_SECS)
            grandchildren.append(int(line))
            await sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True)
        finally:
            if proc.returncode is None:
                await platform_compat.kill_and_reap(proc)
        return proc

    try:
        proc = asyncio.run(asyncio.wait_for(scenario(), FALLBACK_TIMEOUT_SECS * 3))
        assert proc.returncode is not None
        (grandchild,) = grandchildren
        assert await_gone(
            grandchild, budget=FALLBACK_TIMEOUT_SECS
        ), f"grandchild {grandchild} outlived kill_and_reap(tree=True)"
    finally:
        kill_leftovers(grandchildren)


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX resource limits")
@pytest.mark.parametrize("profile", [sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD])
def test_a_real_child_runs_under_the_profile_the_gateway_applies(
    unsandboxed_plans, profile
) -> None:
    probe = [
        sys.executable,
        "-c",
        "import resource; print(resource.getrlimit(resource.RLIMIT_NOFILE))",
    ]

    async def read(proc: asyncio.subprocess.Process) -> bytes:
        try:
            out, _err = await asyncio.wait_for(proc.communicate(), FALLBACK_TIMEOUT_SECS)
        finally:
            if proc.returncode is None:
                await platform_compat.kill_and_reap(proc)
        return out

    async def scenario() -> tuple[bytes, bytes]:
        plan = await sdk.sandboxed_argv_async(probe)
        limited = await read(await sdk.spawn_limited(plan, profile=profile, stdout=_PIPE))
        direct = await read(
            await sandbox.create_subprocess_limited(
                *probe, profile=profile, stdin=_DEVNULL, stdout=_PIPE
            )
        )
        return limited, direct

    limited, direct = asyncio.run(asyncio.wait_for(scenario(), FALLBACK_TIMEOUT_SECS * 3))
    assert limited.strip() and limited == direct
