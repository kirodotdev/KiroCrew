"""What a pod's sign-in writes is written only once nothing can refuse any more.

Two places write it. The BOOT writes the pod's settings and the record of the mode it
applied, which the lend reads (``dashboard/handlers/pod_host_sign_in._booted_mode``):
a boot that writes and then refuses leaves them speaking for a pod that never started.
The SAVE ROUTES write ``config.json`` and ``.env``: a write a cancelled request stops
half-way, or one that outlives the config lock it was read under, leaves the two
disagreeing. The writers are derived from the source, not
listed, so a new one is held to the same order.
"""

from __future__ import annotations

import ast
from pathlib import Path

import kiro_crew

_ROOT = Path(kiro_crew.__file__).resolve().parent


def _called(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _calls(tree: ast.AST, names: set[str]) -> list[int]:
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and _called(n) in names]


def _writers(path: Path, primitives: set[str]) -> set[str]:
    """Module functions in *path* that reach a call in *primitives*, directly or not."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    funcs = {
        n.name: {_called(c) for c in ast.walk(n) if isinstance(c, ast.Call)}
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    found = {name for name, calls in funcs.items() if calls & primitives}
    while True:
        more = {name for name, calls in funcs.items() if calls & found} - found
        if not more:
            return found
        found |= more


def test_the_boot_writes_the_sign_in_only_after_its_last_refusal() -> None:
    sign_in = _ROOT / "pod" / "sign_in.py"
    writers = {
        name
        for name in _writers(sign_in, {"write_file_pinned", "atomic_write_at", "unlink"})
        if not name.startswith("_")
    }
    assert {"record_applied", "write_pod_config_flags", "clear_pod_config_flags"} <= writers
    callers: dict[str, list[int]] = {}
    for path in sorted(_ROOT.rglob("*.py")):
        if path == sign_in:
            continue
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in writers):
            continue
        lines = _calls(ast.parse(text), writers)
        if lines:
            callers[path.relative_to(_ROOT).as_posix()] = lines
    assert set(callers) == {"pod/runtime_boot.py"}, callers
    boot = ast.parse((_ROOT / "pod" / "runtime_boot.py").read_text(encoding="utf-8"))
    func = next(
        n for n in ast.walk(boot) if isinstance(n, ast.FunctionDef) and n.name == "_boot_unguarded"
    )
    assert sorted(_calls(func, writers)) == sorted(callers["pod/runtime_boot.py"])
    first = min(_calls(func, writers))
    # The exec itself can only come after the writes, so a failed exec is the one
    # refusal that may follow them; its handler withdraws the record
    # (``test_pod_boot_exec_failure``). Only the handlers of a ``try`` around
    # ``execve`` are let through.
    exec_handlers = {
        n.lineno
        for t in ast.walk(func)
        if isinstance(t, ast.Try) and any(_calls(s, {"execve"}) for s in t.body)
        for h in t.handlers
        for n in ast.walk(h)
        if hasattr(n, "lineno")
    }
    later = [line for line in _calls(func, {"_refuse"}) if line > first]
    # A raised PodError is a refusal too: ``boot`` turns it into one.
    later += [n.lineno for n in ast.walk(func) if isinstance(n, ast.Raise) and n.lineno > first]
    later = [line for line in later if line not in exec_handlers]
    assert not later, f"_boot_unguarded refuses at lines {later}, after a sign-in write"


def _answers_after(route: ast.AsyncFunctionDef, line: int) -> list[int]:
    """Lines after *line* where *route* returns anything but its writer's own answer
    (``return failed``) or its success (a JSON body holding ``"ok"``)."""
    out = []
    for node in ast.walk(route):
        if not isinstance(node, ast.Return) or node.lineno <= line:
            continue
        value = node.value
        if isinstance(value, ast.Name) and value.id == "failed":
            continue
        if (
            isinstance(value, ast.Call)
            and value.args
            and isinstance(value.args[0], ast.Dict)
            and any(isinstance(k, ast.Constant) and k.value == "ok" for k in value.args[0].keys)
        ):
            continue
        out.append(node.lineno)
    return out


def test_the_save_routes_write_to_completion_and_refuse_before_it() -> None:
    path = _ROOT / "dashboard" / "handlers" / "pod_sign_in.py"
    reach = _writers(path, {"update_config_locked", "_write_env_or_roll_back"})
    # The routes reach a write through the helpers; the helpers are the writers.
    writers = {name for name in reach if not name.startswith("api_")}
    tree = ast.parse(path.read_text(encoding="utf-8"))
    routes = [
        n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in reach - writers
    ]
    writing = [r for r in routes if _calls(r, writers)]
    assert {r.name for r in writing} >= {"api_pod_sign_in_save", "api_pod_sign_in_remove"}
    for route in writing:
        # run_to_completion, not a bare shield: a cancelled caller must not leave the
        # config lock while the write still runs.
        held = [
            n
            for n in ast.walk(route)
            if isinstance(n, ast.Call) and _called(n) == "run_to_completion"
        ]
        shielded = {line for s in held for line in _calls(s, writers)}
        assert set(_calls(route, writers)) == shielded, f"{route.name} writes outside it"
        first = min(shielded)
        later = _answers_after(route, first)
        assert not later, f"{route.name} answers at lines {later} after it wrote"
