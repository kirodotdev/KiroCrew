"""An inherited SIGTERM ignore stops at Kiro Crew's entry points and survives its restarts.

One driver interpreter serves every case: it forks a fresh child per scenario,
and each child starts with SIGINT, SIGTERM and SIGHUP ignored, as
``trap '' INT TERM HUP`` or ``nohup ... &`` hands them over, so the pytest
worker's own dispositions are never touched. An inherited ignore survives an
``execve`` (POSIX), so each scenario reads the disposition a freshly exec'd
interpreter sees through ``signal.getsignal``, not a mask from ``ps``: macOS
``ps`` compiles its ignore-mask keyword out (``sigignore``/``ignored`` sit under
``#if FIXME``) and reports no ignore mask at all, and ``bash``'s ``trap -p``
printed nothing for the inherited ignores on the macOS runners. CPython claims
SIGINT only when its inherited disposition is ``SIG_DFL`` and never touches
SIGTERM or SIGHUP, so a fresh interpreter preserves every inherited ignore.
"""

from __future__ import annotations

import ast
import json
import platform
import signal
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew import inherited_signal_ignores as module
from kiro_crew import platform_compat
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX signal inheritance"),
    pytest.mark.xdist_group("inherited_signal_ignores"),
]

_REPO = Path(__file__).resolve().parents[1]

#: The ``read`` syscall number, which ``/proc/<pid>/task/<tid>/syscall`` names first.
#: Empty where the scenario cannot run (no ``/proc`` task view, or an unknown
#: architecture), which both the driver and the test's skip read.
_READ_SYSCALL = (
    {"x86_64": "0", "aarch64": "63"}.get(platform.machine(), "")
    if Path("/proc/self/task").is_dir()
    else ""
)

#: Seconds a forked scenario may run before its alarm ends it, so one that
#: blocks fails by name instead of holding the module fixture.
_SCENARIO_BOUND_SECS = 30

#: Runs every scenario in a forked child that starts with the three signals
#: ignored, and prints ``{scenario: result}``. A child reports by printing one
#: JSON line, and a child that exec'd reports through what it exec'd into.
_DRIVER = r'''
import json, os, signal, subprocess, sys, threading, time

NAMES = ("SIGINT", "SIGTERM", "SIGHUP")
READ_SYSCALL = sys.argv[1]
BOUND_SECS = int(sys.argv[2])

def ignored():
    return [n for n in NAMES if signal.getsignal(getattr(signal, n)) is signal.SIG_IGN]

# A fresh interpreter that prints, as a JSON list, which of the three signals it
# inherited as SIG_IGN. An inherited ignore survives execve and CPython preserves
# it, so this reports the real post-exec disposition without a mask from ps.
REPORT = (
    "import signal, json; "
    "print(json.dumps([n for n in ('SIGINT', 'SIGTERM', 'SIGHUP') "
    "if signal.getsignal(getattr(signal, n)) is signal.SIG_IGN]))"
)

def child_ignored():
    out = subprocess.run(
        [sys.executable, "-c", REPORT], capture_output=True, text=True
    ).stdout
    return json.loads(out.splitlines()[-1])

def child_ends_on_sigterm():
    child = subprocess.Popen(["sleep", "60"])
    try:
        child.send_signal(signal.SIGTERM)
        return child.wait(timeout=30)
    finally:
        child.kill()
        child.wait()

def say(value):
    print(json.dumps(value), flush=True)

#: The successor of a restart reports what it inherited, then survives a hangup
#: and a SIGTERM sent to itself: a disposition that was not SIG_IGN would end it.
SUCCESSOR = (
    REPORT + "; import os; "
    "os.kill(os.getpid(), signal.SIGHUP); os.kill(os.getpid(), signal.SIGTERM); "
    "print('survived')"
)

def scenario_baseline():
    say({"child": child_ignored()})

def scenario_release():
    changed = [signal.Signals(n).name for n in release_inherited_ignores()]
    say({"changed": changed, "child": child_ignored()})

def scenario_survives_its_own_signals():
    release_inherited_ignores()
    for name in NAMES:
        os.kill(os.getpid(), getattr(signal, name))
    say({"alive": True})

def scenario_child_ends_on_sigterm():
    release_inherited_ignores()
    say({"rc": child_ends_on_sigterm()})

def scenario_blocking_read():
    release_inherited_ignores()
    read_end, write_end = os.pipe()
    syscall = f"/proc/{os.getpid()}/task/{threading.get_native_id()}/syscall"

    def in_read():
        with open(syscall) as handle:
            return handle.read().split()[:2] == [READ_SYSCALL, hex(read_end)]

    def interrupt():
        entered = False
        try:
            deadline = time.monotonic() + 20
            while not in_read() and time.monotonic() < deadline:
                time.sleep(0.01)
            entered = in_read()
            os.kill(os.getpid(), signal.SIGTERM)
        finally:
            os.write(write_end, b"x" if entered else b"-")

    threading.Thread(target=interrupt, daemon=True).start()
    say({"read": os.read(read_end, 1).decode()})

def scenario_existing_handler():
    def mine(_signum, _frame):
        pass

    signal.signal(signal.SIGTERM, mine)
    changed = release_inherited_ignores()
    say({"changed": list(changed), "term_is_mine": signal.getsignal(signal.SIGTERM) is mine})

def scenario_off_main_thread():
    result = {}
    thread = threading.Thread(target=lambda: result.update(changed=release_inherited_ignores()))
    thread.start()
    thread.join()
    say({"changed": list(result["changed"]), "ignored": ignored()})

def _failed_exec_under_keep():
    seen = {}
    try:
        with kept_across_exec() as restored:
            seen["restored"] = len(restored)
            seen["inside"] = ignored()
            raise OSError("the exec did not happen")
    except OSError:
        pass
    return seen

def scenario_keep_after_release():
    release_inherited_ignores()
    seen = _failed_exec_under_keep()
    seen["after_is_noop"] = signal.getsignal(signal.SIGTERM) is _ignore
    say(seen)

def scenario_keep_after_a_later_handler():
    """asyncio and the gateway install their own SIGTERM handler after the release."""
    release_inherited_ignores()

    def later(_signum, _frame):
        pass

    signal.signal(signal.SIGTERM, later)
    seen = _failed_exec_under_keep()
    seen["after_is_later"] = signal.getsignal(signal.SIGTERM) is later
    say(seen)

def scenario_keep_without_release():
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    say(_failed_exec_under_keep())

def scenario_launcher_restart():
    release_inherited_ignores()
    signal.signal(signal.SIGTERM, lambda _s, _f: None)  # the gateway's own handler
    reexec_launcher(sys.executable, ["-c", SUCCESSOR])

def scenario_module_restart():
    release_inherited_ignores()
    signal.signal(signal.SIGTERM, lambda _s, _f: None)
    seen = {}

    def fake_execv(path, argv):
        seen["ignored_at_exec"] = ignored()
        raise OSError("no exec here")

    os.execv = fake_execv
    try:
        reexec_python_module("kiro_crew", ["gateway"])
    except OSError:
        pass
    seen["after"] = ignored()
    say(seen)

SCENARIOS = {name[len("scenario_"):]: fn for name, fn in globals().items() if name.startswith("scenario_")}

results = {}
for name, run in SCENARIOS.items():
    if name == "blocking_read" and not READ_SYSCALL:
        continue
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(read_end)
            os.dup2(write_end, 1)
            for n in NAMES:
                signal.signal(getattr(signal, n), signal.SIG_IGN)
            signal.alarm(BOUND_SECS)
            run()
        except BaseException as exc:
            print(json.dumps({"error": repr(exc)}), flush=True)
        finally:
            os._exit(0)
    os.close(write_end)
    with os.fdopen(read_end) as reader:
        lines = reader.read().splitlines()
    os.waitpid(pid, 0)
    results[name] = lines
print(json.dumps(results))
'''

_PRELUDE = (
    "from kiro_crew.inherited_signal_ignores import _ignore, kept_across_exec, release_inherited_ignores\n"
    "from kiro_crew.platform_compat_runtime import reexec_launcher, reexec_python_module\n"
)


@pytest.fixture(scope="module")
def scenarios() -> dict[str, list[str]]:
    with unblocked_signals():
        proc = subprocess.run(
            [sys.executable, "-c", _PRELUDE + _DRIVER, _READ_SYSCALL, str(_SCENARIO_BOUND_SECS)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            cwd=_REPO,
        )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _result(scenarios: dict[str, list[str]], name: str) -> dict:
    lines = scenarios[name]
    assert lines, f"scenario {name} printed nothing"
    return json.loads(lines[-1])


def test_without_the_release_a_child_inherits_every_ignore(scenarios) -> None:
    """The baseline the release exists for: the ignore reaches the child."""
    assert _result(scenarios, "baseline") == {"child": ["SIGINT", "SIGTERM", "SIGHUP"]}


def test_after_the_release_a_child_gets_sigterm_and_keeps_the_hangup_and_interrupt_ignores(
    scenarios,
) -> None:
    assert _result(scenarios, "release") == {"changed": ["SIGTERM"], "child": ["SIGINT", "SIGHUP"]}


def test_the_released_process_still_takes_no_action_on_any_of_the_signals(scenarios) -> None:
    assert _result(scenarios, "survives_its_own_signals") == {"alive": True}


def test_a_child_started_after_the_release_ends_on_sigterm(scenarios) -> None:
    assert _result(scenarios, "child_ends_on_sigterm") == {"rc": -15}


@pytest.mark.skipif(not _READ_SYSCALL, reason="needs Linux /proc")
def test_a_blocking_read_completes_across_a_handled_sigterm(scenarios) -> None:
    """PEP 475: a read the no-op handler interrupts is retried, not failed."""
    assert _result(scenarios, "blocking_read") == {"read": "x"}


def test_a_handler_already_in_place_is_left_alone(scenarios) -> None:
    assert _result(scenarios, "existing_handler") == {"changed": [], "term_is_mine": True}


def test_off_the_main_thread_nothing_changes(scenarios) -> None:
    assert _result(scenarios, "off_main_thread") == {
        "changed": [],
        "ignored": ["SIGINT", "SIGTERM", "SIGHUP"],
    }


def test_kept_across_exec_puts_the_ignore_back_and_the_handler_again_after_a_failed_exec(
    scenarios,
) -> None:
    assert _result(scenarios, "keep_after_release") == {
        "restored": 1,
        "inside": ["SIGINT", "SIGTERM", "SIGHUP"],
        "after_is_noop": True,
    }


def test_kept_across_exec_restores_the_ignore_over_a_handler_installed_after_the_release(
    scenarios,
) -> None:
    assert _result(scenarios, "keep_after_a_later_handler") == {
        "restored": 1,
        "inside": ["SIGINT", "SIGTERM", "SIGHUP"],
        "after_is_later": True,
    }


def test_kept_across_exec_leaves_a_process_that_released_nothing_alone(scenarios) -> None:
    assert _result(scenarios, "keep_without_release") == {
        "restored": 0,
        "inside": ["SIGINT", "SIGHUP"],
    }


def test_a_launcher_restart_keeps_every_inherited_ignore_and_survives_the_hangup(scenarios) -> None:
    """A real exec, after the gateway installed its own SIGTERM handler."""
    lines = scenarios["launcher_restart"]
    assert lines[-1] == "survived", lines
    assert json.loads(lines[0]) == ["SIGINT", "SIGTERM", "SIGHUP"], lines


def test_a_module_restart_execs_with_the_ignore_back_and_releases_it_again_when_the_exec_fails(
    scenarios,
) -> None:
    assert _result(scenarios, "module_restart") == {
        "ignored_at_exec": ["SIGINT", "SIGTERM", "SIGHUP"],
        "after": ["SIGINT", "SIGHUP"],
    }


def test_in_this_process_a_release_and_a_kept_exec_restore_the_handler_they_found(
    monkeypatch,
) -> None:
    """The helper's own lines, run in the worker against a stand-in ``signal`` so no disposition changes."""
    term = signal.SIGTERM
    dispositions: dict[int, object] = {term: signal.SIG_IGN}

    def fake_signal(number, handler):
        previous = dispositions.get(number)
        dispositions[number] = handler
        return previous

    fake_module = types.SimpleNamespace(
        SIG_IGN=signal.SIG_IGN, SIGTERM=term, getsignal=dispositions.get, signal=fake_signal
    )
    monkeypatch.setattr(module, "signal", fake_module)
    monkeypatch.setattr(module, "_can_set_handlers", lambda: True)
    monkeypatch.setattr(module, "_released", set())

    assert module.release_inherited_ignores() == (term,)
    assert dispositions[term] is module._ignore
    assert module.release_inherited_ignores() == ()

    with pytest.raises(OSError):
        with module.kept_across_exec() as restored:
            assert restored == (term,)
            assert dispositions[term] is signal.SIG_IGN
            raise OSError("the exec did not happen")
    assert dispositions[term] is module._ignore

    dispositions[term] = None  # a handler installed from C reads back as None
    with module.kept_across_exec():
        pass
    assert dispositions[term] is module._ignore
    assert module._ignore(term, None) is None


def test_off_posix_nothing_is_released_or_kept(monkeypatch) -> None:
    monkeypatch.setattr(module, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(module, "_released", {signal.SIGTERM})
    assert module._can_set_handlers() is False
    assert module.release_inherited_ignores() == ()
    with module.kept_across_exec() as restored:
        assert restored == ()


#: Every process entry Kiro Crew starts children from, as ``(path, function)``.
#: ``None`` is the module's ``if __name__ == "__main__":`` block.
_ENTRY_POINTS = (
    ("src/kiro_crew/_bootstrap.py", "main"),
    ("src/kiro_crew/__main__.py", None),
    ("src/kiro_crew/mcp_gateway/gatewayd.py", "main"),
    ("src/kiro_crew/mcp_gateway/stub.py", "main"),
)


def _console_script_targets() -> set[tuple[str, str]]:
    """Each ``module:function`` the package installs as a console script."""
    import configparser
    import tomllib

    targets = set()
    parser = configparser.ConfigParser()
    parser.read(_REPO / "setup.cfg", encoding="utf-8")
    for line in parser.get("options.entry_points", "console_scripts", fallback="").splitlines():
        if "=" in line:
            targets.add(line.split("=", 1)[1].strip())
    project = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    targets.update(project.get("project", {}).get("scripts", {}).values())
    return {(t.split(":")[0], t.split(":")[1]) for t in targets}


def _entry_body(path: str, function: str | None) -> list[ast.stmt]:
    tree = ast.parse((_REPO / path).read_text(encoding="utf-8"))
    for node in tree.body:
        if function is None and isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            return node.body
        if isinstance(node, ast.FunctionDef) and node.name == function:
            return node.body
    raise AssertionError(f"{path}: entry {function or '__main__ block'} not found")


def _first_call(body: list[ast.stmt]) -> str:
    """The name of the first function the entry body calls."""
    for stmt in body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue  # docstring
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                func = node.func
                return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return ""


def test_every_console_script_is_a_listed_entry_point() -> None:
    listed = {
        (path.removeprefix("src/").removesuffix(".py").replace("/", "."), function)
        for path, function in _ENTRY_POINTS
        if function is not None
    }
    assert _console_script_targets() <= listed, _console_script_targets() - listed


@pytest.mark.parametrize(("path", "function"), _ENTRY_POINTS, ids=lambda v: str(v))
def test_each_entry_point_releases_ignores_before_anything_else(
    path: str, function: str | None
) -> None:
    assert _first_call(_entry_body(path, function)) == "release_inherited_ignores"


#: Each ``os.exec*`` that restarts Kiro Crew in place, as ``path::function``. Each
#: must sit inside ``with kept_across_exec():``.
_RESTART_EXECS = frozenset(
    {
        "src/kiro_crew/platform_compat_runtime.py::reexec_launcher",
        "src/kiro_crew/platform_compat_runtime.py::reexec_python_module",
        # The first interpreter under a legacy POSIX locale, restarting in UTF-8 mode.
        "src/kiro_crew/_bootstrap.py::reexec_in_utf8_mode",
        # A relayed MCP server re-running as its light waiter, which boots it again.
        "src/kiro_crew/mcp_listing_relay.py::wait_lightly",
        # The same, from the package's __init__ once it relayed the list itself.
        "src/kiro_crew/mcp_relay_first.py::_answer_and_wait",
        "src/kiro_crew/service/live_target.py::maybe_reexec",
        "src/kiro_crew/pod/runtime_boot.py::exec_in_pod",
        "src/kiro_crew/pod/runtime_boot.py::_boot_unguarded",
    }
)

#: Each ``os.exec*`` that hands the process to another program, which then gets the
#: dispositions a child would, with the reason it is not a restart.
_HANDOVER_EXECS = {
    "src/kiro_crew/_process_group_supervisor.py::_ps_group_members": "a forked child becomes ps",
    "src/kiro_crew/_process_group_supervisor.py::main": "the forked child becomes the supervised program",
    "src/kiro_crew/_spawn_exec_shim.py::main": "a spawn shim becoming the program its parent started",
    "src/kiro_crew/_spawn_exec_shim.py::_start_group_anchor": "a group anchor becomes sh, reading a pipe",
    "src/kiro_crew/apps/deps_boot.py::main": "a native app executable its parent started",
    "src/kiro_crew/cli_server_service.py::_logs_cmd": "kirocrew logs becomes journalctl, sudo or tail",
    "src/kiro_crew/kas_env_shim.py::main": "a launch shim becoming the agent engine",
    "src/kiro_crew/managed_env/mint_and_attach.py::main": "becomes the credential plugin it attaches",
    "src/kiro_crew/mcp_gateway/stub_fallback.py::fallback_exec": "the stub becomes the MCP server it fronts",
    "src/kiro_crew/kirocrew_server/sandboxes/lease_deepseek.py::main": "becomes a lease's harness",
    "src/kiro_crew/kirocrew_server/sandboxes/lease_kas_engine.py::main": "becomes a lease's engine",
    "src/kiro_crew/sandbox_launcher_parts/exec_lockdown.py::exec_agent": "the sandbox launcher becomes the agent",
}

_EXEC_NAMES = frozenset(
    {"execv", "execve", "execvp", "execvpe", "execl", "execle", "execlp", "execlpe"}
)


def _is_os_exec(node: ast.AST) -> bool:
    """A reference to an ``os.exec*`` function: a call, a default argument or an alias."""
    if isinstance(node, ast.Attribute):
        return (
            node.attr in _EXEC_NAMES and isinstance(node.value, ast.Name) and node.value.id == "os"
        )
    if isinstance(node, ast.ImportFrom):
        return node.module == "os" and any(alias.name in _EXEC_NAMES for alias in node.names)
    return False


def _is_kept_across_exec(item: ast.withitem) -> bool:
    call = item.context_expr
    if not isinstance(call, ast.Call):
        return False
    func = call.func
    return (
        func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    ) == "kept_across_exec"


def _exec_sites(tree: ast.AST) -> list[tuple[str, int, bool]]:
    """Each ``os.exec*`` reference as ``(enclosing function, line, inside kept_across_exec)``."""
    sites: list[tuple[str, int, bool]] = []

    def visit(node: ast.AST, function: str, kept: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(child, child.name, False)
                continue
            inner = kept or (
                isinstance(child, ast.With) and any(_is_kept_across_exec(i) for i in child.items)
            )
            if _is_os_exec(child):
                sites.append((function, child.lineno, kept))
            visit(child, function, inner)

    visit(tree, "<module>", False)
    return sites


def _product_exec_sites() -> dict[str, list[tuple[int, bool]]]:
    found: dict[str, list[tuple[int, bool]]] = {}
    root = _REPO / "src" / "kiro_crew"
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(_REPO).as_posix()
        if "/apps/builtins/" in rel or "/tests/" in rel:
            continue
        source = path.read_text(encoding="utf-8")
        if "os.exec" not in source and "from os import" not in source:
            continue
        for function, line, kept in _exec_sites(ast.parse(source)):
            found.setdefault(f"{rel}::{function}", []).append((line, kept))
    return found


def test_every_product_exec_is_a_listed_restart_or_handover() -> None:
    found = _product_exec_sites()
    unlisted = sorted(set(found) - _RESTART_EXECS - set(_HANDOVER_EXECS))
    assert not unlisted, f"classify each new os.exec* as a restart or a handover: {unlisted}"
    stale = sorted((_RESTART_EXECS | set(_HANDOVER_EXECS)) - set(found))
    assert not stale, f"listed exec sites that no longer exist: {stale}"


def test_every_restart_exec_runs_inside_kept_across_exec() -> None:
    found = _product_exec_sites()
    bare = sorted(
        f"{key}:{line}" for key in _RESTART_EXECS for line, kept in found.get(key, []) if not kept
    )
    assert not bare, f"wrap these restart execs in `with kept_across_exec():` {bare}"


def test_the_exec_scan_reads_each_shape() -> None:
    tree = ast.parse(textwrap.dedent("""
            def kept():
                with kept_across_exec():
                    os.execv(a, b)

            def nested():
                try:
                    with inherited_signal_ignores.kept_across_exec():
                        if x:
                            os.execve(a, b, c)
                except OSError:
                    pass

            def bare():
                os.execvp(a, b)

            def other_context():
                with open(p):
                    os.execv(a, b)

            def not_os():
                shell.execv(a, b)

            def default_argument(run=os.execvpe):
                run(a, b, c)

            def imported():
                from os import execv as replace
                replace(a, b)
            """))
    assert [(f, k) for f, _line, k in _exec_sites(tree)] == [
        ("kept", True),
        ("nested", True),
        ("bare", False),
        ("other_context", False),
        ("default_argument", False),
        ("imported", False),
    ]
