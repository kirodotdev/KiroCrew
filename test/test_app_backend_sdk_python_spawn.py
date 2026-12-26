"""``spawn_python``: this process's own interpreter on a pinned file (App Kit seam level 87).

What is pinned is what an app cannot check for itself: the name is published at its
level with no keyword that adds reach; the start is ``sys.executable -I -c`` on the
module's fixed bootstrap, then the file made absolute here, its SHA-256 and the
arguments, through ``sandbox.create_subprocess_limited`` with the checks and keywords
``spawn_limited`` uses, and no sandbox plan issued or redeemed; every refused argument
starts nothing; the environment defaults to ``minimal_env()``; and
``kill_and_reap(tree=True)`` takes the returned ``Process`` and still refuses one no
start of the SDK recorded. Real children show that only the pinned bytes run, with
``[script, *args]``, in the module registered as ``sys.modules['__main__']`` (a top-level
function and class pickle, a spawn-context process pool runs a function of the file, and a
traceback names the file), that ``-I`` keeps the file's folder out of the imports, that
the tree stop ends a grandchild outside the child's group, and that the child runs at this
process's own confinement: the same limits as ``create_subprocess_limited`` under each
profile and, on Linux, the same namespaces, cgroup and uid.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import inspect
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from spawn_test_helpers import kill_leftovers

from kiro_crew import platform_compat, sandbox
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import limited_spawn, python_spawn
from kiro_crew.testing.ids import UNALLOCATABLE_PID, unallocatable_pids
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, default_timeout

#: The seam level ``spawn_python`` is published at; it moves with the level at a rebase.
_LEVEL = 87

_PIPE = asyncio.subprocess.PIPE
_DEVNULL = asyncio.subprocess.DEVNULL
_STDOUT = asyncio.subprocess.STDOUT
_SCRIPT = os.path.abspath("job.py")
_DIGEST = hashlib.sha256(b"print('job')\n").hexdigest()
_ENV = {"PATH": "/usr/bin"}


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


class _Started:
    """What the recording start hands back: weakly referenceable, like a ``Process``."""

    pid = UNALLOCATABLE_PID


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[str, ...], dict[str, Any]]]:
    """Every start asked of ``create_subprocess_limited``; nothing is started."""
    calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    async def create(*argv: str, **kwargs: Any) -> _Started:
        calls.append((argv, kwargs))
        return _Started()

    monkeypatch.setattr(sandbox, "create_subprocess_limited", create)
    return calls


@pytest.fixture
def chokepoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both preparations answer ``(["wrapped", *argv], env, None)``, for a ``spawn_limited`` plan."""

    def prepare(argv: list[str], mode: str, **_kwargs: Any) -> tuple[Any, ...]:
        return ["wrapped", *argv], dict(_ENV), None

    async def prepare_async(argv: list[str], mode: str, **kwargs: Any) -> tuple[Any, ...]:
        return prepare(argv, mode, **kwargs)

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", prepare)
    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", prepare_async)


# ── the name and its level ──────────────────────────────────────────────────


def test_the_name_is_published_at_its_level() -> None:
    assert sdk._LAZY_EXPORTS["spawn_python"] == "python_spawn"
    assert sdk._EXPORT_LEVELS["spawn_python"] == _LEVEL
    assert "spawn_python" in sdk.__all__ and "spawn_python" in dir(sdk)
    assert sdk.spawn_python is python_spawn.spawn_python
    assert sdk.SDK_LEVEL >= _LEVEL
    # Its keywords belong to a new name, so none is a keyword the pin tool counts.
    for keyword in ("script", "args", "sha256", "env"):
        assert keyword not in sdk._KEYWORD_LEVELS


def test_the_signature_carries_no_knob_that_adds_reach() -> None:
    assert inspect.iscoroutinefunction(sdk.spawn_python)
    params = inspect.signature(sdk.spawn_python).parameters
    assert list(params) == [
        "script",
        "args",
        "sha256",
        "env",
        "profile",
        "stdin",
        "stdout",
        "stderr",
        "cwd",
        "start_new_session",
    ]
    positional = [name for name, p in params.items() if p.kind is p.POSITIONAL_OR_KEYWORD]
    assert positional == ["script", "args"]
    assert all(params[name].kind is inspect.Parameter.KEYWORD_ONLY for name in list(params)[2:])
    assert params["sha256"].default is inspect.Parameter.empty
    assert params["env"].default is None
    assert params["profile"].default == sandbox.RLIMIT_PROFILE_TOOL
    assert params["stdin"].default == _DEVNULL
    assert params["stdout"].default is None and params["stderr"].default is None
    assert params["cwd"].default is None
    assert params["start_new_session"].default is True


# ── what a start asks for ───────────────────────────────────────────────────


@pytest.mark.parametrize("profile", [sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD])
def test_the_start_is_this_interpreter_isolated_on_the_fixed_bootstrap(
    chokepoint, created, monkeypatch, tmp_path, profile
) -> None:
    plan = _run(sdk.sandboxed_argv_async(["tool"]))
    _run(sdk.spawn_limited(plan, profile=profile, stdout=_PIPE, stderr=_STDOUT))
    [(_limited_argv, limited_kwargs)] = created
    created.clear()

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("spawn_python issued or redeemed a sandbox plan")

    monkeypatch.setattr(limited_spawn, "issue_sandboxed_plan", refuse)
    monkeypatch.setattr(limited_spawn, "redeem_sandboxed_plan", refuse)
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: "s-started")
    env = {"LANG": "C.UTF-8"}
    script = tmp_path / "job.py"
    proc = _run(
        sdk.spawn_python(
            script,
            ["--flag", "two words"],
            sha256=_DIGEST,
            env=env,
            profile=profile,
            stdout=_PIPE,
            stderr=_STDOUT,
        )
    )
    [(argv, kwargs)] = created
    # Everything after ``-c <code>`` is ``sys.argv``, so "--flag" is never an option.
    assert argv == (
        sys.executable,
        "-I",
        "-c",
        python_spawn._BOOTSTRAP,
        str(script),
        _DIGEST,
        "--flag",
        "two words",
    )
    assert kwargs["profile"] == profile
    assert kwargs["env"] == env and kwargs["env"] is not env

    def without_env(given: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in given.items() if key != "env"}

    assert without_env(kwargs) == without_env(limited_kwargs)
    assert limited_spawn._SPAWNED[proc] == "s-started"


@pytest.mark.parametrize("script", ["job.py", Path("job.py")], ids=["str", "path"])
def test_a_relative_script_is_made_absolute_in_this_process(
    created, monkeypatch, tmp_path, script
) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    monkeypatch.chdir(here)
    _run(sdk.spawn_python(script, [], sha256=_DIGEST, cwd=there))
    [(argv, kwargs)] = created
    # The child's working directory does not change which file is named.
    assert argv[4] == os.path.join(os.getcwd(), "job.py")
    assert kwargs["cwd"] == str(there)


def test_the_environment_defaults_to_minimal_env(created, monkeypatch) -> None:
    monkeypatch.setenv("SPAWN_PYTHON_PLANTED_VARIABLE", "planted")
    _run(sdk.spawn_python(_SCRIPT, [], sha256=_DIGEST))
    [(_argv, kwargs)] = created
    assert "SPAWN_PYTHON_PLANTED_VARIABLE" not in kwargs["env"]
    assert kwargs["env"] == sdk.minimal_env()


_REFUSALS: dict[str, tuple[dict[str, Any], type[Exception]]] = {
    "script-bytes": ({"script": b"job.py"}, TypeError),
    "script-int": ({"script": 1}, TypeError),
    "script-empty": ({"script": ""}, ValueError),
    "script-nul": ({"script": "job\x00.py"}, ValueError),
    "args-str": ({"args": "job"}, TypeError),
    "args-none": ({"args": None}, TypeError),
    "args-not-str": ({"args": [1]}, TypeError),
    "args-nul": ({"args": ["a\x00b"]}, ValueError),
    "sha256-short": ({"sha256": _DIGEST[:-1]}, ValueError),
    "sha256-upper": ({"sha256": _DIGEST.upper()}, ValueError),
    "sha256-bytes": ({"sha256": _DIGEST.encode()}, TypeError),
    "sha256-none": ({"sha256": None}, TypeError),
    "env-list": ({"env": [("A", "b")]}, TypeError),
    "env-not-str": ({"env": {"A": 1}}, TypeError),
    "env-empty-name": ({"env": {"": "b"}}, ValueError),
    "env-equals-name": ({"env": {"A=B": "c"}}, ValueError),
    "profile-none-name": ({"profile": "none"}, ValueError),
    "profile-session-host": ({"profile": "session_host"}, ValueError),
    "profile-extractor": ({"profile": "extractor"}, ValueError),
    "profile-not-str": ({"profile": None}, TypeError),
    "stdin-descriptor": ({"stdin": 0}, TypeError),
    "stdout-file": ({"stdout": sys.stderr}, TypeError),
    "stderr-descriptor": ({"stderr": 2}, TypeError),
    "cwd-int": ({"cwd": 1}, TypeError),
    "session-not-bool": ({"start_new_session": "yes"}, TypeError),
}


@pytest.mark.parametrize("change", list(_REFUSALS.values()), ids=list(_REFUSALS))
def test_every_refusal_starts_nothing(created, change) -> None:
    overrides, error = change
    call: dict[str, Any] = {"script": _SCRIPT, "args": [], "sha256": _DIGEST, **overrides}
    with pytest.raises(error):
        _run(sdk.spawn_python(call.pop("script"), call.pop("args"), **call))
    assert created == []


def test_an_interpreter_with_no_path_starts_nothing(created, monkeypatch) -> None:
    monkeypatch.setattr(sys, "executable", "")
    with pytest.raises(RuntimeError):
        _run(sdk.spawn_python(_SCRIPT, [], sha256=_DIGEST))
    assert created == []


# ── kill_and_reap(tree=True) ────────────────────────────────────────────────


class _Transport:
    """The two reads ``asyncio.subprocess.Process`` makes of its transport."""

    def get_pid(self) -> int:
        return UNALLOCATABLE_PID

    def get_returncode(self) -> int | None:
        return None


class _Protocol:
    stdin = stdout = stderr = None


def _process() -> asyncio.subprocess.Process:
    return asyncio.subprocess.Process(_Transport(), _Protocol(), None)  # type: ignore[arg-type]


def test_the_tree_stop_takes_a_python_spawn_child(monkeypatch) -> None:
    seen: list[tuple[Any, ...]] = []
    proc = _process()

    async def create(*_argv: str, **_kwargs: Any) -> asyncio.subprocess.Process:
        return proc

    _root, grandchild = unallocatable_pids(2)
    starts = {UNALLOCATABLE_PID: "s-root", grandchild: "s-grand"}
    monkeypatch.setattr(sandbox, "create_subprocess_limited", create)
    monkeypatch.setattr(platform_compat, "get_process_start_id", starts.get)
    assert _run(sdk.spawn_python(_SCRIPT, [], sha256=_DIGEST)) is proc

    def pinned(pid: int) -> list[tuple[int, str]]:
        seen.append(("read", pid))
        return [(grandchild, "s-grand")]

    def signal_pinned(pid: int, start: str, sig: int) -> None:
        seen.append(("signal", pid, start, sig))

    async def kill_and_reap(target: object, *, timeout: float | None = None) -> None:
        seen.append(("reap", target, timeout))

    def bare(*args: Any) -> bool:
        seen.append(("bare", args))
        return True

    async def bare_async(*args: Any) -> bool:
        return bare(*args)

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "pinned_descendants", pinned)
    monkeypatch.setattr(platform_compat, "_signal_pinned_pid", signal_pinned)
    monkeypatch.setattr(platform_compat, "kill_and_reap", kill_and_reap)
    for name in ("kill_pid", "kill_process_group", "kill_process_tree"):
        monkeypatch.setattr(platform_compat, name, bare)
    for name in ("kill_pid_async", "kill_process_tree_async"):
        monkeypatch.setattr(platform_compat, name, bare_async)
    # A Process no start of the SDK returned, one a bare create_subprocess_limited
    # could hand back, is still refused before anything is signalled.
    with pytest.raises(TypeError):
        _run(sdk.kill_and_reap(_process(), tree=True))
    assert seen == []
    _run(sdk.kill_and_reap(proc, timeout=FALLBACK_TIMEOUT_SECS, tree=True))
    assert seen == [
        ("read", UNALLOCATABLE_PID),
        ("signal", grandchild, "s-grand", platform_compat.SIGKILL),
        ("reap", proc, FALLBACK_TIMEOUT_SECS),
    ]


# ── the fixed parts, read from the source ───────────────────────────────────


def _module_tree() -> ast.Module:
    path = Path(python_spawn.__file__)
    return ast.parse(path.read_text(encoding="utf-8"), str(path))


def test_the_bootstrap_is_a_module_literal() -> None:
    [value] = [
        node.value
        for node in _module_tree().body
        if isinstance(node, ast.Assign)
        and [getattr(target, "id", None) for target in node.targets] == ["_BOOTSTRAP"]
    ]
    # One string constant: nothing is formatted or interpolated into it.
    assert isinstance(value, ast.Constant) and isinstance(value.value, str)
    program = ast.parse(python_spawn._BOOTSTRAP)
    nodes = list(ast.walk(program))
    assert not any(isinstance(node, (ast.JoinedStr, ast.FormattedValue)) for node in nodes)
    assert not any(isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) for node in nodes)
    calls = [node for node in nodes if isinstance(node, ast.Call)]
    assert not any(
        isinstance(call.func, ast.Attribute) and call.func.attr == "format" for call in calls
    )

    def named(name: str) -> list[ast.Call]:
        return [call for call in calls if isinstance(call.func, ast.Name) and call.func.id == name]

    # The file is opened once, and the buffer hashed is the one compiled.
    assert len(named("open")) == 1
    [digest] = [
        call
        for call in calls
        if isinstance(call.func, ast.Attribute)
        and call.func.attr == "sha256"
        and getattr(call.func.value, "id", None) == "hashlib"
    ]
    [compiled] = named("compile")
    assert [ast.unparse(arg) for arg in digest.args] == ["raw"]
    assert ast.unparse(compiled.args[0]) == "raw"
    [ran] = named("exec")
    assert ast.unparse(ran.args[0]) == "code"
    stores = [
        node.id
        for node in nodes
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == "raw"
    ]
    assert stores == ["raw"]
    # After the mismatch exit, the compiled buffer runs in a new module registered as
    # ``__main__`` first, with no spec, as ``python file.py`` has it.
    check, *tail = program.body[-8:]
    assert isinstance(check, ast.If) and ast.unparse(check.body[-1]) == "raise SystemExit(1)"
    assert [ast.unparse(statement) for statement in tail] == [
        "code = compile(raw, path, 'exec')",
        "main = types.ModuleType('__main__')",
        "main.__file__ = path",
        "main.__spec__ = None",
        "sys.modules['__main__'] = main",
        "sys.argv = [path] + sys.argv[3:]",
        "exec(code, main.__dict__)",
    ]


def test_the_head_of_the_start_is_fixed() -> None:
    """The pin behind the spawn audit's ``CALLER_CONFINEMENT_SPAWNS`` row."""
    tree = _module_tree()
    [function] = [
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "spawn_python"
    ]
    starts = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr
        in {"create_subprocess_limited", "create_subprocess_exec", "Popen", "run", "popen_limited"}
    ]
    [start] = starts
    assert start in list(ast.walk(function))
    assert ast.unparse(start.func) == "sandbox.create_subprocess_limited"
    assert [ast.unparse(arg) for arg in start.args] == [
        "sys.executable",
        "'-I'",
        "'-c'",
        "_BOOTSTRAP",
        "checked_script",
        "checked_sha256",
        "*checked_args",
    ]
    assert sorted(keyword.arg or "" for keyword in start.keywords) == sorted(
        [
            "profile",
            "env",
            "stdin",
            "stdout",
            "stderr",
            "cwd",
            "start_new_session",
            "creationflags",
        ]
    )
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not names & {"issue_sandboxed_plan", "redeem_sandboxed_plan", "wrap_argv"}


# ── real children ───────────────────────────────────────────────────────────


#: The same group as ``spawn_limited``'s real children, so the two files' interpreters
#: start one after another on one worker, never side by side.
_REAL_CHILDREN = pytest.mark.xdist_group(name="app_sdk_spawn_limited_real_children")

#: A module beside the probe, which ``-I`` keeps out of the child's imports.
_BESIDE = "spawn_python_beside_module"

#: Prints what the child is: its argv, name and file, whether the module beside it
#: imports, its open-file limit and, on Linux, its namespaces, cgroup and uid.
_PROBE = (
    "import json, os, sys\n"
    "try:\n"
    f"    import {_BESIDE}\n"
    "    beside = 'imported'\n"
    "except ImportError:\n"
    "    beside = 'isolated'\n"
    "row = {'argv': sys.argv, 'name': __name__, 'file': __file__,\n"
    "       'isolated': sys.flags.isolated, 'beside': beside}\n"
    "if os.name == 'posix':\n"
    "    import resource\n"
    "    row['nofile'] = list(resource.getrlimit(resource.RLIMIT_NOFILE))\n"
    "if sys.platform.startswith('linux'):\n"
    "    row['ns'] = {n: os.readlink('/proc/self/ns/' + n) for n in ('mnt', 'pid', 'net', 'user')}\n"
    "    with open('/proc/self/cgroup', encoding='utf-8') as fh:\n"
    "        row['cgroup'] = fh.read()\n"
    "    row['uid'] = os.getuid()\n"
    "print(json.dumps(row))\n"
)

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

#: Pickles a top-level function and a top-level class of its own, which works only in
#: the module registered as ``__main__``, prints what it found, then raises so that its
#: traceback shows the file name.
_MAIN = (
    "import json, pickle, sys\n"
    "\n"
    "\n"
    "def doubled(value):\n"
    "    return value * 2\n"
    "\n"
    "\n"
    "class Box:\n"
    "    pass\n"
    "\n"
    "\n"
    "main = sys.modules['__main__']\n"
    "function = pickle.loads(pickle.dumps(doubled))\n"
    "box = pickle.loads(pickle.dumps(Box()))\n"
    "row = {'name': __name__, 'file': main.__file__, 'argv0': sys.argv[0],\n"
    "       'registered': main.__dict__ is globals(), 'spec': main.__spec__,\n"
    "       'function': [function is doubled, function(21)], 'class': type(box) is Box}\n"
    "print(json.dumps(row), flush=True)\n"
    "raise LookupError('the end of the probe')\n"
)

#: Sends a top-level function of its own to a one-worker spawn-context process pool,
#: whose worker runs the file again by its path; ``sys.argv[1]`` bounds the wait.
_POOL = (
    "import json, multiprocessing, sys\n"
    "from concurrent.futures import ProcessPoolExecutor\n"
    "\n"
    "\n"
    "def doubled(value):\n"
    "    return [value * 2, __name__]\n"
    "\n"
    "\n"
    'if __name__ == "__main__":\n'
    "    spawn = multiprocessing.get_context('spawn')\n"
    "    with ProcessPoolExecutor(max_workers=1, mp_context=spawn) as pool:\n"
    "        print(json.dumps(pool.submit(doubled, 21).result(timeout=float(sys.argv[1]))))\n"
)

_NOFILE = [
    sys.executable,
    "-c",
    "import json, resource; print(json.dumps(list(resource.getrlimit(resource.RLIMIT_NOFILE))))",
]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _own_linux_row() -> dict[str, Any]:
    with open("/proc/self/cgroup", encoding="utf-8") as fh:
        cgroup = fh.read()
    names = ("mnt", "pid", "net", "user")
    return {
        "ns": {name: os.readlink(f"/proc/self/ns/{name}") for name in names},
        "cgroup": cgroup,
        "uid": os.getuid(),
    }


def _gone(pid: int) -> bool:
    return not platform_compat.pid_exists(pid) or platform_compat.pid_is_zombie(pid)


async def _communicate(proc: asyncio.subprocess.Process) -> tuple[bytes, bytes]:
    try:
        out, err = await proc.communicate()
    finally:
        if proc.returncode is None:
            await platform_compat.kill_and_reap(proc)
    return out or b"", err or b""


async def _real_children(folder: Path, results: dict[str, Any], grandchildren: list[int]) -> None:
    probe = folder / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")
    (folder / f"{_BESIDE}.py").write_text("VALUE = 1\n", encoding="utf-8")
    for profile in (sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD):
        results["step"] = f"run the pinned probe under {profile}"
        proc = await sdk.spawn_python(
            probe,
            ["one", "two words"],
            sha256=_sha256(probe),
            profile=profile,
            stdout=_PIPE,
            cwd=folder,
        )
        out, _err = await _communicate(proc)
        row = json.loads(out)
        if platform_compat.IS_POSIX:
            direct = await sandbox.create_subprocess_limited(
                *_NOFILE, profile=profile, stdin=_DEVNULL, stdout=_PIPE
            )
            row["direct_nofile"] = json.loads((await _communicate(direct))[0])
        results.setdefault("probe", {})[profile] = row

    results["step"] = "run a file rewritten after its hash"
    rewritten, marker = folder / "rewritten.py", folder / "rewritten.ran"
    rewritten.write_text("print('pinned')\n", encoding="utf-8")
    digest = _sha256(rewritten)
    rewritten.write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    proc = await sdk.spawn_python(rewritten, [], sha256=digest, stdout=_PIPE, stderr=_PIPE)
    out, err = await _communicate(proc)
    results["rewritten"] = (proc.returncode, out, err.decode("utf-8", "replace"), marker.is_file())

    results["step"] = "start the tree"
    parent = folder / "parent.py"
    parent.write_text(_PARENT, encoding="utf-8")
    proc = await sdk.spawn_python(parent, [], sha256=_sha256(parent), stdout=_PIPE)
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
    results["step"] = "done"


async def _main_module_children(folder: Path, results: dict[str, Any]) -> None:
    probes = (("main", _MAIN, []), ("pool", _POOL, [str(default_timeout() / 2)]))
    for name, source, args in probes:
        results["step"] = f"run the pinned {name} probe"
        script = folder / f"{name}.py"
        script.write_text(source, encoding="utf-8")
        proc = await sdk.spawn_python(
            script, args, sha256=_sha256(script), stdout=_PIPE, stderr=_PIPE
        )
        out, err = await _communicate(proc)
        results[name] = (
            proc.returncode,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )
    results["step"] = "done"


@_REAL_CHILDREN
def test_real_children_run_only_pinned_bytes_and_end_their_tree(tmp_path) -> None:
    """Every real child of this module, started by one test in order, under one ceiling."""
    results: dict[str, Any] = {"step": "not started"}
    grandchildren: list[int] = []
    try:
        asyncio.run(
            asyncio.wait_for(_real_children(tmp_path, results, grandchildren), default_timeout())
        )
    except asyncio.TimeoutError:
        pytest.fail(f"the real children did not finish; stopped at: {results['step']}")
    finally:
        kill_leftovers(grandchildren)
    probe = str(tmp_path / "probe.py")
    assert set(results["probe"]) == {sandbox.RLIMIT_PROFILE_TOOL, sandbox.RLIMIT_PROFILE_BUILD}
    own = _own_linux_row() if platform_compat.IS_LINUX else {}
    for profile, row in results["probe"].items():
        assert row["argv"] == [probe, "one", "two words"], (profile, row)
        assert (row["name"], row["file"]) == ("__main__", probe), (profile, row)
        # ``-I``: the probe's own folder, its working directory too, is not on the path.
        assert (row["isolated"], row["beside"]) == (1, "isolated"), (profile, row)
        if platform_compat.IS_POSIX:
            # The gateway's own limited spawn under the same profile is the reference.
            assert row["nofile"] and row["nofile"] == row["direct_nofile"], (profile, row)
        if platform_compat.IS_LINUX:
            # This process's own confinement: nothing entered, nothing left.
            assert {key: row[key] for key in own} == own, (profile, row)
    returncode, out, err, ran = results["rewritten"]
    assert (returncode, out, ran) == (1, b"", False), results["rewritten"]
    [line] = err.splitlines()
    assert "does not match its sha256" in line and "nothing of it ran" in line, err
    # A descendant in a session (a process group on Windows) of its own is ended too.
    assert results.get("grandchild_gone") is True, results
    assert results["child_returncode"] is not None, results


@_REAL_CHILDREN
def test_real_children_run_in_the_registered_main_module(tmp_path) -> None:
    """A pinned file runs in ``sys.modules['__main__']``, as pickle and spawn need it."""
    results: dict[str, Any] = {"step": "not started"}
    try:
        asyncio.run(asyncio.wait_for(_main_module_children(tmp_path, results), default_timeout()))
    except asyncio.TimeoutError:
        pytest.fail(f"the real children did not finish; stopped at: {results['step']}")
    main = str(tmp_path / "main.py")
    returncode, out, err = results["main"]
    assert json.loads(out or "null") == {
        "name": "__main__",
        "file": main,
        "argv0": main,
        "registered": True,
        "spec": None,
        "function": [True, 42],
        "class": True,
    }, results["main"]
    # The probe ends on an exception, and its traceback names the pinned file.
    assert returncode == 1 and f'File "{main}"' in err and "LookupError" in err, results["main"]
    returncode, out, err = results["pool"]
    # The spawn worker ran the file again by its path, under multiprocessing's name for it.
    assert (returncode, json.loads(out or "null")) == (0, [42, "__mp_main__"]), results["pool"]
