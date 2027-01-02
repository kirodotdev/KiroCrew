"""A test that interrupts a child it spawned spawns it inside ``unblocked_signals()``.

A child keeps an ignored SIGINT, SIGTERM or SIGHUP across exec. A suite started as
a shell background job (``cmd &``) has SIGINT ignored in every worker, and one
started under ``nohup`` has SIGHUP ignored, so a child spawned with a bare
``Popen`` never takes the interrupt the test sends it: the test times out on a
local run and stays green on CI, where the steps run in the foreground.
``spawn_test_helpers.unblocked_signals()`` hands the child the dispositions a
terminal would.

This scans every test module that sends SIGINT, SIGTERM or SIGHUP (``send_signal``,
``os.kill``, ``os.killpg``, ``terminate``). In such a module each spawn
(``Popen``, ``create_subprocess_exec``/``_shell``) sits inside a
``with unblocked_signals():`` block, or its enclosing function is listed below with
the reason no verdict depends on that child taking the signal.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterator

import file_facts
import pytest
from facade_mirror_scan import words_naming
from source_corpus import repo_root, texts_with

pytestmark = pytest.mark.xdist_group(name="tree_scan_interrupted_children_spawn_unblocked")

#: The signals an inherited ignore can swallow; SIGKILL and signal 0 are never caught.
_CATCHABLE = frozenset({"SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"})
_SPAWNS = frozenset({"Popen", "create_subprocess_exec", "create_subprocess_shell"})
#: One of these is in every module that sends a signal; ``kill`` may be imported under a name.
_SIGNAL_CALLS = (
    "send_signal",
    "terminate",
    *words_naming("os.kill")[-1],
    *words_naming("os.killpg")[-1],
)
#: POSIX numbers a test writes as a bare literal (``os.killpg(pid, 9)``); fixed by
#: POSIX, so read without the host's ``signal`` module.
_NUMBERED = {1: "SIGHUP", 2: "SIGINT", 3: "SIGQUIT", 9: "SIGKILL", 15: "SIGTERM"}
_HELPER = "unblocked_signals"

#: Spawns outside the helper, in a module that sends a catchable signal, whose
#: child no verdict needs to take it. Keyed ``<path>::<enclosing function>``.
_SPAWNS_THAT_NEED_NO_UNBLOCK = {
    "test/installer_test_helpers.py::run_bounded": (
        "terminate() is the teardown of run_bounded; the bounded wait and the group kill decide"
    ),
    "test/test_darwin_native_provider_reap.py::native": "the sibling runtime is never signalled",
    "test/test_installer_distro.py::test_the_session_listing_names_a_process_still_in_the_session": (
        "the sleeper only ends with SIGKILL"
    ),
    "test/test_installer_distro.py::test_a_sigkill_during_the_restore_delete_still_leaves_the_previous_venv": (
        "the shell only ends with SIGKILL"
    ),
    "test/test_mcp_apps_call_endpoint.py::_spawn_pooled_server": "terminate() only stops the server at teardown",
    "test/test_mcp_apps_e2e.py::_spawn_live_server": "terminate() only stops the server at teardown",
    "test/test_push_guard_squash.py::TestPushGuardSquashMessage.test_signing_reads_the_callers_terminal": (
        "the guard is never signalled; only SIGKILL on a timeout"
    ),
    "test/test_sprites_session.py::FakeSprites.exec": "SIGTERM only stops leftover guest workers in a finally",
    "test/test_sprites_session.py::test_the_terminal_bridge_carries_a_tty_session_and_resize": (
        "the bridge only gets SIGWINCH and a final kill()"
    ),
    "test/test_ssh_one_shot_proxy_reap.py::test_the_leader_exits_with_ssh_s_own_status": (
        "the leader exits by itself; only a teardown kill"
    ),
}


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _signal_named(node: ast.AST) -> str | None:
    """The signal a literal argument names, or None when it is not a literal signal."""
    if isinstance(node, (ast.Attribute, ast.Name)) and _name(node).startswith("SIG"):
        return _name(node)
    if (
        isinstance(node, ast.Call)
        and _name(node.func) == "getattr"
        and len(node.args) == 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        return node.args[1].value
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return _NUMBERED.get(node.value, str(node.value))
    return None


def _is_os_kill(func: ast.AST, os_names: frozenset[str]) -> bool:
    """``os.kill``/``os.killpg``, or the bare name a ``from os import kill`` bound."""
    if isinstance(func, ast.Attribute):
        return func.attr in ("kill", "killpg") and _name(func.value) == "os"
    return isinstance(func, ast.Name) and func.id in os_names


def _sends_catchable(call: ast.Call, os_names: frozenset[str] = frozenset()) -> bool:
    """Whether *call* may hand a child SIGINT, SIGTERM or SIGHUP.

    A signal held in a variable (a parametrized ``interrupt``) counts: only a
    literal SIGKILL, SIGWINCH-like signal or signal 0 is known never to end it.
    """
    func = _name(call.func)
    if func == "terminate" and not call.args:
        return True
    if func == "send_signal" and len(call.args) == 1:
        sig = call.args[0]
    elif _is_os_kill(call.func, os_names) and len(call.args) == 2:
        sig = call.args[1]
    else:
        return False
    named = _signal_named(sig)
    return named is None or named in _CATCHABLE


def _os_kill_names(tree: ast.AST) -> frozenset[str]:
    return frozenset(
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "os"
        for alias in node.names
        if alias.name in ("kill", "killpg")
    )


def _unguarded_spawns(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Each spawn not inside ``with unblocked_signals():``, with its dotted qualified name.

    The name runs through enclosing functions and classes (``_child_tunnel._ChildTunnel.start``),
    so two methods called ``start`` in one module keep separate entries.
    """
    stack: list[tuple[ast.AST, str, bool]] = [(tree, "<module>", False)]
    while stack:
        node, func, guarded = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            func = node.name if func == "<module>" else f"{func}.{node.name}"
        if isinstance(node, (ast.With, ast.AsyncWith)) and any(
            isinstance(item.context_expr, ast.Call) and _name(item.context_expr.func) == _HELPER
            for item in node.items
        ):
            guarded = True
        if isinstance(node, ast.Call) and _name(node.func) in _SPAWNS and not guarded:
            yield func, node.lineno
        stack.extend((child, func, guarded) for child in ast.iter_child_nodes(node))


@file_facts.per_text
def _module_offenders(source: str) -> dict[str, int]:
    """``function -> first unguarded spawn line`` for a module that sends a catchable signal."""
    tree = ast.parse(source)
    os_names = _os_kill_names(tree)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    if not any(_sends_catchable(call, os_names) for call in calls):
        return {}
    found: dict[str, int] = {}
    for func, line in _unguarded_spawns(tree):
        found[func] = min(line, found.get(func, line))
    return found


def _offenders() -> dict[str, int]:
    """Each ``<path>::<function>`` holding an unguarded spawn, with its first line."""
    root = f"{repo_root().as_posix()}/"
    found: dict[str, int] = {}
    for path, text in texts_with(sorted(_SPAWNS), _SIGNAL_CALLS, under=("test", "**/tests")):
        rel = path.as_posix().removeprefix(root)
        in_scope = rel.startswith("test/") or (
            "/tests/" in rel and rel.startswith("src/kiro_crew/apps/")
        )
        if not in_scope or rel == "test/test_interrupted_children_spawn_unblocked.py":
            continue
        for func, line in _module_offenders(text).items():
            found[f"{rel}::{func}"] = line
    return found


def test_every_child_a_module_interrupts_is_spawned_with_its_signals_unblocked() -> None:
    unlisted = {
        key: line for key, line in _offenders().items() if key not in _SPAWNS_THAT_NEED_NO_UNBLOCK
    }
    assert not unlisted, (
        "These spawns sit outside spawn_test_helpers.unblocked_signals() in a module that "
        "sends a child SIGINT/SIGTERM/SIGHUP; a run started with `&` or under nohup hands "
        "that child the signal ignored. Spawn inside the helper, or list the function in "
        "_SPAWNS_THAT_NEED_NO_UNBLOCK with the reason no verdict depends on it:\n"
        + "\n".join(
            f"  {key.split('::')[0]}:{line} ({key.split('::')[1]})"
            for key, line in sorted(unlisted.items())
        )
    )


def test_every_listed_spawn_is_still_unguarded() -> None:
    stale = sorted(set(_SPAWNS_THAT_NEED_NO_UNBLOCK) - set(_offenders()))
    assert not stale, f"Listed spawns that no longer need the entry: {stale}"


_INTERRUPT = "def t():\n    p = subprocess.Popen(a)\n    {send}\n"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (_INTERRUPT.format(send="p.send_signal(signal.SIGINT)"), {"t"}),
        (_INTERRUPT.format(send="p.send_signal(interrupt)"), {"t"}),
        (_INTERRUPT.format(send="os.kill(p.pid, getattr(signal, 'SIGHUP'))"), {"t"}),
        (_INTERRUPT.format(send="p.terminate()"), {"t"}),
        (_INTERRUPT.format(send="os.kill(p.pid, 15)"), {"t"}),
        ("from os import kill\n" + _INTERRUPT.format(send="kill(p.pid, signal.SIGTERM)"), {"t"}),
        ("from os import kill as k\n" + _INTERRUPT.format(send="k(p.pid, signal.SIGTERM)"), {"t"}),
        (
            "class A:\n    def start(self):\n        subprocess.Popen(a)\n"
            "class B:\n    def start(self):\n        subprocess.Popen(b)\n"
            "def t(p):\n    p.terminate()\n",
            {"A.start", "B.start"},
        ),
        (_INTERRUPT.format(send="p.send_signal(signal.SIGKILL)"), set()),
        (_INTERRUPT.format(send="os.kill(p.pid, 0)"), set()),
        (_INTERRUPT.format(send="os.killpg(p.pid, 9)"), set()),
        (_INTERRUPT.format(send="os.killpg(p.pid, signal.SIGWINCH)"), set()),
        (
            "def t():\n    with unblocked_signals():\n        p = subprocess.Popen(a)\n"
            "    p.send_signal(signal.SIGINT)\n",
            set(),
        ),
        (
            "def t():\n    with unblocked_signals():\n        p = subprocess.Popen(a)\n"
            "    p.send_signal(signal.SIGINT)\n"
            "def u():\n    q = subprocess.Popen(b)\n",
            {"u"},
        ),
    ],
    ids=[
        "sigint",
        "variable",
        "getattr-sighup",
        "terminate",
        "kill-15",
        "from-os-import-kill",
        "from-os-import-kill-as",
        "same-method-name-in-two-classes",
        "sigkill",
        "probe",
        "killpg-9",
        "sigwinch",
        "guarded",
        "second-spawn-unguarded",
    ],
)
def test_the_scan_reads_each_shape(source: str, expected: set[str]) -> None:
    assert set(_module_offenders(source)) == expected


def test_the_scan_sees_this_repository() -> None:
    assert Path(repo_root(), "test", "spawn_test_helpers.py").is_file()
    assert not any(
        key.startswith("test/test_ci_backend_lint_side_by_side.py::")
        for key in _SPAWNS_THAT_NEED_NO_UNBLOCK
    )
