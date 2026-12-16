"""Every relayable pod CLI call the sandboxed backend makes goes through the relay.

``pod_cli.relayable`` admits an int timeout only, and a call it does not admit runs in
the sandboxed backend, which cannot reach the user service manager pods run under. So
these tests pin each timeout the backend hands the pod CLI to one the relay admits,
drive each relayable call through the real ``pod_cli`` reader with a recording relay,
and show a removal's pod stop going through the relay with nothing run in the backend.
"""

from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest

from kiro_crew.apps.builtins.dev_fleet import pod_cli, worktree_ops_pods, worktree_ops_removal

_CHECKOUT = "/repo/.worktrees/wt-a"
_DOWN = ["down", "wt-a", "--json", "--expect-checkout", _CHECKOUT]

#: A read the relay admits, to ask whether it admits a timeout.
_A_RELAYED_READ = ["ls", "--json"]
#: The ``pod_cli`` calls that take a timeout and run the CLI through ``_spawn``.
_TIMED_CALLS = frozenset({"run", "run_json", "down"})


def _value(module: Any, node: ast.expr) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return getattr(module, node.id)
    raise AssertionError(f"{ast.unparse(node)}: name a pod CLI timeout as a literal or a constant")


def _timeouts_handed_to_pod_cli() -> list[tuple[str, object]]:
    """``(file:line, value)`` for each ``timeout=`` a backend module hands a timed call."""
    found: list[tuple[str, object]] = []
    for path in sorted(Path(pod_cli.__file__).parent.glob("*.py")):
        calls = [
            node
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "pod_cli"
            and node.func.attr in _TIMED_CALLS
        ]
        if not calls:
            continue
        module = importlib.import_module(f"kiro_crew.apps.builtins.dev_fleet.{path.stem}")
        for call in calls:
            for kw in call.keywords:
                if kw.arg == "timeout":
                    found.append((f"{path.name}:{call.lineno}", _value(module, kw.value)))
    return found


def test_every_timeout_the_backend_hands_the_pod_cli_is_one_the_relay_admits() -> None:
    """So whether a call relays is decided by its argv alone, never by its timeout."""
    found = _timeouts_handed_to_pod_cli()
    assert {site.split(":")[0] for site, _ in found} >= {
        "worktree_ops_pods.py",
        "worktree_ops_removal.py",
    }
    assert [(site, v) for site, v in found if not pod_cli.relayable(_A_RELAYED_READ, v)] == []


def _answer(args: list[str]) -> str:
    """What the gateway's CLI prints for *args*: a running ``wt-a``, stopped by a ``down``."""
    if args[0] == "down":
        return json.dumps({"outcome": "stopped", "pin": "pinned", "had_home": True})
    if args[0] == "status":
        return json.dumps({"backend_present": True, "status": "up"})
    if "--orphans" in args:
        return json.dumps({"pods": [{"name": "wt-a"}], "orphans": []})
    return "[]"


@pytest.fixture
def relayed(monkeypatch):
    """A relay that records each call and answers it; a call run in the backend fails."""
    calls: list[tuple[list[str], int]] = []

    async def _relay(args: list[str], timeout: int) -> tuple[int, str, str]:
        calls.append((args, timeout))
        return 0, _answer(args), ""

    async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
        pytest.fail(f"pod {' '.join(args)} ran in the sandboxed backend (timeout {timeout!r})")

    monkeypatch.setattr(pod_cli, "spawn_here", _here)
    pod_cli.install_relay(_relay)
    yield calls
    pod_cli.install_relay(None)


#: Each relayable call the backend makes, through the real ``pod_cli`` reader.
_BACKEND_CALLS: dict[str, Callable[[], Awaitable[object]]] = {
    "ls": lambda: pod_cli.listing(),
    "ls usage": lambda: pod_cli.listing(usage=True),
    "ls orphans": lambda: pod_cli.listing(orphans=True),
    "ls orphans usage": lambda: pod_cli.listing(orphans=True, usage=True),
    "status": lambda: pod_cli.status("wt-a"),
    "down": lambda: pod_cli.down(  # flake-ok: the product's bound, not a wait
        "wt-a", _CHECKOUT, timeout=worktree_ops_pods._POD_DOWN_TIMEOUT_SECS
    ),
    "down expect-missing": lambda: pod_cli.down(  # flake-ok: the product's bound, not a wait
        "wt-a", _CHECKOUT, expect_missing=True, timeout=worktree_ops_pods._POD_DOWN_TIMEOUT_SECS
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("call", list(_BACKEND_CALLS.values()), ids=list(_BACKEND_CALLS))
async def test_each_relayable_backend_call_is_relayed_on_its_real_argv(relayed, call) -> None:
    await call()
    [(args, timeout)] = relayed
    assert type(timeout) is int
    assert pod_cli.relayable(args, timeout) is True


@pytest.mark.asyncio
async def test_a_removal_stops_its_running_pod_through_the_relay(relayed) -> None:
    """The removal's listing, its pinned stop and the recheck after it all relay."""
    result = await worktree_ops_removal._stop_or_reclaim_pod("wt-a", _CHECKOUT, None)

    assert result == {"ok": True, "stopped_pod": True, "reclaimed_pod_home": False}
    assert relayed == [
        (["ls", "--json", "--orphans"], pod_cli._LIST_TIMEOUT_SECS),
        (_DOWN, worktree_ops_pods._POD_DOWN_TIMEOUT_SECS),
        (["ls", "--json"], pod_cli._LIST_TIMEOUT_SECS),
    ]
