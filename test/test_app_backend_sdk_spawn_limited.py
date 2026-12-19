"""``spawn_limited`` and ``kill_and_reap(tree=True)`` (App Kit seam level 75).

What is pinned is the gate's F4 note and what an app cannot check for itself: the
names are published at level 75 with no keyword that adds reach; ``spawn_limited``
starts only the plan ``sandboxed_argv_async`` issued, once and unchanged, from the
chokepoint's own answer, under the ``tool`` or ``build`` profile, and every forgery of
that plan (a list, a tuple, another call path's answer, a hand-built plan, a copy, a
deep copy, a pickle, a subclass, a moved or forged token) is refused with nothing
started; ``kill_and_reap(tree=True)`` acts only on a ``Process`` ``spawn_limited``
(or, from level 87, ``spawn_python``) returned, never a pid, reads the descendants
before it signals anything and only from the child it started, ends each of them before
the child, and goes through ``platform_compat`` alone on both platforms. With ``grace``
(level 101) the group is read before the descendants and the stop goes to the gateway's
graceful group stop, where no graceful stop applies it changes nothing, and a real tree
gets SIGTERM before SIGKILL with no member that ignored it left running.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import math
import os
import pickle
import sys
from pathlib import Path
from typing import Any

import pytest
from spawn_test_helpers import kill_leftovers

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import limited_spawn
from kiro_crew.testing.ids import UNALLOCATABLE_PID, unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, default_timeout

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

    pid = UNALLOCATABLE_PID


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


def test_the_names_are_published_at_level_seventy_five() -> None:
    assert sdk._LAZY_EXPORTS["spawn_limited"] == "limited_spawn"
    assert sdk._EXPORT_LEVELS["spawn_limited"] == 75
    assert "spawn_limited" in sdk.__all__ and "spawn_limited" in dir(sdk)
    assert sdk.spawn_limited is limited_spawn.spawn_limited
    assert sdk.SDK_LEVEL >= 75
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
    # grace (level 101) reaches no process tree=True does not: it sends SIGTERM first.
    assert list(inspect.signature(sdk.kill_and_reap).parameters) == [
        "proc",
        "timeout",
        "tree",
        "grace",
    ]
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
    # nosemgrep: python.lang.security.deserialization.pickle.avoid-pickle -- the bytes are this test's own dumps of its own plan; the round trip is the forgery under test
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
    """Every read and kill ``platform_compat`` would make, recorded; nothing is signalled.

    ``tree["descendants"]`` is what the read answers (a list, ``None`` or an exception to
    raise); a pid in ``tree["unpinned"]`` still names its process after the pidfd route;
    ``tree["root"]`` is the start id the child's own pid carries.
    A kill by a bare pid or group is recorded as ``"bare"``, which no test expects.
    """
    seen: list[tuple[Any, ...]] = []
    tree: dict[str, Any] = {"descendants": [], "unpinned": set(), "root": "s-root"}

    def pinned(pid: int) -> list[tuple[int, str]] | None:
        seen.append(("read", pid))
        answer = tree["descendants"]
        if isinstance(answer, BaseException):
            raise answer
        return None if answer is None else list(answer)

    def by_pidfd(targets: list[tuple[int, str]], **kwargs: Any) -> int:
        seen.append(("pidfd", list(targets), kwargs))
        return len(targets)

    def start_id(pid: int) -> str | None:
        if pid == UNALLOCATABLE_PID:
            return tree["root"]
        listed = tree["descendants"] if isinstance(tree["descendants"], list) else []
        return dict(listed).get(pid) if pid in tree["unpinned"] else None

    def signal_pinned(pid: int, start: str, sig: int) -> None:
        seen.append(("signal", pid, start, sig))

    async def drain(proc: object) -> bool:
        seen.append(("drain", proc))
        return True

    async def kill_and_reap(proc: object, *, timeout: float | None = None) -> None:
        seen.append(("reap", proc, timeout))

    def bare(*args: Any) -> bool:
        seen.append(("bare", args))
        return True

    async def bare_async(*args: Any) -> bool:
        return bare(*args)

    monkeypatch.setattr(platform_compat, "pinned_descendants", pinned)
    monkeypatch.setattr(platform_compat, "terminate_pids_pinned", by_pidfd)
    monkeypatch.setattr(platform_compat, "get_process_start_id", start_id)
    monkeypatch.setattr(platform_compat, "_signal_pinned_pid", signal_pinned)
    monkeypatch.setattr(platform_compat, "terminate_windows_asyncio_tree", drain)
    monkeypatch.setattr(platform_compat, "kill_and_reap", kill_and_reap)
    for name in ("kill_pid", "kill_process_group", "kill_process_tree"):
        monkeypatch.setattr(platform_compat, name, bare)
    for name in ("kill_pid_async", "kill_process_tree_async"):
        monkeypatch.setattr(platform_compat, name, bare_async)
    return seen, tree


_SIGKILL = platform_compat.SIGKILL


@pytest.mark.parametrize("linux", [True, False], ids=["linux", "macos"])
def test_each_descendant_is_killed_by_its_identity_before_the_child(
    chokepoint, signals, monkeypatch, linux
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport())
    _root, parent, child, grandchild = unallocatable_pids(4)
    tree["descendants"] = [(parent, "s-parent"), (child, "s-child"), (grandchild, "s-grand")]
    # The one a pidfd could not pin still names its process afterwards.
    tree["unpinned"] = {child}
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", linux)
    _run(sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True))
    leaf_first = [(grandchild, "s-grand"), (child, "s-child"), (parent, "s-parent")]
    if linux:
        kills = [("pidfd", leaf_first, {"grace_secs": 0}), ("signal", child, "s-child", _SIGKILL)]
    else:
        kills = [("signal", pid, start, _SIGKILL) for pid, start in leaf_first]
    assert seen == [("read", proc.pid), *kills, ("reap", proc, FALLBACK_TIMEOUT_SECS)]


@pytest.mark.parametrize(
    "answer", [None, [], OSError("unreadable")], ids=["none", "empty", "raised"]
)
def test_a_tree_that_cannot_be_read_leaves_only_the_child_and_its_group(
    chokepoint, signals, monkeypatch, answer
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport())
    tree["descendants"] = answer
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen == [("read", proc.pid), ("reap", proc, None)]


def test_the_start_records_the_childs_start_id(chokepoint, signals, monkeypatch) -> None:
    _seen, tree = signals
    tree["root"] = "s-started"
    proc = _spawned(monkeypatch, _Transport())
    assert limited_spawn._SPAWNED[proc] == "s-started"


@pytest.mark.parametrize("when", ["at the start", "before the walk", "during the walk"])
def test_a_root_pid_that_is_not_the_started_child_has_no_tree_killed(
    chokepoint, signals, monkeypatch, when
) -> None:
    seen, tree = signals
    if when == "at the start":
        # Unreadable as the child started: no tree can be tied to it.
        tree["root"] = None
    proc = _spawned(monkeypatch, _Transport())
    tree["descendants"] = [(unallocatable_pids(2)[1], "s-stranger-child")]
    if when == "before the walk":
        tree["root"] = "s-stranger"
    elif when == "during the walk":
        walk = platform_compat.pinned_descendants

        def recycled(pid: int) -> list[tuple[int, str]] | None:
            answer = walk(pid)
            tree["root"] = "s-stranger"
            return answer

        monkeypatch.setattr(platform_compat, "pinned_descendants", recycled)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    _run(sdk.kill_and_reap(proc, tree=True))
    walked = [] if when == "at the start" else [("read", proc.pid)]
    assert seen == [*walked, ("reap", proc, None)]


def test_a_kill_that_raises_still_reaps_the_child(chokepoint, signals, monkeypatch) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport())
    tree["descendants"] = [(unallocatable_pids(2)[1], "s")]

    def refused(targets: list[tuple[int, str]], **kwargs: Any) -> int:
        seen.append(("pidfd", list(targets), kwargs))
        raise OSError("refused")

    monkeypatch.setattr(platform_compat, "terminate_pids_pinned", refused)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen[0] == ("read", proc.pid)
    assert seen[-1] == ("reap", proc, None)
    assert not [entry for entry in seen if entry[0] == "bare"]


def test_a_reaped_posix_child_is_only_reaped_again(chokepoint, signals, monkeypatch) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport(returncode=0))
    tree["descendants"] = [(unallocatable_pids(2)[1], "s")]
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen == [("reap", proc, None)]


@pytest.mark.parametrize("returncode", [None, 0], ids=["running", "exited"])
def test_a_windows_tree_is_drained_through_exact_handles(
    chokepoint, signals, monkeypatch, returncode
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport(returncode=returncode))
    tree["descendants"] = [(unallocatable_pids(2)[1], "s")]
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _run(sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True))
    assert seen == [("drain", proc), ("reap", proc, FALLBACK_TIMEOUT_SECS)]


def test_a_windows_drain_that_fails_still_reaps_the_child(chokepoint, signals, monkeypatch) -> None:
    seen, _tree = signals
    proc = _spawned(monkeypatch, _Transport())

    async def pending(target: object) -> bool:
        seen.append(("drain", target))
        raise OSError("a member is still draining")

    monkeypatch.setattr(platform_compat, "terminate_windows_asyncio_tree", pending)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _run(sdk.kill_and_reap(proc, tree=True))
    assert seen == [("drain", proc), ("reap", proc, None)]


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


# ── kill_and_reap(tree=True, grace=...) (level 101) ────────────────────────


def test_grace_is_a_level_101_keyword_the_pin_tool_does_not_count() -> None:
    grace = inspect.signature(sdk.kill_and_reap).parameters.get("grace")
    assert grace is not None, "kill_and_reap takes no grace"
    assert grace.kind is inspect.Parameter.KEYWORD_ONLY and grace.default is None
    assert sdk.SDK_LEVEL >= 101
    # Passed only beside tree=True; an app checks the level itself, as for tree.
    assert "grace" not in sdk._KEYWORD_LEVELS


@pytest.mark.parametrize(
    ("tree", "grace", "error"),
    [
        (True, True, TypeError),
        (True, "1", TypeError),
        (False, 1, TypeError),
        (True, -0.5, ValueError),
        (True, math.nan, ValueError),
        (True, math.inf, ValueError),
    ],
)
def test_a_grace_out_of_shape_is_refused_before_anything_is_signalled(
    chokepoint, signals, monkeypatch, tree, grace, error
) -> None:
    seen, _tree = signals
    proc = _spawned(monkeypatch, _Transport())
    with pytest.raises(error):
        _run(sdk.kill_and_reap(proc, tree=tree, grace=grace))
    assert seen == []


@pytest.fixture
def graceful(
    signals: tuple[list[tuple[Any, ...]], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    """The group read and the gateway's graceful stop, recorded into ``signals``'s list.

    ``answer["group"]`` is the group the read finds (the child's pid by default, as
    ``start_new_session=True`` makes it).
    """
    seen, _tree = signals
    answer: dict[str, Any] = {"group": UNALLOCATABLE_PID}

    def group_of(pid: int, *, reaped: bool) -> int | None:
        seen.append(("group", pid, reaped))
        return answer["group"]

    async def stop(proc: object, **kwargs: Any) -> None:
        seen.append(("stop", proc, kwargs))

    monkeypatch.setattr(platform_compat, "_isolated_group_of_live_child", group_of)
    monkeypatch.setattr(platform_compat, "terminate_and_reap", stop)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    return answer


def _with_grace(proc: asyncio.subprocess.Process, grace: float) -> None:
    try:
        _run(sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True, grace=grace))
    except TypeError as exc:
        pytest.fail(f"kill_and_reap(tree=True) takes no grace: {exc}")


def test_a_grace_reads_the_group_before_the_tree_and_stops_both_gracefully(
    chokepoint, signals, graceful, monkeypatch
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport())
    _root, parent, child = unallocatable_pids(3)
    tree["descendants"] = [(parent, "s-parent"), (child, "s-child")]
    _with_grace(proc, 2.5)
    stop = {
        "grace": 2.5,
        "reap_timeout": FALLBACK_TIMEOUT_SECS,
        "pgid": proc.pid,
        "pinned": [(child, "s-child"), (parent, "s-parent")],
    }
    # The group is read before the walk yields, so a leader reaped during it still
    # leaves its group addressable; nothing is killed outside the graceful stop.
    assert seen == [("group", proc.pid, False), ("read", proc.pid), ("stop", proc, stop)]


@pytest.mark.parametrize("case", ["no group of its own", "windows", "reaped"])
def test_where_no_graceful_stop_applies_grace_changes_nothing(
    chokepoint, signals, graceful, monkeypatch, case
) -> None:
    seen, tree = signals
    proc = _spawned(monkeypatch, _Transport(returncode=0 if case == "reaped" else None))
    tree["descendants"] = [(unallocatable_pids(2)[1], "s")]
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    if case == "no group of its own":
        graceful["group"] = None
    if case == "windows":
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _run(sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True))
    without = list(seen)
    seen.clear()
    _with_grace(proc, 2.5)
    read = [("group", proc.pid, False)] if case == "no group of its own" else []
    assert seen == [*read, *without]
    assert not [entry for entry in seen if entry[0] == "stop"]


# ── real children ───────────────────────────────────────────────────────────


#: The real-interpreter case runs on one worker under ``-n auto --dist loadgroup`` and starts
#: its children one after another, so no two interpreters cold-start side by side.
_REAL_CHILDREN = pytest.mark.xdist_group(name="app_sdk_spawn_limited_real_children")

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
_NOFILE = [
    sys.executable,
    "-c",
    "import resource; print(resource.getrlimit(resource.RLIMIT_NOFILE))",
]


async def _unsandboxed(argv: list[str], mode: str | None = None, **_kwargs: Any) -> tuple[Any, ...]:
    """The chokepoint answering the argv as given, so a real child runs it."""
    return list(argv), dict(os.environ), None


def _gone(pid: int) -> bool:
    return not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid)


async def _output(proc: asyncio.subprocess.Process) -> bytes:
    try:
        out, _err = await proc.communicate()
    finally:
        if proc.returncode is None:
            await platform_compat.kill_and_reap(proc)
    return out


async def _real_children(results: dict[str, Any], grandchildren: list[int]) -> None:
    results["step"] = "start the tree"
    plan = await sdk.sandboxed_argv_async([sys.executable, "-c", _PARENT])
    proc = await sdk.spawn_limited(plan, stdout=_PIPE)
    try:
        assert proc.stdout is not None
        grandchildren.append(int(await proc.stdout.readline()))
        results["step"] = "stop the tree"
        await sdk.kill_and_reap(proc, tree=True)
        results["child_returncode"] = proc.returncode
        results["step"] = f"wait for grandchild {grandchildren[0]} to go"
        await async_wait_until(lambda: _gone(grandchildren[0]), timeout=FALLBACK_TIMEOUT_SECS)
        results["grandchild_gone"] = True
    finally:
        if proc.returncode is None:
            await platform_compat.kill_and_reap(proc)
    if not platform_compat.IS_POSIX:
        return
    for profile in (sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD):
        results["step"] = f"probe the {profile} profile"
        limited = await _output(
            await sdk.spawn_limited(
                await sdk.sandboxed_argv_async(list(_NOFILE)), profile=profile, stdout=_PIPE
            )
        )
        direct = await _output(
            await sandbox.create_subprocess_limited(
                *_NOFILE, profile=profile, stdin=_DEVNULL, stdout=_PIPE
            )
        )
        results.setdefault("nofile", {})[profile] = (limited, direct)
    results["step"] = "done"


@_REAL_CHILDREN
def test_real_children_end_their_whole_tree_and_run_under_the_profile(monkeypatch) -> None:
    """Every real child of this module, started by one test in order, under one ceiling."""
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", _unsandboxed)
    results: dict[str, Any] = {"step": "not started"}
    grandchildren: list[int] = []
    try:
        asyncio.run(asyncio.wait_for(_real_children(results, grandchildren), default_timeout()))
    except asyncio.TimeoutError:
        pytest.fail(f"the real children did not finish; stopped at: {results['step']}")
    finally:
        kill_leftovers(grandchildren)
    # A descendant in a session (a process group on Windows) of its own is ended too.
    assert results.get("grandchild_gone") is True, results
    assert results["child_returncode"] is not None, results
    if platform_compat.IS_POSIX:
        assert set(results["nofile"]) == {sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD}
        for profile, (limited, direct) in results["nofile"].items():
            # The gateway's own limited spawn under the same profile is the reference.
            assert limited.strip() and limited == direct, (profile, results)


#: SIGTERM ignored: only the SIGKILL after the grace ends it.
_STAYS = (
    "import pathlib, signal, sys, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "pathlib.Path(sys.argv[1]).touch()\n"
    "time.sleep(600)\n"
)
#: SIGTERM cleans up and exits, as git removes its index.lock.
_CLEANS = (
    "import pathlib, signal, sys, time\n"
    "def done(*_):\n"
    "    pathlib.Path(sys.argv[1] + '-cleaned').touch()\n"
    "    sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, done)\n"
    "pathlib.Path(sys.argv[1]).touch()\n"
    "time.sleep(600)\n"
)
#: A leader that ends on SIGTERM, with one of each kind in its group and one of each in a
#: session of its own; each child touches its file once its handler is set.
_LEADER = (
    "import os, subprocess, sys\n"
    "here = sys.argv[1]\n"
    f"codes = {{'stays': {_STAYS!r}, 'cleans': {_CLEANS!r}}}\n"
    "kids = [\n"
    "    subprocess.Popen(\n"
    "        [sys.executable, '-c', codes[kind], os.path.join(here, f'{where}-{kind}')],\n"
    "        stdin=subprocess.DEVNULL,\n"
    "        start_new_session=where == 'outside',\n"
    "    )\n"
    "    for where in ('member', 'outside')\n"
    "    for kind in ('stays', 'cleans')\n"
    "]\n"
    "sys.stdout.write(' '.join(str(kid.pid) for kid in kids) + '\\n')\n"
    "sys.stdout.flush()\n"
    "for kid in kids:\n"
    "    kid.wait()\n"
)
_READY = ("member-stays", "member-cleans", "outside-stays", "outside-cleans")


async def _graceful_tree(
    here: Path, results: dict[str, Any], kids: list[int], grace: float
) -> None:
    results["step"] = "start the tree"
    plan = await sdk.sandboxed_argv_async([sys.executable, "-c", _LEADER, str(here)])
    proc = await sdk.spawn_limited(plan, stdout=_PIPE)
    try:
        assert proc.stdout is not None
        kids.extend(int(pid) for pid in (await proc.stdout.readline()).split())
        results["step"] = "wait for every handler"
        await async_wait_until(
            lambda: all((here / name).exists() for name in _READY), timeout=default_timeout()
        )
        results["step"] = "stop the tree with a grace"
        try:
            await sdk.kill_and_reap(proc, tree=True, grace=grace)
        except TypeError as exc:
            pytest.fail(f"kill_and_reap(tree=True) takes no grace: {exc}")
        results["child_returncode"] = proc.returncode
        results["step"] = f"wait for {kids} to go"
        await async_wait_until(
            lambda: all(_gone(pid) for pid in kids), timeout=FALLBACK_TIMEOUT_SECS
        )
        results["kids_gone"] = True
    finally:
        if proc.returncode is None:
            await platform_compat.kill_and_reap(proc)
    results["step"] = "done"


@_REAL_CHILDREN
def test_a_real_tree_gets_sigterm_before_sigkill_and_keeps_no_member_running(
    monkeypatch, tmp_path
) -> None:
    """The leader ends on SIGTERM at once; the members that ignore it still end."""
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", _unsandboxed)
    results: dict[str, Any] = {"step": "not started"}
    kids: list[int] = []
    try:
        # The grace is how long the members that ignore SIGTERM are held; the ones that
        # clean up do it on the signal itself, well inside it.
        tree = _graceful_tree(tmp_path, results, kids, 3.0)
        asyncio.run(asyncio.wait_for(tree, default_timeout()))
    except asyncio.TimeoutError:
        pytest.fail(f"the graceful stop did not finish; stopped at: {results['step']}")
    finally:
        kill_leftovers(kids)
    assert results.get("kids_gone") is True, results
    assert results["child_returncode"] is not None, results
    if platform_compat.IS_POSIX:
        # SIGTERM reached a member and a descendant outside the group before any SIGKILL.
        assert (tmp_path / "member-cleans-cleaned").exists(), results
        assert (tmp_path / "outside-cleans-cleaned").exists(), results
